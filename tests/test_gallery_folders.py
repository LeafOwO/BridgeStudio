"""离线合成回归：python -I -B -X utf8 tests/test_gallery_folders.py。"""
from __future__ import annotations

import hashlib
import importlib
import os
import sqlite3
import stat
import struct
import sys
import tempfile
import threading
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
# 隔离环境和解释器导入，任何配置探测都只针对全新临时目录。
TEMP = tempfile.TemporaryDirectory(prefix='gallery-folders-', dir=ROOT.parent)
unittest.addModuleCleanup(TEMP.cleanup)
BASE = Path(TEMP.name)
for var in list(os.environ):
    if var.startswith(('AGENT_BRIDGE_', 'TAG_LIBRARY_', 'PREVIZ_')):
        del os.environ[var]
os.environ.update(AGENT_BRIDGE_HOME=str(BASE), AGENT_BRIDGE_ROOT=str(ROOT),
                  TMPDIR=str(BASE), TEMP=str(BASE), TMP=str(BASE))
tempfile.tempdir = str(BASE)
sys.path[:0] = [str(ROOT / 'py'), str(ROOT / 'plugins')]
from agentbridge import config
from agentbridge.output import CliError
from agentbridge.services import gallery as legacy
from gallery import folders as g
from gallery.web_api import output_scope


def png(n=42):
    def chunk(key, data):
        return struct.pack('>I', len(data)) + key + data + struct.pack('>I', zlib.crc32(key + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>2I5B', 1, 1, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(bytes([0, n, 0, 0]))) + chunk(b'IEND', b''))


def ref(row):
    return row['scope'], row['relative'], row['version']


def undo(row):
    return g.restore(row['trash_id'], *ref(row))


@contextmanager
def directory_link(src, dst):
    # Windows 不需要开发者模式的真实 NTFS 联接点，源和目标都在测试目录内。
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(src), str(dst))
    else:
        dst.symlink_to(src, target_is_directory=True)
    try:
        yield
    finally:
        if os.name == 'nt':
            dst.rmdir()
        else:
            dst.unlink()


class GalleryFolders(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=BASE)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.output = self.base / '默认'
        self.extra = self.base / '图片集' / '作品 A'
        self.extra.mkdir(parents=True)
        self.output.mkdir()
        self.cfg = dict(output_dir=str(self.output), data_dir=str(self.base / 'instance'))
        cfg = patch.object(config, 'load', return_value=self.cfg)
        cfg.start()
        self.addCleanup(cfg.stop)
        self.state = config.state_dir('gallery')
        self.index = self.state / 'folders.sqlite3'
        self.default = output_scope(self.output)

    def media(self, name='深层/一/图.png', data=None, root=None):
        p = (root or self.output) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if data is not None else png())
        return p

    def add(self):
        return g.add_source(str(self.extra))['scope']

    def error(self, fn, *args, code=None):
        with self.assertRaises(CliError) as cm:
            fn(*args)
        if code:
            self.assertEqual(cm.exception.code, code)
        self.assertNotIn(str(self.base), cm.exception.message)

    def records(self):
        with closing(sqlite3.connect(self.index)) as db:
            return db.execute('SELECT trash_id,phase,sha256 FROM trash').fetchall()

    def test_contract_order_and_open_generation(self):
        first = self.media()
        movie = self.media('深层/一/片.MP4', b'\0\0\0\x18ftypisom')
        self.media('note.md', b'text')
        self.media('file.png.gallery-trash', b'hidden')
        second = self.media(root=self.extra)
        for p in (first, second, movie):
            os.utime(p, ns=(1700000000000000000, 1700000000000000000))
        extra = self.add()
        self.assertNotEqual(extra, self.default)
        listing = g.sources()
        self.assertEqual([s['scope'] for s in listing], [self.default, extra])
        self.assertEqual([s['default'] for s in listing], [True, False])
        self.assertTrue(all(s['available'] and set(s) == {'scope','name','default','available'} for s in listing))
        rows = list(g.rows())
        self.assertEqual(rows, list(g.rows()))
        self.assertEqual(len(rows), 3)
        self.assertEqual([r['kind'] for r in g.rows(extra)], ['image'])
        self.assertEqual(sorted(r['kind'] for r in rows), ['image','image','video'])
        self.assertNotIn(str(self.base), str(rows + listing))
        for r in rows:
            self.assertEqual(set(r), {'scope','relative','version','kind','name','size','mtime'})
            path = g.resolve(*ref(r))
            self.assertEqual(path, (self.output if r['scope'] == self.default else self.extra) / r['relative'])
            self.assertEqual(r['mtime'], 1700000000)
            with path.open('rb') as f:
                st = os.fstat(f.fileno())
                self.assertEqual(r['version'], g.version_for(st))
                self.assertEqual(r['size'], st.st_size)
        g.remove_source(extra)
        self.assertEqual(extra, self.add())

    def test_sources_reject_bad_overlap_and_protected(self):
        child = self.extra / '子'
        child.mkdir()
        for path in ('', ' ', '.', './x', 'D:work', str(self.base.anchor), '//server/share',
                     str(self.output), str(self.base), str(self.state), str(self.state.parent),
                     str(self.base / 'instance'), str(self.media()), str(self.base / 'missing')):
            with self.subTest(path=path):
                self.error(g.add_source, path)
        with patch.object(config, 'ROOT', self.extra.parent):
            self.error(g.add_source, str(self.extra))
        self.add()
        for path in (self.extra, self.extra.parent, child):
            self.error(g.add_source, str(path), code='source_overlap')
        self.error(g.remove_source, self.default)
        self.assertEqual(len(g.sources()), 2)

    def test_unavailable_default_and_state_switch(self):
        self.output.rmdir()
        self.assertEqual(g.sources()[0], dict(scope=self.default, name='默认输出', default=True, available=False))
        extra = self.add()
        self.media(root=self.extra)
        item = g.recycle(*ref(g.rows()[0]))
        with patch.dict(self.cfg, data_dir=str(self.base / 'other-state')):
            self.assertEqual(len(g.sources()), 1)
            self.assertEqual(g.trash(), [])
            self.error(undo, item)
            self.error(g.rows, extra)
        self.assertEqual(g.trash(extra), [item])
        self.assertTrue(undo(item))

    def test_replaced_root_and_removed_registration(self):
        p = self.media(root=self.extra)
        scope = self.add()
        row = g.rows(scope)[0]
        old = self.base / '原目录'
        self.extra.rename(old)
        self.assertFalse(g.sources()[1]['available'])
        self.extra.mkdir()
        self.media(root=self.extra)
        self.error(g.resolve, *ref(row), code='source_stale')
        self.assertFalse(g.sources()[1]['available'])
        self.assertFalse(g.rows())
        g.remove_source(scope)
        self.assertNotEqual(self.add(), scope)
        self.assertTrue(p.is_file())

    def test_default_switch_overlap_and_identity(self):
        self.media()
        original = g.rows()[0]
        t = g.recycle(*ref(original))
        extra = self.add()
        inside = self.extra / 'inner'
        inside.mkdir()
        with patch.dict(self.cfg, output_dir=str(inside)):
            self.assertFalse(g.rows())
            self.error(g.rows, extra, code='source_overlap')
            self.error(g.resolve, *ref(original))
            self.error(undo, t)
        old = self.base / 'old-output'
        self.output.rename(old)
        self.output.mkdir()
        self.error(undo, t, code='source_stale')
        self.output.rmdir()
        old.rename(self.output)
        self.assertEqual(undo(t), original)

    def test_relative_whitelist_and_conflicts(self):
        path = self.media('folder/a.png')
        self.media('a.txt', b'not media')
        version = g.rows()[0]['version']
        for rel in ('', None, ' ', '../a.png', 'folder/../a.png', './a.png', 'folder//a.png',
                    '/a.png', 'folder\\a.png', 'C:a.png', 'a.txt:stream.png', 'folder./a.png',
                    'NUL.png', 'folder/a.png.', '//host/a.png', 'a.txt', 'x\0.png', str(path)):
            with self.subTest(relative=rel):
                self.error(g.resolve, self.default, rel, version)
                self.error(g.recycle, self.default, rel, version)
        self.error(g.resolve, '', 'folder/a.png', version)
        self.error(g.recycle, self.default, 'folder/a.png', '')
        self.error(g.resolve, self.default, 'a.txt', g.version_for((self.output/'a.txt').stat()))
        old = path.stat()
        path.rename(path.with_suffix('.old'))
        path.write_bytes(png())
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.error(g.recycle, self.default, 'folder/a.png', version, code='version_conflict')
        self.assertTrue(path.is_file())
        self.assertEqual(g.trash(), [])

    def test_junctions_and_hardlinks(self):
        raw = self.media('hidden.png', root=self.extra)
        alias = self.output / 'alias'
        with directory_link(self.extra, alias):
            self.error(g.add_source, str(alias))
            self.error(g.resolve, self.default, 'alias/hidden.png', g.version_for(raw.stat()))
            self.assertFalse(g.rows())
            with patch.dict(self.cfg, output_dir=str(alias)):
                self.assertFalse(g.sources()[0]['available'])
                self.assertFalse(g.rows())
        os.link(raw, self.output / 'hard.png')
        self.assertFalse(g.rows())
        self.error(g.resolve, self.default, 'hard.png', g.version_for(raw.stat()))
        self.assertTrue(raw.exists())

    def test_junction_replacement_at_restore(self):
        p = self.media('album/a.png')
        t = g.recycle(*ref(g.rows()[0]))
        p.parent.rmdir()
        with directory_link(self.extra, p.parent):
            self.error(undo, t, code='path_denied')
            self.assertFalse((self.extra / 'a.png').exists())
        undo(t)
        self.assertEqual(p.read_bytes(), png())

    def test_recycle_preserves_hierarchy_after_unregister(self):
        path = self.media(root=self.extra)
        extra = self.add()
        row = g.rows(extra)[0]
        t = g.recycle(*ref(row))
        self.assertEqual(t, dict(row, trash_id=t['trash_id']))
        self.assertFalse(path.exists())
        self.assertFalse(g.rows(extra))
        self.assertEqual(g.trash(), [t])
        self.assertFalse(g.trash(self.default))
        self.assertEqual(self.records(), [(t['trash_id'], 'active', hashlib.sha256(png()).hexdigest())])
        blob, = (self.state / 'trash').iterdir()
        self.assertNotIn(blob.suffix, legacy.MEDIA_EXT)
        self.assertEqual(blob.read_bytes(), png())
        self.assertNotEqual(blob.parent, self.state.parent / 'trash')
        self.assertFalse((self.state.parent / 'trash').exists())
        g.remove_source(extra)
        self.error(g.resolve, *ref(row))
        path.parent.rmdir()
        path.parent.parent.rmdir()
        self.assertEqual(undo(t), row)
        self.assertEqual(path.read_bytes(), png())
        self.assertFalse(g.trash())
        self.assertEqual(len(g.sources()), 1)
        self.error(undo, t)

    def test_two_generations_no_overwrite(self):
        p = self.media('dup.png')
        t1 = g.recycle(*ref(g.rows()[0]))
        p.write_bytes(png(77))
        self.error(undo, t1, code='restore_conflict')
        self.assertEqual(p.read_bytes(), png(77))
        t2 = g.recycle(*ref(g.rows()[0]))
        self.assertNotEqual(t1['trash_id'], t2['trash_id'])
        self.assertEqual(len(g.trash()), 2)
        for k, v in (('trash_id', '../x'), ('scope', 'old'), ('relative', 'other.png'), ('version', 'wrong')):
            self.error(undo, dict(t2, **{k: v}))
        undo(t1)
        self.assertEqual(p.read_bytes(), png())
        self.error(undo, t2)
        self.assertEqual(g.trash(), [t2])

    def test_corrupt_blob_with_original_stat(self):
        p = self.media()
        item = g.recycle(*ref(g.rows()[0]))
        blob, = (self.state / 'trash').iterdir()
        st = blob.stat()
        data = blob.read_bytes()
        blob.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        os.utime(blob, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.error(undo, item, code='trash_corrupt')
        self.assertFalse(p.exists())
        self.assertEqual(g.trash(), [item])
        self.assertTrue(blob.is_file())

    def test_interrupted_moves_reconcile_after_reload(self):
        p = self.media()
        row = g.rows()[0]
        move = g._move_no_replace
        def interrupted(*args):
            move(*args)
            raise OSError('after rename')
        with patch.object(g, '_move_no_replace', side_effect=OSError('before rename')):
            self.error(g.recycle, *ref(row))
        self.assertEqual(self.records()[0][1], 'pending')
        importlib.reload(g)
        self.assertFalse(g.trash())
        self.assertEqual(self.records(), [])
        with patch.object(g, '_move_no_replace', side_effect=interrupted):
            self.error(g.recycle, *ref(row))
        self.assertFalse(p.exists())
        self.assertEqual(self.records()[0][1], 'pending')
        importlib.reload(g)
        item, = g.trash()
        with patch.object(g, '_move_no_replace', side_effect=OSError('before restore')):
            self.error(undo, item)
        self.assertEqual(self.records()[0][1], 'restoring')
        importlib.reload(g)
        self.assertEqual(g.trash(), [item])
        with patch.object(g, '_move_no_replace', side_effect=interrupted):
            self.error(undo, item)
        self.assertEqual(self.records()[0][1], 'restoring')
        importlib.reload(g)
        self.assertEqual(g.trash(), [])
        self.assertEqual(self.records(), [])
        self.assertEqual(p.read_bytes(), png())

    def test_race_before_move_and_cross_device(self):
        p = self.media()
        row = g.rows()[0]
        original = g._digest
        def change(*args):
            digest = original(*args)
            p.write_bytes(b'new version')
            return digest
        with patch.object(g, '_digest', side_effect=change):
            self.error(g.recycle, *ref(row), code='version_conflict')
        self.assertEqual(p.read_bytes(), b'new version')
        self.assertFalse(g.trash())
        self.assertEqual(self.records(), [])
        row = g.rows()[0]  # 前半段已替换文件，跨盘检查应使用当前代次。
        walk = g._walk
        def fake_volume(path, **kw):
            if path == self.state / 'trash' and not kw.get('missing'):
                s = walk(path, **kw)
                return SimpleNamespace(st_dev=s.st_dev+1, st_ino=s.st_ino, st_mode=s.st_mode)
            return walk(path, **kw)
        with patch.object(g, '_walk', side_effect=fake_volume):
            self.error(g.recycle, *ref(row), code='cross_device')
        self.assertTrue(p.exists())

    @contextmanager
    def other_volume(self, *, wrong_bin=False):
        # 仅替换目录设备号。文件版本、句柄、SQLite 和 rename 仍实际发生在临时目录。
        walk = g._walk
        def simulated(path, **kw):
            st = walk(path, **kw)
            if st and (path == self.state or (wrong_bin and path.name == g._PRIVATE)):
                return SimpleNamespace(st_dev=st.st_dev+1, st_ino=st.st_ino, st_mode=st.st_mode,
                                       st_file_attributes=getattr(st, 'st_file_attributes', 0))
            return st
        with patch.object(g, '_walk', side_effect=simulated):
            yield

    def test_previous_manifest_migrates_state_object(self):
        # 旧表不含存储策略或目录身份；手工构造旧实体，不调用新版回收逻辑。
        p = self.media('old/legacy.png')
        st = p.stat()
        item = dict(trash_id='a' * 32, scope=self.default, relative='old/legacy.png',
                    version=g.version_for(st), name=p.name, kind='image', size=st.st_size,
                    mtime=int(st.st_mtime))
        blob = self.state / 'trash' / (item['trash_id'] + '.gallery-trash')
        blob.parent.mkdir()
        p.rename(blob)
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("""CREATE TABLE trash(
                trash_id TEXT PRIMARY KEY, scope TEXT NOT NULL, root TEXT NOT NULL,
                identity TEXT NOT NULL, is_default INTEGER NOT NULL, relative TEXT NOT NULL,
                version TEXT NOT NULL, size INTEGER NOT NULL, mtime INTEGER NOT NULL,
                sha256 TEXT NOT NULL, created_ns INTEGER NOT NULL,
                phase TEXT NOT NULL CHECK(phase IN ('pending','active','restoring')))""")
            db.execute("INSERT INTO trash VALUES(?,?,?,?,1,?,?,?,?,?,1,'active')",
                       (item['trash_id'], self.default, str(self.output), g._directory(self.output),
                        item['relative'], item['version'], item['size'], item['mtime'],
                        hashlib.sha256(png()).hexdigest()))
        with self.other_volume():
            self.assertEqual(g.trash(), [item])
            with closing(sqlite3.connect(self.index)) as db:
                self.assertEqual(db.execute('SELECT location,bin_identity FROM trash').fetchone(),
                                 ('state', None))
            self.assertEqual(g.trash(), [item])
            self.assertEqual(undo(item)['version'], item['version'])
        self.assertFalse(blob.exists())
        self.assertFalse((self.output / g._PRIVATE).exists())
        self.assertEqual(p.read_bytes(), png())
        self.assertEqual(self.records(), [])

    def test_source_bin_restart_unregister_and_isolation(self):
        source = self.add()
        p = self.media(root=self.extra)
        row, = g.rows(source)
        folder = self.extra / '.bridge-studio-trash'
        with self.other_volume():
            item = g.recycle(*ref(row))
        self.assertFalse(p.exists())
        self.assertFalse((self.state / 'trash').exists())
        if os.name == 'nt':
            self.assertTrue(folder.stat().st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN)
        blob, = folder.iterdir()
        self.assertNotIn(blob.suffix, legacy.MEDIA_EXT)
        self.assertEqual(blob.read_bytes(), png())
        self.assertEqual(g.version_for(blob.stat()), row['version'])
        with closing(sqlite3.connect(self.index)) as db:
            self.assertEqual(db.execute('SELECT location,bin_identity FROM trash').fetchone(),
                             ('source', g._directory(folder)))
        decoy = self.media('nested/test.png', root=folder)
        self.assertFalse(g.rows(source))
        for part in (folder.name, folder.name.upper()):
            args = (source, part + '/nested/test.png', g.version_for(decoy.stat()))
            self.error(g.resolve, *args, code='path_denied')
            self.error(g.recycle, *args, code='path_denied')
        g.remove_source(source)
        for part in (folder, decoy.parent):
            self.error(g.add_source, str(part), code='path_denied')
        p.parent.rmdir()
        importlib.reload(g)
        self.assertEqual(g.trash(source), [item])
        self.assertEqual(undo(item), row)
        self.assertEqual(p.read_bytes(), png())
        self.assertTrue(decoy.exists())
        self.assertEqual(self.add(), source)
        with self.other_volume():
            self.assertEqual(undo(g.recycle(*ref(row))), row)

    def test_source_bin_conflicts_and_links(self):
        p = self.media()
        row, = g.rows()
        folder = self.output / g._PRIVATE
        with self.other_volume():
            with directory_link(self.extra, folder):
                self.error(g.recycle, *ref(row), code='path_denied')
                self.assertFalse(list(self.extra.iterdir()))
            folder.write_bytes(b'not ours')
            self.error(g.recycle, *ref(row), code='restore_conflict')
            self.assertEqual(folder.read_bytes(), b'not ours')
            folder.rename(self.base / 'kept')
            unrelated = self.media('other.png', root=folder)
            self.error(g.recycle, *ref(row), code='restore_conflict')
            self.assertTrue(unrelated.exists())
            self.assertEqual(g.rows(), [row])
        self.assertEqual(p.read_bytes(), png())
        self.assertFalse(self.records())

    def test_source_bin_identity_rechecked_and_no_overwrite(self):
        p = self.media()
        row, = g.rows()
        folder = self.output / g._PRIVATE
        old = self.base / 'old-bin'
        with self.other_volume():
            item = g.recycle(*ref(row))
            folder.rename(old)
            with directory_link(old, folder):
                self.error(undo, item, code='path_denied')
            folder.mkdir()
            self.error(undo, item, code='source_stale')
            p.write_bytes(b'new')
            self.error(g.recycle, *ref(g.rows()[0]), code='source_stale')
            self.assertFalse(list(folder.iterdir()))
            folder.rmdir()
            old.rename(folder)
            self.error(undo, item, code='restore_conflict')
            self.assertEqual(p.read_bytes(), b'new')
            self.assertEqual(g.trash(), [item])
            p.rename(self.base / 'new.png')
            self.assertEqual(undo(item), row)

    def test_source_bin_wrong_device_no_copy(self):
        p = self.media()
        row, = g.rows()
        with self.other_volume(wrong_bin=True), patch.object(os, 'rename') as rename:
            self.error(g.recycle, *ref(row), code='cross_device')
            rename.assert_not_called()
        self.assertFalse(self.records())
        self.assertEqual(p.read_bytes(), png())

    def test_source_bin_recovery_after_both_moves(self):
        p = self.media()
        row, = g.rows()
        move = g._move_no_replace
        def interruption(*args):
            move(*args)
            raise OSError('after rename')
        with self.other_volume(), patch.object(g, '_move_no_replace', side_effect=interruption):
            self.error(g.recycle, *ref(row))
        self.assertEqual(self.records()[0][1], 'pending')
        importlib.reload(g)
        item, = g.trash()
        self.assertFalse(p.exists())
        with patch.object(g, '_move_no_replace', side_effect=interruption):
            self.error(undo, item)
        self.assertEqual(self.records()[0][1], 'restoring')
        importlib.reload(g)
        self.assertFalse(g.trash())
        self.assertFalse(self.records())
        self.assertEqual(p.read_bytes(), png())

    def test_legacy_cli_cannot_address_recycled_output(self):
        self.media('movie.MOV', b'synthetic video')
        item = g.recycle(*ref(g.rows()[0]))
        blob, = (self.state / 'trash').iterdir()
        self.assertFalse(legacy._scan(self.output, 10))
        self.assertNotIn(blob.suffix.lower(), legacy.MEDIA_EXT)
        with self.assertRaises(CliError):
            legacy._resolve(str(blob))
        with self.assertRaises(CliError):
            legacy.run_trash_restore(SimpleNamespace(name=str(blob), human=False))
        self.assertFalse(list(legacy._trash_dir().iterdir()))
        self.assertTrue(blob.is_file())
        self.assertEqual(undo(item)['kind'], 'video')

    def test_restore_destination_appears_during_rename(self):
        p = self.media()
        t = g.recycle(*ref(g.rows()[0]))
        rename = os.rename
        def collide(src, dst):
            self.assertEqual(dst, p)
            dst.write_bytes(b'other')
            rename(src, dst)
        if os.name == 'nt':
            with patch.object(os, 'rename', side_effect=collide):
                self.error(undo, t, code='restore_conflict')
        else:
            p.write_bytes(b'other')
            self.error(undo, t, code='restore_conflict')
        self.assertEqual(p.read_bytes(), b'other')
        self.assertEqual(g.trash(), [t])
        p.rename(p.with_suffix('.other'))
        undo(t)
        self.assertEqual(p.read_bytes(), png())

    def test_state_changed_during_recycle(self):
        original = self.media()
        row = g.rows()[0]
        digest = g._digest
        def switch(*args):
            value = digest(*args)
            self.cfg['data_dir'] = str(self.base / 'new-state')
            return value
        with patch.dict(self.cfg), patch.object(g, '_digest', side_effect=switch):
            self.error(g.recycle, *ref(row), code='source_stale')
            self.assertFalse(g.trash())
        self.assertEqual(original.read_bytes(), png())
        self.assertEqual(self.records(), [])

    def test_concurrent_single_winner(self):
        path = self.media()
        row = g.rows()[0]
        def compete(fn):
            barrier = threading.Barrier(4, timeout=10)
            def call(_):
                barrier.wait()
                try:
                    return fn()
                except CliError:
                    return None
            with ThreadPoolExecutor(max_workers=4) as pool:
                won = [v for v in pool.map(call, range(4)) if v]
            self.assertEqual(len(won), 1)
            return won[0]
        t = compete(lambda: g.recycle(*ref(row)))
        self.assertEqual(g.trash(), [t])
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(compete(lambda: undo(t)), row)
        self.assertFalse(g.trash())
        self.assertEqual(path.read_bytes(), png())
        self.assertFalse(list((self.state / 'trash').iterdir()))


if __name__ == '__main__':
    unittest.main()
