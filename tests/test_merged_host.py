"""Both generation paths must work in one public installation, without a live upstream."""
from contextlib import ExitStack
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name) for name in ('web', 'py')]
HUB = '/api/civitai_hub/'
REROLL = '/api/gallery/reroll/'


class MergedHost(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        home = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT / 'tests')))
        stack.enter_context(patch.dict(os.environ))
        for k in list(os.environ):
            if k.startswith(('AGENT_BRIDGE_', 'COMFY', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_')) or k.endswith('_PROXY'):
                del os.environ[k]
        os.environ.update(AGENT_BRIDGE_ROOT=str(ROOT), AGENT_BRIDGE_HOME=str(home),
                          INTAKE_STATE=str(home / 'intake'), INTAKE_VAULT=str(home / 'vault'),
                          INTAKE_REGISTRY=str(home / 'intake/registry.json'), EXTRACTOR_HOME=str(home / 'extractor'))
        (home / 'config.json').write_text(json.dumps(dict(local_auto_login=False, lora_manager=False,
                output_dir=str(home / 'output'), input_dir=str(home / 'input'))), encoding='utf8')
        from agentbridge import plugins
        import server
        cls.key = secrets.token_hex(24)
        handler = type('LocalBrowser', (server.Handler,), {'tokens': {cls.key: 'admin'}})
        httpd = server.BoundedThreadingHTTPServer(('127.0.0.1', 0), handler)
        stack.callback(httpd.server_close)
        cls.address = httpd.server_address
        cls.origin = 'http://%s:%s' % cls.address
        cls.unexpected = []
        connect = socket.socket.connect

        def local_only(sock, addr):
            if addr != cls.address:
                cls.unexpected.append(addr)
                raise AssertionError('Unexpected upstream connection')
            return connect(sock, addr)

        stack.enter_context(patch.object(socket.socket, 'connect', local_only))
        cls.installed = {p.plugin_id: p for p in plugins.discover()}
        if plugins.errors():
            raise RuntimeError(plugins.errors())
        thread = threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        stack.callback(thread.join, 3)
        stack.callback(httpd.shutdown)

    def tearDown(self):
        self.assertEqual(self.unexpected, [])

    def request(self, path, body=None, *, cookie=None, origin=None):
        conn = http.client.HTTPConnection(*self.address, timeout=5)
        headers = {'Origin': origin or self.origin, 'Content-Type': 'application/json'}
        if path == '/login':
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
            body = urlencode({'token': self.key})
        else:
            headers.update({'Cookie': cookie} if cookie else {'Authorization': 'Bearer ' + self.key})
            if body is not None:
                body = json.dumps(body)
        try:
            conn.request('GET' if body is None else 'POST', path, body, headers)
            with conn.getresponse() as r:
                raw = r.read()
                self.assertNotIn(self.key.encode(), raw)
                if path == '/login':
                    self.assertEqual(r.status, 302)
                    return r.getheader('Set-Cookie').split(';', 1)[0]
                return r.status, raw
        finally:
            conn.close()

    def test_both_plugins_and_entry_points(self):
        code, raw = self.request('/api/plugins')
        self.assertEqual(code, 200)
        data = json.loads(raw)['data']
        self.assertIs(data['local_admin'], True)
        self.assertTrue({'civitai_hub', 'viewer'} <= {p['id'] for p in data['panels']})
        versions = {p['id']: p['version'] for p in data['plugins']}
        self.assertEqual((versions['gallery'], versions['civitai_hub']), ('2.1.0', '1.0.0'))
        html = (ROOT / 'web/static/index.html').read_text(encoding='utf8')
        for anchor in ('id="civitaiAccountCard"', 'id="openCivitaiAccount"', '/static/shelf-reroll.js'):
            self.assertEqual(html.count(anchor), 1)
        for path in ('/plugin/civitai_hub/', '/plugin/viewer/', '/static/shelf-reroll.js'):
            self.assertEqual(self.request(path)[0], 200, path)

    def test_route_guards_remain_independent(self):
        from agentbridge import plugins
        routes = {(m, p): f for m, p, f in plugins.all_routes()}
        for path in (HUB + 'generate/submit', REROLL + 'submit'):
            route = routes['POST', path]
            self.assertTrue(route.local_browser_only)
            self.assertEqual(bool(getattr(route, 'browser_session_only', False)), path.startswith(REROLL))
            self.assertEqual(self.request(path, {}, origin='https://example.invalid')[0], 403)
        self.assertEqual(self.request(HUB + 'status')[0], 200)
        self.assertEqual(self.request(REROLL + 'prepare', {})[0], 403)
        cookie = self.request('/login')
        self.assertEqual(self.request(HUB + 'status', cookie=cookie)[0], 200)
        self.assertEqual(self.request(REROLL + 'prepare', {}, cookie=cookie)[0], 400)
        self.assertEqual(self.request(HUB + 'status')[0], 200)

    def test_nested_context_cannot_leak_gallery_binding(self):
        from agentbridge import plugins
        active = ['live']
        with plugins.request_context('admin', '127.0.0.1', browser_check=lambda: active[0]):
            self.assertEqual(plugins.browser_session_tag(), 'live')
            with plugins.request_context('admin', '127.0.0.1'):
                self.assertIsNone(plugins.browser_session_tag())
            self.assertEqual(plugins.browser_session_tag(), 'live')
            active[0] = None
            self.assertIsNone(plugins.browser_session_tag())
        self.assertIsNone(plugins.current_role())
        self.assertIsNone(plugins.browser_session_tag())


if __name__ == '__main__':
    unittest.main()
