"""Gallery integration through the real plugin host and an isolated state directory."""
import hashlib
import json
import os
from pathlib import Path
from contextlib import closing
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, PngImagePlugin

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ('py', 'web')]
# The gallery deliberately rejects user sources inside the program directory.
TEMP = tempfile.TemporaryDirectory(dir=ROOT.parent, prefix='shelf-data-')
unittest.addModuleCleanup(TEMP.cleanup)
HOME = Path(TEMP.name)
for key in list(os.environ):
    if key.startswith(('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_')):
        del os.environ[key]
os.environ.update(AGENT_BRIDGE_HOME=str(HOME), AGENT_BRIDGE_ROOT=str(ROOT),
                  EXTRACTOR_HOME=str(HOME / 'extractor'), INTAKE_STATE=str(HOME), INTAKE_VAULT=str(HOME))
(HOME / 'config.json').write_text('{}')
from agentbridge import plugins, config, sqlite_util
from agentbridge.output import CliError
from agentbridge.services import gallery


def picture(path, title):
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = PngImagePlugin.PngInfo()
    meta.add_text('Software', 'NovelAI')
    meta.add_text('Comment', json.dumps(dict(prompt=title, uc='dust', seed=18446744073709551001,
                                              sampler='k_euler', steps=20)))
    Image.new('RGB', (32, 32), 'teal').save(path, pnginfo=meta)


def ref(row):
    return {k: row[k] for k in ('scope', 'relative', 'version', 'trash_id') if k in row}


class GalleryShelfTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        plugins.discover()
        cls.routes = {(m, p.split('/')[-1]): f for m, p, f in plugins.all_routes() if p.startswith('/api/gallery/')}

    def setUp(self):
        data = tempfile.TemporaryDirectory(dir=HOME)
        self.addCleanup(data.cleanup)
        base = Path(data.name)
        self.output, self.other = base / 'out', base / 'external'
        self.src = self.output / 'night' / 'a.png'
        picture(self.src, 'orchard')
        picture(self.other / 'night' / 'a.png', 'harbour')
        (self.output / 'test.mp4').write_bytes(b'no metadata')
        (self.output / 'ignored.txt').write_text('not a picture')

        def state(sub=''):
            p = base / 'state' / sub
            p.mkdir(parents=True, exist_ok=True)
            return p
        for mock in [patch.object(config, 'output_dir', return_value=self.output),
                     patch.object(config, 'state_dir', side_effect=state)]:
            mock.start()
            self.addCleanup(mock.stop)
        context = plugins.request_context('admin', '127.0.0.1')
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def get(self, name, **data):
        return plugins.call_route(self.routes['GET', name], {k: [str(v)] for k, v in data.items()})

    def post(self, name, **data):
        return plugins.call_route(self.routes['POST', name], {}, data)

    def first(self):
        return self.get('list', kind='image')['items'][0]

    def test_local_browser_guards(self):
        self.assertGreaterEqual(len(self.routes), 8)
        for method, name in self.routes:
            if name not in {'list', 'detail', 'sources', 'thumb', 'source', 'edit', 'batch', 'trash', 'copies'}:
                continue
            self.assertTrue(self.routes[method, name].local_browser_only)
            for role, ip in [('viewer', '127.0.0.1'), ('admin', '192.0.2.5'), (None, None)]:
                with plugins.request_context(role, ip), self.assertRaises(CliError) as found:
                    plugins.call_route(self.routes[method, name], {}, {})
                self.assertEqual(found.exception.code, 'forbidden')

    def test_clean_copy_does_not_touch_source(self):
        src = self.src.read_bytes()
        item = self.first()
        self.assertEqual(item['family'], 'NAI')
        copy = self.post('copies', **ref(item))
        result = self.get('copies')
        self.assertEqual(result['count'], 1)
        self.assertEqual(copy['scope'], 'share')
        path = Path(result['directory']) / copy['name']
        self.assertEqual(path.parent.name, 'Share')
        self.assertEqual(src, self.src.read_bytes())
        with Image.open(self.src) as original, Image.open(path) as clean:
            self.assertEqual(clean.info, {})
            self.assertEqual(clean.size, original.size)
            self.assertEqual(clean.tobytes(), original.tobytes())
        self.assertEqual(self.post('copies', **ref(item))['relative'], path.name)
        ctx = next(c for c in plugins.discover() if c.plugin_id == 'gallery')
        self.assertEqual(ctx.gallery_resolve(**ref(copy)), path)
        path.write_bytes(src)
        with self.assertRaises(CliError):
            ctx.gallery_resolve(**ref(copy))
        with self.assertRaises(CliError):
            self.post('copies', **ref(self.get('list', kind='video')['items'][0]))

    def test_share_strips_stealth_and_preserves_transparency(self):
        img = Image.new('RGBA', (64, 32), (13, 26, 39, 255))
        img.putpixel((60,25), (120,130,140,0))
        bits = ''.join(format(b,'08b') for b in b'stealth_pngcomp')
        for j, bit in enumerate(bits):
            img.putpixel((j//32,j%32), (13,26,39,254+int(bit)))
        meta = PngImagePlugin.PngInfo()
        meta.add_itxt('workflow','{"nodes":["private"]}')
        img.save(self.src, pnginfo=meta)
        copy = self.post('copies', **ref(self.first()))
        path = Path(self.get('copies')['directory']) / copy['name']
        with Image.open(path) as clean:
            self.assertEqual(clean.info, {})
            self.assertEqual(clean.getpixel((60,25)), (120,130,140,0))
            self.assertTrue(all(clean.getpixel((i//32,i%32))[-1] == 255 for i in range(120)))

    def test_folder_and_json_filters(self):
        obj = dict(positive='a', negative='b', model='krea_2.safetensors', settings={'seed':123})
        (self.output/'night'/'prompt.json').write_text(json.dumps(obj))
        (self.output/'ignored.json').write_text('{"unknown":true}')
        scope = self.first()['scope']
        root = self.get('list', scope=scope, folder='')
        self.assertEqual(root['folders'][0]['name'], 'night')
        page = self.get('list', scope=scope, folder='night', kind='json', family='K2', meta='1')
        self.assertEqual(page['count'], 1)
        self.assertEqual(page['items'][0]['url'], '')
        self.assertEqual(self.get('detail', **ref(page['items'][0]))['positive'], 'a')
        self.post('source', action='rename', scope=scope, label='图像库')
        self.assertEqual(self.get('sources')['items'][0]['name'], '图像库')

    def test_multisource_and_favorites(self):
        self.post('source', action='add', path=str(self.other))
        result = self.get('list', file='night/a.png')
        self.assertNotIn(str(self.other), str(result))
        self.assertEqual(result['count'], 2)
        original, other = sorted(result['items'], key=lambda item: not item['default'])
        self.assertNotEqual(original['scope'], other['scope'])
        self.assertEqual(self.get('list', q='harbour')['items'][0]['scope'], other['scope'])
        self.assertEqual(self.get('list', limit=1, offset=1)['count'], 3)
        self.assertEqual(self.get('list', kind='video')['count'], 1)
        self.assertEqual(self.post('batch', action='favorite', enabled=True, items=[ref(other)])['success'], 1)
        self.assertEqual(self.get('list', fav=1)['items'][0]['scope'], other['scope'])
        self.assertFalse(gallery.load_fav())
        self.post('batch', action='favorite', enabled=True, items=[ref(original)])
        self.assertIn(str(self.src), gallery.load_fav())
        gallery.set_favorite('night/a.png', False)
        self.assertEqual(self.get('list', fav=1)['count'], 1)
        self.post('source', action='remove', scope=other['scope'])
        with self.assertRaises(CliError):
            self.get('detail', **ref(other))
        self.assertTrue((self.other / 'night' / 'a.png').is_file())

    def test_search_and_overrides_preserve_source(self):
        raw = hashlib.sha256(self.src.read_bytes()).digest()
        item = ref(self.first())
        info = self.get('detail', **item)
        self.assertEqual(info['positive'], 'orchard')
        self.assertEqual(info['settings']['seed'], '18446744073709551001')
        saved = self.post('edit', **item, positive='灯火', negative='')
        self.assertEqual(saved['auto']['positive'], 'orchard')
        self.assertEqual(saved['negative'], '')
        self.assertEqual(self.get('list', q='灯火')['count'], 1)
        self.assertEqual(self.get('list', q='orchard')['count'], 1)
        long_text = 'garden light ' * 800 + 'end-of-prompt'
        self.post('edit', **item, positive=long_text)
        short = self.get('list', q='end-of-prompt')['items'][0]
        self.assertLess(len(short['positive']), len(long_text))
        self.assertEqual(self.get('detail', **ref(short))['positive'], long_text)
        cleared = self.post('edit', **item, positive=None, negative=None)
        self.assertEqual(cleared['positive'], 'orchard')
        self.assertEqual(cleared['negative'], 'dust')
        self.assertEqual(raw, hashlib.sha256(self.src.read_bytes()).digest())
        with self.assertRaises(CliError):
            self.post('edit', **item, positive='x' * 32769)

    def test_only_explicit_snapshot_pins_paging_and_revision_invalidates_it(self):
        folders = sys.modules[self.routes['GET', 'list'].__module__].folders
        first = self.get('list', limit=1)
        picture(self.output / 'more.png', 'new arrival')
        with patch.object(folders, '_scan', side_effect=AssertionError('unexpected rescan')):
            page = self.get('list', snapshot=first['snapshot'], offset=1, limit=1)
        self.assertEqual((page['snapshot'], page['count']), (first['snapshot'], 2))
        self.assertNotEqual(ref(first['items'][0]), ref(page['items'][0]))
        fresh = self.get('list', offset=1, limit=1)
        self.assertNotEqual(fresh['snapshot'], first['snapshot'])
        self.assertEqual((fresh['count'], folders.latest_snapshot()), (3, fresh['snapshot']))
        self.assertEqual(self.post('batch', action='recycle', items=[ref(fresh['items'][0])])['success'], 1)
        self.assertIsNone(folders.latest_snapshot())
        with self.assertRaises(CliError) as error:
            self.get('list', snapshot=fresh['snapshot'])
        self.assertEqual(error.exception.code, 'stale')
        self.assertEqual(self.get('list')['count'], 2)

    def test_tree_signature_invalidation_and_old_schema_migration(self):
        folders = sys.modules[self.routes['GET', 'list'].__module__].folders
        first = self.get('list', kind='image')
        self.assertIsNotNone(folders.latest_snapshot())
        # 只删除媒体文件、不改 revision：文件树签名变化必须让自动 latest 失效，显式快照仍固定。
        self.src.unlink()
        self.assertIsNone(folders.latest_snapshot())
        self.assertEqual(self.get('list', kind='image', snapshot=first['snapshot'])['count'], 1)
        fresh = self.get('list', kind='image')
        self.assertEqual(fresh['count'], 0)
        self.assertNotEqual(fresh['snapshot'], first['snapshot'])
        # 旧库缺少 tree_signature 列时应自动补齐。
        with tempfile.TemporaryDirectory(dir=HOME) as tmp:
            db_path = Path(tmp) / 'old.sqlite3'
            with closing(sqlite_util.connect(db_path, timeout=5.0)) as db:
                db.row_factory = sqlite3.Row
                db.executescript(
                    "CREATE TABLE gallery_snapshots(snapshot_id TEXT PRIMARY KEY, scope TEXT NOT NULL, "
                    "signature TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0, "
                    "created_ns INTEGER NOT NULL, expires_ns INTEGER NOT NULL);")
                folders._schema(db)
                cols = {row[1] for row in db.execute('PRAGMA table_info(gallery_snapshots)')}
                self.assertIn('tree_signature', cols)

    def test_reconciled_move_invalidates_prior_snapshot(self):
        folders = sys.modules[self.routes['GET', 'list'].__module__].folders
        original = self.get('list', kind='image')
        move = folders._move_no_replace

        def interrupted(*args):
            move(*args)
            raise OSError('after rename')

        with patch.object(folders, '_move_no_replace', side_effect=interrupted):
            result = self.post('batch', action='recycle', items=[ref(original['items'][0])])
        self.assertEqual(result['failed'], 1)
        self.assertFalse(self.src.exists())
        self.assertEqual(self.get('trash')['count'], 1)
        self.assertIsNone(folders.latest_snapshot())
        with self.assertRaises(CliError) as error:
            self.get('list', snapshot=original['snapshot'])
        self.assertEqual(error.exception.code, 'stale')
        self.assertEqual(self.get('list', kind='image')['count'], 0)

    def test_streaming_scan_publishes_only_complete_results(self):
        folders = sys.modules[self.routes['GET', 'list'].__module__].folders
        scan = folders._scan

        def stream(*args, **kwargs):
            for row in scan(*args, **kwargs):
                yield row
                row.clear()  # A streaming consumer must have consumed the row already.

        with patch.object(folders, '_scan', stream):
            first = self.get('list')
        self.assertEqual(first['count'], 2)

        def interrupted(*args, **kwargs):
            yield next(scan(*args, **kwargs))
            raise OSError('scan interrupted')

        with patch.object(folders, '_scan', interrupted), self.assertRaises(CliError):
            folders.snapshot()
        self.assertEqual(folders.latest_snapshot(), first['snapshot'])
        with patch.object(folders, '_scan', side_effect=AssertionError('unexpected rescan')):
            self.assertEqual(self.get('list')['snapshot'], first['snapshot'])
        self.assertEqual(self.get('list', snapshot=first['snapshot'])['count'], 2)

    def test_pending_counts_actual_versions_and_drains_on_same_page(self):
        shelf = sys.modules[self.routes['GET', 'list'].__module__]
        for i in range(132):
            picture(self.output / f'plain-{i:03d}.png', 'lake')
        # Exclude the video. A pre-parsed item outside the requested page must not
        # be counted just because it was not returned in that page.
        self.get('list', file='plain-131.png')
        with shelf._INDEX:
            page = self.get('list', kind='image', limit=3)
        self.assertEqual((page['count'], page['pending']), (133, 132))
        with patch.object(shelf.metadata, 'inspect_media', wraps=shelf.metadata.inspect_media) as inspect:
            for i in range(12):
                before = page['pending']
                if not before:
                    break
                token = {'snapshot': page['snapshot']} if i % 2 == 0 else {}
                page = self.get('list', kind='image', limit=3, **token)
                self.assertEqual(len(page['items']), 3)
                self.assertTrue(0 < before - page['pending'] <= 64)
                self.assertEqual(page['pending'], 132 - inspect.call_count)
            self.assertEqual(page['pending'], 0)
            self.assertEqual(self.get('list', kind='image', offset=100, limit=3)['pending'], 0)
            self.assertEqual(inspect.call_count, 132)
        with shelf._INDEX, patch.object(shelf, 'PARSER_VERSION', shelf.PARSER_VERSION + 1):
            self.assertEqual(self.get('list', kind='image', limit=3)['pending'], 133)

    def test_filtered_pending_progresses_outside_page_and_respects_filters(self):
        shelf = sys.modules[self.routes['GET', 'list'].__module__]
        paths = [self.output / f'fav-{i:03d}.png' for i in range(70)]
        for path in paths:
            picture(path, 'apricot')
        gallery.save_fav([str(path) for path in paths])
        with shelf._INDEX:
            first = self.get('list', fav=1, limit=2)
        self.assertEqual((first['count'], first['pending']), (70, 70))
        page = first
        for _ in range(10):
            if not page['pending']:
                break
            previous = page['pending']
            page = self.get('list', fav=1, limit=2, snapshot=first['snapshot'])
            self.assertLess(page['pending'], previous)
            self.assertEqual((page['count'], len(page['items'])), (70, 2))
        self.assertEqual(page['pending'], 0)
        with shelf._INDEX:
            self.assertEqual(self.get('list', snapshot=first['snapshot'])['pending'], 2)
            text = self.get('list', q='no such prompt', kind='image', snapshot=first['snapshot'])
            self.assertEqual((text['count'], text['pending']), (0, 1))
        done = self.get('list', q='orchard', kind='image', snapshot=first['snapshot'])
        self.assertEqual((done['count'], done['pending']), (1, 0))

    def test_bounded_index_handles_repeated_reads(self):
        for i in range(132):
            picture(self.output / f'item-{i:03d}.png', 'evening blossom')
        page = self.get('list', kind='image', limit=12)
        self.assertEqual(page['count'], 133)
        self.assertGreater(page['pending'], 0)
        for _ in range(10):
            if not page['pending']:
                break
            page = self.get('list', kind='image', q='blossom', limit=12)
        self.assertEqual(page['pending'], 0)
        self.assertEqual(page['count'], 132)
        ids = lambda r: {(x['scope'], x['relative']) for x in r['items']}
        later = self.get('list', kind='image', q='blossom', offset=12, limit=12)
        self.assertFalse(ids(page) & ids(later))
        self.assertEqual(len(ids(later)), 12)
        picture(self.output / 'item-050.png', 'a changed record')
        self.assertEqual(self.get('list', q='changed record')['count'], 1)
        self.assertEqual(self.get('list', q='blossom')['count'], 131)

    def test_saved_overrides_survive_enrichment_and_absent_annotations(self):
        row = ref(self.first())
        original = plugins.call_capability

        def partial(name, payload, plugin):
            if name.startswith('annotations.'):
                self.assertEqual(plugin, 'annotations')
                raise CliError('capability_not_found', 'disabled')
            return original(name, payload, plugin)

        with patch.object(plugins, 'call_capability', side_effect=partial):
            saved = self.post('edit', **row, positive='manual with plugin off')
            self.assertFalse(saved['annotations'])
            self.assertEqual(saved['auto']['positive'], 'orchard')
            self.assertEqual(self.get('list', q='manual with plugin off')['count'], 1)
            self.assertEqual(self.post('batch', action='tags', items=[row], tags=['blue'])['failed'], 1)
            self.assertEqual(self.post('batch', action='favorite', items=[row], enabled=True)['success'], 1)
        self.assertTrue(self.get('detail', **row)['annotations'])
        self.assertEqual(self.get('detail', **row)['positive'], 'manual with plugin off')

    def test_transient_read_failure_is_retried_and_handle_mismatch_rejected(self):
        module = sys.modules[self.routes['GET', 'list'].__module__]
        with patch.object(module.metadata, 'inspect_media', side_effect=PermissionError('busy')):
            page = self.get('list', kind='image')
            self.assertEqual(page['pending'], 1)
            row = ref(page['items'][0])
        unrelated = self.output.stat()
        # Substitute the actual open handle's identity, not the pathname check.
        with patch.object(module.metadata.os, 'fstat', return_value=unrelated):
            with self.assertRaises(CliError) as err:
                self.get('detail', **row)
            self.assertEqual(err.exception.code, 'version_conflict')
        self.assertEqual(self.get('detail', **row)['positive'], 'orchard')
        self.assertEqual(self.get('list', kind='image')['pending'], 0)

    def test_manual_video_and_invalid_actions(self):
        row = self.get('list', kind='video')['items'][0]
        self.assertNotIn('thumb', row)
        self.post('edit', **ref(row), positive='video-only keyword')
        self.assertEqual(self.get('list', q='video-only')['count'], 1)
        self.assertEqual(self.get('list', q='video-only', kind='image')['count'], 0)
        self.assertFalse(self.post('batch', action='favorite', items=[ref(row)], enabled='false')['success'])
        with self.assertRaises(CliError):
            self.get('thumb', **ref(row))
        with self.assertRaises(CliError):
            self.get('list', limit=0)

    def test_stale_version_is_not_a_write_target(self):
        stale = ref(self.first())
        self.post('edit', **stale, positive='before')
        picture(self.src, 'different file')
        with self.assertRaises(CliError):
            self.post('edit', **stale, positive='after')
        with self.assertRaises(CliError):
            self.get('thumb', **stale)
        self.assertEqual(self.first()['positive'], 'different file')
        for action in ['recycle', 'favorite', 'tags']:
            result = self.post('batch', action=action, items=[stale], tags=['updated'], enabled=True)
            self.assertEqual(result['failed'], 1)
        self.assertTrue(self.src.is_file())

    def test_batch_partial_failure_and_restoration(self):
        item = ref(self.first())
        self.post('edit', **item, positive='edited')
        bad = dict(item, relative='../night/a.png')
        result = self.post('batch', action='recycle', items=[bad, item])
        self.assertEqual([r['ok'] for r in result['results']], [False, True])
        self.assertFalse(self.src.exists())
        row = self.get('trash')['items'][0]
        self.assertEqual(row['relative'], 'night/a.png')
        self.assertEqual(self.get('list', kind='image')['count'], 0)
        self.assertEqual(self.post('batch', action='restore', items=[ref(row)])['success'], 1)
        self.assertTrue(self.src.exists())
        self.assertEqual(self.first()['positive'], 'edited')
        self.assertEqual(self.post('batch', action='restore', items=[ref(row)])['failed'], 1)
        self.assertEqual(self.get('trash')['count'], 0)

    def test_thumbnail_and_tag_search(self):
        row = ref(self.first())
        with patch.object(Image, 'open', wraps=Image.open) as decode:
            status, headers, blob = self.get('thumb', **row)
            self.assertEqual(self.get('thumb', **row)[2], blob)
            self.assertEqual(decode.call_count, 1)
        self.assertEqual((status, headers['Content-Type'], blob[8:12]), (200, 'image/webp', b'WEBP'))
        for mode, names in [('add', ['灯光', 'Blue']), ('remove', ['灯光'])]:
            result = self.post('batch', action='tags', items=[row], tags=names, mode=mode)
            self.assertEqual(result['success'], 1)
        self.assertEqual(self.get('list', q='BLUE')['count'], 1)
        self.assertEqual(self.get('list', tag='灯光')['count'], 0)
        self.assertEqual(self.get('list', tag='blue')['items'][0]['tags'], ['Blue'])
        self.post('batch', action='tags', items=[row], mode='set', tags=[])
        self.assertEqual(self.get('list', q='blue')['count'], 0)
        with self.assertRaises(CliError):
            self.post('batch', action='favorite', items=[row] * 101, enabled=True)
        with self.assertRaises(CliError):
            self.post('batch', action='purge', items=[row])


if __name__ == '__main__':
    unittest.main()
