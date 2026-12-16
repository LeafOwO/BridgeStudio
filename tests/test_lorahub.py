"""Isolated Studio HTTP, capability bus, and public-source contracts. No real network services."""
from __future__ import annotations

import base64
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / f) for f in ('tools', 'web', 'py', 'plugins')]
TEMP = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
unittest.addModuleCleanup(TEMP.cleanup)
HOME = Path(TEMP.name)
for name in list(os.environ):
    if name.startswith(('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_', 'COMFY')):
        del os.environ[name]
os.environ.update(AGENT_BRIDGE_HOME=str(HOME), AGENT_BRIDGE_ROOT=str(ROOT), INTAKE_STATE=str(HOME / 'intake'),
                  INTAKE_REGISTRY=str(HOME / 'intake' / 'library-registry.json'),
                  INTAKE_VAULT=str(HOME / 'vault'), EXTRACTOR_HOME=str(HOME / 'extractor'))
(HOME / 'config.json').write_text('{"lora_manager":false}', encoding='utf8')
from agentbridge import plugins
from agentbridge.output import CliError
from lora_hub import sites
import server


def model():
    tensors = {f'lora_unet_x.lora_{key}.weight': dict(dtype='F32', shape=[1, 1], data_offsets=[start, start + 4])
               for key, start in [('down', 0), ('up', 4)]}
    header = json.dumps(tensors).encode()
    header += b' ' * (-len(header) % 8)
    return struct.pack('<Q', len(header)) + header + struct.pack('<ff', .2, .4)


BLOB = model()
SHA = hashlib.sha256(BLOB).hexdigest()


class Sites(unittest.TestCase):
    def test_match_verified_only(self):
        response = {'id': 124, 'modelId': 42, 'trainedWords': ['ink'], 'model': {'name': 'Wash'},
                    'files': [{'hashes': {'SHA256': SHA.upper()}}]}
        with patch.object(sites, '_get', return_value=response) as get:
            r = sites.match('civitai', SHA)
            self.assertEqual((r['matched_by'], r['words'], r['version_id']), ('sha256', ['ink'], 124))
            self.assertTrue(get.call_args.args[0].endswith(SHA))
            with self.assertRaises(CliError):
                sites.match('civitai', '0' * 64)

    def test_hf_checks_exact_repo_and_file(self):
        repo = 'demo/ink'
        with patch.object(sites, '_get', return_value={'id': repo, 'siblings': [{'lfs': {'sha256': SHA}}]}) as get:
            result = sites.match('huggingface', SHA, 'https://huggingface.co/' + repo)
            self.assertEqual(result['model_id'], repo)
            self.assertEqual(get.call_args.args, ('https://huggingface.co/api/models/demo/ink', {'blobs': 'true'}))
            for url in ['https://other.invalid/demo/ink', 'https://huggingface.co/../x']:
                with self.assertRaises(CliError):
                    sites.match('huggingface', SHA, url)
            self.assertEqual(get.call_count, 1)

    def test_manual_never_fetches(self):
        with patch.object(sites, '_get', side_effect=AssertionError):
            self.assertEqual(sites.match('manual', SHA, 'https://example.org/models/a')['matched_by'], 'manual')
            for url in ['http://example.org/', 'https://127.0.0.1/', 'https://example.org/?key=private',
                        'https://user:pass@' + 'example.org/a', 'https://example.org/#key']:
                with self.assertRaises(CliError):
                    sites.match('manual', SHA, url)

    def test_projected_search_results(self):
        item = dict(name='线稿', id=9, modelVersions=[dict(id=4, trainedWords=['lines'])], private='hidden')
        with patch.object(sites, '_get', return_value={'items': [item]}):
            r = sites.search('civitai', 'ink')['items'][0]
            self.assertEqual(r['url'], 'https://civitai.com/models/9?modelVersionId=4')
            self.assertNotIn('private', r)
        with patch.object(sites, '_get', return_value=[dict(id='ink/blue'), dict(id='../bad')]):
            self.assertEqual(len(sites.search('huggingface', 'blue')['items']), 1)

    def test_no_redirects_or_unbounded_read(self):
        for status, size in [(302, 0), (200, 9 * 1024**2)]:
            with patch('requests.Session') as factory:
                client = factory.return_value.__enter__.return_value
                reply = client.get.return_value.__enter__.return_value
                reply.status_code = status
                reply.headers = {'Content-Length': str(size)}
                with self.assertRaises(CliError):
                    sites.search('civitai', 'ink')
                self.assertFalse(client.get.call_args.kwargs['allow_redirects'])
                self.assertFalse(client.trust_env)
                reply.iter_content.assert_not_called()


class Host(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin, cls.viewer = secrets.token_hex(), secrets.token_hex()
        cls.ctx = {c.plugin_id: c for c in plugins.discover()}
        if 'lora_hub' not in cls.ctx:
            raise AssertionError(plugins.errors())
        handler = type('TestLocal', (server.Handler,), {'tokens': {cls.admin: 'admin', cls.viewer: 'viewer'}})
        service = server.BoundedThreadingHTTPServer(('127.0.0.1', 0), handler)
        cls.addClassCleanup(service.server_close)
        cls.port = service.server_port
        cls.origin = 'http://127.0.0.1:' + str(cls.port)
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(service.shutdown)

    def request(self, name, body=None, *, origin=True, viewer=False, expected=200):
        http = HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            headers = {'Authorization': 'Bearer ' + (self.viewer if viewer else self.admin),
                       'Content-Type': 'application/json'}
            if origin:
                headers['Origin'] = self.origin if origin is True else origin
            # The Origin guard can close the socket before reading a body on Windows.
            payload = None if body is None else (b'' if origin is not True and body == {} else json.dumps(body))
            http.request('GET' if body is None else 'POST', '/api/lora_hub/' + name, payload, headers)
            response = http.getresponse()
            raw = response.read()
            self.assertEqual(response.status, expected, raw[:240])
            data = json.loads(raw)
            self.assertNotIn(str(HOME), str(data))
            return data['data'] if expected == 200 else data['error']['code']
        finally:
            http.close()

    def complete(self, name, body):
        key = self.request(name, body)['job']
        for _ in range(200):
            job = self.request('job', {'job': key})
            if job['state'] != 'running':
                self.assertEqual(job['state'], 'done', job)
                return job['result']
            time.sleep(.015)
        self.fail('job timed out')

    def test_host_contract(self):
        self.assertFalse(plugins.errors())
        self.assertIn('lora_hub', [p['id'] for p in plugins.panels()])
        self.assertEqual([p['plugin'] for p in plugins.capability_providers('lora.inventory')], ['lora'])
        self.assertFalse(self.request('status')['configured'])
        self.assertEqual(self.request('status', viewer=True, expected=403), 'forbidden')
        for origin in (False, 'null', 'http://localhost:1'):
            self.request('scan', {}, origin=origin, expected=403)
        self.request('scan', {'root': 'other'}, expected=400)
        self.request('manager', {'action': 'scan', 'confirm': 1}, expected=400)
        self.request('install', {'confirm': False}, expected=400)
        with plugins.request_context('admin', '203.0.113.12'):
            with self.assertRaises(CliError):
                plugins.call_capability('lorahub.list', {}, plugin='lora_hub')
        with plugins.request_context('viewer', '127.0.0.1'):
            with self.assertRaises(CliError):
                plugins.call_capability('lorahub.resolve', {}, plugin='lora_hub')

    def upload(self):
        uid = self.request('begin', {'name': 'ink.safetensors', 'size': len(BLOB)})['upload']
        for offset in range(0, len(BLOB), 80):
            data = base64.b64encode(BLOB[offset:offset+80]).decode()
            self.request('chunk', dict(upload=uid, offset=offset, data=data))
        done = self.complete('finish', {'upload': uid})
        self.assertEqual(done['id'], SHA)
        return uid, done['duplicate']

    def test_import_style_and_duplicates(self):
        uid, dup = self.upload()
        self.assertFalse(dup)
        self.assertEqual(self.request('list', {})['total'], 0)
        op = dict(upload=uid, id=SHA, folder='青墨', confirm=True)
        bad = self.request('install', dict(op, id='0' * 64))
        for _ in range(100):
            failed = self.request('job', bad)
            if failed['state'] != 'running':
                break
            time.sleep(.01)
        self.assertEqual(failed['error']['code'], 'stale')
        saved = self.complete('install', op)
        self.assertFalse(saved['duplicate'])
        uid, dup = self.upload()
        self.assertTrue(dup)
        original = HOME / '.state' / 'lora_hub' / 'models' / saved['rel']
        original.write_bytes(BLOB[:-4] + struct.pack('<f', 0.9))
        second = dict(op, upload=uid, folder='副本')
        job_id = self.request('install', second)
        for _ in range(100):
            changed = self.request('job', job_id)
            if changed['state'] != 'running':
                break
            time.sleep(.01)
        self.assertEqual(changed['error']['code'], 'stale')
        self.assertEqual(self.request('resolve', {'items': [{'id': SHA}]}, expected=400), 'missing')
        original.write_bytes(BLOB)
        self.assertTrue(self.complete('install', second)['duplicate'])
        self.complete('scan', {})
        self.request('edit', dict(id=SHA, category='水墨', tags=['线稿'], note='小样', favorite=True))
        self.complete('link', dict(id=SHA, provider='manual', url='https://example.org/ink', confirm=True))
        page = self.request('list', {'favorite': True, 'category': '水墨'})
        self.assertEqual(page['total'], 1)
        self.assertEqual(page['items'][0]['locations'], ['青墨/ink.safetensors'])
        self.assertEqual(page['items'][0]['sources'][0]['matched_by'], 'manual')
        self.assertEqual(plugins.call_capability('lorahub.list', {}, plugin='lora_hub')['result']['total'], 1)
        # Create the synthetic style through intake's public capability, not a database write.
        registry = HOME / 'intake' / 'library-registry.json'
        registry.parent.mkdir(exist_ok=True)
        registry.write_text(json.dumps([{'id': 's', 'type': 'style-md', 'path': str(HOME / 'synthetic')}]), encoding='utf8')
        source = dict(targets=['s'], positive='ink demo', negative='', model='', slug='水彩', keep_original=False,
                      groups=[{'loras': [dict(name='alternate', model_weight=.6, clip_weight=0, active=True)]}])
        with plugins.request_context('admin', '127.0.0.1'):
            libraries = plugins.call_capability('asset.libraries', {}, plugin='intake')['result']['libraries']
            self.assertIn('s', [lib['id'] for lib in libraries if lib['enabled']])
            key = plugins.call_capability('asset.contribute', source, plugin='intake')['result']['id']
        self.assertIn(key, [it['id'] for it in self.request('styles', {})['items']])
        before = self.request('style', {'asset_id': key})['groups'][0]['items'][0]
        self.assertEqual(before['error'], 'missing')
        self.request('bind', dict(asset_id=key, name='alternate', id=SHA, confirm=True))
        item = self.request('style', {'asset_id': key})['groups'][0]['items'][0]
        self.assertTrue(item['bound'])
        resolved = self.request('resolve', dict(items=[dict(id=item['id'], active=False, strength=item['model_weight'],
                                                         clipStrength=item['clip_weight'])]))
        self.assertFalse(resolved['submitted'])
        self.assertEqual(resolved['items'], [dict(name='青墨/ink.safetensors', strength=.6, clipStrength=0, active=False)])

    def test_missing_provider_and_invalid_combinations(self):
        with patch.object(plugins, 'call_capability', side_effect=CliError('capability_not_found', 'offline')):
            self.assertEqual(self.request('styles', {}, expected=400), 'unavailable')
            self.assertIn('items', self.request('list', {}))
        for items in ([], [{'name': '../outside'}], [None], [{}] * 129):
            self.request('resolve', {'items': items}, expected=400)


if __name__ == '__main__':
    unittest.main()
