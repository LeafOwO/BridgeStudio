"""Offline queue tests: real adapters and ComfyClient codecs, scripted in-memory transport."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'py'))
from agentbridge import comfy, config, plugins
from agentbridge.output import CliError
from agentbridge.services import queue

PID = 'a-b-c-1234567890'
OTHER = PID + '0'
BASE = 'https://fake.invalid'


def node(cls, **values):
    return {'class_type': cls, 'inputs': values}


def snapshot(pending=(), running=()):
    return {'queue_pending': [[i, pid, {}] for i, pid in enumerate(pending)],
            'queue_running': [[i, pid, {}] for i, pid in enumerate(running)]}


def history(graph=None, **kwargs):
    return {PID: {'prompt': [0, PID, graph, {'extra_pnginfo': 'OMIT'}], **kwargs}}


class Transport:
    """No requests dependency, sockets, disk state, plugin discovery or web server."""
    ConnectionError = ConnectionError
    Timeout = TimeoutError

    def __init__(self):
        self.calls = []
        self.replies = []

    def Session(self):
        return self

    def _reply(self, method, url, body):
        self.calls.append((method, url.removeprefix(BASE), body))
        if not url.startswith(BASE + '/') or not self.replies:
            raise AssertionError('unexpected upstream call')
        reply = self.replies.pop(0)
        if callable(reply):
            reply = reply()
        if isinstance(reply, Exception):
            raise reply
        return types.SimpleNamespace(status_code=200, content=reply is not None, json=lambda: reply)

    def get(self, url, *, params, timeout, **kwargs):
        return self._reply('GET', url, params)

    def post(self, url, *, json, timeout, **kwargs):
        return self._reply('POST', url, json)

    @property
    def writes(self):
        return [call for call in self.calls if call[0] == 'POST']


class Jobs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = ROOT / 'plugins' / 'queue'
        spec = importlib.util.spec_from_file_location('_queue_test_plugin', root / 'plugin.py',
                                                     submodule_search_locations=[str(root)])
        module = importlib.util.module_from_spec(spec)
        modules = patch.dict(sys.modules, {spec.name: module})
        modules.start()
        cls.addClassCleanup(modules.stop)
        spec.loader.exec_module(module)
        with patch.object(config, 'state_dir', return_value=Path('unused')):
            cls.ctx = plugins.PluginContext('queue', root, {'name': 'queue'})
            module.setup(cls.ctx)
        cls.web = types.SimpleNamespace(first=lambda q, k: q.get(k, [''])[0], timeout=3,
                                       upstream=lambda fn: fn(), ok=lambda data: (200, {}, data),
                                       err=lambda code, msg, status=400: (status, {}, code),
                                       job_state=lambda pid: {'status': 'queued'})

    def setUp(self):
        self.up = Transport()
        for p in (patch.object(config, 'load', return_value={'comfy_url': BASE}),
                  patch.object(comfy, '_rq', return_value=self.up),
                  patch.object(plugins, 'discover', return_value=[self.ctx])):
            p.start()
            self.addCleanup(p.stop)

    def read(self, role='admin', query=None):
        with plugins.request_context(role):
            return self.ctx.web_handlers['api_job'](self.web, query if query is not None else
                                                    {'id': [PID], 'detail': ['1']})

    def route(self, body, query=None, role='admin'):
        method, path, handler = self.ctx._routes[0]
        self.assertEqual((method, path), ('POST', '/api/queue/cancel_pending'))
        with plugins.request_context(role):
            return plugins.call_route(handler, query or {}, body)

    def test_detail_admin_only_no_store_and_legacy_status_unchanged(self):
        for role in ('viewer', None):
            self.assertEqual(self.read(role)[0], 403)
        for query in ({'id': [PID, OTHER], 'detail': ['1']}, {'detail': ['1']},
                      {'id': [PID], 'detail': ['1', '1']}):
            self.assertEqual(self.read(query=query)[0], 400)
        self.assertFalse(self.up.calls)
        self.up.replies = [{}, history({}, status={'status_str': 'success'})]
        self.assertEqual(self.read('viewer', {'id': [PID]})[2], {'status': 'queued'})
        status, headers, result = self.read()
        self.assertEqual((status, result['status']), (200, 'done'))
        self.assertIn('no-store', headers['Cache-Control'])
        self.assertEqual(len(result['missing']), 6)

    def test_admin_capabilities_and_route_reject_viewer(self):
        with plugins.request_context('viewer'):
            for key, kind in [('queue.detail', 'inventory'), ('queue.cancel_pending', 'action')]:
                cap, = plugins.capability_providers(key)
                self.assertEqual((cap['kind'], cap['admin_only']), (kind, True))
                with self.assertRaises(CliError) as e:
                    plugins.call_capability(key, {'prompt_id': PID})
                self.assertEqual(e.exception.code, 'forbidden')
        with self.assertRaises(CliError) as e:
            self.route({'prompt_id': PID}, role='viewer')
        self.assertEqual(e.exception.code, 'forbidden')
        self.assertFalse(self.up.calls)

    def test_only_single_literal_id_before_any_upstream_io(self):
        for pid in (None, 1, True, '', ' '+PID, '../x', 'a?x', PID+'\n', [PID], 'a'*201, {}) :
            for operation in (queue.detail, queue.cancel_pending):
                with self.assertRaises(CliError) as e:
                    operation(pid)
                self.assertEqual(e.exception.code, 'bad_param')
        for body in ({}, {'id': PID}, {'prompt_id': PID, 'delete': [OTHER]}, {'prompt_id': [PID]}, [PID]):
            with self.assertRaises(CliError):
                self.route(body)
        with self.assertRaises(CliError):
            self.route({'prompt_id': PID}, {'prompt_id': [OTHER]})
        self.assertFalse(self.up.calls)

    def test_history_links_multiple_nodes_lora_and_exact_precision(self):
        graph = {
            '1': node('CLIPTextEncode', text='  A\nB '), '2': node('CLIPTextEncode', text='noise'),
            '3': node('CLIPTextEncodeSDXL', text_g='sky', text_l='clouds'),
            '4': node('ConditioningCombine', conditioning_1=['1', 0], conditioning_2=['3', 0]),
            '5': node('KSampler', positive=['4', 0], negative=['2', 0], seed=2**64-1,
                      sampler_name='euler', steps=24, cfg=4.5, scheduler='normal'),
            '6': node('KSamplerAdvanced', positive=['1', 0], noise_seed=['7', 0], denoise=0),
            '7': node('PrimitiveInt', value=2**53+1), '8': node('CheckpointLoaderSimple', ckpt_name='a.safetensors'),
            '9': node('UNETLoader', unet_name='b.safetensors'),
            '10': node('LoraLoader', lora_name='foo.safetensors', strength_model=0, strength_clip=0.7),
            '11': node('Lora Loader (LoraManager)', loras=[{'name': 'bar', 'strength': -0.5, 'unknown': 'OMIT'}]),
            '12': node('EmptyLatentImage', width=768, height=1024),
            '13': node('CLIPTextEncode', text='unassigned'),
        }
        self.up.replies = [history(graph, status={'status_str': 'error', 'messages': [['execution_interrupted', {'txt': 'OMIT'}]]},
                                   outputs={'images': ['OMIT']})]
        with plugins.request_context('admin'):
            data = plugins.call_capability('queue.detail', {'prompt_id': PID})['result']
        self.assertEqual((data['source'], data['status'], data['missing']), ('history', 'cancelled', []))
        summary = data['summary']
        self.assertEqual([r['values'] for r in summary['positive']], [{'text': '  A\nB '}, {'text_g': 'sky'}, {'text_l': 'clouds'}])
        self.assertEqual(summary['negative'][0]['values'], {'text': 'noise'})
        self.assertEqual(summary['unassigned'][0]['node_id'], '13')
        self.assertEqual([r['values'] for r in summary['seeds']], [{'seed': '18446744073709551615'}, {'noise_seed': '9007199254740993'}])
        self.assertEqual(summary['loras'][0]['values']['strength_model'], '0')
        self.assertEqual(summary['parameters'][0]['values']['steps'], '24')
        self.assertEqual(len(summary['models']), 2)
        self.assertEqual(len(summary['loras']), 2)
        self.assertNotIn('OMIT', json.dumps(data))
        self.assertEqual(self.up.calls, [('GET', '/history/'+PID, None)])

    def test_queue_uses_exact_id_not_index_or_session(self):
        for running in (False, True):
            q = snapshot([OTHER]);q['queue_pending'][0][2] = {'7': node('Fake', seed=12345)}
            q['queue_running' if running else 'queue_pending'].append([9, PID, {'3': node('Fake', seed=0)}, 'OMIT'])
            self.up.replies = [{}, q]
            data = self.read()[2]
            self.assertEqual(data['status'], 'running' if running else 'queued')
            self.assertEqual(data['summary']['seeds'], [
                {'node_id': '3', 'class_type': 'Fake', 'values': {'seed': '0'}}])
            self.assertNotIn('OMIT', json.dumps(data))
            self.assertIn('negative', data['missing'])

    def test_media_unknown_payloads_cycles_and_size_caps(self):
        graph = {'1': node('KSampler', positive=['2', 0], negative=['3', 0], cfg=float('nan'),
                           seed={'graph': 'OMIT'}, images=['OMIT'], api_key='OMIT', arbitrary='OMIT'*100000),
                 '2': node('CLIPTextEncode', text='data:image/png;base64,OMIT'),
                 '3': node('ConditioningCombine', conditioning_1=['3', 0], conditioning_2=['4', 0]),
                 '4': node('CLIPTextEncode', text=['missing', 0]),
                 '5': node('UNETLoader', unet_name=str(ROOT / 'OMIT' / 'test.bin')),
                 '6': node('CLIPTextEncode', text='A'*5000),
                 '7': node('CLIPTextEncode', text='OMIT '*9000)}
        self.up.replies = [history(graph), history({str(i): node('RandomNoise', noise_seed=i) for i in range(3000)})]
        data = queue.detail(PID)
        self.assertTrue(data['limited'])
        self.assertNotIn('OMIT', json.dumps(data, allow_nan=False))
        self.assertEqual(data['summary']['negative'], [])
        self.assertFalse(data['summary']['unassigned'])
        data = queue.detail(PID)
        self.assertTrue(data['limited'])
        self.assertEqual(len(data['summary']['seeds']), 256)

    def test_projection_hides_absolute_paths_on_either_platform(self):
        windows = PureWindowsPath((ROOT.drive or 'X:') + '/', 'OMIT', 'test.bin')
        posix = PurePosixPath('/', 'OMIT', 'test.bin')
        self.assertTrue(windows.is_absolute() and posix.is_absolute())
        for value in (str(windows), windows.as_posix(), str(posix)):
            self.up.replies = [history({'1': node('UNETLoader', unet_name=value)})]
            result = queue.detail(PID)
            self.assertEqual(result['summary']['models'][0]['values']['unet_name'], '<hidden>')
            self.assertNotIn('OMIT', json.dumps(result))

    def test_detail_transition_missing_and_sanitized_error(self):
        self.up.replies = [{}, snapshot(), history(None), {}, snapshot(), {},
                           {PID: {'prompt': [0, OTHER, {}]}}, TimeoutError('OMIT'), {}, {'queue_pending': []}]
        self.assertEqual(queue.detail(PID)['source'], 'history')
        self.assertEqual(queue.detail(PID)['status'], 'unknown')
        for _ in range(3):
            with self.assertRaises(CliError) as e:
                queue.detail(PID)
            self.assertEqual(e.exception.code, 'job_detail_failed')
            self.assertNotIn('OMIT', str(e.exception))
        self.assertFalse(self.up.writes)

    def test_post_single_delete_with_reordered_neighbors(self):
        self.up.replies = [snapshot([OTHER, PID, 'third'], ['active']), None,
                           snapshot(['third', OTHER], ['active']), {}]
        result = self.route({'prompt_id': PID})
        self.assertEqual(result, {'prompt_id': PID, 'state': 'removed', 'phase': 'after', 'cancelled': True})
        self.assertEqual(self.up.calls, [('GET', '/queue', None), ('POST', '/queue', {'delete': [PID]}),
                                        ('GET', '/queue', None), ('GET', '/history/'+PID, None)])

    def test_no_delete_when_target_is_not_uniquely_pending(self):
        for replies, expected in [([snapshot([OTHER], [PID])], 'running'), ([snapshot(), history()], 'finished'),
                                  ([snapshot([OTHER]), {}], 'not_found'), ([snapshot([PID, PID])], 'uncertain'),
                                  ([snapshot([PID], [PID])], 'uncertain'), ([{'queue_pending': [[1, PID]]}], 'uncertain'),
                                  ([{'queue_pending': [None], 'queue_running': []}], 'uncertain'),
                                  ([TimeoutError('OMIT')], 'uncertain'), ([snapshot(), TimeoutError('OMIT')], 'uncertain')]:
            with self.subTest(state=expected):
                self.up.replies = replies
                data = queue.cancel_pending(PID)
                self.assertEqual((data['state'], data['phase'], data['cancelled']), (expected, 'before', False))
                self.assertNotIn('OMIT', json.dumps(data))
                self.assertFalse(self.up.replies)
        self.assertFalse(self.up.writes)

    def test_after_delete_race_timeout_without_replay(self):
        for replies, expected in [([None, snapshot([], [PID])], 'running'), ([None, snapshot(), history()], 'finished'),
                                  ([None, snapshot([PID])], 'pending'), ([None, {}], 'uncertain'),
                                  ([None, TimeoutError()], 'uncertain'), ([None, snapshot(), TimeoutError()], 'uncertain'),
                                  ([TimeoutError(), snapshot(), {}], 'uncertain'),
                                  ([TimeoutError(), snapshot([], [PID])], 'running')]:
            with self.subTest(state=expected), plugins.request_context('admin'):
                self.up.calls.clear()
                self.up.replies = [snapshot([PID, OTHER]), *replies]
                data = plugins.call_capability('queue.cancel_pending', {'prompt_id': PID})['result']
                self.assertEqual((data['state'], data['cancelled']), (expected, False))
                self.assertEqual(self.up.writes, [('POST', '/queue', {'delete': [PID]})])
                self.assertFalse(self.up.replies)

    def test_duplicate_inflight_and_release(self):
        nested = []
        def during_delete():
            nested.append(queue.cancel_pending(PID))
        self.up.replies = [snapshot([PID]), during_delete, snapshot(), {}, snapshot(), {}]
        self.assertTrue(queue.cancel_pending(PID)['cancelled'])
        self.assertEqual(nested[0]['phase'], 'in_flight')
        self.assertEqual(queue.cancel_pending(PID)['state'], 'not_found')
        self.assertEqual(len(self.up.writes), 1)


if __name__ == '__main__':
    unittest.main()
