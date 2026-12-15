"""Synthetic media and a temporary real registry. No host, plugins or upstream started."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import socket
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
from test_gallery_metadata import graph, png, tag, workflow, SEED


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def preview(view, graph):
    return hashlib.sha256(encoded(['draft', 0, view['mode'], graph, view['defaults'], view['warnings'],
                                   view['unmapped']])).hexdigest()


class Mapping(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        base = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT / 'tests')))
        stack.enter_context(patch.dict(os.environ, AGENT_BRIDGE_ROOT=str(base), AGENT_BRIDGE_HOME=str(base), TAG_LIBRARY_HOME=str(base)))
        stack.enter_context(patch.object(socket.socket, 'connect', side_effect=AssertionError('network')))
        sys.path[:0] = [str(ROOT / 'py'), str(ROOT / 'plugins')]
        cls.addClassCleanup(sys.path.__delitem__, slice(0, 2))
        from agentbridge import registry, config, plugins
        from agentbridge.services import setup
        from agentbridge.output import CliError
        from gallery import reroll_map, metadata
        cls.mapping, cls.metadata, cls.error = reroll_map, metadata, CliError
        cls.setup, cls.registry, cls.config = setup, registry, config
        stack.enter_context(patch.object(plugins, 'run_hooks', side_effect=AssertionError('hook')))
        stack.enter_context(patch.object(config, 'lora_dir', side_effect=AssertionError('scan')))
        stack.enter_context(patch.object(registry, '_cache', None))
        stack.enter_context(patch.object(registry, '_errors', []))
        cls.base = base

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=self.base)))
        stack.enter_context(patch.object(self.config, 'ROOT', self.home))
        stack.enter_context(patch.object(self.config, 'load', return_value={'_root': str(self.home)}))
        self.folder = self.home / 'workflows'
        self.folder.mkdir()
        self.file = self.home / 'photo.png'
        self.g = graph()
        self.g['5']['inputs'].update(cfg=5.5, seed=7, sampler_name='euler_ancestral', denoise=1.0)
        self.g['6']['inputs']['batch_size'] = 1
        self.g['2']['inputs']['strength_clip'] = 0.0
        self.g['8'] = dict(class_type='SaveImage', inputs={'images': ['5', 0], 'filename_prefix': 'Demo'})
        auto = self.setup.auto_fields(self.g, 'LoraLoader')
        self.spec = dict(id='art', name='测试', api_file='art.api.json', fields=auto['fields'], prompt_slot='positive')
        self.spec['fields'].append(dict(key='ratio', type='float', node='5', input='denoise', min=0, max=1, step=.05))
        self.origin = copy.deepcopy(self.g)
        self.origin['3']['inputs']['text'] = '  long\r\n' + '云' * 430 + '  '
        self.origin['5']['inputs'].update(steps=23, cfg=6.5, seed=SEED)
        self.store()
        self.media()

    def store(self, wid='art', layer=''):
        folder = self.folder / layer
        folder.mkdir(exist_ok=True)
        spec = dict(self.spec, id=wid, api_file=wid + '.api.json')
        (folder / (wid + '.json')).write_bytes(encoded(spec))
        (folder / spec['api_file']).write_bytes(encoded(self.g))

    def media(self, *tags):
        self.file.write_bytes(png(*(tags or [tag('prompt', self.origin)])))

    def build(self, wid='', params=None):
        stats = []
        result = self.mapping.build(self.file, lambda st: stats.append(st.st_size), wid, params)
        self.assertEqual(stats, [self.file.stat().st_size] * 2)
        self.assertEqual(set(result[0]), {'workflows', 'workflow', 'mode', 'fields', 'params', 'original',
                                          'unmapped', 'defaults', 'warnings', 'blocked'})
        encoded(result[0])
        return result

    def blocked(self, wid='', params=None):
        view, final, _ = self.build(wid, params)
        self.assertTrue(view['blocked'], view['mode'])
        self.assertIsNone(final)
        self.assertEqual(view['mode'], 'unavailable')
        return view

    def roundtrip(self, mode, wid=''):
        view, final, fp = self.build(wid)
        self.assertEqual(view['mode'], mode, view['blocked'])
        self.assertEqual(view['blocked'], '')
        self.assertRegex(fp, '^[a-f0-9]{64}$')
        values = json.loads(encoded(view['params']))
        # Simulate JSON.stringify: JS serializes integral floats as integers.
        def browser(x):
            if isinstance(x, list):
                return list(map(browser, x))
            if isinstance(x, dict):
                return {k: browser(v) for k, v in x.items()}
            return int(x) if type(x) is float and x.is_integer() else x
        with patch.object(self.mapping.secrets, 'randbelow', side_effect=AssertionError('rerandomized')):
            again, rebuilt, fp2 = self.build(view['workflow'], browser(values))
        self.assertEqual(encoded(again), encoded(view))
        self.assertEqual(encoded(final), encoded(rebuilt))
        self.assertEqual(preview(view, final), preview(again, rebuilt))
        self.assertEqual(fp, fp2)
        return view, final, fp

    def test_auto_fields_exact_preserves_all_nonseed_inputs(self):
        v, final, _ = self.roundtrip('exact')
        self.assertEqual(v['original']['seed'], str(SEED))
        self.assertIsInstance(v['params']['seed'], str)
        self.assertEqual(v['original']['positive'], self.origin['3']['inputs']['text'])
        self.assertEqual(v['params']['batch'], 1)
        self.assertEqual(final['6']['inputs']['batch_size'], 1)
        types = {f['key']: f['type'] for f in v['fields']}
        self.assertEqual((types['positive'], types['lora_stack']), ('text', 'lora_stack'))
        for f in v['fields']:
            if f['type'] == 'select':
                self.assertIn(v['params'][f['key']], f['options'])
            if f['type'] == 'seed':
                self.assertEqual(f['max'], str(SEED))
        seed = final['5']['inputs']['seed']
        self.assertIs(type(seed), int)
        self.assertNotEqual(seed, SEED)
        self.origin['5']['inputs']['seed'] = seed
        self.assertEqual(self.origin, final)
        for seed in ('0', '9007199254740993', str(SEED)):
            changed, result, _ = self.build('art', dict(v['params'], steps=42, seed=seed))
            self.assertEqual(changed['mode'], 'exact')
            self.assertEqual(result['5']['inputs']['seed'], int(seed))
            self.assertEqual(result['5']['inputs']['steps'], 42)
            self.assertEqual(v['warnings'], changed['warnings'])

    def test_exact_ignores_only_node_meta(self):
        self.origin['3']['_meta'] = {'title': 'do-not-copy'}
        self.media()
        v, final, _ = self.roundtrip('exact')
        self.assertNotIn('do-not-copy', str([v, final]))
        for nid, key, value in [('3', 'class_type', 'Other'), ('3', 'extra', 'opaque'),
                                ('5', 'inputs', dict(self.origin['5']['inputs'], positive=['3', 1])),
                                ('5', 'inputs', dict(self.origin['5']['inputs'], _meta='nested')),
                                ('8', 'inputs', dict(self.origin['8']['inputs'], filename_prefix='different'))]:
            altered = copy.deepcopy(self.origin)
            altered[nid][key] = value
            self.media(tag('prompt', altered))
            self.blocked()
            view, result, _ = self.build('art')
            self.assertNotEqual(view['mode'], 'exact')
            if result:
                self.assertEqual(result['8'], self.g['8'])
                self.assertEqual(result['5']['inputs']['positive'], ['3', 0])
        self.media(tag('prompt', dict(self.origin, extra=dict(class_type='Unknown', inputs={}))))
        self.blocked()
        _, result, _ = self.roundtrip('mapped', 'art')
        self.assertNotIn('extra', result)

    def test_full_params_and_boundaries(self):
        v, _, _ = self.roundtrip('exact')
        params = v['params']
        for k in params:
            self.blocked('art', {a: b for a, b in params.items() if a != k})
        for k, values in {'seed': [0, True, '-1', '0001', str(SEED + 1), '１', '1e1', '1\n', '9' * 5000],
                          'positive': [None, [], 'a\0', 'x' * 16385, 'file:///root'],
                          'cfg': [False, '1', 6.54, float('inf'), float('nan')], 'ratio': [-.1, 1.1],
                          'width': [831, 1, 2049, 832.0], 'steps': [0, 101, True, '1'],
                          'unet': ['/tmp/m', 'other'], 'sampler': ['bad'], 'graph': [{}], 'batch': [64],
                          'lora_stack': [[], {}, ['name'], [dict(name='../file', strength=0, clipStrength=0)],
                                         [dict(name='x', strength=True, clipStrength=1)],
                                         [dict(name='x', strength=0, clipStrength=1, active=True)]]}.items():
            for x in values:
                with self.subTest(k=k, typ=type(x)):
                    self.blocked('art', dict(params, **{k: x}))

    def test_non_exact_requires_choice_and_discloses_differences(self):
        self.media(tag('parameters', 'mountain <lora:ink:0:0.25>\nNegative prompt: fog\nSteps: 21, '
                       'Seed: 0, CFG scale: 5.5, Sampler: Euler a, Size: 832x1216, Model: checkpoint, Clip skip: 2'))
        view = self.blocked()
        self.assertEqual(view['unmapped']['seed'], '0')
        self.assertIn('<lora:', view['unmapped']['positive'])
        view, result, _ = self.roundtrip('mapped', 'art')
        self.assertEqual(result['2']['inputs']['strength_model'], 0.0)
        self.assertEqual(result['2']['inputs']['strength_clip'], .25)
        self.assertEqual(view['params']['positive'], 'mountain')
        self.assertEqual(view['params']['sampler'], 'euler_ancestral')
        self.assertEqual(view['params']['unet'], 'base/checkpoint.safetensors')
        self.assertIn('scheduler', view['defaults'])
        self.assertEqual(view['unmapped']['clip_skip'], 2)
        self.media(tag('workflow', workflow()))
        self.blocked()
        self.assertNotEqual(self.build('art')[0]['mode'], 'exact')
        self.media(tag('Software', 'NovelAI'), tag('Comment', dict(prompt='P', uc='N', seed=SEED,
                   steps=13, scale=4, sampler='k_euler_ancestral', width=832, height=1216)))
        self.blocked()
        v, _, _ = self.roundtrip('mapped', 'art')
        self.assertEqual(v['original']['seed'], str(SEED))
        self.assertEqual(v['params']['negative'], 'N')

    def test_registry_refresh_collision_and_immutable_fingerprint(self):
        v, final, fp = self.roundtrip('exact')
        final.clear()
        self.assertEqual(self.build('art', v['params'])[2], fp)
        self.store('second')
        self.assertEqual(len(self.blocked()['workflows']), 2)
        self.assertEqual(self.build('art', v['params'])[2], fp)
        self.g['5']['inputs']['steps'] = 42
        self.store()
        fp2 = self.build('art', v['params'])[2]
        self.assertNotEqual(fp, fp2)
        self.spec['name'] = 'Changed'
        self.store()
        self.assertNotEqual(fp2, self.build('art')[2])
        self.store(layer='custom')
        self.assertEqual(self.build('art')[0]['workflows'][0]['title'], 'Changed')
        self.blocked('../missing')
        self.blocked('unknown')

    def test_unsafe_sources_and_templates(self):
        self.file.write_bytes(png())
        self.blocked('art')
        self.media(tag('Software', 'NovelAI'), tag('Comment', '{}'))
        self.blocked('art')
        self.media(tag('prompt', self.g), tag('prompt', self.origin))
        self.blocked('art')
        for cls, port in [('LoadImage', 'image'), ('VHS_LoadVideo', 'video'), ('Worker', 'file_path')]:
            self.media(tag('prompt', dict(self.origin, x=dict(class_type=cls, inputs={port: 'file.png'}))))
            self.blocked('art')
        self.media()
        self.g['99'] = dict(class_type='LoadImage', inputs=dict(image='reference.png'))
        self.store()
        self.blocked('art')
        del self.g['99']
        self.spec['fields'].append(dict(key='path', type='text', node='8', input='filename_prefix'))
        self.store()
        v, _, _ = self.roundtrip('exact')
        self.assertNotIn('path', v['params'])
        self.blocked('art', dict(v['params'], path='arbitrary'))
        self.spec['fields'] = [f for f in self.spec['fields'] if f['key'] != 'seed']
        self.store()
        self.assertIn('positive', self.blocked('art')['unmapped'])

    def test_aliases_and_ambiguous_target(self):
        self.spec.update(prompt_slot='custom', negative_slot='avoid')
        for f in self.spec['fields']:
            f['key'] = {'positive': 'custom', 'negative': 'avoid', 'seed': 'noise'}.get(f['key'], f['key'])
            if f['key'] == 'noise':
                f.update(min=1, max=SEED, step=2)
        self.store()
        v, final, _ = self.roundtrip('exact')
        self.assertEqual(v['original']['avoid'], 'dust')
        self.assertEqual(final['5']['inputs']['seed'] % 2, 1)
        self.blocked('art', dict(v['params'], noise='2'))
        self.spec['fields'].append(dict(key='also', type='seed', node='5', input='seed'))
        self.store()
        self.blocked('art')

    def test_manager_stack_uses_template_and_preserves_flags(self):
        row = dict(name='wash', strength='0.7', clipStrength='0', active=True, locked=False)
        for g in (self.g, self.origin):
            g['2'] = dict(class_type='Lora Loader (LoraManager)',
                          inputs=dict(model=['1', 0], loras={'__value__': [dict(row)]}))
        self.origin['2']['inputs']['loras']['__value__'][0]['strength'] = '0.25'
        field = next(f for f in self.spec['fields'] if f['type'] == 'loras')
        field['input'] = 'loras'
        self.store()
        self.media()
        v, graph, _ = self.roundtrip('exact')
        self.assertEqual(v['original']['lora_stack'], [dict(name='wash', strength=.25, clipStrength=0)])
        self.assertEqual(graph['2'], self.origin['2'])
        updated = [dict(name='wash', strength=0, clipStrength=-.1)]
        _, graph, _ = self.build('art', dict(v['params'], lora_stack=updated))
        actual = graph['2']['inputs']['loras']['__value__'][0]
        self.assertEqual((float(actual['strength']), float(actual['clipStrength']), actual['locked']), (0, -.1, False))
        self.origin['2']['inputs']['loras']['__value__'][0]['active'] = False
        self.media()
        self.blocked('art')

    def test_model_ambiguity_and_metadata_paths(self):
        field = next(f for f in self.spec['fields'] if f['key'] == 'unet')
        field['options'] = ['one/checkpoint.safetensors', 'base/checkpoint.safetensors']
        self.store()
        self.media(tag('parameters', 'P' + chr(10) + 'Steps: 21, Seed: 0, Model: checkpoint, Size: 832x1216'))
        self.blocked('art')
        drive = 'Z' + chr(58) + '/not-real/private.safetensors'
        self.origin['1']['inputs']['ckpt_name'] = drive
        self.media()
        self.assertNotIn('Z' + chr(58) + '/', str(self.blocked('art')))
        self.origin['1']['inputs']['ckpt_name'] = 'base/checkpoint.safetensors'
        self.origin['2']['inputs']['lora_name'] = '../private.safetensors'
        self.media()
        self.blocked('art')

    def test_external_ui_and_duplicate_json_never_auto_select(self):
        source = encoded(self.origin).decode().replace('"steps":23', '"steps":22,"steps":23')
        self.media(tag('prompt', source))
        self.blocked('art')
        self.media(tag('workflow', self.origin))
        self.blocked()
        self.assertEqual(self.build('art')[0]['mode'], 'mapped')
        ui = workflow()
        ui['nodes'].append({'id': 8, 'type': 'LoadImage', 'widgets_values': ['input.png']})
        self.media(tag('workflow', ui))
        self.assertIn('外部输入', self.blocked('art')['blocked'])

    def test_only_pixel_size_is_not_applied_and_multistage_requires_exact(self):
        self.media(tag('parameters', 'sky' + chr(10) + 'Steps: 21, Seed: 0'))
        v, final, _ = self.roundtrip('mapped', 'art')
        self.assertEqual(v['unmapped']['media_width'], 32)
        self.assertIn('width', v['defaults'])
        self.assertEqual(final['6']['inputs']['width'], 832)
        self.origin['9'] = copy.deepcopy(self.origin['5'])
        self.media()
        self.assertIn('多个采样阶段', self.blocked('art')['blocked'])

    def test_missing_metadata_does_not_authorize_template_defaults(self):
        self.file.write_bytes(png())
        self.blocked('art')
        self.media(tag('Source', 'NovelAI'), tag('Comment', '{broken'))
        self.blocked('art')
        self.media(tag('parameters', 'sky' + chr(10) + 'Steps: 20, Seed: 7, Size: 832x1216'))
        self.spec['defaults'] = {'scheduler': 'normal', 'negative': 'avoid'}
        self.store()
        v, final, _ = self.roundtrip('mapped', 'art')
        self.assertIn('negative', v['defaults'])
        self.assertEqual(final['4']['inputs']['text'], 'avoid')
        self.assertIn('scheduler', v['defaults'])
        self.assertEqual(v['original']['seed'], '7')

    def test_explicit_blank_negative_is_not_a_missing_field(self):
        self.spec['defaults'] = {'negative': 'avoid'}
        self.store()
        self.origin['8']['inputs']['filename_prefix'] = 'Different'
        for neg in ('', 'fog', None):
            if neg is None:
                del self.origin['4']['inputs']['text']
            else:
                self.origin['4']['inputs']['text'] = neg
            nai = dict(prompt='mountain', seed=0, steps=13)
            if neg is not None:
                nai['uc'] = neg
            line = '' if neg is None else 'Negative prompt: ' + neg + chr(10)
            for tags in [(tag('prompt', self.origin),),
                         (tag('Software', 'NovelAI'), tag('Comment', nai)),
                         (tag('parameters', 'mountain' + chr(10) + line + 'Steps: 21, Seed: 0'),)]:
                with self.subTest(negative=neg, media=tags[0][:20]):
                    self.media(*tags)
                    v, final, _ = self.roundtrip('mapped', 'art')
                    expected = 'avoid' if neg is None else neg
                    self.assertEqual(v['params']['negative'], expected)
                    self.assertEqual(final['4']['inputs']['text'], expected)
                    self.assertEqual('negative' in v['defaults'], neg is None)
                    self.assertEqual(v['original'].get('negative'), neg)

    def test_empty_negative_alone_cannot_authorize_generation(self):
        self.media(tag('Software', 'NovelAI'), tag('Comment', {'uc': ''}))
        self.blocked('art')

    def test_version_check_errors_propagate(self):
        def fail(st):
            raise self.error('version_conflict', 'replaced')
        with self.assertRaises(self.error) as exc:
            self.mapping.build(self.file, fail)
        self.assertEqual(exc.exception.code, 'version_conflict')


if __name__ == '__main__':
    unittest.main()
