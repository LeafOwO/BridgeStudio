"""Offline source-profile tests. Run in a separate process."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / part) for part in ('py', 'web', 'tools')]
TEMP = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
unittest.addModuleCleanup(TEMP.cleanup)
HOME = Path(TEMP.name)
for key in list(os.environ):
    if key.startswith(('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_')):
        del os.environ[key]
os.environ.update(AGENT_BRIDGE_HOME=str(HOME), AGENT_BRIDGE_ROOT=str(ROOT),
                  EXTRACTOR_HOME=str(HOME / 'extractor'), INTAKE_STATE=str(HOME), INTAKE_VAULT=str(HOME))
(HOME / 'config.json').write_text('{}')
from agentbridge import plugins
from agentbridge.output import CliError
import server
import upgrade


class SourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contexts = plugins.discover()

    def test_load(self):
        self.assertFalse(plugins.errors())
        self.assertTrue({'intake', 'extractor', 'style'} <= {c.plugin_id for c in self.contexts})

    def test_signatures(self):
        async def pair(q, body):
            return q, body
        self.assertEqual(plugins.call_route(lambda: 0, {}), 0)
        self.assertEqual(plugins.call_route(lambda q: q, {'n': 1}), {'n': 1})
        self.assertEqual(plugins.call_route(pair, {}, {'n': 1}), ({}, {'n': 1}))

    def test_providers(self):
        self.assertEqual([x['plugin'] for x in plugins.capability_providers('prompt.list')], ['extractor', 'intake'])
        with self.assertRaises(CliError) as err:
            plugins.call_capability('prompt.list')
        self.assertEqual(err.exception.code, 'capability_ambiguous')

    def test_role(self):
        with plugins.request_context('viewer', 'localhost'):
            with self.assertRaises(CliError) as err:
                plugins.call_capability('style.save', {}, plugin='intake')
        self.assertEqual(err.exception.code, 'forbidden')

    def test_monitor(self):
        with patch.object(server, '_comfy_counts', return_value={'running': 1}), patch.object(server, '_comfy_current', return_value=None) as current:
            with plugins.request_context('viewer'):
                self.assertEqual(server.api_monitor({}), server.ok(dict(running=1, pending=0, current=None, latest=[])))
                current.assert_not_called()
            with plugins.request_context('admin'):
                server.api_monitor({})
                current.assert_called_once()

    def test_directories(self):
        folder = HOME / 'one'
        folder.mkdir()
        rows = [{'id':'a', 'type':'prompt-json', 'path':'one/items.json'},
                {'id':'b', 'type':'style-md', 'path':'one'},
                {'id':'c', 'type':'style-md', 'path':'.', 'enabled':False}]
        reg = HOME / 'library-registry.json'
        for data in (rows, {'libraries':rows}):
            reg.write_text(json.dumps(data))
            self.assertEqual(plugins.run_hooks('library.scan_dirs', []), [str(folder)])

    def test_node_package_boundaries(self):
        from agentbridge.services import nodes
        root = HOME / 'custom_nodes'
        root.mkdir()
        package = HOME / 'sample-package'
        (package / 'files').mkdir(parents=True)
        (package / 'files' / 'README').write_text('demo')
        meta = {'id': 'sample', 'source_dir': 'sample'}
        with patch.object(nodes, 'get_package', return_value=(package, meta)):
            with patch.object(nodes.shutil, 'rmtree') as remove:
                for name in ('', '.', '..', 'nested/name', 'path\\name', str(HOME), 'name.', 'nul', 'item:other'):
                    meta['source_dir'] = name
                    with self.subTest(name=name):
                        with self.assertRaises(CliError):
                            nodes.uninstall('sample', target=str(root))
                        with self.assertRaises(CliError):
                            nodes.install('sample', force=True, target=str(root))
                remove.assert_not_called()
            meta['source_dir'] = 'sample'
            nodes.install('sample', target=str(root))
            marker = root / 'sample' / nodes.MARKER
            original = marker.read_bytes()
            marker.write_text(json.dumps({'package': 'different'}))
            with self.assertRaises(CliError):
                nodes.uninstall('sample', target=str(root))
            with self.assertRaises(CliError):
                nodes.install('sample', force=True, target=str(root))
            self.assertTrue(marker.exists())
            marker.write_bytes(original)
            self.assertTrue(nodes.install('sample', force=True, target=str(root))['overwritten'])
            nodes.uninstall('sample', target=str(root))
            self.assertFalse(marker.parent.exists())

    def test_interrupted_upgrade_reports_incomplete_restore(self):
        original = upgrade._atomic_copy
        for mode in ('restore', 'locked', 'no-backup'):
            src, dst = HOME / ('src-' + mode), HOME / ('dst-' + mode)
            for root, value in [(src, 'new'), (dst, 'old')]:
                root.mkdir()
                for name in ('README.md', 'pyproject.toml'):
                    (root / name).write_text(value)

            def interrupted(source, target):
                if target == dst / 'pyproject.toml':
                    raise OSError('interrupted')
                if mode == 'locked' and target == dst / 'README.md' and source.parent != src:
                    raise PermissionError('in use')
                original(source, target)

            with patch.object(upgrade, '_atomic_copy', interrupted), self.assertRaises(OSError) as caught:
                upgrade.upgrade(src, dst, force=True, backup=mode != 'no-backup')
            self.assertEqual((dst / 'README.md').read_text(), 'old' if mode == 'restore' else 'new')
            if mode != 'restore':
                self.assertIn('README.md', str(caught.exception))
                self.assertIn('未启用备份' if mode == 'no-backup' else 'upgrade_', str(caught.exception))

    def test_upgrade(self):
        source, target = HOME / 'new', HOME / 'old'
        source.mkdir()
        (target / 'plugins').mkdir(parents=True)
        old = target / 'plugins' / 'extra.py'
        old.write_text('old')
        (target / 'MANIFEST.json').write_text(json.dumps({'files': {'plugins/extra.py': 'old'}}))
        (target / 'config.json').write_text('{}')
        (source / 'config.json').write_text('not for install')
        (source / 'README.md').write_text('new')
        upgrade.upgrade(source, target, force=True)
        self.assertEqual(old.read_text(), 'old')
        self.assertEqual((target / 'config.json').read_text(), '{}')
        self.assertEqual((target / 'README.md').read_text(), 'new')

    def test_upgrade_validates_all_paths_before_mutation(self):
        source, target = HOME / 'next', HOME / 'current'
        source.mkdir()
        target.mkdir()
        (source / 'README.md').write_text('replacement')
        (target / 'README.md').write_text('original')
        for name in ('py/../other', 'tools//item', 'web\\item', str(HOME), 'web/file:extra'):
            with self.subTest(name=name):
                (target / 'MANIFEST.json').write_text(json.dumps({'files': {name: 'invalid'}}))
                with self.assertRaises(ValueError):
                    upgrade.upgrade(source, target, force=True)
                self.assertEqual((target / 'README.md').read_text(), 'original')
                self.assertFalse((target / '.state').exists())

    def test_upgrade_source_archive(self):
        import hashlib
        from types import SimpleNamespace
        from zipfile import ZipFile

        target = HOME / 'overlay'
        target.mkdir()
        (target / 'README.md').write_text('original')
        (target / 'config.json').write_text('{}')
        (target / 'MANIFEST.json').write_text(json.dumps({'files': {'web/server.py': 'old'}}))
        path = HOME / 'release.zip'
        args = SimpleNamespace(from_zip=str(path))
        manifest = {'profile': 'source', 'version': '1.0', 'files': {'README.md': hashlib.sha256(b'new').hexdigest()}}
        for case in ('missing', 'extra', 'bad-digest', 'valid'):
            with ZipFile(path, 'w') as out:
                out.writestr('agent-bridge/README.md', b'wrong' if case == 'bad-digest' else b'new')
                if case != 'missing':
                    out.writestr('agent-bridge/MANIFEST.json', json.dumps(manifest))
                if case == 'extra':
                    out.writestr('agent-bridge/config.json', b'{}')
            args.expect_sha256 = upgrade.sha256(path)
            with self.subTest(case=case), patch.object(upgrade, '_source_names', return_value={'README.md'}):
                if case != 'valid':
                    with self.assertRaises(ValueError):
                        upgrade.materialize_source(args)
                    continue
                source, tmp = upgrade.materialize_source(args)
                with tmp:
                    upgrade.upgrade(source, target, dry_run=True, force=True)
                    self.assertEqual((target / 'README.md').read_text(), 'original')
                    result = upgrade.upgrade(source, target, force=True)
                    self.assertEqual((target / 'README.md').read_text(), 'new')
                    self.assertEqual((Path(result['backup_dir']) / 'README.md').read_text(), 'original')
                    self.assertEqual((target / 'config.json').read_text(), '{}')
                    self.assertEqual(result['removed'], [])

    def test_cleanup_only_with_matching_digest(self):
        source, target = HOME / 'source-check', HOME / 'target-check'
        for root in (source, target):
            (root / 'py/agentbridge').mkdir(parents=True)
            (root / 'web').mkdir()
            (root / 'web/server.py').write_text('unchanged')
        for name in ('README.md', 'CHANGELOG.md', 'web/extra.py'):
            (target / name).write_text('kept')
        digest = upgrade.sha256(target / 'README.md')
        manifest = {'files': {'README.md': digest, 'CHANGELOG.md': '0' * 64, 'web/extra.py': digest}}
        (target / 'MANIFEST.json').write_text(json.dumps(manifest))
        self.assertEqual(upgrade.upgrade(source, target)['removed'], ['README.md'])
        self.assertFalse((target / 'README.md').exists())
        self.assertEqual((target / 'CHANGELOG.md').read_text(), 'kept')
        self.assertEqual((target / 'web/extra.py').read_text(), 'kept')
        manifest['profile'] = 'portable-win'
        (target / 'MANIFEST.json').write_text(json.dumps(manifest))
        with self.assertRaises(ValueError):
            upgrade.upgrade(source, target, force=True)

    def test_atomic_user_json(self):
        from agentbridge import config, registry
        from agentbridge.services import batch, prompt
        base_cfg = config.load()
        with patch.object(config, 'load', return_value={**base_cfg, '_root': str(HOME)}):
            paths = [prompt._save_pool_registry({'item': {}}), batch.save_batch({'id': 'sample'}),
                     batch._used_path('demo')]
            batch.save_used('demo', ['id'])
            before = [p.read_bytes() for p in paths]
            with patch.object(registry.os, 'replace', side_effect=OSError('write interrupted')):
                with self.assertRaises(OSError):
                    prompt._save_pool_registry({})
                with self.assertRaises(OSError):
                    batch.save_batch({'id': 'sample', 'count': 2})
                with self.assertRaises(OSError):
                    batch.save_used('demo', [])
            self.assertEqual([p.read_bytes() for p in paths], before)
            for p in paths:
                self.assertEqual(list(p.parent.glob(p.name + '.*.tmp')), [])

    def test_portable_command_and_default_port(self):
        from agentbridge import config
        doc = (ROOT / 'docs/quickstart.md').read_bytes().replace(b'\r\n', b'\n')
        self.assertNotIn(b'\r', doc)
        self.assertIn(rb'.\runtime\python.exe -I -B -X utf8 py/main.py --version', doc.splitlines())
        text = (ROOT / 'tools/harden_firewall.ps1').read_text(encoding='utf-8-sig')
        self.assertIn('$Port = ' + str(config.DEFAULTS['web_port']) + ' }', text)


if __name__ == '__main__':
    unittest.main()
