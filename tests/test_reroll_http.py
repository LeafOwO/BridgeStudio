"""Real gallery and queue HTTP routes, a synthetic ComfyUI peer. Run in a fresh process."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from PIL import Image, PngImagePlugin

ROOT = Path(__file__).resolve().parents[1]
LOCAL = '127.0.0.1'
API = '/api/gallery/reroll/'
WF = 'synthetic-ksampler'
MODEL = 'Synthetic.safetensors'
SEED = '18446744073709551615'
POS = '云海 ' + 'quiet lake, ' * 30 + '完整尾词'
NEG = 'fog, dust'
REL = '夜景/同名 #1+%.png'
PID = 'e9cc6d4a-098a-4209-8980-32d491b47500'
NEIGHBOR = PID[:-1] + '1'


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as part:
        part.write(data)
    os.replace(part.name, path)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')


def picture(**tags):
    info = PngImagePlugin.PngInfo()
    for key, value in tags.items():
        info.add_text(key, value if isinstance(value, str) else encoded(value).decode('utf-8'))
    out = io.BytesIO()
    with Image.new('RGB', (512, 512), 'teal') as image:
        image.save(out, format='PNG', pnginfo=info)
    return out.getvalue()


def node(kind, **inputs):
    return {'class_type': kind, 'inputs': inputs}


def graph(positive=POS):
    return {
        '3': node('KSampler', model=['4', 0], positive=['6', 0], negative=['7', 0],
                  latent_image=['5', 0], seed=int(SEED), steps=20, cfg=6.5,
                  sampler_name='euler', scheduler='normal', denoise=1.0),
        '4': node('CheckpointLoaderSimple', ckpt_name=MODEL),
        '5': node('EmptyLatentImage', width=512, height=512, batch_size=1),
        '6': node('CLIPTextEncode', clip=['4', 1], text=positive),
        '7': node('CLIPTextEncode', clip=['4', 1], text=NEG),
        '8': node('VAEDecode', samples=['3', 0], vae=['4', 2]),
        '9': node('SaveImage', images=['8', 0], filename_prefix='Synthetic'),
    }


def spec(name=WF):
    def field(key, kind, nid, inp=None, **opts):
        return dict(key=key, label=key, type=kind, node=nid, input=inp or key, **opts)
    return dict(id=name, name='Synthetic KSampler', api_file=name + '.api.json',
                prompt_slot='positive', negative_slot='negative', defaults={}, fields=[
                    field('positive', 'textarea', '6', 'text'), field('negative', 'textarea', '7', 'text'),
                    field('model', 'select', '4', 'ckpt_name', options=[MODEL]),
                    field('seed', 'seed', '3'), field('steps', 'int', '3', min=1, max=60),
                    field('cfg', 'float', '3', min=0, max=20), field('denoise', 'float', '3', min=0, max=1),
                    field('sampler_name', 'select', '3', options=['euler', 'heun']),
                    field('scheduler', 'select', '3', options=['normal', 'karras']),
                    field('width', 'int', '5', min=64, max=2048, step=8),
                    field('height', 'int', '5', min=64, max=2048, step=8),
                ])


def inventory():
    def inputs(**required):
        return {'input': {'required': required}}
    return {
        'CheckpointLoaderSimple': inputs(ckpt_name=[[MODEL]]),
        'CLIPTextEncode': inputs(clip=['CLIP'], text=['STRING']),
        'EmptyLatentImage': inputs(width=['INT'], height=['INT'], batch_size=['INT']),
        'KSampler': inputs(model=['MODEL'], positive=['CONDITIONING'], negative=['CONDITIONING'],
                           latent_image=['LATENT'], seed=['INT', {'min': 0, 'max': int(SEED)}],
                           steps=['INT', {'min': 1, 'max': 60}], cfg=['FLOAT'], denoise=['FLOAT'],
                           sampler_name=[['euler', 'heun']], scheduler=[['normal', 'karras']]),
        'VAEDecode': inputs(samples=['LATENT'], vae=['VAE']),
        'SaveImage': inputs(images=['IMAGE'], filename_prefix=['STRING']),
    }


class Comfy(BaseHTTPRequestHandler):
    """Record every write before decoding, including requests whose response is lost."""
    def log_message(self, *args):
        pass

    def reply(self, data, status=200):
        raw = encoded(data)
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        peer = self.server
        with peer.lock:
            peer.calls.append(('GET', self.path))
        if self.path == '/object_info':
            peer.reading.set()
            if not peer.release.wait(6):
                return self.reply({}, 503)
            return self.reply(peer.info)
        if self.path == '/history/' + PID:
            return self.reply({})
        if self.path == '/queue':
            return self.reply(dict(queue_pending=peer.pending, queue_running=[]))
        self.reply({}, 404)

    def do_POST(self):
        peer = self.server
        raw = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        with peer.lock:
            peer.calls.append(('POST', self.path))
            peer.writes.append((self.path, raw))
        if self.path == '/prompt':
            if peer.outcome == 'disconnect':
                self.close_connection = True
                return
            if peer.outcome == 'reject':
                return self.reply({'error': {'message': 'synthetic-private-detail'}}, 400)
            peer.pending.append([2, PID, json.loads(raw)['prompt']])
            return self.reply({'prompt_id': PID})
        if self.path == '/queue' and json.loads(raw) == {'delete': [PID]}:
            peer.pending = [row for row in peer.pending if row[1] != PID]
            return self.reply({})
        self.reply({}, 404)


def serve(stack, http):
    thread = threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    stack.callback(http.server_close)
    stack.callback(thread.join, 3)
    stack.callback(http.shutdown)


class RerollHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if 'agentbridge.config' in sys.modules or 'server' in sys.modules:
            raise RuntimeError('Run this suite in a fresh process, before host configuration is imported')
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        base = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT.parent, prefix='reroll-http-')))
        cls.base = base
        app, home = base / 'app', base / 'home'
        cls.output, cls.extra = base / 'output', base / 'album'
        for directory in (app, home, cls.output, cls.extra, base / 'input'):
            directory.mkdir()
        # Keep real plugin discovery, but copy only code under test and its direct host support.
        for name in ('gallery', 'queue', 'workflow', 'run'):
            folder = ROOT / 'plugins' / name
            for src in [folder / 'manifest.json', *folder.glob('*.py')]:
                atomic(app / 'plugins' / name / src.name, src.read_bytes())
        stack.enter_context(patch.dict(os.environ))
        for key in tuple(os.environ):
            if (key.upper().startswith(('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_', 'COMFY'))
                    or key.upper().endswith('_PROXY')):
                del os.environ[key]
        for key in ('TMP', 'TEMP', 'TMPDIR', 'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA'):
            os.environ[key] = str(home)
        os.environ.update(AGENT_BRIDGE_ROOT=str(app), AGENT_BRIDGE_HOME=str(home), NO_PROXY='*')
        stack.enter_context(patch.object(tempfile, 'tempdir', str(home)))
        cls.peer = ThreadingHTTPServer((LOCAL, 0), Comfy)
        cls.peer.lock = threading.Lock()
        serve(stack, cls.peer)
        atomic(home / 'config.json', encoded(dict(comfy_url=f'http://{LOCAL}:{cls.peer.server_port}',
               output_dir=str(cls.output), input_dir=str(base / 'input'), local_auto_login=False)))
        stack.enter_context(patch.object(sys, 'path', [str(ROOT / 'web'), str(ROOT / 'py'), *sys.path]))
        import server
        from agentbridge import config, plugins, registry
        if config.ROOT != app or config.data_root() != home or config.CONFIG_PATH != home / 'config.json':
            raise RuntimeError('Unexpected host roots')
        cls.registry = registry
        cls.login_keys = {secrets.token_hex(24): role for role in ('admin', 'viewer')}

        class Handler(server.Handler):
            tokens = cls.login_keys

        cls.host = server.BoundedThreadingHTTPServer((LOCAL, 0), Handler)
        serve(stack, cls.host)
        cls.origin = f'http://{LOCAL}:{cls.host.server_port}'
        allowed = {cls.host.server_address, cls.peer.server_address}
        connect = socket.socket.connect
        cls.unexpected = []

        def local_only(sock, address):
            if address not in allowed:
                cls.unexpected.append(address)
                raise AssertionError('Connection outside this fixture')
            return connect(sock, address)

        stack.enter_context(patch.object(socket.socket, 'connect', local_only))
        installed = {ctx.plugin_id: ctx for ctx in plugins.discover()}
        if plugins.errors() or not {'gallery', 'queue'} <= installed.keys():
            raise RuntimeError(plugins.errors())
        cls.hooks = []
        for name in ('before_run', 'after_run'):
            installed['gallery'].register_hook(name, lambda payload, hook=name: cls.hooks.append(hook))
        registry.register(spec(), graph=graph())
        cls.template = registry.api_path(registry.get(WF))
        cls.admin = cls.login('admin')
        cls.other = cls.login('admin')
        cls.viewer = cls.login('viewer')

    @classmethod
    def login(cls, role):
        key = next(k for k, value in cls.login_keys.items() if value == role)
        conn = http.client.HTTPConnection(*cls.host.server_address, timeout=5)
        try:
            conn.request('POST', '/login', urlencode({'token': key}),
                         {'Origin': cls.origin, 'Content-Type': 'application/x-www-form-urlencoded'})
            with conn.getresponse() as result:
                result.read()
                cookie = result.getheader('Set-Cookie', '').split(';', 1)[0]
                if result.status != 302 or not cookie.startswith('ab_token=') or key in cookie:
                    raise AssertionError('Expected an isolated short-lived browser session')
                return cookie
        finally:
            conn.close()

    def setUp(self):
        peer = self.peer
        peer.calls, peer.writes, peer.info = [], [], inventory()
        peer.outcome = 'queued'
        peer.pending = [[1, NEIGHBOR, {}]]
        peer.reading, peer.release = threading.Event(), threading.Event()
        peer.release.set()
        self.addCleanup(peer.release.set)
        self.addCleanup(self.assertEqual, self.hooks, [])
        self.addCleanup(self.assertEqual, self.unexpected, [])
        self.addCleanup(self.check_writes)
        self.path = self.output / REL
        atomic(self.path, picture(prompt=graph()))
        self.source = self.lookup(REL)

    def check_writes(self):
        paths = [p for p, raw in self.peer.writes]
        self.assertLessEqual(paths.count('/prompt'), 1)
        self.assertFalse(set(paths) - {'/prompt', '/queue'})

    def request(self, path, body=None, **headers):
        base = {'Cookie': self.admin, 'Origin': self.origin, 'Content-Type': 'application/json',
                'Sec-Fetch-Site': 'same-origin'}
        base.update(headers)
        conn = http.client.HTTPConnection(*self.host.server_address, timeout=12)
        try:
            conn.request('GET' if body is None else 'POST', path, None if body is None else encoded(body),
                         {k: v for k, v in base.items() if v is not None})
            with conn.getresponse() as response:
                raw = response.read()
                self.assertEqual(response.headers.get_content_type(), 'application/json', (path, response.status))
                data = json.loads(raw)
                if path.startswith(API) and response.status == 200:
                    self.assertIn('no-store', response.getheader('Cache-Control', ''))
                text = json.dumps(data, ensure_ascii=False)
                for marker in (self.base.as_posix(), json.dumps(str(self.base), ensure_ascii=False)[1:-1],
                               self.admin.split('=', 1)[1], 'synthetic-private-detail'):
                    self.assertNotIn(marker, text)
                return response.status, data
        finally:
            conn.close()

    def ok(self, path, body=None, **headers):
        status, data = self.request(path, body, **headers)
        self.assertEqual(status, 200, (path, data.get('error')))
        self.assertIs(data['ok'], True)
        return data['data']

    def lookup(self, rel, scope=None):
        query = {'file': rel, 'kind': 'image'}
        if scope:
            query['scope'] = scope
        row, = self.ok('/api/gallery/list?' + urlencode(query))['items']
        return {key: row[key] for key in ('scope', 'relative', 'version')}

    def prepare(self, cookie=None, workflow=''):
        return self.ok(API + 'prepare', {'source': self.source, 'workflow': workflow}, Cookie=cookie or self.admin)

    def edited(self, cookie=None):
        return self.preview(self.prepare(cookie), cookie=cookie, steps=21)

    def test_fixture_gallery_and_template(self):
        detail = self.ok('/api/gallery/detail?' + urlencode(self.source))
        self.assertEqual(detail['auto']['positive'], POS)
        self.assertEqual(detail['auto']['negative'], NEG)
        self.assertEqual(detail['settings']['seed'], SEED)
        self.assertEqual(self.registry.load_graph(self.registry.get(WF)), graph())
        self.assertEqual(self.peer.calls, [])

    def rejected(self, op, body, codes=(400, 403, 409, 422), **headers):
        status, data = self.request(API + op, body, **headers)
        self.assertIn(status, codes, (op, data.get('error')))
        self.assertIs(data['ok'], False)
        self.assertTrue(data['error']['code'])
        self.assertNotIn(POS, str(data))
        self.assertNotIn(PID, str(data))
        return data['error']['code']

    def check_view(self, view, mode):
        self.assertEqual((view['mode'], view['workflow'], view['blocked']), (mode, WF, ''))
        self.assertTrue(view['draft_id'] and view['preview_id'])
        self.assertIn(WF, [w['id'] for w in view['workflows'] if w['title']])
        fields = {f['key'] for f in view['fields'] if f['label'] and f['type'] != 'image'}
        self.assertEqual(len(fields), len(view['fields']))
        self.assertEqual(fields, set(view['params']))
        self.assertEqual(fields, {f['key'] for f in spec()['fields']})
        for name, kind in [('original', dict), ('unmapped', dict), ('defaults', list), ('warnings', list)]:
            self.assertIsInstance(view[name], kind)
        self.assertNotIn('graph', view)
        self.assertRegex(view['params']['seed'], r'^[0-9]+$')
        self.assertLessEqual(int(view['params']['seed']), int(SEED))

    def preview(self, view, cookie=None, **changes):
        body = dict(draft_id=view['draft_id'], params=dict(view['params'], **changes))
        updated = self.ok(API + 'preview', body, Cookie=cookie or self.admin)
        self.assertEqual(updated['draft_id'], view['draft_id'])
        self.assertNotEqual(updated['preview_id'], view['preview_id'])
        self.assertEqual(updated['params'], body['params'])
        self.assertEqual(updated['original'], view['original'])
        return updated

    @staticmethod
    def confirmation(view, **edits):
        body = {k: view[k] for k in ('draft_id', 'preview_id', 'params')}
        body.update(confirm=True, accept_mapped=view['mode'] == 'mapped')
        body.update(edits)
        return body

    def status(self, view):
        return self.ok(API + 'status', {'draft_id': view['draft_id']})

    def receipt(self, view, result, expected='queued'):
        self.assertEqual(result['status'], expected)
        self.assertTrue(result['request_id'])
        self.assertEqual(result.get('prompt_id') or '', PID if expected == 'queued' else '')
        saved = self.status(view)
        for key in ('status', 'request_id', 'prompt_id'):
            self.assertEqual(saved.get(key) or '', result.get(key) or '')
        self.assertEqual([path for path, raw in self.peer.writes], ['/prompt'])
        sent = json.loads(self.peer.writes[0][1])
        self.assertEqual(set(sent), {'prompt'})
        return sent['prompt']

    def test_exact_original_not_list_or_manual_then_edit_and_submit(self):
        before = self.path.read_bytes()
        manual = self.ok('/api/gallery/edit', dict(self.source, positive='补录', negative=''))
        self.assertEqual((manual['positive'], manual['negative']), ('补录', ''))
        view = self.prepare()
        self.check_view(view, 'exact')
        self.assertGreater(len(POS), 320)
        self.assertEqual((view['params']['positive'], view['params']['negative']), (POS, NEG))
        self.assertEqual(view['original']['seed'], SEED)
        self.assertNotEqual(view['params']['seed'], SEED)
        self.assertIsInstance(view['params']['seed'], str)
        self.assertEqual(self.status(view)['status'], 'ready')
        edited = self.preview(view, steps=27, seed='9007199254740993', positive='雪山', cfg=0)
        self.assertIn(edited['mode'], ('exact', 'mapped'))
        self.check_view(edited, edited['mode'])
        self.assertEqual(self.peer.calls, [])
        self.assertEqual(edited['params']['seed'], '9007199254740993')
        result = self.ok(API + 'submit', self.confirmation(edited))
        sent = self.receipt(edited, result)
        expected = graph('雪山')
        expected['3']['inputs'].update(steps=27, seed=9007199254740993, cfg=0)
        self.assertIs(type(sent['3']['inputs']['seed']), int)
        self.assertEqual(sent, expected)
        self.assertEqual(self.peer.calls, [('GET', '/object_info'), ('POST', '/prompt')])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.registry.load_graph(self.registry.get(WF)), graph())

    def test_identity_and_explicit_acceptance_of_mapped_source(self):
        atomic(self.extra / REL, picture(Software='NovelAI', Description='ignored', Comment={
            'prompt': '星海', 'uc': 'snow', 'seed': 9007199254740993, 'steps': 25, 'scale': 4.5,
            'width': 512, 'height': 512, 'sampler': 'euler', 'noise_schedule': 'normal'}))
        scope = self.ok('/api/gallery/source', dict(action='add', path=str(self.extra)))['scope']
        self.addCleanup(self.ok, '/api/gallery/source', dict(action='remove', scope=scope))
        self.assertNotEqual(scope, self.source['scope'])
        self.source = self.lookup(REL, scope)
        empty = self.prepare()
        self.assertFalse(empty['workflow'] or empty['draft_id'] or empty['preview_id'])
        self.assertEqual(empty['mode'], 'unavailable')
        self.assertTrue(empty['blocked'])
        self.assertIn(WF, [w['id'] for w in empty['workflows']])
        view = self.prepare(workflow=WF)
        self.check_view(view, 'mapped')
        self.assertEqual(view['original']['seed'], '9007199254740993')
        self.assertEqual((view['params']['positive'], view['params']['negative']), ('星海', 'snow'))
        self.assertTrue(view['warnings'] or view['defaults'] or view['unmapped'])
        refused = self.rejected('submit', self.confirmation(view, accept_mapped=False))
        self.assertEqual(refused, 'mapping_required')
        self.assertEqual(self.peer.calls, [])
        result = self.ok(API + 'submit', self.confirmation(view, accept_mapped=True))
        sent = self.receipt(view, result)
        self.assertEqual(sent['6']['inputs']['text'], '星海')
        self.assertEqual(sent['7']['inputs']['text'], 'snow')
        self.assertIs(type(sent['3']['inputs']['seed']), int)
        self.assertEqual(sent['3']['inputs']['seed'], int(view['params']['seed']))

    def test_only_live_local_admin_cookie_and_same_origin(self):
        body = {'source': self.source, 'workflow': ''}
        self.rejected('prepare', body, (401,), Cookie=None)
        static = next(k for k, role in self.login_keys.items() if role == 'admin')
        for headers in ({'Cookie': self.viewer}, {'Cookie': 'ab_token=' + static}, {'Origin': None},
                        {'Origin': f'http://{LOCAL}:{self.peer.server_port}'}, {'Sec-Fetch-Site': 'cross-site'},
                        {'X-Forwarded-For': '192.0.2.1'}, {'Content-Type': 'text/plain'}):
            with self.subTest(header=list(headers)):
                self.rejected('prepare', body, (403,), **headers)
        self.assertEqual(self.peer.calls, [])

    def test_second_admin_cannot_use_draft_or_read_receipt(self):
        self.assertNotEqual(self.other, self.admin)
        view = self.edited()
        key = {'draft_id': view['draft_id']}
        for op, body in [('status', key), ('preview', dict(key, params=view['params'])),
                         ('submit', self.confirmation(view))]:
            self.rejected(op, body, Cookie=self.other)
        self.assertEqual(self.peer.calls, [])
        result = self.ok(API + 'submit', self.confirmation(view))
        self.rejected('status', key, Cookie=self.other)
        self.receipt(view, result)

    def test_confirm_preview_and_complete_payload_are_bound(self):
        view = self.edited()
        body = self.confirmation(view)
        no_confirm = body.copy()
        del no_confirm['confirm']
        different = dict(view['params'], steps=23)
        for invalid in (no_confirm, dict(body, confirm=False), dict(body, confirm=1),
                        dict(body, graph=graph()), dict(body, params=different), dict(body, preview_id='wrong')):
            self.rejected('submit', invalid)
        updated = self.preview(view, steps=23)
        self.assertEqual(self.rejected('submit', body), 'preview_stale')
        self.assertEqual(self.rejected('submit', dict(body, params=updated['params'])), 'preview_stale')
        self.assertEqual(self.status(updated)['status'], 'ready')
        self.assertEqual(self.peer.calls, [])

    def test_no_file_graph_or_undeclared_edits(self):
        view = self.edited()
        incomplete = view['params'].copy()
        del incomplete['steps']
        for params in [incomplete, *(dict(view['params'], **change) for change in (
                {'image': REL}, {'filename_prefix': 'altered'}, {'graph': graph()},
                {'steps': 61}, {'sampler_name': 'not-a-choice'}, {'seed': '1e10'}))]:
            with self.subTest(keys=list(params)):
                self.rejected('preview', dict(draft_id=view['draft_id'], params=params))
        self.rejected('submit', self.confirmation(view))
        self.assertEqual(self.peer.calls, [])

    def test_replaced_source_and_removed_folder_do_not_fall_back(self):
        first = self.edited()
        atomic(self.path, picture(prompt=graph('已更换')))
        self.assertEqual(self.rejected('submit', self.confirmation(first)), 'version_conflict')
        atomic(self.extra / REL, picture(prompt=graph()))
        scope = self.ok('/api/gallery/source', dict(action='add', path=str(self.extra)))['scope']
        try:
            self.source = self.lookup(REL, scope)
            second = self.edited()
        finally:
            self.ok('/api/gallery/source', dict(action='remove', scope=scope))
        self.assertEqual(self.rejected('submit', self.confirmation(second)), 'source_stale')
        self.assertEqual(self.peer.calls, [])

    def change_template(self):
        self.addCleanup(atomic, self.template, self.template.read_bytes())
        changed = graph()
        changed['9']['inputs']['filename_prefix'] = 'OtherTemplate'
        atomic(self.template, encoded(changed))

    def test_template_changed_after_prepare(self):
        view = self.edited()
        self.change_template()
        self.assertEqual(self.rejected('submit', self.confirmation(view, accept_mapped=True)), 'draft_changed')
        self.assertEqual(self.peer.calls, [])

    def test_preflight_revalidates_template_and_session_before_send(self):
        for operation in ('logout', 'source', 'template'):
            with self.subTest(operation=operation), ThreadPoolExecutor(max_workers=1) as pool:
                cookie = self.login('admin')
                view = self.edited(cookie)
                self.peer.reading.clear()
                self.peer.release.clear()
                try:
                    sending = pool.submit(self.rejected, 'submit', self.confirmation(view), Cookie=cookie)
                    self.assertTrue(self.peer.reading.wait(4), 'missing /object_info')
                    if operation == 'logout':
                        self.assertTrue(self.ok('/api/logout', {}, Cookie=cookie)['logged_out'])
                    elif operation == 'source':
                        atomic(self.path, picture(prompt=graph('changed during preflight')))
                        self.source = self.lookup(REL)
                    else:
                        self.change_template()
                finally:
                    self.peer.release.set()
                expected = {'logout': 'forbidden', 'source': 'version_conflict', 'template': 'draft_changed'}
                self.assertEqual(sending.result(timeout=10), expected[operation])
        self.assertEqual(self.peer.calls, [('GET', '/object_info')] * 3)

    def test_preflight_rejects_then_explicit_retry_refreshes_inventory(self):
        view = self.edited()
        body = self.confirmation(view)
        del self.peer.info['KSampler']
        self.rejected('submit', body, (422,))
        self.assertEqual(self.status(view)['status'], 'ready')
        self.peer.info = inventory()
        self.peer.info['CheckpointLoaderSimple']['input']['required']['ckpt_name'] = [['different.safetensors']]
        self.rejected('submit', body, (422,))
        self.assertEqual(self.peer.calls, [('GET', '/object_info')] * 2)
        self.peer.info = inventory()
        self.receipt(view, self.ok(API + 'submit', body))
        self.assertEqual(self.peer.calls, [('GET', '/object_info')] * 3 + [('POST', '/prompt')])

    def test_concurrent_confirmations_share_one_submission_and_receipt(self):
        view = self.edited()
        body = self.confirmation(view)
        gate = threading.Barrier(4, timeout=6)

        def send(_):
            gate.wait()
            return self.ok(API + 'submit', body)

        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(send, range(4)))
        saved = self.status(view)
        self.assertEqual({r['request_id'] for r in responses}, {saved['request_id']})
        self.assertEqual({r['prompt_id'] for r in responses if r['status'] == 'queued'}, {PID})
        self.assertIn('queued', [r['status'] for r in responses])
        self.assertLessEqual({r['status'] for r in responses}, {'queued', 'unknown'})
        sent = self.receipt(view, saved)
        self.assertIs(type(sent['3']['inputs']['seed']), int)
        self.assertEqual(sent['3']['inputs']['seed'], int(body['params']['seed']))
        calls = self.peer.calls.copy()
        self.assertEqual(self.ok(API + 'submit', body)['request_id'], saved['request_id'])
        self.assertEqual(self.peer.calls, calls)

    def check_terminal(self, outcome, status):
        self.peer.outcome = outcome
        view = self.edited()
        body = self.confirmation(view)
        self.receipt(view, self.ok(API + 'submit', body), status)
        self.peer.outcome = 'queued'
        self.receipt(view, self.ok(API + 'submit', body), status)
        self.assertEqual(self.peer.calls, [('GET', '/object_info'), ('POST', '/prompt')])

    def test_lost_response_is_unknown_without_replay(self):
        self.check_terminal('disconnect', 'unknown')

    def test_explicit_upstream_refusal_is_failed_without_replay(self):
        self.check_terminal('reject', 'failed')

    def test_exact_prepare_direct_submit_without_preview(self):
        view = self.prepare()
        self.check_view(view, 'exact')
        result = self.ok(API + 'submit', self.confirmation(view))
        sent = self.receipt(view, result)
        expected = graph()
        expected['3']['inputs']['seed'] = int(view['params']['seed'])
        self.assertIs(type(sent['3']['inputs']['seed']), int)
        self.assertEqual(sent, expected)
        self.assertEqual(self.peer.calls, [('GET', '/object_info'), ('POST', '/prompt')])

    def test_submitted_job_detail_then_cancel_only_the_exact_pending_id(self):
        view = self.preview(self.prepare(), seed=SEED)
        result = self.ok(API + 'submit', self.confirmation(view))
        submitted = self.receipt(view, result)
        detail = self.ok('/api/job?' + urlencode({'id': result['prompt_id'], 'detail': 1}))
        self.assertEqual((detail['prompt_id'], detail['status'], detail['source']), (PID, 'queued', 'queue'))
        self.assertEqual(detail['summary']['seeds'][0]['values']['seed'], view['params']['seed'])
        self.assertEqual(detail['summary']['positive'][0]['values']['text'], POS)
        self.assertEqual(view['params']['seed'], SEED)
        removed = self.ok('/api/queue/cancel_pending', {'prompt_id': result['prompt_id']})
        self.assertEqual((removed['state'], removed['prompt_id'], removed['cancelled']), ('removed', PID, True))
        self.assertEqual([row[1] for row in self.peer.pending], [NEIGHBOR])
        self.assertEqual([path for path, raw in self.peer.writes], ['/prompt', '/queue'])
        self.assertEqual(json.loads(self.peer.writes[-1][1]), {'delete': [PID]})
        self.assertIs(type(submitted['3']['inputs']['seed']), int)
        self.assertEqual(submitted['3']['inputs']['seed'], int(SEED))

    def test_a1111_preview_zero_seed_and_declared_values_only(self):
        text = ('wind\nNegative prompt: blur\nSteps: 18, Sampler: euler, CFG scale: 5, '
                'Seed: 9007199254740993, Size: 512x512, Schedule type: normal, Model: ' + MODEL)
        atomic(self.path, picture(parameters=text))
        self.source = self.lookup(REL)
        view = self.prepare(workflow=WF)
        self.check_view(view, 'mapped')
        self.assertEqual(view['original']['seed'], '9007199254740993')
        self.assertEqual(view['original']['positive'], 'wind')
        self.assertIn('denoise', view['defaults'])
        updated = self.preview(view, seed='0', steps=19, sampler_name='heun', width=768)
        self.check_view(updated, 'mapped')
        refused = self.rejected('submit', self.confirmation(updated, accept_mapped=False))
        self.assertEqual(refused, 'mapping_required')
        self.assertEqual(self.peer.calls, [])
        sent = self.receipt(updated, self.ok(API + 'submit', self.confirmation(updated)))
        expected = graph('wind')
        expected['7']['inputs']['text'] = 'blur'
        expected['5']['inputs']['width'] = 768
        expected['3']['inputs'].update(seed=0, steps=19, cfg=5, sampler_name='heun')
        self.assertIs(type(sent['3']['inputs']['seed']), int)
        self.assertEqual(sent, expected)

    def test_explicit_preview_rejects_numeric_or_out_of_range_seed_before_submit(self):
        view = self.prepare()
        for bad in (9007199254740993, True, '18446744073709551616'):
            with self.subTest(seed=bad):
                body = dict(draft_id=view['draft_id'], params=dict(view['params'], seed=bad))
                self.rejected('preview', body)
        self.assertEqual(self.peer.calls, [])

    def test_manual_only_media_and_unversioned_references_do_not_issue_a_draft(self):
        atomic(self.path, picture())
        self.source = self.lookup(REL)
        self.ok('/api/gallery/edit', dict(self.source, positive='not embedded'))
        for workflow in ('', WF):
            view = self.prepare(workflow=workflow)
            self.assertEqual(view['mode'], 'unavailable')
            self.assertTrue(view['blocked'])
            self.assertFalse(view['draft_id'] or view['preview_id'])
        for source in ({'relative': REL}, dict(self.source, path=REL), dict(self.source, version='')):
            self.rejected('prepare', dict(source=source, workflow=WF), (400,))
        self.assertEqual(self.peer.calls, [])

    def test_two_exact_templates_require_selection(self):
        second = dict(spec('synthetic-second'), api_file=self.template.name)
        path = self.template.parent / (second['id'] + '.json')
        self.addCleanup(self.registry.load_all, refresh=True)
        self.addCleanup(os.replace, path, self.base / 'retired-spec.json')
        atomic(path, encoded(second))
        self.registry.load_all(refresh=True)
        view = self.prepare()
        self.assertEqual(view['mode'], 'unavailable')
        self.assertTrue(view['blocked'])
        self.assertFalse(view['draft_id'] or view['preview_id'] or view['workflow'])
        self.assertEqual({row['id'] for row in view['workflows']}, {WF, second['id']})
        self.check_view(self.prepare(workflow=WF), 'exact')
        self.assertEqual(self.peer.calls, [])


if __name__ == '__main__':
    unittest.main()
