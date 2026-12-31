"""Gallery integration through the real plugin host and an isolated state directory."""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
from contextlib import closing
from datetime import datetime
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PIL import Image, PngImagePlugin

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ('py', 'web')]
# The gallery deliberately rejects user sources inside the program directory.
TEMP = tempfile.TemporaryDirectory(dir=ROOT.parent, prefix='shelf-data-')
unittest.addModuleCleanup(TEMP.cleanup)
HOME = Path(TEMP.name)
for key in list(os.environ):
    if key.startswith(('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_')):
        del os.environ[key]
os.environ.update(AGENT_BRIDGE_HOME=str(HOME), AGENT_BRIDGE_ROOT=str(ROOT),
                  EXTRACTOR_HOME=str(HOME / 'extractor'), INTAKE_STATE=str(HOME), INTAKE_VAULT=str(HOME))
(HOME / 'config.json').write_text('{}')
from agentbridge import bridge_share, plugins, config, sqlite_util
from agentbridge.output import CliError
from agentbridge.services import gallery


def picture(path, title):
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = PngImagePlugin.PngInfo()
    meta.add_text('Software', 'NovelAI')
    meta.add_text('Comment', json.dumps(dict(prompt=title, uc='dust', seed=18446744073709551001,
                                              sampler='k_euler', steps=20)))
    Image.new('RGB', (32, 32), 'teal').save(path, pnginfo=meta)


def ref(row):
    return {k: row[k] for k in ('scope', 'relative', 'version', 'trash_id') if k in row}


class GalleryShelfTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        plugins.discover()
        cls.routes = {(m, p.split('/')[-1]): f for m, p, f in plugins.all_routes() if p.startswith('/api/gallery/')}

    def setUp(self):
        data = tempfile.TemporaryDirectory(dir=HOME)
        self.addCleanup(data.cleanup)
        base = Path(data.name)
        self.output, self.other = base / 'out', base / 'external'
        self.src = self.output / 'night' / 'a.png'
        picture(self.src, 'orchard')
        picture(self.other / 'night' / 'a.png', 'harbour')
        (self.output / 'test.mp4').write_bytes(b'no metadata')
        (self.output / 'ignored.txt').write_text('not a picture')

        def state(sub=''):
            p = base / 'state' / sub
            p.mkdir(parents=True, exist_ok=True)
            return p
        for mock in [patch.object(config, 'output_dir', return_value=self.output),
                     patch.object(config, 'state_dir', side_effect=state)]:
            mock.start()
            self.addCleanup(mock.stop)
        context = plugins.request_context('admin', '127.0.0.1')
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def get(self, name, **data):
        return plugins.call_route(self.routes['GET', name], {k: [str(v)] for k, v in data.items()})

    def post(self, name, **data):
        return plugins.call_route(self.routes['POST', name], {}, data)

    def first(self):
        return self.get('list', kind='image')['items'][0]

    def test_inline_tags_reindex_without_losing_overrides_or_name_search(self):
        picture(self.src, '<lora:brush:-0.55:0>\nleaf')
        item = self.first()
        self.post('edit', **ref(item), negative='override')
        shelf = sys.modules[self.routes['GET', 'list'].__module__]
        with shelf.database() as db, sqlite_util.immediate_tx(db):
            db.execute('UPDATE media SET parser=10,auto=?', (json.dumps({'positive':'old'}),))
        row = self.get('list', q='brush')['items'][0]
        self.assertEqual((row['positive'], row['negative']), ('leaf', 'override'))
        self.assertEqual(self.get('detail', **ref(row))['auto']['loras'][0]['clip_weight'], 0)

    def test_cover_match_uses_exact_relative_name_and_rejects_ambiguity(self):
        from agentbridge.services import lora
        rows = [dict(name='Ink', rel='A/Ink.safetensors', preview='a.png'),
                dict(name='Ink', rel='B/Ink.safetensors', preview='b.png')]
        with patch.object(lora, 'scan_loras', return_value=rows) as scan:
            data = self.post('lora-info', names=['Ink', 'B/INK', 'missing'])['items']
        scan.assert_called_once()
        self.assertIn('warning', data[0])
        self.assertEqual(data[1]['preview'], 'b.png')
        self.assertIn('warning', data[2])
        with patch.object(lora, 'scan_loras', return_value=rows[1:]):
            self.assertIn('warning', self.post('lora-info', names=['A/Ink'])['items'][0])

    def test_lora_baseline_filter(self):
        meta = PngImagePlugin.PngInfo()
        graph = {'1': dict(class_type='LoraLoader', inputs=dict(lora_name='sub/Ink.safetensors',
                 strength_model=.6, strength_clip=0)),
                 '2': dict(class_type='KSampler', inputs=dict(model=['1', 0], seed=0, steps=20))}
        meta.add_text('prompt', json.dumps(graph))
        Image.new('RGB', (32, 32)).save(self.src, pnginfo=meta)
        self.assertEqual(self.get('list', kind='image', lora='other.safetensors')['count'], 0)
        self.assertEqual(self.get('list', kind='image', lora='ink.safetensors')['count'], 1)

    def test_lora_combination(self):
        meta = PngImagePlugin.PngInfo()
        graph = {'1': dict(class_type='LoraLoader', inputs=dict(lora_name='sub/Ink.safetensors',
                 strength_model=.6, strength_clip=0)),
                 '2': dict(class_type='LoraLoader', inputs=dict(model=['1', 0], lora_name='B.safetensors',
                 strength_model=.5, strength_clip=1)),
                 '3': dict(class_type='KSampler', inputs=dict(model=['2', 0], seed=0, steps=20))}
        meta.add_text('prompt', json.dumps(graph))
        Image.new('RGB', (32, 32)).save(self.src, pnginfo=meta)
        def search(*names):
            return self.get('list', kind='image', members=json.dumps(names))['items']
        self.assertFalse(search('Ink.safetensors'))
        self.assertFalse(search('B.safetensors', 'B.safetensors'))
        item, = search('B.safetensors', 'Ink.safetensors')
        self.assertEqual([(r['name'], r['model_weight'], r['clip_weight']) for r in item['loras']],
                         [('Ink.safetensors', .6, 0), ('B.safetensors', .5, 1)])

    def test_recorder_details_roundtrip_cache_and_replacement(self):
        row = dict(tag='<lora:ink:-0.3333:0>', fixed=False)
        fixed = dict(tag='<lora:boost:1>', fixed=True)
        for moss, k2 in (([row, fixed, row], []), ([], [row])):
            meta = PngImagePlugin.PngInfo()
            meta.add_text('bridge_style', json.dumps(dict(v=1, moss=moss, k2=k2)))
            Image.new('RGB', (32, 32), 'teal').save(self.src, pnginfo=meta)
            item = self.first()
            for _ in range(2):
                auto = self.get('detail', **ref(item))['auto']
                recipe = auto['bridge_style']
                self.assertEqual([r['name'] for r in auto['loras']], ['ink', 'boost', 'ink'] if moss else ['ink'])
                self.assertEqual(recipe['moss'], ' '.join([row['tag']] * 2) if moss else '')
                self.assertEqual(recipe['k2'], row['tag'] if k2 else '')
                if moss:
                    self.assertEqual(recipe['moss_all'], ' '.join(r['tag'] for r in moss))

    def test_local_browser_guards(self):
        self.assertGreaterEqual(len(self.routes), 8)
        for method, name in self.routes:
            if name not in {'list', 'detail', 'sources', 'thumb', 'source', 'edit', 'batch', 'trash', 'copies', 'semantic', 'lora-info'}:
                continue
            self.assertTrue(self.routes[method, name].local_browser_only)
            for role, ip in [('viewer', '127.0.0.1'), ('admin', '192.0.2.5'), (None, None)]:
                with plugins.request_context(role, ip), self.assertRaises(CliError) as found:
                    plugins.call_route(self.routes[method, name], {}, {})
                self.assertEqual(found.exception.code, 'forbidden')

    def test_mimi_dual_sampler_matches_template_without_relying_on_filename(self):
        root = ROOT / 'workflows' / '_builtin'
        graph = json.loads((root / 'mimi_moss_k2.api.json').read_text(encoding='utf-8'))
        sample = next(n for n in graph.values() if n['class_type'] == 'KSamplerAdvanced')
        inputs = sample['inputs']
        graph['bs_lora_0_0'] = dict(class_type='LoraLoaderModelOnly', inputs=dict(model=inputs['model']))
        inputs.update(model=['bs_lora_0_0', 0], noise_seed=42)
        def write():
            meta = PngImagePlugin.PngInfo()
            meta.add_text('prompt', json.dumps(graph))
            Image.new('RGB', (32, 32)).save(self.src, pnginfo=meta)
        write()
        item = self.first()
        self.assertIn('MIMI', item['workflow_match'])
        self.assertEqual(item['family'], 'K2')
        inputs['model'] = ['missing', 0]
        write()
        self.assertFalse(self.first()['workflow_match'])

    def test_local_workflow_match_tracks_renames_and_rejects_ambiguity(self):
        base = self.output.parent
        folder = base / 'user' / 'default' / 'workflows' / 'nested'
        folder.mkdir(parents=True)
        graph = dict(id='0be97bc1-0ea9-4372-b3b0-406a7c8bef1c',
                     nodes=[dict(id=16, type='KSampler'), dict(id=19, type='SaveImage')])
        tags = PngImagePlugin.PngInfo()
        tags.add_text('prompt', json.dumps({'16': {'class_type': 'KSampler', 'inputs': {'seed': 41}}}))
        tags.add_text('workflow', json.dumps(graph))
        Image.new('RGB', (32, 32)).save(self.src, pnginfo=tags)
        path = folder / '双采样.json'
        graph['nodes'].reverse()
        path.write_text(json.dumps(graph))
        original = config.path
        with patch.object(config, 'path', side_effect=lambda k: base if k == 'comfy_dir' else original(k)):
            item = self.first()
            self.assertEqual(item['workflow_match'], '双采样')
            path = path.rename(folder / '改名.json')
            auto = self.get('detail', **ref(item))['auto']
            self.assertEqual(auto['workflow_match'], '改名')
            self.assertNotIn('workflow_identity', auto)
            copy = folder / 'copy.json'
            copy.write_bytes(path.read_bytes())
            self.assertFalse(self.first()['workflow_match'])
            copy.unlink()
            graph['nodes'][0]['type'] = 'PreviewImage'
            path.write_text(json.dumps(graph))
            self.assertFalse(self.first()['workflow_match'])

    def test_tone_pages_follow_selected_order(self):
        self.src.unlink()
        for i in range(100):
            path = self.src.with_name(f'{i:03}.png')
            Image.new('RGB', (32, 32), 'red').save(path)
            os.utime(path, (1700000000 + i,) * 2)
        items = []
        snapshot = ''
        for _ in range(8):
            page = self.get('list', tone='red', sort='oldest', limit=48, offset=len(items), snapshot=snapshot)
            snapshot = page['snapshot']
            items.extend(row['name'] for row in page['items'])
            if not page['more'] and not page['pending']:
                break
        self.assertEqual(items, [f'{i:03}.png' for i in range(100)])

    def test_tone_retries_read_error_but_finishes_undecodable_files(self):
        Image.new('RGB', (32, 32), 'red').save(self.src)
        self.src.with_name('broken.png').write_bytes(b'broken')
        self.get('list', kind='image')
        original = Path.open

        def locked(path, *args, **kwargs):
            if path == self.src:
                raise PermissionError('sharing violation')
            return original(path, *args, **kwargs)

        with patch.object(Path, 'open', locked):
            first = self.get('list', tone='red')
        self.assertEqual((first['count'], first['pending']), (0, 1))
        again = self.get('list', tone='red', snapshot=first['snapshot'])
        self.assertEqual((again['count'], again['pending']), (1, 0))

    def test_tone_is_lazy_versioned_and_combines_with_manual_color(self):
        shelf = sys.modules[self.routes['GET', 'list'].__module__]
        photo = Image.new('RGBA', (32, 32), (0, 0, 255, 0))
        photo.paste('red', (0, 0, 8, 32))
        photo.save(self.src)
        with patch.object(shelf, '_image_tone', wraps=shelf._image_tone) as decode:
            first = self.first()
            decode.assert_not_called()
            key = shelf.note_key(first['scope'], first['relative'])
            plugins.call_capability('annotations.update', dict(type='gallery', id=key, color='blue'), plugin='annotations')
            self.assertEqual(self.get('list', tone='red', color='blue')['count'], 1)
            self.assertEqual(self.get('list', tone='blue')['count'], 0)
            self.assertEqual(self.get('list', tone='red', color='red')['count'], 0)
            self.assertEqual(decode.call_count, 1)
            Image.new('RGB', (48, 32), 'blue').save(self.src)
            self.assertEqual(self.get('list', tone='blue')['count'], 1)
            self.assertEqual(decode.call_count, 2)
        with self.assertRaises(CliError):
            self.get('list', tone='unknown')

    def test_mark_filter_intersection_and_sorted_pages(self):
        first = self.first()
        key = json.dumps([first['scope'],first['relative']], separators=(',', ':'))
        self.post('batch', action='favorite', enabled=True, items=[ref(first)])
        plugins.call_capability('annotations.update', dict(type='gallery', id=key, color='blue',
                                tags=['day','cool']), plugin='annotations')
        picture(self.output / 'b.png', 'test')
        mixed = dict(fav=1, color='blue', marked=1, tagged=1, tag='Day，cool')
        self.assertEqual(self.get('list', **mixed)['count'], 1)
        self.assertEqual(self.get('list', **dict(mixed, noted=1))['count'], 0)
        self.assertEqual(self.get('list', tag='day,other')['count'], 0)
        self.assertEqual(self.get('list', tag='day,other', match='any')['count'], 1)
        result = self.get('list', kind='image', sort='reverse', limit=1)
        self.assertEqual(result['items'][0]['name'], 'b.png')
        page = self.get('list', kind='image', sort='reverse', limit=1, snapshot=result['snapshot'], offset=1)
        self.assertEqual(page['items'][0]['name'], 'a.png')
        with self.assertRaises(CliError):
            self.get('list', sort='unknown')

    def test_active_model_chain_switch_and_filters(self):
        graph = {}
        def add(key, kind, **inputs):
            graph[key] = dict(class_type=kind, inputs=inputs)
            return [key, 0]
        first = add('a', 'UNETLoader', unet_name='moss_v2.safetensors')
        other = add('b', 'UNETLoader', unet_name='anima-v3.safetensors')
        final = add('c', 'UNETLoader', unet_name='RedCraft2-Krea2RedMix2.1-Int8.safetensors')
        first_pass = add('d', 'KSampler', model=first, seed=1, latent_image=['empty', 0])
        index = add('e', 'Any Switch (rgthree)', any_01=add('f', 'ImpactInt', value=1))
        model = add('g', 'easy anythingIndexSwitch', index=index, value0=other, value1=final)
        output = add('h', 'KSamplerAdvanced', model=model, noise_seed=2, latent_image=first_pass)
        add('x', 'SaveImage', images=add('block', 'easy blocker', **{'continue':False, 'in':first_pass}))
        add('y', 'SaveImage', images=add('decode', 'VAEDecode', samples=output))
        tags = PngImagePlugin.PngInfo()
        tags.add_text('prompt', json.dumps(graph))
        Image.new('RGB', (32, 32)).save(self.src, pnginfo=tags)
        self.assertEqual(self.first()['families'], ['MOSS', 'K2'])
        self.assertEqual(self.get('list', family='MOSS')['count'], 1)
        self.assertEqual(self.get('list', family='Anima')['count'], 0)

    def test_nai_version_requires_explicit_evidence(self):
        for model, want in [('nai-diffusion-4-5-full', 'NAI 4.5'), ('NAI5', 'NAI 5'), ('', 'NAI')]:
            tags = PngImagePlugin.PngInfo()
            tags.add_text('Software', 'NovelAI')
            tags.add_text('Comment', json.dumps(dict(model=model, prompt='sky')))
            Image.new('RGB', (32, 32)).save(self.src, pnginfo=tags)
            self.assertEqual(self.first()['family'], want)
            self.assertEqual(self.get('list', family='NAI')['count'], 1)

    def test_workflow_name_is_independent_of_model_and_prompt(self):
        tags = PngImagePlugin.PngInfo()
        tags.add_text('prompt', json.dumps({'1': {'class_type': 'KSampler', 'inputs': {'seed': 123}}}))
        tags.add_text('workflow', json.dumps({'nodes': [], 'extra': {'workflow_name': 'private/双采样'}}))
        Image.new('RGB', (32, 32)).save(self.src, pnginfo=tags)
        item = self.first()
        self.assertEqual((item['source'], item['family'], item['workflow_name']), ('comfyui', '', '双采样'))
        auto = self.get('detail', **ref(item))['auto']
        self.assertEqual(auto['settings']['seed'], '123')
        self.assertEqual(auto['workflow_name'], '双采样')

    def test_move_tree_from_snapshot_across_sources_preserves_structure_and_conflicts(self):
        for i in range(102):
            picture(self.output / 'night' / 'nested' / f'{i}.png', 'moon')
        note = self.src.with_suffix('.json')
        note.write_text('{}')
        scope = self.first()['scope']
        other = self.post('source', action='add', path=str(self.other))['scope']
        self.assertEqual(self.post('destinations', scope=other, folder='')['folders'], ['night'])
        page = self.get('list', scope=scope, folder='night', q='orchard', limit=1)
        self.assertEqual(page['folder_media_count'], 103)
        move = dict(action='move', scope=scope, folder='night', target_scope=other, target_rel='',
                    snapshot=page['snapshot'], count=103, confirm=True)
        for overrides in (dict(confirm=False), dict(count=1), dict(target_scope=scope, target_rel='night/sub'),
                          dict(target_rel='../bad'), dict(target_rel='.bridge-studio-trash')):
            with self.assertRaises(CliError):
                self.post('files', **{**move, **overrides})
        unchanged = (self.other / 'night' / 'a.png').read_bytes()
        picture(self.output / 'night' / 'nested' / '1.png', 'changed generation')
        result = self.post('files', **move)
        self.assertEqual((result['success'], result['failed']), (101, 2))
        self.assertTrue((self.other / 'night' / 'nested' / '101.png').is_file())
        self.assertEqual((self.other / 'night' / 'a.png').read_bytes(), unchanged)
        self.assertTrue(self.src.exists() and note.exists())
        self.assertTrue((self.output / 'night' / 'nested' / '1.png').exists())
        with self.assertRaises(CliError):
            self.post('files', **move)
        selected = self.get('list', scope=scope, folder='night', kind='image', q='orchard')['items'][0]
        result = self.post('files', action='move', items=[ref(selected)], target_scope=other,
                           target_rel='album', confirm=True)
        self.assertEqual(result['success'], 1)
        self.assertTrue((self.other / 'album' / 'a.png').exists())
        self.assertFalse(self.src.exists())

    def test_clean_copy_does_not_touch_source(self):
        src = self.src.read_bytes()
        item = self.first()
        self.assertEqual(item['family'], 'NAI')
        copy = self.post('copies', **ref(item))
        result = self.get('copies')
        self.assertEqual(result['count'], 1)
        self.assertEqual(copy['scope'], 'share')
        path = Path(result['directory']) / copy['name']
        self.assertEqual(path.parent.name, 'Share')
        self.assertEqual(src, self.src.read_bytes())
        with Image.open(self.src) as original, Image.open(path) as clean:
            self.assertEqual(clean.info, {})
            self.assertEqual(clean.size, original.size)
            self.assertEqual(clean.tobytes(), original.tobytes())
        self.assertEqual(self.post('copies', **ref(item))['relative'], path.name)
        ctx = next(c for c in plugins.discover() if c.plugin_id == 'gallery')
        self.assertEqual(ctx.gallery_resolve(**ref(copy)), path)
        path.write_bytes(src)
        with self.assertRaises(CliError):
            ctx.gallery_resolve(**ref(copy))
        with self.assertRaises(CliError):
            self.post('copies', **ref(self.get('list', kind='video')['items'][0]))

    def test_gallery_bridge_share_roundtrip_and_cleanup(self):
        graph = {'1': {'class_type': 'CLIPTextEncode', 'inputs': {'text': 'orchard'}},
                 '2': {'class_type': 'KSampler', 'inputs': {'positive': ['1', 0]}},
                 '3': {'class_type': 'VAEDecode', 'inputs': {'samples': ['2', 0]}},
                 '4': {'class_type': 'SaveImage', 'inputs': {'images': ['3', 0]}}}
        ctx = next(c for c in plugins.discover() if c.plugin_id == 'gallery')
        for text, version in [('orchard', 'BS03'), ('{"scene":"lake"}', 'BS04'), ('ambiguous', 'BS03')]:
            graph['1']['inputs']['text'] = text
            if text == 'ambiguous':
                graph['5'] = {'class_type': 'KSampler', 'inputs': {}}
            meta = PngImagePlugin.PngInfo()
            meta.add_text('prompt', json.dumps(graph))
            meta.add_text('workflow', '{"nodes":[]}')
            meta.add_text('Comment', 'unrelated metadata')
            Image.new('RGBA', (34, 43), (5, 6, 7, 200)).save(self.src, pnginfo=meta)
            original = self.src.read_bytes()
            item = self.post('copies', mode='encrypted', **ref(self.first()))
            self.assertEqual(self.src.read_bytes(), original)
            self.assertEqual(item['scope'], 'encrypted')
            path = ctx.gallery_resolve(**ref(item))
            encoded = path.read_bytes()
            self.assertEqual(bridge_share.version(encoded), version)
            recipe = bridge_share.decode(encoded)
            self.assertEqual(recipe['prompt'], graph)
            self.assertEqual(recipe['workflow'], {'nodes': []})
            with Image.open(self.src) as src, Image.open(path) as out:
                self.assertEqual(src.tobytes(), out.tobytes())
                public = text if text != 'ambiguous' else 'BridgeShare · 仅配方（未公开提示词）'
                self.assertEqual(list(out.info.values()), [public])
            self.assertEqual(ref(self.post('copies', mode='encrypted', **ref(item))), ref(item))
        self.assertEqual(self.get('copies', scope='encrypted')['count'], 3)
        self.assertEqual(self.get('copies')['count'], 0)
        clean = self.post('copies', mode='share', **ref(item))
        with Image.open(ctx.gallery_resolve(**ref(clean))) as stripped:
            self.assertEqual(stripped.info, {})
        with self.assertRaises(CliError):
            self.post('copies', mode='encrypted', **ref(clean))

    def test_gallery_rejects_unsupported_and_sensitive_share_requests(self):
        for mode in ['encrypted', 'unknown', []]:
            with self.assertRaises(CliError):
                self.post('copies', mode=mode, **ref(self.first()))
        meta = PngImagePlugin.PngInfo()
        meta.add_text('prompt', json.dumps({'1': {'class_type': 'CLIPTextEncode',
                                                  'inputs': {'text': 'tree', 'api_key': 'test-only'}}}))
        Image.new('RGB', (32, 32)).save(self.src, pnginfo=meta)
        with self.assertRaises(CliError):
            self.post('copies', mode='encrypted', **ref(self.first()))
        self.assertEqual(self.get('copies', scope='encrypted')['count'], 0)
        self.assertEqual(self.get('copies')['count'], 0)

    def test_share_strips_stealth_and_preserves_transparency(self):
        img = Image.new('RGBA', (64, 32), (13, 26, 39, 255))
        img.putpixel((60,25), (120,130,140,0))
        bits = ''.join(format(b,'08b') for b in b'stealth_pngcomp')
        for j, bit in enumerate(bits):
            img.putpixel((j//32,j%32), (13,26,39,254+int(bit)))
        meta = PngImagePlugin.PngInfo()
        meta.add_itxt('workflow','{"nodes":["private"]}')
        img.save(self.src, pnginfo=meta)
        copy = self.post('copies', **ref(self.first()))
        path = Path(self.get('copies')['directory']) / copy['name']
        with Image.open(path) as clean:
            self.assertEqual(clean.info, {})
            self.assertEqual(clean.getpixel((60,25)), (120,130,140,0))
            self.assertTrue(all(clean.getpixel((i//32,i%32))[-1] == 255 for i in range(120)))

    def test_folder_and_json_filters(self):
        obj = dict(positive='云'*1_000_000, negative='雾'*1_000_000, model='krea_2.safetensors', settings={'seed':123})
        (self.output/'night'/'prompt.json').write_text(json.dumps(obj))
        (self.output/'ignored.json').write_text('{"unknown":true}')
        scope = self.first()['scope']
        root = self.get('list', scope=scope, folder='')
        self.assertEqual(root['folders'][0]['name'], 'night')
        page = self.get('list', scope=scope, folder='night', kind='json', family='K2', meta='1')
        self.assertEqual(page['count'], 1)
        self.assertEqual(page['items'][0]['url'], '')
        self.assertEqual(self.get('detail', **ref(page['items'][0]))['positive'], obj['positive'])
        self.post('source', action='rename', scope=scope, label='图像库')
        self.assertEqual(self.get('sources')['items'][0]['name'], '图像库')

    def test_calendar_and_date_filter_share_local_days_and_snapshot(self):
        for name, moment in [('night/a', '2024-02-28 23:59:59'), ('night/b', '2024-02-29 00:00:00'),
                             ('night/c', '2024-02-29 23:59:59'), ('march', '2024-03-01 00:00:00')]:
            path = self.output / (name + '.png')
            picture(path, 'orchard')
            stamp = datetime.fromisoformat(moment).timestamp()
            os.utime(path, (stamp, stamp))
        scope = self.get('sources')['items'][0]['scope']
        options = dict(scope=scope, folder='', kind='image', limit=1)
        page = self.get('list', **options)
        options['snapshot'] = page['snapshot']
        shelf = sys.modules[self.routes['GET', 'list'].__module__]
        with (patch.object(shelf.folders, '_tree_entries', side_effect=AssertionError('rescan')),
              patch.object(shelf, '_parse', side_effect=AssertionError('unexpected parse'))):
            calendar = self.get('calendar', **options)
        self.assertEqual({day: sum(values) for day, values in calendar['hours'].items()},
                         {'2024-02-28': 1, '2024-02-29': 2, '2024-03-01': 1})
        self.assertEqual(calendar['hours']['2024-02-29'], [1] + [0] * 22 + [1])
        self.assertEqual(calendar['snapshot'], page['snapshot'])
        day = dict(options, date_from='2024-02-29', date_to='2024-02-29')
        first, second = self.get('list', **day), self.get('list', offset=1, **day)
        self.assertEqual((first['count'], first['more'], second['more']), (2, True, False))
        self.assertEqual([p['items'][0]['name'] for p in (first, second)], ['c.png', 'b.png'])
        across = dict(day, date_to='2024-03-01', kind='')
        self.assertEqual(self.get('list', **across)['count'], 3)
        self.assertEqual(self.get('list', **dict(across, folder='night'))['count'], 2)
        self.post('batch', action='recycle', items=[ref(first['items'][0])])
        with self.assertRaises(CliError) as stale:
            self.get('calendar', **options)
        self.assertEqual(stale.exception.code, 'stale')
        self.assertEqual(sum(self.get('calendar')['hours']['2024-02-29']), 1)

    def test_calendar_groups_by_source_and_kind_and_excludes_future_files(self):
        scope = self.post('source', action='add', path=str(self.other))['scope']
        future = self.output / 'future.png'
        picture(future, 'future')
        stamp = datetime(2099, 1, 2).timestamp()
        os.utime(future, (stamp, stamp))
        (self.output / 'ignored.json').write_text('{}')
        for options, expected in [({}, 2), ({'scope': scope}, 1), ({'kind': 'video'}, 1),
                                  ({'kind': 'video', 'scope': scope}, 0)]:
            with self.subTest(options=options):
                data = self.get('calendar', **options)
                self.assertEqual(set(data), {'hours', 'today', 'snapshot'})
                self.assertEqual(sum(map(sum, data['hours'].values())), expected)
                self.assertNotIn('2099-01-02', data['hours'])
                listing = dict(kind='image', date_from='2020-01-01', date_to=data['today'])
                listing.update(options)
                self.assertEqual(self.get('list', **listing)['count'], expected)

    def test_calendar_rejects_remote_clients_and_invalid_ranges(self):
        self.assertTrue(self.routes['GET', 'calendar'].local_browser_only)
        for role, ip in [('viewer', '127.0.0.1'), ('admin', '192.0.2.5'), (None, None)]:
            with plugins.request_context(role, ip), self.assertRaises(CliError) as error:
                self.get('calendar')
            self.assertEqual(error.exception.code, 'forbidden')
        with self.assertRaises(CliError) as invalid:
            self.get('calendar', kind='json')
        self.assertEqual(invalid.exception.code, 'bad_param')
        for start, end in [('2024-01-02', '2024-01-01'), ('2025-02-29', '2025-03-01'),
                           ('2024-01-01', ''), ('', '2020-01-01'), ('20240102', '2024-02-01'),
                           ('2024-01-01', '9999-12-31')]:
            with self.assertRaises(CliError) as error:
                self.get('list', date_from=start, date_to=end)
            self.assertEqual(error.exception.code, 'bad_param')

    def test_multisource_and_favorites(self):
        self.post('source', action='add', path=str(self.other))
        result = self.get('list', file='night/a.png')
        self.assertNotIn(str(self.other), str(result))
        self.assertEqual(result['count'], 2)
        original, other = sorted(result['items'], key=lambda item: not item['default'])
        self.assertNotEqual(original['scope'], other['scope'])
        self.assertEqual(self.get('list', q='harbour')['items'][0]['scope'], other['scope'])
        self.assertEqual(self.get('list', limit=1, offset=1)['count'], 3)
        self.assertEqual(self.get('list', kind='video')['count'], 1)
        self.assertEqual(self.post('batch', action='favorite', enabled=True, items=[ref(other)])['success'], 1)
        self.assertEqual(self.get('list', fav=1)['items'][0]['scope'], other['scope'])
        self.assertFalse(gallery.load_fav())
        self.post('batch', action='favorite', enabled=True, items=[ref(original)])
        self.assertIn(str(self.src), gallery.load_fav())
        gallery.set_favorite('night/a.png', False)
        self.assertEqual(self.get('list', fav=1)['count'], 1)
        self.post('source', action='remove', scope=other['scope'])
        with self.assertRaises(CliError):
            self.get('detail', **ref(other))
        self.assertTrue((self.other / 'night' / 'a.png').is_file())

    def test_search_and_overrides_preserve_source(self):
        raw = hashlib.sha256(self.src.read_bytes()).digest()
        item = ref(self.first())
        info = self.get('detail', **item)
        self.assertEqual(info['positive'], 'orchard')
        self.assertEqual(info['settings']['seed'], '18446744073709551001')
        saved = self.post('edit', **item, positive='灯火', negative='')
        self.assertEqual(saved['auto']['positive'], 'orchard')
        self.assertEqual(saved['negative'], '')
        self.assertEqual(self.get('list', q='灯火')['count'], 1)
        self.assertEqual(self.get('list', q='orchard')['count'], 1)
        long_text = '光' * 999_987 + 'end-of-prompt'
        self.post('edit', **item, positive=long_text)
        short = self.get('list', q='end-of-prompt')['items'][0]
        self.assertLess(len(short['positive']), len(long_text))
        self.assertEqual(self.get('detail', **ref(short))['positive'], long_text)
        cleared = self.post('edit', **item, positive=None, negative=None)
        self.assertEqual(cleared['positive'], 'orchard')
        self.assertEqual(cleared['negative'], 'dust')
        self.assertEqual(raw, hashlib.sha256(self.src.read_bytes()).digest())
        with self.assertRaises(CliError):
            self.post('edit', **item, positive='x' * 1_000_001)

    def test_only_explicit_snapshot_pins_paging_and_revision_invalidates_it(self):
        folders = sys.modules[self.routes['GET', 'list'].__module__].folders
        first = self.get('list', limit=1)
        picture(self.output / 'more.png', 'new arrival')
        with patch.object(folders, '_scan', side_effect=AssertionError('unexpected rescan')):
            page = self.get('list', snapshot=first['snapshot'], offset=1, limit=1)
        self.assertEqual((page['snapshot'], page['count']), (first['snapshot'], 2))
        self.assertNotEqual(ref(first['items'][0]), ref(page['items'][0]))
        fresh = self.get('list', offset=1, limit=1)
        self.assertNotEqual(fresh['snapshot'], first['snapshot'])
        self.assertEqual((fresh['count'], folders.latest_snapshot()), (3, fresh['snapshot']))
        self.assertEqual(self.post('batch', action='recycle', items=[ref(fresh['items'][0])])['success'], 1)
        self.assertIsNone(folders.latest_snapshot())
        with self.assertRaises(CliError) as error:
            self.get('list', snapshot=fresh['snapshot'])
        self.assertEqual(error.exception.code, 'stale')
        self.assertEqual(self.get('list')['count'], 2)

    def test_tree_signature_invalidation_and_old_schema_migration(self):
        folders = sys.modules[self.routes['GET', 'list'].__module__].folders
        first = self.get('list', kind='image')
        self.assertIsNotNone(folders.latest_snapshot())
        # 只删除媒体文件、不改 revision：文件树签名变化必须让自动 latest 失效，显式快照仍固定。
        self.src.unlink()
        self.assertIsNone(folders.latest_snapshot())
        self.assertEqual(self.get('list', kind='image', snapshot=first['snapshot'])['count'], 1)
        fresh = self.get('list', kind='image')
        self.assertEqual(fresh['count'], 0)
        self.assertNotEqual(fresh['snapshot'], first['snapshot'])
        # 旧库缺少 tree_signature 列时应自动补齐。
        with tempfile.TemporaryDirectory(dir=HOME) as tmp:
            db_path = Path(tmp) / 'old.sqlite3'
            with closing(sqlite_util.connect(db_path, timeout=5.0)) as db:
                db.row_factory = sqlite3.Row
                db.executescript(
                    "CREATE TABLE gallery_snapshots(snapshot_id TEXT PRIMARY KEY, scope TEXT NOT NULL, "
                    "signature TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0, "
                    "created_ns INTEGER NOT NULL, expires_ns INTEGER NOT NULL);")
                folders._schema(db)
                cols = {row[1] for row in db.execute('PRAGMA table_info(gallery_snapshots)')}
                self.assertIn('tree_signature', cols)

    def test_replace_preserving_size_and_times_refreshes_only_unpinned_view(self):
        first = self.get('list', kind='image')
        old = first['items'][0]
        self.get('thumb', **ref(old))
        media = self.src.stat()
        folder = self.src.parent.stat()
        replacement = self.src.with_suffix('.new')
        replacement.write_bytes(self.src.read_bytes())
        os.utime(replacement, ns=(media.st_atime_ns, media.st_mtime_ns))
        replacement.replace(self.src)
        os.utime(self.src.parent, ns=(folder.st_atime_ns, folder.st_mtime_ns))
        fixed = self.get('list', kind='image', snapshot=first['snapshot'])
        self.assertEqual(ref(fixed['items'][0]), ref(old))
        for route in ('detail', 'thumb'):
            with self.assertRaises(CliError):
                self.get(route, **ref(old))
        fresh = self.get('list', kind='image')
        self.assertNotEqual(fresh['snapshot'], first['snapshot'])
        self.assertNotEqual(fresh['items'][0]['version'], old['version'])

    def test_one_catalog_per_batch_preserves_concurrent_manual_edit(self):
        shelf = sys.modules[self.routes['GET', 'list'].__module__]
        for i in range(10):
            picture(self.output / f'{i}.png', 'other')
        inspect = shelf.metadata.inspect_media
        source = self.get('sources')['items'][0]['scope']
        def during_parse(path, **kwargs):
            if path == self.src:
                # A second connection must be able to edit while the parser is reading.
                with shelf.database() as db:
                    db.execute('INSERT INTO media(scope,relative,version,manual) VALUES (?,?,?,?)',
                               (source, 'night/a.png', shelf.folders.version_for(path.stat()),
                                json.dumps({'positive': 'manually edited'})))
            return inspect(path, **kwargs)
        with patch.object(sqlite_util, 'connect', wraps=sqlite_util.connect) as connect, \
                patch.object(shelf.metadata, 'inspect_media', side_effect=during_parse):
            page = self.get('list', kind='image')
        self.assertEqual((page['count'], page['pending']), (11, 0))
        self.assertEqual(sum(call.args[0].name == 'folders.sqlite3' for call in connect.call_args_list), 1)
        item, = [row for row in page['items'] if row['name'] == self.src.name]
        self.assertEqual(item['positive'], 'manually edited')
        self.assertEqual(self.get('detail', **ref(item))['auto']['positive'], 'orchard')

    def test_unregistration_stops_a_running_batch(self):
        shelf = sys.modules[self.routes['GET', 'list'].__module__]
        picture(self.other / 'second.png', 'other')
        scope = self.post('source', action='add', path=str(self.other))['scope']
        inspect = shelf.metadata.inspect_media
        def unregister(path, **kwargs):
            if parse.call_count == 1:
                self.post('source', action='remove', scope=scope)
            return inspect(path, **kwargs)
        with patch.object(shelf.metadata, 'inspect_media', side_effect=unregister) as parse:
            with self.assertRaises(CliError) as error:
                self.get('list', scope=scope, kind='image')
            self.assertEqual(error.exception.code, 'stale')
            self.assertEqual(parse.call_count, 1)
        with shelf.database() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM media WHERE scope=?', (scope,)).fetchone())

    def test_reconciled_move_invalidates_prior_snapshot(self):
        folders = sys.modules[self.routes['GET', 'list'].__module__].folders
        original = self.get('list', kind='image')
        move = folders._move_no_replace

        def interrupted(*args):
            move(*args)
            raise OSError('after rename')

        with patch.object(folders, '_move_no_replace', side_effect=interrupted):
            result = self.post('batch', action='recycle', items=[ref(original['items'][0])])
        self.assertEqual(result['failed'], 1)
        self.assertFalse(self.src.exists())
        self.assertEqual(self.get('trash')['count'], 1)
        self.assertIsNone(folders.latest_snapshot())
        with self.assertRaises(CliError) as error:
            self.get('list', snapshot=original['snapshot'])
        self.assertEqual(error.exception.code, 'stale')
        self.assertEqual(self.get('list', kind='image')['count'], 0)

    def test_streaming_scan_publishes_only_complete_results(self):
        folders = sys.modules[self.routes['GET', 'list'].__module__].folders
        scan = folders._scan

        def stream(*args, **kwargs):
            for row in scan(*args, **kwargs):
                yield row
                row.clear()  # A streaming consumer must have consumed the row already.

        with patch.object(folders, '_scan', stream):
            first = self.get('list')
        self.assertEqual(first['count'], 2)

        def interrupted(*args, **kwargs):
            yield next(scan(*args, **kwargs))
            raise OSError('scan interrupted')

        with patch.object(folders, '_scan', interrupted), self.assertRaises(CliError):
            folders.snapshot()
        self.assertEqual(folders.latest_snapshot(), first['snapshot'])
        with patch.object(folders, '_scan', side_effect=AssertionError('unexpected rescan')):
            self.assertEqual(self.get('list')['snapshot'], first['snapshot'])
        self.assertEqual(self.get('list', snapshot=first['snapshot'])['count'], 2)

    def test_pending_counts_actual_versions_and_drains_on_same_page(self):
        shelf = sys.modules[self.routes['GET', 'list'].__module__]
        for i in range(132):
            picture(self.output / f'plain-{i:03d}.png', 'lake')
        # Exclude the video. A pre-parsed item outside the requested page must not
        # be counted just because it was not returned in that page.
        self.get('list', file='plain-131.png')
        with shelf._INDEX:
            page = self.get('list', kind='image', limit=3)
        self.assertEqual((page['count'], page['pending']), (133, 132))
        with patch.object(shelf.metadata, 'inspect_media', wraps=shelf.metadata.inspect_media) as inspect:
            for i in range(12):
                before = page['pending']
                if not before:
                    break
                token = {'snapshot': page['snapshot']} if i % 2 == 0 else {}
                page = self.get('list', kind='image', limit=3, **token)
                self.assertEqual(len(page['items']), 3)
                self.assertTrue(0 < before - page['pending'] <= 64)
                self.assertEqual(page['pending'], 132 - inspect.call_count)
            self.assertEqual(page['pending'], 0)
            self.assertEqual(self.get('list', kind='image', offset=100, limit=3)['pending'], 0)
            self.assertEqual(inspect.call_count, 132)
        with shelf._INDEX, patch.object(shelf, 'PARSER_VERSION', shelf.PARSER_VERSION + 1):
            self.assertEqual(self.get('list', kind='image', limit=3)['pending'], 133)

    def test_filtered_pending_progresses_outside_page_and_respects_filters(self):
        shelf = sys.modules[self.routes['GET', 'list'].__module__]
        paths = [self.output / f'fav-{i:03d}.png' for i in range(70)]
        for path in paths:
            picture(path, 'apricot')
        gallery.save_fav([str(path) for path in paths])
        with shelf._INDEX:
            first = self.get('list', fav=1, limit=2)
        self.assertEqual((first['count'], first['pending']), (70, 70))
        page = first
        for _ in range(10):
            if not page['pending']:
                break
            previous = page['pending']
            page = self.get('list', fav=1, limit=2, snapshot=first['snapshot'])
            self.assertLess(page['pending'], previous)
            self.assertEqual((page['count'], len(page['items'])), (70, 2))
        self.assertEqual(page['pending'], 0)
        with shelf._INDEX:
            self.assertEqual(self.get('list', snapshot=first['snapshot'])['pending'], 2)
            text = self.get('list', q='no such prompt', kind='image', snapshot=first['snapshot'])
            self.assertEqual((text['count'], text['pending']), (0, 1))
        done = self.get('list', q='orchard', kind='image', snapshot=first['snapshot'])
        self.assertEqual((done['count'], done['pending']), (1, 0))

    def test_bounded_index_handles_repeated_reads(self):
        for i in range(132):
            picture(self.output / f'item-{i:03d}.png', 'evening blossom')
        page = self.get('list', kind='image', limit=12)
        self.assertEqual(page['count'], 133)
        self.assertGreater(page['pending'], 0)
        for _ in range(10):
            if not page['pending']:
                break
            page = self.get('list', kind='image', q='blossom', limit=12)
        self.assertEqual(page['pending'], 0)
        self.assertEqual(page['count'], 132)
        ids = lambda r: {(x['scope'], x['relative']) for x in r['items']}
        later = self.get('list', kind='image', q='blossom', offset=12, limit=12)
        self.assertFalse(ids(page) & ids(later))
        self.assertEqual(len(ids(later)), 12)
        picture(self.output / 'item-050.png', 'a changed record')
        self.assertEqual(self.get('list', q='changed record')['count'], 1)
        self.assertEqual(self.get('list', q='blossom')['count'], 131)

    def test_saved_overrides_survive_enrichment_and_absent_annotations(self):
        row = ref(self.first())
        original = plugins.call_capability

        def partial(name, payload, plugin):
            if name.startswith('annotations.'):
                self.assertEqual(plugin, 'annotations')
                raise CliError('capability_not_found', 'disabled')
            return original(name, payload, plugin)

        with patch.object(plugins, 'call_capability', side_effect=partial):
            saved = self.post('edit', **row, positive='manual with plugin off')
            self.assertFalse(saved['annotations'])
            self.assertEqual(saved['auto']['positive'], 'orchard')
            self.assertEqual(self.get('list', q='manual with plugin off')['count'], 1)
            self.assertEqual(self.post('batch', action='tags', items=[row], tags=['blue'])['failed'], 1)
            self.assertEqual(self.post('batch', action='favorite', items=[row], enabled=True)['success'], 1)
        self.assertTrue(self.get('detail', **row)['annotations'])
        self.assertEqual(self.get('detail', **row)['positive'], 'manual with plugin off')

    def test_transient_read_failure_is_retried_and_handle_mismatch_rejected(self):
        module = sys.modules[self.routes['GET', 'list'].__module__]
        with patch.object(module.metadata, 'inspect_media', side_effect=PermissionError('busy')):
            page = self.get('list', kind='image')
            self.assertEqual(page['pending'], 1)
            row = ref(page['items'][0])
        unrelated = self.output.stat()
        # Substitute the actual open handle's identity, not the pathname check.
        with patch.object(os, 'fstat', return_value=unrelated):
            with self.assertRaises(CliError) as err:
                self.get('detail', **row)
            self.assertEqual(err.exception.code, 'version_conflict')
        self.assertEqual(self.get('detail', **row)['positive'], 'orchard')
        self.assertEqual(self.get('list', kind='image')['pending'], 0)

    def test_manual_video_and_invalid_actions(self):
        row = self.get('list', kind='video')['items'][0]
        self.assertNotIn('thumb', row)
        self.post('edit', **ref(row), positive='video-only keyword')
        self.assertEqual(self.get('list', q='video-only')['count'], 1)
        self.assertEqual(self.get('list', q='video-only', kind='image')['count'], 0)
        self.assertFalse(self.post('batch', action='favorite', items=[ref(row)], enabled='false')['success'])
        with self.assertRaises(CliError):
            self.get('thumb', **ref(row))
        with self.assertRaises(CliError):
            self.get('list', limit=0)

    def test_stale_version_is_not_a_write_target(self):
        stale = ref(self.first())
        self.post('edit', **stale, positive='before')
        picture(self.src, 'different file')
        with self.assertRaises(CliError):
            self.post('edit', **stale, positive='after')
        with self.assertRaises(CliError):
            self.get('thumb', **stale)
        self.assertEqual(self.first()['positive'], 'different file')
        for action in ['recycle', 'favorite', 'tags']:
            result = self.post('batch', action=action, items=[stale], tags=['updated'], enabled=True)
            self.assertEqual(result['failed'], 1)
        self.assertTrue(self.src.is_file())

    def test_batch_partial_failure_and_restoration(self):
        item = ref(self.first())
        self.post('edit', **item, positive='edited')
        bad = dict(item, relative='../night/a.png')
        result = self.post('batch', action='recycle', items=[bad, item])
        self.assertEqual([r['ok'] for r in result['results']], [False, True])
        self.assertFalse(self.src.exists())
        row = self.get('trash')['items'][0]
        self.assertEqual(row['relative'], 'night/a.png')
        self.assertEqual(self.get('list', kind='image')['count'], 0)
        self.assertEqual(self.post('batch', action='restore', items=[ref(row)])['success'], 1)
        self.assertTrue(self.src.exists())
        self.assertEqual(self.first()['positive'], 'edited')
        self.assertEqual(self.post('batch', action='restore', items=[ref(row)])['failed'], 1)
        self.assertEqual(self.get('trash')['count'], 0)

    def test_semantic_vectors_incremental_generation_and_prompt_filters(self):
        requests = []

        class Embeddings(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append((self.path, data))
                if 'input' in data:
                    vector = [0, 3] if data['input'] == '海洋' else [0, 0]
                else:
                    url = data['messages'][0]['content'][0]['image_url']['url']
                    blob = base64.b64decode(url.removeprefix('data:image/webp;base64,'), validate=True)
                    with Image.open(io.BytesIO(blob), formats=['WEBP']) as image:
                        red, _, blue = image.getpixel((0, 0))[:3]
                    vector = [4, 0] if red > blue else [0, 2]
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(dict(data=[dict(embedding=vector)])).encode())

        server = HTTPServer(('127.0.0.1', 0), Embeddings)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        def invoke(action, **data):
            return self.post('semantic', action=action, port=server.server_port, model='mock-clip', **data)

        for i in range(6):
            Image.new('RGB', (12, 12), 'red').save(self.output / f'{i}.png')
        # Simulate the time limit separately from the four-file batch limit.
        package = sys.modules[self.routes['POST', 'semantic'].__module__].__package__
        with patch(package + '.semantic.time') as clock:
            clock.monotonic.side_effect = [0, 5, 10]
            one = invoke('index')
        self.assertEqual((one['more'], one['ready'], one['total']), (True, 2, 7))
        with closing(sqlite3.connect(config.state_dir('gallery') / 'folders.sqlite3')) as db, db:
            db.execute('UPDATE gallery_snapshots SET expires_ns=?', (time.time_ns() + 10_000_000_000,))
        with patch(package + '.semantic.time') as clock:
            clock.monotonic.return_value = 0
            two = invoke('index', after=one['after'], snapshot=one['snapshot'])
        self.assertNotEqual(two['snapshot'], one['snapshot'])
        self.assertEqual((two['more'], two['added'], two['ready']), (True, 4, 6))
        last = invoke('index', after=two['after'], snapshot=two['snapshot'])
        self.assertEqual((last['more'], last['added'], last['ready']), (False, 1, 7))
        self.assertEqual(invoke('index')['more'], False)
        self.assertEqual(len(requests), 7)
        self.assertTrue(all(path == '/v1/embeddings' and data['model'] == 'mock-clip' for path, data in requests))
        found = invoke('search', query='海洋')['items'][0]
        self.assertEqual((found['relative'], found['score']), ('night/a.png', 1.0))
        red = base64.b64encode((self.output / '0.png').read_bytes()).decode()
        self.assertEqual(invoke('search', image=red)['items'][-1]['name'], 'a.png')
        self.assertEqual(len(invoke('search', query='海洋', filter='ORCHARD')['items']), 1)
        self.post('edit', **ref(found), positive='果园', negative='')
        self.post('batch', action='tags', items=[ref(found)], tags=['Blue'], mode='set')
        for keyword in ('果园', 'blue'):
            self.assertEqual(len(invoke('search', query='海洋', filter=keyword)['items']), 1)
        self.assertFalse(invoke('search', query='海洋', filter='dust')['items'])
        with self.assertRaisesRegex(CliError, '向量服务返回无效'):
            invoke('search', query='zero vector')
        with self.assertRaises(CliError):
            invoke('search', image='http://example.invalid/')
        picture(self.src, 'updated generation')
        self.assertEqual(invoke('search', query='海洋')['ready'], 6)
        calls = len(requests)
        self.assertEqual(invoke('index')['ready'], 7)
        self.assertEqual(len(requests), calls + 1)
        with self.assertRaises(CliError):
            invoke('clear')
        self.assertTrue(invoke('clear', confirm=True)['cleared'])
        self.assertEqual(invoke('search', query='海洋')['ready'], 0)

    def test_thumbnail_and_tag_search(self):
        row = ref(self.first())
        with patch.object(Image, 'open', wraps=Image.open) as decode:
            status, headers, blob = self.get('thumb', **row)
            self.assertEqual(self.get('thumb', **row)[2], blob)
            self.assertEqual(decode.call_count, 1)
        self.assertEqual((status, headers['Content-Type'], blob[8:12]), (200, 'image/webp', b'WEBP'))
        for mode, names in [('add', ['灯光', 'Blue']), ('remove', ['灯光'])]:
            result = self.post('batch', action='tags', items=[row], tags=names, mode=mode)
            self.assertEqual(result['success'], 1)
        self.assertEqual(self.get('list', q='BLUE')['count'], 1)
        self.assertEqual(self.get('list', tag='灯光')['count'], 0)
        self.assertEqual(self.get('list', tag='blue')['items'][0]['tags'], ['Blue'])
        self.post('batch', action='tags', items=[row], mode='set', tags=[])
        self.assertEqual(self.get('list', q='blue')['count'], 0)
        with self.assertRaises(CliError):
            self.post('batch', action='favorite', items=[row] * 101, enabled=True)
        with self.assertRaises(CliError):
            self.post('batch', action='purge', items=[row])


if __name__ == '__main__':
    unittest.main()
