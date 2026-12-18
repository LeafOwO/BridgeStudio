"""Isolated release-profile integration checks. No live ComfyUI, old home or user images."""
import base64
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import source_release


def picture(n=1):
    def chunk(key, body):
        return struct.pack('>I', len(body)) + key + body + struct.pack('>I', zlib.crc32(key + body))
    params = (f'orchard {n}, <lora:Ink{n}:0.75:0.5>\nNegative prompt: dust {n}\n'
              f'Steps: 12, Sampler: Euler, CFG scale: 6, Seed: {n}, Size: 480x320, Model: Sample')
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>2I5B', 480, 320, 8, 2, 0, 0, 0)) +
            chunk(b'tEXt', b'parameters\0' + params.encode()) +
            chunk(b'IDAT', zlib.compress((b'\0' + bytes([n, 12, 40]) * 480) * 320)) + chunk(b'IEND', b''))


class Rebuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='bridge-rebuild-')
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name)
        cls.app = cls.base / 'app'
        for path, content in source_release.collect().items():
            target = cls.app / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        for key in list(os.environ):
            if key.startswith(('INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_', 'AGENT_BRIDGE_')):
                del os.environ[key]
        os.environ.update(AGENT_BRIDGE_ROOT=str(cls.app), AGENT_BRIDGE_HOME=str(cls.app))
        sys.path[:0] = [str(cls.app / 'py'), str(cls.app / 'web')]
        from agentbridge import plugins
        cls.plugins = plugins

    def setUp(self):
        home = tempfile.TemporaryDirectory(dir=self.base)
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.state = self.home / '.state' / 'intake'
        from agentbridge import config
        os.environ['AGENT_BRIDGE_HOME'] = str(self.home)
        # Keep framework resolution inside the synthetic home, even with cached config.
        override = patch.object(config, 'data_root', return_value=self.home)
        override.start()
        self.addCleanup(override.stop)
        ctx = self.plugins.request_context('admin', '127.0.0.1')
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.plugins.discover(refresh=True)
        self.assertEqual(self.plugins.errors(), [])
        self.routes = {(m, p): h for m, p, h in self.plugins.all_routes()}

    def call(self, path, body=None, **query):
        handler = self.routes['GET' if body is None else 'POST', '/api/' + path]
        return self.plugins.call_route(handler, {k: [str(v)] for k, v in query.items()}, body or {})

    def scan(self, n=1):
        return self.call('intake/scan', {'name': 'image.png', 'data_b64': base64.b64encode(picture(n)).decode()})

    def save(self, n=1, **opts):
        return self.call('intake/import', {'upload': self.scan(n)['upload'], 'targets': ['prompt', 'style'], **opts})

    def test_version_is_read_only(self):
        dest = self.base / 'untouched'
        subprocess.run([sys.executable, '-I', '-B', str(self.app / 'py/main.py'), '--version'],
                       env=dict(os.environ, AGENT_BRIDGE_HOME=str(dest)), check=True, capture_output=True)
        self.assertFalse(dest.exists())

    def test_conflict(self):
        ctx = self.plugins.PluginContext('demo', self.app / 'plugins' / 'demo', {'api': 2})
        with self.assertRaises(ValueError):
            ctx.register_route('POST', '/api/intake/import', lambda: None)
        ctx.register_route('GET', '/api/demo/items', lambda: [])
        with self.assertRaises(ValueError):
            ctx.register_route('GET', '/api/demo/items', lambda: [])

    def test_first_run_and_legacy(self):
        self.assertFalse(any(p.is_dir() for p in self.base.iterdir() if p not in (self.app, self.home)))
        result = self.save()
        self.assertEqual([row['ok'] for row in result['results']], [True, True])
        path = self.state / 'libraries/prompts/prompts.json'
        self.assertIn('orchard 1', json.loads(path.read_text(encoding='utf-8-sig'))[0]['p'])
        imported = self.call('extractor/v1/import', {'path': str(path), 'dry_run': False})
        self.assertEqual(imported['added'], 1)

    def test_offline_status_on_http_error(self):
        import agentbridge_plugin_extractor as extractor
        with patch.object(extractor, '_comfy_cache', {}), patch.object(extractor.ComfyClient, 'probe', return_value=None):
            self.assertFalse(extractor._comfy_up())

    def test_ephemeral_scan_and_direct_import(self):
        body = {'data_b64': base64.b64encode(picture(7)).decode(), 'temporary': True}
        before = set(self.state.rglob('*'))
        info = self.call('intake/scan', body)
        self.assertTrue(info['ok'])
        self.assertNotIn('upload', info)
        self.assertEqual(info['sampler']['seed_text'], '7')
        self.assertEqual(set(self.state.rglob('*')), before)
        for kind in ('prompt', 'style'):
            data = self.call('intake/import', dict(body, targets=[kind]))
            self.assertEqual(data['asset']['sha256'], info['content_id'])
            self.assertTrue(data['results'][0]['ok'])
        self.assertFalse(list(self.state.glob('ingest-*')))
        self.assertFalse(list((self.state / 'uploads').iterdir()))
        self.assertEqual(len(list(self.state.rglob('*.png'))), 1)
        self.assertEqual(len(self.call('intake/assets')['items']), 1)

    def test_cached_upload_thumbnail(self):
        from intake_core import thumbs
        info = self.scan(12)
        self.assertTrue(info['upload'])
        try:
            thumbs.pillow_image()
        except ImportError:
            self.assertFalse(info['thumb_url'])
            return
        from urllib.parse import parse_qs, urlsplit
        link = urlsplit(info['thumb_url'])
        self.assertEqual(link.path, '/api/intake/thumb')
        digest = parse_qs(link.query)['h'][0]
        self.assertRegex(digest, '^[0-9a-f]{40}$')
        self.assertEqual(self.call('intake/thumb', h=digest)[2][8:12], b'WEBP')

    def test_style_uses_indexed_preview(self):
        from intake_core.errors import CliError
        saved = self.call('intake/import', {'data_b64': base64.b64encode(picture(14)).decode(),
                                            'targets': ['style'], 'slug': 'studio-test'})['asset']
        item, = self.call('intake/styles')['items']
        digest = saved['sha256']
        self.assertFalse(list(self.state.rglob('*.jpg')))
        self.assertFalse(list((self.state / 'thumbs').rglob('*.webp')))
        self.assertEqual(item['thumb_url'], '/api/intake/thumb?h=' + digest)
        if saved['preview_ready']:
            self.assertEqual(self.call('intake/thumb', h=digest)[2],
                             self.call('intake/assets/preview', id=saved['id'])[2])
        self.call('intake/assets', {'action': 'trash', 'id': saved['id']})
        with self.assertRaises(CliError):
            self.call('intake/thumb', h=digest)
        self.call('intake/settings', {'asset_root': 'second-index'})
        self.save(15)
        with self.assertRaises(CliError):
            self.call('intake/thumb', h=digest)

    def test_index_lifecycle(self):
        dest = self.home / 'custom'
        self.call('intake/settings', {'asset_root': str(dest), 'legacy_write': False,
                                     'preview_dir': str(self.home / 'mini')})
        self.assertTrue(self.scan()['ok'])
        self.assertFalse(list(dest.rglob('*.sqlite3')))
        a = self.save(tags=['Ink'], targets=['prompt'])['asset']
        self.assertFalse(self.call('intake/assets', id=a['id'])['style'])
        b = self.save(tags=['sky'], targets=['style'])['asset']
        self.assertEqual(a['id'], b['id'])
        self.assertTrue(b['duplicate'])
        self.assertEqual(len(list((dest / 'originals').rglob('*.png'))), 1)
        self.assertFalse(list(self.state.rglob('*.jpg')))
        self.assertTrue((dest / 'index/assets.sqlite3').exists())
        hit = self.call('intake/assets', tag='ink', q='orchard')['items'][0]
        self.assertEqual(hit['id'], a['id'])
        self.assertEqual(self.call('intake/assets/facets')['tags'], ['ink', 'sky'])
        self.assertTrue(self.call('intake/assets/lookup', sha256=a['sha256'])['items'])
        data = self.call('intake/assets', id=a['id'])
        self.assertNotIn('storage_key', str(data))
        self.assertEqual(data['style']['groups'][0]['loras'][0]['clip_weight'], 0.5)
        from intake_core import thumbs
        try:
            image = thumbs.pillow_image()
        except ImportError:
            self.assertFalse(hit['preview_ready'])
        else:
            import io
            code, headers, raw = self.call('intake/assets/preview', id=a['id'])
            self.assertEqual(code, 200)
            with image.open(io.BytesIO(raw)) as thumb:
                self.assertEqual(thumb.size, (160, 107))
            self.assertEqual(len(list((self.home / 'mini').rglob('*.webp'))), 1)
        self.call('intake/assets', {'action': 'trash', 'id': a['id']})
        self.assertEqual(self.call('intake/assets')['items'], [])
        self.assertEqual(len(self.call('intake/assets', trash='1')['items']), 1)
        self.call('intake/assets', {'action': 'restore', 'id': a['id']})
        self.assertEqual(len(self.call('intake/assets')['items']), 1)
        from agentbridge.output import CliError
        with self.assertRaises(CliError):
            self.call('intake/settings', {'original_image_dir': str(dest / 'move')})

    def test_same_node_lora_sync_respects_explicit_text(self):
        from agentbridge import registry
        graph = {'1': {'class_type': 'Combined', 'inputs': {'text': 'initial'}}}
        text = {'key': 'prompt', 'node': '1', 'input': 'text', 'type': 'text'}
        stack = {'key': 'stack', 'node': '1', 'input': 'loras', 'type': 'loras'}
        spec = {'id': 'combined', 'fields': [text, stack]}
        params = {'prompt': 'orchard', 'stack': [{'name': 'Ink', 'strength': 0.75, 'clipStrength': 0}]}
        for values in (params, dict(reversed(list(params.items())))):
            result = registry.apply_values(graph, spec, values)['1']['inputs']
            self.assertEqual(result['text'], 'orchard')
            self.assertEqual(float(result['loras']['__value__'][0]['clipStrength']), 0)
        spec['fields'] = [stack]
        result = registry.apply_values(graph, spec, {'stack': params['stack']})
        self.assertIn('<lora:Ink:', result['1']['inputs']['text'])

    def test_random_mix(self):
        from agentbridge import registry
        from agentbridge.output import CliError
        from agentbridge.services import run_api
        self.call('intake/settings', {'legacy_write': False})
        self.assertEqual(len(self.call('extractor/v1/mix/sources')['libraries']), 2)
        self.save(1, tags=['garden'])
        self.save(2, tags=['garden'])
        spec = {'id': 'mock', 'prompt_slot': 'text', 'fields': [
            {'key': key, 'type': kind, 'node': '1', 'input': key if key != 'stack' else 'loras'}
            for key, kind in [('text', 'text'), ('negative', 'text'), ('stack', 'loras'), ('seed', 'seed'), ('steps', 'int')]]}
        from agentbridge_plugin_extractor.mix import _fields
        for word in ('水彩', '油画'):
            pair = _fields(spec, {'positive': 'flower'}, {'positive': word}, 1)
            self.assertEqual(pair['text'], 'flower, ' + word)
        self.assertEqual(_fields(spec, {'positive': 'sky'}, {'positive': 'sky'}, 1)['text'], 'sky')
        options = {'workflow': 'mock', 'count': 4, 'unique': True, 'prompt_tag': 'garden', 'seed': '42'}
        preview = 'extractor/v1/mix/preview'
        send = 'extractor/v1/mix/submit'
        graph = {'1': {'class_type': 'Example', 'inputs': {}},
                 '2': {'class_type': 'CheckpointLoaderSimple', 'inputs': {'ckpt_name': 'Sample.safetensors'}}}
        info = {'Example': {'input': {'required': {'loras': ['LORA_STACK']}}},
                'LoraLoader': {'input': {'required': {'lora_name': [['Ink1.safetensors', 'Ink2.safetensors']]}}},
                'CheckpointLoaderSimple': {'input': {'required': {'ckpt_name': [['Sample.safetensors']]}}}}
        with patch.object(registry, 'get', return_value=spec), patch.object(registry, 'load_graph', return_value=graph), \
                patch.object(run_api, 'ComfyClient') as client, patch.object(run_api, 'submit') as submit:
            client.return_value.alive.return_value = True
            client.return_value.object_info_for.return_value = info
            batch = self.call(preview, options)
            self.assertEqual(batch['jobs'], self.call(preview, options)['jobs'])
            self.assertEqual(len({(j['prompt_asset'], j['style_asset']) for j in batch['jobs']}), 4)
            for j in batch['jobs']:
                params = j['params']
                self.assertNotIn('<lora:', params['text'])
                self.assertEqual(params['negative'], 'dust ' + str(j['style_asset']))
                self.assertEqual(params['stack'][0]['strength'], 0.75)
                self.assertEqual(params['stack'][0]['clipStrength'], 0.5)
                self.assertEqual(params['steps'], 12)
            with self.assertRaises(CliError):
                self.call(preview, dict(options, count=5))
            ticket = {'preview_id': batch['preview_id']}
            with self.assertRaises(CliError):
                self.call(send, ticket)
            submit.assert_not_called()
            submit.side_effect = [{'prompt_id': 'one'}, CliError('comfy_down', 'offline')]
            sent = self.call(send, dict(ticket, confirm=True))
            self.assertEqual(sent['queued'], 1)
            self.assertEqual(sent['items'][1]['error'], 'comfy_down')
            self.assertEqual(submit.call_count, 2)
            self.assertTrue(submit.call_args.kwargs['validate'])
            with self.assertRaises(CliError):
                self.call(send, dict(ticket, confirm=True))
            spec['fields'] = [f for f in spec['fields'] if f['key'] != 'stack']
            with self.assertRaisesRegex(CliError, 'LoRA'):
                self.call(preview, options)


if __name__ == '__main__':
    unittest.main()
