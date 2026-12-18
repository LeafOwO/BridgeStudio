"""QQ inbox controller and API 2 lifecycle in a disposable, offline Studio copy."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
HOST = '127.0.0.1'
GROUP = '12345678'
PREFIX = '/api/qqinbox/'
GET = {'status', 'items', 'libraries'}
POST = {'start', 'stop', 'detail', 'inspect', 'approve', 'discard', 'clear'}


def setUpModule():
    # Copy only known source files. Never load a source-tree config, store, or library.
    global app, plugins, CliError
    scope = ExitStack()
    unittest.addModuleCleanup(scope.close)
    app = Path(scope.enter_context(tempfile.TemporaryDirectory(dir=ROOT / 'tests', prefix='qa-inbox-')))
    for folder, names in {
        'py/agentbridge': '__init__.py config.py plugins.py output.py pathsafe.py filelock.py plugin_catalog.py',
        'plugins/hello': 'manifest.json plugin.py',
        'plugins/qqinbox': 'manifest.json plugin.py inbox.py receiver.py',
    }.items():
        (app / folder).mkdir(parents=True)
        for name in names.split():
            src = ROOT / folder / name
            if src.resolve() != src:
                raise ValueError('linked test source')
            (app / folder / name).write_bytes(src.read_bytes())
    home = app / 'isolated-home'
    home.mkdir()
    (home / 'config.json').write_text('{}', encoding='utf-8')
    scope.enter_context(patch.dict(os.environ))
    for key in list(os.environ):
        if key.upper().startswith(('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_', 'COMFY')):
            del os.environ[key]
    os.environ.update(AGENT_BRIDGE_ROOT=str(app), AGENT_BRIDGE_HOME=str(home))
    scope.enter_context(patch.object(sys, 'path', [str(app / 'py'), *sys.path]))
    scope.enter_context(patch.dict(sys.modules))
    for name in list(sys.modules):
        if name == 'agentbridge' or name.startswith(('agentbridge.', 'agentbridge_plugin_')):
            del sys.modules[name]
    from agentbridge import config, plugins
    from agentbridge.output import CliError
    if config.ROOT != app or config.CONFIG_PATH != home / 'config.json':
        raise AssertionError('host configuration is not isolated')


def options():
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return dict(port=probe.getsockname()[1], groups=[GROUP], secret=secrets.token_hex(32))


def routes():
    return {path[len(PREFIX):]: fn for _, path, fn in plugins.all_routes() if path.startswith(PREFIX)}


def invoke(fn, body=None, *, role='admin', addr=HOST, query=None):
    with plugins.request_context(role, addr):
        return plugins.call_route(fn, query or {}, body)


def wire(settings, path, data):
    raw = json.dumps(data).encode()
    stamp, nonce = str(int(time.time())), secrets.token_hex(16)
    message = f'request\n{path}\n{stamp}\n{nonce}\n'.encode() + raw
    sig = hmac.new(bytes.fromhex(settings['secret']), message, hashlib.sha256).hexdigest()
    client = http.client.HTTPConnection(HOST, settings['port'], timeout=3)
    try:
        client.request('POST', path, raw, {'Content-Type': 'application/json', 'X-Studio-Time': stamp,
                       'X-Studio-Nonce': nonce, 'X-Studio-Signature': sig})
        with client.getresponse() as response:
            if response.status != 200:
                raise AssertionError(f'{path}: HTTP {response.status}')
            return json.loads(response.read())
    finally:
        client.close()


class Isolated(unittest.TestCase):
    def setUp(self):
        with patch.object(socket, 'create_server', side_effect=AssertionError('started on discovery')):
            loaded = plugins.discover(refresh=True)
        self.assertEqual(plugins.errors(), [])
        self.assertEqual({ctx.plugin_id for ctx in loaded}, {'hello', 'qqinbox'})
        self.module = sys.modules['agentbridge_plugin_qqinbox.inbox']
        self.api = routes()
        self.settings = options()

    @contextmanager
    def error(self, code):
        with self.assertRaises(CliError) as caught:
            yield
        self.assertEqual(caught.exception.code, code)

    def hello(self):
        handler = next(fn for _, path, fn in plugins.all_routes() if path == '/api/hello')
        self.assertEqual(invoke(handler)['plugin'], 'hello')

    def assert_released(self):
        deadline = time.monotonic() + 2
        while True:
            try:
                with socket.create_server((HOST, self.settings['port'])):
                    return
            except OSError:
                if time.monotonic() >= deadline:
                    self.fail('retired listener still holds its port')
                time.sleep(0.01)


class HostTests(Isolated):
    def test_route_contract_and_local_admin_only(self):
        actual = {(method, path[len(PREFIX):]) for method, path, _ in plugins.all_routes()
                  if path.startswith(PREFIX)}
        self.assertEqual(actual, {('GET', n) for n in GET} | {('POST', n) for n in POST})
        self.assertIn(('/plugin/qqinbox', app / 'plugins/qqinbox/static'), plugins.all_statics())
        self.assertIn('/plugin/qqinbox/', [panel['url'] for panel in plugins.panels()])
        for name, fn in self.api.items():
            for role, addr in [('viewer', HOST), ('admin', '192.0.2.1'), (None, HOST), ('admin', None)]:
                with self.subTest(route=name, role=role, addr=addr), self.error('forbidden'):
                    invoke(fn, role=role, addr=addr)
            with self.subTest(route=name), self.error('bad_param'):
                invoke(fn, {'unexpected': 1})
        with self.error('bad_param'):
            invoke(self.api['status'], query={'group': GROUP})
        self.assertFalse(invoke(self.api['status'], addr='::1', query={'t': ['1']})['running'])

    def test_no_intake_keeps_host_and_review_routes_available(self):
        self.assertFalse(plugins.capability_providers('asset.inspect'))
        with patch.object(socket, 'create_server') as listener:
            for name, body in [('start', self.settings), ('libraries', {}), ('inspect', {'text': 'manual'}),
                               ('approve', dict(confirm=True, targets=['prompts'], positive='manual'))]:
                with self.subTest(route=name), self.error('unavailable'):
                    invoke(self.api[name], body)
            self.assertFalse(invoke(self.api['status'])['running'])
            self.assertEqual(invoke(self.api['items'])['items'], [])
            self.assertFalse(invoke(self.api['stop'])['running'])
            listener.assert_not_called()
        self.hello()


class InboxTests(Isolated):
    def setUp(self):
        super().setUp()
        self.inspect = Mock(side_effect=lambda data: dict(matched=True, positive=data.get('text', 'image'),
                            has_metadata='image_b64' in data, preview_b64='dGh1bWI='))
        self.write = Mock(return_value={'id': 'asset-1', 'private': 'not public'})
        self.libraries = Mock(return_value={'items': [{'id': 'prompts'}]})
        self.providers = {'asset.inspect': self.inspect, 'asset.contribute': self.write,
                          'asset.libraries': self.libraries}

        def call(name, data, *, plugin):
            self.assertEqual(plugin, 'intake')
            return {'result': self.providers[name](data)}

        scope = ExitStack()
        self.addCleanup(scope.close)
        self.lookup = scope.enter_context(patch.object(plugins, 'capability_providers',
                                          return_value=[{'plugin': 'intake'}]))
        self.cap = scope.enter_context(patch.object(plugins, 'call_capability', side_effect=call))

    def start(self):
        result = invoke(self.api['start'], self.settings)
        self.addCleanup(invoke, self.api['stop'])
        self.assertTrue(result['running'])
        self.assertNotIn(self.settings['secret'], json.dumps(result))
        return wire(self.settings, '/v1/permit', dict(group=GROUP, challenge=secrets.token_hex(16)))['run']

    def enqueue(self, run, number, **part):
        event = dict(group=GROUP, run=run, id=f'{number}:0', **part)
        self.assertEqual(wire(self.settings, '/v1/event', event), {'accepted': True})
        return invoke(self.api['items'])['items'][0]['id']

    def controller(self):
        box = self.module.Inbox()
        self.addCleanup(box.stop)
        box.start(self.settings)
        return box

    def test_start_validation_conflict_no_library_access_and_stop(self):
        for invalid in ({'groups': []}, {'groups': ['*']}, {'groups': ['01']}, {'groups': [123]},
                        {'groups': [GROUP] * 65}, {'port': True}, {'port': 1023}, {'port': 65536},
                        {'secret': 'a' * 64}, {'secret': '0' * 63}, {'secret': 'X' * 64}):
            with self.subTest(fields=list(invalid)), self.error('bad_param'):
                invoke(self.api['start'], dict(self.settings, **invalid))
        with socket.create_server((HOST, self.settings['port'])):
            with self.error('bad_param'):
                invoke(self.api['start'], self.settings)
            self.assertFalse(invoke(self.api['status'])['running'])
        self.lookup.reset_mock()
        run = self.start()
        self.lookup.assert_called_once_with('asset.inspect')
        self.assertNotIn(run, json.dumps(invoke(self.api['status'])))
        self.cap.assert_not_called()
        with self.error('bad_param'):
            invoke(self.api['start'], self.settings)
        for _ in range(2):
            self.assertFalse(invoke(self.api['stop'])['running'])
        self.assert_released()

    def test_routes_inspect_review_without_writes_and_explicit_clear(self):
        self.assertEqual(invoke(self.api['libraries']), self.libraries.return_value)
        invoke(self.api['inspect'], {'text': 'manual'})
        self.inspect.assert_called_once_with({'text': 'manual', 'manual': True})
        invoke(self.api['inspect'], {'image_b64': 'YWJj'})
        self.inspect.assert_called_with({'image_b64': 'YWJj'})
        with self.error('bad_param'):
            invoke(self.api['inspect'], {'text': 'mixed', 'image_b64': 'YWJj'})
        run = self.start()
        first = self.enqueue(run, 1, text='first')
        self.inspect.assert_called_with({'text': 'first', 'manual': False})
        second = self.enqueue(run, 2, image_b64='YWJj')
        invoke(self.api['stop'])
        listing = invoke(self.api['items'])
        self.assertEqual([item['id'] for item in listing['items']], [second, first])
        self.assertNotIn('preview_b64', json.dumps(listing))
        detail = invoke(self.api['detail'], {'id': second})
        self.assertEqual(detail['meta']['preview_b64'], 'dGh1bWI=')
        self.assertNotIn('YWJj', json.dumps(detail))
        self.assertEqual(invoke(self.api['discard'], {'id': second})['media_bytes'], 0)
        with self.error('not_found'):
            invoke(self.api['detail'], {'id': second})
        for body in ({}, {'confirm': False}, {'confirm': 1}):
            with self.error('bad_param'):
                invoke(self.api['clear'], body)
        self.assertEqual(invoke(self.api['status'])['pending'], 1)
        self.assertEqual(invoke(self.api['clear'], {'confirm': True})['pending'], 0)
        self.assertGreater(invoke(self.api['items'])['revision'], listing['revision'])
        self.write.assert_not_called()

    def test_late_inspection_cannot_enter_a_new_generation(self):
        box = self.controller()
        old = dict(group=GROUP, run=box.run, id='31:0', text='late')
        entered, release = threading.Event(), threading.Event()

        def blocked(data):
            entered.set()
            release.wait(5)
            return {'matched': True, 'positive': data['text']}

        self.inspect.side_effect = blocked
        with ThreadPoolExecutor(max_workers=2) as pool:
            late = pool.submit(box.receive, old)
            try:
                self.assertTrue(entered.wait(2))
                self.assertFalse(pool.submit(box.stop).result(1)['running'])
                box.start(self.settings)
                self.assertNotEqual(box.run, old['run'])
                self.assertFalse(box.receive(old)['accepted'])
            finally:
                release.set()
            self.assertFalse(late.result(2)['accepted'])
        self.assertEqual(box.status()['counts'], {})
        self.assertEqual(box.items()['items'], [])
        self.assertTrue(box.receive(dict(old, run=box.run))['accepted'])
        self.write.assert_not_called()

    def test_filter_dedup_and_item_capacity_without_eviction(self):
        box = self.controller()
        event = dict(group=GROUP, run=box.run, id='1:0', text='first')
        self.assertFalse(box.receive(dict(event, group=GROUP + '0'))['accepted'])
        self.assertFalse(box.receive(dict(group=GROUP, run=box.run, id='1:1', unavailable=True))['accepted'])
        self.inspect.assert_not_called()
        self.assertTrue(box.receive(event)['accepted'])
        self.assertFalse(box.receive(dict(event, text='changed'))['accepted'])
        self.assertFalse(box.receive(dict(event, id='2:0'))['accepted'])
        self.assertEqual(box.status()['counts']['duplicate'], 2)
        self.assertEqual(box.status()['max_items'], 120)
        for n in range(119):
            self.assertTrue(box.receive(dict(event, id=f'{n + 3}:0', text=f'row {n}'))['accepted'])
        before = box.items()
        self.inspect.reset_mock()
        self.assertFalse(box.receive(dict(event, id='200:0', text='overflow'))['accepted'])
        self.inspect.assert_not_called()
        self.assertEqual(box.items(), before)
        self.assertEqual(box.status()['counts']['full'], 1)
        self.assertFalse(box.receiver.can_accept())
        box.discard(clear=True)
        self.assertTrue(box.receiver.can_accept())
        self.write.assert_not_called()

    def test_media_budget_last_slot_race_and_release(self):
        box = self.controller()
        self.assertEqual(box.status()['max_bytes'], 48 * 1024**2)
        gate = threading.Barrier(2, timeout=3)

        def inspect(data):
            gate.wait()
            return {'has_metadata': True, 'positive': 'sample'}

        self.inspect.side_effect = inspect
        events = [dict(group=GROUP, run=box.run, id=f'9:{i}', image_b64=base64.b64encode(raw).decode())
                  for i, raw in enumerate((b'abc', b'def'))]
        with patch.object(self.module, 'MAX_MEDIA', 3), ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(result['accepted'] for result in pool.map(box.receive, events)), [False, True])
            self.assertEqual(box.status()['counts']['full'], 1)
            self.assertEqual(box.status()['media_bytes'], 3)
            self.assertEqual(box.status()['pending'], 1)
            box.discard(box.items()['items'][0]['id'])
            self.assertEqual(box.status()['media_bytes'], 0)
        self.write.assert_not_called()

    def test_ignored_unavailable_metadata_and_failure_are_not_candidates(self):
        box = self.controller()
        self.inspect.side_effect = [{'matched': False}, {'has_metadata': False},
                                    {'matched': True, 'positive': 'x' * 262144}, CliError('bad_param', 'invalid')]
        for i, part in enumerate([{'text': 'chat'}, {'image_b64': 'YWJj'}, {'text': 'large'}, {'text': 'fail'}]):
            event = dict(group=GROUP, run=box.run, id=f'{i}:0', **part)
            self.assertFalse(box.receive(event)['accepted'])
        status = box.status()
        for key in ('ignored', 'no_metadata', 'oversize', 'failed'):
            self.assertEqual(status['counts'][key], 1)
        self.assertEqual((status['pending'], status['media_bytes']), (0, 0))
        self.write.assert_not_called()

    def test_approval_single_flight_blocks_duplicate_discard_and_clear(self):
        uid = self.enqueue(self.start(), 17, text='draft')
        invoke(self.api['stop'])
        body = dict(id=uid, targets=['prompts', 'styles'], positive='edited', confirm=True)
        entered, release = threading.Event(), threading.Event()

        def blocked(data):
            entered.set()
            release.wait(5)
            return {'id': 'asset-1', 'private': 'not public'}

        self.write.side_effect = blocked
        with ThreadPoolExecutor(max_workers=1) as pool:
            saving = pool.submit(invoke, self.api['approve'], body)
            try:
                self.assertTrue(entered.wait(2))
                for name, request in [('approve', body), ('discard', {'id': uid}), ('clear', {'confirm': True})]:
                    with self.error('bad_param'):
                        invoke(self.api[name], request)
                self.assertEqual(invoke(self.api['status'])['pending'], 1)
            finally:
                release.set()
            result = saving.result(2)
        self.assertEqual(result['id'], 'asset-1')
        self.assertNotIn('private', result)
        with self.error('not_found'):
            invoke(self.api['approve'], body)
        self.write.assert_called_once()
        payload = self.write.call_args.args[0]
        self.assertEqual((payload['positive'], payload['targets']), ('edited', body['targets']))
        self.assertEqual(invoke(self.api['status'])['pending'], 0)

    def test_failed_write_preserves_candidate_and_retry_replaces_original(self):
        uid = self.enqueue(self.start(), 21, image_b64='YWJj')
        body = dict(id=uid, targets=['prompts'], confirm=True, media='candidate', keep_original=True)
        before = invoke(self.api['items'])
        for changes in ({'confirm': 1}, {'confirm': False}, {'targets': []}, {'media': 'none'}):
            with self.error('bad_param'):
                invoke(self.api['approve'], dict(body, **changes))
        self.write.assert_not_called()
        self.write.side_effect = [CliError('capability_not_found', 'missing'), {}, {'id': 'asset-2'}]
        for _ in range(2):
            with self.error('unavailable'):
                invoke(self.api['approve'], body)
            self.assertEqual(invoke(self.api['items']), before)
            self.assertEqual(invoke(self.api['status'])['media_bytes'], 3)
            self.assertEqual(self.write.call_args.args[0]['image_b64'], 'YWJj')
        result = invoke(self.api['approve'], dict(body, media='attachment', image_b64='ZGVm', keep_original=False))
        self.assertEqual(result['id'], 'asset-2')
        self.assertEqual(self.write.call_args.args[0]['image_b64'], 'ZGVm')
        self.assertEqual(invoke(self.api['status'])['media_bytes'], 0)
        self.assertEqual(invoke(self.api['items'])['items'], [])

    def test_refresh_and_removal_retire_listeners_without_joining_under_discovery(self):
        first = self.start()
        self.enqueue(first, 777, image_b64='YWJj')
        old = self.api
        previous = next(ctx for ctx in plugins.discover() if ctx.plugin_id == 'qqinbox')
        slots = previous.shared_limiter(2)
        self.assertEqual(invoke(old['status'])['media_bytes'], 3)
        entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
        real_stop = self.module.Receiver.stop

        def delayed_stop(service):
            entered.set()
            release.wait(5)
            real_stop(service)
            stopped.set()

        with patch.object(self.module.Receiver, 'stop', delayed_stop), ThreadPoolExecutor(max_workers=1) as pool:
            refresh = pool.submit(plugins.discover, refresh=True)
            try:
                self.assertTrue(entered.wait(2))
                refresh.result(1)
                self.assertFalse(invoke(old['status'])['running'])
                self.assertEqual(invoke(old['status'])['media_bytes'], 0)
                self.assertEqual(invoke(old['items'])['items'], [])
                current = next(ctx for ctx in plugins.discover() if ctx.plugin_id == 'qqinbox')
                self.assertIs(current.shared_limiter(2), slots)
                with self.error('bad_param'):
                    invoke(old['start'], self.settings)
                with self.error('unavailable'):
                    invoke(old['approve'], dict(confirm=True, targets=['prompts'], positive='retired'))
                self.write.assert_not_called()
            finally:
                release.set()
            self.assertTrue(stopped.wait(2))
        self.assert_released()
        self.api = routes()
        self.assertIsNot(self.api['status'], old['status'])
        self.assertFalse(invoke(self.api['status'])['running'])
        self.start()
        # Hide only the disposable copy from the host's real directory discovery.
        folder = app / 'plugins/qqinbox'
        hidden = folder.with_name('_qqinbox')
        folder.rename(hidden)
        try:
            plugins.discover(refresh=True)
            self.assertEqual(plugins.errors(), [])
            self.assertFalse(routes())
            self.assertFalse(invoke(self.api['status'])['running'])
            self.assert_released()
            self.hello()
        finally:
            hidden.rename(folder)


if __name__ == '__main__':
    unittest.main()
