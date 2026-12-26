"""Regression tests for LoRA stack weights and preset application (QA-005/006)."""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'py')]
from agentbridge import config, registry  # noqa: E402


def load_web_api(name: str, plugin: str):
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

    def first(self, q, key):
        value = (q or {}).get(key)
        if isinstance(value, list):
            return value[0] if value else ''
        return value or ''


class LoraPresetApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lora_api = load_web_api('agentbridge_lora_web_api_test', 'lora')
        cls.preset_api = load_web_api('agentbridge_preset_web_api_test', 'preset')

    def setUp(self):
        self._stack = contextlib.ExitStack()
        self.addCleanup(self._stack.close)
        base = Path(self._stack.enter_context(tempfile.TemporaryDirectory(prefix='bs-lora-api-')))
        self.home = base / 'home'
        self.home.mkdir()
        self.root = base / 'app'
        self.workflows = self.root / 'workflows'
        self.workflows.mkdir(parents=True)
        env = {'AGENT_BRIDGE_ROOT': str(self.root), 'AGENT_BRIDGE_HOME': str(self.home),
               'TAG_LIBRARY_HOME': str(self.home)}
        self._stack.enter_context(patch.dict(os.environ, env))
        for target, attr, value in (
            (config, 'ROOT', self.root),
            (config, '_data_root', None),
            (config, '_cache', None),
            (config, '_active_path', None),
            (config, 'CONFIG_PATH', self.home / 'config.json'),
            (registry, '_cache', None),
            (registry, '_errors', []),
        ):
            self._stack.enter_context(patch.object(target, attr, value))
        self._stack.enter_context(contextlib.suppress(Exception))
        self.addCleanup(self._reset_caches)
        (self.workflows / 'demo.api.json').write_text(
            json.dumps({'1': {'class_type': 'Fake', 'inputs': {}}}), encoding='utf-8')
        spec = {
            'id': 'demo',
            'name': 'Demo',
            'api_file': 'demo.api.json',
            'prompt_slot': 'positive',
            'fields': [
                {'key': 'positive', 'label': '正向', 'node': '1', 'input': 'text', 'type': 'textarea'},
                {'key': 'negative', 'label': '反向', 'node': '2', 'input': 'text', 'type': 'textarea'},
                {'key': 'test_prefix', 'label': '前缀', 'node': '3', 'input': 'prefix', 'type': 'text'},
                {'key': 'lora_stack', 'label': 'LoRA 栈', 'node': '4', 'input': 'loras', 'type': 'loras'},
            ],
            'defaults': {
                'positive': 'old positive',
                'negative': 'old negative',
                'test_prefix': 'BridgeStudioTest/empty',
                'lora_stack': [
                    {'name': 'BNN3d_c1-st3000', 'strength': 0.8, 'clipStrength': 0.3, 'active': True}
                ],
            },
        }
        (self.workflows / 'demo.json').write_text(json.dumps(spec), encoding='utf-8')
        registry.load_all(refresh=True)

    def _reset_caches(self):
        registry.load_all(refresh=True)

    def lora(self, body):
        return self.lora_api.api_lora_set(FakeWeb(), {}, body)

    def saved_spec(self):
        registry.load_all(refresh=True)
        return json.loads((self.workflows / 'demo.json').read_text(encoding='utf-8'))

    def stack(self):
        return self.saved_spec()['defaults']['lora_stack']

    def test_local_discovery_survives_stale_manager_and_rescans(self):
        from agentbridge.services import lora
        root = self.home / 'loras'
        for folder in ('a', 'b'):
            (root / folder).mkdir(parents=True)
            (root / folder / 'same.safetensors').touch()
        row = dict(name='same', rel='a/same.safetensors', favorite=True)
        with patch.object(config, 'lora_dir', return_value=root), \
                patch.object(lora, 'manager_available', return_value=True) as probe, \
                patch.object(lora, 'manager_loras', return_value={'items': [row]}) as manager:
            self.assertEqual(len(lora.scan_loras()), 2)
            (root / 'fresh.pt').touch()
            self.assertEqual(len(lora.scan_loras()), 3)
            self.assertEqual(lora.scan_loras(source='manager'), [row])
            manager.return_value = {'items': []}
            self.assertEqual(len(lora.scan_loras()), 3)
            manager.side_effect = TimeoutError()
            self.assertEqual(len(lora.scan_loras()), 3)
            probe.reset_mock()
            with patch.object(config, 'load', return_value={'lora_manager': False}):
                self.assertEqual(len(lora.scan_loras()), 3)
                probe.assert_not_called()

    def test_inventory_filters_before_paging(self):
        from agentbridge.services import lora
        rows = [dict(name=str(i), rel=f'folder/{i}.pt', favorite=i==301) for i in range(302)]
        with patch.object(lora, 'scan_loras', return_value=rows), \
                patch.object(lora, 'manager_available', return_value=False):
            def page(**q):
                return self.lora_api.api_lora_list(FakeWeb(), q)[1]['data']
            self.assertEqual(page(offset='300', limit='2')['items'], rows[300:])
            self.assertEqual(page(favorites='1')['items'], rows[-1:])
            self.assertEqual(page(grep='folder/301')['items'], rows[-1:])

    def test_api_lora_exposes_clip_strength_and_stack_preserves_it(self):
        status, payload = self.lora_api.api_lora(FakeWeb(), {'wf': ['demo']})
        self.assertEqual(status, 200)
        item = payload['data']['items'][0]
        self.assertEqual(item['name'], 'BNN3d_c1-st3000')
        self.assertAlmostEqual(float(item['strength']), 0.8)
        self.assertAlmostEqual(float(item['clipStrength']), 0.3)

        status, _ = self.lora({
            'workflow': 'demo', 'action': 'stack',
            'items': [{'name': 'BNN3d_c1-st3000', 'strength': 0.8, 'clipStrength': 0.3, 'active': False}],
        })
        self.assertEqual(status, 200)
        row = self.stack()[0]
        self.assertAlmostEqual(float(row['strength']), 0.8)
        self.assertAlmostEqual(float(row['clipStrength']), 0.3)
        self.assertIs(row['active'], False)

        # Legacy clients that omit clipStrength must not replace the stored CLIP weight.
        status, _ = self.lora({
            'workflow': 'demo', 'action': 'stack',
            'items': [{'name': 'BNN3d_c1-st3000', 'strength': 0.9, 'active': True}],
        })
        self.assertEqual(status, 200)
        row = self.stack()[0]
        self.assertAlmostEqual(float(row['strength']), 0.9)
        self.assertAlmostEqual(float(row['clipStrength']), 0.3)

        status, _ = self.lora({
            'workflow': 'demo', 'action': 'stack',
            'items': [{'name': 'BNN3d_c1-st3000', 'strength': 0.9, 'clipStrength': 0.55}],
        })
        self.assertEqual(status, 200)
        self.assertAlmostEqual(float(self.stack()[0]['clipStrength']), 0.55)

    def test_add_preserves_existing_clip_and_defaults_new_entries_to_strength(self):
        status, _ = self.lora({'workflow': 'demo', 'action': 'add',
                               'name': 'BNN3d_c1-st3000', 'strength': 0.6})
        self.assertEqual(status, 200)
        row = self.stack()[0]
        self.assertAlmostEqual(float(row['strength']), 0.6)
        self.assertAlmostEqual(float(row['clipStrength']), 0.3)

        status, _ = self.lora({'workflow': 'demo', 'action': 'add', 'name': 'other', 'strength': 0.7})
        self.assertEqual(status, 200)
        rows = {x['name']: x for x in self.stack()}
        self.assertAlmostEqual(float(rows['other']['clipStrength']), 0.7)

        status, _ = self.lora({'workflow': 'demo', 'action': 'add',
                               'name': 'BNN3d_c1-st3000', 'strength': 0.6, 'clipStrength': 0.4})
        self.assertEqual(status, 200)
        rows = {x['name']: x for x in self.stack()}
        self.assertAlmostEqual(float(rows['BNN3d_c1-st3000']['clipStrength']), 0.4)

    def test_invalid_weights_return_bad_param_not_500(self):
        before = (self.workflows / 'demo.json').read_text(encoding='utf-8')
        bad_bodies = [
            {'workflow': 'demo', 'action': 'stack', 'items': 'nope'},
            {'workflow': 'demo', 'action': 'stack', 'items': ['nope']},
            {'workflow': 'demo', 'action': 'stack', 'items': [{'name': 'x', 'strength': None}]},
            {'workflow': 'demo', 'action': 'stack', 'items': [{'name': 'x', 'strength': 'NaN'}]},
            {'workflow': 'demo', 'action': 'stack', 'items': [{'name': 'x', 'strength': '1e999'}]},
            {'workflow': 'demo', 'action': 'stack', 'items': [{'name': 'x', 'strength': True}]},
            {'workflow': 'demo', 'action': 'stack',
             'items': [{'name': 'x', 'strength': 0.5, 'clipStrength': 'Infinity'}]},
            {'workflow': 'demo', 'action': 'add', 'name': 'x', 'strength': None},
            {'workflow': 'demo', 'action': 'add', 'name': 'x', 'strength': 'Infinity'},
            {'workflow': 'demo', 'action': 'add', 'name': 'x', 'strength': 0.5, 'clipStrength': 'nan'},
        ]
        for body in bad_bodies:
            with self.subTest(body=body):
                status, payload = self.lora(body)
                self.assertEqual(status, 400)
                self.assertEqual(payload['error']['code'], 'bad_param')
        self.assertEqual((self.workflows / 'demo.json').read_text(encoding='utf-8'), before)

    def test_preset_apply_preserves_clip_strength_and_prompt_defaults(self):
        from agentbridge.services import presets as ps

        ps.save_preset('lora', 'WithClip', {
            'workflow': 'demo',
            'items': [{'name': 'BNN3d_c1-st3000', 'strength': 0.5, 'clipStrength': 0.25, 'active': True}],
        }, 'demo')
        status, payload = self.preset_api.api_presets_post(
            FakeWeb(), {}, {'type': 'lora', 'action': 'apply', 'name': 'WithClip', 'workflow': 'demo'}
        )
        self.assertEqual(status, 200)
        row = self.stack()[0]
        self.assertAlmostEqual(float(row['strength']), 0.5)
        self.assertAlmostEqual(float(row['clipStrength']), 0.25)

        status, _ = self.preset_api.api_presets_post(FakeWeb(), {}, {
            'type': 'prompt', 'action': 'save', 'name': 'P1', 'workflow': 'demo',
            'positive': 'VALUE_A', 'negative': '', 'params': {'test_prefix': 'VALUE_A'},
        })
        self.assertEqual(status, 200)
        status, _ = self.preset_api.api_presets_post(FakeWeb(), {}, {
            'type': 'prompt', 'action': 'apply', 'name': 'P1', 'workflow': 'demo',
        })
        self.assertEqual(status, 200)
        defaults = self.saved_spec()['defaults']
        self.assertEqual(defaults['positive'], 'VALUE_A')
        self.assertEqual(defaults['negative'], 'old negative')
        self.assertEqual(defaults['test_prefix'], 'VALUE_A')

    def test_temporary_loras_do_not_block_new_or_legacy_prompt_presets(self):
        from agentbridge.services import presets as ps
        payload = {'workflow': 'demo', 'params': {'test_prefix': 'sun',
                   'studio_loras_0': [], 'studio_loras_dual_1': [{'name': 'sample'}]}}
        ps.save_preset('prompt', 'current', payload, 'demo')
        ps.import_presets('prompt', {'legacy': payload})
        for name in ('current', 'legacy'):
            status, reply = self.preset_api.api_presets_post(FakeWeb(), {}, {
                'type': 'prompt', 'action': 'apply', 'name': name, 'workflow': 'demo'})
            self.assertEqual(status, 200, reply)
            self.assertEqual(reply['data']['preset']['params'], {'test_prefix': 'sun'})
            defaults = self.saved_spec()['defaults']
            self.assertEqual(defaults['test_prefix'], 'sun')
            self.assertFalse(any(k.startswith('studio_loras_') for k in defaults))

    def test_blank_first_negative_inherits_but_other_parts_can_be_cleared(self):
        from agentbridge.services import presets as ps
        ps.import_presets('prompt', {'legacy': {'workflow': 'demo', 'negative': ' \n',
                           'params': {'negative': '', 'test_prefix': ''}}})
        for apply in ('web', 'cli'):
            with self.subTest(apply=apply):
                if apply == 'web':
                    status, _ = self.preset_api.api_presets_post(FakeWeb(), {}, {
                        'type': 'prompt', 'action': 'apply', 'name': 'legacy', 'workflow': 'demo'})
                    self.assertEqual(status, 200)
                else:
                    ps.apply_preset('prompt', 'legacy')
                defaults = self.saved_spec()['defaults']
                self.assertEqual(defaults['negative'], 'old negative')
                self.assertEqual(defaults['test_prefix'], '')
        defaults = {'negative_2': 'rain'}
        ps.apply_prompt_defaults(defaults, 'positive', {'negative': 'fog', 'params': {'negative_2': ''}})
        self.assertEqual(defaults, {'negative': 'fog', 'negative_2': ''})


if __name__ == '__main__':
    unittest.main()
