"""Offline smoke and regression tests: no config, filesystem fixtures, or ComfyUI."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'py'), str(ROOT / 'plugins')]
from agentbridge.output import CliError
from agentbridge import registry
from agentbridge.services import run_api
from civitai_hub import generate, normalize


def card():
    return normalize.image(dict(id=42, width=512, height=640, meta=dict(
        prompt='墨色云层, <lora:ink.safetensors:0.7:0>', negativePrompt='fog <LoRA:ghost:1>',
        Model='untrusted-model', seed_text='18446744073709551615', steps=12, cfgScale=6,
        sampler='euler', scheduler='normal', resources=[dict(type='lora', name='ink.safetensors', weight=1)])))


class GenerationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(socket.socket, 'connect', side_effect=AssertionError('network forbidden')))
        self.registry = self.enterContext(patch.object(generate, 'registry'))
        self.api = self.enterContext(patch.object(generate, 'run_api'))
        self.registry.valid_id.side_effect = lambda s: s.isidentifier()
        self.registry.parse_lora_specs.side_effect = lambda x: x['__value__']
        fields = {'caption': 'text', 'negative': 'text', 'seed': 'seed', 'width': 'int',
                  'height': 'int', 'steps': 'int', 'cfg': 'float', 'sampler_name': 'select',
                  'scheduler': 'select', 'loras': 'loras'}
        self.spec = dict(id='art', prompt_slot='caption', fields=[
            dict(key=k, type=v, node='1', input=k) for k, v in fields.items()])
        self.registry.get.return_value = self.spec
        self.meta = dict(positive='clouds', negative='fog', seed_text='18446744073709551615',
                         width=512, height=640, sampler=dict(steps=12, cfg=6, sampler_name='euler', scheduler='normal'),
                         loras=[dict(name='ink.safetensors', strength=0.7, clipStrength=0.0)])
        self.inputs = {k: ['STRING'] for k in fields}
        self.inputs.update(ckpt_name=[['base.safetensors']], loras=['LORA_STACK'])
        self.choices = ['ink.safetensors']
        self.client = self.api.ComfyClient.return_value
        self.client.alive.return_value = True
        self.client.object_info_for.return_value = {
            'Draw': {'input': {'optional': self.inputs}},
            'LoraLoader': {'input': {'required': {'lora_name': [self.choices]}}}}
        self.api.prepare_submission.side_effect = self.prepare
        self.api.submit.return_value = dict(status='queued', prompt_id='job-1', workflow='art')
        self.resolve = Mock(return_value=self.meta)
        self.service = generate.GenerationService(self.resolve)
        self.remote = '127.0.0.1'
        self.body = dict(workflow='art', image_ticket='image-1')

    def prepare(self, wf, params, *, dry_run, remote):
        self.assertTrue(dry_run)
        self.assertEqual(remote, self.remote)
        inputs = dict(params, ckpt_name='base.safetensors')
        if 'loras' in inputs:
            inputs['loras'] = {'__value__': inputs['loras']}
        return dict(graph={'1': dict(class_type='Draw', inputs=inputs)})

    def preview(self, **kw):
        return self.service.preview(dict(self.body, **kw), remote=self.remote)

    def send(self, preview, remote=None, **kw):
        body = dict(preview_id=preview['preview_id'], confirm=True)
        body.update(kw)
        return self.service.submit(body, remote=remote or self.remote)

    def test_roundtrip_and_duplicate(self):
        before = deepcopy(self.spec)
        p = self.preview()
        self.api.submit.assert_not_called()
        self.assertFalse(p['submitted'])
        self.assertEqual(p['effective_params']['seed'], self.meta['seed_text'])
        result = self.send(p)
        self.assertEqual(result['prompt_id'], 'job-1')
        self.assertEqual(result, self.send(p))
        self.api.submit.assert_called_once()
        args, kwargs = self.api.submit.call_args
        prepared = self.prepare(*args, dry_run=True, remote=self.remote)
        self.assertEqual(kwargs, dict(validate=True, remote=self.remote,
                                      expected_graph_hash=generate._digest(prepared['graph'])))
        self.assertEqual(args[0], 'art')
        self.assertEqual(args[1]['seed'], 2**64-1)
        self.assertEqual(args[1]['loras'][0]['clipStrength'], 0.0)
        self.assertEqual(args[1]['sampler_name'], 'euler')
        self.assertEqual(self.spec, before)
        self.assertTrue(self.client.object_info_for.call_args.kwargs['refresh'])

    def test_normalized_card_modes_and_no_tag_fallback(self):
        self.resolve.return_value = image = card()
        full = self.preview()
        self.assertEqual(full['effective_params'], self.preview(options={'mode': 'full'})['effective_params'])
        values = full['effective_params']
        self.assertEqual(values['caption'], '墨色云层')
        self.assertEqual(values['negative'], 'fog')
        self.assertEqual(values['loras'], [dict(name='ink.safetensors', strength=0.7, clipStrength=0.0, active=True)])
        self.assertEqual((values['width'], values['height']), (512, 640))
        self.assertEqual(values['seed'], '18446744073709551615')
        self.assertNotIn('untrusted-model', str(values))
        self.assertIn('底模沿用', ''.join(full['warnings']))
        image['fields']['groups'] = []
        self.assertNotIn('loras', self.preview()['effective_params'])
        self.resolve.return_value = card()
        self.choices.clear()
        with self.assertRaises(CliError):
            self.send(self.preview())
        self.api.submit.assert_not_called()
        self.spec['fields'] = self.spec['fields'][:1]
        p = self.preview(options={'mode': 'prompt'})
        self.assertEqual(p['effective_params'], {'caption': '墨色云层'})
        self.assertEqual(self.send(p)['status'], 'queued')
        self.assertEqual(self.api.submit.call_args.args[1], {'caption': '墨色云层'})

    def test_invalid_modes_and_empty_after_cleaning(self):
        for options in ({'mode': 'all'}, {'mode': 'prompt', 'loras': []},
                        {'mode': 'prompt', 'prompt': '<LoRA:tag:1>'}):
            with self.assertRaises(CliError):
                self.preview(options=options)
        self.api.submit.assert_not_called()

    def test_final_graph_drift_is_blocked_not_unknown(self):
        for code in ('stale_preview', 'workflow_validation_failed'):
            self.api.submit.side_effect = CliError(code, 'private details')
            p = self.preview()
            reply = self.send(p)
            self.assertEqual(reply, dict(status='blocked', submitted=False, workflow='art', code=code))
            self.assertEqual(self.send(p), reply)
            self.api.submit.assert_called_once()
            self.api.submit.reset_mock()
        self.api.submit.side_effect = CliError('comfy_timeout', 'lost reply')
        self.assertEqual(self.send(self.preview())['status'], 'unknown')

    def test_request_whitelist(self):
        for kw in [dict(params={}), dict(graph={}), dict(path='x'), dict(workflow='../x'),
                   dict(image_ticket='a/b'), dict(options={'custom': 1}), dict(options={'seed_text': '1e2'}),
                   dict(options={'loras': [{'name': '../bad'}]}), dict(options={'prompt': 'C' + ':/x'}),
                   dict(options={'steps': 1.2}), dict(options={'width': True}), dict(options={'cfg': 'NaN'})]:
            with self.subTest(kw=kw), self.assertRaises(CliError):
                self.preview(**kw)
        self.api.submit.assert_not_called()

    def test_mapping(self):
        for key in ('caption', 'negative', 'seed', 'loras', 'width'):
            original = self.spec['fields']
            self.spec['fields'] = [f for f in original if f['key'] != key]
            with self.subTest(key=key), self.assertRaises(CliError):
                self.preview()
            self.spec['fields'] = original
        self.spec['fields'].append(dict(key='stack2', type='loras', node='2', input='loras'))
        with self.assertRaises(CliError):
            self.preview()
        self.api.submit.assert_not_called()

    def test_confirm_binding_expiry_and_switch(self):
        p = self.preview()
        for kw in [dict(confirm=1), dict(remote='::1'), dict(params={}), dict(workflow='art')]:
            with self.assertRaises(CliError):
                self.send(p, **kw)
        newer = self.preview(options={'width': 768})
        with self.assertRaises(CliError):
            self.send(p)
        with patch.object(generate.time, 'monotonic', return_value=float('inf')), self.assertRaises(CliError):
            self.send(newer)
        self.api.submit.assert_not_called()

    def test_ticket_and_workflow_drift(self):
        p = self.preview()
        self.meta['positive'] = 'other'
        with self.assertRaises(CliError):
            self.send(p)
        p = self.preview()
        self.spec['defaults'] = {'steps': 20}
        with self.assertRaises(CliError):
            self.send(p)
        p = self.preview()
        self.resolve.return_value = None
        with self.assertRaises(CliError):
            self.send(p)
        self.api.submit.assert_not_called()

    def test_offline_missing_and_ambiguous(self):
        self.client.alive.return_value = False
        with self.assertRaises(CliError):
            self.send(self.preview())
        self.client.alive.return_value = True
        for choices in [[], ['wrong'], ['ink.safetensors', 'INK.safetensors']]:
            self.choices[:] = choices
            with self.assertRaises(CliError):
                self.send(self.preview())
        self.choices[:] = ['ink.safetensors']
        self.inputs['ckpt_name'] = [[]]
        with self.assertRaises(CliError):
            self.send(self.preview())
        self.api.submit.assert_not_called()

    def test_legacy_host_is_blocked_without_unchecked_fallback(self):
        calls = []
        def legacy_submit(wf, params, *, validate, remote):
            calls.append(wf)
        self.api.submit = legacy_submit
        p = self.preview()
        result = self.send(p)
        self.assertEqual(result['status'], 'blocked')
        self.assertIs(result['submitted'], False)
        self.assertEqual(self.send(p), result)
        self.assertEqual(calls, [])

    def test_unknown_never_retries(self):
        for failure in [TimeoutError('lost response'), TypeError('after POST'), {}, {'status': 'queued'}]:
            self.api.submit.side_effect = [failure]
            p = self.preview()
            self.assertEqual(self.send(p)['status'], 'unknown')
            self.assertEqual(self.send(p)['status'], 'unknown')
            self.api.submit.assert_called_once()
            self.api.submit.reset_mock()

    def test_in_flight(self):
        p = self.preview()
        def during_submit(*args, **kwargs):
            with self.assertRaises(CliError) as caught:
                self.send(p)
            self.assertEqual(caught.exception.code, 'in_progress')
            return dict(status='queued', prompt_id='job-2')
        self.api.submit.side_effect = during_submit
        self.assertEqual(self.send(p)['prompt_id'], 'job-2')
        self.api.submit.assert_called_once()


class RealRegistryTest(unittest.TestCase):
    def test_synthetic_graph_hash_and_registry_widget(self):
        # Use the real host registry, coercion, apply_values, and prepare_submission.
        # Replace storage, hook discovery, and upstream I/O with in-memory fixtures.
        self.enterContext(patch.object(socket.socket, 'connect', side_effect=AssertionError('network forbidden')))
        self.enterContext(patch.object(registry.config, 'load', side_effect=AssertionError('config forbidden')))
        self.enterContext(patch.object(run_api.plugins, 'run_hooks', side_effect=lambda _, value: value))
        spec = dict(id='art', api_file='synthetic.api.json', prompt_slot='caption', negative_slot='avoid',
                    defaults={'width': 320}, fields=[
                        dict(key=key, node=node, input=inp, type=typ) for key, node, inp, typ in [
                            ('caption', '1', 'text', 'textarea'), ('avoid', '2', 'text', 'text'),
                            ('rng', '3', 'noise_seed', 'int'), ('steps', '3', 'steps', 'int'),
                            ('cfg', '3', 'cfg', 'float'), ('sampler_name', '3', 'sampler_name', 'select'),
                            ('scheduler', '3', 'scheduler', 'select'), ('width', '4', 'width', 'int'),
                            ('height', '4', 'height', 'int'), ('stack', '5', 'loras', 'loras')]])
        graph = {'1': dict(class_type='CLIPTextEncode', inputs={'text': 'default'}),
                 '2': dict(class_type='CLIPTextEncode', inputs={'text': ''}),
                 '3': dict(class_type='Sampler', inputs={'noise_seed': 1}),
                 '4': dict(class_type='EmptyLatentImage', inputs={}),
                 '5': dict(class_type='Lora Loader (LoraManager)', inputs={'loras': [], 'text': ''}),
                 '6': dict(class_type='CheckpointLoaderSimple', inputs={'ckpt_name': 'base.safetensors'})}
        self.enterContext(patch.object(registry, '_cache', {'art': spec}))
        file = Mock()
        file.read_text.return_value = json.dumps(graph)
        self.enterContext(patch.object(registry, 'api_path', return_value=file))
        info = {node['class_type']: {'input': {'optional': {}}} for node in graph.values()}
        for field in spec['fields']:
            cls = graph[field['node']]['class_type']
            info[cls]['input']['optional'][field['input']] = ['STRING']
        info['Lora Loader (LoraManager)']['input']['optional']['text'] = ['STRING']
        info['LoraLoader'] = {'input': {'required': {'lora_name': [['ink.safetensors']]}}}
        info['CheckpointLoaderSimple']['input']['optional']['ckpt_name'] = [['base.safetensors']]
        client = self.enterContext(patch.object(run_api, 'ComfyClient')).return_value
        client.alive.return_value = True
        client.object_info_for.return_value = info
        submit = self.enterContext(patch.object(run_api, 'submit', return_value=dict(status='queued', prompt_id='job')))
        service = generate.GenerationService(lambda _: card())
        remote = '127.0.0.1'
        body = dict(workflow='art', image_ticket='synthetic')
        preview = service.preview(body, remote=remote)
        self.assertEqual(preview['effective_params']['rng'], '18446744073709551615')
        expected = service._rows[preview['preview_id']]['graph_hash']
        self.assertEqual(service.submit(dict(preview_id=preview['preview_id'], confirm=True), remote=remote)['status'], 'queued')
        submit.assert_called_once()
        self.assertEqual(submit.call_args.kwargs['expected_graph_hash'], expected)
        final = run_api.prepare_submission(*submit.call_args.args, dry_run=False, remote=remote)['graph']
        encoded = json.dumps(final, sort_keys=True, ensure_ascii=False, allow_nan=False).encode('utf-8')
        self.assertEqual(expected, hashlib.sha256(encoded).hexdigest())
        self.assertEqual(final['3']['inputs']['noise_seed'], 2**64 - 1)
        self.assertEqual(final['5']['inputs']['loras']['__value__'][0]['clipStrength'], '0')
        self.assertEqual(final['6']['inputs']['ckpt_name'], 'base.safetensors')
        self.assertEqual(spec['defaults'], {'width': 320})
        client.submit.assert_not_called()


class HostGraphGuardTests(unittest.TestCase):
    """Run the real GenerationService, registry, host hooks path, preflight and submit."""
    def setUp(self):
        use = self.enterContext
        use(patch.object(socket.socket, 'connect', side_effect=AssertionError('network forbidden')))
        use(patch.object(registry.config, 'load', side_effect=AssertionError('config forbidden')))
        spec = dict(id='art', prompt_slot='caption', fields=[
            dict(key='caption', node='1', input='text', type='text')])
        use(patch.object(registry, '_cache', {'art': spec}))
        self.graph = {'1': {'inputs': {'text': 'default'}, 'class_type': 'SyntheticText'}}
        use(patch.object(registry, 'load_graph', return_value=self.graph))
        self.hooks = use(patch.object(run_api.plugins, 'run_hooks', side_effect=lambda _, payload: payload))
        self.client = use(patch.object(run_api, 'ComfyClient')).return_value
        self.client.alive.return_value = True
        self.client.object_info_for.return_value = {
            'SyntheticText': {'input': {'required': {'text': ['STRING']}}}}
        self.client.submit.return_value = 'synthetic-id'
        self.service = generate.GenerationService(lambda _: card())
        self.remote = '127.0.0.1'

    def preview(self):
        return self.service.preview(dict(workflow='art', image_ticket='test', options={'mode': 'prompt'}),
                                    remote=self.remote)

    def confirm(self, preview):
        return self.service.submit(dict(preview_id=preview['preview_id'], confirm=True), remote=self.remote)

    def test_same_snapshot_verified_and_sent_once(self):
        preview = self.preview()
        fingerprint = self.service._rows[preview['preview_id']]['graph_hash']
        def send(snapshot):
            # The hook still owns a reference. Mutating it must not change the queued graph.
            self.hooks.call_args.args[1]['graph']['1']['inputs']['text'] = 'late edit'
            return 'synthetic-id'
        self.client.submit.side_effect = send
        result = self.confirm(preview)
        self.assertEqual(result['prompt_id'], 'synthetic-id')
        self.assertEqual(self.confirm(preview), result)
        self.client.submit.assert_called_once()
        sent = self.client.submit.call_args.args[0]
        self.assertEqual(sent['1']['inputs']['text'], '墨色云层')
        self.assertEqual(generate._digest(sent), fingerprint)
        self.assertEqual(self.hooks.call_count, 3)  # preview, confirmation check, final build

    def test_last_hook_change_blocks_before_queue(self):
        preview = self.preview()
        def change_on_final_build(_, payload):
            if self.hooks.call_count == 3:
                payload['graph']['1']['inputs']['text'] = 'different at submit'
            return payload
        self.hooks.side_effect = change_on_final_build
        result = self.confirm(preview)
        self.assertEqual(result, dict(workflow='art', status='blocked', submitted=False, code='stale_preview'))
        self.assertEqual(self.confirm(preview), result)
        self.assertEqual(self.client.object_info_for.call_count, 2)  # plugin and host preflight
        self.client.submit.assert_not_called()

    def test_change_during_preflight_and_invalid_snapshots(self):
        params = {'caption': 'default'}
        expected = generate._digest(self.graph)
        for value in ('changed', float('nan'), object()):
            with self.subTest(value=value), patch.object(run_api, '_preflight') as check:
                check.side_effect = lambda graph: graph['1']['inputs'].update(text=value)
                with self.assertRaises(CliError) as caught:
                    run_api.submit('art', params, validate=True, expected_graph_hash=expected)
                self.assertEqual(caught.exception.code, 'stale_preview')
                check.assert_called_once()
        with self.assertRaises(CliError) as caught:
            run_api.submit('art', params, expected_graph_hash='')
        self.assertEqual(caught.exception.code, 'stale_preview')
        self.client.submit.assert_not_called()

    def test_unchecked_legacy_and_dry_run(self):
        params = {'caption': 'legacy'}
        self.assertEqual(run_api.submit('art', params, dry_run=True, validate=True),
                         dict(workflow='art', params=params, nodes=1, submitted=False, status='dry_run'))
        self.client.submit.assert_not_called()
        result = run_api.submit('art', params)
        self.assertEqual(result, dict(workflow='art', params=params, status='queued', prompt_id='synthetic-id'))
        self.client.submit.assert_called_once()
        self.client.object_info_for.assert_not_called()
        self.assertEqual(self.hooks.call_count, 2)


if __name__ == '__main__':
    unittest.main()
