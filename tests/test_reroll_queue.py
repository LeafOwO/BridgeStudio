"""重抽提交边界：独立 HOME、合成 API 图与动态回环端口。"""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
HOME = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
unittest.addModuleCleanup(HOME.cleanup)
with patch.dict(os.environ, AGENT_BRIDGE_HOME=HOME.name, AGENT_BRIDGE_ROOT=str(ROOT), TAG_LIBRARY_HOME=HOME.name):
    sys.path.insert(0, str(ROOT / 'py'))
    try:
        from agentbridge.output import CliError
        from agentbridge.services import queue_memory, run_api, workflow
    finally:
        sys.path.pop(0)


PRIVATE = 'synthetic-private-text'
INFO = {'Sampler': {'input': {'required': {
    'text': ['STRING'], 'steps': ['INT', {'min': 1, 'max': 20}], 'seed': ['INT'],
}}}}
PID = 'a-b_C-1234567890'
GET = ('GET', '/object_info')
POST = ('POST', '/prompt')


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        case = self.server.case
        case.calls.append((self.command, self.path))
        if self.command == 'POST':
            case.posts.append(self.rfile.read(int(self.headers['Content-Length'])))
        status, value = case.replies.get(self.path, (404, {}))
        if value is None:
            return  # 收到请求后断开
        if value is case.release:
            value.wait(3)
            return
        data = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        if 300 <= status < 400:
            self.send_header('Location', '/forbidden-redirect')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_POST = do_GET


class QueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
        thread = threading.Thread(target=cls.server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 2)
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        self.server.case = self
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.url = f'http://localhost:{self.server.server_port}/'
        self.graph = {'1': {'class_type': 'Sampler', 'inputs': {
            'text': PRIVATE, 'steps': 4, 'seed': 2**64 - 1,
        }}}
        self.calls, self.posts = [], []
        self.replies = {'/object_info': (200, INFO), '/prompt': (200, {'prompt_id': PID})}
        self.consume = Mock(side_effect=lambda: self.calls.append('consume'))
        cfg = patch.object(run_api.config, 'get', return_value=self.url)
        self.config = cfg.start()
        self.addCleanup(cfg.stop)
        cache = patch.object(queue_memory, 'cache_dir', return_value=Path(HOME.name) / 'queue-cache')
        cache.start()
        self.addCleanup(cache.stop)

    def preflight_error(self, code):
        with self.assertRaises(CliError) as caught:
            run_api.submit_reroll(self.graph, self.consume)
        error = caught.exception
        self.assertEqual(error.code, code)
        self.assertIsNone(error.data)
        for private in (PRIVATE, self.url):
            self.assertNotIn(private, str(error) + error.hint)
        self.consume.assert_not_called()
        self.assertFalse(self.posts)

    def test_frozen_graph_no_proxy_hooks_or_staging(self):
        def consume():
            self.calls.append('consume')
            self.graph['1']['inputs']['steps'] = 999
            self.config.return_value = 'http://invalid.invalid'

        proxy = f'http://127.0.0.1:{self.server.server_port}'
        env = {'HTTP_PROXY': proxy, 'HTTPS_PROXY': proxy, 'ALL_PROXY': proxy, 'NO_PROXY': ''}
        with (patch.dict(os.environ, env),
              patch.object(workflow, 'validate_graph', wraps=workflow.validate_graph) as validate,
              patch.object(run_api, 'ComfyClient') as client,
              patch.object(run_api, '_stage_images') as stage,
              patch.object(run_api.plugins, 'run_hooks') as hooks):
            result = run_api.submit_reroll(self.graph, consume)
        self.assertEqual(result, {'status': 'queued', 'prompt_id': PID})
        self.assertEqual(self.calls, [GET, 'consume', POST])
        self.assertEqual([c.args[0] for c in self.config.call_args_list], ['comfy_url', 'queue_memory_enabled'])
        validate.assert_called_once()
        sent = json.loads(self.posts[0])
        self.assertEqual(sent, {'prompt': validate.call_args.args[0]})
        self.assertEqual(sent['prompt']['1']['inputs'], {'text': PRIVATE, 'steps': 4, 'seed': 2**64 - 1})
        for unused in (client, stage, hooks):
            unused.assert_not_called()

    def test_config_rejected_before_connect(self):
        with patch('socket.create_connection') as connect:
            for url in (None, '', 'file://localhost', 'http://0.0.0.0', 'http://192.0.2.1',
                        'http://localhost.invalid', 'http://127.0.0.1:0', 'http://[::1]:65536',
                        'http://[::1%25lo]', 'http://127.0.0.1:1/path', 'http://localhost?x',
                        'http://localhost#x', 'http://user@localhost', 'http://local\nhost'):
                with self.subTest(url=url):
                    self.config.return_value = url
                    self.preflight_error('forbidden')
            connect.assert_not_called()
        self.config.return_value = 'https://[::1]:8443/'
        self.assertEqual(run_api._reroll_target()[1:], ('::1', 8443))

    def test_invalid_graph_never_reaches_upstream(self):
        for graph in ({}, [], {'1': {}}, {'1': {'class_type': 'Sampler', 'inputs': []}},
                      {'1': {'class_type': 'Sampler', 'inputs': {'steps': float('nan')}}}):
            with self.subTest(graph=graph):
                self.graph = graph
                self.preflight_error('workflow_invalid')
        self.assertFalse(self.calls)

    def test_invalid_final_input_and_missing_node_never_consume(self):
        self.graph['1']['inputs']['steps'] = 21
        self.preflight_error('workflow_validation_failed')
        self.graph['1']['class_type'] = PRIVATE
        self.preflight_error('workflow_validation_failed')
        self.assertEqual(self.calls, [GET, GET])

    def test_preflight_failure_no_redirect_or_retry(self):
        for reply in ((307, {}), (503, {'error': PRIVATE}), (200, PRIVATE.encode()), (200, [])):
            with self.subTest(reply=reply):
                self.calls.clear()
                self.replies['/object_info'] = reply
                self.preflight_error('comfy_http_error')
                self.assertEqual(self.calls, [GET])
        with patch('socket.create_connection', side_effect=ConnectionRefusedError(PRIVATE)) as connect:
            self.preflight_error('comfy_down')
            connect.assert_called_once()

    def test_preflight_timeout_never_consumes(self):
        self.replies['/object_info'] = (200, self.release)
        with patch.object(run_api, '_REROLL_TIMEOUT', 0.3):
            self.preflight_error('comfy_timeout')
        self.assertEqual(self.calls, [GET])

    def test_callback_exception_is_not_translated_or_sent(self):
        for error in (CliError('stale_media', 'changed'), RuntimeError('occupied')):
            with self.subTest(error=type(error)):
                self.consume.side_effect = error
                with self.assertRaises(type(error)) as caught:
                    run_api.submit_reroll(self.graph, self.consume)
                self.assertIs(caught.exception, error)
        self.assertEqual(self.calls, [GET, GET])
        self.assertEqual(self.consume.call_count, 2)
        self.assertFalse(self.posts)

    def check_post(self, reply, expected):
        self.calls.clear()
        self.posts.clear()
        self.replies['/prompt'] = reply
        result = run_api.submit_reroll(self.graph, self.consume)
        self.assertEqual(self.calls, [GET, 'consume', POST])
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(result['status'], expected)
        self.assertNotIn('prompt_id', result)
        self.assertNotIn(PRIVATE, str(result))

    def test_only_clear_rejection_is_failed(self):
        self.check_post((400, {'error': {'message': PRIVATE}}), 'failed')
        self.check_post((422, {'error': PRIVATE}), 'failed')

    def test_uncertain_no_post_replay_or_redirect(self):
        for reply in ((200, None), (200, {}), (200, {'prompt_id': True}), (200, {'prompt_id': '../x'}),
                      (200, {'prompt_id': 'x' * 201}), (200, {'prompt_id': PID, 'error': PRIVATE}),
                      (200, b'{"prompt_id":"a","prompt_id":"b"}'), (200, PRIVATE.encode()),
                      (200, {'prompt_id': PID, 'large': 'x' * 65536}), (307, {'prompt_id': PID}),
                      (400, {'error': PRIVATE, 'prompt_id': PID}), (408, {'error': PRIVATE}),
                      (500, {'error': PRIVATE})):
            with self.subTest(status=reply[0]):
                self.check_post(reply, 'unknown')

    def test_timeout_after_receipt_is_unknown(self):
        with patch.object(run_api, '_REROLL_TIMEOUT', 0.3):
            self.check_post((200, self.release), 'unknown')


if __name__ == '__main__':
    unittest.main(verbosity=2)
