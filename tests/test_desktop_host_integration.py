"""Host-side lifecycle & adapter tests, with an isolated temporary data root."""
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from socketserver import BaseServer
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
TEMP = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
unittest.addModuleCleanup(TEMP.cleanup)
HOME = Path(TEMP.name)
for key in tuple(os.environ):
    if key.startswith(('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'COMFY')):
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

    def test_progress_retires_and_restarts(self):
        progress.stop()
        event = threading.Event()
        class Client:
            sock = object()
            def recv_json(self, timeout):
                event.set()
                threading.Event().wait(0.01)
            def close(self):
                self.sock = None
        with patch.object(progress, '_IDLE_SECONDS', 0.15), patch.object(progress, 'connect', side_effect=lambda *a, **k:Client()) as connect:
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


if __name__ == '__main__':
    unittest.main()
