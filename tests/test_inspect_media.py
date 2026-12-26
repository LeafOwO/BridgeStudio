"""只导入 intake 的内存识别模块；所有图、EXIF、生成图节点和文字均为合成素材。"""
from __future__ import annotations

import base64
import gzip
import io
import json
import struct
import sys
import threading
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'plugins' / 'intake'))
from intake_core import inspect_media as media
from intake_core.errors import CliError

inspect_media = media.inspect_media
PARAMS = ('paper boat <lora:wash:0:0.75>\nNegative prompt: blur\n'
          'Steps: 24, Sampler: Euler a, Schedule type: normal, CFG scale: 5.5, '
          'Seed: 18446744073709551615, Size: 320x120, Model: paper')
FIELDS = {'has_metadata': bool, 'preview_b64': str, 'positive': str, 'negative': str, 'model': str,
          'sampler': dict, 'size': list, 'groups': list, 'source': str, 'reason': str, 'matched': bool}


def image_payload(raw):
    return {'image_b64': base64.b64encode(raw).decode('ascii')}


def chunk(key, body):
    return struct.pack('>I', len(body)) + key + body + struct.pack('>I', zlib.crc32(key + body))


def png(*fields, size=(320, 120), after=b'', data=None):
    w, h = size
    if data is None:
        data = zlib.compress((b'\0' + b'\x80' * w) * h)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 0, 0, 0, 0))
            + b''.join(fields) + chunk(b'IDAT', data) + after + chunk(b'IEND', b''))


def drawing(graph):
    return image_payload(png(chunk(b'zTXt', b'prompt\0\0' + zlib.compress(json.dumps(graph).encode()))))


class TextTests(unittest.TestCase):
    def test_schema_and_a1111(self):
        result = inspect_media({'text': 'Prompt: ' + PARAMS, 'manual': False})
        self.assertEqual({key: type(value) for key, value in result.items()}, FIELDS)
        self.assertTrue(result['matched'] and result['reason'])
        self.assertFalse(result['has_metadata'] or result['preview_b64'])
        self.assertEqual((result['source'], result['model'], result['size']), ('a1111', 'paper', [320, 120]))
        self.assertEqual(result['positive'], 'paper boat <lora:wash:0:0.75>')
        self.assertEqual(result['negative'], 'blur')
        self.assertEqual(result['sampler'], dict(seed=2**64 - 1, seed_text=str(2**64 - 1),
                                                sampler='Euler a', scheduler='normal', cfg=5.5, steps=24))
        self.assertEqual(result['groups'], [{'loras': [dict(name='wash', model_weight=0.0,
                                                            clip_weight=.75, active=True)]}])

    def test_manual_retains_positive_and_reextracts_only_present_tags(self):
        self.assertFalse(inspect_media({'text': '舟'})['matched'])
        self.assertEqual(inspect_media({'text': '舟', 'manual': True})['positive'], '舟')
        text = '画风：舟 <LoRA:纸/水墨.safetensors:.7:0.0>\n<lora:pencil:-0.2> <lora:zero:0>'
        result = inspect_media({'text': text, 'manual': True})
        self.assertEqual(result['positive'], text)
        self.assertEqual(result['groups'], [{'loras': [
            dict(name='纸/水墨.safetensors', model_weight=.7, clip_weight=0., active=True),
            dict(name='pencil', model_weight=-.2, clip_weight=-.2, active=True),
            dict(name='zero', model_weight=0., clip_weight=0., active=True)]}])
        self.assertEqual(inspect_media({'text': '舟', 'manual': True})['groups'], [])
        self.assertFalse(inspect_media({'text': '', 'manual': True})['matched'])

    def test_labels_and_style(self):
        for text, pos, neg in (
            ('正向提示词：纸船，水波\r\n负面提示词：杂乱', '纸船，水波', '杂乱'),
            ('提示词：纸船 反向：模糊', '纸船', '模糊'), ('正向: 纸船；负向: 模糊', '纸船', '模糊'),
            ('正面：水面\n负面：倒影\nSteps: 18, Sampler: Euler', '水面', '倒影'),
            ('Positive prompt: mist\nsea\nNegative prompt: rain', 'mist\nsea', 'rain'),
            ('negative: blur', '', 'blur'), ('风格: 墨色', '墨色', ''), ('Style: ink', 'ink', ''),
            ('画风：复古胶片', '复古胶片', ''), ('水彩画风', '水彩画风', ''),
            ('watercolor style', 'watercolor style', ''), ('<lora:ink:1:0>', '<lora:ink:1:0>', ''),
            ('1girl, blue hair, (soft light:1.2)', '1girl, blue hair, (soft light:1.2)', ''),
            ('湖面，山峦，飞鸟', '湖面，山峦，飞鸟', ''),
        ):
            with self.subTest(text=text):
                result = inspect_media({'text': text})
                self.assertTrue(result['matched'] and result['reason'])
                self.assertEqual((result['positive'], result['negative']), (pos, neg))

    def test_lora_names_are_not_field_labels(self):
        positive = 'sky <lora:style:0.6:0> <lora:Steps:0:1.0> <lora:negative:0.1>'
        text = 'Prompt: ' + positive + '\nNegative prompt: gray <lora:ignore:1>\nSteps: 17'
        result = inspect_media({'text': text, 'manual': False})
        self.assertEqual(result['positive'], positive)
        self.assertEqual(result['negative'], 'gray <lora:ignore:1>')
        self.assertEqual(result['sampler']['steps'], 17)
        self.assertEqual([row['name'] for row in result['groups'][0]['loras']], ['style', 'Steps', 'negative'])
        self.assertEqual(result['groups'], inspect_media({'text': positive, 'manual': True})['groups'])

    def test_chat_and_noise_are_not_returned(self):
        for text in ('', '早上好', '这是啥画风？', '请问，有人，在吗', 'hello, how are you, today',
                     '今天，明天，后天', '哈哈,哈哈,哈哈', '看一下 https://example.invalid/1,2,3',
                     '我很喜欢这种画风', '收到，好嘞，辛苦了', 'hi, ok, bye', '求大佬分享画风', '提示：请及时查收',
                     '123, 456, 789', 'Steps: 10, Model: paper', '<lora:broken:nan>', 'x' * 16384):
            with self.subTest(prefix=text[:20]):
                result = inspect_media({'text': text})
                self.assertFalse(result['matched'] or result['positive'] or result['negative'] or result['groups'])

    def test_strict_inputs_and_complexity(self):
        for payload in (None, [], {}, 1, {'path': 'unused'}, {'manual': True}, {'text': None},
                        {'text': 'x', 'manual': 1}, {'text': 'x', 'manual': 'false'}, {'text': 'x', 'url': ''},
                        {'text': 'x', 'image_b64': ''}, {'image_b64': 'YQ==', 'manual': False},
                        {'image_b64': None}, {'image_b64': '☁'}, {'image_b64': 'AAAA\n'},
                        {'image_b64': 'data:image/png;base64,AAAA'}, {'text': 'x\0y'}, {'text': '\ud800'},
                        {'text': '字' * 16385}, {'text': '<lora:l:1>' * 129}, {'text': 'Prompt: ' * 33},
                        {'text': 'x\nSteps: 1, CFG scale: NaN'}):
            with self.assertRaises(CliError) as error:
                inspect_media(payload)
            self.assertEqual(error.exception.code, 'bad_param')
        self.assertEqual(len(inspect_media({'text': '字' * 16384, 'manual': True})['positive']), 16384)
        self.assertFalse(inspect_media({'text': '<lora:a:' + '9' * 16000})['matched'])

    def test_missing_pillow_rejects_only_images(self):
        with patch.dict(sys.modules, {'PIL': None}):
            with self.assertRaises(CliError) as error:
                inspect_media(image_payload(png()))
            self.assertIn('Pillow', str(error.exception))
            self.assertTrue(inspect_media({'text': 'Prompt: tree'})['matched'])


class ImageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PIL import Image
        cls.Image = Image
        Image.init()

    def preview(self, result, expected):
        self.assertEqual({key: type(value) for key, value in result.items()}, FIELDS)
        preview = base64.b64decode(result['preview_b64'], validate=True)
        self.assertNotIn(b'synthetic-private', preview)
        with self.Image.open(io.BytesIO(preview)) as decoded:
            self.assertEqual(decoded.format, 'WEBP')
            self.assertEqual(decoded.size, expected)
            decoded.load()
            self.assertTrue({'icc_profile', 'exif', 'xmp', 'comment'}.isdisjoint(decoded.info))
        json.dumps(result, allow_nan=False, ensure_ascii=False).encode('utf8')

    def test_plain_png_and_unknown_metadata(self):
        for data in (image_payload(png()), image_payload(png(chunk(b'tEXt', b'Author\0synthetic-private'))),
                     drawing({'1': {'class_type': 'CheckpointLoaderSimple', 'inputs': {'ckpt_name': 'paper'}}}),
                     image_payload(png(chunk(b'tEXt', b'parameters\0Steps: 1, Model: paper')))):
            result = inspect_media(data)
            self.assertFalse(result['matched'] or result['has_metadata'] or result['groups'])
            self.assertEqual(result['size'], [320, 120])
            self.preview(result, (160, 60))

    def test_png_fields_never_reach_unbounded_decompress_or_disk(self):
        text = PARAMS.encode()
        compressed = zlib.compress(text)
        for field in (chunk(b'zTXt', b'parameters\0\0' + compressed),
                      chunk(b'iTXt', b'parameters\0\1\0en\0test\0' + compressed),
                      chunk(b'iTXt', b'parameters\0\0\0\0\0' + text),
                      chunk(b'tEXt', b'parameters\0' + text)):
            data = image_payload(png(after=field))
            with patch('builtins.open', side_effect=AssertionError('disk access')), \
                    patch('zlib.decompress', side_effect=AssertionError('unbounded')), \
                    patch.object(media.metadata, 'parse_bytes', wraps=media.metadata.parse_bytes) as parse:
                result = inspect_media(data)
                parse.assert_called_once()
                self.assertNotIn(b'zTXt', parse.call_args.args[0])
                self.assertNotIn(b'iTXt', parse.call_args.args[0])
            self.assertTrue(result['has_metadata'] and result['matched'])
            self.assertEqual((result['model'], result['negative']), ('paper', 'blur'))
            self.assertEqual(result['sampler']['seed_text'], str(2**64 - 1))
            self.assertEqual(result['groups'][0]['loras'][0]['model_weight'], 0.0)
            self.preview(result, (160, 60))

    def test_comfy_graph_and_lora_only(self):
        graph = {'1': {'class_type': 'CheckpointLoaderSimple', 'inputs': {'ckpt_name': 'base.safetensors'}},
                 '2': {'class_type': 'LoraLoader', 'inputs': {'model': ['1', 0], 'lora_name': 'ink',
                                                             'strength_model': .4, 'strength_clip': 0.0}},
                 '3': {'class_type': 'CLIPTextEncode', 'inputs': {'text': '青山'}},
                 '4': {'class_type': 'CLIPTextEncode', 'inputs': {'text': '沙漠'}},
                 '5': {'class_type': 'KSampler', 'inputs': {'positive': ['3', 0], 'negative': ['4', 0],
                                                           'model': ['2', 0], 'seed': 2**60 + 3}}}
        result = inspect_media(drawing(graph))
        self.assertTrue(result['has_metadata'])
        self.assertEqual((result['source'], result['positive'], result['negative'], result['model']),
                         ('comfyui', '青山', '沙漠', 'base.safetensors'))
        self.assertEqual(result['sampler']['seed_text'], str(2**60 + 3))
        self.assertEqual(result['groups'], [{'loras': [dict(name='ink', model_weight=.4,
                                                            clip_weight=0., active=True)]}])
        only = inspect_media(drawing({'2': graph['2']}))
        self.assertTrue(only['has_metadata'])
        self.assertEqual(only['groups'], result['groups'])
        disabled = {'class_type': 'LoraManager', 'inputs': {'loras': [
            {'name': 'chalk', 'active': False, 'strength': 0, 'clipStrength': -.3}]}}
        item = inspect_media(drawing({'3': disabled}))['groups'][0]['loras'][0]
        self.assertEqual(item, dict(name='chalk', model_weight=0., clip_weight=-.3, active=False))

    def _exif_image(self, fmt, comment, tag=0x9286):
        extra = self.Image.Exif()
        extra[tag] = b'ASCII\0\0\0' + comment.encode() if tag == 0x9286 else comment
        extra[0x013B] = 'synthetic-private'
        out = io.BytesIO()
        self.Image.new('RGB', (45, 360), 'red').save(out, fmt, exif=extra,
            icc_profile=b'synthetic-private', xmp=b'synthetic-private')
        return image_payload(out.getvalue())

    def test_jpeg_webp_exif_and_stripped_preview(self):
        for fmt in ('JPEG', 'WEBP'):
            for comment in ('synthetic-private', PARAMS):
                result = inspect_media(self._exif_image(fmt, comment))
                self.assertEqual(result['has_metadata'], comment == PARAMS)
                self.assertEqual(result['matched'], comment == PARAMS)
                self.preview(result, (20, 160))

    def test_daily_steps_never_qualify_an_original(self):
        note = 'Daily walk\nSteps: 8000'
        cases = [(fmt, tag, self._exif_image(fmt, note, tag))
                 for fmt in ('JPEG', 'WEBP') for tag in (0x9286, 0x010E)]
        cases.append(('PNG', 'parameters', image_payload(png(chunk(b'tEXt', b'parameters\0' + note.encode())))))
        for fmt, tag, payload in cases:
            with self.subTest(fmt=fmt, tag=tag):
                result = inspect_media(payload)
                self.assertFalse(result['matched'] or result['has_metadata'])
                self.assertEqual(result['source'], 'none')
                self.assertFalse(result['positive'] or result['negative'] or result['sampler'] or result['groups'])
                self.preview(result, (160, 60) if fmt == 'PNG' else (20, 160))

    def test_a1111_image_needs_generation_fields_or_lora(self):
        def inspect_params(value):
            return inspect_media(image_payload(png(chunk(b'zTXt', b'parameters\0\0' + zlib.compress(value.encode())))))

        for params in ('Steps: 8000, Size: 400x300, Model: Watch', 'Steps: 1, Sampler: , Seed: unknown',
                       'Steps: 0, Sampler: Euler', 'Steps: 20, CFG scale: NaN'):
            with self.subTest(params=params):
                result = inspect_params('Daily walk\n' + params)
                self.assertFalse(result['has_metadata'] or result['matched'])
                self.assertEqual(result['size'], [320, 120])
        for params in ('Sampler: Euler', 'CFG scale: 0', 'Seed: 0', 'Seed: 9, Size: 1x1'):
            with self.subTest(params=params):
                result = inspect_params('paper boat\nSteps: 7, ' + params)
                self.assertTrue(result['has_metadata'] and result['matched'])
                self.assertEqual((result['source'], result['positive']), ('a1111', 'paper boat'))
        lora = inspect_params('<lora:ink:0.5:0>\nSteps: 12')
        self.assertTrue(lora['has_metadata'])
        self.assertEqual(lora['groups'][0]['loras'][0]['clip_weight'], 0.0)
        text = inspect_media({'text': 'paper boat\nSteps: 7'})
        self.assertTrue(text['matched'])
        self.assertEqual(text['sampler']['steps'], 7)

    def test_byte_and_pixel_boundaries(self):
        raw = png()
        extra = 8 * 1024 * 1024 - len(raw) - 12
        exact = png(chunk(b'raNd', b'x' * extra))
        self.assertEqual(len(exact), 8 * 1024 * 1024)
        self.preview(inspect_media(image_payload(exact)), (160, 60))
        self.preview(inspect_media(image_payload(png(size=(4000, 4000)))), (160, 160))
        with patch.object(media.metadata, 'parse_bytes') as parse, patch.object(self.Image, 'open') as opening:
            for data in (exact + b'x', png(size=(4000, 4001), data=b'x'), png(size=(0, 3), data=b'x')):
                with self.assertRaises(CliError):
                    inspect_media(image_payload(data))
            opening.assert_not_called()
            parse.assert_not_called()

    def test_compressed_budget_counts_discarded_chunks_and_after_idat(self):
        from PIL import PngImagePlugin
        settings = (self.Image.MAX_IMAGE_PIXELS, PngImagePlugin.MAX_TEXT_CHUNK, PngImagePlugin.MAX_TEXT_MEMORY)
        block = zlib.compress(b'x' * (1024 * 1024))
        ztxt = chunk(b'zTXt', b'Other\0\0' + block)
        itxt = chunk(b'iTXt', b'Other\0\1\0\0\0' + block)
        iccp = chunk(b'iCCP', b'profile\0\0' + zlib.compress(b'x'))
        self.preview(inspect_media(image_payload(png(ztxt, after=itxt))), (160, 60))
        with patch.object(media.metadata, 'parse_bytes') as parse, patch.object(self.Image, 'open') as opening:
            for data in (png(ztxt, itxt, after=iccp), png(iccp, ztxt, after=itxt),
                         png(chunk(b'zTXt', b'parameters\0\0' + zlib.compress(b'x' * (2**21 + 1)))),
                         png(chunk(b'iTXt', b'k\0\1\0\0\0' + block[:-1])),
                         png(chunk(b'zTXt', b'k\0\0' + block + block)), png(chunk(b'iCCP', b'p\0\0bad'))):
                with self.assertRaises(CliError):
                    inspect_media(image_payload(data))
            opening.assert_not_called()
            parse.assert_not_called()
        self.assertEqual(settings, (self.Image.MAX_IMAGE_PIXELS, PngImagePlugin.MAX_TEXT_CHUNK,
                                    PngImagePlugin.MAX_TEXT_MEMORY))

    def test_structural_errors_and_bounded_graph_before_parse(self):
        raw = png()
        graph = {'0': {'class_type': 'PrimitiveString', 'inputs': {'value': 'ink'}},
                 'sampler': {'class_type': 'KSampler', 'inputs': {'positive': ['16', 0]}}}
        for i in range(1, 17):
            graph[str(i)] = {'class_type': 'JoinStringMulti', 'inputs': {
                'string_1': [str(i - 1), 0], 'string_2': [str(i - 1), 0]}}
        with patch.object(media.metadata, 'parse_bytes') as parse:
            for data in (drawing(graph), image_payload(raw[:-1]), image_payload(raw[:-1] + b'\0'),
                         image_payload(png(data=b'bad')), image_payload(b'GIF89a!'), image_payload(b'RIFF1234WEBP')):
                with self.assertRaises(CliError):
                    inspect_media(data)
            parse.assert_not_called()
        with patch.object(media.metadata, 'parse_bytes', side_effect=RuntimeError('synthetic-private')):
            with self.assertRaises(CliError) as exc:
                inspect_media(image_payload(raw))
            self.assertNotIn('synthetic-private', str(exc.exception))

    def test_serialized_image_inspection_does_not_block_text(self):
        entered, release, second = threading.Event(), threading.Event(), threading.Event()
        payload = image_payload(png())
        original = media.metadata.parse_bytes

        def parse(data):
            if entered.is_set():
                second.set()
            entered.set()
            if not release.wait(3):
                raise AssertionError('timeout')
            return original(data)

        with patch.object(media.metadata, 'parse_bytes', side_effect=parse), ThreadPoolExecutor(2) as pool:
            first = pool.submit(inspect_media, payload)
            try:
                self.assertTrue(entered.wait(3))
                other = pool.submit(inspect_media, payload)
                self.assertTrue(inspect_media({'text': '正向：山水'})['matched'])
                self.assertFalse(second.wait(.05))
            finally:
                release.set()
            self.assertEqual(first.result(), other.result())
            self.assertTrue(second.is_set())


class NovelAITests(unittest.TestCase):
    def meta(self, **extra):
        data = {
            "prompt": "1girl, castle, best quality",
            "uc": "lowres, bad anatomy",
            "steps": 28, "scale": 4.5, "seed": 123456,
            "sampler": "k_euler_ancestral", "noise_schedule": "karras",
            "width": 832, "height": 1216,
            "model_name": "NovelAI Diffusion V5",
            "v4_prompt": {"caption": {"base_caption": "1girl, castle, best quality",
                                      "char_captions": [{"char_caption": "artist:test, solo"}]}},
            "v4_negative_prompt": {"caption": {"base_caption": "lowres, bad anatomy"}},
        }
        data.update(extra)
        return data

    def test_nai_comment_metadata_and_import_fields(self):
        meta = self.meta()
        fields = [
            chunk(b'tEXt', b'Title\0NovelAI generated image'),
            chunk(b'tEXt', b'Software\0NovelAI'),
            chunk(b'tEXt', b'Comment\0' + json.dumps(meta).encode()),
            chunk(b'tEXt', b'Description\0plain prompt'),
        ]
        result = inspect_media(image_payload(png(*fields, size=(832, 1216))))
        self.assertTrue(result['has_metadata'] and result['matched'])
        self.assertEqual(result['source'], 'novelai')
        self.assertEqual(result['reason'], 'NovelAI V5 绘图元数据')
        self.assertEqual(result['model'], 'NovelAI Diffusion V5')
        self.assertEqual(result['size'], [832, 1216])
        self.assertEqual(result['positive'], '1girl, castle, best quality\nartist:test, solo')
        self.assertEqual(result['negative'], 'lowres, bad anatomy')
        self.assertEqual(result['sampler'],
                         {'steps': 28, 'cfg': 4.5, 'sampler': 'k_euler_ancestral',
                          'scheduler': 'karras', 'seed': 123456, 'seed_text': '123456'})
        self.assertEqual(result['groups'], [])
        self.assertTrue(result['preview_b64'])

    def test_nai_itxt_and_stealth_pngcomp(self):
        meta = self.meta()
        payload = json.dumps(meta).encode()
        itxt = chunk(b'iTXt', b'Comment\0\1\0\0\0' + zlib.compress(payload))
        result = inspect_media(image_payload(png(itxt, size=(830, 1210))))
        self.assertEqual(result['source'], 'novelai')
        self.assertEqual(result['positive'], '1girl, castle, best quality\nartist:test, solo')
        blob = gzip.compress(payload)
        bits = []
        for byte in b'stealth_pngcomp':
            for shift in range(7, -1, -1):
                bits.append((byte >> shift) & 1)
        for byte in len(blob).to_bytes(4, 'big'):
            for shift in range(7, -1, -1):
                bits.append((byte >> shift) & 1)
        for byte in blob:
            for shift in range(7, -1, -1):
                bits.append((byte >> shift) & 1)
        width = 512
        height = (len(bits) + width - 1) // width
        raw = bytearray()
        for y in range(height):
            raw.append(0)
            for x in range(width):
                idx = y * width + x
                bit = bits[idx] if idx < len(bits) else 0
                raw.extend((0, 0, 0, 254 + bit))
        stealth_png = (b'\x89PNG\r\n\x1a\n'
                       + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0))
                       + chunk(b'IDAT', zlib.compress(bytes(raw))) + chunk(b'IEND', b''))
        result = inspect_media(image_payload(stealth_png))
        self.assertTrue(result['has_metadata'] and result['matched'])
        self.assertEqual(result['source'], 'novelai')
        self.assertEqual(result['positive'], '1girl, castle, best quality\nartist:test, solo')
        self.assertEqual(result['sampler']['seed'], 123456)
        self.assertEqual(result['size'], [832, 1216])
        plain = png(data=zlib.compress((b'\0' + b'\x80' * 320) * 120))
        self.assertEqual(inspect_media(image_payload(plain))['source'], 'none')

    def test_nai_lora_weights_and_bounds(self):
        meta = self.meta(lora_unet_weights={"style.safetensors": 0.7, "off.safetensors": 0},
                         lora_clip_weights={"style.safetensors": 0.3})
        result = inspect_media(image_payload(png(chunk(b'tEXt', b'Comment\0' + json.dumps(meta).encode()),
                                                 size=(832, 1216))))
        self.assertEqual(result['source'], 'novelai')
        self.assertEqual(result['groups'], [{'loras': [
            {'name': 'style.safetensors', 'model_weight': 0.7, 'clip_weight': 0.3, 'active': True},
            {'name': 'off.safetensors', 'model_weight': 0.0, 'clip_weight': 0.0, 'active': False},
        ]}])
        bad = self.meta(lora_unet_weights={"bad.safetensors": "nan"},
                        lora_clip_weights={"onlyclip.safetensors": 0.4})
        result = inspect_media(image_payload(png(chunk(b'tEXt', b'Comment\0' + json.dumps(bad).encode()),
                                                 size=(832, 1216))))
        self.assertEqual(result['source'], 'novelai')
        self.assertEqual(result['groups'], [{'loras': [
            {'name': 'onlyclip.safetensors', 'model_weight': 0.4, 'clip_weight': 0.4, 'active': True},
        ]}])
        huge = self.meta(prompt='x' * 20000,
                         v4_prompt={"caption": {"base_caption": 'x' * 20000, "char_captions": []}})
        result = inspect_media(image_payload(png(chunk(b'tEXt', b'Comment\0' + json.dumps(huge).encode()),
                                                 size=(832, 1216))))
        self.assertEqual(len(result['positive']), 16384)

    def test_nai_empty_v4_negative_falls_back_to_uc(self):
        meta = self.meta(v4_negative_prompt={"caption": {"base_caption": "   ", "char_captions": []}},
                         uc='fallback negative words')
        result = inspect_media(image_payload(png(chunk(b'tEXt', b'Comment\0' + json.dumps(meta).encode()),
                                                 size=(832, 1216))))
        self.assertEqual(result['source'], 'novelai')
        self.assertEqual(result['negative'], 'fallback negative words')

    def test_nai_rgb_stealth_rgbcomp(self):
        meta = self.meta()
        blob = gzip.compress(json.dumps(meta).encode())
        bits = []
        for byte in b'stealth_rgbcomp':
            for shift in range(7, -1, -1):
                bits.append((byte >> shift) & 1)
        for byte in len(blob).to_bytes(4, 'big'):
            for shift in range(7, -1, -1):
                bits.append((byte >> shift) & 1)
        for byte in blob:
            for shift in range(7, -1, -1):
                bits.append((byte >> shift) & 1)
        width = 128
        height = (len(bits) + width * 3 - 1) // (width * 3)
        raw = bytearray()
        index = 0
        for _ in range(height):
            raw.append(0)
            for _ in range(width * 3):
                raw.append(bits[index] if index < len(bits) else 0)
                index += 1
        rgb_png = (b'\x89PNG\r\n\x1a\n'
                   + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
                   + chunk(b'IDAT', zlib.compress(bytes(raw))) + chunk(b'IEND', b''))
        result = inspect_media(image_payload(rgb_png))
        self.assertTrue(result['has_metadata'] and result['matched'])
        self.assertEqual(result['source'], 'novelai')
        self.assertEqual(result['positive'], '1girl, castle, best quality\nartist:test, solo')
        self.assertEqual(result['sampler']['seed'], 123456)


class ZmlCompatTests(unittest.TestCase):
    def test_zml_chain_and_prompt_composer_via_inspect_media(self):
        lora_data = json.dumps({'entries': [
            dict(item_type='lora', enabled=True, lora_name='A.safetensors', weight=.8, clip_weight=.6),
            dict(item_type='lora', enabled=False, lora_name='Disabled.safetensors', weight=1),
        ]}, ensure_ascii=False)
        g = {
            '10': {'class_type': 'CheckpointLoaderSimple', 'inputs': {'ckpt_name': 'moss_test.safetensors'}},
            '1': {'class_type': 'ZmlPowerLoraLoader', 'inputs': {'lora_loader_data': lora_data, 'model': ['10', 0]}},
            '2': {'class_type': 'ZmlLoraLoaderModelOnly', 'inputs': {'模型': ['1', 0], 'lora_名称': 'SingleZml.safetensors', '模型_强度': .55}},
            '3': {'class_type': 'promptComposerTextMultiple', 'inputs': {'text_1': '第一段 layout', 'text_2': '第二段 描述'}},
            '4': {'class_type': 'CLIPTextEncode', 'inputs': {'text': ['3', 0], 'clip': ['10', 1]}},
            '5': {'class_type': 'CLIPTextEncode', 'inputs': {'text': '负向', 'clip': ['10', 1]}},
            '20': {'class_type': 'KSampler', 'inputs': {'model': ['2', 0], 'positive': ['4', 0], 'negative': ['5', 0],
                                                     'seed': 12345, 'steps': 12, 'cfg': 1.0, 'sampler_name': 'er_sde',
                                                     'scheduler': 'simple'}},
        }
        result = inspect_media(drawing(g))
        self.assertEqual(result['source'], 'comfyui')
        self.assertEqual(result['positive'], '第一段 layout 第二段 描述')
        self.assertEqual(result['negative'], '负向')
        self.assertIn('moss_test', result['model'])
        loras = {l['name']: (l['model_weight'], l['clip_weight']) for grp in result['groups'] for l in grp.get('loras', [])}
        self.assertEqual(loras, {'A.safetensors': (.8, .6), 'SingleZml.safetensors': (.55, .55)})


if __name__ == '__main__':
    unittest.main()
