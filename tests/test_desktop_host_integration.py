"""Host-side lifecycle & adapter tests, with an isolated temporary data root."""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from socketserver import BaseServer
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
TEMP = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
unittest.addModuleCleanup(TEMP.cleanup)
HOME = Path(TEMP.name)
for key in tuple(os.environ):
    if key.startswith(('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_', 'COMFY')):
        os.environ.pop(key)
os.environ.update(AGENT_BRIDGE_ROOT=str(ROOT), AGENT_BRIDGE_HOME=str(HOME),
                  INTAKE_STATE=str(HOME), INTAKE_VAULT=str(HOME / 'vault'),
                  EXTRACTOR_HOME=str(HOME / 'extractor'))
(HOME / 'config.json').write_text(json.dumps({'output_dir': str(HOME / 'images'), 'comfy_url':'http://127.0.0.1:1'}))
sys.path[:0] = [str(ROOT / 'py'), str(ROOT / 'web')]
from agentbridge import config, plugins
from agentbridge.output import CliError
from agentbridge.services import progress
import server


class HttpSlotLifecycle(unittest.TestCase):
    def setUp(self):
        # Keep the real dispatcher and shutdown event, but never create a socket.
        self.address = ('127.0.0.1', 1)
        with patch.object(server.ThreadingHTTPServer, '__init__', BaseServer.__init__):
            self.host = server.BoundedThreadingHTTPServer(self.address, None)
        self.request = Mock(spec=['setblocking', 'sendall', 'shutdown', 'close'])

    def test_full_slots_return_to_desktop_interrupt(self):
        # Hold all slots without creating 80 threads. A blocking regression must fail,
        # not hang the test process. The next selector tick models interrupt_main().
        self.assertEqual(server.MAX_CONCURRENCY, 80)
        with patch.object(server.ThreadingHTTPServer, 'process_request') as dispatch:
            for _ in range(server.MAX_CONCURRENCY):
                self.host.process_request(object(), self.address)
            self.assertEqual(dispatch.call_count, server.MAX_CONCURRENCY)
            take = self.host._slots.acquire
            self.assertFalse(take(blocking=False))
            with patch('socketserver._ServerSelector') as selector, \
                 patch.object(self.host, 'get_request', return_value=(self.request, self.address)), \
                 patch.object(self.host._slots, 'acquire', wraps=take) as acquire:
                select = selector.return_value.__enter__.return_value.select
                select.side_effect = [[object()], KeyboardInterrupt]
                interrupted = threading.Event()

                def serve():
                    try:
                        self.host.serve_forever()
                    except KeyboardInterrupt:
                        interrupted.set()

                loop = threading.Thread(target=serve, daemon=True)
                loop.start()
                loop.join(2)
                if loop.is_alive():
                    # Unstick the old implementation before reporting a failure.
                    self.host._slots.release()
                    loop.join(2)
                    self.fail('full slots blocked the desktop stop interrupt')
                self.assertTrue(interrupted.is_set())
                acquire.assert_called_once_with(blocking=False)
            self.assertEqual(dispatch.call_count, server.MAX_CONCURRENCY)
            self.assertFalse(take(blocking=False))
            self.request.setblocking.assert_called_once_with(False)
            self.request.sendall.assert_called_once()
            response = self.request.sendall.call_args.args[0]
            self.assertTrue(response.startswith(b'HTTP/1.1 503 '))
            self.assertTrue(response.endswith(b'Content-Length: 0\r\n\r\n'))
            self.request.close.assert_called_once_with()

    def test_unwritable_overflow_closes_without_retry_or_releasing_a_slot(self):
        for exc in (BlockingIOError(), ConnectionResetError()):
            with self.subTest(exc=type(exc).__name__), \
                 patch.object(self.host._slots, 'acquire', return_value=False), \
                 patch.object(self.host._slots, 'release') as release, \
                 patch.object(server.ThreadingHTTPServer, 'process_request') as dispatch:
                self.request.reset_mock()
                self.request.sendall.side_effect = exc
                self.host.process_request(self.request, self.address)
                self.request.sendall.assert_called_once()
                self.request.close.assert_called_once_with()
                dispatch.assert_not_called()
                release.assert_not_called()

    def test_slots_recover_after_dispatch_and_handler_failures(self):
        for _ in range(server.MAX_CONCURRENCY - 1):
            self.assertTrue(self.host._slots.acquire(blocking=False))
        with patch.object(server.ThreadingHTTPServer, 'process_request', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.host.process_request(self.request, self.address)
        with patch.object(server.ThreadingHTTPServer, 'process_request') as dispatch:
            self.host.process_request(self.request, self.address)
            dispatch.assert_called_once_with(self.request, self.address)
        self.assertFalse(self.host._slots.acquire(blocking=False))
        with patch.object(server.ThreadingHTTPServer, 'process_request_thread', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.host.process_request_thread(self.request, self.address)
        self.assertTrue(self.host._slots.acquire(blocking=False))
        self.assertFalse(self.host._slots.acquire(blocking=False))


class HostIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        plugins.discover()
        (HOME / 'images' / 'set').mkdir(parents=True, exist_ok=True)
        (HOME / 'images' / 'set' / 'a.png').write_bytes(b'fixture')

    def test_gallery_existing_favorites(self):
        call = lambda name, data: plugins.call_capability('gallery.' + name, data, plugin='gallery')['result']
        info = call('list', {'limit': 1, 'query': 'a.png'})
        name = info['items'][0]['relative']
        self.assertEqual(name, 'set/a.png')
        self.assertNotIn('path', info['items'][0])
        self.assertEqual(len(info['scope']), 24)
        self.assertTrue(call('favorite', {'file': name, 'enabled': True})['favorite'])
        self.assertTrue(call('list', {'favorite': True})['items'][0]['favorite'])
        self.assertEqual(server.api_favorite({}, {'scope': 'old', 'file': name, 'enabled': False})[0], 409)
        self.assertTrue(call('list', {'favorite': True})['items'])
        self.assertFalse(call('favorite', {'file': name, 'enabled': False})['favorite'])
        self.assertFalse(call('list', {'favorite': True})['items'])
        for params in ({'limit': True}, {'limit': 800}, {'offset': -2}, {'favorite': 'yes'}):
            with self.assertRaises(CliError):
                call('list', params)
        with plugins.request_context('viewer', '127.0.0.1'), self.assertRaises(CliError):
            call('favorite', {'file': name, 'enabled': True})

    def test_gallery_scope_follows_directory(self):
        def scope():
            return plugins.call_capability('gallery.list', {}, plugin='gallery')['result']['scope']
        original = scope()
        base_cfg = config.load()
        with patch.object(config, 'load', return_value={**base_cfg, 'output_dir': str(HOME / 'second')}):
            self.assertNotEqual(original, scope())
        self.assertEqual(scope(), original)

    def test_text_projection(self):
        cfg = {'base': {'params': {'quality_prefix': 'light', 'seed': 22, 'other': 'not a prompt'}},
               'sample': {'extends': 'base', 'params': {'positive':'mountain', 'negative':'haze'}}}
        (config.state_dir('presets') / 'style.json').write_text(json.dumps(cfg), encoding='utf-8')
        handler = next(h for method, path, h in plugins.all_routes() if path == '/api/style/text' and method == 'GET')
        with plugins.request_context('admin', '127.0.0.1'):
            value = plugins.call_route(handler, {'name':['sample']})
            self.assertEqual(value, {'name':'sample','text':'light\nmountain\nhaze'})
            self.assertEqual(plugins.call_capability('style.text', {'name':'sample'}, plugin='style')['result'], value)
        with plugins.request_context('viewer'), self.assertRaises(CliError):
            plugins.call_route(handler, {'name':['sample']})

    def test_no_idle_websocket(self):
        class FakeServer:
            server_address = ('127.0.0.1', 1)
            def serve_forever(self):
                raise KeyboardInterrupt
        with patch.object(server, 'BoundedThreadingHTTPServer', return_value=FakeServer()), \
             patch.object(server, 'lan_ip', return_value='127.0.0.1'), \
             patch.object(server, 'ensure_auth', return_value={'fixture':'admin'}), \
             patch.object(progress, 'start') as start:
            self.assertEqual(server.main(), 0)
            start.assert_not_called()

    def _reset_progress(self):
        progress.stop()
        with progress._lock:
            progress._state.clear()
            progress._previews.clear()
            progress._active_pid = None
            progress._client_id = None

    def test_progress_retires_and_restarts(self):
        self._reset_progress()
        self.addCleanup(progress.stop)
        event = threading.Event()
        sent = []
        urls = []

        class Client:
            def __init__(self):
                self.sock = object()

            def send_text(self, text):
                sent.append(text)

            def recv(self, timeout):
                event.set()
                threading.Event().wait(0.01)
                return None

            def close(self):
                self.sock = None

        def fake_connect(url, *args, **kwargs):
            urls.append((url, kwargs))
            return Client()

        with patch.object(progress, '_IDLE_SECONDS', 0.15), \
                patch.object(progress, 'connect', side_effect=fake_connect) as connect:
            try:
                self.assertTrue(progress.start())
                self.assertTrue(event.wait(2))
                first = progress._thread
                progress.start()
                self.assertIs(first, progress._thread)
                progress.snapshot('fixture')
                first.join(3)
                self.assertFalse(progress.status()['running'])
                self.assertEqual(connect.call_count, 1)
                self.assertEqual(len(sent), 1)
                self.assertIn('"feature_flags"', sent[0])
                self.assertIn('"supports_preview_metadata"', sent[0])
                self.assertEqual(len(urls), 1)
                client_id = progress.comfy.bridge_client_id()
                self.assertIn('clientId=' + urllib.parse.quote(client_id, safe=''), urls[0][0])
                event.clear()
                progress.start()
                self.assertTrue(event.wait(2))
                second = progress._thread
                self.assertIsNot(first, second)
                progress.stop()
                second.join(3)
                self.assertFalse(second.is_alive())
            finally:
                progress.stop()

    def test_progress_client_id_change_restarts_watcher(self):
        self._reset_progress()
        self.addCleanup(progress.stop)

        class Client:
            def __init__(self):
                self.sock = object()

            def send_text(self, text):
                pass

            def recv(self, timeout):
                threading.Event().wait(0.01)
                return None

            def close(self):
                self.sock = None

        urls = []
        with patch.object(progress, '_IDLE_SECONDS', 2.0), \
                patch.object(progress, 'connect', side_effect=lambda url, *a, **k: (urls.append(url), Client())[1]), \
                patch.object(progress.comfy, 'bridge_client_id', side_effect=['cid-one', 'cid-one', 'cid-two']):
            try:
                self.assertTrue(progress.start())
                first = progress._thread
                progress._active_pid = 'active-1'
                self.assertTrue(progress.start())
                self.assertIs(first, progress._thread)
                self.assertEqual(progress._active_pid, 'active-1')
                self.assertTrue(progress.start())
                second = progress._thread
                self.assertIsNot(first, second)
                self.assertIsNone(progress._active_pid)
                second.join(3)
            finally:
                progress.stop()

    def test_progress_loop_dispatches_json_and_binary_frames(self):
        self._reset_progress()
        self.addCleanup(progress.stop)
        jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 12
        meta = json.dumps({'prompt_id': 'pid-loop', 'node_id': 'n1'}).encode('utf-8')
        binary = (4).to_bytes(4, 'big') + len(meta).to_bytes(4, 'big') + meta + jpeg
        script = [
            json.dumps({'type': 'execution_start', 'data': {'prompt_id': 'pid-loop'}}),
            json.dumps({'type': 'progress', 'data': {'value': 3, 'max': 10, 'prompt_id': 'pid-loop', 'node': 'n1'}}),
            binary,
        ]
        done = threading.Event()

        class Client:
            def __init__(self):
                self.sock = object()

            def send_text(self, text):
                pass

            def recv(self, timeout):
                if script:
                    return script.pop(0)
                if not done.is_set():
                    done.set()
                    return None
                threading.Event().wait(0.02)
                return None

            def close(self):
                self.sock = None

        with patch.object(progress, '_IDLE_SECONDS', 0.2), \
                patch.object(progress, 'connect', side_effect=lambda *a, **k: Client()):
            try:
                progress.start()
                self.assertTrue(done.wait(3))
                deadline = threading.Event()
                for _ in range(100):
                    snap = progress.snapshot('pid-loop')
                    if snap['preview'] and snap['max'] == 10:
                        break
                    deadline.wait(0.02)
                snap = progress.snapshot('pid-loop')
                self.assertEqual((snap['value'], snap['max']), (3, 10))
                self.assertEqual(snap['preview']['node'], 'n1')
                self.assertEqual(progress.preview('pid-loop'), (jpeg, 'image/jpeg'))
            finally:
                progress.stop()

    def test_progress_handle_binary_events_and_limits(self):
        self._reset_progress()
        self.addCleanup(progress.stop)
        jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 16
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16

        def frame1(type_num, data):
            return (1).to_bytes(4, 'big') + type_num.to_bytes(4, 'big') + data

        def frame4(meta, data):
            raw = json.dumps(meta).encode('utf-8')
            return (4).to_bytes(4, 'big') + len(raw).to_bytes(4, 'big') + raw + data

        progress._handle({'type': 'progress', 'data': {'value': 1, 'max': 10, 'prompt_id': 'pid-a', 'node': 'n1'}})
        progress._handle_binary(frame1(1, jpeg))
        self.assertEqual(progress.preview('pid-a'), (jpeg, 'image/jpeg'))
        progress._handle_binary(frame4({'prompt_id': 'pid-b', 'node_id': 'n2', 'image_type': 'image/png'}, png))
        self.assertEqual(progress.preview('pid-b'), (png, 'image/png'))
        for bad in (b'short', frame1(1, b'nope'), frame1(9, jpeg),
                    frame1(1, jpeg + b'\x00' * progress.MAX_PREVIEW_BYTES),
                    frame4({'prompt_id': 'pid-c'}, b'not-image'),
                    (4).to_bytes(4, 'big') + (999).to_bytes(4, 'big') + png,
                    (4).to_bytes(4, 'big') + (2).to_bytes(4, 'big') + b'{}' + png,
                    (4).to_bytes(4, 'big') + (2).to_bytes(4, 'big') + b'[]' + png,
                    b'\x00' * 8):
            progress._handle_binary(bad)
        self.assertIsNone(progress.preview('pid-c'))
        progress._handle_binary(frame4({'prompt_id': 'pid-d'}, jpeg))
        self.assertIsNotNone(progress.preview('pid-d'))
        progress._handle({'type': 'progress', 'data': {'value': 1, 'max': 2, 'prompt_id': 'pid-e'}})
        progress._handle_binary(frame4({'node_id': 'n3'}, png))
        self.assertEqual(progress.preview('pid-e'), (png, 'image/png'))
        progress._handle_binary(frame4({'prompt_id': 'pid-f', 'image_type': 'image/jpeg'}, png))
        self.assertEqual(progress.preview('pid-f'), (png, 'image/png'))
        progress._handle_binary(frame4({'prompt_id': 'pid-g', 'image_type': 'image/svg+xml'}, jpeg))
        self.assertIsNone(progress.preview('pid-g'))


if __name__ == '__main__':
    unittest.main()
