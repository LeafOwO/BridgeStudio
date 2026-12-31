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
        stack = contextlib.ExitStack()
        cls.addClassCleanup(stack.close)
        stack.enter_context(patch.object(sys, 'path', [str(ROOT / 'tools'), *sys.path]))
        import source_release
        work = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='pm-app-')))
        cls.app = work / 'app'
        for rel, content in source_release.collect().items():
            target = cls.app / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        stack.enter_context(patch.dict(os.environ))
        for key in list(os.environ):
            if key.startswith(('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_', 'COMFY', 'PYTHON')):
                del os.environ[key]
        home = work / 'home'
        home.mkdir()
        os.environ.update(AGENT_BRIDGE_ROOT=str(cls.app), AGENT_BRIDGE_HOME=str(home))
        sys.path[:0] = [str(cls.app / 'py'), str(cls.app / 'web')]
        stack.enter_context(patch.dict(sys.modules))
        for name in list(sys.modules):
            if name in ('agentbridge', 'server', 'upgrade') or name.startswith(('agentbridge.', 'agentbridge_plugin_', '_ab_candidate_')):
                del sys.modules[name]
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
        self.stack.enter_context(patch.object(self.plugins, '_capability_index', (None, {})))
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
        self.assertEqual(snap['plugins'], self.plugins.summary())
        self.assertEqual(snap['catalog'], self.plugins.catalog())
        self.assertEqual(snap['panels'], self.plugins.panels())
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
        self.assertEqual(self.plugins._safe_homepage('http://' + 'u:p@example.com/'), '')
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

    def test_live_dependencies_follow_exact_provider_and_activation(self):
        host = self.plugins
        manifest = dict(id='beta', name='Beta', version='2.1.0', api=2, entry='plugin.py', uses=[
            dict(provider='alpha', capability='alpha.echo', operation='回显'),
            dict(provider='alpha', operation='访问面板'),
            dict(provider='missing', capability='alpha.echo', operation='指定其他来源'),
            dict(provider='alpha', capability='alpha.no_such_cap', operation='尚未支持'),
        ])
        _write_plugin(self.pdir, 'beta', manifest, BETA.replace('beta.value', 'alpha.echo'))
        self.assertTrue(host.reload_plugin('beta')['loaded'])
        # No disk manifest reads for loaded rows, including while checking the reverse map.
        with patch.object(host, '_manifest_info', side_effect=AssertionError('redundant disk read')):
            snap = {x['id']: x for x in host.snapshot()['catalog']}
        expected = [dict(plugin='beta', name='Beta', operation='回显', capability='alpha.echo'),
                    dict(plugin='beta', name='Beta', operation='访问面板', capability='')]
        self.assertEqual(snap['alpha']['impacts'], expected)
        self.assertEqual([d['available'] for d in snap['beta']['dependencies']], [True, True, False, False])
        self.assertEqual(snap['heavy']['dependencies'], [])
        self.assertEqual([r['plugin'] for r in host.capability_providers('alpha.echo')], ['alpha', 'beta'])
        with self.assertRaises(self.CliError) as ex:
            host.call_capability('alpha.echo')
        self.assertEqual(ex.exception.code, 'capability_ambiguous')
        self.assertEqual(host.call_capability('alpha.echo', plugin='beta')['result'], 42)
        host.set_enabled('alpha', False)
        self.assertFalse(any(d['available'] for d in self._item('beta')['dependencies']))
        self.assertEqual(self._item('alpha')['impacts'], [])
        self.assertEqual(host.call_capability('alpha.echo')['plugin'], 'beta')
        with self.assertRaises(self.CliError) as ex:
            host.call_capability('alpha.echo', plugin='alpha')
        self.assertEqual(ex.exception.code, 'capability_not_found')
        host.set_enabled('alpha', True)
        self.assertEqual(self._item('alpha')['impacts'], expected)
        # A broken candidate must not leak either its manifest or its new capability.
        _write_plugin(self.pdir, 'beta', dict(manifest, uses=[]), BETA + '    raise RuntimeError("test")\n')
        self.assertTrue(host.reload_plugin('beta')['fallback'])
        self.assertEqual(self._item('alpha')['impacts'], expected)
        self.assertEqual(host.capability_providers('beta.value'), [])
        self.assertEqual(host.call_capability('alpha.echo', plugin='beta')['result'], 42)
        host.set_enabled('beta', False)
        self.assertEqual(self._item('alpha')['impacts'], [])

    def test_reload_retires_only_the_replaced_or_failed_generation(self):
        from agentbridge import tasks

        host = self.plugins
        manifest = dict(id='beta', name='Beta', version='2.1.0', api=2, entry='plugin.py',
                        settings=[dict(id='key', type='string', label='Key')])
        code = """
def setup(ctx):
    state = {"events": [], "task": ctx.run_task("wait", lambda h: h.wait(10))["id"]}
    ctx.provide_service("beta.svc", state)
    ctx.on("beta:changed", state["events"].append)
    ctx.settings.on_change(lambda values: ctx.emit("beta:changed", values))
    ctx.register_retire(lambda: state.update(retired=True))
"""
        _write_plugin(self.pdir, 'beta', manifest, code)
        self.assertFalse(host.reload_plugin('beta').get('fallback'))
        beta = next(c for c in host.discover() if c.plugin_id == 'beta')
        old = beta.consume_service('beta.svc')
        try:
            _write_plugin(self.pdir, 'beta', manifest, code + '    raise RuntimeError("failed setup")\n')
            self.assertTrue(host.reload_plugin('beta')['fallback'])
            self.assertIs(beta.consume_service('beta.svc', provider_plugin='beta'), old)
            beta.settings.set({'key': 'first'})
            self.assertEqual(old['events'], [{'key': 'first'}])
            active = tasks.list_tasks(plugin='beta', include_done=False)
            self.assertEqual([t['id'] for t in active if not t['cancel_requested']], [old['task']])

            _write_plugin(self.pdir, 'beta', manifest, code + '    ctx.provide_service("beta.extra", True)\n')
            _write_plugin(self.pdir, 'later', dict(manifest, id='later'), """
def setup(ctx):
    service = ctx.consume_service("beta.svc")
    services = ctx.list_services()
    ctx.register_route("GET", "/api/later/current", lambda: (service, services))
""")
            new = next(c for c in host.discover(refresh=True) if c.plugin_id == 'beta')
            state = new.consume_service('beta.svc')
            route = next(fn for _, path, fn in host.all_routes() if path == '/api/later/current')
            selected, services = host.call_route(route, {})
            self.assertIs(selected, state)
            self.assertEqual(services, new.list_services())
            self.assertTrue(old['retired'])
            self.assertEqual(tasks.wait(old['task'], 2)['status'], 'cancelled')
            self.assertFalse(tasks.get(state['task'])['cancel_requested'])
            new.settings.set({'key': 'second'})
            self.assertEqual(state['events'], [{'key': 'second'}])
            self.assertEqual(old['events'], [{'key': 'first'}])
        finally:
            host.set_enabled('beta', False)
        self.assertEqual(tasks.wait(state['task'], 2)['status'], 'cancelled')
        self.assertEqual(new.emit('beta:changed'), 0)
        with self.assertRaises(KeyError):
            new.consume_service('beta.svc', provider_plugin='beta')
        tasks.clear_plugin('beta')

    def test_dependency_hints_are_bounded_and_never_block_activation(self):
        manifest = dict(id='beta', name='Beta', version='2.1.0', api=2, entry='plugin.py')
        use = dict(provider='alpha', operation='  读取\n画风  ', capability='alpha.echo')
        bad = [None, False, {}, dict(use, provider=[]), dict(use, provider='beta'),
               dict(use, operation=12), dict(use, operation=' '), dict(use, capability=None),
               dict(use, capability=''), dict(use, capability='alpha.*'), dict(use, provider='a/../b'),
               dict(use, capability='alpha.'+'z'*128), dict(use, operation='\ud800')]
        for uses in (None, {}, 'wrong', bad):
            (self.pdir / 'beta' / 'manifest.json').write_text(json.dumps(dict(manifest, uses=uses)), encoding='utf-8')
            self.assertFalse(self.plugins.reload_plugin('beta').get('fallback'))
            self.assertEqual(self._item('beta')['dependencies'], [])
        uses = [use, use, dict(use, operation='查看 ' + str(self.home) + ' ' + 'x'*120)]
        uses.extend(dict(use, operation=f'操作{i}') for i in range(80))
        _write_plugin(self.pdir, 'beta', dict(manifest, uses=uses), BETA)
        self.assertFalse(self.plugins.reload_plugin('beta').get('fallback'))
        rows = self._item('beta')['dependencies']
        self.assertEqual(len(rows), 63)
        self.assertEqual(rows[0]['operation'], '读取 画风')
        self.assertLessEqual(len(rows[1]['operation']), 80)
        self.assertNotIn(str(self.home), rows[1]['operation'])

    def test_capability_index_tracks_replacement_and_late_registration(self):
        host = self.plugins
        beta = next(c for c in host.discover() if c.plugin_id == 'beta')
        beta.register_capability('beta.late', lambda p: 'only this generation', admin_only=True)
        self.assertEqual(host.call_capability('beta.late')['result'], 'only this generation')
        with host.request_context('viewer', '127.0.0.1'), self.assertRaises(self.CliError) as ex:
            host.call_capability('beta.late')
        self.assertEqual(ex.exception.code, 'forbidden')
        with patch.object(host, '_loaded', [beta]):
            self.assertFalse(host.capability_providers('alpha.echo'))
            self.assertTrue(host.capability_providers('beta.late'))
        with patch.object(beta, '_capabilities', None):
            # A keyed lookup should not enumerate context capability arrays.
            self.assertEqual(host.call_capability('alpha.echo', {'value': 7})['result'], {'value': 7})
            self.assertTrue(host.capability_providers('beta.late'))
        host.discover(refresh=True)
        self.assertEqual(host.capability_providers('beta.late'), [])
        self.assertEqual(host.call_capability('beta.value')['result'], 42)
        host.uninstall('beta')
        self.assertEqual(host.capability_providers('beta.value'), [])

    def test_capability_signature_cache_tracks_handler_identity(self):
        host = self.plugins
        beta = next(c for c in host.discover() if c.plugin_id == 'beta')
        cap = next(c for c in beta._capabilities if c['name'] == 'beta.value')
        with patch.object(host, '_arity', wraps=host._arity) as inspect_arity:
            for _ in range(3):
                self.assertEqual(host.call_capability('beta.value')['result'], 42)
            self.assertEqual(inspect_arity.call_count, 1)
            with patch.dict(cap, handler=lambda: 'zero args'):
                self.assertEqual(host.call_capability('beta.value')['result'], 'zero args')
                self.assertEqual(inspect_arity.call_count, 2)
            self.assertEqual(host.call_capability('beta.value')['result'], 42)
            self.assertEqual(inspect_arity.call_count, 3)
        self.assertNotIn('handler', host.capability_providers('beta.value')[0])
        self.assertFalse(any('arity' in key for key in cap))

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
        retry = self.plugins.set_enabled('alpha', True)
        self.assertEqual(retry, {'id': 'alpha', 'enabled': True, 'loaded': True, 'fallback': True})
        self.assertIs(next(c for c in self.plugins.discover() if c.plugin_id == 'alpha'), old_alpha)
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

    def test_documented_api2_and_bundled_api1_examples(self):
        guide = (self.app / 'docs/plugin-dev.md').read_text(encoding='utf-8')

        def example(filename, language):
            section = guide.split(f'`plugins/textsize/{filename}`', 1)[1]
            return section.split(f'```{language}\n', 1)[1].split('\n```', 1)[0]

        _write_plugin(self.pdir, 'textsize', json.loads(example('manifest.json', 'json')),
                      example('plugin.py', 'python'))
        shutil.copytree(self.app / 'plugins/hello', self.pdir / 'hello')
        paths = {'hello': '/api/hello', 'textsize': '/api/textsize/status'}

        def check_examples():
            contexts = {c.plugin_id: c for c in self.plugins.discover()}
            self.assertEqual(contexts['hello'].manifest['api'], 1)
            self.assertEqual(contexts['textsize'].manifest['api'], 2)
            self.assertFalse(contexts['textsize']._statics)
            self.assertFalse(contexts['textsize']._panels)
            routes = {}
            for pid, path in paths.items():
                self.assertEqual(self.plugins.route_owner('GET', path), pid)
                handlers = [fn for c in self.plugins.discover() for m, p, fn in c._routes
                            if (m, p) == ('GET', path)]
                self.assertEqual(len(handlers), 1)
                routes[pid] = self.plugins.call_route(handlers[0], {})
            self.assertEqual(routes['hello']['plugin'], 'hello')
            self.assertEqual(routes['textsize'], {'online': True})
            providers = self.plugins.capability_providers('textsize.count')
            self.assertEqual([p['plugin'] for p in providers], ['textsize'])
            res = self.plugins.call_capability('textsize.count', {'text': ' 雨夜 '}, plugin='textsize')
            self.assertEqual(res['result'], {'chars': 2})
            return contexts

        for pid in paths:
            self.assertTrue(self.plugins.set_enabled(pid, True)['loaded'])
        before = check_examples()
        with self.assertRaises(self.CliError) as err:
            self.plugins.call_capability('textsize.count', {'text': ' '}, plugin='textsize')
        self.assertEqual(err.exception.code, 'bad_param')
        for pid in paths:
            res = self.plugins.reload_plugin(pid)
            self.assertTrue(res['loaded'])
            self.assertFalse(res.get('fallback'))
        after = check_examples()
        for pid, path in paths.items():
            self.assertIsNot(before[pid], after[pid])
            self.plugins.set_enabled(pid, False)
            self.assertIsNone(self.plugins.route_owner('GET', path))
        self.assertEqual(self.plugins.capability_providers('textsize.count'), [])
        with self.assertRaises(self.CliError) as err:
            self.plugins.call_capability('textsize.count', {'text': '雨夜'}, plugin='textsize')
        self.assertEqual(err.exception.code, 'capability_not_found')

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


    def test_incomplete_scan_keeps_existing_instances_and_diagnostics(self):
        host = self.plugins
        before = host.discover()
        host._errors.append(host._set_close_failed('heavy', 'busy'))
        real_open = open

        def busy(path, *args, **kwargs):
            if path == self.pdir / 'beta' / 'manifest.json':
                raise PermissionError('occupied')
            return real_open(path, *args, **kwargs)

        with patch('builtins.open', busy), patch.object(host, '_activate_context', wraps=host._activate_context) as activate:
            self.assertIs(host.discover(refresh=True), before)
            activate.assert_not_called()
        with patch.object(os, 'scandir', side_effect=OSError('busy')):
            self.assertIs(host.discover(refresh=True), before)
            self.assertEqual({e['kind'] for e in host.snapshot()['errors']}, {'close_failed', 'scan_failed'})
        self.assertEqual(host.call_capability('alpha.echo', {'value': 9})['result'], {'value': 9})
        host.discover(refresh=True)
        self.assertEqual([e['kind'] for e in host.errors()], ['close_failed'])

    def test_partial_first_scan_cannot_publish_a_single_plugin(self):
        host = self.plugins
        for ctx in host.discover():
            host._retire(ctx)
        host._loaded = None
        lstat = os.lstat

        def deny_manifest(path, *args, **kwargs):
            if path == self.pdir / 'alpha' / 'manifest.json':
                raise PermissionError()
            return lstat(path, *args, **kwargs)

        with patch.object(os, 'lstat', deny_manifest):
            self.assertEqual(host.discover(), [])
            for action, args in ((host.set_enabled, (False,)), (host.set_enabled, (True,)),
                                 (host.reload_plugin, ()), (host.uninstall, ())):
                with self.subTest(action=action, args=args), self.assertRaisesRegex(self.CliError, '首次扫描'):
                    action('beta', *args)
            self.assertNotIn('beta', host._disabled_ids())
            self.assertTrue((self.pdir / 'beta').is_dir())
            self.assertIsNone(host._loaded)
        self.assertEqual(host.route_owner('GET', '/api/alpha/ping'), 'alpha')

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
        self.assertFalse(self.plugins.capability_providers('alpha.echo'))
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
        self.assertEqual(self.plugins.call_capability('alpha.echo', {'value': 8})['result'], {'value': 8})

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
