"""Synthetic loopback gallery, ticket, and drag contracts. No installed data or GUI."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
TEMP = tempfile.TemporaryDirectory(prefix='gallery-drag-', dir=ROOT / 'tests')
unittest.addModuleCleanup(TEMP.cleanup)
HOME = Path(TEMP.name)
os.environ.pop('TAG_LIBRARY_HOME', None)
os.environ.update(AGENT_BRIDGE_ROOT=str(ROOT), AGENT_BRIDGE_HOME=str(HOME))
sys.path[:0] = [str(ROOT / 'py'), str(ROOT / 'web')]
import server


class Index:
    plugin_id = 'gallery'

    def __init__(self):
        self.files = {}

    def add(self, scope, data):
        relative = '中文 目录/#1+%.mp4'
        path = HOME / scope / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.files[scope, relative] = path
        return dict(scope=scope, relative=relative, version=self.gallery_version(path.stat()))

    def gallery_resolve(self, scope, relative, version):
        assert server.plugins.current_role() == 'admin'
        assert server.plugins.current_remote() == '127.0.0.1'
        path = self.files.get((scope, relative))
        if not path:
            raise server.CliError('not_found', 'private ' + str(HOME))
        if self.gallery_version(path.stat()) != version:
            raise server.CliError('stale_file', str(path))
        return path

    @staticmethod
    def gallery_version(st):
        return f'{st.st_ino}:{st.st_size}:{st.st_mtime_ns}'


class Gallery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = server.BoundedThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        cls.host = '127.0.0.1:' + str(cls.http.server_port)
        cls.thread = threading.Thread(target=cls.http.serve_forever, daemon=True)
        cls.thread.start()
        cls.addClassCleanup(cls.http.server_close)
        cls.addClassCleanup(cls.thread.join, 2)
        cls.addClassCleanup(cls.http.shutdown)

    def setUp(self):
        self.index = Index()
        self.a = self.index.add('root-a', b'0123456789')
        self.b = self.index.add('root-b', b'other')
        self.path = self.index.files['root-a', self.a['relative']]
        self.items = [self.a, self.b]
        self.doc = 'a' * 32
        self.session = server._new_session('admin')
        self.addCleanup(server._revoke_session, self.session)
        self.addCleanup(server._drag_tickets.clear)
        self.tag = hashlib.sha256(self.session.encode()).hexdigest()
        self.patch(server.plugins, 'discover', return_value=[type('Other', (), {'plugin_id': 'other'})(), self.index])

    def patch(self, obj, name, **kwargs):
        mock = patch.object(obj, name, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def request(self, key=None, *, body=None, path=None, **headers):
        request_headers = {'Cookie': 'ab_token=' + self.session}
        if body is not None:
            request_headers.update({'Origin': 'http://' + self.host, 'Content-Type': 'application/json'})
        request_headers.update(headers)
        request_headers = {k: v for k, v in request_headers.items() if v is not None}
        conn = http.client.HTTPConnection('127.0.0.1', self.http.server_port, timeout=4)
        try:
            if body is None:
                conn.request('GET', path or server.GALLERY_FILE + '?' + urlencode(key or self.a), headers=request_headers)
            else:
                conn.request('POST', path or server.GALLERY_TICKET, json.dumps(body), request_headers)
            response = conn.getresponse()
            data = response.read()
            self.assertNotIn(str(HOME).encode(), data)
            self.assertNotIn(json.dumps(str(HOME))[1:-1].encode(), data)
            return response.status, response.headers, data
        finally:
            conn.close()

    def ticket(self):
        status, headers, data = self.request(body={'document': self.doc, 'items': self.items})
        self.assertEqual(status, 200, data)
        self.assertIn('no-store', headers['Cache-Control'])
        result = json.loads(data)['data']
        self.assertEqual(set(result), {'ticket'})
        self.assertRegex(result['ticket'], '^[0-9a-f]{64}$')
        return result['ticket']

    def claim(self, ticket):
        return server._claim_gallery_ticket(ticket, self.doc, self.tag)

    def test_real_http_ranges_and_scopes(self):
        self.assertEqual(self.request(self.b)[2], b'other')
        for value, status, content, interval in [
                (None, 200, b'0123456789', None), ('bytes=2-4', 206, b'234', '2-4'),
                ('bytes=7-', 206, b'789', '7-9'), ('bytes=-3', 206, b'789', '7-9'),
                ('bytes=9-99', 206, b'9', '9-9'), ('bytes=-55', 206, b'0123456789', '0-9')]:
            with self.subTest(value=value):
                code, headers, data = self.request(Range=value, **{'Sec-Fetch-Site': 'same-origin'})
                self.assertEqual((code, data), (status, content))
                self.assertEqual(headers.get_all('Content-Length'), [str(len(data))])
                self.assertEqual(headers['Content-Type'], 'video/mp4')
                self.assertEqual(headers['Accept-Ranges'], 'bytes')
                self.assertEqual(headers.get('Content-Range'), f'bytes {interval}/10' if interval else None)
                self.assertIn('no-store', headers['Cache-Control'])
                self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')

    def test_invalid_ranges(self):
        for value in ['bytes=10-', 'bytes=4-1', 'bytes=-0', 'bytes=-', 'bytes=1-2,4-5', 'other=2-3', 'bytes=x-', '']:
            with self.subTest(value=value):
                code, headers, data = self.request(Range=value)
                self.assertEqual((code, headers['Content-Range'], data), (416, 'bytes */10', b''))
        self.assertEqual(server._gallery_range(['bytes=0-1'] * 2, 10)[0], 416)
        empty = self.index.add('empty', b'')
        self.assertEqual(self.request(empty)[0], 200)
        self.assertEqual(self.request(empty, Range='bytes=0-')[0], 416)

    def test_local_admin_origin_and_port(self):
        viewer = server._new_session('viewer')
        self.addCleanup(server._revoke_session, viewer)
        self.assertEqual(self.request(Cookie=None)[0], 401)
        for headers in [{'Cookie': 'ab_token=' + viewer}, {'Host': 'localhost:1'},
                        {'Origin': 'null'}, {'Origin': 'http://127.0.0.1:1'},
                        {'X-Forwarded-For': '192.0.2.3'}, {'Sec-Fetch-Site': 'cross-site'}]:
            self.assertEqual(self.request(**headers)[0], 403, headers.keys())
        body = dict(document=self.doc, items=self.items)
        self.assertEqual(self.request(body=body, Origin=None)[0], 403)
        self.assertEqual(self.request(body=body, Cookie='ab_token=' + viewer)[0], 403)
        with patch.object(server.Handler, 'tokens', {'test-admin': 'admin'}):
            self.assertEqual(self.request(body=body, Cookie='ab_token=test-admin')[0], 403)
        with patch.object(server.plugins, 'is_loopback', return_value=False):
            self.assertEqual(self.request()[0], 403)
            self.assertEqual(self.request(body=body)[0], 403)

    def test_index_only_and_sanitized_errors(self):
        for rel in ['../x.mp4', '/x.mp4', 'C' + chr(58) + '/x.mp4', 'share' + chr(92) + 'x.mp4', 'x:alt.mp4', 'x.md']:
            with self.subTest(relative=rel):
                self.assertIn(self.request(dict(self.a, relative=rel))[0], [400, 404])
        self.assertEqual(self.request(dict(self.a, path=str(self.path)))[0], 400)
        self.assertEqual(self.request(dict(self.a, scope='wrong'))[0], 404)
        self.assertEqual(self.request(dict(self.a, version='wrong'))[0], 409)
        self.assertEqual(self.request(path=server.GALLERY_FILE + '?' + urlencode(self.a) + '&scope=')[0], 400)
        with patch.object(server.plugins, 'discover', return_value=[]):
            self.assertEqual(self.request()[0], 503)

    def test_fstat_after_resolution_and_bounded_read(self):
        with patch.object(self.index, 'gallery_resolve', return_value=self.path):
            # Simulate an index hit followed by a different generation on the handle.
            with patch.object(self.index, 'gallery_version', side_effect=[self.a['version'], 'changed']) as check:
                self.assertEqual(self.request(Range='bytes=0-1')[0], 409)
                self.assertEqual(check.call_count, 2)
            self.path.write_bytes(b'newer')
            self.assertEqual(self.request(Range='bytes=0-1')[0], 409)
        class Limited(io.BytesIO):
            def read(self, n=-1):
                if not 0 < n <= 256 * 1024:
                    raise AssertionError(n)
                return super().read(n)
        out = io.BytesIO()
        server._GallerySlice(Limited(b'b' * 600000), 555555).send(out)
        self.assertEqual(out.getvalue(), b'b' * 555555)

    def test_ticket_batch_recheck_and_concurrent_replay(self):
        ticket = self.ticket()
        def attempt(_):
            try:
                return self.claim(ticket)
            except server._GalleryError:
                return None
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(filter(None, pool.map(attempt, range(4))))
        self.assertEqual(len(results), 1)
        paths, confirm = results[0]
        self.assertEqual(paths, tuple(map(str, self.index.files.values())))
        self.assertTrue(confirm())
        self.path.write_bytes(b'newer')
        self.assertRaises(server._GalleryError, confirm)

    def test_ticket_binding_expiry_and_logout(self):
        for doc, tag in [('c' * 32, self.tag), (self.doc, '0' * 64)]:
            ticket = self.ticket()
            self.assertRaises(server._GalleryError, server._claim_gallery_ticket, ticket, doc, tag)
            self.assertRaises(server._GalleryError, self.claim, ticket)
        with patch.object(server, '_DRAG_TTL', -1):
            self.assertRaises(server._GalleryError, self.claim, self.ticket())
        ticket = self.ticket()
        server._revoke_session(self.session)
        self.assertRaises(server._GalleryError, self.claim, ticket)

    def test_ticket_fails_as_a_unit(self):
        ticket = self.ticket()
        self.index.files.pop(('root-b', self.b['relative']))
        self.assertRaises(server._GalleryError, self.claim, ticket)
        for batch in [[], [self.a] * 65, [self.a, self.a], self.items, [dict(self.a, path='x')]]:
            self.assertIn(self.request(body=dict(document=self.doc, items=batch))[0], [400, 404])
        self.assertFalse(server._drag_tickets)


class Desktop(unittest.TestCase):
    def test_copy_only_and_trust_boundary(self):
        folder = ROOT / 'companions/desktop'
        cs = (folder / 'Desktop.cs').read_text(encoding='utf-8')
        host = (folder / 'desktop_host.py').read_text(encoding='utf-8')
        service = (folder / 'Service.cs').read_text(encoding='utf-8')
        for fragment in ['if (!secondary)', 'window !== top', '!e.isTrusted', 'navigation == e.NavigationId',
                         'e.Source != view.CoreWebView2.Source', 'GetAsyncKeyState(1)', 'SystemInformation.DragSize',
                         'armedId != press', 'tag != await SessionTag()', 'doc != documentId',
                         'DoDragDrop(data, DragDropEffects.Copy)', 'DataFormats.FileDrop, false, batch.Paths',
                         'const mediaButton', 'button.ms-frame', 'blocked(e.target)']:
            self.assertIn(fragment, cs)
        self.assertNotIn("closest(e.target, 'a,button,input,textarea,select,[contenteditable=true]')) return;", cs)
        self.assertNotRegex(cs, r'DragDropEffects\.(Move|Link|All)|AddHostObject|PostWebMessage.*Paths')
        for fragment in ['GetNamedPipeClientProcessId', 'QueryFullProcessImageNameW', '_claim_gallery_ticket', 'not confirm()']:
            self.assertIn(fragment, host)
        for fragment in ['pid != server.Id', 'FileShare.Read', 'GetFinalPathNameByHandle(file.SafeFileHandle']:
            self.assertIn(fragment, service)

    def test_shelf_drag_node(self):
        subprocess.run(['node', '-', str(ROOT / 'web/static/shelf-drag.js')], input=JS.encode('utf-8'),
                       cwd=HOME, timeout=15, check=True)


JS = r"""
const vm = require('node:vm'), assert = require('node:assert/strict');
const file = require('node:fs').readFileSync(process.argv[2], 'utf8');
const first = {scope:'s1', relative:'中文/clip.mp4', name:'clip.mp4', kind:'video', size:3,
               version:'v1', url:'file:///forbidden', path:'drive'+':/forbidden'};
const rows = [first, {...first, scope:'s2'}];
const doc='a'.repeat(32), press='b'.repeat(32), ticket='c'.repeat(64);
const flush=()=>new Promise(done=>setImmediate(done));
const hub=()=>({handlers:{}, addEventListener(k,fn){this.handlers[k]=fn;},
  removeEventListener(k){delete this.handlers[k];}, send(k,v){this.handlers[k]?.(v);}});
class DomNode {
  constructor(tag, parent=null, classes=[]) {
    this.tagName = tag.toUpperCase(); this.parentElement = parent; this.children = [];
    this.attributes = {}; this.isConnected = true; this.contentEditable = false; this.handlers = {};
    this.addEventListener = (name, fn) => { this.handlers[name] = fn; };
    this.removeEventListener = name => { delete this.handlers[name]; };
    this.send = (name, event) => { this.handlers[name]?.(event); };
    const classSet = new Set(classes);
    this.classList = {contains:k => classSet.has(k), add:k => classSet.add(k)};
    if (parent) parent.children.push(this);
  }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  removeAttribute(name) { delete this.attributes[name]; }
  matches(selector) {
    return selector.split(',').some(raw => {
      const value = raw.trim();
      if (value === '[data-shelf-drag]') return this.getAttribute('data-shelf-drag') !== null;
      if (value === '[contenteditable=true]') return this.contentEditable === true;
      if (value === 'button.ms-frame') return this.tagName === 'BUTTON' && this.classList.contains('ms-frame');
      return this.tagName === value.toUpperCase();
    });
  }
  closest(selector) {
    for (let node = this; node; node = node.parentElement) if (node.matches(selector)) return node;
    return null;
  }
  contains(target) {
    for (let node = target; node; node = node.parentElement) if (node === this) return true;
    return false;
  }
}
function domTree(kind, placement) {
  const frame = placement === 'card' ? new DomNode('button', null, ['ms-frame']) : null;
  const element = new DomNode(kind, frame), inner = new DomNode('span', element);
  return {element, inner, frame, button:new DomNode('button'), favorite:new DomNode('button'),
    check:new DomNode('input'), other:new DomNode('select')};
}
function run(native, frame=false, placement='lightbox', seed=first) {
  const log=[], messages=[], files=[];
  const view={...hub(),postMessage:m=>messages.push(m)};
  const window={...hub(),chrome:native?{webview:view}:null};
  window.top=frame?{}:window;
  const tree=domTree(seed.kind, placement), element=tree.element;
  const env={window, document:{...hub(),getElementById:()=>null}, File:require('node:buffer').File,
    location:{protocol:'http:',hostname:'127.0.0.1',pathname:'/'},clearTimeout,setTimeout,AbortController,
    URLSearchParams, fetch:async(url,options)=>{
      log.push([url,options]);
      return {status:200,ok:true,headers:{get:()=> '3'}, blob:async()=>new Blob(['abc'],{type:'video/mp4'}),
              json:async()=>({ok:true,data:{ticket}})};
    }};
  vm.runInNewContext(file,env);
  const bind=(item=seed)=>window.bindShelfDrag(element,item,()=>rows);
  const down=(extra={})=>element.send('pointerdown',{isTrusted:true,isPrimary:true,pointerType:'mouse',button:0,
    buttons:1,target:element,...extra});
  function start(){
    const event={isTrusted:true,preventDefault(){this.stopped=true;},dataTransfer:{clearData(){},
      items:{clear(){files.length=0;},add:f=>files.push(f)}}};
    element.send('dragstart',event);return event;
  }
  return {bind,down,log,messages,files,start,window,element,tree,env,emit:data=>view.send('message',{data})};
}
(async()=>{
  const f=run(false,true);f.bind();f.down();assert.equal(f.log.length,0);
  const card=run(false,false,'card');card.bind();card.down();card.down({target:card.tree.inner});
  card.down({target:card.tree.frame}); card.down({target:card.tree.button});
  card.down({target:card.tree.favorite}); card.down({target:card.tree.check}); card.down({target:card.tree.other});
  await flush(); assert.equal(card.log.length,4);
  const b=run(false);b.bind();b.down({isTrusted:false});b.down({pointerType:'touch'});
  b.bind({...first,relative:'drive'+':/clip.mp4'});b.down();assert.equal(b.log.length,0);
  const release=b.bind();b.down();assert.ok(b.start().stopped);await flush();
  assert.equal(b.log.length,2);assert.ok(b.log.every(([url])=>url.startsWith('/api/gallery/file?')&&!url.includes('forbidden')));
  const drop=b.start();assert.ok(!drop.stopped);assert.equal(drop.dataTransfer.effectAllowed,'copy');
  assert.equal(b.files.length,2);assert.equal(await b.files[0].text(),'abc');assert.equal(b.files[1].name,'clip.mp4');
  assert.ok(b.start().stopped);release();assert.ok(!b.element.handlers.dragstart);
  const n=run(true); n.bind(); n.emit('shelf-ready '+doc);n.down(); await flush();
  assert.ok(n.start().stopped);assert.equal(n.log.length,1);assert.equal(n.messages.length,0);
  assert.equal(n.log[0][0],'/api/desktop/gallery-ticket');
  assert.deepEqual(JSON.parse(n.log[0][1].body),{document:doc,items:rows.map(({scope,relative,version})=>({scope,relative,version}))});
  n.emit('shelf-arm '+press);n.emit('shelf-arm '+press);
  assert.deepEqual(n.messages,['shelf-copy '+press+' '+ticket]);
  n.down();n.window.send('pointerup');n.emit('shelf-arm '+press);await flush();assert.equal(n.messages.length,1);
  n.down();n.emit('shelf-ready '+'e'.repeat(32));n.emit('shelf-arm '+press);await flush();assert.equal(n.messages.length,1);
})().catch(err=>{console.error(err);process.exitCode=1;});
"""


if __name__ == '__main__':
    unittest.main()
