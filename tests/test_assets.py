"""独立运行：python -X utf8 -I -B tests/test_assets.py。仅使用自建临时库与合成图片。"""
import hashlib
import sqlite3
import struct
import sys
import tempfile
import threading
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'plugins' / 'intake'))
from intake_core.assets import AssetIndex
from intake_core.errors import CliError


def png(width, height, channel=0, note=b''):
    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))

    pixels = (b'\0' + bytes([channel, 0, 0]) * width) * height
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>2I5B', width, height, 8, 2, 0, 0, 0)) +
            chunk(b'tEXt', b'note\0' + note) + chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b''))


class AssetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.db = self.home / 'index' / 'assets.sqlite3'
        self.root = self.home / '对象'
        self.index = AssetIndex(self.db, self.root)
        self.original = self.image('image.bin', png(6, 4))
        self.preview = self.image('preview.png', png(3, 2))
        self.other = self.image('other.png', png(6, 4, 80))

    def image(self, name, content):
        path = self.home / name
        path.write_bytes(content)
        return path

    def test_long_split_object_roots_roundtrip(self):
        base = self.home / ('a' * max(12, 198 - len(str(self.home))))
        roots = (base / '原图', base / '预览')
        index = AssetIndex(self.db, roots[0], preview_root=roots[1])
        result = index.import_image(self.original, preview=self.preview)
        reopened = AssetIndex(self.db, roots[0], preview_root=roots[1])
        item = reopened.get(result['id'])
        expected = {'original': self.original, 'preview': self.preview}
        self.assertEqual({v['role'] for v in item['variants']}, set(expected))
        for v in item['variants']:
            path = reopened.object_path(v['storage_key'])
            self.addCleanup(path.unlink, missing_ok=True)
            self.assertGreaterEqual(len(str(path)), 260)
            self.assertEqual(path.read_bytes(), expected[v['role']].read_bytes())
        self.assertTrue(reopened.import_image(self.original, preview=self.preview)['duplicate'])

    def files(self):
        self.assertFalse(list(self.root.glob('.import-*')))
        return sorted(p for p in self.root.rglob('*') if p.is_file())

    def query(self, sql):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute(sql).fetchall()

    def test_empty_isolation_and_reopen(self):
        self.assertEqual(self.index.search(), [])
        expected = {'assets', 'variants', 'collections', 'collection_assets', 'tags', 'asset_tags',
                    'prompts', 'styles', 'dedupe', 'node_deliveries'}
        self.assertEqual({r[0] for r in self.query("SELECT name FROM sqlite_master WHERE type='table'")}, expected)
        second = self.home / 'second'
        with patch.dict('os.environ', {'AGENT_BRIDGE_HOME': str(self.home), 'INTAKE_STATE': str(self.home), 'TAG_LIBRARY_HOME': str(self.home)}):
            self.index.import_image(self.original)
            another = AssetIndex(second / 'index.db', second / 'files')
            self.assertEqual(another.search(), [])
            self.assertEqual(len(AssetIndex(self.db, self.root).search()), 1)
        self.assertFalse((self.home / '.state').exists())

    def test_refuse_unrelated_database(self):
        other = self.home / 'unrelated.db'
        with closing(sqlite3.connect(other)) as db:
            db.execute('CREATE TABLE unrelated (id INTEGER)')
        before = other.read_bytes()
        with self.assertRaises(CliError) as error:
            AssetIndex(other, self.home / 'unused')
        self.assertEqual(error.exception.code, 'wrong_index')
        self.assertEqual(other.read_bytes(), before)
        self.assertFalse((self.home / 'unused').exists())

    def test_variants_and_shared_preview(self):
        result = self.index.import_image(self.original, preview=self.preview, derived=[self.other, self.other])
        self.assertFalse(result['duplicate'])
        record = self.index.get(result['id'])
        self.assertEqual(record['canonical_role'], 'original')
        self.assertEqual(len(record['variants']), 3)
        for variant in record['variants']:
            path = {'original': self.original, 'preview': self.preview, 'derived': self.other}[variant['role']]
            data = path.read_bytes()
            self.assertEqual(variant['sha256'], hashlib.sha256(data).hexdigest())
            self.assertEqual(variant['size'], len(data))
            self.assertEqual(variant['mime'], 'image/png')
            self.assertEqual((variant['width'], variant['height']), (3, 2) if path == self.preview else (6, 4))
            self.assertFalse(Path(variant['storage_key']).is_absolute())
            self.assertEqual((self.root / variant['storage_key']).read_bytes(), data)
        second = self.index.import_image(self.other, preview=self.preview)
        self.assertNotEqual(result['id'], second['id'])
        self.assertEqual(len(self.files()), 3)
        self.assertEqual(self.query('SELECT count(*) FROM dedupe'), [(3,)])
        self.assertEqual(len(self.index.lookup(hashlib.sha256(self.preview.read_bytes()).hexdigest())), 2)
        self.assertEqual(self.query('PRAGMA foreign_key_check'), [])

    def test_full_hash_and_fallback_preview(self):
        one = self.image('one', png(2, 1, note=b'a' * (1 << 20) + b'x'))
        two = self.image('two', png(2, 1, note=b'a' * (1 << 20) + b'y'))
        first = self.index.import_image(one)
        self.assertEqual(first['sha256'], hashlib.sha256(one.read_bytes()).hexdigest())
        self.assertEqual(len(self.files()), 1)
        self.assertEqual(len(self.index.lookup(first['sha256'].upper())), 2)
        self.assertNotEqual(self.index.import_image(two)['id'], first['id'])
        again = self.index.import_image(one, preview=self.preview)
        self.assertTrue(again['duplicate'])
        self.assertEqual(again['id'], first['id'])
        self.index.import_image(one, preview=self.other)
        self.assertEqual(len(self.files()), 3)
        self.assertEqual(self.index.search()[1]['preview_sha256'], hashlib.sha256(self.preview.read_bytes()).hexdigest())
        with self.assertRaises(CliError):
            self.index.lookup(first['sha256'][:16])

    def test_metadata_and_search(self):
        prompt = {'positive': 'Blue 山谷', 'negative': '噪点', 'loras': [{'name': 'abc', 'strength': 0.6}]}
        style = {'slug': '水彩', 'model': 'Base', 'positive': '纸纹', 'negative': '油墨', 'sampler': {'steps': 4}}
        result = self.index.import_image(self.original, prompt=prompt, collections=['prompt'], tags=[' Art ', 'art'])
        ev = self.index.import_image(self.original, style=style, prompt={'positive': '不同'},
                                     collections=['style', 'prompt'], tags=[' 风景 '])
        self.assertTrue(ev['duplicate'])
        self.assertEqual(len(self.files()), 1)
        item = self.index.get(result['id'])
        self.assertEqual(item['prompt'], prompt)
        self.assertEqual(item['style'], style)
        self.assertEqual(item['tags'], ['art', '风景'])
        self.assertEqual(item['collections'], ['prompt', 'style'])
        for q in ('blue', '山谷', '噪点', '水彩', 'base', '纸纹', '油墨'):
            with self.subTest(q=q):
                hits = self.index.search(q, collection='style', tag='ART')
                self.assertEqual([r['id'] for r in hits], [result['id']])
        self.assertEqual(self.index.search(tag='missing'), [])
        self.assertEqual(self.index.search(collection='missing'), [])
        self.assertEqual(self.index.search('%'), [])
        self.assertEqual(self.index.search('_'), [])

    def test_delete_restore_preserves_objects_and_audit(self):
        result = self.index.import_image(self.original, preview=self.preview, tags=['留存'])
        key = result['id']
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("INSERT INTO node_deliveries(asset_id,target,request_id,status) VALUES(?, 'node','a','ok')", (key,))
            db.commit()
        before = self.files()
        self.assertTrue(self.index.soft_delete(key))
        self.assertFalse(self.index.soft_delete(key))
        self.assertIsNone(self.index.get(key))
        self.assertEqual(self.index.lookup(result['sha256']), [])
        self.assertEqual(self.index.search(), [])
        self.assertIsNotNone(self.index.get(key, include_deleted=True)['deleted_at'])
        self.assertEqual(len(self.index.search(include_deleted=True)), 1)
        with self.assertRaises(CliError) as error:
            self.index.import_image(self.original)
        self.assertEqual(error.exception.code, 'asset_deleted')
        self.assertEqual(self.files(), before)
        self.assertTrue(self.index.restore(key))
        self.assertFalse(self.index.restore(key))
        self.assertEqual(self.index.search(tag='留存')[0]['id'], key)
        self.assertEqual(self.query('SELECT status FROM node_deliveries'), [('ok',)])

    def test_concurrent_duplicate(self):
        barrier = threading.Barrier(6, timeout=15)

        def run(n):
            other = AssetIndex(self.db, self.root)
            barrier.wait()
            return other.import_image(self.original, preview=self.preview, tags=[str(n)])

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(run, range(6)))
        self.assertEqual(len({r['id'] for r in results}), 1)
        self.assertEqual(sum(not r['duplicate'] for r in results), 1)
        self.assertEqual(len(self.index.get(results[0]['id'])['tags']), 6)
        self.assertEqual(len(self.files()), 2)
        self.assertEqual(self.query('PRAGMA integrity_check'), [('ok',)])
        self.assertEqual(self.query('PRAGMA foreign_key_check'), [])

    def test_bad_preview_or_missing_file_leaves_no_state(self):
        for bad in (b'not an image', png(1, 1)[:-8], png(0, 1)):
            with self.assertRaises(CliError) as error:
                self.index.import_image(self.original, preview=self.image('bad.png', bad))
            self.assertEqual(error.exception.code, 'invalid_image')
        with self.assertRaises(FileNotFoundError):
            self.index.import_image(self.original, derived=[self.home / 'missing'])
        self.assertEqual(self.index.search(), [])
        self.assertEqual(self.files(), [])

    def test_rollback_after_publish_keeps_shared_object(self):
        first = self.index.import_image(self.original, preview=self.preview)
        before = self.files()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("""CREATE TRIGGER reject_variant BEFORE INSERT ON variants
                          BEGIN SELECT RAISE(ABORT, 'test rollback'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'test rollback'):
            self.index.import_image(self.other, preview=self.preview, tags=['failed'], collections=['new'])
        self.assertEqual(self.files(), before)
        self.assertEqual([r['id'] for r in self.index.search()], [first['id']])
        self.assertEqual(self.query('SELECT name FROM tags'), [])
        self.assertEqual(self.query('SELECT name FROM collections'), [])
        self.assertEqual(self.query('SELECT count(*) FROM dedupe'), [(2,)])

    def test_corrupt_object_is_not_overwritten(self):
        raw = self.original.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        dest = self.root / digest[:2] / (digest + '.png')
        dest.parent.mkdir()
        dest.write_bytes(b'x' * len(raw))
        with self.assertRaises(CliError) as error:
            self.index.import_image(self.original)
        self.assertEqual(error.exception.code, 'asset_conflict')
        self.assertEqual(dest.read_bytes(), b'x' * len(raw))
        self.assertEqual(self.files(), [dest])
        self.assertEqual(self.index.search(), [])


if __name__ == '__main__':
    unittest.main()
