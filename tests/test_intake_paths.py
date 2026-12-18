"""python -X utf8 -I -B tests/test_intake_paths.py — 合成图片，临时 HOME，无上游。"""
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / 'plugins' / 'intake'
WORK = ROOT / 'tasks' / 'audit-v090'
SEED = 18446744073709551615


def picture(n):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))

    params = (f'landscape {n}, <lora:ink:0.75:0.5>\nNegative prompt: dust\n'
              f'Steps: 15, Sampler: Euler, CFG scale: 6, Seed: {SEED}, Size: 480x320, Model: sample')
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>2I5B', 480, 320, 8, 2, 0, 0, 0)) +
            chunk(b'tEXt', b'parameters\0' + params.encode()) +
            chunk(b'IDAT', zlib.compress((b'\0' + bytes([n, 22, 44]) * 480) * 320)) + chunk(b'IEND', b''))


def payload(n, targets=('prompt', 'style')):
    return {'data_b64': base64.b64encode(picture(n)).decode(), 'targets': list(targets), 'tags': ['Test']}


class IntakePaths(unittest.TestCase):
    def setUp(self):
        self.assertEqual(WORK.resolve(), WORK)
        WORK.mkdir(exist_ok=True, parents=True)
        tmp = tempfile.TemporaryDirectory(dir=WORK, prefix='intake-paths-')
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.state = self.home / 'state'
        clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(
            ('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_', 'COMFY', 'PYTHONPATH'))}
        for k in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TMP', 'TEMP', 'TMPDIR', 'XDG_CONFIG_HOME'):
            clean[k] = str(self.home)
        clean['NO_PROXY'] = '*'
        env = patch.dict(os.environ, clean, clear=True)
        env.start()
        self.addCleanup(env.stop)
        with patch.object(sys, 'path', [str(PLUGIN), *sys.path]):
            from intake_core import api
        self.api = api
        self.res = api.resources
        self.error = api.CliError
        context = patch.multiple(api, _STATE_DIR=self.state, _VAULT_ROOT=None, _OUTPUT_DIR=None,
                                 _DEFAULT_TOKEN='', _STANDALONE=True)
        context.start()
        self.addCleanup(context.stop)
        self.addCleanup(api.libs.bind_settings, {})
        api.ensure_state()

    def test_deep_legacy_exports_and_backup(self):
        from intake_core import lib_io
        base = self.home / ('深' * max(8, 202 - len(str(self.home))))
        prompts, styles = base / '词库', base / '画风'
        self.api.update_settings(dict(prompt_library_dir=str(prompts), style_library_dir=str(styles)))
        result = self.api.import_images(payload(51))
        self.assertEqual([r['legacy_status'] for r in result['results']], ['written'] * 2)
        self.assertIn('landscape 51', (prompts / 'prompts.json').read_text(encoding='utf-8'))
        folder = lib_io._io_path(styles, 140)
        self.addCleanup(shutil.rmtree, folder)
        self.addCleanup(shutil.rmtree, lib_io._io_path(prompts, 140))
        self.assertEqual(len(list(folder.glob('*.md'))), 1)
        self.api.import_images(payload(51))
        self.assertEqual(len(list(folder.glob('*.md'))), 1)
        note = folder / ('中文标题' * 16 + '.md')
        lib_io._atomic_write_text(note, '旧')
        saved = lib_io._backup(note)
        lib_io._atomic_write_text(note, '新')
        self.assertEqual(saved.read_text(encoding='utf8'), '旧')
        self.assertEqual(note.read_text(encoding='utf8'), '新')

    def test_defaults_changed_targets_and_restart(self):
        api = self.api
        base = api.settings_data()
        self.assertEqual(base['defaults'], base['effective'])
        self.assertEqual(Path(base['effective']['asset_index']), self.state / 'index/assets.sqlite3')
        p1, s1, p2 = [self.home / n for n in ('词一', '风一', '词二')]
        first = api.update_settings(dict(prompt_library_dir=str(p1), style_library_dir=str(s1)))
        self.assertEqual(first['effective']['prompt_library_dir'], str(p1))
        self.assertEqual(first['compatibility']['style-md']['path'], str(s1))
        ids = api.libraries()['defaults']
        result = api.import_images(payload(1))
        self.assertEqual([r['legacy_status'] for r in result['results']], ['written'] * 2)
        self.assertIn('landscape 1', (p1 / 'prompts.json').read_text(encoding='utf-8'))
        self.assertEqual(len(list(s1.glob('*.md'))), 1)
        self.assertEqual(api.prompts()['total'], 1)
        self.assertEqual(api.prompts(lib='default-prompts')['total'], 0)
        self.assertCountEqual(api.libraries()['last_targets'], ids.values())
        api.update_settings({'prompt_library_dir': str(p2)})
        second = api.libraries()['defaults']
        self.assertNotEqual(ids['prompt-json'], second['prompt-json'])
        self.assertEqual(ids['style-md'], second['style-md'])
        self.assertEqual(api.prompts()['total'], 0)
        self.assertEqual(api.prompts(lib=ids['prompt-json'])['total'], 1)
        self.assertEqual(api.import_images(payload(2, ['default-prompts']))['results'][0]['library_id'], 'default-prompts')
        self.assertEqual(api.prompts(lib='default-prompts')['total'], 1)
        self.assertFalse((p2 / 'prompts.json').exists())
        self.assertEqual(self.res.get({'id':['1']})['collections'], sorted(ids.values()))
        # 独立进程从磁盘重新加载，实际经 HTTP 入库，不复用父进程 settings 或注册表缓存。
        with subprocess.Popen([sys.executable, '-X', 'utf8', '-I', '-B', str(PLUGIN / 'standalone.py'),
                               '--state', str(self.state), '--port', '0'], cwd=self.home,
                              stdout=subprocess.PIPE, encoding='utf-8') as server:
            try:
                first_line = server.stdout.readline()
                port = int(re.search(r'127\.0\.0\.1:(\d+)', first_line)[1])
                token = re.search(r'\?t=([^&\s]+)', first_line)[1]
                def request(path, body=None, code=200, auth=True, sent_token=None):
                    headers = {'Content-Type': 'application/json'}
                    if auth:
                        headers['X-Intake-Token'] = token if sent_token is None else sent_token
                    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=6)
                    try:
                        conn.request('GET' if body is None else 'POST', '/api/intake/' + path,
                                     None if body is None else json.dumps(body), headers)
                        response = conn.getresponse()
                        raw = response.read()
                        self.assertEqual(response.status, code, raw[:100])
                        return json.loads(raw)['data'] if response.getheader('Content-Type').startswith('application/json') else raw
                    finally:
                        conn.close()
                # 无令牌 / 错令牌被拒；带令牌可用
                self.assertIsNone(request('libraries', code=401, auth=False))
                self.assertIsNone(request('libraries', code=401, sent_token='wrong-token'))
                self.assertEqual(request('libraries')['defaults'], second)
                # 浏览器 ?t= 换取 HttpOnly Cookie 与严格 CSP
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=6)
                try:
                    conn.request('GET', '/plugin/intake/?t=' + token)
                    page = conn.getresponse(); page.read()
                    cookie = page.getheader('Set-Cookie', '')
                    self.assertIn('intake_token=', cookie)
                    self.assertIn('HttpOnly', cookie)
                    self.assertIn("script-src 'self'", page.getheader('Content-Security-Policy', ''))
                finally:
                    conn.close()
                saved = request('import', payload(3))
                self.assertEqual([r['library_id'] for r in saved['results']], [second['prompt-json'], second['style-md']])
                asset_id = saved['asset']['id']
                self.assertEqual(request(f'assets/original?id={asset_id}'), picture(3))
                request(f'assets/original?id={asset_id}&path=outside.png', code=400)
                self.assertEqual(request('assets', dict(action='tags', id=asset_id, tags=['Rock']))['tags'], ['rock'])
                self.assertEqual(request('assets?tag=rock')['items'][0]['id'], asset_id)
            finally:
                server.terminate()
                server.wait(timeout=6)
        self.assertIn('landscape 3', (p2 / 'prompts.json').read_text(encoding='utf-8'))
        self.assertEqual(len(list(s1.glob('*.md'))), 2)
        self.assertFalse(list(self.home.rglob('*.jpg')))
        api.update_settings({'prompt_library_dir': str(p1)})
        self.assertEqual(api.libraries()['defaults'], ids)
        api.update_settings(dict(prompt_library_dir='', style_library_dir=''))
        self.assertEqual(api.libraries()['defaults'], {'prompt-json':'default-prompts', 'style-md':'default-styles'})
        self.assertTrue((p1 / 'prompts.json').exists())

    def test_registered_exact_file_and_manual_default(self):
        api = self.api
        path = self.home / 'registered/custom.json'
        custom = api.library_action('add', dict(name='manual', type='prompt-json', path=str(path)))['library']
        api.update_settings({'prompt_library_dir': str(path)})
        self.assertEqual(api.libraries()['defaults']['prompt-json'], custom['id'])
        api.import_images(payload(4, ['prompt']))
        self.assertIn('landscape 4', path.read_text(encoding='utf-8'))
        separate = path.with_name('special.json')
        api.update_settings({'prompt_library_dir':str(separate)})
        api.import_images(payload(5, ['prompt']))
        self.assertTrue(separate.is_file())
        self.assertIn('landscape 5', separate.read_text(encoding='utf-8'))
        api.library_action('set_default', {'id': custom['id']})
        api.update_settings({'legacy_write': False, 'style_library_dir': 'styles-2'})
        self.assertEqual(api.settings_data()['compatibility']['prompt-json']['path'], str(path))
        self.assertEqual(api.libraries()['defaults']['prompt-json'], custom['id'])
        self.assertEqual(api.settings_data()['effective']['style_library_dir'], str(self.state / 'styles-2'))
        self.assertEqual(api.prompts()['total'], 1)
        self.assertIn('landscape 4', api.prompts()['items'][0]['p'])
        before = path.read_bytes()
        result = api.import_images(payload(6))
        self.assertTrue(all(r['indexed'] and r['legacy_status'] == 'disabled' for r in result['results']))
        self.assertEqual(before, path.read_bytes())

    def test_http_settings_whitelist_export_and_png_bounds(self):
        api = self.api
        settings_file = api.settings_path(self.state)
        before = settings_file.read_bytes()
        for key, value in (('viewer_exe', sys.executable), ('register_legacy', True)):
            with self.subTest(key=key), self.assertRaises(self.error) as err:
                api.update_settings({key: value})
            self.assertEqual(err.exception.code, 'forbidden')
        self.assertEqual(settings_file.read_bytes(), before)
        # 即使默认 vault 就是 state，内部配置也不允许导出
        with self.assertRaises(self.error) as err:
            api.export('json', 'settings.json')
        self.assertEqual(err.exception.code, 'not_found')
        # PNG 压缩块有界解压
        meta = api.metadata
        packed = zlib.compress(b'A' * 4096)
        self.assertEqual(meta._decompress_limited(packed, 1024), b'')
        self.assertEqual(meta._decompress_limited(packed, 4096), b'A' * 4096)
        self.assertEqual(meta._decompress_limited(b'not-zlib', 1024), b'')

    def test_nested_exif_comment_is_read(self):
        meta = self.api.metadata
        comment = b'ASCII\0\0\0Steps: 12, Seed: 7, Model: paper'
        prefix = b'II' + struct.pack('<HI', 42, 8)
        main = struct.pack('<HHHIII', 1, 0x8769, 4, 1, 26, 0)
        sub = struct.pack('<HHHIII', 1, 0x9286, 7, len(comment), 44, 0)
        self.assertEqual(meta._tiff_user_comment(prefix + main + sub + comment),
                         'Steps: 12, Seed: 7, Model: paper')

    def test_legacy_settings_and_invalid_export(self):
        api = self.api
        path = self.home / 'old/prompts.json'
        path.parent.mkdir()
        path.write_text('bad json', encoding='utf-8')
        api._write_json(api.settings_path(self.state), dict(prompt_library_dir=str(path.parent)))
        self.assertEqual(api.libraries()['defaults']['prompt-json'], 'prompt-default')
        result = api.import_images(payload(7))
        first, second = result['results']
        self.assertFalse(first['ok'])
        self.assertTrue(first['indexed'])
        self.assertEqual(first['legacy_status'], 'failed')
        self.assertIn('bad_json', first['error'])
        self.assertTrue(second['ok'] and second['indexed'])
        self.assertEqual(second['legacy_status'], 'written')
        self.assertEqual(path.read_text(encoding='utf-8'), 'bad json')
        self.assertEqual(self.res.get({'id':[result['asset']['id']]})['prompt']['sampler']['seed_text'], str(SEED))
        self.assertEqual(len(self.res.get({})['items']), 1)
        api.update_settings({'prompt_library_dir': 'good'})
        self.assertNotEqual(api.libraries()['defaults']['prompt-json'], 'prompt-default')
        self.assertEqual(api.import_images(payload(7))['results'][0]['legacy_status'], 'written')
        self.assertEqual(len(self.res.get({})['items']), 1)

    def test_index_switch_and_original_only_by_id(self):
        api, res = self.api, self.res
        api.update_settings(dict(asset_root='custom', preview_dir='tiny', legacy_write=False))
        result = api.import_images(payload(8))
        item = res.get({'id':['1']})
        self.assertNotIn('storage_key', str(item))
        self.assertNotIn(str(self.home), str(item))
        self.assertEqual(item['style']['sampler']['seed_text'], str(SEED))
        self.assertEqual(item['prompt']['size'], [480, 320])
        self.assertEqual(result['asset']['sha256'], hashlib.sha256(picture(8)).hexdigest())
        self.assertTrue((self.state / 'custom/index/assets.sqlite3').is_file())
        query = {'id':['1']}
        status, headers, original = res.original(query)
        self.assertEqual((status, headers['Content-Type'], original), (200, 'image/png', picture(8)))
        self.assertIn('no-store', headers['Cache-Control'])
        for bad in ({}, {'path':['test.png']}, {'id':['../1']}, {'id':['1','2']}, {'id':['0']},
                    {'id':['1'*30]}, {'id':['1'], 'path':['external.png']}, {'id':['1'], 'role':['original']}):
            for func in (res.preview, res.original):
                with self.subTest(bad=bad, fn=func.__name__), self.assertRaises(self.error):
                    func(bad)
        if item['preview_ready']:
            status, headers, raw = res.preview(query)
            self.assertEqual((status, headers['Content-Type']), (200, 'image/webp'))
            self.assertNotEqual(raw, original)
            self.assertEqual(tuple(api.metadata._image_size(raw)), (160, 107))
            self.assertEqual(len(list((self.state / 'tiny').rglob('*.webp'))), 1)
        with self.assertRaises(self.error):
            api.update_settings(dict(original_image_dir='move'))
        api.update_settings(dict(asset_index='other.db', original_image_dir='move'))
        self.assertEqual(res.get({})['items'], [])
        with self.assertRaises(self.error):
            res.original(query)
        api.update_settings(dict(asset_index='', original_image_dir=''))
        self.assertEqual(res.original(query)[2], picture(8))
        obj = next((self.state / 'custom/originals').rglob('*.png'))
        obj.write_bytes(picture(7))
        with self.assertRaises(self.error):
            res.original(query)

    def test_stale_asset_controls_do_not_follow_same_id_into_other_index(self):
        api, res = self.api, self.res
        api.update_settings({'legacy_write': False, 'asset_root': 'first'})
        a = api.import_images(payload(6))['asset']
        api.update_settings({'asset_root': 'second'})
        b = api.import_images(payload(7))['asset']
        self.assertEqual(a['id'], b['id'])
        self.assertNotEqual(a['scope'], b['scope'])
        query = {'id': [str(a['id'])], 'scope': [a['scope']]}
        current = dict(query, scope=[b['scope']])
        for call in (res.get, res.preview, res.original):
            with self.assertRaises(self.error):
                call(query)
            with self.assertRaises(self.error):
                call(dict(query, scope=[b['scope'], a['scope']]))
        self.assertEqual(res.original(current)[2], picture(7))
        if b['preview_ready']:
            self.assertEqual(res.preview(current)[0], 200)
        tags = {'id': b['id'], 'scope': b['scope'], 'action': 'tags', 'tags': ['second']}
        self.assertEqual(res.change(tags)['tags'], ['second'])
        for action in ('tags', 'trash'):
            with self.assertRaises(self.error):
                res.change(dict(tags, action=action, tags=['first'], scope=a['scope']))
        self.assertEqual(res.get(current)['tags'], ['second'])
        self.assertTrue(res.change(dict(tags, action='trash'))['changed'])
        with self.assertRaises(self.error):
            res.change(dict(tags, action='restore', scope=a['scope']))
        self.assertEqual(res.list_items({})['items'], [])
        self.assertTrue(res.change(dict(tags, action='restore'))['changed'])
        self.assertEqual(res.get(current)['tags'], ['second'])

    def test_fallback_preview_and_tag_replace(self):
        api, res = self.api, self.res
        api.update_settings({'legacy_write':False})
        with patch.object(api.thumbs, 'pillow_image', side_effect=ImportError):
            self.assertFalse(api.import_images(payload(9))['asset']['preview_ready'])
        query = {'id':['1']}
        with self.assertRaises(self.error):
            res.preview(query)
        self.assertEqual(res.original(query)[2], picture(9))
        tags = dict(id=1, action='tags', tags=[' Mist ', 'mist', '水彩'])
        self.assertTrue(res.change(tags)['changed'])
        self.assertFalse(res.change(tags)['changed'])
        self.assertEqual(res.open_index().facets()['tags'], ['mist', '水彩'])
        self.assertEqual(res.source({'kind':'prompt','tag':'mist'})['ids'], [1])
        for invalid in (None, 'x', [''], [42], ['x'*81], ['x']*65):
            with self.assertRaises(self.error):
                res.change(dict(tags, tags=invalid))
        res.change({'action':'trash', 'id':1})
        for func in (res.original, res.preview):
            with self.assertRaises(self.error):
                func(query)
        with self.assertRaises(self.error):
            res.change(dict(tags, tags=[]))
        res.change({'action':'restore', 'id':1})
        self.assertEqual(res.get(query)['tags'], ['mist','水彩'])
        self.assertEqual(res.change(dict(tags, tags=[]))['tags'], [])
        self.assertEqual(res.original(query)[2], picture(9))

    @unittest.skipUnless(shutil.which('node'), 'Node 未安装')
    def test_frontend_choices_exact_seed_and_message(self):
        self.api.update_settings({'legacy_write':False})
        self.api.import_images(payload(10))
        item = self.res.get({'id':['1']})
        script = r"""
        const assert = require('node:assert/strict');
        const logic = require(process.argv[1]);
        const libs = [{id:'old'}, {id:'new', default:true}, {id:'off',enabled:false}];
        assert.equal(logic.libraryChoice(libs,''),'new');
        assert.equal(logic.libraryChoice(libs,'old'),'old');
        assert.equal(logic.libraryChoice(libs,'off'),'new');
        assert.equal(logic.libraryChoice(libs,'missing'),'new');
        const item = logic.exactAsset(JSON.parse(require('fs').readFileSync(0,'utf8')));
        for (const kind of ['prompt','style']) {
          assert.equal(JSON.parse(JSON.stringify(item))[kind].sampler.seed, '18446744073709551615');
        }
        item.path = item.token = item.prompt.path = item.prompt.sampler.token = 'DO_NOT_SEND';
        const msg = logic.studioMessage(item);
        assert.deepEqual(Object.keys(msg).sort(), ['negative','positive','settings','type']);
        assert.equal(msg.type,'bridge.edit');
        assert.equal(msg.settings.width,480);
        assert.equal(msg.settings.height,320);
        assert.equal(msg.settings.seed,'18446744073709551615');
        assert.equal(msg.settings.sampler_name,'Euler');
        assert.equal(msg.negative,'dust');
        assert(!JSON.stringify(msg).includes('DO_NOT_SEND'));
        assert.equal(logic.studioMessage({style:{sampler:{seed_text:'0'}}}).settings.seed,'0');
        const warning = logic.archiveStatus({asset:{id:1},results:[{indexed:true,ok:false,legacy_status:'failed'}]});
        assert.equal(warning.kind,'warn');
        assert.match(warning.message,/已入库.*兼容导出失败/);
        """
        subprocess.run(['node','-e',script,str(PLUGIN / 'static/logic.js')], cwd=self.home,
                       input=json.dumps(item).encode(), check=True, timeout=15)


if __name__ == '__main__':
    unittest.main()
