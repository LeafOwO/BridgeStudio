"""统一归库验收。仅在临时状态目录使用合成图和独立注册表。"""
import base64
import hashlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(HERE), str(ROOT / 'plugins' / 'intake')]
from test_intake_paths import picture, SEED
from intake_core import api, assets, inspect_media, resources
from intake_core.contribution import contribute
from intake_core.errors import CliError

# 合成的 2×1 单色无元数据 WebP；mock 用例无需 Pillow。
PREVIEW = 'UklGRh4AAABXRUJQVlA4TBEAAAAvAQAAAAdQquZUuf+BiOh/AAA='
RAW = picture(7)
ENCODED = base64.b64encode(RAW).decode('ascii')


def review(**options):
    data = dict(positive='远山', negative='fog', groups=[], model='base', sampler={'seed_text': str(SEED)},
                size=[640, 512], slug='纸纹', tags=['Ink'], targets=['p'], keep_original=False)
    return dict(data, **options)


def checked(metadata=True):
    return dict(has_metadata=metadata, preview_b64=PREVIEW, positive='图片内的原词', negative='',
                model='', sampler={}, size=[], groups=[], source='a1111' if metadata else 'none')


class ContributionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(
            ('INTAKE_', 'AGENT_BRIDGE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_', 'COMFY'))}
        env.update({k: tmp.name for k in ('HOME', 'USERPROFILE', 'TEMP', 'TMP', 'TMPDIR', 'APPDATA', 'LOCALAPPDATA')})
        for context in (patch.dict(os.environ, env, clear=True),
                        patch.multiple(api, _STATE_DIR=self.home, _VAULT_ROOT=self.home, _STANDALONE=True)):
            context.start()
            self.addCleanup(context.stop)
        self.registry = self.home / 'library-registry.json'
        self.registry.write_text(json.dumps([
            dict(id='p', type='prompt-json', path='legacy/p.json'),
            dict(id='p2', type='prompt-json', path='legacy/p2.json'),
            dict(id='s', type='style-md', path='legacy/styles'),
            dict(id='off', type='style-md', path='legacy/off', enabled=False),
        ]), encoding='utf8')
        self.addCleanup(self.assertFalse, (self.home / 'legacy').exists())
        self.addCleanup(self.assertFalse, (self.home / 'uploads').exists())

    def test_local_admin_only_and_projection(self):
        ctx = Mock()
        resources.routes(ctx)
        caps = {call.args[0]: call for call in ctx.register_capability.call_args_list}
        for name in ('asset.inspect', 'asset.contribute'):
            cap = caps[name]
            self.assertEqual(cap.kwargs['scope'], 'local')
            self.assertTrue(cap.kwargs['admin_only'])
            result = {'positive': '/literal'}
            self.assertIs(cap.kwargs['public'](result), result)
        inspected = caps['asset.inspect'].args[1]({'text': '/literal', 'manual': True})
        self.assertEqual(inspected['positive'], '/literal')
        self.assertEqual(list(self.home.iterdir()), [self.registry])
        self.assertFalse(caps['asset.contribute'].args[1](review())['duplicate'])

    def test_library_choices_and_contribute_never_read_history(self):
        ctx = Mock()
        resources.routes(ctx)
        handlers = {c.args[0]: c.args[1] for c in ctx.register_capability.call_args_list}
        history = self.home / 'imports.jsonl'
        history.write_text(json.dumps({'ts': 'yesterday', 'targets': ['s', 'off', 'p'],
                                       'results': [{'target': k, 'ok': True} for k in ('p', 'off', 's')]}),
                           encoding='utf8')
        with patch.object(api.importer, 'last_import_targets', side_effect=AssertionError('读取了导入历史')) as read:
            choices = handlers['asset.libraries']({})
            self.assertEqual(set(choices), {'libraries'})
            self.assertEqual([item['id'] for item in choices['libraries']], ['p', 'p2', 's', 'off'])
            for item in choices['libraries']:
                self.assertEqual(set(item), {'id', 'name', 'type', 'enabled', 'default'})
            self.assertFalse(choices['libraries'][-1]['enabled'])
            self.assertFalse(handlers['asset.contribute'](review(targets=['p', 's']))['duplicate'])
            with self.assertRaises(CliError):
                handlers['asset.contribute'](review(targets=['off']))
            read.assert_not_called()
        # 旧页面和节点仍应拿到上次成功目标、时间和默认值，且过滤掉停用库。
        brief = api.libraries()
        full = api.libraries({'full': ['1']})
        self.assertEqual(brief['libraries'], choices['libraries'])
        self.assertTrue(all('path' in item for item in full['libraries']))
        for result in (brief, full):
            self.assertEqual(result['last_targets'], ['s', 'p'])
            self.assertEqual(result['last_import_at'], 'yesterday')
            self.assertEqual(result['defaults'], {'prompt-json': 'p', 'style-md': 's'})

    def test_missing_vault_retains_legacy_hint_and_absolute_choices(self):
        self.registry.write_text(json.dumps([
            dict(id='external', type='prompt-json', path=str(self.home / 'external.json'), external=True),
            dict(id='relative', type='style-md', path='legacy/styles'),
        ]), encoding='utf8')
        with patch.object(api, 'vault_of', side_effect=CliError('vault_not_found')):
            legacy = api.libraries_data(brief=True)
            self.assertEqual(legacy['hint'], 'vault_not_found')
            self.assertEqual((legacy['last_targets'], legacy['last_import_at']), ([], ''))
            self.assertEqual([item['id'] for item in legacy['libraries']], ['external'])
            with patch.object(api.importer, 'last_import_targets', side_effect=AssertionError):
                self.assertEqual(api.library_options(), legacy['libraries'])

    def test_facade_patch_forwarding_and_old_imports(self):
        from intake_core import api_catalog, api_ingest, libraries
        sentinel = object()
        with patch.object(api, "_scan_meta", sentinel):
            self.assertIs(api_ingest._scan_meta, sentinel)
        with patch.object(api, "collect_styles", sentinel):
            self.assertIs(api_catalog.collect_styles, sentinel)
        with patch.object(api, "_read_limited", sentinel):
            self.assertIs(api_catalog._read_limited, sentinel)
        self.assertTrue(hasattr(libraries, "CliError") and hasattr(libraries, "resolve_within"))

    def test_prompt_text_lifecycle(self):
        with patch.object(inspect_media, 'inspect_media', side_effect=AssertionError):
            result = contribute(review())
        key = result['id']
        self.assertEqual(result, dict(id=key, duplicate=False, has_original=False,
                                      preview_ready=False, legacy_status='disabled'))
        record = resources.get({'id': [str(key)]})
        self.assertEqual(record['kind'], 'text')
        self.assertIsNone(record['canonical_role'])
        self.assertIsNone(record['style'])
        self.assertEqual(record['variants'], [])
        self.assertEqual(record['prompt']['sampler'], {'seed': SEED, 'seed_text': str(SEED)})
        self.assertEqual(resources.list_items(dict(q='base', tag='ink'))['items'][0]['id'], key)
        for handler in (resources.original, resources.preview):
            with self.assertRaises(CliError) as error:
                handler({'id': [str(key)]})
            self.assertEqual(error.exception.code, 'not_found')
        self.assertEqual(resources.source(dict(kind='prompt', collection='p'))['ids'], [key])
        self.assertEqual(resources.source(dict(kind='style'))['ids'], [])
        resources.change(dict(action='tags', id=key, tags=['Sky']))
        self.assertEqual(resources.source(dict(kind='prompt', tag='sky'))['ids'], [key])
        resources.change(dict(action='trash', id=key))
        self.assertEqual(resources.source(dict(kind='prompt'))['ids'], [])
        self.assertEqual(resources.list_items({'trash': True})['items'][0]['id'], key)
        with self.assertRaises(CliError) as error:
            contribute(review())
        self.assertEqual(error.exception.code, 'asset_deleted')
        resources.change(dict(action='restore', id=key))
        self.assertEqual(contribute(review())['id'], key)

    def test_style_only_and_combined(self):
        groups = [{'loras': [dict(name='Wash', model_weight=0, clip_weight=-0.2, active=True),
                             dict(name='Muted', model_weight=0.6, clip_weight=0, active=False)]}]
        params = review(positive='', negative='', groups=groups, targets=['s'])
        style = contribute(params)['id']
        self.assertIsNone(resources.source({'id': style})['prompt'])
        self.assertEqual(resources.source({'id': style})['style']['groups'], groups)
        self.assertEqual(resources.list_items({'q': 'wash'})['items'][0]['id'], style)
        both = contribute(review(groups=groups, targets=['s', 'p']))['id']
        self.assertEqual(resources.source(dict(kind='prompt', collection='p'))['ids'], [both])
        self.assertEqual(resources.source(dict(kind='style', collection='s'))['ids'], [style, both])
        item = resources.source({'id': both})
        self.assertEqual(item['style']['slug'], '纸纹')
        self.assertEqual(item['prompt']['positive'], '远山')
        self.assertEqual(item['collections'], ['p', 's'])
        self.assertNotIn('variants', item)

    def test_prompt_target_requires_text_after_lora_removal(self):
        groups = [{'loras': [{'name': 'Ink', 'active': True}]}]
        for targets in (['p'], ['s', 'p2']):
            for positive, stack in [('', []), ('', groups), (' ,，\n', []),
                                    ('<LoRA:Ink:1>, ，\n<lora:Wash:0:0.5>', groups)]:
                with self.subTest(targets=targets, positive=positive, stack=stack):
                    with self.assertRaises(CliError) as error:
                        contribute(review(positive=positive, negative='fog', groups=stack, targets=targets))
                    self.assertEqual(error.exception.code, 'bad_param')
                    self.assertIn('提示词库', error.exception.message)
        self.assertEqual(list(self.home.iterdir()), [self.registry])
        original = '<LoRA:Ink:1>, 远山，<lora:Wash:0:0.5>'
        payload = review(positive=original, groups=groups, targets=['p', 's'])
        result = contribute(payload)
        item = resources.source({'id': result['id']})
        self.assertEqual(item['prompt']['positive'], original)
        self.assertEqual(item['style']['positive'], original)
        self.assertEqual(contribute(dict(payload, targets=['s', 'p'])), dict(result, duplicate=True))

    def test_style_needs_text_or_an_active_lora(self):
        muted = [{'loras': [{'name': 'Muted', 'active': False}]}]
        for positive, groups in [('', []), ('', muted), ('<lora:Ink:1>', []), ('<lora:Muted:1>', muted)]:
            with self.subTest(positive=positive, groups=groups), self.assertRaises(CliError) as error:
                contribute(review(positive=positive, negative='fog', groups=groups, targets=['s']))
            self.assertEqual(error.exception.code, 'bad_param')
            self.assertIn('画风库', error.exception.message)
        self.assertEqual(list(self.home.iterdir()), [self.registry])
        text = contribute(review(positive='水墨', groups=muted, targets=['s']))
        self.assertEqual(resources.source({'id': text['id']})['style']['positive'], '水墨')

    def test_lora_only_idempotency_trash_and_restore(self):
        groups = [{'loras': [{'name': 'Muted', 'active': False}]},
                  {'loras': [{'name': 'Ink', 'model_weight': 0, 'clip_weight': 0, 'active': True}]}]
        payload = review(positive='', negative='', groups=groups, targets=['s'])
        first = contribute(payload)
        key = first['id']
        self.assertFalse(first['duplicate'])
        self.assertEqual(contribute(dict(payload, tags=['Paper'])), dict(first, duplicate=True))
        self.assertEqual(resources.source({'id': key})['tags'], ['ink', 'paper'])
        self.assertEqual(resources.source({'kind': 'prompt'})['ids'], [])
        resources.change(dict(action='trash', id=key))
        with self.assertRaises(CliError) as error:
            contribute(dict(payload, tags=['Rejected']))
        self.assertEqual(error.exception.code, 'asset_deleted')
        self.assertEqual(resources.source({'kind': 'style'})['ids'], [])
        self.assertEqual([r['id'] for r in resources.list_items({'trash': True})['items']], [key])
        resources.change(dict(action='restore', id=key))
        self.assertEqual(contribute(payload), dict(first, duplicate=True))
        self.assertEqual(resources.source({'kind': 'style'})['ids'], [key])
        self.assertEqual(resources.source({'id': key})['tags'], ['ink', 'paper'])

    def test_never_stage_unapproved_bytes(self):
        for metadata, keep in ((False, True), (True, False)):
            with self.subTest(metadata=metadata, keep=keep),                  patch.object(inspect_media, 'inspect_media', return_value=checked(metadata)) as inspect,                  patch.object(assets, '_stage', wraps=assets._stage) as stage:
                payload = review(image_b64=ENCODED, keep_original=keep)
                result = contribute(payload)
                inspect.assert_called_once_with({'image_b64': ENCODED})
                self.assertEqual([c.args[0] for c in stage.call_args_list], [base64.b64decode(PREVIEW)])
                self.assertFalse(result['has_original'])
                self.assertTrue(result['preview_ready'])
                key = result['id']
                self.assertTrue(contribute(payload)['duplicate'])
                query = {'id': [str(key)]}
                self.assertEqual(resources.preview(query)[2], base64.b64decode(PREVIEW))
                self.assertEqual(resources.get(query)['canonical_role'], 'preview')
                with self.assertRaises(CliError):
                    resources.original(query)
                item = resources.get(query)
                self.assertEqual([v['role'] for v in item['variants']], ['preview'])
                self.assertNotIn('storage_key', item['variants'][0])
                self.assertEqual(item['prompt']['positive'], payload['positive'])
                self.assertEqual(resources.list_items({'q': '远山'})['items'][0]['id'], key)
        self.assertEqual(list((self.home / 'originals').iterdir()), [])
        self.assertEqual(len(list((self.home / 'previews').rglob('*.webp'))), 1)
        for file in self.home.rglob('*'):
            if file.is_file():
                stored = file.read_bytes()
                self.assertNotIn(RAW, stored)
                self.assertNotIn(ENCODED.encode(), stored)

    def test_exif_pedometer_note_never_keeps_original(self):
        from PIL import Image
        note = 'Afternoon walk at the park\nSteps: 8724'
        for fmt in ('JPEG', 'WEBP'):
            with self.subTest(fmt=fmt):
                exif = Image.Exif()
                exif[0x9286] = b'ASCII\0\0\0' + note.encode('ascii')
                out = io.BytesIO()
                with Image.new('RGB', (320, 160), 'green') as image:
                    image.save(out, fmt, exif=exif)
                raw = out.getvalue()
                with Image.open(io.BytesIO(raw)) as image:
                    self.assertEqual(image.getexif()[0x9286], exif[0x9286])
                encoded = base64.b64encode(raw).decode('ascii')
                with patch.object(assets, '_stage', wraps=assets._stage) as stage:
                    result = contribute(review(image_b64=encoded, keep_original=True))
                self.assertFalse(result['has_original'])
                self.assertTrue(result['preview_ready'])
                query = {'id': [str(result['id'])]}
                item = resources.get(query)
                self.assertEqual([v['role'] for v in item['variants']], ['preview'])
                self.assertEqual(item['prompt']['positive'], '远山')
                with self.assertRaises(CliError) as error:
                    resources.original(query)
                self.assertEqual(error.exception.code, 'not_found')
                thumb = resources.preview(query)[2]
                self.assertEqual([c.args[0] for c in stage.call_args_list], [thumb])
                with Image.open(io.BytesIO(thumb)) as decoded:
                    self.assertEqual((decoded.format, decoded.size), ('WEBP', (160, 80)))
                    self.assertFalse(decoded.getexif())
                self.assertEqual(resources.open_index().lookup(hashlib.sha256(raw).hexdigest()), [])
                self.assertEqual(list((self.home / 'originals').iterdir()), [])
                for path in self.home.rglob('*'):
                    if path.is_file():
                        stored = path.read_bytes()
                        self.assertNotIn(note.encode('ascii'), stored)
                        self.assertNotIn(encoded.encode('ascii'), stored)

    def test_original_conflicts_and_retry(self):
        payload = review(image_b64=ENCODED, keep_original=True, targets=['s', 'p'])
        with patch.object(inspect_media, 'inspect_media', return_value=checked()):
            first = contribute(payload)
            self.assertTrue(first['has_original'] and first['preview_ready'])
            key = first['id']
            self.assertEqual(resources.original({'id': [str(key)]})[2], RAW)
            self.assertEqual(contribute(payload), dict(first, duplicate=True))
            for edits in [dict(positive='改词'), dict(slug='改名'), dict(model='m2'),
                          dict(sampler={'seed': 1}), dict(size=[1, 2]),
                          dict(groups=[{'loras': [{'name': 'ink'}]}])]:
                with self.subTest(edits=edits), self.assertRaises(CliError) as err:
                    contribute(dict(payload, tags=['rejected'], targets=['p2', 's'], **edits))
                self.assertEqual(err.exception.code, 'asset_conflict')
            saved = resources.source({'id': key})
            self.assertEqual(saved['prompt']['positive'], '远山')
            self.assertEqual(saved['tags'], ['ink'])
            self.assertEqual(saved['collections'], ['p', 's'])
            separate = dict(payload, keep_original=False, positive='改词')
            new = contribute(separate)
            self.assertNotEqual(new['id'], key)
            self.assertEqual(contribute(separate), dict(new, duplicate=True))
            self.assertEqual(len(resources.list_items({})['items']), 2)

    def test_existing_v1_image_and_no_schema_rewrite(self):
        idx = resources.open_index()
        old = idx.import_image(RAW, prompt={'positive': '旧词'})
        def schema():
            with closing(sqlite3.connect(idx.database)) as db:
                return (db.execute('PRAGMA user_version').fetchone(),
                        db.execute("SELECT sql FROM sqlite_master WHERE name='assets'").fetchone())
        before = schema()
        contribute(review())
        self.assertEqual(schema(), before)
        payload = review(image_b64=ENCODED, keep_original=True, targets=['p', 's'])
        with patch.object(inspect_media, 'inspect_media', return_value=checked()):
            with self.assertRaises(CliError) as err:
                contribute(payload)
            self.assertEqual(err.exception.code, 'asset_conflict')
            self.assertIsNone(idx.get(old['id'])['style'])
            compatible = dict(payload, positive='旧词', negative='', model='', sampler={}, size=[])
            retry = contribute(compatible)
            self.assertEqual(retry['id'], old['id'])
            self.assertTrue(retry['duplicate'] and retry['preview_ready'])
        item = idx.get(old['id'])
        self.assertEqual(item['prompt'], {'positive': '旧词', 'negative': ''})
        self.assertEqual(item['style']['slug'], '纸纹')
        self.assertEqual(item['canonical_role'], 'original')
        self.assertEqual(idx.lookup(hashlib.sha256(RAW).hexdigest())[0]['asset_id'], old['id'])

    def test_concurrent_text_deduplication(self):
        def send(n):
            return contribute(review(tags=[str(n)], targets=['p' if n % 2 else 'p2']))
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(send, range(5)))
        self.assertEqual(sum(not row['duplicate'] for row in results), 1)
        self.assertEqual(len({row['id'] for row in results}), 1)
        item = resources.source({'id': results[0]['id']})
        self.assertEqual(item['tags'], list('01234'))
        self.assertEqual(item['collections'], ['p', 'p2'])
        self.assertNotEqual(contribute(review(negative='sea'))['id'], item['id'])

    def test_validation_before_write(self):
        for change in [dict(targets=[]), dict(targets=['p', 'off']), dict(targets=['missing']),
                       dict(path='x'), dict(keep_original=1), dict(has_metadata=True),
                       dict(tags=[' ']), dict(tags=['x' * 81]), dict(positive='', negative=''),
                       dict(positive='x' * 16385), dict(sampler={'seed': 1.5}),
                       dict(sampler={'cfg': float('inf')}), dict(size=[2, False]), dict(image_b64='!'),
                       dict(groups=[{'loras': [dict(name='x', active='no')]}]),
                       dict(groups=[{'loras': [dict(name='x', model_weight=float('nan'))]}]),
                       dict(groups=[{'loras': [dict(name='x', path='somewhere')]}])]:
            with self.subTest(change=list(change)), self.assertRaises(CliError):
                contribute(review(**change))
        self.assertEqual(list(self.home.iterdir()), [self.registry])

    def test_rollback_after_publish(self):
        index = resources.open_index()
        publish = index._publish
        def fail(*args):
            publish(*args)
            raise OSError('injected failure')
        with patch.object(index, '_publish', side_effect=fail), self.assertRaises(OSError):
            index.import_text(prompt={'positive': 'x'}, preview=base64.b64decode(PREVIEW), tags=['x'])
        self.assertEqual(index.search(), [])
        self.assertEqual(index.facets()['tags'], [])
        self.assertFalse(any(p.is_file() for p in index.preview_root.rglob('*')))
        self.assertFalse(index.import_text(prompt={'positive': 'x'})['duplicate'])


if __name__ == '__main__':
    unittest.main()
