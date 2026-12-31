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
        # Allow the creative workspace's six-second SQLite wait plus HTTP handling.
        timeout = 12 if path == '/api/creative_studio/state' else 5
        conn = http.client.HTTPConnection(*self.address, timeout=timeout)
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
        self.assertTrue({'civitai_hub', 'intake'} <= {p['id'] for p in data['panels']})
        self.assertNotIn('viewer', {p['id'] for p in data['plugins']})
        self.assertEqual(self.request('/plugin/viewer/')[0], 404)
        versions = {p['id']: p['version'] for p in data['plugins']}
        self.assertEqual((versions['gallery'], versions['civitai_hub']), ('2.1.0', '1.0.0'))
        html = (ROOT / 'web/static/index.html').read_text(encoding='utf8')
        for anchor in ('id="civitaiAccountCard"', 'id="openCivitaiAccount"', '/static/shelf-reroll.js'):
            self.assertEqual(html.count(anchor), 1)
        for path in ('/plugin/civitai_hub/', '/static/media-shelf.js', '/static/shelf-reroll.js'):
            self.assertEqual(self.request(path)[0], 200, path)

    def _data(self, path, body=None):
        status, raw = self.request(path, body)
        self.assertEqual(status, 200, (path, raw[:300]))
        return json.loads(raw)['data']

    def _catalog(self):
        return {row['id']: row for row in self._data('/api/plugins')['catalog']}

    def test_builtin_uses_are_available_and_listed_in_both_directions(self):
        catalog = self._catalog()
        expected, actual = [], []
        for pid, ctx in self.installed.items():
            uses = ctx.manifest.get('uses', [])
            self.assertCountEqual(catalog[pid]['dependencies'], [
                dict(provider=u['provider'], capability=u.get('capability', ''),
                     operation=u['operation'], available=True) for u in uses
            ], pid)
            expected.extend((u['provider'], pid, u.get('capability', ''), u['operation']) for u in uses)
            actual.extend((pid, i['plugin'], i['capability'], i['operation']) for i in catalog[pid]['impacts'])
        self.assertCountEqual(actual, expected)

    def test_intake_consumers_degrade_and_recover_without_duplicates(self):
        from agentbridge import plugins
        callers = {
            'extractor': ('/api/extractor/v1/mix/sources', None, 'capability_not_found'),
            'lora_hub': ('/api/lora_hub/styles', {}, 'unavailable'),
            'civitai_hub': (HUB + 'libraries', None, 'unavailable'),
            'qqinbox': ('/api/qqinbox/libraries', None, 'unavailable'),
            'qqcollect': ('/api/qqcollect/libraries', None, 'unavailable'),
        }
        caps = {c['name'] for c in plugins.capabilities() if c['plugin'] == 'intake'}
        impacts = self._catalog()['intake']['impacts']
        affected = {(i['plugin'], i['capability']) for i in impacts}
        for pid in callers:
            capability = 'asset.source' if pid == 'lora_hub' else 'asset.libraries'
            self.assertIn((pid, capability), affected)

        def check(available):
            catalog = self._catalog()
            self.assertCountEqual(catalog['intake']['impacts'], impacts if available else [])
            expected = self.installed.keys() if available else self.installed.keys() - {'intake'}
            self.assertCountEqual([c.plugin_id for c in plugins.discover()], expected)
            self.assertEqual(sum(p['id'] == 'intake' for p in plugins.panels()), int(available))
            for name in caps:
                providers = [p['plugin'] for p in plugins.capability_providers(name)]
                self.assertEqual(providers.count('intake'), int(available), name)
            for pid, (path, body, error) in callers.items():
                with self.subTest(plugin=pid, available=available):
                    self.assertEqual(catalog[pid]['status'], 'loaded')
                    deps = [d for d in catalog[pid]['dependencies'] if d['provider'] == 'intake']
                    self.assertTrue(deps)
                    for dep in deps:
                        self.assertIs(dep['available'], available)
                    if available:
                        data = self._data(path, body)
                        self.assertIsInstance(data['items' if pid == 'lora_hub' else 'libraries'], list)
                    else:
                        status, raw = self.request(path, body)
                        self.assertGreaterEqual(status, 400)
                        self.assertEqual(json.loads(raw)['error']['code'], error)

        check(True)
        self._data('/api/plugins/disable', {'id': 'intake'})
        try:
            check(False)
        finally:
            self._data('/api/plugins/enable', {'id': 'intake'})
        check(True)
        result = self._data('/api/plugins/reload', {'id': 'intake'})
        self.assertTrue(result['loaded'])
        self.assertFalse(result.get('fallback'))
        check(True)

    def test_run_disabled_preserves_creative_editing(self):
        from agentbridge import plugins
        prefix = '/api/creative_studio/'
        impacts = self._catalog()['run']['impacts']
        self.assertIn(('creative_studio', 'run.submit'), {(i['plugin'], i['capability']) for i in impacts})

        def check(available):
            with patch.object(plugins, 'snapshot', side_effect=AssertionError('full plugin scan')):
                state = self._data(prefix + 'state', {})
                self.assertIs(self._data(prefix + 'availability', {})['runAvailable'], available)
            self.assertIs(state['runAvailable'], available)
            self.assertTrue(state['previzAvailable'])
            return state

        check(True)
        with patch.object(plugins, 'capability_providers', return_value=[{'plugin': 'other'}]):
            check(False)
        self._data('/api/plugins/disable', {'id': 'run'})
        try:
            state = check(False)
            state['doc']['series'][0]['pages'][0]['sections'][0]['text'] = 'offline'
            saved = self._data(prefix + 'save', {'doc': state['doc'], 'rev': state['rev']})
            self.addCleanup(self._data, prefix + 'save', {'rev': saved['rev'], 'restore': state['rev']})
            self.assertGreater(saved['rev'], state['rev'])
            self.assertEqual(check(False)['doc'], state['doc'])
        finally:
            self._data('/api/plugins/enable', {'id': 'run'})
        self.assertEqual(check(True)['doc'], state['doc'])
        self.assertTrue(self._data('/api/plugins/reload', {'id': 'run'})['loaded'])
        self.assertEqual([p['plugin'] for p in plugins.capability_providers('run.submit')], ['run'])
        check(True)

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

    def test_native_and_drafts_are_same_origin_only(self):
        cookie = self.request('/login')
        library = '/api/prompt/v1/native-library'
        drafts = '/api/extractor/v1/mix/draw-drafts'
        for path, body in ((library, {}), (drafts, {'action': 'list'})):
            self.assertEqual(self.request(path, body, cookie=cookie, origin='https://example.invalid')[0], 403)
            self.assertEqual(self.request(path, body, cookie=cookie)[0], 200)
        doc = json.loads(self.request(library, {}, cookie=cookie)[1])['data']
        doc['book']['fields'][0]['label'] = '合成角色'
        self.assertEqual(self.request(library, doc, cookie=cookie)[0], 200)
        self.assertEqual(json.loads(self.request(library, {}, cookie=cookie)[1])['data']['book'], doc['book'])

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
