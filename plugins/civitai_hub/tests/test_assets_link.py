"""Offline integration against the real API 2 bus and an isolated synthetic intake index."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'py'), str(ROOT / 'plugins'), str(ROOT / 'plugins' / 'intake')]
from agentbridge import plugins
from agentbridge.output import CliError
from civitai_hub import assets, normalize
from intake_core import api, resources


class AssetLinkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.state, self.store = root / 'intake', root / 'hub'
        self.state.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(
            ('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_', 'COMFY'))}
        env.update(dict.fromkeys(('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TMP', 'TEMP', 'TMPDIR'), str(root)))
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('unexpected network')))
        self.enterContext(patch('socket.getaddrinfo', side_effect=AssertionError('unexpected DNS')))
        self.enterContext(patch.multiple(api, _STATE_DIR=self.state, _VAULT_ROOT=self.state, _STANDALONE=True))
        self.enterContext(patch.multiple(api.libs, _ACTIVE_VAULT=self.state, _ACTIVE_SETTINGS={}))
        self.enterContext(patch.object(plugins.config, 'state_dir', return_value=root))
        self.enterContext(plugins.request_context('admin', '127.0.0.1'))
        (self.state / 'library-registry.json').write_text(json.dumps([
            dict(id='p', name='Words', type='prompt-json', path='legacy/p.json', default=True),
            dict(id='s', name='Art', type='style-md', path='legacy/s'),
            dict(id='off', name='Off', type='style-md', path='legacy/off', enabled=False),
        ]), encoding='utf8')
        ctx = plugins.PluginContext('intake', self.state, {'api': 2})
        resources.routes(ctx)
        self.providers = [ctx]
        self.enterContext(patch.object(plugins, 'discover', return_value=self.providers))
        self.calls = self.enterContext(patch.object(plugins, 'call_capability', wraps=plugins.call_capability))
        self.image = normalize.image(dict(id=23, username='artist', postId=19, modelId=9, modelVersionId=6,
            width=512, height=768, meta=dict(prompt='Private words <lora:Wash:0:-0.25>', negativePrompt='fog',
                                            seed=2**64 - 1, Model='base')), 'civitai.red')
        self.body = dict(image_ticket='synthetic-ticket', targets=['p', 's'], tags=['water'], slug='Paper', confirm=True)

    def save(self, **overrides):
        return assets.contribute(dict(self.body, **overrides), self.image, self.store)

    def tearDown(self):
        for call in self.calls.call_args_list:
            self.assertEqual(call.kwargs, {'plugin': 'intake'})
            self.assertIn(call.args[0], ('asset.libraries', 'asset.source', 'asset.contribute', 'asset.list'))
        self.assertFalse((self.state / 'legacy').exists())
        self.assertFalse((self.state / 'uploads').exists())

    def test_lists_and_candidates_only_return_names(self):
        self.assertEqual(assets.libraries(), {'libraries': [
            dict(id='p', name='Words', type='prompt-json', enabled=True),
            dict(id='s', name='Art', type='style-md', enabled=True)]})
        saved = self.save()
        self.save(targets=['p'])
        page = assets.styles(dict(q='wash', offset=0, limit=10))
        self.assertEqual(page['items'], [dict(id=saved['id'], scope=page['scope'], name='Paper')])
        self.assertEqual(assets.style_candidates(dict(asset_id=saved['id'], scope=page['scope'])),
                         {'items': [dict(name='Paper', type='style'), dict(name='Wash', type='lora')]})
        self.assertNotIn('Private words', str(page))
        self.assertFalse(self.store.joinpath('originals').exists())

    def test_no_caption_model_path_or_url_fallback(self):
        names = ['a\\b', 'C:profile', '/home/private', 'folder/file', 'https://example.invalid', '<hidden>',
                 'multi\nline', 'OK', 'ok']
        saved = self.save(slug='dir/file', targets=['s'], fields=dict(positive='private', model='model-private',
                          groups=[{'loras': [dict(name=name) for name in names]}]))
        page = assets.styles({})
        self.assertNotIn('dir/file', str(page))
        self.assertEqual(assets.style_candidates(dict(asset_id=saved['id'], scope=page['scope'])),
                         {'items': [dict(name='OK', type='lora')]})

    def test_sink_projection_round_trip_and_deduplication(self):
        receipt = self.save()
        self.assertFalse(receipt['duplicate'] or receipt['has_original'] or receipt['preview_ready'])
        self.assertTrue(receipt['source_record']['saved'])
        payload, = [c.args[1] for c in self.calls.call_args_list if c.args[0] == 'asset.contribute']
        self.assertEqual(payload, dict(self.image['fields'], targets=['p', 's'], tags=['water'], slug='Paper'))
        item = resources.source(dict(id=receipt['id']))
        self.assertEqual(item['style']['source'], 'text')
        self.assertEqual(item['prompt']['sampler']['seed_text'], '18446744073709551615')
        self.assertEqual(item['style']['groups'][0]['loras'][0],
                         dict(name='Wash', model_weight=0, clip_weight=-0.25, active=True))
        again = self.save(tags=['more'])
        self.assertTrue(again['duplicate'] and again['source_record']['duplicate'])
        self.assertEqual(receipt['source_record']['id'], again['source_record']['id'])
        self.image['id'] = self.image['source']['image_id'] = 24
        other = self.save()
        self.assertTrue(other['duplicate'])
        self.assertFalse(other['source_record']['duplicate'])
        with closing(sqlite3.connect(self.store / 'source_records.sqlite3')) as db:
            rows = db.execute('SELECT scope,asset_id,site,image_id,model_id,version_id,post_id,username '
                              'FROM source_records ORDER BY id').fetchall()
            self.assertEqual(rows, [(item['scope'], receipt['id'], 'civitai.red', n, 9, 6, 19, 'artist') for n in (23, 24)])
            self.assertNotRegex(str(list(db.iterdump())), 'Private words|synthetic-ticket|negativePrompt')

    def test_explicit_fields_and_style_only(self):
        fields = dict(positive='', model={'name': 'named', 'model_id': 88}, sampler={'seed_text': '0'},
                      groups=[{'loras': [dict(name='Ink', model_weight=0.9, clip_weight=0, active=True)]}])
        with self.assertRaises(CliError):
            self.save(targets=['p'], fields=fields)
        self.assertFalse(self.store.exists())
        key = self.save(targets=['s'], fields=fields)['id']
        source = resources.source({'id': key})
        self.assertIsNone(source['prompt'])
        self.assertEqual(source['style']['model'], 'named')
        self.assertEqual(source['style']['sampler']['seed_text'], '0')
        self.assertEqual(source['style']['groups'], fields['groups'])
        self.assertEqual(source['style']['positive'], '')
        with self.assertRaises(CliError):
            self.save(fields={})

    def test_explicit_consent_and_projection(self):
        for change in (dict(confirm=False), dict(confirm=1), dict(image_ticket=''), dict(targets=[]),
                       dict(targets=['off']), dict(targets=['style']), dict(targets=['p', 'off']),
                       dict(source='other'), dict(image_b64='raw'), dict(fields={'source': 'bad'}),
                       dict(fields={'sampler': {'source': 'bad'}}), dict(fields={'groups': [{'loras': [
                           {'name': 'test', 'version_id': 3}]}]})):
            with self.subTest(change=change), self.assertRaises(CliError):
                self.save(**change)
        self.image['source']['image_id'] = 24
        with self.assertRaises(CliError):
            self.save()
        self.assertNotIn('asset.contribute', [c.args[0] for c in self.calls.call_args_list])
        self.assertFalse(self.store.exists())

    def test_reject_stale_scope_and_non_style(self):
        key = self.save(targets=['p'])['id']
        scope = assets.styles({})['scope']
        for body in [dict(asset_id=key), dict(asset_id=True, scope=scope), dict(asset_id=key, scope=scope),
                     dict(asset_id=key, scope='wrong'), dict(asset_id=key, scope=scope, name='forged')]:
            with self.subTest(body=body), self.assertRaises(CliError):
                assets.style_candidates(body)
        for body in [{'limit': False}, {'offset': -1}, {'trash': True}, {'q': 1}]:
            with self.assertRaises(CliError):
                assets.styles(body)

    def test_missing_provider_and_permissions(self):
        for role, host in [('viewer', 'localhost'), ('admin', '192.0.2.1')]:
            with plugins.request_context(role, host), self.assertRaises(CliError) as err:
                self.save()
            self.assertEqual(err.exception.code, 'forbidden')
        self.providers.clear()
        with self.assertRaises(CliError) as err:
            self.save()
        self.assertEqual(err.exception.code, 'unavailable')
        self.assertFalse(self.store.exists())

    def test_source_failure_does_not_replay_sink_or_hide_receipt(self):
        self.store.write_bytes(b'not a directory')
        receipt = self.save()
        self.assertFalse(receipt['source_record']['saved'])
        self.assertEqual(receipt['source_record']['error'], 'source_record_failed')
        self.assertEqual(resources.source({'id': receipt['id']})['style']['slug'], 'Paper')
        self.assertEqual(sum(c.args[0] == 'asset.contribute' for c in self.calls.call_args_list), 1)


if __name__ == '__main__':
    unittest.main()
