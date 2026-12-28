"""Desktop contracts and opt-in WinExe tests; never open a window or use a live install.

Default: the two static contracts only. Set all three variables
BRIDGE_DESKTOP_{SDK,RUNTIME,TEST_ROOT} to an approved SDK, an isolated
portable runtime tree and a scratch directory. Run with the build Python (-I -B).
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import random
import runpy
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'companions' / 'desktop'
BUILD = runpy.run_path(str(SOURCE / 'build.py'))
EXE = 'Bridge Studio.exe'
INPUT_KEYS = ('BRIDGE_DESKTOP_SDK', 'BRIDGE_DESKTOP_RUNTIME', 'BRIDGE_DESKTOP_TEST_ROOT')


def desktop_inputs():
    """Resolve relative paths before the runner changes the child working directory."""
    if not any(key in os.environ for key in INPUT_KEYS):
        return {}
    missing = [key for key in INPUT_KEYS if not os.environ.get(key, '').strip()]
    if missing:
        raise ValueError('Incomplete Windows desktop test inputs: ' + ', '.join(missing))
    if os.name != 'nt':
        raise ValueError('Full desktop lifecycle tests require Windows')
    paths = {key: Path(os.environ[key]).resolve() for key in INPUT_KEYS}
    for key, path in paths.items():
        if not path.is_dir():
            raise ValueError(key + ' must point to an existing directory')
    runtime = paths['BRIDGE_DESKTOP_RUNTIME']
    if not (runtime / 'python.exe').is_file():
        raise ValueError('BRIDGE_DESKTOP_RUNTIME must contain python.exe')
    if paths['BRIDGE_DESKTOP_TEST_ROOT'].is_relative_to(runtime):
        raise ValueError('BRIDGE_DESKTOP_TEST_ROOT must be outside the copied runtime')
    return {key: str(path) for key, path in paths.items()}


def load_tests(loader, tests, pattern):
    # Exclude opt-in cases at collection time, not by accepting skipped tests.
    if desktop_inputs():
        return tests
    return loader.loadTestsFromTestCase(DesktopContract)


class DesktopContract(unittest.TestCase):
    def test_payload(self):
        self.assertEqual(set(BUILD['PAYLOAD']), {EXE, EXE + '.config', 'desktop/desktop_host.py',
                         'desktop/LICENSE.txt', 'desktop/NOTICE.txt', 'desktop/WebView2Loader.dll',
                         'desktop/Microsoft.Web.WebView2.Core.dll', 'desktop/Microsoft.Web.WebView2.WinForms.dll'})

    def test_window_contract(self):
        src = (SOURCE / 'Desktop.cs').read_text(encoding='utf-8')
        for fragment in ('RegisterWaitForSingleObject', 'wake.Set()', 'TrySuspendAsync()', '.Resume()',
                         '".state", "desktop", "WebView2"', 'service.OwnsPort', 'AreHostObjectsAllowed = false',
                         'IsWebMessageEnabled = false', 'AreDevToolsEnabled = false', 'AutoScaleMode.Dpi'):
            self.assertIn(fragment, src)
        for fragment in ('api/webui/desktop', 'target.IsLoopback', 'target.Port == studioPort',
                         'request.AllowAutoRedirect = false', 'options.ProfileName = "ComfyUI-"',
                         'SameComfyOrigin(e.Uri, target)', 'id != nativeRequest', 'BackToStudio(true)'):
            self.assertIn(fragment, src)
        native = src[src.index('async void OpenNative()'):src.index('async void NewWindow(')]
        self.assertIn('IsWebMessageEnabled = false', native)
        self.assertIn('AreHostObjectsAllowed = false', native)
        self.assertNotIn('WebMessageReceived +=', native)
        self.assertNotIn('Forms.Timer', src)
        self.assertIn('if (!first) return RequestActivation(name, wake)', src)
        self.assertIn('reply.WaitOne(5000) ? 0 : 1', src)
        self.assertIn('if (await main.BringBackAsync()) reply.Set()', src)
        self.assertIn('WindowState == FormWindowState.Minimized || IsIconic(Handle)', src)
        self.assertIn('screen.WorkingArea.IntersectsWith(bounds)', src)
        self.assertIn('IsWindowVisible(Handle)', src)
        self.assertIn('GetWindowRect(Handle', src)
        self.assertIn('IsRestoredOnScreen()', src)
        self.assertNotIn('Application.DoEvents()', src)
        self.assertRegex(src, r'await Task\.Delay\(280, closing\.Token\);\s+return IsRestoredOnScreen\(\);')
        self.assertIn('Guid.NewGuid()', src)
        self.assertIn('PerMonitorV2', (SOURCE / 'app.config').read_text(encoding='utf-8'))


# Exercise the actual LocalService class in a process with no UI or WebView references.
# A private stdin marker lets tests close the simulated form, or exit without Dispose.
HARNESS = '''using System;
using System.Threading;
using BridgeDesktop;
class Session {
    static int Main() {
        SynchronizationContext.SetSynchronizationContext(new SynchronizationContext());
        using (var local = new LocalService()) {
            local.Stopped += delegate { Console.WriteLine("exited"); };
            local.Start(CancellationToken.None).GetAwaiter().GetResult();
            Console.WriteLine(local.OwnsPort ? "ready" : "failed");
            if (Console.ReadLine() == "crash") Environment.Exit(0);
        }
        return 0;
    }
}'''


def reserve():
    s = socket.socket()
    for port in random.sample(range(31000, 49000), 50):
        try:
            s.bind(('127.0.0.1', port))
            return s
        except OSError:
            continue
    s.close()
    raise RuntimeError('No dedicated loopback test port')


class DesktopLifecycle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        inputs = desktop_inputs()
        if not inputs:
            raise ValueError('DesktopLifecycle requires all three BRIDGE_DESKTOP_* inputs')
        sdk, runtime, scratch = (Path(inputs[key]) for key in INPUT_KEYS)
        tmp = tempfile.TemporaryDirectory(dir=scratch, prefix='WinExe 测试 ')
        cls.addClassCleanup(tmp.cleanup)
        work = Path(tmp.name)
        cls.root = work / 'Studio 副本'
        cls.root.mkdir()
        cls.env = {k: v for k, v in os.environ.items() if not k.upper().startswith(
            ('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_', 'COMFY', 'BRIDGE_DESKTOP_'))}
        cls.env.update(HOME=str(work), USERPROFILE=str(work), TEMP=str(work), TMP=str(work))
        cls.build = work / 'desktop-build'
        BUILD['build'](sdk, cls.build)
        shutil.copytree(runtime, cls.root / 'runtime')
        BUILD['install'](cls.build, cls.root)
        # Copy code only; use the real web entry, no upstream plugins or user data.
        for f in [*(ROOT / 'py/agentbridge').rglob('*.py'), ROOT / 'web/server.py',
                  ROOT / 'plugins/web/plugin.py', ROOT / 'plugins/web/manifest.json']:
            dest = cls.root / f.relative_to(ROOT)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, dest)
        (work / 'Session.cs').write_text(HARNESS, encoding='utf-8')
        cls.session = cls.root / 'Session.exe'
        csc = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        subprocess.run([csc, '/nologo', '/platform:x64', '/codepage:65001', '/out:' + str(cls.session),
                        work / 'Session.cs', SOURCE / 'Service.cs'], check=True, cwd=work, env=cls.env)

    def setUp(self):
        with reserve() as s:
            self.configure(s.getsockname()[1])
        self.addCleanup(self.command, '--stop', expected=(0, 3))

    def configure(self, port):
        self.port = port
        cfg = dict(web_port=port, web_host='127.0.0.1', comfy_url='http://127.0.0.1:1',
                   local_auto_login=False, output_dir=str(self.root / 'out'))
        (self.root / 'config.json').write_text(json.dumps(cfg), encoding='utf-8')

    def command(self, *args, expected=(0,), root=None):
        self.assertTrue(args)  # No GUI invocation, including on a failed assertion.
        result = subprocess.run([(root or self.root) / EXE, *args], cwd=self.root.parent, env=self.env,
                                capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        self.assertIn(result.returncode, expected, (args, result.stdout, result.stderr[:100]))
        self.assertEqual(result.stderr, b'')
        return result.stdout.decode('ascii').strip()

    def test_install_contract(self):
        manifest = json.loads((self.build / 'desktop-manifest.json').read_bytes())
        self.assertEqual(set(manifest), set(BUILD['PAYLOAD']))
        for path, digest in manifest.items():
            self.assertEqual(hashlib.sha256((self.root / path).read_bytes()).hexdigest(), digest)
        pe = (self.root / EXE).read_bytes()
        self.assertEqual(struct.unpack_from('<H', pe, struct.unpack_from('<I', pe, 60)[0] + 92)[0], 2)
        with self.assertRaises(FileExistsError):
            BUILD['install'](self.build, self.root)

    def test_commands_and_concurrent_start(self):
        self.assertEqual(self.command('--status', expected=(3,)), 'stopped')
        self.command('--unknown', expected=(2,))
        self.command('--start', '--stop', expected=(2,))
        with ThreadPoolExecutor(max_workers=6) as pool:
            starts = list(pool.map(self.command, ['--start'] * 6))
        self.assertEqual(len(set(starts)), 1)
        self.assertRegex(starts[0], rf'^background pid=\d+ port={self.port}$')
        self.assertEqual(self.command('--status'), starts[0])
        with socket.create_connection(('127.0.0.1', self.port), 3) as client:
            client.sendall(f'GET / HTTP/1.0\r\nHost: 127.0.0.1:{self.port}\r\n\r\n'.encode('ascii'))
            self.assertTrue(client.recv(128).startswith(b'HTTP/'))
        self.assertFalse((self.root / '.state/desktop/WebView2').exists())
        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(sorted(pool.map(self.stop_code, range(3))), [0, 3, 3])
        self.command('--status', expected=(3,))

    def stop_code(self, _):
        return subprocess.run([self.root / EXE, '--stop'], cwd=self.root.parent, env=self.env,
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=30).returncode

    def test_conflict_and_bad_config(self):
        self.configure(65536)
        self.command('--start', expected=(1,))
        with reserve() as other:
            self.configure(other.getsockname()[1])
            other.listen()
            self.command('--start', expected=(4,))
            self.command('--stop', expected=(3,))
            self.assertTrue(other.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN))

    def test_wrong_host_version(self):
        version = self.root / 'py/agentbridge/__init__.py'
        original = version.read_bytes()
        try:
            version.write_bytes(original + b'\n__version__ = "0.12.0"\n')
            self.command('--start', expected=(4,))
            self.command('--status', expected=(3,))
        finally:
            version.write_bytes(original)

    def test_abandoned_client(self):
        import _winapi as win
        identity = self.command('--start')
        sid = subprocess.check_output([str(Path(os.environ['SystemRoot']) / 'System32' / 'whoami.exe'),
                                       '/user', '/fo', 'csv', '/nh']).strip().rsplit(b',', 1)[1].strip(b'"')
        key = hashlib.sha256((str(self.root) + '\\').upper().encode('utf-8') + b'|' + sid).hexdigest().upper()
        pipe = '\\\\.\\pipe\\BridgeStudio-' + key
        win.WaitNamedPipe(pipe, 3000)
        handle = win.CreateFile(pipe, 0xc0000000, 0, 0, 3, 0, 0)
        try:
            win.WriteFile(handle, b'HELLO ' + b'0' * 32)
            self.assertTrue(win.ReadFile(handle, 512)[0].startswith(b'STUDIO '))
            # A stale challenge must not stop even a background-owned service.
            win.WriteFile(handle, b'STOP ' + b'1' * 32)
        finally:
            win.CloseHandle(handle)
        self.assertEqual(self.command('--status'), identity)
        win.WaitNamedPipe(pipe, 3000)
        win.CloseHandle(win.CreateFile(pipe, 0xc0000000, 0, 0, 3, 0, 0))
        self.assertEqual(self.command('--status'), identity)

    def test_distinct_copy_without_webview(self):
        other = self.root.parent / 'headless'
        other.mkdir()
        for name in ('runtime', 'py', 'plugins', 'web'):
            shutil.copytree(self.root / name, other / name)
        (other / 'desktop').mkdir()
        for name in (EXE, EXE + '.config', 'desktop/desktop_host.py', 'config.json'):
            shutil.copyfile(self.root / name, other / name)
        self.addCleanup(self.command, '--stop', root=other, expected=(0, 3))
        identity = self.command('--start', root=other)
        self.command('--status', expected=(3,))
        self.command('--start', expected=(4,))
        self.command('--stop', expected=(3,))
        self.assertEqual(self.command('--status', root=other), identity)
        self.command('--stop', root=other)

    def session_line(self, process, timeout):
        import _winapi as win
        import msvcrt
        handle = msvcrt.get_osfhandle(process.stdout.fileno())
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and process.poll() is None:
            if win.PeekNamedPipe(handle, 128)[0].endswith(b'\n'):
                return process.stdout.readline().strip()
            time.sleep(0.05)
        self.fail('Session did not report its lifecycle event in time')

    def session_case(self, attached=False, crash=False, stop=False):
        if attached:
            identity = self.command('--start')
        with subprocess.Popen([self.session], cwd=self.root.parent, env=self.env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as p:
            try:
                self.assertEqual(self.session_line(p, 55), b'ready')
                if attached:
                    self.assertEqual(self.command('--status'), identity)
                    if stop:
                        self.command('--stop')
                        self.assertEqual(self.session_line(p, 55), b'exited')
                else:
                    self.assertRegex(self.command('--status'), rf'^desktop pid=\d+ port={self.port}$')
                    self.command('--start', expected=(4,))
                    self.command('--stop', expected=(4,))
            finally:
                _, errors = p.communicate(b'crash\n' if crash else b'close\n', timeout=15)
            self.assertEqual(p.returncode, 0, errors[:120])
        if attached and not stop:
            self.assertEqual(self.command('--status'), identity)
        else:
            if crash:
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    if self.command('--status', expected=(0, 1, 3, 4)) == 'stopped':
                        break
                    time.sleep(0.1)
            self.command('--status', expected=(3,))

    def test_owned(self):
        self.session_case()

    def test_owner_crash(self):
        self.session_case(crash=True)

    def test_attach_and_close(self):
        self.session_case(attached=True)

    def test_exit_notification(self):
        self.session_case(attached=True, stop=True)


if __name__ == '__main__':
    unittest.main()
