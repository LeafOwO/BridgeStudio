"""离线合成媒体。只按文件路径加载 gallery 解析器，不启动宿主或插件。"""
from __future__ import annotations

import importlib.util
import json
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'py') not in sys.path:
    sys.path.insert(0, str(ROOT / 'py'))
SPEC = importlib.util.spec_from_file_location('gallery_metadata', ROOT / 'plugins/gallery/metadata.py')
media = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(media)
EMPTY = dict(positive='', negative='', settings={}, source='')
SEED = 2**64 - 1
PARAMS = ('云海 <lora:ink:0.7>\n远山\nNegative prompt: fog\nblur\n'
          'Steps: 24, Sampler: Euler a, CFG scale: 5.5, Schedule type: normal, '
          f'Seed: {SEED}, Size: 640x384, Denoising strength: 0.75, Model: art/paper, '
          'Extra: "abc, Seed: 0", Private: must-not-appear')


def encoded(obj):
    return json.dumps(obj, ensure_ascii=False).encode('utf-8')


def chunk(kind, value):
    return struct.pack('>I4s', len(value), kind) + value + struct.pack('>I', zlib.crc32(kind + value))


def tag(name, value, kind=b'tEXt'):
    data = value if isinstance(value, bytes) else value.encode() if isinstance(value, str) else encoded(value)
    if kind == b'zTXt':
        data = b'\0' + zlib.compress(data)
    elif kind == b'iTXt':
        data = b'\1\0zh\0title\0' + zlib.compress(data)
    return chunk(kind, name.encode() + b'\0' + data)


def png(*tags, after=b'', size=(32, 16)):
    width, height = size
    header = struct.pack('>IIBBBBB', width, height, 8, 0, 0, 0, 0)
    pixels = bytes((width + 1) * height) if width * height <= 8192 else b''
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + b''.join(tags) +
            chunk(b'IDAT', zlib.compress(pixels)) + after + chunk(b'IEND', b''))


def node(kind, **inputs):
    return {'class_type': kind, 'inputs': inputs}


def graph():
    return {'1': node('CheckpointLoaderSimple', ckpt_name='base/checkpoint.safetensors'),
            '2': node('LoraLoader', model=['1', 0], lora_name='ink', strength_model=.8, strength_clip=0),
            '3': node('CLIPTextEncode', text='江面'), '4': node('CLIPTextEncode', text='dust'),
            '5': node('KSampler', positive=['3', 0], negative=['4', 0], model=['2', 0],
                      latent_image=['6', 0], seed=SEED, steps=17, cfg=0, scheduler='simple',
                      sampler_name='euler', denoise=1),
            '6': node('EmptyLatentImage', width=832, height=1216),
            '7': node('Note', text='must-not-appear')}


def intake_parse(data):
    spec = importlib.util.spec_from_file_location('intake_meta_extra', ROOT / 'plugins/intake/intake_core/metadata.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.parse_bytes(data)


def workflow():
    return {'nodes': [
        {'id': 1, 'type': 'CLIPTextEncode', 'widgets_values': ['星光']},
        {'id': 2, 'type': 'CLIPTextEncode', 'widgets_values': ['grain']},
        {'id': 3, 'type': 'KSampler', 'widgets_values': [SEED, 'fixed', 32, 4, 'dpmpp_2m', 'karras', .9],
         'inputs': [{'name': 'positive', 'link': 11}, {'name': 'negative', 'link': 12}]},
        {'id': 4, 'type': 'Note', 'widgets_values': ['must-not-appear']}],
        'links': [[11, 1, 0, 3, 1, 'CONDITIONING'], [12, 2, 0, 3, 2, 'CONDITIONING']]}


def exif(text, nested=False):
    prefix = b'II' + struct.pack('<HI', 42, 8)
    if nested:
        prefix += struct.pack('<HHHIII', 1, 0x8769, 4, 1, 26, 0)
    return b'Exif\0\0' + prefix + struct.pack('<HHHIII', 1, 0x9286, 7, len(text), len(prefix) + 18, 0) + text


def jpeg(data):
    return b'\xff\xd8\xff\xe1' + struct.pack('>H', len(data) + 2) + data + b'\xff\xd9'


def webp(data):
    block = b'EXIF' + struct.pack('<I', len(data)) + data + bytes(len(data) % 2)
    return b'RIFF' + struct.pack('<I', len(block) + 4) + b'WEBP' + block


def box(name, data):
    return struct.pack('>I4s', len(data) + 8, name) + data


def mp4_tags(value, key=None):
    keys, atom = b'', b'\xa9cmt'
    if key:
        keys = box(b'keys', struct.pack('>II', 0, 1) + box(b'mdta', key))
        atom = struct.pack('>I', 1)
    data = box(b'data', struct.pack('>II', 1, 0) + encoded(value))
    items = box(b'ilst', box(atom, data))
    return box(b'moov', box(b'udta', box(b'meta', bytes(4) + keys + items)))


def ebml(kind, data):
    identifier = kind.to_bytes((kind.bit_length() + 7) // 8, 'big')
    return identifier + (len(data) | 0x4000).to_bytes(2, 'big') + data


def matroska(key, content):
    simple = ebml(0x67C8, ebml(0x45A3, key) + ebml(0x4487, content))
    tags = ebml(0x1254C367, ebml(0x7373, simple))
    return ebml(0x1A45DFA3, b'') + b'\x18\x53\x80\x67\xff' + ebml(0x1F43B675, b'frame') + tags


class GalleryMetadataTests(unittest.TestCase):
    def test_ui_conditioning_uses_source_output_slot(self):
        import runpy
        inspector = runpy.run_path(str(ROOT / 'companions/ComfyUI-Image-Meta-Inspector/parsers.py'))
        for kind in ('ControlNetApplyAdvanced', 'InpaintModelConditioning'):
            for slot, expected in enumerate((('星光', 'grain'), ('grain', '星光'))):
                data = workflow()
                sampler = data['nodes'][2]
                data['nodes'].append({'id': 5, 'type': kind, 'inputs': sampler['inputs']})
                sampler['inputs'] = [{'name': 'model', 'link': None}, {'name': 'positive', 'link': 13},
                                     {'name': 'negative', 'link': 14}]
                data['links'] = [[11, 1, 0, 5, 0, 'CONDITIONING'], [12, 2, 0, 5, 1, 'CONDITIONING'],
                                 [13, 5, slot, 3, 1, 'CONDITIONING'], [14, 5, 1 - slot, 3, 2, 'CONDITIONING']]
                with self.subTest(kind=kind, slot=slot):
                    for result in (intake_parse(png(tag('workflow', data))), inspector['parse_comfy_workflow'](data)):
                        self.assertEqual((result['positive'], result['negative']), expected)

    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT / 'tests', prefix='gallery-meta-')
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.count = 0

    def inspect(self, data, ext='.png'):
        self.count += 1
        path = self.directory / f'{self.count}{ext}'
        tmp = path.with_suffix('.part')
        with tmp.open('xb') as file:
            file.write(data)
        tmp.rename(path)
        before = path.stat()
        result = media.inspect_media(path)
        self.assertEqual(path.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(path.read_bytes(), data)
        self.assertLessEqual(set(result), {'source', 'positive', 'negative', 'settings', 'model', 'loras', 'warning', 'original'})
        for key in ('positive', 'negative', 'source'):
            self.assertIsInstance(result[key], str)
        self.assertLessEqual(set(result['settings']), {'seed', 'width', 'height', 'cfg', 'steps', 'denoise',
                                                      'scheduler', 'sampler_name'})
        if 'seed' in result['settings']:
            self.assertRegex(result['settings']['seed'], r'^-?[0-9]+$')
        rendered = json.dumps(result, allow_nan=False, ensure_ascii=False).encode()
        self.assertNotIn(b'must-not-appear', rendered)
        return result

    def test_novelai_projection_and_exact_large_seed(self):
        values = dict(prompt='蓝湾', uc='fog', negative_prompt='unused', seed=SEED, scale=0, steps=29,
                      sampler='k_euler', width=1024, height=768, noise_schedule='karras', extra='must-not-appear')
        result = self.inspect(png(tag('Software', 'NovelAI'), tag('Description', 'fallback'),
                                  tag('Comment', values, b'iTXt')), '.PNG')
        self.assertEqual(result, dict(source='novelai', positive='蓝湾', negative='fog', settings={
            'seed': str(SEED), 'cfg': 0, 'steps': 29, 'sampler_name': 'k_euler',
            'scheduler': 'karras', 'width': 1024, 'height': 768}))

    def test_novelai_requires_marker_and_handles_broken_comment(self):
        self.assertEqual(self.inspect(png(tag('Description', 'must-not-appear'),
                                          tag('Comment', {'prompt': 'must-not-appear', 'seed': 1}))), EMPTY)
        for bad in ('{', '[]', 'null', '{"prompt":' + '[' * 1500, {'prompt': ['wrong'], 'scale': 'nan'}):
            result = self.inspect(png(tag('Source', 'NovelAI'), tag('Description', '清晨'), tag('Comment', bad)))
            self.assertEqual(result, dict(positive='清晨', negative='', source='novelai',
                                          settings={'width': 32, 'height': 16}))
        result = self.inspect(png(tag('Software', 'other'), tag('Source', 'NovelAI'),
                                  tag('Comment', {'negative_prompt': 'smoke', 'seed': '+0000'})))
        self.assertEqual((result['negative'], result['settings']['seed']), ('smoke', '0'))

    def test_novelai_broken_comment_without_description(self):
        result = self.inspect(png(tag('Software', 'NovelAI'), tag('Comment', '{broken')))
        self.assertEqual(result, dict(source='novelai', positive='', negative='', settings={'width': 32, 'height': 16}))

    def test_a1111_full_prompt_lengths_exclude_separators(self):
        positive, negative = '光' * 999_999 + '🌟', '雾' * 999_999 + '尾'
        params = f'{positive}\nNegative prompt: {negative}\nSteps: 25, Seed: 0'
        result = self.inspect(png(tag('parameters', params, b'iTXt')))
        self.assertEqual(result['positive'], positive)
        self.assertEqual(result['negative'], negative)

    def test_invalid_settings_and_text_are_filtered(self):
        obj = dict(seed=1.5, steps=True, scale=1e300, sampler='\x00', uc='x' * 1_000_001,
                   prompt='ok', noise_schedule=['bad'], width=-1, height=10**30)
        result = self.inspect(png(tag('Software', 'NovelAI'), tag('Comment', obj)))
        self.assertIn('1,000,000', result['warning'])
        obj['uc'] = ''
        result = self.inspect(png(tag('Software', 'NovelAI'), tag('Comment', obj)))
        self.assertEqual(result['settings'], {'width': 32, 'height': 16})
        text = b'{"prompt":"ok","uc":"\\ud800","seed":1e999,"scale":NaN}'
        result = self.inspect(png(tag('Software', 'NovelAI'), tag('Comment', text)))
        self.assertEqual(result['negative'], '')
        self.assertNotIn('seed', result['settings'])

    def parse_three(self, key, obj):
        def load(name, path):
            spec = importlib.util.spec_from_file_location(name, ROOT / path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
        inspector = load('inspector', 'companions/ComfyUI-Image-Meta-Inspector/parsers.py')
        intake = load('intake', 'plugins/intake/intake_core/metadata.py')
        image = png(tag(key, obj, b'iTXt'))
        return (inspector.analyze_metadata({key: json.dumps(obj)}),
                self.inspect(image), intake.parse_bytes(image))

    def test_layout_and_loader_roundtrip(self):
        source = graph()
        layout = dict(bbox_format='xyxy', bbox_coord_space='pixel', summary={'caption': 'a  b'},
                      items=[dict(caption='x <lora:ink:0.5>', bbox=[0, 21, 900, 1011])])
        source['76'] = dict(class_type='MossBBox', inputs={'layout_json':json.dumps(layout)})
        source['3']['inputs']['text'] = ['76', 0]
        model = '1'
        for n in range(5):
            slots = [dict(item_type='folder' if i == 2 else 'lora', name=f'm{n}_{i}',
                          enabled=i < 3, weight=0.6, clip_weight=0) for i in range(61)]
            payload = dict(entries=slots if n % 2 else dict(enumerate(slots)))
            source[str(n+10)] = dict(class_type='ZmlPowerLoraLoader', inputs={
                'lora_loader_data':json.dumps(payload) if n < 3 else payload, 'model':[model,0]})
            model = str(n+10)
        source['5']['inputs']['model'] = [model,0]
        node, shelf, intake = self.parse_three('prompt', source)
        for result in (node, shelf, intake):
            self.assertEqual(json.loads(result['positive']), layout)
            self.assertEqual(result['negative'], 'dust')
        for stack in (node['loras'], shelf['loras'], intake['groups'][0]['loras']):
            self.assertEqual([(x['name'], x['model_weight'], x['clip_weight'], x['origin']) for x in stack],
                             [(f'm{n}_{i}', .6, 0, 'lora_loader_data') for n in range(5) for i in range(2)])

    def test_swarmui_across_readers(self):
        payload = dict(sui_image_params=dict(prompt='海', negativeprompt='云', cfgscale='2.5', steps='25',
                       seed='9039455730938400635', sampler='er_sde', scheduler='simple', width=768, height=1368,
                       model='moss.safetensors', loras=','.join(f'a:b{i}:.4:1' for i in range(8))))
        node, shelf, intake = self.parse_three('parameters', payload)
        for result in (node, shelf, intake):
            self.assertEqual((result['source'], result['positive'], result['negative']), ('swarmui', '海', '云'))
        for stack in (node['loras'], shelf['loras'], intake['groups'][0]['loras']):
            self.assertEqual(len(stack), 8)
            self.assertEqual((stack[0]['name'], stack[0]['model_weight'], stack[0]['clip_weight']), ('a:b0', .4, 1))
        self.assertEqual(intake['size'], [768, 1368])
        self.assertEqual(intake['sampler']['seed'], 9039455730938400635)
        self.assertEqual(shelf['settings']['seed'], '9039455730938400635')

    def test_zml_chinese_keys_and_prompt_composer_consistency(self):
        lora_data = json.dumps({'entries': [
            dict(item_type='lora', enabled=True, lora_name='A.safetensors', weight=.8, clip_weight=.6),
            dict(item_type='lora', enabled=False, lora_name='Disabled.safetensors', weight=1),
            dict(item_type='folder', enabled=True, name='subfolder'),
        ]}, ensure_ascii=False)
        source = {
            '10': dict(class_type='CheckpointLoaderSimple', inputs=dict(ckpt_name='moss_test.safetensors')),
            '1': dict(class_type='ZmlPowerLoraLoader', inputs={'lora_loader_data': lora_data, 'model': ['10', 0]}),
            '2': dict(class_type='ZmlLoraLoaderModelOnly', inputs={'模型': ['1', 0], 'lora_名称': 'SingleZml.safetensors', '模型_强度': .55}),
            '3': dict(class_type='promptComposerTextMultiple', inputs={'text_1': 'layout {"bbox":[0,0,0.5,0.5]}', 'text_2': 'second line prompt'}),
            '4': dict(class_type='CLIPTextEncode', inputs={'text': ['3', 0], 'clip': ['10', 1]}),
            '5': dict(class_type='CLIPTextEncode', inputs={'text': 'neg prompt', 'clip': ['10', 1]}),
            '20': dict(class_type='KSampler', inputs={'model': ['2', 0], 'positive': ['4', 0], 'negative': ['5', 0],
                                                   'seed': 12345, 'steps': 12, 'cfg': 1.0, 'sampler_name': 'er_sde',
                                                   'scheduler': 'simple'}),
        }
        node, shelf, intake = self.parse_three('prompt', source)
        for result in (node, shelf, intake):
            self.assertEqual(result['positive'], 'layout {"bbox":[0,0,0.5,0.5]} second line prompt')
            self.assertEqual(result['negative'], 'neg prompt')
        expected = {'A.safetensors': (.8, .6), 'SingleZml.safetensors': (.55, .55)}
        for stack in (node['loras'], shelf['loras'], intake['groups'][0]['loras']):
            self.assertEqual({x['name']: (x['model_weight'], x['clip_weight']) for x in stack}, expected)
            self.assertEqual(len(stack), 2)
        self.assertIn('moss_test.safetensors', node['models'])
        self.assertEqual(intake['model']['unet'], 'moss_test.safetensors')
        self.assertEqual(shelf['model'], 'moss_test.safetensors')

        # active=False 的 promptComposer 分支在 intake/图库侧都不产出文本
        source['3']['inputs']['active'] = False
        image = png(tag('prompt', source, b'iTXt'))
        self.assertNotIn('second line prompt', intake_parse(image)['positive'])
        self.assertNotIn('second line prompt', self.inspect(image)['positive'])

    def test_api_graph_fields_and_image_text_variants(self):
        for kind in (b'tEXt', b'zTXt', b'iTXt'):
            with self.subTest(kind=kind), patch('zlib.decompress', side_effect=AssertionError('unbounded')):
                result = self.inspect(png(after=tag('prompt', graph(), kind)))
                self.assertEqual((result['source'], result['positive'], result['negative']), ('comfyui', '江面', 'dust'))
                self.assertEqual(result['settings'], dict(seed=str(SEED), steps=17, cfg=0, scheduler='simple',
                                                          sampler_name='euler', width=832, height=1216, denoise=1))
                self.assertEqual(result['model'], 'checkpoint.safetensors')
                self.assertEqual(result['loras'], [dict(name='ink', model_weight=.8, clip_weight=0)])

    def test_ui_widgets_links_and_fallback(self):
        data = workflow()
        for has_control in (True, False):
            if not has_control:
                data['nodes'][2]['widgets_values'].pop(1)
            result = self.inspect(png(tag('prompt', '{bad'), tag('workflow', data)))
            self.assertEqual((result['positive'], result['negative']), ('星光', 'grain'))
            self.assertEqual(result['settings'], dict(seed=str(SEED), cfg=4, steps=32, sampler_name='dpmpp_2m',
                                                      scheduler='karras', denoise=.9, width=32, height=16))
        data['nodes'][2]['type'] = 'KSamplerAdvanced'
        data['links'][0] = {'id': 11, 'origin_id': 1, 'origin_slot': 0}
        for control in ('fixed', 'randomize', 'increment', 'decrement', None):
            values = ['enable', 0] + ([control] if control else []) + [19, 4.5, 'euler', 'simple', 2, 17, 'disable']
            data['nodes'][2]['widgets_values'] = values
            raw = png(tag('workflow', data))
            settings = self.inspect(raw)['settings']
            self.assertEqual((settings['steps'], settings['seed'], settings['cfg']), (19, '0', 4.5))
            with self.subTest(control=control, reader='intake'):
                result = intake_parse(raw)
                self.assertEqual((result['positive'], result['negative']), ('星光', 'grain'))
                self.assertEqual(result['sampler'], dict(seed=0, steps=19, cfg=4.5, sampler='euler', scheduler='simple'))
            with self.subTest(control=control, reader='gallery'):
                path = self.directory / f'{self.count}.png'
                extra = media.inspect_evidence(path, verify=None)['parsed']['settings']
                self.assertEqual((extra['start_at_step'], extra['end_at_step'], extra['return_with_leftover_noise']),
                                 (2, 17, False))

    def test_comfy_priority_custom_sampler_and_output_path(self):
        obj = graph()
        obj.update({'8': node('RandomNoise', noise_seed=0), '9': node('BasicScheduler', steps=9, scheduler='beta'),
                    '10': node('KSamplerSelect', sampler_name='heun'), '11': node('CLIPTextEncode', text='最后一段'),
                    '12': node('CFGGuider', positive=['11', 0], negative=['4', 0], cfg=3.25, model=['2', 0]),
                    '13': node('SamplerCustomAdvanced', noise=['8', 0], sigmas=['9', 0], sampler=['10', 0],
                               guider=['12', 0]), '14': node('VAEDecode', samples=['13', 0]),
                    '15': node('SaveImage', images=['14', 0])})
        result = self.inspect(png(tag('workflow', workflow()), tag('prompt', obj)))
        self.assertEqual((result['positive'], result['negative']), ('最后一段', 'dust'))
        self.assertEqual(result['settings'], dict(seed='0', steps=9, cfg=3.25, sampler_name='heun',
                                                  scheduler='beta', width=32, height=16))

    def test_save_latent_does_not_outrank_the_saved_image(self):
        data = graph()
        data.update({'8': node('SaveLatent', samples=['5', 0]),
                     '9': node('KSampler', seed=42, positive='云海'),
                     '10': node('VAEDecode', samples=['9', 0]),
                     '11': node('SaveImage', images=['10', 0])})
        result = self.inspect(png(tag('prompt', data)))
        self.assertEqual((result['positive'], result['settings']['seed']), ('云海', '42'))

    def test_conditioning_and_text_switches_follow_only_selected_inputs(self):
        data = graph()
        data['8'] = node('PrimitiveInt', value=1)
        data['9'] = node('easy anythingIndexSwitch', index=['8', 0], value0=['3', 0], value1=['4', 0])
        data['5']['inputs']['positive'] = ['9', 0]
        self.assertEqual(self.inspect(png(tag('prompt', data)))['positive'], 'dust')
        data['4']['inputs']['text'] = ['10', 0]
        data['10'] = node('easy anythingIndexSwitch', index=0, value0='rain', value1='dust')
        self.assertEqual(self.inspect(png(tag('prompt', data)))['negative'], 'rain')
        data['8']['inputs']['value'] = 2
        self.assertEqual(self.inspect(png(tag('prompt', data)))['positive'], '')

    def test_gallery_conditioning_follows_source_output_slot(self):
        for kind in ('ControlNetApplyAdvanced', 'InpaintModelConditioning'):
            data = graph()
            data['8'] = node(kind, positive=['3', 0], negative=['4', 0])
            data['5']['inputs'].update(positive=['8', 1], negative=['8', 0])
            result = self.inspect(png(tag('prompt', data)))
            self.assertEqual((result['positive'], result['negative']), ('dust', '江面'))

    def test_output_switch_follows_selected_sampler_and_ignores_blocked_branches(self):
        data = graph()
        data.update({'8': node('UNETLoader', unet_name='anima.safetensors'),
                     '9': node('KSampler', seed=42, model=['8', 0], positive='云海'),
                     '10': node('ImpactInt', value=1),
                     '11': node('easy anythingIndexSwitch', index=['10', 0], value0=['5', 0], value1=['9', 0]),
                     '12': node('VAEDecode', samples=['11', 0]),
                     '13': node('BridgeStudioSaveImage', images=['12', 0])})
        result = self.inspect(png(tag('prompt', data)))
        self.assertEqual((result['model'], result['settings']['seed'], result['positive']),
                         ('anima.safetensors', '42', '云海'))
        data['10']['inputs']['value'] = 0
        self.assertEqual(self.inspect(png(tag('prompt', data)))['settings']['seed'], str(SEED))
        data['10']['inputs']['value'] = 2
        self.assertEqual(self.inspect(png(tag('prompt', data))), EMPTY)
        data['11'] = node('easy blocker', **{'continue': False, 'in': ['5', 0]})
        self.assertEqual(self.inspect(png(tag('prompt', data))), EMPTY)

    def test_rerun_counts_string_edges_and_delimiters(self):
        data, path = graph(), self.directory / 'joined.png'
        text = '云' * 400_000
        data['8'] = node('PrimitiveString', value=text)
        data['9'] = node('JoinStringMulti', string_1=['8', 0], string_2=['8', 0], delimiter='-')
        data['10'] = node('StringConcatenate', string_a=['9', 0], string_b=' 尾')
        data['3']['inputs']['text'] = ['10', 0]
        path.write_bytes(png(tag('prompt', data)))
        result = media.inspect_evidence(path, verify=lambda st: None)
        self.assertFalse(result['blocked'])
        self.assertTrue(result['parsed']['positive'] == text + '-' + text + ' 尾')
        data['8']['inputs']['value'] = '🌟' * 500_000
        path.write_bytes(png(tag('prompt', data)))
        self.assertIn('1,000,000', media.inspect_evidence(path, verify=lambda st: None)['blocked'])

    def test_cycles_repeated_joins_and_unconnected_notes(self):
        data = graph()
        data['3'] = node('JoinStringMulti', string_2='云', string_1='山', delimiter='、')
        data['4'] = node('ConditioningZeroOut', conditioning=['3', 0])
        result = self.inspect(png(tag('prompt', data)))
        self.assertEqual((result['positive'], result['negative']), ('山、云', ''))
        for i in range(30):
            data[str(100 + i)] = node('JoinStringMulti', string_1=[str(101 + i), 0], string_2=[str(101 + i), 0])
        data['130'] = node('CLIPTextEncode', text=['100', 0])
        data['5']['inputs']['positive'] = ['100', 0]
        data['5']['inputs']['seed'] = ['5', 0]
        result = self.inspect(png(tag('prompt', data)))
        self.assertEqual(result['positive'], '')
        self.assertNotIn('seed', result['settings'])
        self.assertEqual(self.inspect(png(tag('prompt', {'1': node('Note', text='must-not-appear')}))), EMPTY)

    def test_a1111_formats_and_no_false_match_on_steps(self):
        for raw, ext in ((png(tag('parameters', PARAMS)), '.png'),
                         (jpeg(exif(b'ASCII\0\0\0' + PARAMS.encode(), True)), '.jpg'),
                         (webp(exif(b'UNICODE\0' + PARAMS.encode('utf-16-le'))), '.webp'),
                         (jpeg(exif(b'UNICODE\0' + PARAMS.encode('utf-16-be'))), '.jpeg')):
            result = self.inspect(raw, ext)
            self.assertEqual((result['source'], result['positive'], result['negative'], result['model']),
                             ('a1111', '云海\n远山', 'fog\nblur', 'paper'))
            self.assertEqual(result['loras'], [dict(name='ink', model_weight=.7, clip_weight=.7, origin='tag')])
            self.assertEqual(intake_parse(raw)['positive'], '云海 <lora:ink:0.7>\n远山')
            self.assertEqual(result['settings'], dict(seed=str(SEED), steps=24, cfg=5.5, sampler_name='Euler a',
                                                      scheduler='normal', denoise=.75, width=640, height=384))
        for value in ('Daily walk\nSteps: 8000', 'Daily walk\nSteps: 8, Model: watch, Size: 30x20',
                      'foo\nSteps: 10, Seed: NaN, CFG scale: inf', 'foo\nSteps: 0, Sampler: DDIM'):
            self.assertEqual(self.inspect(png(tag('parameters', value))), EMPTY)

    def test_a1111_details_only_in_evidence_projection(self):
        text = ('云海 <lora:ink:0.7:0.35>\n远山\nNegative prompt: fog\n'
                'Steps: 24, Sampler: Euler a, CFG scale: 5.5, Schedule type: normal, Seed: 7, '
                'Size: 640x384, Model: art/paper, VAE: vae/foo.safetensors, Clip skip: 2, '
                'Hires steps: 12, Batch size: 4, Hires upscaler: 4x-UltraSharp')
        path = self.directory / 'details.png'
        path.write_bytes(png(tag('parameters', text)))
        evidence = media.inspect_evidence(path, verify=lambda st: None)
        self.assertEqual(evidence['blocked'], '')
        parsed = evidence['parsed']
        self.assertEqual(parsed['vae'], 'foo.safetensors')
        self.assertEqual(parsed['settings']['clip_skip'], 2)
        self.assertEqual(parsed['settings']['hires_steps'], 12)
        self.assertEqual(parsed['settings']['batch_size'], 4)
        self.assertEqual(parsed['loras'], [{'name': 'ink', 'model_weight': 0.7, 'clip_weight': 0.35}])
        public = media.inspect_media(path)
        self.assertNotIn('vae', public)
        self.assertEqual(public['loras'][0]['clip_weight'], .35)
        self.assertEqual(public['positive'], '云海\n远山')
        self.assertIn('<lora:ink:0.7:0.35>', parsed['positive'])

    def test_stack_and_inline_tags_leave_literal_layout_intact(self):
        source = graph()
        layout = '{"summary": {"caption":"a  b <lora:literal:1>"}}'
        source['3']['inputs']['text'] = '<LoRA:ink.safetensors:.7>\n<lora:pen:-.7:0>\n' + layout
        source['4']['inputs']['text'] = 'dust, <lyco:test:0.4>, noise'
        parsed = self.inspect(png(tag('prompt', source)))
        self.assertEqual((parsed['positive'], parsed['negative']), (layout, 'dust, noise'))
        self.assertEqual([(x['name'], x['model_weight'], x['clip_weight']) for x in parsed['loras']],
                         [('ink', .8, 0), ('pen', -.7, 0), ('test', .4, .4)])

    def test_relative_lora_names_distinguish_siblings_and_keep_original(self):
        source = graph()
        source['2']['inputs']['lora_name'] = r'A\Ink.safetensors'
        text = 'leaf <lora:B/Ink:-.3:0> <lora:a/ink:1>'
        source['3']['inputs']['text'] = text
        parsed = self.inspect(png(tag('prompt', source)))
        self.assertEqual([(x['name'], x['model_weight'], x['clip_weight']) for x in parsed['loras']],
                         [('A/Ink.safetensors', .8, 0), ('B/Ink', -.3, 0)])
        self.assertEqual(parsed['positive'], 'leaf')
        self.assertEqual(parsed['original'], {'positive': text})
        source['2']['inputs']['lora_name'] = '/must-not-appear/model.safetensors'
        self.assertEqual(self.inspect(png(tag('prompt', source)))['loras'][0]['name'], 'model.safetensors')

    def test_linked_and_indexed_lora_nodes_follow_selected_model(self):
        source = graph()
        source['2'] = node('Apply LoRA Stack', model=['1', 0], lora_stack=['8', 0])
        source['8'] = node('easy loraStack', lora_1_name='first', lora_1_strength=.8, mode='simple',
                           optional_lora_stack=['9', 0])
        source['9'] = node('LoadLoraModel', **{'loras.0.lora_name':'sub/flat', 'loras.0.strength':-.5,
                                               'loras.1.lora_name':'off', 'loras.1.enabled':False})
        source['10'] = node('LoraLoader', lora_name='unused')
        parsed = self.inspect(png(tag('prompt', source)))
        self.assertEqual([(x['name'], x['model_weight']) for x in parsed['loras']], [('sub/flat', -.5), ('first', .8)])

    def test_jpeg_and_webp_header_size_only_for_identified_media(self):
        text = b'ASCII\0\0\0lake\nSteps: 21, Seed: 0'
        sof = b'\xff\xc0' + struct.pack('>HBHHB', 11, 8, 300, 400, 1) + b'\x01\x11\0'
        picture = jpeg(exif(text))[:-2] + sof + b'\xff\xd9'
        self.assertEqual(self.inspect(picture, '.jpeg')['settings'], dict(steps=21, seed='0', width=400, height=300))
        self.assertEqual(self.inspect(b'\xff\xd8' + sof + b'\xff\xd9', '.jpg'), EMPTY)
        for kind, header in ((b'VP8X', bytes(4) + (399).to_bytes(3, 'little') + (299).to_bytes(3, 'little')),
                             (b'VP8 ', bytes(3) + b'\x9d\x01\x2a' + struct.pack('<HH', 400, 300)),
                             (b'VP8L', b'\x2f' + struct.pack('<I', 399 | (299 << 14)))):
            with self.subTest(kind=kind):
                block = kind + struct.pack('<I', len(header)) + header + bytes(len(header) % 2)
                data = b'WEBP' + block + webp(exif(text))[12:]
                result = self.inspect(b'RIFF' + struct.pack('<I', len(data)) + data, '.webp')
                self.assertEqual(result['settings'], dict(width=400, height=300, steps=21, seed='0'))

    def test_plain_unsupported_truncated_and_bad_crc(self):
        raw = png(tag('prompt', graph()))
        damaged = raw.replace(b'KSampler', b'XSampler')
        for data, ext in ((png(), '.png'), (png(tag('Author', 'must-not-appear')), '.png'),
                          (jpeg(exif(b'ASCII\0\0\0note')), '.jpg'), (webp(exif(b'note')), '.webp'),
                          (b'GIF89a', '.gif'), (b'BM', '.bmp'), (raw, '.txt'), (raw, '.mp4'),
                          (raw[:-1], '.png'), (damaged, '.png'), (b'', '.png'), (b'\xff\xd8\xff', '.jpg'),
                          (b'RIFFxxx', '.webp'), (b'not video', '.mkv'), (b'\x1aE\xdf\xa3\0', '.webm')):
            with self.subTest(ext=ext, length=len(data)):
                self.assertEqual(self.inspect(data, ext), EMPTY)
        for path in (self.directory, self.directory / 'missing.png'):
            self.assertEqual(media.inspect_media(path), EMPTY)

    def test_limits_for_compression_chunks_and_graph(self):
        block = b' ' * media._MAX_TAG
        prompt = tag('prompt', graph())
        packed = zlib.compress(b'{}')
        for raw in (png(tag('workflow', block + b'x', b'zTXt'), prompt),
                    png(tag('workflow', block, b'iTXt'), tag('workflow', block, b'zTXt'), prompt),
                    png(chunk(b'zTXt', b'prompt\0\0' + packed + packed), prompt),
                    png(chunk(b'zTXt', b'prompt\0\0' + packed[:-1]), prompt),
                    png(chunk(b'iTXt', b'prompt\0\1\0broken'), prompt),
                    png(prompt, size=(65535, 65535)), png(prompt, after=chunk(b'abCd', b'') * 16400),
                    png(tag('prompt', {**graph(), **{str(i): node('Note') for i in range(10, 2100)}})),
                    png(tag('prompt', {'1': node('KSampler', seed=1, **{str(i): i for i in range(257)})}))):
            with self.subTest(length=len(raw)):
                self.assertEqual(self.inspect(raw), EMPTY)

    def test_mp4_and_mov_comment_and_named_keys(self):
        ftyp = box(b'ftyp', b'isom' + bytes(4))
        for tags, ext in ((mp4_tags({'prompt': graph(), 'workflow': workflow()}), '.mp4'),
                          (mp4_tags({'prompt': json.dumps(graph())}), '.mov'),
                          (mp4_tags(graph(), b'prompt'), '.mp4')):
            result = self.inspect(ftyp + box(b'mdat', b'frames') + tags, ext)
            self.assertEqual((result['positive'], result['settings']['seed']), ('江面', str(SEED)))
        self.assertEqual(self.inspect(ftyp + box(b'mdat', encoded({'prompt': graph()})), '.mp4'), EMPTY)
        self.assertEqual(self.inspect(ftyp + mp4_tags(workflow(), b'workflow'), '.mp4')['positive'], '星光')
        self.assertEqual(self.inspect(ftyp + mp4_tags(graph(), b'author'), '.mp4'), EMPTY)

    def test_video_larger_than_read_budget_skips_frame_data(self):
        path = self.directory / 'sparse.mp4'
        tmp = path.with_suffix('.part')
        length = 36 * 1024 * 1024
        with tmp.open('xb') as file:
            file.write(box(b'ftyp', b'isom' + bytes(4)))
            file.write(struct.pack('>I4sQ', 1, b'mdat', length))
            file.seek(length - 16, 1)
            file.write(mp4_tags({'prompt': graph()}))
        tmp.rename(path)
        self.assertGreater(path.stat().st_size, length)
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('full file read')):
            self.assertEqual(media.inspect_media(path)['positive'], '江面')

    def test_matroska_tags_and_ignored_payload(self):
        for name, data, ext, expected in ((b'COMMENT', {'prompt': graph()}, '.webm', '江面'),
                                         (b'PROMPT', graph(), '.mkv', '江面'),
                                         (b'WORKFLOW', workflow(), '.webm', '星光'),
                                         (b'AUTHOR', {'prompt': graph()}, '.mkv', '')):
            result = self.inspect(matroska(name, encoded(data)), ext)
            self.assertEqual(result['positive'], expected)
        self.assertEqual(self.inspect(matroska(b'COMMENT', b'{'), '.webm'), EMPTY)


if __name__ == '__main__':
    unittest.main()
