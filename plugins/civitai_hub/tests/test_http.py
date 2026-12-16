"""Real Studio HTTP and plugin bus. All provider responses and queue writes are synthetic."""
from contextlib import contextmanager
from http.client import HTTPConnection
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / part) for part in ('web', 'py', 'plugins', 'tools', 'plugins/civitai_hub/tests')]
TEMP = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
unittest.addModuleCleanup(TEMP.cleanup)
HOME = Path(TEMP.name)
for name in list(os.environ):
    if name.startswith(('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_', 'COMFY')):
        del os.environ[name]
os.environ.update(AGENT_BRIDGE_HOME=str(HOME), AGENT_BRIDGE_ROOT=str(ROOT), INTAKE_STATE=str(HOME / 'intake'),
                  INTAKE_REGISTRY=str(HOME / 'intake' / 'library-registry.json'),
                  INTAKE_VAULT=str(HOME / 'vault'), EXTRACTOR_HOME=str(HOME / 'extractor'))
(HOME / 'config.json').write_text('{"lora_manager":false,"local_auto_login":false}', encoding='utf8')
from agentbridge import plugins, registry
from agentbridge.output import CliError
from agentbridge.services import run_api
import server
from test_buzz import Fake


class HTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin, cls.viewer = secrets.token_hex(), secrets.token_hex()
        cls.ctx = {c.plugin_id: c for c in plugins.discover()}['civitai_hub']
        cls.api = sys.modules[cls.ctx._package]
        handler = type('HubHTTP', (server.Handler,), {'tokens': {cls.admin: 'admin', cls.viewer: 'viewer'}})
        service = server.BoundedThreadingHTTPServer(('127.0.0.1', 0), handler)
        cls.addClassCleanup(service.server_close)
        cls.port = service.server_port
        cls.origin = 'http://127.0.0.1:' + str(cls.port)
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(service.shutdown)

    def setUp(self):
        self.calls, self.key, self.upstream_error = [], secrets.token_hex(16), None
        self.daily = Fake()
        self.enterContext(patch.object(self.api.client, '_https', self.transport))
        self.enterContext(patch.object(self.api.daily, 'BuzzClient', return_value=self.daily))
        self.enterContext(patch('http.client.HTTPSConnection', side_effect=AssertionError('offline only')))
        self.req('settings', {'clear_key': True})

    @contextmanager
    def transport(self, host, path, headers, deadline):
        u = urlsplit(path)
        self.calls.append((host, u.path, parse_qs(u.query), 'Authorization' in headers))
        self.assertNotIn(self.key, path)
        if host != 'civitai.com':
            self.assertNotIn('Authorization', headers)
        if host == 'image.civitai.com':
            buffer = BytesIO()
            Image.new('RGB', (256, 192), 'blue').save(buffer, 'PNG')
            yield 200, {'Content-Type': 'image/png'}, [buffer.getvalue()]
            return
        if host == 'civitai.com' and self.upstream_error:
            yield self.upstream_error, {}, []
            return
        if u.path == '/api/v1/me':
            self.assertEqual(headers['Authorization'], 'Bearer ' + self.key)
            data = dict(id=17, username='Sample', private=self.key)
        elif u.path == '/api/v1/images':
            data = dict(items=[dict(id=22, url='https://image.civitai.com/example/ink.png', modelId=42,
                                    modelVersionIds=[43], baseModel='Test',
                                    meta=dict(prompt='Paper hills <lora:Wash:0.8>', seed=2**64 - 1)),
                               dict(id=23, meta=dict(prompt='Paper bird')), dict(id=24)],
                        metadata=dict(nextCursor='next:123456:789'))
        else:
            self.assertEqual(u.path, '/api/v1/models')
            data = dict(items=[dict(id=42, name='Wash', type='LORA', modelVersions=[{'id': 43}])],
                        metadata=dict(currentPage=1, totalPages=2))
        yield 200, {'Content-Type': 'application/json'}, [json.dumps(data).encode()]

    def req(self, path, body=None, *, role='admin', origin=True, expected=200):
        h = HTTPConnection('127.0.0.1', self.port, timeout=7)
        headers = {'Content-Type': 'application/json'}
        if role:
            headers['Authorization'] = 'Bearer ' + getattr(self, role)
        if origin:
            headers['Origin'] = self.origin if origin is True else origin
        try:
            payload = None if body is None else (json.dumps(body) if origin is True else b'')
            h.request('GET' if body is None else 'POST', '/api/civitai_hub/' + path, payload, headers)
            r = h.getresponse()
            raw = r.read()
            self.assertNotIn(self.key.encode(), raw)
            self.assertNotIn(b'never-return-this', raw)
            self.assertEqual(r.status, expected, raw[:300])
            if r.getheader('Content-Type') == 'image/webp':
                self.assertIn('no-store', r.getheader('Cache-Control'))
                return raw
            data = json.loads(raw)
            return data['data'] if expected == 200 else data['error']['code']
        finally:
            h.close()

    def test_host_contract(self):
        self.assertFalse(plugins.errors())
        for token, local_admin in ((self.admin, True), (self.viewer, False)):
            connection = HTTPConnection('127.0.0.1', self.port, timeout=5)
            try:
                connection.request('GET', '/api/plugins', headers={'Authorization': 'Bearer ' + token})
                result = json.loads(connection.getresponse().read())['data']
                self.assertIs(result['local_admin'], local_admin)
            finally:
                connection.close()
        self.assertIn('civitai_hub', {p['id'] for p in plugins.panels()})
        routes = [(m, p, f) for m, p, f in plugins.all_routes() if p.startswith('/api/civitai_hub/')]
        self.assertEqual(len(routes), 21)
        with plugins.request_context('admin', '192.0.2.10'):
            for _, _, handler in routes:
                self.assertTrue(handler.local_browser_only)
                with self.assertRaises(CliError) as error:
                    plugins.call_route(handler, {}, {})
                self.assertEqual(error.exception.code, 'forbidden')
        self.req('status', role=None, expected=401)
        self.req('status', role='viewer', expected=403)
        for origin in (False, 'https://example.invalid'):
            self.req('images', {}, origin=origin, expected=403)
        self.assertFalse(self.calls)

    def login(self, remember=False):
        result = self.req('settings', dict(host='com', key=self.key, remember=remember))
        self.assertEqual(result['account_id'], '17')
        self.assertTrue(result['verified'])
        self.assertEqual(result, self.req('status'))
        return result

    def test_loopback_proxy_is_explicit(self):
        self.assertEqual(self.req('status')['proxy_port'], 0)
        for port in (True, -1, 80, '8080', 65536):
            self.req('settings', dict(proxy_port=port), expected=400)
        self.req('settings', dict(proxy_port=3128, key=self.key), expected=400)
        self.assertEqual(self.req('settings', dict(proxy_port=3128))['proxy_port'], 3128)
        self.assertEqual(self.req('settings', dict(clear_key=True))['proxy_port'], 3128)
        self.assertEqual(self.req('settings', dict(proxy_port=0))['proxy_port'], 0)
        self.assertFalse(self.calls)

    def test_account_lifecycle(self):
        self.assertFalse(self.req('settings')['configured'])
        self.req('settings', dict(host='red', key=self.key), expected=400)
        self.assertFalse(self.calls)
        self.upstream_error = 401
        self.assertEqual(self.req('settings', dict(key=self.key), expected=400), 'invalid_key')
        self.upstream_error = None
        self.assertFalse(self.login()['remembered'])
        self.assertFalse(self.api.Hub(self.ctx).status()['configured'])
        with patch.object(self.api, '_dpapi', side_effect=OSError):
            self.assertTrue(self.login(True)['fallback'])
        result = self.login(True)
        self.assertEqual(result['remembered'], self.api.Hub(self.ctx).status()['verified'])
        self.assertNotIn(self.key, str(self.ctx.store.all()))
        self.assertFalse(self.req('settings', dict(clear_key=True))['verified'])
        for path in HOME.rglob('*'):
            if path.is_file() and path.suffix in ('.json', '.log', '.jsonl'):
                self.assertNotIn(self.key.encode(), path.read_bytes())

    def test_model_filters_and_opt_in(self):
        self.login()
        self.upstream_error = 503
        self.req('models', {'q': 'Wash', 'page': 1}, expected=400)
        self.assertNotIn('page', self.calls[-1][2])
        self.assertEqual(self.calls[-1][0], 'civitai.com')
        self.assertEqual(len(self.calls), 2)
        r = self.req('models', dict(q='Wash', types=['LORA'], allow_mirror=True, cursor='page2'))
        self.assertEqual((r['source'], r['next_page'], r['items'][0]['versions'][0]['version_id']), ('red', 2, 43))
        self.assertEqual(self.calls[-1], ('civitai.red', '/api/v1/models',
                        dict(query=['Wash'], types=['LORA'], cursor=['page2'], limit=['20']), False))
        self.upstream_error = 429
        self.req('models', {'allow_mirror': True}, expected=400)
        self.assertEqual(self.calls[-1][0], 'civitai.com')
        for bad in ({'page': 'x'}, {'cursor': '1', 'page': 1}, {'allow_mirror': 1}):
            self.req('models', bad, expected=400)

    def cards(self):
        data = self.req('images', dict(q='', username='', page=1, sort='Newest', has_prompt=True))
        self.assertEqual([row['id'] for row in data['items']], [22, 23])
        self.assertEqual(data['next_cursor'], 'next:123456:789')
        self.assertNotIn('image.civitai.com', str(data))
        return data['items']

    def test_details_preview_and_expiry(self):
        first, second = self.cards()
        self.assertEqual(first['sampler']['seed_text'], str(2**64 - 1))
        self.assertEqual(first['model']['version_id'], 43)
        self.assertEqual(first['model']['base_model'], 'Test')
        self.assertIsNone(second['preview_ticket'])
        def detail(item):
            return {k: item[k] for k in ('source', 'id', 'image_ticket')}
        self.assertEqual(self.req('image', detail(second))['positive'], 'Paper bird')
        self.req('image', dict(detail(first), id=23), expected=400)
        raw = self.req('preview?ticket=' + first['preview_ticket'])
        with Image.open(BytesIO(raw)) as img:
            self.assertEqual((img.format, img.size), ('WEBP', (160, 120)))
        self.req('preview?ticket=' + second['image_ticket'], expected=400)
        with patch.object(self.api, 'time') as clock:
            clock.time.return_value = time.time() + 3600
            self.req('image', detail(first), expected=400)
            self.req('preview?ticket=' + first['preview_ticket'], expected=400)
        self.login()
        self.req('image', detail(second), expected=400)

    def test_intake_and_candidates(self):
        first = self.cards()[0]
        libs = self.req('libraries')['libraries']
        self.assertEqual(self.req('libraries', {})['libraries'], libs)
        targets = [x['id'] for x in libs if x['type'] == 'style-md']
        self.assertTrue(targets)
        body = dict(image_ticket=first['image_ticket'], slug='Paper', targets=targets, confirm=True,
                    fields={k: first[k] for k in ('positive', 'negative', 'model', 'sampler', 'size', 'groups')})
        self.req('contribute', dict(body, confirm=False), expected=400)
        saved = self.req('contribute', body)
        self.assertTrue(saved['source_record']['saved'])
        self.assertTrue(self.req('contribute', body)['duplicate'])
        styles = self.req('styles', {'q': 'Paper'})
        self.assertEqual(self.req('styles?q=Paper'), styles)
        self.assertEqual(styles['items'][0]['id'], saved['id'])
        choices = self.req('style_candidates', dict(asset_id=saved['id'], scope=styles['scope']))
        self.assertIn(dict(name='Wash', type='lora'), choices['items'])
        self.assertEqual(len(self.calls), 1)

    def test_generation_roundtrip(self):
        spec = dict(id='paper', api_file='demo.api.json', prompt_slot='caption', defaults={},
                    fields=[dict(key='caption', type='textarea', node='1', input='text')])
        self.enterContext(patch.object(registry, '_cache', {'paper': spec}))
        file = Mock()
        file.read_text.return_value = json.dumps({'1': dict(class_type='CLIPTextEncode', inputs={'text': ''})})
        self.enterContext(patch.object(registry, 'api_path', return_value=file))
        client = self.enterContext(patch.object(run_api, 'ComfyClient')).return_value
        client.alive.return_value = True
        client.object_info_for.return_value = {'CLIPTextEncode': {'input': {'required': {'text': ['STRING']}}}}
        client.submit.return_value = 'paper-job'
        body = dict(image_ticket=self.cards()[1]['image_ticket'], workflow='paper', options={'mode': 'prompt'})
        for i, expected in enumerate(('queued', 'unknown'), 1):
            p = self.req('generate/preview', body)
            self.assertFalse(p['submitted'])
            self.assertGreater(p['expires_at'], time.time())
            self.assertEqual(p['effective_params'], {'caption': 'Paper bird'})
            self.assertEqual(client.submit.call_count, i - 1)
            ack = dict(preview_id=p['preview_id'], confirm=True)
            if expected == 'unknown':
                client.submit.side_effect = TimeoutError
            result = self.req('generate/submit', ack)
            self.assertEqual(result['status'], expected)
            self.assertEqual(result, self.req('generate/submit', ack))
            self.assertEqual(client.submit.call_count, i)

    def test_daily_confirm_execute_and_status(self):
        account = self.login()
        scan = dict(host='com', account_id=account['account_id'], targets={'images': [], 'authors': []})
        for cancel in (True, False):
            plan = self.req('buzz/scan', scan)
            self.assertEqual(plan['status'], 'ready', plan)
            self.assertEqual(plan['account_revision'], account['revision'])
            task, = plan['tasks']
            selection = dict(scan_id=plan['scan_id'], actions=[dict(action_id=task['action_id'], checked=True)], confirm=True)
            ack = self.req('buzz/confirm', selection)
            self.assertEqual(ack['tasks'][0]['action_id'], task['action_id'])
            self.assertNotEqual(ack['run_id'], ack['ticket'])
            self.assertEqual(self.req('buzz/confirm', selection)['status'], 'blocked')
            self.assertFalse(self.daily.calls)
            ticket = dict(ticket=ack['ticket'])
            if cancel:
                self.req('buzz/cancel', ticket)
            else:
                self.assertEqual(self.req('buzz/execute', ticket)['status'], 'succeeded')
            result = self.req('buzz/status?run_id=' + ack['run_id'])
            self.assertNotIn(ack['ticket'], str(result))
            self.assertEqual(result['status'], 'canceled' if cancel else 'succeeded')
            self.req('buzz/execute', ticket)
            self.assertEqual(len(self.daily.calls), 0 if cancel else 1)


if __name__ == '__main__':
    unittest.main()
