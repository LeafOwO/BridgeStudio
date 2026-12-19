"""Synthetic notes, fixture source and loopback translator only; no plugin discovery."""
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import secrets
import json
import os
import sys
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'plugins' / 'annotations'
ITEM = {'type': 'style', 'id': '["夜色"]'}
SECRET = secrets.token_urlsafe(24)


@contextmanager
def loopback():
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append((self.path, self.headers.get('Authorization'), body))
            mode = self.path.split('/')[1]
            if mode == 'slow':
                time.sleep(0.35)
            self.send_response({'redirect': 307, 'fail': 503}.get(mode, 200))
            if mode == 'redirect':
                self.send_header('Location', '/v1/chat/completions')
            content = SECRET if mode == 'echo' else '合成译文'
            raw = json.dumps({'choices': [{'message': {'content': content}}]}).encode()
            if mode == 'large':
                raw = b' ' * 66000 + raw
            if mode == 'fail':
                raw = SECRET.encode()
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except OSError:
                pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            yield 'http://127.0.0.1:%d' % server.server_port, calls
        finally:
            server.shutdown()
            worker.join(timeout=2)


class Annotations(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {k: str(self.root) for k in (
            'HOME', 'USERPROFILE', 'LOCALAPPDATA', 'AGENT_BRIDGE_HOME', 'AGENT_BRIDGE_ROOT', 'TAG_LIBRARY_HOME')}))
        stack.enter_context(patch.object(sys, 'path', [str(ROOT / 'py'), str(ROOT / 'plugins' / 'intake'), *sys.path]))
        from agentbridge import plugins
        from agentbridge.output import CliError
        self.error = CliError
        self.plugins = plugins
        self.context = plugins.request_context
        self.ctx, entry = plugins._prepare(SOURCE)
        self.directory = self.root / '.state' / 'annotations'
        self.directory.mkdir(parents=True)
        self.ctx.state_dir = lambda sub: self.root / '.state' / sub
        plugins._setup_local(self.ctx, entry)
        stack.callback(plugins._drop_package, self.ctx._package)
        self.translate = sys.modules[self.ctx._package + '.translate']
        self.routes = {(method, path.split('/')[-1]): fn for method, path, fn in self.ctx._routes}
        self.caps = {cap['name']: cap for cap in self.ctx._capabilities}
        stack.enter_context(patch.object(plugins, 'discover', return_value=[self.ctx]))
        stack.enter_context(self.context(None, None))

    def cap(self, action, **data):
        return self.plugins.call_capability('annotations.' + action, data)['result']

    def web(self, name, data=None):
        fn = self.routes['GET' if data is None else 'POST', name]
        return self.plugins.call_route(fn, {}, data)

    def save(self, base, **args):
        with self.context('admin', '127.0.0.1'):
            return self.web('settings', dict(base_url=base, model='mock', target='中文', **args))

    def test_permissions_cli_and_browser(self):
        self.assertEqual(set(self.caps), {'annotations.query', 'annotations.update', 'annotations.translate'})
        self.assertTrue(all(c['admin_only'] and c['scope'] == 'local' for c in self.caps.values()))
        self.assertTrue(all(fn.local_browser_only for fn in self.routes.values()))
        for role, remote in [('viewer', '127.0.0.1'), ('admin', '192.0.2.1'), (None, '::1'), ('admin', None), (None, None)]:
            with self.context(role, remote):
                for (method, name), fn in self.routes.items():
                    with self.assertRaises(self.error) as e:
                        self.plugins.call_route(fn, {}, {} if method == 'POST' else None)
                    self.assertEqual(e.exception.code, 'forbidden')
                if role is not None or remote is not None:
                    for cap in self.caps.values():
                        with self.assertRaises(self.error) as e:
                            cap['handler']({})
                        self.assertEqual(e.exception.code, 'forbidden')
        with self.context('admin', '::1'):
            self.assertFalse(self.web('settings')['configured'])
            self.web('update', dict(ITEM, favorite=True))
            self.assertEqual(self.web('query', {})['total'], 1)
        self.assertTrue(self.cap('query')['items'][0]['favorite'])
        self.cap('update', **ITEM, favorite=False)
        self.assertEqual(self.cap('query')['total'], 0)
        with self.assertRaises(self.error) as missing:
            self.cap('translate', **ITEM, text='选文')
        self.assertIn('尚未配置', missing.exception.message)

    def test_scopes_sparse_updates_and_pagination(self):
        for i in range(55):
            self.cap('update', type='asset', id=json.dumps([str(i),'7'], separators=(',', ':')),
                     color='blue', tags=['分组','分组'], favorite=i%2==0)
        rows = self.cap('query', type='asset', tag='分组', color='blue', marked=True, offset=48, limit=24)
        self.assertEqual((rows['total'],len(rows['items'])),(55,7))
        self.assertEqual(self.cap('query', favorite=True)['total'],28)
        sample = dict(type='asset', id='["0","7"]')
        self.cap('update', **sample, note='备注')
        result = self.cap('query', keys=[sample,sample])['items'][0]
        self.assertEqual(result['tags'], ['分组'])
        self.assertTrue(result['favorite'])
        self.assertEqual(self.cap('query', q='备注')['total'], 1)
        for kind in ['gallery', 'extractor']:
            native = dict(sample, type=kind)
            with self.assertRaises(self.error):
                self.cap('update', **native, favorite=True)
            self.assertIsNone(self.cap('update', **native, note='原收藏不覆盖')['favorite'])
        for bad in [dict(ITEM, tags=['x']*17),dict(ITEM, id='x'),dict(ITEM, color='invalid'),dict(ITEM, translation='fake')]:
            with self.assertRaises(self.error):
                self.cap('update', **bad)
        with self.assertRaises(self.error):
            self.cap('query', keys=[ITEM]*101)

    def test_qqcollect_source_type(self):
        key = {'type': 'qqcollect', 'id': '["12345678","' + 'a' * 32 + '"]'}
        row = self.cap('update', **key, favorite=True, color='green', tags=['群聊'])
        self.assertEqual(row['type'], 'qqcollect')
        self.assertTrue(row['favorite'])
        rows = self.cap('query', type='qqcollect', favorite=True)
        self.assertEqual((rows['total'], rows['items'][0]['id']), (1, key['id']))
        for bad in ({'type': 'qqcollect', 'id': '["only-one"]'}, {'type': 'qqcollect', 'id': 'bad'}):
            with self.assertRaises(self.error):
                self.cap('update', favorite=True, **bad)
        self.cap('update', **key, favorite=False, color='', tags=[])
        self.assertEqual(self.cap('query', type='qqcollect')['total'], 0)

    def test_one_shot_redaction_and_revision(self):
        with loopback() as (base, calls):
            first = self.save(base+'/v1/', key=SECRET)
            self.assertNotIn(SECRET,repr(first))
            self.assertTrue(first['has_key'])
            self.assertFalse(calls)
            text = 'selected-only-synthetic'
            self.cap('update',**ITEM,tags=['private-label'])
            result = self.cap('translate',**ITEM,text=text,revision=first['revision'])
            self.assertEqual(result['translation'],'合成译文')
            self.assertEqual(result['digest'],hashlib.sha256(text.encode()).hexdigest())
            self.assertEqual(len(calls),1)
            path, auth, body = calls[0]
            self.assertEqual(path,'/v1/chat/completions')
            self.assertEqual(auth,'Bearer '+SECRET)
            self.assertEqual(body['messages'][1],{'role':'user','content':text})
            self.assertNotIn('private-label',repr(body))
            self.assertNotIn('夜色',repr(body))
            self.assertNotIn(text.encode(),(self.directory/'annotations.sqlite3').read_bytes())
            self.assertFalse(self.save(base+'/v2')['has_key'])
            with self.assertRaises(self.error):
                self.cap('translate',**ITEM,text=text,revision=first['revision'])
            with self.context('admin','127.0.0.1'):
                self.web('translate',dict(ITEM,text='second'))
            self.assertEqual(len(calls),2)
            self.assertIsNone(calls[-1][1])
            self.cap('update',**ITEM,clear_translation=True)
            self.assertEqual(self.cap('query', translated=True)['total'],0)
            for file in self.directory.iterdir():
                self.assertNotIn(SECRET.encode(),file.read_bytes())

    def test_no_redirect_retry_or_upstream_echo(self):
        with loopback() as (base,calls):
            for mode in ['redirect','fail','large','echo','slow']:
                self.save(base+'/'+mode,key=SECRET)
                n=len(calls)
                with patch.object(self.translate,'TIMEOUT',0.15 if mode=='slow' else 3):
                    with self.assertRaises(self.error) as e:
                        self.cap('translate', **ITEM,text='only')
                self.assertNotIn(SECRET,str(e.exception))
                self.assertEqual(len(calls), n+1)
            for bad in ['x'*6001,'  ']:
                with self.assertRaises(self.error):
                    self.cap('translate',**ITEM,text=bad)
            self.assertEqual(len(calls),5)
            self.assertEqual(self.cap('query')['total'],0)

    def test_rejected_settings(self):
        for base in ['http://example.invalid', 'https://user:' + secrets.token_hex(12) + '@example.invalid', 'https://example.invalid/?k=x',
                     'https://example.invalid/#x', 'file:///test','https://example.invalid/v1/chat/completions']:
            with self.assertRaises(self.error):
                self.save(base)
        with self.assertRaises(self.error):
            self.save('http://localhost:8080/v1',key='broken\nkey')

    def test_fallback_memory_and_cross_process_clear(self):
        base='http://127.0.0.1/v1'
        with patch.object(self.translate, '_dpapi', side_effect=OSError()):
            data=self.save(base,key=SECRET,remember=True)
            self.assertTrue(data['fallback'] and data['has_key'] and not data['remembered'])
        other=self.translate.Translator(sys.modules[self.ctx._package + '.store'].Store(self.directory), threading.BoundedSemaphore(1))
        self.assertFalse(other.settings()['has_key'])
        self.assertTrue(other.settings()['unavailable'])
        with patch.object(self.translate, 'complete') as outbound:
            with self.assertRaises(self.error):
                other.translate(dict(ITEM,text='not sent'))
            outbound.assert_not_called()
        other.settings(dict(base_url=base,model='mock',target='zh',clear_key=True))
        with self.context('admin','::1'):
            self.assertFalse(self.web('settings')['has_key'])
        self.assertNotIn(SECRET.encode(),(self.directory/'annotations.sqlite3').read_bytes())

    @unittest.skipUnless(os.name=='nt','Windows DPAPI')
    def test_dpapi_user_roundtrip(self):
        base='http://127.0.0.1/v1'
        settings=self.save(base,key=SECRET,remember=True)
        self.assertTrue(settings['remembered'])
        self.assertNotIn(SECRET,repr(settings))
        self.assertNotIn(SECRET.encode(),(self.directory/'annotations.sqlite3').read_bytes())
        other=self.translate.Translator(sys.modules[self.ctx._package + '.store'].Store(self.directory), threading.BoundedSemaphore(1))
        self.assertTrue(other.settings()['has_key'])
        self.assertFalse(self.save(base+'/different',remember=True)['has_key'])
        self.assertFalse(other.settings()['has_key'])
        self.save(base,key=SECRET,remember=True)
        self.assertFalse(self.save(base,clear_key=True)['has_key'])
        self.assertFalse(other.settings()['has_key'])

    def test_external_style_gallery_roundtrip(self):
        from intake_core import api, resources
        from urllib.parse import parse_qs, urlsplit
        vault = self.root / 'vault'
        vault.mkdir()
        libs = []
        expected = {}
        for title in ['green', 'blue']:
            folder = self.root / title / 'images'
            folder.mkdir(parents=True)
            libs.append(dict(id=title, type='style-md', path=str(folder.parent), external=True))
            path = folder / '同名 + #.png'
            path.write_bytes(title.encode())
            expected[resources.index_scope(folder)] = path
        uploads = self.root / 'uploads'
        uploads.mkdir()
        (uploads / path.name).write_bytes(b'upload')
        with (patch.object(api, 'state_dir', return_value=self.root),
              patch.object(api, 'load_settings', return_value=({}, None)),
              patch.object(api, 'vault_of', return_value=vault),
              patch.object(api.libs, 'load_registry', return_value=libs),
              patch.object(api, 'import_from', side_effect=lambda src,*a,**kw:src),
              patch.object(api, 'scan_source', side_effect=lambda src,*a,**kw:src)):
            rows = api.gallery()['items']
            self.assertEqual(len(rows), 3)
            self.assertEqual(len({r['url'] for r in rows}), 3)
            keys = []
            for row in rows:
                if row['kind'] == 'upload':
                    self.assertEqual(api.file(row['path'])[2], b'upload')
                    continue
                name, scope = row['path'], row['scope']
                src = expected[scope]
                self.assertNotIn(str(self.root), name)
                self.assertEqual(parse_qs(urlsplit(row['url']).query)['path'], [name])
                self.assertEqual(api.file(name)[2], src.read_bytes())
                self.assertEqual(api.scan({'path': name}), src)
                self.assertEqual(api.import_images(dict(path=name, targets=['green'])), src)
                found = resources.locate(dict(type=['vault'], library=[scope], key=[name]), self.ctx)
                self.assertEqual(found['url'], row['url'])
                ref = {'type':'vault', 'id':json.dumps([scope, name], ensure_ascii=False, separators=(',',':'))}
                self.cap('update', **ref, note=src.parent.parent.name)
                keys.append(ref)
            self.assertEqual({i['note'] for i in self.cap('query', keys=keys)['items']}, {'green', 'blue'})
            stale = next(r for r in rows if r['scope'] == next(iter(expected)))
            libs[0]['enabled'] = False
            with self.assertRaises(self.error):
                api.file(stale['path'])
            with self.assertRaises(self.error):
                resources.locate(dict(type=['vault'], library=[stale['scope']], key=[stale['path']]), self.ctx)

    def test_intake_scoped_source_and_digest(self):
        from intake_core import api, resources
        lib={'type':'prompt-json','id':'synthetic','path':str(self.root/'test.json')}
        rows=[dict(p='词'+str(i),n='反向') for i in range(220)]
        Path(lib['path']).write_text(json.dumps(rows),encoding='utf-8')
        with patch.object(api,'state_dir',return_value=self.root),patch.object(api,'load_settings',return_value=({},None)), \
             patch.object(api,'vault_of',return_value=self.root),patch.object(api.libs,'load_registry',return_value=[lib]):
            hit=api.prompts(limit=20,offset=210)['items'][-1]
            Path(lib['path']).write_text(json.dumps(rows[::-1]),encoding='utf-8')
            found=resources.locate(dict(type=['prompt'],library=['synthetic'],key=[hit['annotation_key']]),self.ctx)
            self.assertEqual((found['p'],found['i']),('词219','1'))
            self.assertNotEqual(api.prompt_key(dict(p=hit['p'],n='x')),hit['annotation_key'])
        with patch.object(resources,'open_index') as make:
            make.return_value.database=self.root/'a.sqlite3'
            make.return_value.search.return_value=[{'id':7}]
            scope=resources.list_items({})['scope']
            make.return_value.database=self.root/'b.sqlite3'
            with self.assertRaises(self.error):
                resources.get(dict(id=['7'],scope=[scope]))
            make.return_value.get.assert_not_called()


if __name__=='__main__':
    unittest.main()
