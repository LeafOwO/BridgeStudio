"""Extractor random generation: synthetic index, workflow graphs and mocked ComfyUI only."""
import base64
from contextlib import ExitStack
from copy import deepcopy
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'tools'), str(ROOT / 'tests')]
import source_release
from test_rebuild import picture


class MixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = ROOT / 'tasks' / 'audit-v090'
        tmp.mkdir(parents=True, exist_ok=True)
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        cls.base = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=tmp)))
        cls.app = cls.base / 'app'
        for rel, content in source_release.collect().items():
            path = cls.app / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        stack.enter_context(patch.dict(os.environ))
        for key in list(os.environ):
            if key.startswith(('AGENT_BRIDGE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_', 'INTAKE_', 'COMFY_')):
                del os.environ[key]
        for key in ('HOME', 'USERPROFILE', 'TMP', 'TEMP', 'TMPDIR', 'LOCALAPPDATA', 'APPDATA', 'AGENT_BRIDGE_HOME'):
            os.environ[key] = str(cls.base)
        os.environ['AGENT_BRIDGE_ROOT'] = str(cls.app)
        stack.enter_context(patch.object(tempfile, 'tempdir', str(cls.base)))
        stack.enter_context(patch.object(socket.socket, 'connect', side_effect=AssertionError('network disabled')))
        sys.path[:0] = [str(cls.app / 'py'), str(cls.app / 'web')]
        cls.addClassCleanup(sys.path.__delitem__, slice(0, 2))
        from agentbridge import config, plugins, registry
        from agentbridge.output import CliError
        from agentbridge.services import run_api
        cls.config, cls.plugins, cls.registry = config, plugins, registry
        cls.error, cls.run_api = CliError, run_api
        stack.enter_context(patch.object(config, 'ROOT', cls.app))
        stack.enter_context(patch.object(config, '_cache', None))
        config.load(cls.base / 'config.json')

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        use = self.stack.enter_context
        self.home = Path(use(tempfile.TemporaryDirectory(dir=self.base)))
        use(patch.dict(os.environ, AGENT_BRIDGE_HOME=str(self.home)))
        use(patch.object(self.config, 'data_root', return_value=self.home))
        use(patch.object(self.config, 'lora_dir', return_value=None))
        use(self.plugins.request_context('admin', '127.0.0.1'))
        self.plugins.discover(refresh=True)
        self.assertEqual(self.plugins.errors(), [])
        self.routes = {(m, p): h for m, p, h in self.plugins.all_routes()}
        import agentbridge_plugin_extractor.mix as mix
        self.mix = mix
        self.spec = {'id': 'art', 'prompt_slot': 'caption', 'negative_slot': 'avoid', 'fields': [
            {'key': 'caption', 'type': 'text', 'node': '1', 'input': 'positive'},
            {'key': 'avoid', 'type': 'text', 'node': '1', 'input': 'negative'},
            {'key': 'noise', 'type': 'seed', 'node': '1', 'input': 'seed'},
            {'key': 'steps', 'type': 'int', 'node': '1', 'input': 'steps'},
            {'key': 'weights', 'type': 'loras', 'node': '2', 'input': 'loras'},
            {'key': 'base', 'type': 'select', 'node': '3', 'input': 'ckpt_name'}]}
        self.graph = {'1': {'class_type': 'Draw', 'inputs': {'model': ['2', 0]}},
                      '2': {'class_type': 'Manager', 'inputs': {'model': ['3', 0]}},
                      '3': {'class_type': 'CheckpointLoaderSimple', 'inputs': {'ckpt_name': 'old.safetensors'}}}
        self.loras = ['pkg/Blue.safetensors', 'pkg/Red.safetensors']
        self.models = ['v1\\Base.safetensors']
        self.info = {'Draw': {'input': {'required': {'positive': ['STRING'], 'negative': ['STRING'],
                                                     'steps': ['INT', {'max': 40}], 'seed': ['INT'], 'model': ['MODEL']}}},
                     'Manager': {'input': {'required': {'loras': ['LORA_STACK'], 'model': ['MODEL']}}},
                     'LoraLoader': {'input': {'required': {'lora_name': [self.loras], 'model': ['MODEL'],
                                                           'clip': ['CLIP'], 'strength_model': ['FLOAT'],
                                                           'strength_clip': ['FLOAT']}}},
                     'CheckpointLoaderSimple': {'input': {'required': {
                         'ckpt_name': ['COMBO', {'options': self.models}]}}}}
        use(patch.object(self.registry, 'get', return_value=self.spec))
        use(patch.object(self.registry, 'load_graph', return_value=self.graph))
        self.new_client = use(patch.object(self.run_api, 'ComfyClient'))
        self.client = self.new_client.return_value
        self.client.alive.return_value = True
        self.client.object_info_for.return_value = self.info
        self.client.submit.side_effect = ['first', 'second']
        self.records = {1: {'prompt': {'positive': 'garden <lora:discard:1>'}, 'collections': ['p'], 'tags': ['day']}}
        for number, name in enumerate(('Blue', 'Red'), 2):
            self.records[number] = {'style': {'positive': 'watercolor', 'negative': 'fog', 'model': 'Base',
                'sampler': {'steps': 18}, 'groups': [{'loras': [
                    {'name': name, 'model_weight': 0.75, 'clip_weight': 0.0},
                    {'name': 'unused', 'active': False}]}]}, 'collections': ['s'], 'tags': ['cool']}
        self.options = dict(workflow='art', count=2, seed='18446744073709551615', style_library='s', style_tag='cool')
        self.source = patch.object(mix, '_source', side_effect=self.fake_source)
        self.source.start()
        self.addCleanup(self.source.stop)

    def fake_source(self, **data):
        scope = getattr(self, 'index_identity', 'a' * 24)
        if 'id' in data:
            return dict(deepcopy(self.records[data['id']]), scope=scope)
        return {'scope': scope, 'ids': [1] if data['kind'] == 'prompt' else [2, 3]}

    def test_mixed_index_and_preview_drift(self):
        batch = self.preview()
        self.assertTrue(all(job['scope'] == 'a' * 24 for job in batch['jobs']))
        self.index_identity = 'b' * 24
        with self.assertRaisesRegex(self.error, '变化'):
            self.send(batch)
        # Simulate a provider switching between candidate lists or between list and detail.
        for step in (2, 3):
            self.index_identity = 'a' * 24
            calls = []
            def changing(**data):
                calls.append(data)
                if len(calls) == step:
                    self.index_identity = 'b' * 24
                return self.fake_source(**data)
            with patch.object(self.mix, '_source', side_effect=changing), self.assertRaisesRegex(self.error, '索引'):
                self.preview()
            self.assertEqual(calls[-1]['scope'], 'a' * 24)
        self.new_client.assert_not_called()

    def call(self, path, body=None, **query):
        h = self.routes['POST' if body is not None else 'GET', '/api/' + path]
        return self.plugins.call_route(h, {k: [str(v)] for k, v in query.items()}, body or {})

    def preview(self, **opts):
        return self.call('extractor/v1/mix/preview', dict(self.options, **opts))

    def send(self, batch, **opts):
        return self.call('extractor/v1/mix/submit', dict({'confirm': True, 'preview_id': batch['preview_id']}, **opts))

    def history(self, **query):
        return self.call('extractor/v1/mix/history', **query)['items']

    def rejected(self, batch, message, position=1):
        with patch.object(self.run_api, 'submit') as submit, self.assertRaisesRegex(self.error, message) as caught:
            self.send(batch)
        submit.assert_not_called()
        self.client.submit.assert_not_called()
        self.assertEqual(caught.exception.data['queued'], 0)
        self.assertEqual(caught.exception.data['position'], position)
        row, = self.history(batch=batch['preview_id'])
        self.assertEqual((row['status'], row['phase'], row['position']), ('failed', 'preflight', position))
        self.assertEqual(row['style_asset'], batch['jobs'][position - 1]['style_asset'])
        with self.assertRaisesRegex(self.error, '过期'):
            self.send(batch)

    def draw_preview(self, **opts):
        return self.call('extractor/v1/mix/draw-preview', dict(
            self.options, **{'source': 'wardrobe', 'seed': '0', **opts}))

    def draw_send(self, batch, **opts):
        return self.call('extractor/v1/mix/draw-submit',
                         {'preview_id': batch['preview_id'], 'confirm': True, **opts})

    @staticmethod
    def draw_item(body):
        return dict(body, text='sky ' + str(body['seed']), summary='蓝天', version='6.1.0', real_level=0)

    def test_generated_preview_freezes_draws_and_retains_preflight(self):
        with patch.object(self.mix.prompt_sources, 'preview', side_effect=self.draw_item) as draw:
            batch = self.draw_preview()
            self.assertEqual([j['positive'] for j in batch['jobs']], ['sky 0, watercolor', 'sky 1, watercolor'])
            self.assertEqual([j['sources']['prompt']['seed'] for j in batch['jobs']], [0, 1])
            self.new_client.assert_not_called()
            with self.assertRaises(self.error):
                self.send(batch)
            with self.assertRaises(self.error):
                self.draw_send(batch, confirm=False)
            batch['jobs'][0]['params']['caption'] = 'changed'
            result = self.draw_send(batch)
            self.assertEqual(result['queued'], 2)
            self.assertEqual(result['items'][0]['params']['caption'], 'sky 0, watercolor')
            self.assertEqual(draw.call_count, 2)
            self.assertEqual(self.history()[0]['sources']['prompt']['version'], '6.1.0')
            with self.assertRaisesRegex(self.error, '过期'):
                self.draw_send(batch)

    def test_generated_instance_switch_and_wrong_route(self):
        batch = self.preview()
        with self.assertRaisesRegex(self.error, '来源不同'):
            self.draw_send(batch)
        with patch.object(self.mix.prompt_sources, 'preview', side_effect=self.draw_item):
            batch = self.draw_preview()
        with patch.object(self.run_api, 'submission_target', return_value=('other', None)):
            with self.assertRaisesRegex(self.error, '实例已切换'):
                self.draw_send(batch)
        self.new_client.assert_not_called()

    def test_generated_switch_after_first_stops_remaining_jobs(self):
        original = self.run_api.submission_target()
        with patch.object(self.mix.prompt_sources, 'preview', side_effect=self.draw_item):
            batch = self.draw_preview()
        with patch.object(self.run_api, 'submission_target', return_value=original) as target:
            def switch(graph):
                target.return_value = ('other', 'http://127.0.0.1:8189')
                return 'first'
            self.client.submit.side_effect = switch
            result = self.draw_send(batch)
        self.assertEqual(result['queued'], 1)
        self.assertEqual(result['items'][1]['error'], 'stale_preview')
        self.client.submit.assert_called_once()
        self.assertTrue(all(c.kwargs['base_url'] == original[1] for c in self.new_client.call_args_list))

    def test_switch_during_final_validation_never_sends(self):
        batch = self.preview()
        original = self.run_api.submission_target()
        with patch.object(self.run_api, 'submission_target', return_value=original) as target:
            def switch(graph, *, client):
                self.assertIs(client, self.client)
                target.return_value = ('other', original[1])
            with patch.object(self.run_api, '_preflight', side_effect=switch):
                result = self.send(batch)
        self.assertEqual(result['queued'], 0)
        self.assertEqual(result['items'][0]['error'], 'stale_preview')
        self.client.submit.assert_not_called()

    def test_generated_graph_change_after_first_stops_remaining_jobs(self):
        with patch.object(self.mix.prompt_sources, 'preview', side_effect=self.draw_item):
            batch = self.draw_preview()
        def change(graph):
            self.graph['1']['inputs']['review_marker'] = 'changed'
            return 'first'
        self.client.submit.side_effect = change
        result = self.draw_send(batch)
        self.assertEqual(result['queued'], 1)
        self.assertEqual(result['items'][1]['error'], 'stale_preview')
        self.client.submit.assert_called_once()

    def test_generated_missing_lora_stops_entire_batch(self):
        with patch.object(self.mix.prompt_sources, 'preview', side_effect=self.draw_item):
            batch = self.draw_preview()
        self.loras.clear()
        with self.assertRaises(self.error) as err:
            self.draw_send(batch)
        self.assertEqual(err.exception.data['queued'], 0)
        self.client.submit.assert_not_called()
        row, = self.history(batch=batch['preview_id'])
        self.assertEqual(row['positive'], 'sky 0, watercolor')

    def test_generated_style_change_invalidates_preview(self):
        with patch.object(self.mix.prompt_sources, 'preview', side_effect=self.draw_item):
            batch = self.draw_preview()
        self.records[batch['jobs'][0]['style_asset']]['style']['positive'] = 'new'
        with self.assertRaisesRegex(self.error, '变化'):
            self.draw_send(batch)
        self.new_client.assert_not_called()

    def test_catalog_selection_is_shared_only_within_preview(self):
        def draw(body, *, directory_cache):
            self.assertEqual((body['character'], body['scene']), ('traveler', 'woods'))
            return dict(self.draw_item(body), selection={'scene': {'id': body['scene']}})

        with patch.object(self.mix.prompt_sources, 'preview', side_effect=draw) as fn:
            first = self.draw_preview(character='traveler', scene='woods')
            self.draw_preview(character='traveler', scene='woods')
            caches = [c.kwargs['directory_cache'] for c in fn.call_args_list]
            self.assertIs(caches[0], caches[1])
            self.assertIsNot(caches[0], caches[2])
            self.assertEqual(first['jobs'][0]['sources']['prompt']['selection']['scene']['id'], 'woods')
            with self.assertRaises(self.error):
                self.draw_preview(source='pool', pool='demo', scene='woods')
            self.assertEqual(fn.call_count, 4)

    def test_locked_multi_role_batch_preserves_server_draws(self):
        args = dict(characters=['scout', 'guide'], locks={'id': 'test', 'fields': ['time']},
                    weights={'sky': 1.5})

        def draw(body, *, directory_cache):
            for key, value in args.items():
                self.assertEqual(body[key], value)
            return dict(self.draw_item(body), selection=dict(locked={'time': 'dawn'}, weights=body['weights']))

        with patch.object(self.mix.prompt_sources, 'preview', side_effect=draw) as fn:
            batch = self.draw_preview(**args)
            self.assertEqual(self.draw_send(batch)['queued'], 2)
            self.assertEqual(fn.call_count, 2)
            self.assertEqual(self.history()[0]['sources']['prompt']['selection']['locked'], {'time': 'dawn'})
            for opts in (dict(source='pool', pool='p'), dict(tune=True), dict(weights_json='{}')):
                with self.assertRaises(self.error):
                    self.draw_preview(**args, **opts)

    def test_generated_no_style_without_intake(self):
        with patch.object(self.mix.prompt_sources, 'preview', side_effect=self.draw_item) as draw:
            batch = self.draw_preview(source='pool', pool='demo', no_style=True)
        self.assertEqual(draw.call_args.args[0]['pool'], 'demo')
        self.assertEqual(batch['jobs'][0]['params']['caption'], 'sky 0')
        self.assertNotIn('weights', batch['jobs'][0]['params'])
        self.assertIsNone(batch['jobs'][0]['style_asset'])
        self.source.target._source.assert_not_called()
        self.new_client.assert_not_called()

    def test_generated_duplicates_and_bounds(self):
        fixed = self.draw_item({'source': 'wardrobe', 'seed': 1})
        with patch.object(self.mix.prompt_sources, 'preview', return_value=fixed) as draw:
            for opts in ({'seed': '-1'}, {'seed': '9007199254740992'}, {'count': 51}, {'source': 'url'}):
                with self.assertRaises(self.error):
                    self.draw_preview(**opts)
            draw.assert_not_called()
            with self.assertRaisesRegex(self.error, '只抽到 1'):
                self.draw_preview()
            self.assertEqual(draw.call_count, 8)
            self.assertEqual(len(self.draw_preview(unique=False)['jobs']), 2)
        self.new_client.assert_not_called()

    def test_draw_routes_are_local_only(self):
        for path in ('draw-preview', 'draw-submit'):
            fn = self.routes['POST', '/api/extractor/v1/mix/' + path]
            self.assertTrue(fn.local_browser_only and fn.no_store)
            for role, peer in [('viewer', 'localhost'), ('admin', '203.0.113.3')]:
                with self.plugins.request_context(role, peer), self.assertRaisesRegex(self.error, '本机管理员'):
                    fn({}, {})


    def test_offline_preview_and_text_style(self):
        self.assertEqual(self.preview()['jobs'], self.preview()['jobs'])
        for item in (self.records[2], self.records[3]):
            item['style'] = {'positive': 'pencil', 'negative': 'blur', 'sampler': {'steps': 12}}
        batch = self.preview()
        self.assertEqual(batch['seed'], self.options['seed'])
        for job in batch['jobs']:
            self.assertEqual(job['params']['caption'], 'garden, pencil')
            self.assertEqual(job['params']['avoid'], 'blur')
            self.assertEqual(job['params']['weights'], [])
        self.assertNotEqual(batch['jobs'][0]['params']['noise'], batch['jobs'][1]['params']['noise'])
        with self.assertRaisesRegex(self.error, 'LoRA'):
            self.preview(include_style_text=False)
        self.assertEqual(self.history(), [])
        self.new_client.assert_not_called()
        self.models[:] = ['old.safetensors']
        self.loras.clear()
        self.assertEqual(self.send(batch)['queued'], 2)

    def test_second_lora_missing_queues_nothing(self):
        batch = self.preview()
        missing = batch['jobs'][1]['params']['weights'][0]['name']
        self.loras.remove('pkg/' + missing + '.safetensors')
        self.rejected(batch, 'LoRA.*' + missing, 2)
        self.client.object_info_for.assert_called_once()
        self.assertTrue(self.client.object_info_for.call_args.kwargs['refresh'])

    def test_confirmation_refreshes_node_choices_and_detects_http_failure(self):
        from agentbridge.comfy import ComfyClient
        from unittest.mock import Mock
        client = object.__new__(ComfyClient)
        client.base_url = 'http://127.0.0.1:1'
        client._session = Mock()
        client._session.get.return_value.status_code = 503
        self.assertFalse(client.alive())
        old, current = {'SyntheticInventory': {'model': ['old']}}, {'SyntheticInventory': {'model': []}}
        client.get = Mock(side_effect=[old, current])
        key = ['SyntheticInventory']
        self.assertEqual(client.object_info_for(key, refresh=True), old)
        self.assertEqual(client.object_info_for(key), old)
        self.assertEqual(client.object_info_for(key, refresh=True), current)
        self.assertEqual(client.object_info_for(key), current)
        self.assertEqual(client.get.call_count, 2)

    def test_missing_model_empty_inventory_and_unavailable_upstream(self):
        self.models[:] = ['other.safetensors']
        self.rejected(self.preview(), '缺少模型.*Base')
        self.models.clear()
        self.rejected(self.preview(), '清单为空')
        self.client.alive.return_value = False
        self.rejected(self.preview(), '离线')

    def test_fixed_model_and_vae_checked_on_actual_graph(self):
        self.spec['fields'].pop()
        self.rejected(self.preview(), 'old.safetensors')
        self.models.append('old.safetensors')
        self.rejected(self.preview(), '画风模型 Base')
        self.graph['3']['inputs']['ckpt_name'] = self.models[0]
        self.graph['4'] = {'class_type': 'VAELoader', 'inputs': {'vae_name': 'absent.pt'}}
        self.info['VAELoader'] = {'input': {'optional': {'vae_name': [['available.pt']]}}}
        self.rejected(self.preview(), 'absent.pt')

    def test_manager_resolution_and_missing_manifest(self):
        self.loras.extend(['other/Blue.safetensors', 'other/Red.safetensors'])
        self.rejected(self.preview(), '同名LoRA')
        self.info.pop('LoraLoader')
        self.client.get.return_value = []
        self.rejected(self.preview(), 'LoRA清单')
        self.client.get.return_value = self.loras[:2]
        self.assertEqual(self.send(self.preview())['queued'], 2)
        self.client.get.assert_called_with('/models/loras')
        self.assertEqual(self.client.get.call_count, 2)

    def test_native_chain_and_real_submitter_keep_zero_clip(self):
        self.spec['fields'][-2]['input'] = 'lora_name'
        self.graph['2'] = {'class_type': 'LoraLoader', 'inputs': {'model': ['3', 0], 'clip': ['3', 1]}}
        batch = self.preview(include_style_text=False)
        self.new_client.assert_not_called()
        result = self.send(batch)
        self.assertEqual(result['queued'], 2)
        for i, call in enumerate(self.client.submit.call_args_list):
            graph = call.args[0]
            slot = graph['ab_lora_1_1']['inputs']
            self.assertEqual((slot['strength_model'], slot['strength_clip']), (0.75, 0.0))
            self.assertIn(slot['lora_name'], self.loras)
            self.assertEqual(graph['3']['inputs']['ckpt_name'], self.models[0])
            self.assertEqual(graph['1']['inputs']['positive'], 'garden')
            self.assertEqual(result['items'][i]['params']['weights'][0]['name'], slot['lora_name'])

    def test_unmapped_lora_and_invalid_late_node_parameter(self):
        self.spec['fields'][-2]['input'] = 'lora_name'
        self.rejected(self.preview(), '未落到工作流')
        self.spec['fields'][-2]['input'] = 'loras'
        last = self.preview()['jobs'][1]['style_asset']
        self.records[last]['style']['sampler']['steps'] = 51
        self.rejected(self.preview(), 'steps', 2)

    def test_submit_failure_and_read_history(self):
        batch = self.preview()
        self.client.submit.side_effect = ['first', self.error('comfy_http', 'upstream stopped')]
        sent = self.send(batch)
        self.assertEqual(sent['queued'], 1)
        rows = self.history(batch=sent['batch'])
        self.assertEqual(rows, sent['items'][::-1])
        self.assertEqual((rows[0]['position'], rows[0]['error']), (2, 'comfy_http'))
        self.assertEqual(rows[1]['prompt_id'], 'first')
        self.assertEqual(rows[1]['params']['weights'][0]['clipStrength'], 0.0)
        self.assertEqual(rows[1]['sources']['style']['library'], 's')
        self.assertEqual(rows[1]['sources']['style']['tag'], 'cool')
        self.assertEqual(rows[1]['sources']['prompt']['collections'], ['p'])
        self.assertEqual(rows[1]['seed'], self.options['seed'])
        self.assertEqual(self.history(limit=1), rows[:1])
        self.assertEqual(self.history(batch='another'), [])
        log = self.home / '.state/extractor/mix-history.jsonl'
        with log.open('ab') as stream:
            stream.write(b'not JSON\n{"batch":"old","position":1,"status":"queued"}\n\xff')
        self.assertEqual(self.history()[0]['batch'], 'old')
        with self.plugins.request_context('viewer', '127.0.0.1'), self.assertRaisesRegex(self.error, '管理员'):
            self.history()

    def test_confirmation_remote_expiry_and_drift(self):
        batch = self.preview()
        with self.assertRaisesRegex(self.error, '确认'):
            self.send(batch, confirm=1)
        with self.plugins.request_context('admin', '::1'), self.assertRaisesRegex(self.error, '过期'):
            self.send(batch)
        with patch.object(self.mix.time, 'monotonic', return_value=float('inf')), self.assertRaisesRegex(self.error, '过期'):
            self.send(batch)
        batch = self.preview()
        self.records[1]['prompt']['positive'] = 'changed'
        with self.assertRaisesRegex(self.error, '变化'):
            self.send(batch)
        batch = self.preview()
        self.graph['1']['inputs']['extra'] = 'changed'
        with self.assertRaisesRegex(self.error, '变化'):
            self.send(batch)
        self.new_client.assert_not_called()

    def test_settings_can_clear_text_and_reset_empty_page_size(self):
        self.call('extractor/v1/settings', {'scan_dirs': 'one;two', 'default_workflow': 'demo',
                                            'default_aspect': '1:1', 'page_size': 80})
        row = self.call('extractor/v1/settings')
        self.assertEqual(row['scan_dirs'], 'one\ntwo')
        self.assertEqual(row['page_size'], 80)
        saved = self.call('extractor/v1/settings', {
            'scan_dirs': '', 'default_workflow': '', 'default_aspect': '', 'page_size': None,
        })
        self.assertEqual(saved['scan_dirs'], '')
        self.assertEqual(saved['default_workflow'], '')
        self.assertEqual(saved['default_aspect'], '')
        self.assertEqual(saved['page_size'], 50)
        row = self.call('extractor/v1/settings')
        self.assertEqual(row['scan_dirs'], '')
        self.assertEqual(row['page_size'], 50)

    def test_style_random_real_index_and_old_prompt_provider(self):
        self.source.stop()
        self.call('intake/settings', {'legacy_write': False})
        sources = self.call('extractor/v1/mix/sources')['libraries']
        library = next(row['id'] for row in sources if row['type'] == 'style-md' and row.get('enabled', True))
        for n in (1, 2):
            result = self.call('intake/import', {'data_b64': base64.b64encode(picture(n)).decode(), 'targets': [library],
                                                 'tags': ['blue' if n == 1 else 'red']})
            self.assertTrue(result['results'][0]['ok'])
        cap = self.plugins.call_capability
        ids = lambda name: [item['plugin'] for item in self.plugins.capability_providers(name)]
        self.assertEqual(ids('style.random'), ['extractor'])
        self.assertEqual(ids('prompt.random'), ['prompt'])
        options = {'seed': '0', 'tag': 'blue', 'collection': library}
        with patch.object(self.plugins, 'call_capability', wraps=cap) as calls:
            item = cap('style.random', options, plugin='extractor')['result']
            self.assertEqual([c.kwargs['plugin'] for c in calls.call_args_list], ['intake', 'intake'])
            self.assertTrue(all(c.args[0] == 'asset.source' for c in calls.call_args_list))
        self.assertEqual(item['style']['groups'][0]['loras'][0]['clip_weight'], 0.5)
        self.assertNotIn('prompt', item['items'][0])
        self.assertEqual(item['tags'], ['blue'])
        self.assertEqual(item, cap('style.random', options, plugin='extractor')['result'])
        draw = cap('style.random', {'count': 2, 'seed': 0}, plugin='extractor')['result']
        self.assertEqual(len({row['id'] for row in draw['items']}), 2)
        with self.assertRaisesRegex(self.error, '只有'):
            cap('style.random', dict(options, count=2), plugin='extractor')
        with self.plugins.request_context('viewer', 'localhost'), self.assertRaises(self.error):
            cap('style.random', options, plugin='extractor')
        self.call('intake/assets', {'action': 'trash', 'id': item['style_asset']})
        with self.assertRaisesRegex(self.error, '没有可抽取'):
            cap('style.random', options, plugin='extractor')
        self.new_client.assert_not_called()


if __name__ == '__main__':
    unittest.main()
