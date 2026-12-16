"""Plugin management: catalog, targeted enable/disable, uninstall rollback and HTTP contracts."""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))

ALPHA = '''
def setup(ctx):
    marker = ctx.root / "setup_count.txt"
    marker.write_text(str(int(marker.read_text()) + 1) if marker.exists() else "1", encoding="utf-8")
    ctx.register_capability("alpha.echo", lambda p: {"value": (p or {}).get("value")}, title="Echo")
    ctx.register_route("GET", "/api/alpha/ping", lambda q: {"pong": True})
    ctx.register_panel({"id": "alpha", "title": "Alpha 面板", "order": 10})
    ctx.register_retire(lambda: (ctx.root / "retired.txt").write_text("1", encoding="utf-8"))
'''

BETA = '''
def setup(ctx):
    ctx.register_capability("beta.value", lambda p: 42, title="Beta")
'''

PROCESS = '''
import os
def setup(ctx):
    ctx.register_capability("heavy.pid", lambda p: os.getpid(), title="PID")
'''


def _write_plugin(root: Path, pid: str, manifest: dict, code: str | None = ALPHA, *, subdirs=()):
    directory = root / pid
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
    if code is not None:
        (directory / 'plugin.py').write_text(code, encoding='utf-8')
    for sub in subdirs:
        (directory / sub).mkdir(parents=True, exist_ok=True)
    return directory


class PluginManageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import source_release
        cls._app_tmp = tempfile.TemporaryDirectory(prefix='pm-app-')
        cls.addClassCleanup(cls._app_tmp.cleanup)
        cls.app = Path(cls._app_tmp.name) / 'app'
        for rel, content in source_release.collect().items():
            target = cls.app / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        cls._env = patch.dict(os.environ)
        cls._env.start()
        cls.addClassCleanup(cls._env.stop)
        for key in list(os.environ):
            if key.startswith(('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_', 'COMFY', 'PYTHON')):
                del os.environ[key]
        home = Path(cls._app_tmp.name) / 'home'
        home.mkdir()
        os.environ.update(AGENT_BRIDGE_ROOT=str(cls.app), AGENT_BRIDGE_HOME=str(home))
        sys.path[:0] = [str(cls.app / 'py'), str(cls.app / 'web')]
        cls.addClassCleanup(sys.path.__delitem__, slice(0, 2))
        from agentbridge import config, plugins, worker
        import server
        cls.config, cls.plugins, cls.worker, cls.server = config, plugins, worker, server
        cls.CliError = __import__('agentbridge.output', fromlist=['CliError']).CliError

    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        base = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix='pm-case-')))
        self.home = base / 'home'
        self.home.mkdir()
        self.pdir = base / 'plugins'
        self.pdir.mkdir()
        self.stack.enter_context(patch.dict(os.environ, {'AGENT_BRIDGE_HOME': str(self.home)}))
        self.stack.enter_context(patch.object(self.config, '_data_root', None))
        self.stack.enter_context(patch.object(self.config, '_cache', None))
        self.stack.enter_context(patch.object(self.config, '_active_path', None))
        self.stack.enter_context(patch.object(self.config, 'CONFIG_PATH', self.home / 'config.json'))
        self.stack.enter_context(patch.object(self.plugins, 'plugins_root', return_value=self.pdir))
        self.stack.enter_context(patch.object(self.plugins, '_loaded', None, create=True))
        self.stack.enter_context(patch.object(self.plugins, '_errors', [], create=True))
        self.stack.enter_context(patch.object(self.plugins, '_loading', False, create=True))
        self.stack.enter_context(patch.object(self.plugins, '_retiring_failed', set(), create=True))
        self.stack.enter_context(patch.object(self.worker, '_pending_workers', []))
        self.stack.enter_context(patch.object(self.worker, '_pending_workers_lock', __import__('threading').Lock()))
        (self.home / 'config.json').write_text('{}', encoding='utf-8')
        self.config._cache = None
        self._write_fixtures()
        with contextlib.redirect_stderr(__import__('io').StringIO()):
            self.plugins.discover(refresh=True)
        self.assertEqual(self.plugins.errors(), [])

    def tearDown(self):
        # cleanup all synthetic workers before restoring patches
        loaded = list(self.plugins._loaded or []) + list(getattr(self.plugins, '_retiring_failed', set()))
        for ctx in loaded:
            w = getattr(ctx, '_worker', None)
            if w is not None:
                with contextlib.suppress(Exception):
                    w.close()
        for w in list(getattr(self.worker, '_pending_workers', [])):
            with contextlib.suppress(Exception):
                w.close()
        self.worker.retry_pending()
        for key in list(sys.modules):
            if key.startswith(('agentbridge_plugin_alpha', 'agentbridge_plugin_beta', 'agentbridge_plugin_heavy', 'agentbridge_plugin_later')):
                sys.modules.pop(key, None)
        self.plugins._loading = False

    def _write_fixtures(self):
        _write_plugin(self.pdir, 'alpha', {
            'id': 'alpha', 'name': 'Alpha', 'version': '1.0.0', 'api': 2, 'entry': 'plugin.py',
            'description': 'Alpha 插件：用于测试插件管理的基本功能与简短简介截断',
            'author': 'qa', 'homepage': 'https://example.com/alpha', 'group': 'extension',
        }, ALPHA)
        _write_plugin(self.pdir, 'beta', {
            'id': 'beta', 'name': 'Beta', 'version': '2.0.0', 'api': 2, 'entry': 'plugin.py',
            'description': 'Beta plugin', 'homepage': 'javascript:alert(1)',
        }, BETA)
        _write_plugin(self.pdir, 'heavy', {
            'id': 'heavy', 'name': 'Heavy', 'version': '1.0.0', 'api': 2, 'entry': 'plugin.py',
            'execution': 'process',
            'worker': {'startup_timeout': 5, 'timeout': 5, 'max_concurrency': 1, 'max_failures': 3},
            'description': 'Process plugin',
        }, PROCESS)

    @staticmethod
    def _decode(res):
        if isinstance(res, tuple):
            status = res[0]
            headers = res[1] if len(res) >= 3 else {}
            body = res[-1]
            data = json.loads(body) if isinstance(body, (bytes, str)) else body
            return status, data, headers
        return 200, res, {}

    def _item(self, pid):
        return next(x for x in self.plugins.catalog() if x['id'] == pid)

    def test_catalog_snapshot_and_cleaning_rules(self):
        snap = self.plugins.snapshot()
        self.assertEqual({x['id'] for x in snap['catalog']}, {'alpha', 'beta', 'heavy'})
        alpha = self._item('alpha')
        self.assertEqual(alpha['homepage'], 'https://example.com/alpha')
        self.assertEqual(alpha['status'], 'loaded')
        self.assertTrue(alpha['loaded'])
        self.assertFalse(alpha['fallback'])
        self.assertIn('summary', alpha)
        self.assertLessEqual(len(alpha['description']), 300)
        beta = self._item('beta')
        self.assertEqual(beta['homepage'], '')
        self.assertEqual(beta['group'], 'extension')
        self.assertEqual({x['id']: x['group'] for x in snap['plugins']}['alpha'], 'extension')
        # text cleaning / homepage / path scrub
        self.assertEqual(self.plugins._clean_text({'x': 1}, 10, 'fallback'), 'fallback')
        self.assertEqual(self.plugins._clean_text('  a\n\tb  ', 10), 'a b')
        url = 'https://example.com/a?b=1'
        self.assertEqual(self.plugins._scrub_paths(url), url)
        self.assertEqual(self.plugins._scrub_paths('a/b'), 'a/b')
        sep = chr(92)
        raw_path = '失败' + 'C' + ':' + sep + 'x'
        self.assertIn('<路径>', self.plugins._scrub_paths(raw_path))
        slash = chr(47)
        self.assertIn('<路径>', self.plugins._scrub_paths('错误' + slash + 'home' + slash + 'u' + slash + 'x' + slash))
        self.assertEqual(self.plugins._safe_homepage(123), '')
        self.assertEqual(self.plugins._safe_homepage('http://user:pass@example.com/'), '')
        self.assertEqual(self.plugins._safe_homepage('http://bad host/x'), '')
        self.assertEqual(self.plugins._safe_homepage('https://example.com/ok'), 'https://example.com/ok')
        # manifest id mismatch and invalid JSON become error entries, not crashes
        bad = self.pdir / 'bad'
        bad.mkdir()
        (bad / 'manifest.json').write_text('{not json', encoding='utf-8')
        wrong = _write_plugin(self.pdir, 'wrong', {'id': 'other', 'name': 'Wrong', 'version': '1', 'api': 2, 'entry': 'plugin.py'}, BETA)
        with contextlib.redirect_stderr(__import__('io').StringIO()):
            self.plugins.discover(refresh=True)
        self.assertEqual(self._item('bad')['status'], 'error')
        self.assertEqual(self._item('wrong')['status'], 'error')
        self.assertEqual(self._item('wrong')['error'], '插件 id 与目录名不一致')
        blob = json.dumps(self.plugins.snapshot(), ensure_ascii=False)
        self.assertNotIn(str(self.pdir), blob)
        self.assertNotIn(str(self.home), blob)
        shutil.rmtree(bad)
        shutil.rmtree(wrong)
        with contextlib.redirect_stderr(__import__('io').StringIO()):
            self.plugins.discover(refresh=True)

    def test_targeted_disable_enable_does_not_touch_other_plugins(self):
        ctxs = {c.plugin_id: c for c in self.plugins.discover()}
        alpha_obj = ctxs['alpha']
        beta_obj = ctxs['beta']
        self.assertEqual((self.pdir / 'alpha' / 'setup_count.txt').read_text(), '1')
        res = self.plugins.set_enabled('alpha', False)
        self.assertEqual(res, {'id': 'alpha', 'enabled': False, 'loaded': False})
        self.assertIn('alpha', self.config.load()['disabled_plugins'])
        self.assertEqual(self.plugins.discover()[-1].plugin_id != 'alpha', True)
        self.assertNotIn('alpha', {c.plugin_id for c in self.plugins.discover()})
        names = {x['name'] for x in self.plugins.capabilities()}
        self.assertNotIn('alpha.echo', names)
        self.assertEqual([p for p in self.plugins.panels() if p['id'] == 'alpha'], [])
        self.assertEqual([r for r in self.plugins.all_routes() if r[1] == '/api/alpha/ping'], [])
        self.assertIs({c.plugin_id: c for c in self.plugins.discover()}['beta'], beta_obj)
        self.assertIs(beta_obj, ctxs['beta'])
        self.assertEqual((self.pdir / 'alpha' / 'retired.txt').read_text(), '1')
        self.assertEqual(self._item('alpha')['status'], 'disabled')
        # disabled with broken manifest still catalogued as disabled, no error
        (self.pdir / 'alpha' / 'manifest.json').write_text('{broken', encoding='utf-8')
        with contextlib.redirect_stderr(__import__('io').StringIO()):
            self.plugins.discover(refresh=True)
        self.assertEqual(self._item('alpha')['status'], 'disabled')
        self.assertEqual(self.plugins.errors(), [])
        # restore manifest then enable
        _write_plugin(self.pdir, 'alpha', {
            'id': 'alpha', 'name': 'Alpha', 'version': '1.0.0', 'api': 2, 'entry': 'plugin.py',
            'description': 'Alpha', 'group': 'extension',
        }, ALPHA)
        res = self.plugins.set_enabled('alpha', True)
        self.assertEqual(res, {'id': 'alpha', 'enabled': True, 'loaded': True, 'fallback': False})
        self.assertNotIn('alpha', self.config.load()['disabled_plugins'])
        self.assertEqual((self.pdir / 'alpha' / 'setup_count.txt').read_text(), '2')
        self.assertEqual(self._item('alpha')['status'], 'loaded')
        self.assertNotIn('alpha.retired', {c.plugin_id for c in self.plugins.discover()})

    def test_new_plugin_retry_and_fallback_candidate(self):
        later = _write_plugin(self.pdir, 'later', {'id': 'later', 'name': 'Later', 'version': '1', 'api': 2, 'entry': 'plugin.py'}, BETA)
        snap = self.plugins.catalog()
        self.assertEqual(next(x for x in snap if x['id'] == 'later')['status'], 'error')
        res = self.plugins.set_enabled('later', True)
        self.assertTrue(res['loaded'])
        self.assertEqual({c.plugin_id for c in self.plugins.discover()}, {'alpha', 'beta', 'heavy', 'later'})
        # fallback: make alpha fail reload -> old version kept, error kind reload_fallback
        old_alpha = {c.plugin_id: c for c in self.plugins.discover()}['alpha']
        shutil.rmtree(self.pdir / 'alpha')
        _write_plugin(self.pdir, 'alpha', {'id': 'alpha', 'name': 'Alpha', 'version': '1.0.0', 'api': 2, 'mine': True, 'entry': 'plugin.py'}, 'def setup(ctx):\n    raise RuntimeError("boom")\n')
        with contextlib.redirect_stderr(__import__('io').StringIO()):
            self.plugins.discover(refresh=True)
        item = self._item('alpha')
        self.assertEqual(item['status'], 'loaded')
        self.assertTrue(item['fallback'])
        self.assertIs({c.plugin_id: c for c in self.plugins.discover()}['alpha'], old_alpha)
        self.assertIn('alpha.echo', {c['name'] for c in self.plugins.capabilities()})
        # fix plugin then enable candidate succeeds
        _write_plugin(self.pdir, 'alpha', {'id': 'alpha', 'name': 'Alpha', 'version': '1.0.0', 'api': 2, 'entry': 'plugin.py'}, ALPHA)
        res = self.plugins.set_enabled('alpha', True)
        self.assertEqual(res['loaded'], True)
        self.assertFalse(self._item('alpha')['fallback'])
        public = sys.modules.get('agentbridge_plugin_alpha')
        self.assertIsNotNone(public)
        self.assertEqual(self.plugins.call_capability('alpha.echo', {'value': 5}, plugin='alpha')['result'], {'value': 5})
        shutil.rmtree(later)

    def test_process_worker_disable_enable_and_close_failure_fail_closed(self):
        ctx = {c.plugin_id: c for c in self.plugins.discover()}['heavy']
        pid1 = self.plugins.call_capability('heavy.pid', {}, plugin='heavy')['result']
        child = next(iter(ctx._worker._children))
        res = self.plugins.set_enabled('heavy', False)
        self.assertEqual(res, {'id': 'heavy', 'enabled': False, 'loaded': False})
        self.assertIsNotNone(child.proc.poll())
        res = self.plugins.set_enabled('heavy', True)
        self.assertTrue(res['loaded'])
        ctx2 = {c.plugin_id: c for c in self.plugins.discover()}['heavy']
        pid2 = self.plugins.call_capability('heavy.pid', {}, plugin='heavy')['result']
        self.assertNotEqual(pid1, pid2)
        child2 = next(iter(ctx2._worker._children))
        with patch.object(self.worker._Child, 'close', side_effect=OSError('busy')):
            with self.assertRaises(self.CliError) as err:
                self.plugins.set_enabled('heavy', False)
            self.assertEqual(err.exception.code, 'plugin_error')
            self.assertEqual(self.config.load().get('disabled_plugins'), [])
            self.assertIn('heavy', {c.plugin_id for c in self.plugins.discover()})
            item = self._item('heavy')
            self.assertTrue(item['close_failed'])
            self.assertIn('停止插件失败', item['error'])
            with self.assertRaises(self.CliError) as err2:
                self.plugins.set_enabled('heavy', True)
            self.assertEqual(err2.exception.code, 'plugin_error')
            # refresh must preserve the close_failed context/error and not spawn a replacement
            with contextlib.redirect_stderr(__import__('io').StringIO()):
                self.plugins.discover(refresh=True)
            current = {c.plugin_id: c for c in self.plugins.discover()}['heavy']
            self.assertIs(current, ctx2)
            self.assertEqual(current._worker.status()['disabled'], True)
            self.assertTrue(self._item('heavy')['close_failed'])
            self.assertIsNone(child2.proc.poll())
        self.assertIsNone(child2.proc.poll())
        res = self.plugins.set_enabled('heavy', False)
        self.assertTrue(res['enabled'] is False)
        self.assertIsNotNone(child2.proc.poll())
        self.assertEqual(self._item('heavy')['status'], 'disabled')

    def test_uninstall_archive_tombstone_restore_and_failure_rollback(self):
        item_before = self._item('alpha')
        res = self.plugins.uninstall('alpha')
        self.assertTrue(res['removed'])
        self.assertIn('alpha', self.config.load()['disabled_plugins'])
        self.assertFalse((self.pdir / 'alpha').exists())
        archive = self.home / '.state' / 'plugins-removed' / res['archive']
        self.assertTrue((archive / 'manifest.json').is_file())
        self.assertNotIn('alpha', {x['id'] for x in self.plugins.catalog()})
        # restore archive manually: still disabled on refresh; enable loads it
        shutil.copytree(archive, self.pdir / 'alpha')
        with contextlib.redirect_stderr(__import__('io').StringIO()):
            self.plugins.discover(refresh=True)
        self.assertNotIn('alpha', {c.plugin_id for c in self.plugins.discover()})
        res = self.plugins.set_enabled('alpha', True)
        self.assertTrue(res['loaded'])
        # uninstall failure rolls back enabled state + runtime
        target_dir = self.pdir / 'alpha'
        with patch.object(self.plugins, '_move_plugin_directory', side_effect=self.plugins._MoveFailure('fail')):
            with self.assertRaises(self.CliError) as err:
                self.plugins.uninstall('alpha')
            self.assertEqual(err.exception.code, 'plugin_error')
        self.assertTrue(target_dir.is_dir())
        self.assertEqual(self.config.load().get('disabled_plugins'), [])
        self.assertIn('alpha', {c.plugin_id for c in self.plugins.discover()})
        self.assertEqual(self._item('alpha')['status'], 'loaded')
        self.assertEqual(item_before['status'], 'loaded')

    def test_http_handlers_roles_and_body_shape(self):
        admin = self.plugins.request_context('admin', '127.0.0.1')
        with admin:
            code, data, _h = self._decode(self.server.api_plugins({}))
        self.assertEqual(code, 200)
        inner = data.get('data', data)
        self.assertIs(inner['local_admin'], True)
        self.assertIn('catalog', inner)
        self.assertEqual([p['group'] for p in inner['plugins'] if p['id'] == 'alpha'], ['extension'])
        with self.plugins.request_context('viewer', '127.0.0.1'):
            code, vdata, _h = self._decode(self.server.api_plugins({}))
            vinner = vdata.get('data', vdata)
            self.assertIs(vinner['local_admin'], False)
            self.assertTrue(all(set(e) <= {'dir', 'error'} for e in vinner['errors']))
        with self.plugins.request_context('admin', None):
            code, data, _h = self._decode(self.server.api_plugins({}))
            inner = data.get('data', {})
            self.assertIs(inner.get('local_admin'), False)
            with self.assertRaises(self.CliError) as err:
                self.server.api_plugins_disable({}, {'id': 'alpha'})
            self.assertEqual(err.exception.code, 'forbidden')
        with self.plugins.request_context('viewer', '127.0.0.1'):
            with self.assertRaises(self.CliError) as err:
                self.server.api_plugins_disable({}, {'id': 'alpha'})
            self.assertEqual(err.exception.code, 'forbidden')
        with self.plugins.request_context('admin', '127.0.0.1'):
            with self.assertRaises(self.CliError) as err:
                self.server.api_plugins_uninstall({}, {'id': 'alpha'})
            self.assertEqual(err.exception.code, 'bad_param')
            with self.assertRaises(self.CliError) as err:
                self.server.api_plugins_disable({}, {'id': 'alpha', 'extra': 1})
            self.assertEqual(err.exception.code, 'bad_param')
            code, payload, _h = self._decode(self.server.api_plugins_disable({}, {'id': 'alpha'}))
            self.assertEqual(payload['data']['enabled'], False)
            code, payload, _h = self._decode(self.server.api_plugins_enable({}, {'id': 'alpha'}))
            self.assertEqual(payload['data']['loaded'], True)
        self.assertIn(('/api/plugins/disable'), self.server.SMALL_BODY_POST)
        self.assertEqual(self.server.SMALL_BODY_POST['/api/plugins/disable'], 64 * 1024)
        self.assertEqual(self.server.SMALL_BODY_POST['/api/plugins/uninstall'], 64 * 1024)

    def test_invalid_homepage_and_summary_truncation_do_not_leak(self):
        long_desc = '简介' * 100
        _write_plugin(self.pdir, 'longtext', {
            'id': 'longtext', 'name': 'X' * 100, 'version': '1.0.0', 'api': 2, 'entry': 'plugin.py',
            'description': long_desc, 'homepage': {'bad': 'value'}, 'author': ['x'],
        }, BETA)
        with contextlib.redirect_stderr(__import__('io').StringIO()):
            self.plugins.discover(refresh=True)
        item = self._item('longtext')
        self.assertLessEqual(len(item['name']), 80)
        self.assertLessEqual(len(item['summary']), 80)
        self.assertLessEqual(len(item['description']), 300)
        self.assertEqual(item['homepage'], '')
        self.assertEqual(item['author'], '')
        shutil.rmtree(self.pdir / 'longtext')

    def test_config_api_ignores_disabled_plugins_and_auth_atomic(self):
        with self.plugins.request_context('admin', '127.0.0.1'):
            cfg = self.config.load()
            raw = {k: v for k, v in cfg.items() if not k.startswith('_')}
            raw['dev_mode'] = True
            raw['lora_manager'] = False
            body = {'dev_mode': True, 'lora_manager': False, 'disabled_plugins': ['alpha'], 'default_workflow': ''}
            code, payload, _h = self._decode(self.server.api_config({}, body))
            self.assertEqual(code, 200)
        self.assertNotIn('alpha', self.config.load().get('disabled_plugins') or [])
        self.assertEqual(self.config.DEFAULTS['disabled_plugins'], [])
        # ensure_auth generates once and preserves users-only configs
        self.config.update(lambda cfg: cfg.update({'token': '', 'users': [{'name': 'v', 'token': 'tok-user', 'role': 'viewer'}]}))
        tokens = self.server.ensure_auth()
        self.assertEqual(tokens, {'tok-user': 'viewer'})
        self.assertEqual(self.config.load().get('token'), '')
        self.config.update(lambda cfg: cfg.update({'token': '', 'users': []}))
        tokens = self.server.ensure_auth()
        self.assertEqual(list(tokens.values()), ['admin'])
        self.assertTrue(self.config.load().get('token'))



    def test_worker_concurrent_close_and_retiring_identity(self):
        import threading
        from types import SimpleNamespace
        ctx = {c.plugin_id: c for c in self.plugins.discover()}['heavy']
        w = ctx._worker
        child = next(iter(w._children))
        calls = []
        real_close = self.worker._Child.close

        def counting_close(self_child):
            calls.append(1)
            return real_close(self_child)

        with patch.object(self.worker._Child, 'close', counting_close):
            threads = [threading.Thread(target=w.close) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(5)
                self.assertFalse(t.is_alive())
        self.assertEqual(len(calls), 1)
        self.assertIsNotNone(child.proc.poll())
        # retiring-failed retry skips loaded ctx by object identity, but retires detached same-id ctx
        class FakeCtx:
            plugin_id = 'ghost'
            _worker = None
            _package = None
            _retire_callbacks = []
        loaded_ctx, detached = FakeCtx(), FakeCtx()
        self.plugins._retiring_failed.clear()
        self.plugins._retiring_failed.update({loaded_ctx, detached})
        self.plugins._loaded.append(loaded_ctx)
        seen = []
        orig_retire = self.plugins._retire
        def spy_retire(c, *, replaced=False):
            seen.append(c)
            return orig_retire(c, replaced=replaced)
        with patch.object(self.plugins, '_retire', spy_retire):
            self.plugins._retry_retiring_failed()
        self.assertEqual(seen, [detached])
        self.assertIn(loaded_ctx, self.plugins._retiring_failed)
        self.assertNotIn(detached, self.plugins._retiring_failed)
        self.plugins._loaded.remove(loaded_ctx)
        self.plugins._retiring_failed.clear()
        # close_failed trace keeps old tail even when new trace is huge
        old = {'dir': 'x', 'trace': 'OLD-TAIL' * 60, 'error': 'old', 'kind': 'reload_fallback'}
        new = 'NEW' * 1000
        row = self.plugins._set_close_failed('x', new, old)
        self.assertEqual(row['kind'], 'close_failed')
        self.assertIn('停止插件失败', row['error'])
        self.assertLessEqual(len(row['trace']), 800)
        self.assertIn('OLD-TAIL', row['trace'])
        self.assertIn('NEW', row['trace'])


    def test_first_bad_manifest_does_not_crash_discover_or_catalog(self):
        bad = self.pdir / 'aaa_bad'
        bad.mkdir()
        (bad / 'manifest.json').write_text('{broken', encoding='utf-8')
        with contextlib.redirect_stderr(__import__('io').StringIO()):
            found = self.plugins.discover(refresh=True)
            snap = self.plugins.snapshot()
        self.assertTrue(any(c.plugin_id == 'alpha' for c in found))
        item = next(x for x in snap['catalog'] if x['id'] == 'aaa_bad')
        self.assertEqual(item['status'], 'error')
        self.assertEqual(item['error'], 'manifest.json 无法读取')
        # also fresh root where bad manifest is the only directory
        fresh = self.pdir / 'fresh'
        fresh.mkdir()
        broken = fresh / 'aaa_bad'
        broken.mkdir()
        (broken / 'manifest.json').write_text('{broken', encoding='utf-8')
        with patch.object(self.plugins, 'plugins_root', return_value=fresh),                 contextlib.redirect_stderr(__import__('io').StringIO()):
            self.plugins.discover(refresh=True)
            rows = self.plugins.catalog()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['status'], 'error')
            self.assertEqual(rows[0]['id'], 'aaa_bad')
            self.assertNotIn('aaa_bad', {c.plugin_id for c in self.plugins.discover()})
        shutil.rmtree(bad)
        shutil.rmtree(fresh)
        with contextlib.redirect_stderr(__import__('io').StringIO()):
            self.plugins.discover(refresh=True)

    def test_rollback_reload_failure_removes_ctx_and_success_clears_old_errors(self):
        # failure reload after config write error -> retired ctx must not stay loaded
        with patch.object(self.plugins, '_write_disabled', side_effect=OSError('disk')),                 patch.object(self.plugins, '_activate_context', return_value=(None, {
                    'dir': 'alpha', 'error': 'RuntimeError: broken', 'trace': 'trace', 'kind': 'activate'})):
            with self.assertRaises(self.CliError):
                self.plugins.set_enabled('alpha', False)
        self.assertNotIn('alpha', {c.plugin_id for c in self.plugins.discover()})
        item = self._item('alpha')
        self.assertEqual(item['status'], 'error')
        self.assertIn('broken', item['error'])
        self.assertFalse(item['loaded'])
        # reload success clears stale error entries
        with contextlib.redirect_stderr(__import__('io').StringIO()):
            self.plugins.set_enabled('alpha', True)
        self.plugins._errors.append({'dir': 'alpha', 'error': 'stale', 'trace': '', 'kind': 'reload_fallback'})
        with patch.object(self.plugins, '_write_disabled', side_effect=OSError('disk')):
            with self.assertRaises(self.CliError):
                self.plugins.set_enabled('alpha', False)
        item = self._item('alpha')
        self.assertEqual(item['status'], 'loaded')
        self.assertFalse(item['fallback'])
        self.assertEqual(item['error'], '')
        self.assertFalse(any(e.get('dir') == 'alpha' for e in self.plugins._errors))
        self.assertIn('alpha', {c.plugin_id for c in self.plugins.discover()})

if __name__ == '__main__':
    import random
    seed = (os.environ.get('PM_TEST_SHUFFLE') or '').strip()
    if not seed:
        unittest.main()
    else:
        def _flatten(suite):
            out = []
            for item in suite:
                if isinstance(item, unittest.TestSuite):
                    out.extend(_flatten(item))
                else:
                    out.append(item)
            return out
        suite = unittest.TestLoader().loadTestsFromModule(sys.modules[__name__])
        tests = _flatten(suite)
        random.Random(int(seed)).shuffle(tests)
        result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(tests))
        raise SystemExit(0 if result.wasSuccessful() else 1)
