"""Stopped-host integration tests. No discovery, live installation or user HOME."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import plugin_package as pkg
import source_release as release


def write(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
            for p in root.rglob('*')}


def payload(files, pid):
    prefix = f'plugins/{pid}/'
    return {k[len(prefix):]: v for k, v in files.items() if k.startswith(prefix)}


class PluginPackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.version, cls.source = release.checked_source()
        cls.base = ROOT / 'tasks/audit-v090'
        if cls.base.resolve() != cls.base:
            raise RuntimeError('test directory must be local')
        cls.base.mkdir(parents=True, exist_ok=True)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=self.base, prefix='pkg-')
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.host = self.work / '临时 安装'
        self.live = self.host / 'plugins/gallery'
        for name in ('py/agentbridge/__init__.py', 'py/agentbridge/plugins.py'):
            write(self.host, name, self.source[name])
        for name in ('config.json', '.state/plugins/gallery.json', '.state/other.bin',
                     'pools/custom', 'workflows/own.json', 'MANIFEST.json', 'plugins/other/custom.py'):
            write(self.host, name, ('local ' + name).encode())
        self.baseline = snapshot(self.host)
        self.current = payload(self.source, 'gallery')
        self.manifest = json.loads(self.current['manifest.json'])
        self.version_now = self.manifest['version']
        self.new = self.package('current')

    def package(self, label, *, omit=(), **fields):
        # Use reviewed bytes, varying only the release metadata/file set in memory.
        selected = dict(self.source)
        if fields:
            selected['plugins/gallery/manifest.json'] = json.dumps(dict(self.manifest, **fields)).encode()
        for name in omit:
            del selected['plugins/gallery/' + name]
        out = self.work / (label + '.zip')
        with patch.object(release, 'checked_source', return_value=(self.version, selected)):
            pkg.build_plugin('gallery', out)
        return out

    def seed(self, pid='gallery'):
        for name, data in payload(self.source, pid).items():
            write(self.host / 'plugins' / pid, name, data)

    def untouched(self):
        tree = snapshot(self.host)
        self.assertEqual(self.baseline, {k: v for k, v in tree.items()
                         if not k.startswith(('plugins/gallery', 'plugins/.pkg-gallery.', 'plugins/.repair-gallery.'))})

    def reject(self, operation, error=ValueError):
        before = snapshot(self.host)
        with self.assertRaises(error):
            operation()
        self.assertEqual(before, snapshot(self.host))

    def cli(self, *args, code=0):
        env = {k: v for k, v in os.environ.items() if not k.startswith(('AGENT_BRIDGE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_', 'INTAKE_'))}
        env.update(AGENT_BRIDGE_HOME=str(self.work / 'unused'), AGENT_BRIDGE_ROOT=str(self.host),
                   HOME=str(self.work), TMP=str(self.work), TEMP=str(self.work), TMPDIR=str(self.work))
        proc = subprocess.run([sys.executable, '-X', 'utf8', '-I', '-B', str(self.script), *map(str, args)],
                              cwd=self.work, env=env, capture_output=True, timeout=90)
        self.assertEqual(proc.returncode, code, (proc.stdout, proc.stderr))
        self.assertFalse((self.work / 'unused').exists())
        return json.loads(proc.stderr if code else proc.stdout)

    def test_isolated_cli_with_copied_source(self):
        source = self.work / 'src'
        for name, data in self.source.items():
            write(source, name, data)
        self.script = write(source, 'tools/plugin_package.py', Path(pkg.__file__).read_bytes())
        write(source, 'plugins/gallery/ignored.txt', b'local')
        out = self.work / 'cli.zip'
        build = ('build', '--plugin', 'gallery', '--out', out)
        expected = self.cli(*build, '--dry-run')
        self.assertFalse(out.exists())
        self.assertEqual(self.cli(*build)['sha256'], expected['sha256'])
        self.assertEqual(out.read_bytes(), self.new.read_bytes())
        self.assertFalse(self.cli(*build, code=2)['ok'])
        self.assertEqual(out.read_bytes(), self.new.read_bytes())
        target = ('--target', self.host)
        meta = self.cli('verify', '--package', out, *target)
        self.assertEqual(set(meta['files']), set(self.current))
        install = ('install', '--package', out, *target)
        self.assertEqual(self.cli(*install, '--dry-run')['action'], 'install')
        self.assertEqual(self.baseline, snapshot(self.host))
        self.assertEqual(self.cli(*install)['action'], 'install')
        self.assertEqual(self.cli('verify', '--plugin', 'gallery', *target), meta)
        self.assertEqual(self.cli(*install)['action'], 'reinstall')
        self.assertFalse(self.cli('upgrade', '--package', out, *target, code=2)['ok'])
        self.untouched()

    def test_all_project_plugins_and_nested_files(self):
        with patch.object(release, 'checked_source', return_value=(self.version, self.source)):
            for pid in release.PLUGINS:
                with self.subTest(plugin=pid):
                    expected = payload(self.source, pid)
                    self.assertEqual(set(expected), pkg._bundled_files(pid))
                    package = self.work / f'project-{pid}.zip'
                    result = pkg.build_plugin(pid, package)
                    self.assertEqual(result['sha256'], hashlib.sha256(package.read_bytes()).hexdigest())
                    self.seed(pid)
                    self.assertEqual(pkg.install_package(package, self.host)['action'], 'reinstall')
                    meta = pkg.verify_installed(pid, self.host)
                    self.assertEqual(meta['files'], {k: hashlib.sha256(v).hexdigest() for k, v in expected.items()})
                    for name, original in expected.items():
                        self.assertEqual((self.host / 'plugins' / pid / name).read_bytes(), original)
            with self.assertRaises(ValueError):
                pkg.build_plugin('not_a_release_plugin', self.work / 'bad.zip')

    def test_upgrade_dry_run_and_rollback(self):
        self.assertIn('web_api.py', self.current)
        old = self.package('old', version='0.1.0', omit=('web_api.py',))
        self.reject(lambda: pkg.install_package(self.new, self.host, upgrade=True))
        pkg.install_package(old, self.host)
        original = snapshot(self.live)
        before = snapshot(self.host)
        plan = pkg.install_package(self.new, self.host, dry_run=True, upgrade=True)
        self.assertEqual((plan['action'], plan['from_version'], plan['to_version']),
                         ('upgrade', '0.1.0', self.version_now))
        self.assertEqual(before, snapshot(self.host))
        result = pkg.install_package(self.new, self.host, upgrade=True)
        self.assertEqual(snapshot(Path(result['backup']) / 'old'), original)
        self.assertEqual((self.live / 'web_api.py').read_bytes(), self.current['web_api.py'])
        self.reject(lambda: pkg.install_package(old, self.host))
        self.reject(lambda: pkg.rollback_plugin('gallery', self.host, to_version='0.0.1'))
        before = snapshot(self.host)
        self.assertEqual(pkg.rollback_plugin('gallery', self.host, dry_run=True)['to_version'], '0.1.0')
        self.assertEqual(before, snapshot(self.host))
        pkg.rollback_plugin('gallery', self.host)
        self.assertEqual(snapshot(self.live), original)
        pkg.rollback_plugin('gallery', self.host, to_version=self.version_now)
        self.assertEqual(pkg.verify_installed('gallery', self.host)['version'], self.version_now)
        self.untouched()

    def test_reinstall_repairs_only_own_files(self):
        pkg.install_package(self.new, self.host)
        original = snapshot(self.live)
        (self.live / 'web_api.py').unlink()
        write(self.live, 'plugin.py', b'broken')
        self.reject(lambda: pkg.verify_installed('gallery', self.host))
        repair = pkg.install_package(self.new, self.host)
        self.assertTrue(repair['repair'])
        self.assertEqual((Path(repair['backup']) / 'old/plugin.py').read_bytes(), b'broken')
        self.assertEqual(snapshot(self.live), original)
        self.reject(lambda: pkg.rollback_plugin('gallery', self.host))
        self.untouched()

    def test_extra_files_bundled_and_receipted(self):
        self.seed()
        extra = write(self.live, 'local.txt', b'private')
        for dry in (True, False):
            self.reject(lambda: pkg.install_package(self.new, self.host, dry_run=dry))
        extra.unlink()
        bundled = snapshot(self.live)
        pkg.install_package(self.new, self.host)
        extra = write(self.live, 'user/prefs.json', b'private')
        self.reject(lambda: pkg.install_package(self.new, self.host))
        self.reject(lambda: pkg.rollback_plugin('gallery', self.host))
        self.reject(lambda: pkg.verify_installed('gallery', self.host))
        extra.unlink()
        self.reject(lambda: pkg.install_package(self.new, self.host))  # even an empty custom directory
        extra.parent.rmdir()
        pkg.rollback_plugin('gallery', self.host)
        self.assertEqual(bundled, snapshot(self.live))
        self.untouched()

    def test_incompatible_host_api_and_manifest(self):
        pkg.install_package(self.new, self.host)
        version, _ = release.checked_source()
        major, minor, patch = map(int, version.split('.'))
        future = f'{major}.{minor}.{patch + 1}'
        exact = self.package('exact', min_framework_version=version)
        self.assertTrue(pkg.install_package(exact, self.host, dry_run=True)['dry_run'])
        for name, fields in [('api', dict(api=3)), ('min', dict(min_framework_version=future))]:
            path = self.package(name, **fields)
            for dry in (True, False):
                self.reject(lambda: pkg.install_package(path, self.host, dry_run=dry))
        write(self.host, 'py/agentbridge/plugins.py', b'API_VERSION = 0\n')
        self.reject(lambda: pkg.install_package(self.new, self.host))
        write(self.host, 'py/agentbridge/plugins.py', b'API_VERSION = 2\nraise RuntimeError()\n')
        write(self.host, 'py/agentbridge/__init__.py', b'__version__ = "0.8.9"\nAPI_VERSION = 2\n')
        self.reject(lambda: pkg.install_package(self.new, self.host))
        current_init = self.source['py/agentbridge/__init__.py']
        write(self.host, 'py/agentbridge/__init__.py', current_init)
        self.assertTrue(pkg.install_package(self.new, self.host, dry_run=True)['dry_run'])

    def test_corrupt_extra_alias_and_link_members(self):
        pkg.install_package(self.new, self.host)
        with zipfile.ZipFile(self.new) as source:
            original = {k: source.read(k) for k in source.namelist()}
        link = zipfile.ZipInfo('files/link.py')
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for i, name in enumerate(('hash', 'missing', 'extra', 'listed', 'metadata', 'duplicate', 'link',
                                  '../other', 'a/../b', 'a//b', 'c:stream', 'PLUGIN.py', 'NUL.txt', '\\escape')):
            with self.subTest(case=name):
                items = original.copy()
                if name == 'hash':
                    items['files/plugin.py'] += b'\n'
                elif name == 'missing':
                    del items['files/web_api.py']
                elif name in ('extra', 'listed'):
                    items['files/custom.txt'] = b'local'
                    if name == 'listed':
                        receipt = json.loads(items[pkg.RECEIPT])
                        receipt['files']['custom.txt'] = hashlib.sha256(b'local').hexdigest()
                        items[pkg.RECEIPT] = json.dumps(receipt).encode()
                elif name == 'metadata':
                    receipt = json.loads(items[pkg.RECEIPT])
                    receipt['min_host'] = '0.1.0'
                    items[pkg.RECEIPT] = json.dumps(receipt).encode()
                elif name == 'link':
                    items[link] = b'plugin.py'
                elif name != 'duplicate':
                    items['files/' + name] = b'bad'
                path = self.work / f'bad-{i}.zip'
                with zipfile.ZipFile(path, 'x') as archive:
                    for key, data in items.items():
                        archive.writestr(key, data)
                    if name == 'duplicate':
                        with warnings.catch_warnings():
                            warnings.simplefilter('ignore', UserWarning)
                            archive.writestr('files/plugin.py', items['files/plugin.py'])
                self.reject(lambda: pkg.install_package(path, self.host))
        truncated = write(self.work, 'truncated.zip', self.new.read_bytes()[:40])
        self.reject(lambda: pkg.install_package(truncated, self.host), zipfile.BadZipFile)

    def test_backup_corruption_and_rollback_compatibility(self):
        api2 = self.package('v1', version='0.1.0', api=2)
        pkg.install_package(api2, self.host)
        backup = Path(pkg.install_package(self.new, self.host)['backup'])
        write(self.host, 'py/agentbridge/plugins.py', b'API_VERSION = 1\n')
        self.reject(lambda: pkg.rollback_plugin('gallery', self.host))
        write(self.host, 'py/agentbridge/plugins.py', self.source['py/agentbridge/plugins.py'])
        write(backup, 'old/web_api.py', b'broken')
        self.reject(lambda: pkg.rollback_plugin('gallery', self.host, dry_run=True))
        self.reject(lambda: pkg.rollback_plugin('gallery', self.host))
        self.untouched()

    def test_failed_stage_and_directory_switch(self):
        old = self.package('old', version='0.1.0')
        pkg.install_package(old, self.host)
        real_open = Path.open
        written = []

        def fail_write(path, mode='r', *args, **kwargs):
            if mode == 'xb' and 'new' in path.parts:
                if written:
                    raise OSError('simulated disk full')
                written.append(path)
            return real_open(path, mode, *args, **kwargs)

        with patch.object(Path, 'open', fail_write):
            self.reject(lambda: pkg.install_package(self.new, self.host), OSError)
        self.assertEqual(len(written), 1)
        replace = os.replace

        def fail_publish(src, dest):
            if Path(src).name == 'new' and Path(dest) == self.live:
                self.assertFalse(self.live.exists())
                raise PermissionError('simulated locked directory')
            return replace(src, dest)

        with patch.object(os, 'replace', fail_publish):
            self.reject(lambda: pkg.install_package(self.new, self.host), PermissionError)
        pkg.install_package(self.new, self.host)
        with patch.object(os, 'replace', fail_publish):
            self.reject(lambda: pkg.rollback_plugin('gallery', self.host), PermissionError)
        self.assertEqual(pkg.verify_installed('gallery', self.host)['version'], self.version_now)
        self.untouched()

    def test_fresh_host_no_plugins_failed_publish(self):
        self.host = self.work / 'empty'
        for name in ('py/agentbridge/__init__.py', 'py/agentbridge/plugins.py'):
            write(self.host, name, self.source[name])
        pkg.install_package(self.new, self.host, dry_run=True)
        self.assertFalse((self.host / 'plugins').exists())
        with patch.object(os, 'replace', side_effect=PermissionError('locked')):
            self.reject(lambda: pkg.install_package(self.new, self.host), PermissionError)
        self.assertFalse((self.host / 'plugins').exists())


if __name__ == '__main__':
    unittest.main()
