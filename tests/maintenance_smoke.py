"""Windows acceptance on a disposable copy of a verified, unused portable build."""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

EXE = '卸载 Bridge Studio.exe'
MANIFEST = 'MANIFEST.json'


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Maintenance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        meta = json.loads((SOURCE / MANIFEST).read_bytes())
        cls.expected = meta['files']
        assert meta['profile'] == 'portable-win' and EXE in cls.expected
        assert all(not Path(k).anchor and ':' not in k and '\\' not in k
                   and all(part not in ('', '.', '..') for part in k.split('/'))
                   and (SOURCE / k).resolve() == SOURCE / k and (SOURCE / k).is_relative_to(SOURCE)
                   and sha((SOURCE / k).read_bytes()) == v for k, v in cls.expected.items())

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=SCRATCH)
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        self.root = self.work / '工作台 01'
        self.root.mkdir()
        for name in [*self.expected, MANIFEST]:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SOURCE / name, target)
        self.exe = self.root / EXE

    def cli(self, *args, code=0):
        p = subprocess.run([self.exe, *args], cwd=self.work, capture_output=True, timeout=90)
        self.assertEqual(p.returncode, code, p.stderr.decode('utf8', 'replace')[:280])
        return p.stdout.decode('utf8')

    def preview(self, *args, code=0):
        reply = self.cli(*args, '--dry-run', code=code)
        self.assertIn('TICKET=', reply)
        return reply.split('TICKET=')[1].strip()

    def verify(self):
        for name, digest in self.expected.items():
            self.assertEqual(sha((self.root / name).read_bytes()), digest, name)

    def test_user_files_restore_and_replay(self):
        keep = ['config.json', '.state/index.sqlite3', '.state/desktop/WebView2/profile',
                'libraries/示例.jpg', 'pools/registry.json', 'workflows/one.json',
                'plugins/gallery/personal.data', 'plugins/custom/plugin.py',
                'plugins/gallery/PLUGIN_PACKAGE.json', 'runtime/packages/my-file.txt']
        copies = {}
        for key in keep:
            path = self.root / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(os.urandom(37))
            copies[path] = (path.read_bytes(), path.stat().st_ino)
        self.cli('--apply', code=2)
        token = self.preview()
        self.cli('--restore', '--apply', token, code=1)
        self.assertFalse(any(self.root.glob('.bridge-undo-*')))
        self.cli('--apply', token)
        self.assertFalse(any((self.root / f).exists() for f in self.expected if f != EXE))
        self.assertTrue((self.root / MANIFEST).is_file())
        self.assertIn('COUNT=0', self.cli('--dry-run'))
        self.cli('--apply', token, code=1)
        for path, identity in copies.items():
            self.assertEqual((path.read_bytes(), path.stat().st_ino), identity)
        restore = self.preview('--restore')
        self.cli('--restore', '--apply', restore)
        self.verify()
        # The same transaction cannot be reused after returning to the same state.
        second = self.preview()
        self.cli('--apply', second)
        self.cli('--restore', '--apply', restore, code=1)
        self.cli('--restore', '--apply', self.preview('--restore'))
        self.cli('--apply', second, code=1)
        self.verify()
        for path, identity in copies.items():
            self.assertEqual((path.read_bytes(), path.stat().st_ino), identity)

    def test_changed_file_and_changed_plan(self):
        token = self.preview()
        modified = self.root / 'plugins/gallery/plugin.py'
        modified.write_bytes(b'# locally edited')
        self.cli('--apply', token, code=1)
        self.assertFalse(any(self.root.glob('.bridge-undo-*')))
        self.cli('--apply', self.preview(code=5), code=5)
        self.assertEqual(modified.read_bytes(), b'# locally edited')
        self.assertFalse((self.root / 'Bridge Studio.exe').exists())
        self.cli('--restore', '--apply', self.preview('--restore', code=5), code=5)
        self.assertEqual(modified.read_bytes(), b'# locally edited')

    def test_manifest_lock_and_hardlink(self):
        manifest = self.root / MANIFEST
        original = manifest.read_bytes()
        manifest.write_bytes(original + b' ')
        self.cli('--dry-run', code=1)
        manifest.write_bytes(original)
        with (self.root / 'web/server.py').open('rb'):
            self.cli('--dry-run', code=1)
        os.link(self.root / 'README.md', self.work / 'hardlink')
        self.cli('--dry-run', code=1)
        self.assertFalse(any(self.root.glob('.bridge-undo-*')))
        self.verify()

    def test_junction(self):
        # The junction points only at a new fixture in this private scratch directory.
        web = self.root / 'web'
        other = self.work / 'test-web'
        web.rename(other)
        subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', 'web', r'..\test-web'], check=True,
                       cwd=self.root, capture_output=True)
        self.cli('--dry-run', code=1)
        self.assertFalse(any(self.root.glob('.bridge-undo-*')))
        self.assertTrue((other / 'server.py').is_file())

    def test_startup_mutex(self):
        sid = subprocess.check_output([str(Path(os.environ['SystemRoot']) / 'System32' / 'whoami.exe'),
                                       '/user', '/fo', 'csv', '/nh']).strip().rsplit(b',', 1)[1].strip(b'"')
        instance = 'BridgeStudio-' + sha((str(self.root) + chr(92)).upper().encode() + b"|" + sid).upper()
        api = ctypes.WinDLL('kernel32', use_last_error=True)
        api.CreateMutexW.restype = ctypes.c_void_p
        handle = api.CreateMutexW(None, True, 'Global' + chr(92) + instance + '-startup')
        self.assertTrue(handle)
        try:
            self.cli('--dry-run', code=1)
            self.assertFalse(any(self.root.glob('.bridge-undo-*')))
        finally:
            api.ReleaseMutex(ctypes.c_void_p(handle))
            api.CloseHandle(ctypes.c_void_p(handle))

    def test_tampered_backup_and_foreign_plan(self):
        other = self.work / 'other-copy'
        shutil.copytree(self.root, other)
        token = self.preview()
        wrong = subprocess.run([other / EXE, '--apply', token], cwd=self.work, capture_output=True, timeout=60)
        self.assertEqual(wrong.returncode, 1)
        self.assertFalse(any(other.glob('.bridge-undo-*')))
        self.cli('--apply', token)
        backup = next(self.root.glob('.bridge-undo-*'))
        slot = next(backup.glob('*.bin'))
        slot.write_bytes(b'unexpected')
        self.cli('--restore', '--dry-run', code=1)
        self.assertFalse((self.root / 'Bridge Studio.exe').exists())
        self.assertEqual(slot.read_bytes(), b'unexpected')

    def test_live_background_service(self):
        import socket
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        self.assertNotIn(port, (8188, 8196))
        (self.root / 'config.json').write_text(json.dumps({
            'web_host': '127.0.0.1', 'web_port': port, 'comfy_url': 'http://127.0.0.1:1',
            'local_auto_login': False,
        }), encoding='utf8')
        app = self.root / 'Bridge Studio.exe'
        def command(option):
            return subprocess.run([app, option], cwd=self.work, capture_output=True,
                                  stdin=subprocess.DEVNULL, timeout=65).returncode
        self.assertEqual(command('--start'), 0)
        try:
            self.cli('--dry-run', code=1)
            self.assertEqual(command('--status'), 0)
            self.assertFalse(any(self.root.glob('.bridge-undo-*')))
        finally:
            self.assertEqual(command('--stop'), 0)

    def test_interrupted_commit_and_conflict(self):
        token = self.preview()
        sentinel = self.root / 'user.txt'
        sentinel.write_bytes(b'keep')
        # Interrupt exclusively the child launched here, not any Studio process.
        with subprocess.Popen([self.exe, '--apply', token], cwd=self.work,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
            deadline = time.monotonic() + 30
            while (self.root / 'Bridge Studio.exe').exists() and time.monotonic() < deadline and proc.poll() is None:
                time.sleep(0.002)
            if proc.poll() is None:
                proc.terminate()
            self.assertNotEqual(proc.wait(timeout=10), 0)
        self.assertFalse((self.root / 'Bridge Studio.exe').exists())
        self.cli('--apply', self.preview())
        conflict = self.root / 'README.md'
        conflict.write_bytes(b'new content')
        self.cli('--restore', '--dry-run', code=1)
        self.assertEqual(conflict.read_bytes(), b'new content')
        conflict.rename(self.work / 'retained.txt')
        self.cli('--restore', '--apply', self.preview('--restore'))
        self.assertEqual(sentinel.read_bytes(), b'keep')
        self.verify()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('portable', type=Path)
    parser.add_argument('scratch', type=Path)
    args = parser.parse_args()
    SOURCE = args.portable.resolve(strict=True)
    SCRATCH = args.scratch.resolve(strict=True)
    if os.name != 'nt' or SCRATCH.is_relative_to(SOURCE) or not __debug__:
        parser.error('Use Windows, an independent scratch directory and normal assertions')
    unittest.main(argv=['maintenance_smoke'], verbosity=2)
