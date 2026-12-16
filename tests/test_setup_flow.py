"""Offline unit tests for setup detection, field inference, registration and upload."""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'py')]
from agentbridge import config, plugins, registry
from agentbridge.output import CliError
from agentbridge.services import setup


def load_plugin_web_api(name: str, plugin: str):
    path = ROOT / 'plugins' / plugin / 'web_api.py'
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeWeb:
    timeout = 2.0

    def ok(self, data):
        return 200, {'ok': True, 'data': data, 'error': None}

    def err(self, code, message, hint='', status=400):
        return status, {'ok': False, 'data': None,
                        'error': {'code': code, 'message': message, 'hint': hint}}


class SetupFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.setup_web_api = load_plugin_web_api('agentbridge_setup_web_api_test', 'setup')
        cls.workflow_web_api = load_plugin_web_api('agentbridge_workflow_web_api_test', 'workflow')
        cls._network = patch.object(
            socket.socket, 'connect', side_effect=AssertionError('network disabled')
        )
        cls._network.start()
        cls.addClassCleanup(cls._network.stop)

    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.base = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix='bs-setup-flow-')))
        self.home = self.base / 'home'
        self.home.mkdir()
        self.app = self.base / 'app'
        self.app.mkdir()
        env = {
            'AGENT_BRIDGE_ROOT': str(self.app),
            'AGENT_BRIDGE_HOME': str(self.app),
            'TAG_LIBRARY_HOME': str(self.app),
            'HOME': str(self.home),
            'USERPROFILE': str(self.home),
            'OneDrive': '',
            'OneDriveConsumer': '',
            'OneDriveCommercial': '',
            'COMFYUI_DIR': '',
            'COMFY_DIR': '',
        }
        self.stack.enter_context(patch.dict(os.environ, env))
        self.stack.enter_context(patch.object(config, 'ROOT', self.app))
        self.stack.enter_context(patch.object(config, '_data_root', None))
        self.stack.enter_context(patch.object(config, '_cache', None))
        self.stack.enter_context(patch.object(config, '_active_path', None))
        self.stack.enter_context(patch.object(config, 'CONFIG_PATH', self.app / 'config.json'))
        self.stack.enter_context(patch.object(registry, '_cache', None))
        self.stack.enter_context(patch.object(registry, '_errors', []))
        self.stack.enter_context(patch.object(setup, '_scan_cache', {}))

    def test_detect_comfy_finds_nested_downloads_and_onedrive(self):
        target = (self.home / 'Downloads' / 'ComfyUI_windows_portable_nvidia'
                  / 'ComfyUI_windows_portable' / 'ComfyUI')
        (target / 'comfy').mkdir(parents=True)
        (target / 'main.py').write_text('# comfy\n', encoding='utf-8')
        one = self.home / 'OneDrive' / 'Desktop' / 'ComfyUI'
        (one / 'comfy').mkdir(parents=True)
        (one / 'main.py').write_text('# comfy\n', encoding='utf-8')
        with patch.object(setup, '_scan_drive_comfy_dirs'):
            found = setup.detect_comfy()
        found_keys = {os.path.normcase(str(Path(d['path']).resolve())): d for d in found}
        for expected in (target, one):
            key = os.path.normcase(str(expected.resolve()))
            self.assertIn(key, found_keys)
            self.assertEqual(found_keys[key]['source'], '用户目录扫描')
        keys = [os.path.normcase(str(Path(d['path']).resolve())) for d in found]
        self.assertEqual(len(keys), len(set(keys)))

    def test_auto_id_and_offline_setup_save(self):
        self.assertEqual(setup._auto_workflow_id('foo.api'), 'foo')
        self.assertEqual(setup._auto_workflow_id('my.raw'), 'my')
        self.assertTrue(registry.valid_id(setup._auto_workflow_id('CON')))
        res = setup.save_setup({'comfy_dir': '', 'lora_dir': '', 'lora_loader': ''})
        self.assertEqual(res['comfy_dir'], '')
        with self.assertRaises(CliError):
            setup.save_setup({'comfy_dir': '', 'workflows': [{'path': 'x.json'}]})

    def test_auto_fields_traverses_conditioning_and_reroute(self):
        graph = {
            '1': {'class_type': 'KSampler', 'inputs': {
                'positive': ['20', 0], 'negative': ['21', 0],
                'seed': 1, 'steps': 20, 'cfg': 7.0,
                'sampler_name': 'euler', 'scheduler': 'normal'}},
            '3': {'class_type': 'CLIPTextEncode', 'inputs': {'text': 'sun'}},
            '4': {'class_type': 'CLIPTextEncode', 'inputs': {'text': 'fog'}},
            '41': {'class_type': 'CLIPTextEncode', 'inputs': {'text': 'alt'}},
            '20': {'class_type': 'ConditioningCombine', 'inputs': {
                'conditioning_1': ['30', 0], 'conditioning_2': ['40', 0]}},
            '30': {'class_type': 'Reroute', 'inputs': {'input': ['3', 0], 'loop': ['20', 0]}},
            '40': {'class_type': 'Reroute', 'inputs': {'input': ['41', 0]}},
            '21': {'class_type': 'ConditioningConcat', 'inputs': {
                'conditioning_1': ['31', 0]}},
            '31': {'class_type': 'Reroute', 'inputs': {'input': ['4', 0]}},
        }
        auto = setup.auto_fields(graph)
        self.assertEqual(auto['prompt_slot'], 'positive')
        fields = {f['key']: f for f in auto['fields']}
        self.assertEqual((fields['positive']['node'], fields['positive']['input'],
                          fields['positive']['type']), ('3', 'text', 'textarea'))
        self.assertEqual((fields['negative']['node'], fields['negative']['input'],
                          fields['negative']['type']), ('4', 'text', 'textarea'))
        self.assertTrue(any('上游' in n for n in auto['notes']))

    def test_auto_fields_infers_video_workflow_controls(self):
        graph = {
            '1': {'class_type': 'VHS_LoadVideo', 'inputs': {
                'video': 'in.mp4', 'force_rate': 12, 'force_size': 'Disabled',
                'custom_width': 512, 'custom_height': 512, 'frame_load_cap': 16,
                'skip_first_frames': 0, 'select_every_nth': 1}},
            '2': {'class_type': 'VHS_VideoCombine', 'inputs': {
                'images': ['1', 0], 'frame_rate': 12, 'format': 'video/h264-mp4',
                'filename_prefix': 'out', 'loop_count': 0, 'pingpong': False, 'crf': 19}},
        }
        auto = setup.auto_fields(graph)
        fields = {f['key']: f for f in auto['fields']}
        for key in ('video', 'force_rate', 'force_size', 'custom_width', 'custom_height',
                    'frame_load_cap', 'skip_first_frames', 'select_every_nth',
                    'frame_rate', 'format', 'filename_prefix', 'loop_count', 'pingpong', 'crf'):
            self.assertIn(key, fields)
        self.assertEqual((fields['video']['node'], fields['video']['type']), ('1', 'text'))
        self.assertEqual(fields['force_rate']['type'], 'float')
        self.assertEqual(fields['frame_rate']['type'], 'float')
        self.assertEqual(fields['pingpong']['type'], 'bool')
        self.assertEqual(fields['crf']['node'], '2')

    def test_scan_registered_matches_custom_id_by_source_path(self):
        comfy = self.base / 'ComfyUI'
        (comfy / 'comfy').mkdir(parents=True)
        (comfy / 'main.py').write_text('#\n', encoding='utf-8')
        wf_dir = comfy / 'user' / 'default' / 'workflows'
        wf_dir.mkdir(parents=True)
        src = wf_dir / 'my_flow.json'
        src.write_text(json.dumps({'nodes': [], 'links': []}), encoding='utf-8')
        (self.app / 'tools').mkdir()
        (self.app / 'tools' / 'ui2api.py').write_text('# stub\n', encoding='utf-8')
        api_graph = {
            '1': {'class_type': 'CLIPTextEncode', 'inputs': {'text': 'hi'}},
            '2': {'class_type': 'KSampler', 'inputs': {
                'positive': ['1', 0], 'negative': ['1', 0],
                'seed': 1, 'steps': 20, 'cfg': 7.0,
                'sampler_name': 'euler', 'scheduler': 'normal'}},
        }

        def fake_run(cmd, **kwargs):
            Path(cmd[-1]).write_text(json.dumps(api_graph), encoding='utf-8')
            return SimpleNamespace(returncode=0, stdout='', stderr='')

        with patch.object(setup.subprocess, 'run', side_effect=fake_run):
            res = setup.import_one(src, wf_id='custom-id', allow_external=True)
        self.assertEqual(res['id'], 'custom-id')
        spec = registry.load_all(refresh=True)['custom-id']
        self.assertEqual(spec['source_path'], str(src.resolve()))

        # A second workflow whose source_path uses Windows-style separator/case variants.
        src2 = wf_dir / 'other_case.json'
        src2.write_text(json.dumps({'nodes': []}), encoding='utf-8')
        source2 = str(src2.resolve())
        if os.name == 'nt':
            source2 = source2.replace('\\', '/').upper()
        wf_root = self.app / 'workflows'
        wf_root.mkdir(exist_ok=True)
        (wf_root / 'case-id.json').write_text(json.dumps({
            'id': 'case-id', 'name': 'Case', 'api_file': 'case-id.api.json',
            'prompt_slot': None, 'fields': [], 'defaults': {},
            'source_path': source2,
        }), encoding='utf-8')
        (wf_root / 'case-id.api.json').write_text(json.dumps(api_graph), encoding='utf-8')
        registry.load_all(refresh=True)

        other = wf_dir / 'unregistered.json'
        other.write_text(json.dumps({'nodes': []}), encoding='utf-8')
        report = setup.scan_workflows_report(str(comfy))
        by_name = {item['name']: item for item in report['items']}
        self.assertTrue(by_name['my_flow']['registered'])
        self.assertEqual(by_name['my_flow']['registered_id'], 'custom-id')
        self.assertTrue(by_name['other_case']['registered'])
        self.assertEqual(by_name['other_case']['registered_id'], 'case-id')
        self.assertFalse(by_name['unregistered']['registered'])
        self.assertIsNone(by_name['unregistered']['registered_id'])

    def test_import_upload_validation_and_temp_cleanup(self):
        self.assertEqual(setup.MAX_WORKFLOW_BYTES, 20 * 1024 * 1024)
        calls = []

        def fake_import(path, **kwargs):
            p = Path(path)
            self.assertTrue(p.is_file())
            calls.append((p, p.read_text(encoding='utf-8'), kwargs))
            return {'id': kwargs.get('wf_id'), 'path': str(p)}

        tmp_dir = config.state_dir('workflow_store') / 'tmp'
        with patch.object(setup, 'import_one', side_effect=fake_import):
            res = setup.import_upload('{"nodes": []}', filename='My Flow')
        self.assertEqual(res['id'], 'My_Flow')
        temp_path, content, kwargs = calls[-1]
        self.assertEqual(content, '{"nodes": []}')
        self.assertEqual(kwargs['wf_id'], 'My_Flow')
        self.assertEqual(kwargs['name'], 'My Flow')
        self.assertTrue(kwargs['allow_external'])
        self.assertEqual(kwargs.get('source_path'), '')
        self.assertFalse(temp_path.exists())
        self.assertEqual(list(tmp_dir.glob('*.json')), [])

        with patch.object(setup, 'import_one', side_effect=fake_import):
            res = setup.import_upload('{"nodes": []}', filename=None)
        self.assertEqual(res['id'], 'workflow')
        self.assertEqual(calls[-1][2]['name'], 'workflow')
        self.assertFalse(calls[-1][0].exists())

        for text, filename in (
            (b'not text', 'a.json'),
            ('{}', '../../evil.json'),
            ('{}', 'evil.txt'),
            ('{}', 'bad\nname.json'),
        ):
            with self.subTest(filename=filename):
                with self.assertRaises(CliError) as error:
                    setup.import_upload(text, filename=filename)
                self.assertEqual(error.exception.code, 'bad_param')

        too_big = 'x' * (setup.MAX_WORKFLOW_BYTES + 1)
        with self.assertRaises(CliError) as error:
            setup.import_upload(too_big, filename='big.json')
        self.assertEqual(error.exception.code, 'bad_param')
        self.assertEqual(list(tmp_dir.glob('*.json')), [])

        with patch.object(setup, 'import_one',
                          side_effect=CliError('convert_failed', 'boom')):
            with self.assertRaises(CliError):
                setup.import_upload('{"nodes": []}', filename='broken.json')
        self.assertEqual(list(tmp_dir.glob('*.json')), [])

    def test_api_setup_scan_uses_detected_dir_when_comfy_empty(self):
        api = self.setup_web_api
        detected = str(self.base / 'DetectedComfyUI')
        explicit = str(self.base / 'ExplicitComfyUI')
        scans = []

        class ScanWeb(FakeWeb):
            def __init__(self, comfy=''):
                self.comfy = comfy

            def first(self, q, key):
                return self.comfy if key == 'comfy_dir' else ''

            def upstream(self, fn):
                return []

        def report(d):
            scans.append(('workflows', d))
            return {'items': [{'path': 'x.json'}], 'truncated': False,
                    'scanned': 1, 'limit': 2000, 'read_bytes': 10, 'cached': False}

        def loras(d):
            scans.append(('loras', d))
            return {'exists': True, 'path': 'x', 'count': 1, 'dirs': []}

        with patch.object(setup, 'detect_comfy', return_value=[{'path': detected, 'source': '磁盘扫描'}]), \
                patch.object(setup, 'scan_workflows_report', side_effect=report), \
                patch.object(setup, 'scan_loras', side_effect=loras), \
                plugins.request_context('admin', '127.0.0.1'):
            status, body = api.api_setup_scan(ScanWeb(), {})
        self.assertEqual(status, 200)
        self.assertEqual(scans, [('workflows', detected), ('loras', detected)])
        self.assertEqual([d['path'] for d in body['data']['comfy_dirs']], [detected])
        self.assertEqual(body['data']['workflows'], [{'path': 'x.json'}])
        self.assertEqual(body['data']['loras']['count'], 1)

        scans.clear()
        with patch.object(setup, 'detect_comfy') as detect, \
                patch.object(setup, 'scan_workflows_report', side_effect=report), \
                patch.object(setup, 'scan_loras', side_effect=loras), \
                plugins.request_context('admin', '127.0.0.1'):
            status, body = api.api_setup_scan(ScanWeb(explicit), {})
        self.assertEqual(status, 200)
        detect.assert_not_called()
        self.assertEqual(scans, [('workflows', explicit), ('loras', explicit)])
        self.assertEqual(body['data']['comfy_dirs'][0]['source'], 'specified')

        scans.clear()
        with patch.object(setup, 'detect_comfy', return_value=[]), \
                patch.object(setup, 'scan_workflows_report', side_effect=report), \
                patch.object(setup, 'scan_loras', side_effect=loras), \
                plugins.request_context('admin', '127.0.0.1'):
            status, body = api.api_setup_scan(ScanWeb(), {})
        self.assertEqual(status, 200)
        self.assertEqual(scans, [('workflows', None), ('loras', None)])
        self.assertEqual(body['data']['comfy_dirs'], [])

    def test_api_setup_import_text_rejects_non_loopback(self):
        api = self.setup_web_api
        web = FakeWeb()
        with patch.object(setup, 'import_upload') as upload:
            with plugins.request_context('admin', '192.0.2.1'):
                status, body = api.api_setup_import(
                    web, {}, {'text': '{"nodes": []}', 'filename': 'x.json'}
                )
            self.assertEqual(status, 403)
            self.assertEqual(body['error']['code'], 'forbidden')
            upload.assert_not_called()

        with patch.object(setup, 'import_upload', return_value={'id': 'x'}) as upload:
            with plugins.request_context('admin', '127.0.0.1'):
                status, body = api.api_setup_import(
                    web, {}, {'text': '{"nodes": []}', 'filename': 'x.json'}
                )
            self.assertEqual(status, 200)
            self.assertEqual(body['data'], {'id': 'x'})
            upload.assert_called_once()
            args, kwargs = upload.call_args
            self.assertEqual(args[0], '{"nodes": []}')
            self.assertEqual(kwargs['filename'], 'x.json')
            self.assertIsNone(kwargs['wf_id'])

    def test_workflow_api_options_error_is_reported_and_sanitized(self):
        api = self.workflow_web_api

        class BreakingClient:
            def __init__(self, timeout=None):
                pass

            def object_info_for(self, classes):
                raise CliError('comfy_down', '连不上 secret-local-comfy')

        detail = {
            'id': 'demo',
            'fields': [{'key': 'sampler', 'type': 'select',
                        'lookup': ['1', 'sampler_name'], 'options': []}],
        }

        class DetailWeb(FakeWeb):
            timeout = 2.0

            def first(self, q, key):
                return 'demo' if key == 'id' else ''

            def upstream(self, fn):
                return fn()

        with patch.object(api.registry, 'get', return_value={'id': 'demo'}), \
                patch.object(api.registry, 'describe', return_value=detail), \
                patch.object(api.registry, 'load_graph', return_value={
                    '1': {'class_type': 'KSampler', 'inputs': {}}}), \
                patch.object(api, 'ComfyClient', BreakingClient):
            status, data = api.api_workflows(DetailWeb(), {'id': ['demo']})
        self.assertEqual(status, 200)
        payload = data['data']
        self.assertEqual(payload['options_error'], 'ComfyUI 没在运行，下拉选项未刷新')
        self.assertTrue(payload['options_partial'])
        self.assertNotIn('secret', json.dumps(data, ensure_ascii=False))


if __name__ == '__main__':
    unittest.main()
