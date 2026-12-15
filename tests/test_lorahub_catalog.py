"""Offline catalog tests. Only generated LoRAs and a fresh temporary HOME are used."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import struct
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'py'), str(ROOT / 'plugins')]
from agentbridge.output import CliError
from lora_hub.catalog import Catalog, safe_path


def sample(n):
    head = json.dumps({
        'lora_unet_demo.lora_down.weight': {'dtype': 'F32', 'shape': [1, 2], 'data_offsets': [0, 8]},
        'lora_unet_demo.lora_up.weight': {'dtype': 'F32', 'shape': [2, 1], 'data_offsets': [8, 16]},
    }).encode()
    head += b' ' * (-len(head) % 8)
    return struct.pack('<Q', len(head)) + head + struct.pack('<ffff', 1, 2, 3, n)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='hub-catalog-')
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        env = patch.dict(os.environ, {k: temp.name for k in ('AGENT_BRIDGE_HOME', 'HOME', 'USERPROFILE', 'LOCALAPPDATA', 'TAG_LIBRARY_HOME')})
        env.start()
        self.addCleanup(env.stop)
        self.root, self.state = self.base / 'models', self.base / 'state'
        self.root.mkdir()
        self.cat = Catalog(self.state, self.root)
        self.data = sample(4)
        self.sha = hashlib.sha256(self.data).hexdigest()

    def put(self, rel, data=None):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.data if data is None else data)
        return path

    def test_lazy_and_paths(self):
        self.assertEqual(self.cat.list()['total'], 0)
        self.assertFalse(self.state.exists())
        self.assertEqual(safe_path(self.root, 'a/b'), self.root / 'a/b')
        for rel in ('', '/a', 'a//b', '../b', 'x/./a', 'a:b', 'x\\b', 'nul.txt', 'COM1.foo', 'a.', 'a ', 'x\0'):
            with self.subTest(rel=rel), self.assertRaises(CliError):
                safe_path(self.root, rel)

    def test_scan_resolve_move_replace(self):
        a = self.put('one/a.safetensors')
        b = self.put('two/a.safetensors', sample(5))
        c = self.put('three/c.safetensors')
        self.cat.scan(lambda: None)
        self.assertEqual(self.cat.list()['total'], 2)
        self.assertEqual(self.cat.list(duplicates=True, q='three')['total'], 1)
        self.assertEqual(self.cat.resolve('one\\a.safetensors')['id'], self.sha)
        with self.assertRaises(CliError) as err:
            self.cat.resolve('a')
        self.assertEqual(err.exception.code, 'ambiguous')
        self.cat.edit(self.sha, {'favorite': True, 'category': '墨', 'tags': [' Ink ', 'INK']})
        a.rename(self.root / 'renamed.safetensors')
        b.unlink()
        c.write_bytes(sample(6))
        self.cat.scan(lambda: None)
        row = self.cat.list(favorite=True, category='墨')['items'][0]
        self.assertEqual((row['rel'], row['tags']), ('renamed.safetensors', ['ink']))
        self.assertEqual(self.cat.list(missing=True)['total'], 1)
        self.assertNotEqual(self.cat.resolve('c')['id'], self.sha)
        self.assertEqual(Catalog(self.state, self.base / 'other').list()['total'], 0)

    def test_record_sources_and_concurrency(self):
        rel = 'installed.safetensors'
        self.put(rel)
        def install(_):
            return Catalog(self.state, self.root).record(rel, self.sha, len(self.data))['id']
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(set(pool.map(install, range(8))), {self.sha})
        self.assertEqual(self.cat.list()['total'], 1)
        url = 'https://civitai.com/models/1?modelVersionId=2'
        self.cat.link(self.sha, dict(provider='manual', matched_by='manual', url=url))
        source = dict(provider='civitai', matched_by='sha256', model_id=1, version_id=2, url=url, tags=['source-tag'])
        for _ in range(2):
            row = self.cat.link(self.sha, source)
        self.assertEqual(len(row['sources']), 2)
        self.assertEqual(row['tags'], [])
        self.assertEqual(self.cat.list(q='source-tag')['total'], 1)
        with self.assertRaises(CliError):
            self.cat.link(self.sha, dict(source, provider='manual'))
        with closing(sqlite3.connect(self.cat.database)) as db:
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
            db.execute('PRAGMA user_version=99')
        with self.assertRaises(CliError):
            self.cat.edit(self.sha, {'favorite': True})

    def test_current_falls_back_only_to_unchanged_duplicate(self):
        first = self.put('a.safetensors')
        second = self.put('b.safetensors')
        self.cat.scan(lambda: None)
        first.unlink()
        self.assertEqual(self.cat.current(self.sha)['rel'], second.name)
        second.write_bytes(sample(9))
        os.utime(second, (1000000000, 1000000000))
        with self.assertRaises(CliError) as err:
            self.cat.current(self.sha)
        self.assertEqual(err.exception.code, 'missing')

    def test_failed_scan_preserves_snapshot(self):
        old = self.put('old.safetensors')
        self.cat.scan(lambda: None)
        old.unlink()
        self.put('new.safetensors', sample(8))
        def retired():
            raise CliError('stale', 'retired')
        with patch.object(self.cat, '_put', side_effect=lambda *_: retired()), self.assertRaises(CliError):
            self.cat.scan(lambda: None)
        with self.assertRaises(CliError):
            self.cat.scan(retired)
        self.assertEqual(self.cat.list()['items'][0]['rel'], 'old.safetensors')

    def test_preview(self):
        from PIL import Image
        path = self.put('item.safetensors')
        self.cat.record(path.name, self.sha, len(self.data))
        self.assertFalse(self.cat.preview(self.sha)['image'])
        with Image.new('RGB', (400, 200), 'blue') as im:
            im.save(path.with_suffix('.png'))
        prefix, encoded = self.cat.preview(self.sha)['image'].split(',')
        self.assertEqual(prefix, 'data:image/webp;base64')
        with Image.open(io.BytesIO(base64.b64decode(encoded))) as thumb:
            self.assertEqual(thumb.size, (160, 80))
        path.write_bytes(b'changed')
        self.assertFalse(self.cat.preview(self.sha)['image'])


if __name__ == '__main__':
    unittest.main()
