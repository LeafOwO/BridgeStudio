"""Isolated Studio HTTP, capability bus, and public-source contracts. No real network services."""
from __future__ import annotations

import base64
import hashlib
import io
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
from agentbridge import config, plugins
from agentbridge.services import lora, studio_edits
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
                        'https://' + 'u:p@example.org/a', 'https://example.org/#key']:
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
        return self.wait_job(self.request(name, body)['job'])

    def wait_job(self, key):
        for _ in range(200):
            job = self.request('job', {'job': key})
            if job['state'] != 'running':
                self.assertEqual(job['state'], 'done', job)
                return job['result']
            time.sleep(.015)
        self.fail('job timed out')

    def test_lab_archive(self):
        stack = [dict(name='a.safetensors', strength=.4, clipStrength=0),
                 dict(name='b.safetensors', strength=.6, clipStrength=1)]
        row = dict(job='job-1', recipe=stack, scene='人像', effects=['柔和'], star=True,
                   label='L1', seed='18446744073709551615', workflow='ink', summary='')
        body = dict(instance='default', record=row, revision=0)
        self.request('record', body, viewer=True, expected=403)
        self.request('record', dict(body, record=dict(row, prompt='private')), expected=400)
        saved = self.request('record', body)
        self.assertEqual(self.request('record', body), saved)
        self.request('record', dict(body, record=dict(row, scene='风景')), expected=400)
        for job, recipe in [('reverse', stack[::-1]), ('one', stack[:1]),
                            ('weight', [dict(stack[0], strength=.5), stack[1]])]:
            self.request('record', dict(body, record=dict(row, job=job, recipe=recipe)))
        page = self.request('records', dict(recipe=stack, q='柔和'))
        self.assertEqual(page['total'], 3)
        self.assertEqual(sum(r['exact'] for r in page['items']), 1)
        self.assertEqual(page['stats'], [dict(scene='人像', effect='柔和', count=1, total=1)])
        self.assertEqual(self.request('records', dict(q='a.safetensors'))['total'], 4)
        self.request('record', dict(body, revision=1, record=dict(row, star=False)))
        self.assertEqual(self.request('records', dict(recipe=stack, favorite=True))['total'], 2)

    def test_experiment_archive_without_loras_and_guarded_reproduction(self):
        plan = dict(workflow='xy', params=dict(seed='18446744073709551615', positive='test prompt'),
                    axes=[dict(kind='steps', key='steps', values=[10,20])])
        experiment = dict(plan=plan, row=1, hashes=['a'*64,'b'*64])
        row = dict(job='job-xy', recipe=[], scene='', effects=[], star=False, label='步数 20',
                   seed=plan['params']['seed'], workflow='xy', summary='', experiment=experiment)
        body = dict(instance='default', record=row, revision=0)
        for bad in [dict(experiment, row=2), dict(experiment, hashes=['xyz']),
                    dict(experiment, plan=dict(plan, workflow='other')),
                    dict(experiment, plan=dict(plan, params={'image':'/private/image.png'}))]:
            self.request('record', dict(body,record=dict(row,experiment=bad)), expected=400)
        self.assertEqual(self.request('record', body), {'instance':'default','revision':1})
        found = self.request('records', dict(q='job-xy'))['items']
        self.assertEqual(found[0]['record'],row)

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

    def test_background_scan_is_shared_and_tracks_the_configured_root(self):
        self.request('scan', {'background': 1}, expected=400)
        base = HOME / 'local-library'
        first, second = base / 'first', base / 'comfy' / 'models' / 'loras'
        first.mkdir(parents=True)
        second.mkdir(parents=True)
        model = first / 'ink.safetensors'
        model.write_bytes(BLOB)
        model.with_suffix('.metadata.json').write_text('{"model_name":"Wash"}', encoding='utf8')
        started, release = threading.Event(), threading.Event()
        read = lora._read_meta

        def hold(*args, **kwargs):
            started.set()
            if not release.wait(5):
                raise AssertionError('scan was never released')
            return read(*args, **kwargs)

        cfg = dict(config.load(), data_dir=str(base), comfy_lora_dir=str(first))
        with patch.object(config, 'load', return_value=cfg):
            self.assertTrue(self.request('status')['configured'])
            self.assertEqual(self.request('list', {})['total'], 0)
            with patch.object(lora, '_read_meta', side_effect=hold):
                job = self.request('scan', {'background': True})
                try:
                    self.assertTrue(started.wait(5))
                    self.assertEqual(self.request('scan', {}), job)
                    self.assertEqual(self.request('list', {})['total'], 0)
                finally:
                    release.set()
                result = self.wait_job(job['job'])
            self.assertTrue(result['changed'])
            self.assertEqual(self.request('scan', {'background': True}), job)
            self.assertEqual(self.request('list', {'q': 'wash'})['revision'], result['revision'])
            self.request('edit', {'id': SHA, 'favorite': True})
            model.rename(first / 'moved.safetensors')
            updated = self.complete('scan', {})
            self.assertNotEqual(updated['revision'], result['revision'])
            self.assertEqual(self.request('list', {'favorite': True})['items'][0]['rel'], 'moved.safetensors')
            cfg.update(comfy_lora_dir=' ', comfy_dir=str(base / 'comfy'))
            self.assertEqual(self.request('list', {})['total'], 0)
            self.assertEqual(self.request('job', job, expected=400), 'stale')
            (second / 'other.safetensors').write_bytes(BLOB)
            second_scan = self.complete('scan', {'background': True})
            self.assertNotEqual(second_scan['revision'], result['revision'])
            self.assertEqual(self.request('list', {})['items'][0]['rel'], 'other.safetensors')
            cfg['comfy_lora_dir'] = str(first)
            page = self.request('list', {})
            self.assertEqual((page['revision'], page['items'][0]['rel']), (updated['revision'], 'moved.safetensors'))

    def upload(self):
        uid = self.request('begin', {'name': 'ink.safetensors', 'size': len(BLOB)})['upload']
        for offset in range(0, len(BLOB), 80):
            data = base64.b64encode(BLOB[offset:offset+80]).decode()
            self.request('chunk', dict(upload=uid, offset=offset, data=data))
        done = self.complete('finish', {'upload': uid})
        self.assertEqual(done['id'], SHA)
        return uid, done['duplicate']

    def test_staged_civitai_preview_install_sidecars_and_reuse(self):
        from PIL import Image
        root = HOME / 'incoming' / 'models'
        (root / 'Krea2' / 'nested').mkdir(parents=True)
        (root / 'recipes').mkdir()
        cfg = dict(config.load(), data_dir=str(root.parent), comfy_lora_dir=str(root))
        response = dict(id=123, modelId=456, baseModel='Krea 2', trainedWords=['ink, wash', 'WASH'],
                        model=dict(name='Ink', tags=['style']), files=[{'hashes': {'SHA256': SHA.upper()}}],
                        images=[dict(type='video', url='https://image.civitai.com/a.mp4'),
                                dict(nsfw='None', nsfwLevel=1, url='https://image.civitai.com/cdn/ink.png')])
        image = io.BytesIO()
        Image.new('RGB', (640, 800), 'teal').save(image, 'PNG')
        with patch.object(config, 'load', return_value=cfg), \
                patch('agentbridge_plugin_lora_hub.sites._get', return_value=response) as get, \
                patch('agentbridge_plugin_civitai_hub.media._download', return_value=(image.getvalue(), 'PNG')) as fetch:
            uid, duplicate = self.upload()
            self.assertFalse(duplicate)
            get.assert_not_called()
            data = dict(upload=uid, id=SHA)
            match = self.complete('enrich', data)
            self.assertEqual(match['folder'], 'Krea2')
            self.assertTrue(match['image'].startswith('data:image/webp;base64,'), match.get('warning'))
            self.assertEqual(get.call_args.args, ('https://civitai.com/api/v1/model-versions/by-hash/' + SHA,))
            self.assertEqual(fetch.call_args.args[0], '/cdn/ink.png')
            self.assertFalse(list(root.rglob('*.safetensors')))
            op = dict(data, folder=match['folder'], ticket=match['ticket'], confirm=True)
            stale = self.request('install', dict(op, ticket='obsolete'))
            self.assertEqual(self.wait_job_error(stale)['code'], 'stale')
            self.request('install', dict(op, confirm=False), expected=400)
            result = self.complete('install', op)
            model = root / result['rel']
            self.assertEqual(model.read_bytes(), BLOB)
            self.assertFalse(model.with_suffix('.txt').exists())
            version = json.loads(model.with_suffix('.civitai.info').read_text(encoding='utf8'))
            primary = next(item for item in version['files'] if item.get('primary'))
            self.assertEqual(primary['hashes']['SHA256'], SHA.upper())
            self.assertEqual((primary['name'], primary['sizeKB'] * 1024), (model.name, len(BLOB)))
            self.assertEqual(version['trainedWords'], ['ink', 'wash'])
            linked = studio_edits.lookup_triggers({'names': [result['rel']]})
            self.assertEqual(linked['items'], [dict(words=['ink', 'wash'])])
            with Image.open(model.with_suffix('.preview.webp')) as cover:
                self.assertEqual(max(cover.size), 512)
            self.complete('scan', {})
            row = self.request('list', dict(q='wash', category='Krea2'))['items'][0]
            self.assertEqual((row['base_model'], row['model_id'], row['version_id']), ('Krea 2', 456, 123))
            self.assertEqual(row['sources'][0]['matched_by'], 'sha256')
            self.assertIn('image/webp', self.request('preview', dict(id=SHA, large=True))['image'])
            second, duplicate = self.upload()
            self.assertTrue(duplicate)
            self.assertTrue(self.complete('install', dict(op, upload=second, ticket=''))['duplicate'])
            self.assertEqual(len(list(root.rglob('*.safetensors'))), 1)

    def wait_job_error(self, job):
        for _ in range(200):
            data = self.request('job', job)
            if data['state'] != 'running':
                self.assertEqual(data['state'], 'error', data)
                return data['error']
            time.sleep(.015)
        self.fail('job timed out')

    def test_offline_install_uses_header_preserves_selection_and_cancels(self):
        root = HOME / 'offline' / 'models'
        (root / 'MOSS Image').mkdir(parents=True)
        cfg = dict(config.load(), data_dir=str(root.parent), comfy_lora_dir=str(root))
        header = json.loads(BLOB[8:-8])
        header['__metadata__'] = {'modelspec.architecture':'MOSS-Image', 'modelspec.trigger_phrase':'wash, WASH',
                                  'ss_sd_model_name':str(HOME)}
        raw = json.dumps(header).encode()
        blob = struct.pack('<Q', len(raw)) + raw + BLOB[-8:]
        with patch.object(config, 'load', return_value=cfg), \
                patch('agentbridge_plugin_lora_hub.sites._get', return_value={'modelId':42,'id':123,'files':[]}):
            for cancel in (True, False):
                upload = self.request('begin', dict(name='ink.safetensors', size=len(blob)))
                self.request('chunk', dict(upload, offset=0, data=base64.b64encode(blob).decode()))
                done = self.complete('finish', upload)
                self.assertEqual((done['folder'], done['words'], done['folders']), ('MOSS Image', ['wash'], ['MOSS Image']))
                args = dict(upload, id=done['id'])
                job = self.request('enrich', args)
                self.assertEqual(self.wait_job_error(job)['code'], 'missing')
                if cancel:
                    self.request('cancel', upload)
                    self.assertFalse(list(root.rglob('*.part')))
                else:
                    self.complete('install', dict(args, folder='manual', confirm=True))
            self.complete('scan', {})
            row = self.request('list', dict(q='wash'))['items'][0]
            self.assertEqual((row['rel'], row['sources']), ('manual/ink.safetensors', []))
            self.assertFalse(list(root.rglob('*.txt')))
            model = root / row['rel']
            meta = json.loads(model.with_suffix('.metadata.json').read_text(encoding='utf8'))
            self.assertEqual((meta['sha256'], meta['size'], meta['file_name']), (done['id'], len(blob), 'ink'))
            self.assertFalse(meta['from_civitai'])
            self.assertEqual(meta['civitai']['trainedWords'], ['wash'])
            linked = studio_edits.lookup_triggers({'names': [row['rel']]})
            self.assertEqual(linked['items'], [dict(words=['wash'])])

    def test_stale_sidecar_blocks_publication_but_allows_retry_in_new_folder(self):
        root = HOME / 'conflict' / 'models'
        root.mkdir(parents=True)
        cfg = dict(config.load(), data_dir=str(root.parent), comfy_lora_dir=str(root))
        response = dict(id=123, modelId=456, baseModel='Flux.1', trainedWords=['new'],
                        files=[{'hashes': {'SHA256': SHA.upper()}}])
        with patch.object(config, 'load', return_value=cfg), \
                patch('agentbridge_plugin_lora_hub.sites._get', return_value=response):
            uid, _ = self.upload()
            data = dict(upload=uid, id=SHA)
            match = self.complete('enrich', data)
            args = dict(data, confirm=True, ticket=match['ticket'])
            for suffix, old in [('.metadata.json', dict(sha256='a' * 64, files=response['files'], trainedWords=['old'])),
                                ('.civitai.info', dict(files=[dict(hashes={'SHA256': 'B' * 64})])),
                                ('.json', dict(civitai=dict(files=[dict(hashes={'SHA256': 'C' * 64})])))]:
                target = root / ('ink' + suffix)
                target.write_text(json.dumps(old))
                error = self.wait_job_error(self.request('install', args))
                self.assertEqual(error['code'], 'busy')
                self.assertIn(suffix, error['message'])
                self.assertFalse((root / 'ink.safetensors').exists())
                self.assertEqual(json.loads(target.read_bytes()), old)
                target.unlink()
            done = self.complete('install', dict(args, folder='fresh'))
            self.complete('scan', {})
            self.assertEqual(self.request('list', {})['items'][0]['words'], ['new'])
            self.assertEqual(studio_edits.lookup_triggers({'names': [done['rel']]})['items'], [dict(words=['new'])])

    def test_install_uses_only_confirmed_match_and_preserves_siblings(self):
        root = HOME / 'staged' / 'models'
        root.mkdir(parents=True)
        cfg = dict(config.load(), data_dir=str(root.parent), comfy_lora_dir=str(root))
        response = dict(id=123, modelId=456, baseModel='Other', trainedWords=['ignored'],
                        files=[{'hashes': {'SHA256': SHA}}])
        with patch.object(config, 'load', return_value=cfg), \
                patch('agentbridge_plugin_lora_hub.sites._get', return_value=response):
            uid, _ = self.upload()
            data = dict(upload=uid, id=SHA)
            match = self.complete('enrich', data)
            self.assertEqual(match['source']['base_model'], '')
            (root / 'ink.txt').write_text('ordinary notes')
            self.complete('install', dict(data, confirm=True))
            self.assertFalse((root / 'ink.civitai.info').exists())
            self.assertEqual((root / 'ink.txt').read_text(), 'ordinary notes')
            self.assertFalse(lora._read_meta(root / 'ink.safetensors')['trigger_words'])
            self.assertFalse(self.request('list', {})['items'][0]['sources'])

            other = root.parent / 'other'
            other.mkdir()
            cfg['comfy_lora_dir'] = str(other)
            old = other / 'ink.civitai.info'
            old.write_text('{}')
            data['upload'], _ = self.upload()
            match = self.complete('enrich', data)
            result = self.complete('install', dict(data, ticket=match['ticket'], confirm=True))
            self.assertIn('.civitai.info', result['warnings'][0])
            self.assertEqual(old.read_text(), '{}')
            self.assertFalse(list(other.rglob('*.part')))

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
        library = HOME / 'vault' / 'synthetic'
        library.mkdir(parents=True)
        registry.write_text(json.dumps([{'id': 's', 'type': 'style-md', 'path': str(library)}]), encoding='utf8')
        from PIL import Image
        image = io.BytesIO()
        Image.new('RGB', (220, 240), 'teal').save(image, 'PNG')
        source = dict(image_b64=base64.b64encode(image.getvalue()).decode(), targets=['s'], positive='ink demo', negative='', model='', slug='水彩', keep_original=False,
                      groups=[{'loras': [dict(name='alternate', model_weight=.6, clip_weight=0, active=True)]}])
        with plugins.request_context('admin', '127.0.0.1'):
            libraries = plugins.call_capability('asset.libraries', {}, plugin='intake')['result']['libraries']
            self.assertIn('s', [lib['id'] for lib in libraries if lib['enabled']])
            key = plugins.call_capability('asset.contribute', source, plugin='intake')['result']['id']
        style = next(it for it in self.request('styles', {})['items'] if it['id'] == key)
        self.assertTrue(style['preview'])
        http = HTTPConnection('127.0.0.1', self.port, timeout=5)
        self.addCleanup(http.close)
        http.request('GET', f"/api/intake/assets/preview?id={key}&scope={style['scope']}",
                     headers={'Authorization': 'Bearer ' + self.admin})
        preview = http.getresponse()
        self.assertEqual(preview.status, 200)
        with Image.open(io.BytesIO(preview.read())) as thumb:
            self.assertLessEqual(max(thumb.size), 160)
        before = self.request('style', {'asset_id': key})['groups'][0]['items'][0]
        self.assertEqual(before['error'], 'missing')
        stale = dict(asset_id=key, scope='other-library')
        self.assertEqual(self.request('style', stale, expected=404), 'not_found')
        binding = dict(name='alternate', id=SHA, confirm=True)
        self.assertEqual(self.request('bind', dict(stale, **binding), expected=404), 'not_found')
        self.request('bind', dict(binding, asset_id=key, scope=style['scope']))
        item = self.request('style', {'asset_id': key})['groups'][0]['items'][0]
        self.assertTrue(item['bound'])
        resolved = self.request('resolve', dict(items=[dict(id=item['id'], active=False, strength=item['model_weight'],
                                                         clipStrength=item['clip_weight'])]))
        self.assertFalse(resolved['submitted'])
        self.assertEqual(resolved['items'], [dict(name='青墨/ink.safetensors', strength=.6, clipStrength=0, active=False)])

        self.check_recorder_import()

    def check_recorder_import(self):
        from PIL import Image, PngImagePlugin
        from agentbridge import registry
        from agentbridge.services import lora
        routes = {(method, path): h for method, path, h in plugins.all_routes()}

        def post(path, **body):
            return plugins.call_route(routes['POST', '/api/' + path], {}, body)

        tags = ['<lora:ink:-0.3333:0>', '<lora:boost:1>', '<lora:ink:0.333:0.3335>']
        record = dict(v=1, moss=[dict(tag=tag, fixed=i == 1) for i, tag in enumerate(tags)],
                      k2=[dict(tag='<lora:ink:0.5:-0.2>', fixed=False)])
        meta = PngImagePlugin.PngInfo()
        meta.add_text('bridge_style', json.dumps(record))
        image = io.BytesIO()
        Image.new('RGB', (64, 64), 'blue').save(image, 'PNG', pnginfo=meta)
        encoded = base64.b64encode(image.getvalue()).decode()
        with plugins.request_context('admin', '127.0.0.1'), patch('agentbridge.services.lora.scan_loras', return_value=[]):
            scan = post('intake/scan', data_b64=encoded, temporary=True)
            self.assertEqual(scan['bridge_style']['moss'], tags[0] + ' ' + tags[2])
            self.assertEqual([g['stage'] for g in scan['groups']], ['moss', 'k2'])
            saved = post('intake/import', data_b64=encoded, targets=['s'])
            self.assertTrue(saved['results'][0]['ok'], saved['results'])
            key = saved['asset']['id']
            self.assertEqual(post('intake/import', data_b64=encoded, targets=['s'])['asset']['id'], key)
            archive, = plugins.call_route(routes['GET', '/api/intake/styles'], {})['items']
            self.assertEqual([g['stage'] for g in archive['groups']], ['moss', 'k2'])
            with patch.object(registry, 'get', return_value=dict(id='demo', fields=[])):
                recipe = post('style/from_archive', title='MB', workflow='demo', loras=archive['groups'][0]['loras'])
                self.assertEqual(recipe['lora_count'], 2)
                stack = registry.parse_lora_specs(scan['bridge_style']['moss'])
                for ordered, expected in ((stack, ['MB']), (stack[::-1], [])):
                    with patch.object(lora, 'current_stack', return_value=(ordered, 'graph')):
                        styles = plugins.call_route(routes['GET', '/api/style/list'], {'wf': ['demo']})
                        self.assertEqual(styles['current']['demo'], expected)
        groups = self.request('style', {'asset_id': key})['groups']
        self.assertEqual([g['stage'] for g in groups], ['moss', 'k2'])
        self.assertEqual(groups[1]['items'][0]['clip_weight'], -.2)
        rows = groups[0]['items']
        self.assertEqual([r['id'] for r in rows], [SHA, SHA])
        stack = self.request('resolve', dict(items=[dict(id=r['id'], strength=r['model_weight'],
                                                        clipStrength=r['clip_weight']) for r in rows]))
        self.assertFalse(stack['submitted'])
        self.assertEqual([(e['strength'], e['clipStrength']) for e in stack['items']], [(-.3333, 0), (.333, .3335)])

    def test_missing_provider_and_invalid_combinations(self):
        with patch.object(plugins, 'call_capability', side_effect=CliError('capability_not_found', 'offline')):
            self.assertEqual(self.request('styles', {}, expected=400), 'unavailable')
            self.assertIn('items', self.request('list', {}))
        for items in ([], [{'name': '../outside'}], [None], [{}] * 129):
            self.request('resolve', {'items': items}, expected=400)


if __name__ == '__main__':
    unittest.main()
