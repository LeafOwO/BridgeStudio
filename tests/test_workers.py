"""独立运行：python -X utf8 -I -B tests/test_workers.py。只用临时安装和合成数据。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
AUDIT = ROOT / 'tasks' / 'audit-v090'


def setUpModule():
    global plugins, CliError, config
    AUDIT.mkdir(parents=True, exist_ok=True)
    workspace = tempfile.TemporaryDirectory(prefix='ab-workers-', dir=AUDIT)
    unittest.addModuleCleanup(workspace.cleanup)
    env = patch.dict(os.environ)
    env.start()
    unittest.addModuleCleanup(env.stop)
    for key in list(os.environ):
        if key.upper().startswith(('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_')):
            del os.environ[key]
    tmp = workspace.name
    os.environ.update(AGENT_BRIDGE_ROOT=tmp, AGENT_BRIDGE_HOME=tmp, TMP=tmp, TEMP=tmp, TMPDIR=tmp)
    sys.path.insert(0, str(ROOT / 'py'))
    unittest.addModuleCleanup(sys.path.remove, str(ROOT / 'py'))
    from agentbridge import config, plugins
    from agentbridge.output import CliError
    if config.ROOT != Path(tmp):
        raise RuntimeError('请按文件头命令在独立解释器运行')
    (Path(tmp) / 'config.json').write_text('{}', encoding='utf-8')


LOCAL = '''
import os
def setup(ctx):
    ctx.register_capability('local.pid', lambda p: os.getpid())
    ctx.register_route('GET', '/api/local', lambda: 'original')
'''

PROCESS = '''
import os, time
from agentbridge.output import CliError
print('setup log', flush=True)
os.write(1, b'not a frame')
def setup(ctx):
    def run(p):
        mode = p.get('mode')
        if mode == 'crash':
            os._exit(37)
        if mode == 'hang':
            time.sleep(60)
        if mode == 'bad':
            raise CliError('bad_param', '业务参数不合法')
        if mode == 'fail':
            raise RuntimeError('private details')
        if mode == 'big':
            return 'x' * (1024 * 1024)
        if mode == 'wait':
            (ctx.root / p['slot']).write_text(str(os.getpid()))
            while not (ctx.root / 'release').exists():
                time.sleep(.01)
        return {'pid': os.getpid(), 'role': ctx.current_role(), 'remote': ctx.current_remote(),
                'write': ctx.can_write(), 'path': '/private', 'value': p.get('value')}
    ctx.register_capability('test.run', run, path_keys=('src',))
    ctx.register_capability('test.admin', run, admin_only=True)
    ctx.register_capability('test.local', run, scope='local')
    ctx.register_capability('test.project', run, public=lambda result: {'only': result['value']})
    async def route(q, b):
        return [q, b, ctx.current_role(), ctx.current_remote()]
    ctx.register_route('POST', '/api/' + ctx.plugin_id, route)
'''


class WorkerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='case-', dir=config.ROOT)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name) / 'plugins'
        self.base.mkdir()
        root = patch.object(plugins, 'plugins_root', return_value=self.base)
        root.start()
        self.addCleanup(root.stop)
        self.addCleanup(self.unload)
        self.install('local', LOCAL, execution=None, api=1)

    def unload(self):
        with patch.object(plugins, 'plugins_root', return_value=self.base / '_absent'):
            plugins.discover(refresh=True)

    def install(self, name, code=PROCESS, *, execution='process', api=2, **options):
        d = self.base / name
        d.mkdir()
        manifest = dict(id=name, api=api)
        if execution is not None:
            manifest.update(execution=execution, worker=options)
        (d / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        if code is not None:
            (d / 'plugin.py').write_text(code, encoding='utf-8')
        return d

    def load(self, *failed):
        with contextlib.redirect_stderr(io.StringIO()):
            contexts = plugins.discover(refresh=True)
        self.assertCountEqual([e['dir'] for e in plugins.errors()], failed, plugins.errors())
        self.local_ok()
        return {c.plugin_id: c for c in contexts}

    def local_ok(self):
        self.assertEqual(plugins.call_capability('local.pid', plugin='local')['result'], os.getpid())
        own = [fn for m, p, fn in plugins.all_routes() if (m, p) == ('GET', '/api/local')]
        self.assertEqual(len(own), 1)
        self.assertEqual(plugins.call_route(own[0], {}), 'original')

    def call(self, mode='', provider='heavy', **kw):
        return plugins.call_capability('test.run', {'mode': mode, **kw}, plugin=provider)['result']

    @contextlib.contextmanager
    def error(self, code):
        with self.assertRaises(CliError) as caught:
            yield
        self.assertEqual(caught.exception.code, code, str(caught.exception))

    def test_ordinary_missing_and_removed(self):
        self.assertIsNone(self.load()['local']._worker)
        self.install('missing', None, execution=None)
        self.install('optional', "def setup(c): c.register_capability('demo.optional', lambda: 42)", execution=None)
        self.load('missing')
        self.assertEqual(plugins.call_capability('demo.optional', plugin='optional')['result'], 42)
        (self.base / 'optional').rename(self.base / '_removed')
        self.load('missing')
        with self.error('capability_not_found'):
            plugins.call_capability('demo.optional', plugin='optional')

    def test_failed_refresh_preserves_live_package_until_removed(self):
        from importlib import import_module
        from threading import Event

        d = self.install('aold', '''
from . import shared
def setup(ctx):
    def lazy(payload):
        from .late import VALUE
        return [VALUE, shared.state]
    ctx.register_capability('demo.lazy', lazy)
''', execution=None)
        (d / 'shared.py').write_text("state = ['old']")
        (d / 'late.py').write_text('VALUE = 42')
        old = self.load()['aold']
        public = 'agentbridge_plugin_aold'
        module = import_module(public)
        shared = import_module(public + '.shared')
        (d / 'broken.py').write_text('VALUE = 0')
        (d / 'plugin.py').write_text('''
from . import shared, broken
def setup(ctx):
    shared.state.append('polluted')
    ctx.register_capability('demo.leak', lambda: broken.VALUE)
    raise RuntimeError('new setup failed')
''')
        # aold 已失败，后一个插件仍在 setup。此时旧注册表必须可调用。
        self.install('zgate', '''
from agentbridge import plugins
def setup(ctx):
    entered, resume = plugins._test_gate
    entered.set()
    assert resume.wait(8)
''', execution=None)
        entered, resume = Event(), Event()
        with patch.object(plugins, '_test_gate', (entered, resume), create=True), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.load, 'aold')
            try:
                self.assertTrue(entered.wait(5))
                result = plugins.call_capability('demo.lazy', plugin='aold')['result']
                self.assertEqual(result, [42, ['old']])
                self.assertIs(import_module(public), module)
                self.assertIs(import_module(public + '.shared'), shared)
                self.assertNotIn(public + '.broken', sys.modules)
            finally:
                resume.set()
            self.assertIs(pending.result(timeout=5)['aold'], old)
        self.assertEqual(plugins.capability_providers('demo.leak'), [])
        self.assertEqual(plugins.call_capability('demo.lazy', plugin='aold')['result'], [42, ['old']])
        (self.base / 'zgate').rename(self.base / '_gate')
        d.rename(self.base / '_removed')
        self.assertNotIn('aold', self.load())
        self.assertFalse(any(k == public or k.startswith(public + '.') for k in sys.modules.copy()))
        with self.error('capability_not_found'):
            plugins.call_capability('demo.lazy', plugin='aold')

    def test_successful_refresh_replaces_public_package_and_children(self):
        from importlib import import_module

        d = self.install('swap', '''
from . import helper
def setup(c):
    def lazy():
        from . import late
        return [helper.VALUE, id(late)]
    c.register_capability('demo.swap', lazy)
''', execution=None)
        (d / 'helper.py').write_text('VALUE = 1')
        (d / 'late.py').write_text('VALUE = 2')
        self.load()
        old = import_module('agentbridge_plugin_swap')
        (d / 'helper.py').write_text('VALUE = 200')
        self.load()
        new = import_module('agentbridge_plugin_swap')
        self.assertIsNot(new, old)
        self.assertIs(import_module('agentbridge_plugin_swap.helper'), new.helper)
        self.assertEqual(old.helper.VALUE, 1)
        result = plugins.call_capability('demo.swap', plugin='swap')['result']
        self.assertEqual(result, [200, id(import_module('agentbridge_plugin_swap.late'))])
        self.assertEqual(new.__name__, 'agentbridge_plugin_swap')
        self.unload()
        self.assertFalse(any(k.startswith('_ab_candidate_') and k.split('.')[0].endswith('_swap')
                             for k in sys.modules.copy()))

    def test_ordinary_setup_and_versions(self):
        self.install('bad', "def setup(c):\n    c.register_capability('bad.leak', lambda: 1)\n    raise RuntimeError('boom')", execution=None)
        self.install('exits', 'def setup(c): raise SystemExit(1)', execution=None)
        self.install('future', 'raise AssertionError()', execution=None, api=999)
        self.assertEqual(list(self.load('bad', 'exits', 'future')), ['local'])
        self.assertEqual(plugins.capability_providers('bad.leak'), [])
        self.assertNotIn('agentbridge_plugin_bad', sys.modules)
        self.assertIn('API 版本', next(e['error'] for e in plugins.errors() if e['dir'] == 'future'))

    def test_ordinary_conflicts_cannot_replace_existing_handler(self):
        self.install('aaa', "def setup(c): c.register_route('GET', '/api/local', lambda: 'first')", execution=None)
        self.install('dup', "def setup(c):\n    for i in range(2): c.register_route('GET','/api/dup',lambda: i)", execution=None)
        self.install('also', "def setup(c): c.register_capability('local.pid', lambda: 'also')", execution=None)
        self.load('aaa', 'dup')
        with self.error('capability_ambiguous'):
            plugins.call_capability('local.pid')
        self.assertEqual(plugins.call_capability('local.pid', plugin='also')['result'], 'also')

    def test_manifest_fails_closed(self):
        for name, opts in [('typo', {'execution': 'proces'}), ('old', {'api': 1}),
                           ('nan', {'timeout': float('nan')}), ('bad_limit', {'max_concurrency': True})]:
            self.install(name, "raise AssertionError('unexpected import')", **opts)
        self.install('command', 'def setup(c): c.register_command(lambda *a: None)')
        self.install('nest', 'from agentbridge import plugins\ndef setup(c): plugins.discover()')
        self.load('typo', 'old', 'nan', 'bad_limit', 'command', 'nest')
        self.assertNotIn('unexpected import', str(plugins.errors()))

    def test_private_dependencies_process_identity_and_config(self):
        cfg = self.base.parent / 'special.json'
        cfg.write_text('{"synthetic": 42}', encoding='utf-8')
        config.load(cfg)
        self.addCleanup(config.load, config.CONFIG_PATH)
        before = sys.path.copy()
        for name in ('alpha', 'beta'):
            d = self.install(name, '''
import os, ab_private_name
from .helper import NUMBER
def setup(ctx):
    ctx.store.set('owner', ctx.plugin_id)
    ctx.register_capability('test.run', lambda p: [os.getpid(), ab_private_name.VALUE, NUMBER, ctx.config()['synthetic']])
''')
            (d / 'deps').mkdir()
            (d / 'deps/ab_private_name.py').write_text(f'VALUE = {name!r}')
            (d / 'helper.py').write_text('NUMBER = 17')
        contexts = self.load()
        results = [self.call(provider=name) for name in ('alpha', 'beta')]
        self.assertEqual(len({results[0][0], results[1][0], os.getpid()}), 3)
        for name, result in zip(('alpha', 'beta'), results):
            self.assertNotIn('agentbridge_plugin_' + name, sys.modules)
            self.assertEqual(result[1:], [name, 17, 42])
            self.assertEqual(contexts[name].store.get('owner'), name)
        self.assertNotIn('ab_private_name', sys.modules)
        self.assertEqual(sys.path, before)

    def test_roles_projection_and_routes(self):
        self.install('heavy')
        self.load()
        route = next(fn for m, p, fn in plugins.all_routes() if p == '/api/heavy')
        with plugins.request_context('viewer', '192.0.2.1'):
            for name, payload in [('test.admin', {}), ('test.local', {}), ('test.run', {'src': 'abc'})]:
                with self.error('forbidden'):
                    plugins.call_capability(name, payload, plugin='heavy')
            data = self.call(value='测试')
            self.assertEqual([data['role'], data['remote'], data['write']], ['viewer', '192.0.2.1', False])
            self.assertNotIn('path', data)
            self.assertEqual(plugins.call_route(route, {'q': [1]}, {'b': 2}),
                             [{'q': [1]}, {'b': 2}, 'viewer', '192.0.2.1'])
        self.assertIsNone(self.call()['role'])
        self.assertEqual(plugins.call_capability('test.project', {'value': 'abc'}, plugin='heavy')['result'], {'only': 'abc'})

    def test_crash_timeout_reap_recover_and_disable(self):
        self.install('heavy', timeout=.35, max_failures=2)
        self.install('other')
        worker = self.load()['heavy']._worker
        other = self.call(provider='other')['pid']
        proc = worker.idle[0].proc
        with self.error('worker_crashed'):
            self.call('crash')
        self.assertIsNotNone(proc.poll())
        self.assertNotEqual(self.call()['pid'], proc.pid)
        self.assertEqual(worker.status()['failures'], 0)
        proc = worker.idle[0].proc
        start = time.monotonic()
        with self.error('worker_timeout'):
            self.call('hang')
        self.assertLess(time.monotonic() - start, 5)
        self.assertIsNotNone(proc.poll())
        with self.error('worker_crashed'):
            self.call('crash')
        self.assertTrue(worker.status()['disabled'])
        with self.error('worker_disabled'):
            self.call()
        self.local_ok()
        self.assertEqual(self.call(provider='other')['pid'], other)
        plugins.restart_worker('heavy')
        self.assertEqual(self.call(value=8)['value'], 8)
        self.assertFalse(worker.status()['disabled'])
        self.assertEqual(self.call(provider='other')['pid'], other)

    def test_refresh_with_stuck_startup_and_real_import_exit(self):
        self.load()
        d = self.install('blocked', '''
import time
def setup(ctx):
    (ctx.root / 'entered').touch()
    time.sleep(60)
''', startup_timeout=1.5)
        self.install('aborted', 'import os; os._exit(38)')
        start = time.monotonic()
        with ThreadPoolExecutor(1) as pool, contextlib.redirect_stderr(io.StringIO()):
            refresh = pool.submit(plugins.discover, True)
            self.wait_for(d / 'entered')
            self.local_ok()
            self.assertFalse(refresh.done())
            self.assertEqual([ctx.plugin_id for ctx in refresh.result(timeout=6)], ['local'])
        self.assertLess(time.monotonic() - start, 8)
        errors = {e['dir']: e['error'] for e in plugins.errors()}
        self.assertIn('初始化超时', errors['blocked'])
        self.assertIn('进程退出', errors['aborted'])
        self.local_ok()
        (d / 'plugin.py').write_text(PROCESS, encoding='utf-8')
        self.load('aborted')
        self.assertNotEqual(self.call(provider='blocked')['pid'], os.getpid())

    def wait_for(self, file):
        end = time.monotonic() + 5
        while not file.is_file() and time.monotonic() < end:
            time.sleep(.01)
        self.assertTrue(file.is_file(), file.name)

    def test_parallel_limit_and_backpressure(self):
        d = self.install('heavy', max_concurrency=2, timeout=10)
        worker = self.load()['heavy']._worker
        with ThreadPoolExecutor(2) as pool:
            pending = [pool.submit(self.call, 'wait', slot=slot) for slot in ('a', 'b')]
            try:
                for slot in ('a', 'b'):
                    self.wait_for(d / slot)
                self.assertEqual(worker.status()['active'], 2)
                with self.error('worker_busy'):
                    self.call()
                with self.error('worker_busy'):
                    plugins.restart_worker('heavy')
                self.local_ok()
                self.assertEqual(worker.status()['failures'], 0)
            finally:
                (d / 'release').touch()
            self.assertEqual(len({f.result()['pid'] for f in pending}), 2)
        self.assertEqual(worker.status()['active'], 0)
        self.assertEqual(self.call(value='ok')['value'], 'ok')

    def test_unload_reaps_busy_worker_without_waiting_for_timeout(self):
        d = self.install('heavy', timeout=30)
        worker = self.load()['heavy']._worker
        proc = worker.idle[0].proc
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.call, 'wait', slot='busy')
            try:
                self.wait_for(d / 'busy')
                start = time.monotonic()
                self.unload()
                with self.error('worker_crashed'):
                    pending.result(timeout=3)
                self.assertLess(time.monotonic() - start, 5)
                self.assertIsNotNone(proc.poll())
                self.assertEqual(worker.status()['active'], 0)
            finally:
                (d / 'release').touch()

    def test_protocol_errors_and_refresh_reap(self):
        self.install('heavy', max_failures=2)
        worker = self.load()['heavy']._worker
        for value in (b'bytes', float('inf'), 'a' * 1048576):
            with self.error('bad_param'):
                self.call(value=value)
        with self.error('bad_param'):
            self.call('bad')
        self.assertEqual(worker.status()['failures'], 0)
        for mode in ('fail', 'big'):
            with self.error('worker_failed'):
                self.call(mode)
        self.assertTrue(worker.status()['disabled'])
        current = self.load()['heavy']._worker
        self.assertNotEqual(self.call()['pid'], os.getpid())
        proc = current.idle[0].proc
        self.unload()
        self.assertIsNotNone(proc.poll())
        self.assertTrue(current.status()['disabled'])

    def test_installed_example_and_legacy_hello(self):
        src = ROOT / 'plugins/hello'
        shutil.copytree(src, self.base / 'hello')
        shutil.copytree(src / 'wordstats', self.base / 'wordstats')
        contexts = self.load()
        self.assertIsNone(contexts['hello']._worker)
        self.assertEqual(len(contexts['hello']._commands), 1)
        self.assertEqual(len(contexts['hello']._hooks), 2)
        self.assertNotIn('agentbridge_plugin_wordstats', sys.modules)
        payload = {'text': '海，Blue sky, BLUE  SKY\n海, 灯', 'limit': 1}
        result = plugins.call_capability('wordstats.count', payload, plugin='wordstats')['result']
        self.assertEqual(result, {'total': 5, 'unique': 3, 'top': [{'tag': '海', 'count': 2}]})
        route = next(fn for m, p, fn in plugins.all_routes() if p == '/api/wordstats/count')
        self.assertEqual(plugins.call_route(route, {}, payload), result)
        with self.error('bad_param'):
            plugins.call_route(route, {}, {'text': ''})


if __name__ == '__main__':
    unittest.main(verbosity=2)
