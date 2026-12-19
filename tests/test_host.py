"""Compatibility checks for plugin-owned HTTP adapters, commands and worker recovery."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import source_release


class HostTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
        cls.addClassCleanup(tmp.cleanup)
        app = Path(tmp.name)
        for name, data in source_release.collect().items():
            out = app / name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
        for key in list(os.environ):
            if key.startswith(('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_')):
                del os.environ[key]
        os.environ.update(AGENT_BRIDGE_ROOT=str(app), AGENT_BRIDGE_HOME=str(app))
        sys.path[:0] = [str(app / 'py'), str(app / 'web')]
        from agentbridge import plugins, cli
        import server
        cls.plugins, cls.cli, cls.server = plugins, cli, server
        cls.loaded = {ctx.plugin_id:ctx for ctx in plugins.discover()}
        assert not plugins.errors(), plugins.errors()

    def _local_request(self, path='/', headers=None, peer='127.0.0.1', method='GET'):
        from http.client import HTTPConnection
        from http.server import HTTPServer
        from threading import Thread

        class Handler(self.server.Handler):
            def handle(self):
                self.client_address = (peer, self.client_address[1])
                super().handle()

        with HTTPServer(('127.0.0.1', 0), Handler) as web:
            web.timeout = 5
            worker = Thread(target=web.handle_request, daemon=True)
            worker.start()
            conn = HTTPConnection(*web.server_address, timeout=5)
            try:
                headers = dict(headers or {})
                if headers.get('Host') in ('localhost', '[::1]'):
                    headers['Host'] += ':' + str(web.server_port)
                conn.request(method, path, headers=headers)
                reply = conn.getresponse()
                return reply.status, reply.headers, reply.read()
            finally:
                conn.close()
                worker.join(6)

    def test_direct_desktop_entry_and_anonymous_api(self):
        self.assertIs(self.server.config.DEFAULTS['local_auto_login'], True)
        for host in (None, 'localhost', '[::1]'):
            with self.subTest(host=host):
                status, headers, body = self._local_request('/?tab=gal', {'Host': host} if host else {})
                self.assertEqual(status, 200)
                self.assertTrue(body == (self.server.STATIC_DIR / 'index.html').read_bytes())
                cookie = headers.get('Set-Cookie', '')
                self.assertTrue('HttpOnly' in cookie and 'SameSite=Strict' in cookie)
                token = cookie.partition(';')[0].partition('=')[2]
                self.addCleanup(self.server._revoke_session, token)
                self.assertEqual(self.server._session_role(token), 'admin')
        self.assertEqual(self._local_request('/api/workflows')[0], 401)
        self.assertEqual(self._local_request('/login', {'Origin': 'https://example.invalid'}, method='POST')[0], 403)

    def test_local_entry_rejects_remote_host_forwarding_and_cross_site(self):
        cases = [{'Host': 'example.invalid'}, {'Host': '192.0.2.2'}, {'Host': 'localhost:invalid'},
                 {'Forwarded': 'proto=https'}, {'X-Forwarded-Host': 'localhost'},
                 {'X-Forwarded-For': '192.0.2.2'}, {'X-Forwarded-Proto': 'http'},
                 {'X-Real-IP': '127.0.0.1'}, {'Via': '1.1 proxy'}, {'Origin': 'null'},
                 {'Referer': 'https://example.invalid/'}, {'Sec-Fetch-Site': 'same-site'},
                 {'Sec-Fetch-Site': 'cross-site'}, {'Authorization': 'Bearer invalid'}]
        for headers in cases:
            with self.subTest(headers=headers):
                status, response, body = self._local_request(headers=headers)
                self.assertIn(status, (200, 403))
                self.assertNotIn('Set-Cookie', response)
                self.assertFalse(body == (self.server.STATIC_DIR / 'index.html').read_bytes())
        base_cfg = self.server.config.load()
        with patch.object(self.server.config, 'load',
                          return_value={**base_cfg, 'web_allowed_cidrs': ['192.0.2.0/24']}):
            status, response, _ = self._local_request(peer='192.0.2.3')
            self.assertEqual(status, 200)
            self.assertNotIn('Set-Cookie', response)
            self.assertNotIn('Set-Cookie', self._local_request(headers={'Host': '192.0.2.2'})[1])
        self.assertEqual(self._local_request(peer='192.0.2.4')[0], 403)
        status, response, _ = self._local_request('/static/index.html', {'Forwarded': ''})
        self.assertEqual(status, 200)
        self.assertNotIn('Set-Cookie', response)
        with patch.object(self.server.config, 'load',
                          return_value={**base_cfg, 'local_auto_login': False}):
            self.assertNotIn('Set-Cookie', self._local_request()[1])

    def test_csp_headers_mime_origin_and_cookie_rules(self):
        import re
        status, headers, _ = self._local_request('/')
        self.assertEqual(status, 200)
        index_csp = headers.get('Content-Security-Policy', '')
        self.assertIn("sha256-7daTJ2LpbYy/osJwjBaOKRSb8D6DQTclSIfF0dBGAS4=", index_csp)
        token = headers.get('Set-Cookie', '').partition(';')[0].partition('=')[2]
        self.addCleanup(self.server._revoke_session, token)
        # 插件页按路由下发 CSP（禁止内联脚本）且不受 mimetypes 注册表污染影响
        for path in ('/plugin/annotations/', '/plugin/style/', '/plugin/intake/',
                     '/plugin/extractor/', '/plugin/qqinbox/', '/plugin/toolflow/',
                     '/plugin/viewer/', '/plugin/tag_library/'):
            with self.subTest(path=path):
                status, h, _ = self._local_request(path, {'Cookie': 'ab_token=' + token})
                self.assertEqual(status, 200)
                csp = h.get('Content-Security-Policy', '')
                self.assertIn("script-src 'self'", csp)
                self.assertNotIn('unsafe-eval', csp)
                self.assertIn('style-src', csp)
        with patch.object(self.server.mimetypes, 'guess_type', return_value=('text/plain', None)):
            status, h, _ = self._local_request('/static/app.js', {'Cookie': 'ab_token=' + token})
        self.assertEqual(status, 200)
        self.assertEqual(h.get('Content-Type'), 'text/javascript; charset=utf-8')
        # 登录页也有 CSP
        with patch.object(self.server.Handler, 'local_auto_login', False):
            status, h, _ = self._local_request('/')
        self.assertEqual(status, 200)
        self.assertIn("default-src 'none'", h.get('Content-Security-Policy', ''))
        # Origin / Cookie 规则：带 Cookie 的 POST 缺 Origin/Referer 必须拒绝
        self.assertFalse(self.server.origin_allowed({'Host': '127.0.0.1:8196', 'Cookie': 'ab_token=x'}))
        self.assertTrue(self.server.origin_allowed({'Host': '127.0.0.1:8196'}))
        self.assertTrue(self.server.origin_allowed({
            'Host': '127.0.0.1:8196', 'Origin': 'http://127.0.0.1:8196', 'Cookie': 'ab_token=x'}))
        # 所有插件页均带 <meta> CSP，且没有内联 <script> 执行体
        files = source_release.collect()
        for name, data in files.items():
            if name.startswith('plugins/') and name.endswith('/static/index.html'):
                text = data.decode('utf-8')
                self.assertIn('Content-Security-Policy', text, name)
                self.assertIsNone(re.search(r'<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>', text, re.I), name)

    def test_viewer_pair_is_not_upgraded_by_local_entry(self):
        path = '/?t=' + self.server._new_pair('viewer')
        status, headers, _ = self._local_request(path)
        self.assertEqual(status, 200)
        token = headers.get('Set-Cookie', '').partition(';')[0].partition('=')[2]
        self.addCleanup(self.server._revoke_session, token)
        self.assertEqual(self.server._session_role(token), 'viewer')
        self.assertNotIn('Set-Cookie', self._local_request(path)[1])

    def test_compatibility_routes_are_bound_only_to_their_owner(self):
        count = 0
        for pid, ctx in self.loaded.items():
            for name, handler in getattr(ctx, 'web_handlers', {}).items():
                count += 1
                self.assertEqual(handler.__module__, f'agentbridge_plugin_{pid}.web_api')
                route = getattr(self.server, name)
                self.assertIn(route, self.server.API.values())
                fake = SimpleNamespace(plugin_id='another', web_handlers={name: Mock()})
                with patch.object(self.plugins, 'discover', return_value=[fake]):
                    status, _, data = route({})
                    self.assertEqual(status, 503)
                    self.assertEqual(json.loads(data)['error']['code'], 'plugin_unavailable')
                    fake.web_handlers[name].assert_not_called()
        self.assertEqual(count, 27)

    def test_dispatch_uses_real_old_envelopes(self):
        for name, payload in [('api_job', None), ('api_run', {}), ('api_upload', {}),
                              ('api_workflow_fields_post', {}), ('api_lora', None),
                              ('api_setup_import', {}), ('api_job_file', None),
                              ('api_progress_preview', None)]:
            with self.subTest(name=name):
                response = self.plugins.call_route(getattr(self.server, name), {}, payload)
                self.assertEqual(response[0], 400)
                self.assertFalse(json.loads(response[2])['ok'])
        bundled = json.loads(self.server.api_workflows({})[2])['data']['workflows']
        self.assertEqual({w['id'] for w in bundled if w['source'] == 'builtin'},
                         {'moss', 'anima', 'krea2', 'mimi_moss_k2', 'mimi_moss_k2_native'})

    def test_preview_routes_require_session_and_accept_query_token(self):
        token = self.server._new_session('viewer')
        self.addCleanup(self.server._revoke_session, token)
        self.assertEqual(self._local_request('/api/job/file?type=temp&filename=a.png')[0], 401)
        self.assertEqual(self._local_request('/api/progress/preview?id=abc')[0], 401)
        status, _, body = self._local_request('/api/job/file?type=temp&filename=a.png&t=' + token)
        self.assertEqual(status, 404)
        self.assertFalse(json.loads(body)['ok'])
        status, _, body = self._local_request('/api/progress/preview?id=abc&t=' + token)
        self.assertEqual(status, 404)
        self.assertFalse(json.loads(body)['ok'])
        out_dir = Path(self.server.config.ROOT) / 'host-output-test'
        out_dir.mkdir(parents=True, exist_ok=True)
        payload = b'\x89PNG\r\n\x1a\nHOSTDATA'
        (out_dir / 'pic.png').write_bytes(payload)
        grant = self.loaded['queue'].web_handlers['api_job_file'].__globals__['_grant_output']
        grant('output', '', 'pic.png')
        with patch.object(self.server.config, 'output_dir', return_value=out_dir):
            status, headers, body = self._local_request('/api/job/file?type=output&filename=pic.png&t=' + token)
            self.assertEqual(status, 200)
            self.assertEqual(headers.get('Content-Type'), 'image/png')
            self.assertEqual(body, payload)
            status, _, _ = self._local_request(
                '/api/job/file?type=output&filename=pic.png&foo=&t=' + token)
            self.assertEqual(status, 400)
            status, _, _ = self._local_request(
                '/api/job/file?type=output&filename=pic.png&subfolder=&subfolder=&t=' + token)
            self.assertEqual(status, 400)
        self.assertEqual(self._local_request(
            '/api/job/file?type=output&filename=pic.png',
            {'Cookie': 'ab_token=' + token}, method='POST')[0], 403)

    def test_cli_bad_registration_is_atomic(self):
        def conflict(sub, root):
            sub.add_parser('leftover', aliases=['web'])
        def broken(sub, root):
            sub.add_parser('partial')
            raise RuntimeError('incomplete')
        def valid(sub, root):
            sub.add_parser('independent').set_defaults(marker=1)
        extras = [SimpleNamespace(plugin_id='aaa_' + fn.__name__, _commands=[fn])
                  for fn in (conflict, broken, valid)]
        with patch.object(self.plugins, 'discover', return_value=extras + list(self.loaded.values())), \
                contextlib.redirect_stderr(io.StringIO()):
            parser = self.cli.build_parser()
            self.assertEqual(parser.parse_args(['independent']).marker, 1)
            self.assertTrue(callable(parser.parse_args(['web']).handler))
            self.assertNotIn('leftover', parser.format_help())
            self.assertNotIn('partial', parser.format_help())

    def test_worker_reset_uses_request_context(self):
        from agentbridge.output import CliError
        handler = next(fn for m, path, fn in self.plugins.all_routes() if path == '/api/meta/restart-worker')
        with patch.object(self.plugins, 'restart_worker') as restart:
            for role, addr in [('viewer', '127.0.0.1'), ('admin', '192.0.2.1')]:
                with self.plugins.request_context(role, addr), self.assertRaises(CliError) as failure:
                    handler({}, {'plugin': 'wordstats'})
                self.assertEqual(failure.exception.code, 'forbidden')
            restart.assert_not_called()
            with self.plugins.request_context('admin', '127.0.0.1'):
                self.assertTrue(handler({}, {'plugin': 'wordstats'})['reset'])
            restart.assert_called_once_with('wordstats')

    def test_legacy_capabilities_remain_available(self):
        for name, pid in [('image.latest', 'gallery'), ('model.inventory', 'models'),
                          ('preset.list', 'preset'), ('system.plugins', 'meta'), ('queue.status', 'queue'),
                          ('lora.inventory', 'lora'), ('prompt.random', 'prompt'), ('run.submit', 'run')]:
            self.assertIn(pid, {row['plugin'] for row in self.plugins.capability_providers(name)})
        from agentbridge.services import lora
        with patch.object(lora, 'scan_loras', return_value=[{'name':'test'}]) as scan:
            value = self.plugins.call_capability('lora.inventory', {}, plugin='lora')['result']
            scan.assert_called_once_with()
            self.assertEqual(value['count'], 1)


    def test_me_reports_session_role_and_scope(self):
        viewer = self.server._new_session('viewer')
        self.addCleanup(self.server._revoke_session, viewer)
        status, _, body = self._local_request('/api/me?t=' + viewer)
        self.assertEqual(status, 200)
        data = json.loads(body)['data']
        self.assertEqual((data['role'], data['admin'], data['viewer'], data['local_admin']),
                         ('viewer', False, True, False))
        admin = self.server._new_session('admin')
        self.addCleanup(self.server._revoke_session, admin)
        status, _, body = self._local_request('/api/me?t=' + admin)
        self.assertEqual(status, 200)
        data = json.loads(body)['data']
        self.assertEqual((data['role'], data['admin'], data['local_admin']),
                         ('admin', True, True))
        self.assertEqual(self._local_request('/api/me')[0], 401)

    def test_malformed_workflow_and_numeric_validation(self):
        from agentbridge import registry
        from agentbridge.output import CliError
        wf_dir = Path(self.server.config.load()['_root']) / 'workflows'
        wf_dir.mkdir(exist_ok=True)
        bad_null = wf_dir / 'audit-bad-null.json'
        bad_list = wf_dir / 'audit-bad-list.json'
        try:
            bad_null.write_text('null', encoding='utf-8')
            bad_list.write_text('["id", "api_file", "fields"]', encoding='utf-8')
            items = registry.load_all(refresh=True)
            self.assertNotIn('audit-bad-null', items)
            self.assertNotIn('audit-bad-list', items)
            files = {e['file'] for e in registry.load_errors()}
            self.assertIn('audit-bad-null.json', files)
            self.assertIn('audit-bad-list.json', files)
        finally:
            bad_null.unlink(missing_ok=True)
            bad_list.unlink(missing_ok=True)
            registry.load_all(refresh=True)
        self.assertFalse(registry.valid_id('CON.txt'))
        with self.assertRaises(CliError):
            registry.coerce({'key': 'x', 'type': 'int'}, 3.5)
        with self.assertRaises(CliError):
            registry.coerce({'key': 'x', 'type': 'float'}, 'nan')
        with self.assertRaises(CliError):
            registry.parse_lora_specs('<lora:broken:1.2.3>')


if __name__ == '__main__':
    unittest.main()
