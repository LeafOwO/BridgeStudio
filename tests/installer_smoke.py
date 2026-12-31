"""Exercise compiled setup/removal plans in disposable roots with private shortcuts and HKCU keys."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import uuid
import zipfile


# Invoke the same code as the confirmation buttons. No test switches in shipped binaries.
CALL = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$assembly = [Reflection.Assembly]::Load([IO.File]::ReadAllBytes($env:TEST_BINARY))
$reg = $assembly.GetType('BridgeRemoval.Registration', $true)
$reg.GetField('Key','NonPublic,Static').SetValue($null,$env:TEST_KEY)
$reg.GetField('Shortcut','NonPublic,Static').SetValue($null,$env:TEST_LINK)
$flags = [Reflection.BindingFlags]'NonPublic,Instance'
if ($env:TEST_OP -in 'preview','portable') {
    $type = $assembly.GetType('BridgeRemoval.Removal', $true)
    $argsForEntry = New-Object 'object[]' 2
    $argsForEntry[0] = $env:TEST_BINARY
    $argsForEntry[1] = [string[]]@('--dry-run')
    if ($env:TEST_OP -eq 'portable') { $argsForEntry[1] = [string[]]@('--apply','invalid') }
    exit $type.GetMethod('Installed',[Reflection.BindingFlags]'NonPublic,Static').Invoke($null,$argsForEntry)
} elseif ($env:TEST_OP -ne 'remove') {
    $type = $assembly.GetType('BridgeRemoval.SetupPlan', $true)
    $plan = [Activator]::CreateInstance($type,$true)
    $script:step = 0
    $report = [Action[string]] {
        param($message)
        [Console]::WriteLine($message)
        $script:step++
        if ($script:step -eq 3 -and $env:TEST_OP -eq 'registration') {
            $reg.GetField('Key','NonPublic,Static').SetValue($null,('x' * 300))
        }
        if ($script:step -eq 3 -and $env:TEST_OP -eq 'collision') {
            [IO.File]::WriteAllText((Join-Path $env:TEST_ROOT 'Bridge Studio.exe'), 'user')
        }
    }
    $type.GetMethod('Install',$flags).Invoke($plan,@($env:TEST_ROOT,$report))
} else {
    $type = $assembly.GetType('BridgeRemoval.RemovalPlan', $true)
    $plan = $type.GetConstructors($flags)[0].Invoke(@($env:TEST_BINARY))
    try {
        $type.GetMethod('Scan',$flags).Invoke($plan,@($false,$true))
        $type.GetMethod('Uninstall',$flags).Invoke($plan,@())
    } finally { $plan.Dispose() }
}
"""
REMOVE = '卸载 Bridge Studio.exe'
META = 'MANIFEST.json'


def sha(data):
    return hashlib.sha256(data).hexdigest()


class SetupTests(unittest.TestCase):
    def setUp(self):
        import winreg
        self.reg = winreg
        temp = tempfile.TemporaryDirectory(dir=SCRATCH)
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.root = self.work / '工作台 01'
        self.link = self.work / 'Bridge Studio.lnk'
        self.key = 'Software\\BridgeStudioSmoke-' + uuid.uuid4().hex
        self.addCleanup(self.cleanup_key)

    def cleanup_key(self):
        try:
            self.reg.DeleteKey(self.reg.HKEY_CURRENT_USER, self.key)
        except FileNotFoundError:
            pass

    def start(self, action='install'):
        binary = self.root / REMOVE if action in ('remove', 'preview', 'portable') else SETUP
        env = dict(os.environ, TEST_BINARY=str(binary), TEST_ROOT=str(self.root), TEST_OP=action,
                   TEST_KEY=self.key, TEST_LINK=str(self.link), TMP=str(self.work), TEMP=str(self.work))
        shell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        return subprocess.Popen([shell, '-NoProfile', '-NonInteractive', '-Command', CALL],
                                cwd=self.work, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def apply(self, action='install', error=False):
        with self.start(action) as proc:
            out = proc.communicate(timeout=120)[0].decode('utf8', 'replace')
            self.assertEqual(proc.returncode != 0, error, out[:900])
            if action == 'install' and not error and not self.link.is_file():
                self.fail('Missing Start menu shortcut: ' + out[:900])
            return out

    def seeded(self):
        keep = {}
        for name in ('config.json', '.state/a.db', '.state/desktop/WebView2/profile', 'pools/user.txt',
                     'workflows/个人.json', 'plugins/gallery/notes', 'plugins/user/plugin.py', '素材/图.png'):
            path = self.root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(os.urandom(30))
            keep[path] = path.read_bytes(), path.stat().st_ino
        return keep

    def retained(self, keep):
        for path, before in keep.items():
            self.assertEqual((path.read_bytes(), path.stat().st_ino), before, path.name)

    def installed(self):
        manifest = (self.root / META).read_bytes()
        self.assertEqual(manifest, CURRENT)
        for name, digest in json.loads(manifest)['files'].items():
            self.assertEqual(sha((self.root / name).read_bytes()), digest, name)
        with self.reg.OpenKey(self.reg.HKEY_CURRENT_USER, self.key) as key:
            for field, expected in (('InstallLocation', str(self.root)), ('DisplayName', 'Bridge Studio'),
                                    ('UninstallString', '"' + str(self.root / REMOVE) + '" --installed'),
                                    ('DisplayVersion', json.loads(CURRENT)['version']),
                                    ('ShortcutSHA256', sha(self.link.read_bytes()))):
                self.assertEqual(self.reg.QueryValueEx(key, field)[0], expected)

    def test_install_repair_uninstall_reinstall(self):
        self.apply()
        self.installed()
        keep = self.seeded()
        (self.root / 'py/main.py').unlink()
        self.apply()
        self.installed()
        self.apply('remove')
        self.retained(keep)
        self.assertFalse(self.link.exists())
        with self.assertRaises(FileNotFoundError):
            self.reg.OpenKey(self.reg.HKEY_CURRENT_USER, self.key)
        for name in json.loads(CURRENT)['files']:
            self.assertEqual((self.root / name).exists(), name == REMOVE)
        self.apply()
        self.installed()
        self.retained(keep)

    def test_modified_and_busy(self):
        self.apply()
        keep = self.seeded()
        with (self.root / 'README.md').open('rb'):
            self.apply(error=True)
        self.installed()
        changed = self.root / 'plugins/gallery/plugin.py'
        changed.write_bytes(b'local changes')
        self.apply(error=True)
        self.assertTrue((self.root / 'Bridge Studio.exe').exists())
        self.link.write_bytes(b'changed by user')
        self.apply('remove')
        self.assertEqual(changed.read_bytes(), b'local changes')
        self.assertEqual(self.link.read_bytes(), b'changed by user')
        self.retained(keep)

    def test_installed_preview_and_preflight(self):
        self.apply()
        keep = self.seeded()
        preview = self.apply('preview')
        self.assertIn('COUNT=', preview)
        self.assertNotIn('TICKET=', preview)
        self.assertNotIn('.bridge-undo-', preview)
        self.assertIn('--dry-run', self.apply('portable', error=True))
        with self.link.open('rb'):
            self.apply('remove', error=True)
        self.installed()
        for target in (self.link, self.root / 'web/server.py'):
            target.chmod(0o444)
            try:
                self.apply('remove', error=True)
                self.installed()
            finally:
                target.chmod(0o666)
        self.apply('remove')
        self.retained(keep)
        self.assertFalse(self.link.exists())

    def test_unknown_root_manifest_and_downgrade(self):
        keep = self.seeded()
        self.apply(error=True)
        self.retained(keep)
        self.root = self.work / 'new'
        self.apply()
        manifest = self.root / META
        meta = json.loads(CURRENT)
        meta['files']['config.json'] = sha(b'private')
        config = self.root / 'config.json'
        config.write_bytes(b'private')
        manifest.write_text(json.dumps(meta))
        self.apply(error=True)
        self.assertEqual(config.read_bytes(), b'private')
        meta['version'] = '999.0.0'
        manifest.write_text(json.dumps(meta))
        with self.reg.OpenKey(self.reg.HKEY_CURRENT_USER, self.key, 0, self.reg.KEY_WRITE) as key:
            self.reg.SetValueEx(key, 'ManifestSHA256', 0, self.reg.REG_SZ, sha(manifest.read_bytes()))
        self.apply(error=True)
        self.assertEqual(config.read_bytes(), b'private')

    def test_rollback_on_late_collision(self):
        self.apply('collision', error=True)
        target = self.root / 'Bridge Studio.exe'
        self.assertEqual(target.read_bytes(), b'user')
        self.assertFalse((self.root / META).exists())
        self.assertFalse((self.root / 'py/main.py').exists())
        self.assertFalse(self.link.exists())
        target.unlink()
        self.apply()
        self.installed()

    def test_interrupted_activation(self):
        # A previously validated payload is the only one permitted to resume.
        self.root.mkdir()
        marker = self.root / '.bridge-setup.pending'
        marker.write_bytes(CURRENT[:60])
        self.assertIn('标记损坏', self.apply(error=True))
        self.assertEqual(marker.read_bytes(), CURRENT[:60])
        marker.write_bytes(CURRENT)
        keep = self.seeded()
        self.apply()
        self.installed()
        self.retained(keep)
        self.assertFalse(marker.exists())

    def test_registration_retry_and_readonly_cleanup(self):
        self.root.mkdir()
        partial = self.root / f'.bridge-setup-{uuid.uuid4().hex}.tmp'
        partial.write_bytes(CURRENT[:60])
        marker = self.root / '.bridge-setup.pending'
        self.assertIn('登记未完成', self.apply('registration', error=True))
        self.assertEqual(partial.read_bytes(), CURRENT[:60])
        self.assertFalse(any(p.is_dir() for p in self.root.glob('.bridge-setup-*')))
        self.assertEqual((self.root / META).read_bytes(), CURRENT)
        self.assertEqual(marker.read_bytes(), CURRENT)
        self.apply()
        self.installed()
        self.assertFalse(marker.exists())
        launcher = self.root / 'Bridge Studio.exe'
        launcher.chmod(0o444)
        self.assertIn('暂存文件', self.apply())
        self.installed()
        leftovers = list(self.root.glob('.bridge-setup-*/old-*'))
        self.assertEqual(len(leftovers), 1)
        self.assertEqual(leftovers[0].read_bytes(), launcher.read_bytes())
        leftovers[0].chmod(0o666)

    def test_released_portables(self):
        for archive in PREVIOUS:
            with self.subTest(package=archive.name):
                with zipfile.ZipFile(archive) as z:
                    previous = z.read('BridgeStudio/' + META)
                    self.assertIn(sha(previous), PINS.values())
                    # Copy only the pinned list, ignoring any other archive entries.
                    self.root = self.work / json.loads(previous)['version']
                    self.root.mkdir()
                    (self.root / META).write_bytes(previous)
                    old = json.loads(previous)['files']
                    for name, digest in old.items():
                        target = self.root / name
                        target.parent.mkdir(parents=True, exist_ok=True)
                        data = z.read('BridgeStudio/' + name)
                        self.assertEqual(sha(data), digest)
                        target.write_bytes(data)
                keep = self.seeded()
                collision = self.root / 'companions/desktop/Setup.cs'
                collision.write_bytes(b'local')
                self.apply(error=True)
                self.assertEqual(collision.read_bytes(), b'local')
                self.assertEqual((self.root / META).read_bytes(), previous)
                collision.unlink()
                self.apply()
                self.installed()
                for name in old.keys() - json.loads(CURRENT)['files'].keys():
                    self.assertFalse((self.root / name).exists())
                self.retained(keep)
                self.apply('remove')
                self.retained(keep)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('setup', type=Path)
    parser.add_argument('portable_zip', type=Path)
    parser.add_argument('scratch', type=Path)
    parser.add_argument('previous', nargs='+', type=Path)
    args = parser.parse_args()
    SETUP, SCRATCH, PREVIOUS = args.setup.resolve(), args.scratch.resolve(), args.previous
    if os.name != 'nt' or any(SCRATCH.iterdir()):
        raise SystemExit('Use Windows and an empty scratch folder.')
    PINS = json.loads((Path(__file__).resolve().parents[1] / 'companions/desktop/portable-manifests.json').read_bytes())
    subprocess.run([SETUP, '--verify'], timeout=90, check=True)
    if SETUP.read_bytes().count(args.portable_zip.read_bytes()) != 1:
        raise ValueError('Wrong portable ZIP')
    with zipfile.ZipFile(args.portable_zip) as z:
        CURRENT = z.read('BridgeStudio/' + META)
    unittest.main(argv=['installer_smoke'], verbosity=2)
