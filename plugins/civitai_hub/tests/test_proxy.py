"""Exercise http.client's actual CONNECT framing with in-memory sockets only."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import os
from pathlib import Path
import socket
import ssl
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT / 'py') not in sys.path:
    sys.path.insert(0, str(_ROOT / 'py'))
from civitai_hub import client, daily


class Wire:
    def __init__(self, reply):
        self.reply = reply
        self.sent = bytearray()
        self.closed = False

    def sendall(self, data):
        self.sent.extend(data)

    def makefile(self, mode):
        return BytesIO(self.reply)

    def settimeout(self, value):
        assert 0 < value <= 6

    def setsockopt(self, *args):
        pass

    def close(self):
        self.closed = True


def reply(body=b'{"items":[]}', status=200):
    return (f'HTTP/1.1 {status} Test\r\nContent-Type: application/json\r\n'
            f'Content-Length: {len(body)}\r\n\r\n').encode() + body


class ProxyTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(client.set_proxy_port, 0)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {'HTTPS_PROXY': 'http://invalid.invalid:8888',
                                                   'https_proxy': 'http://invalid.invalid:8888', 'NO_PROXY': '*'}))
        self.dial = stack.enter_context(patch.object(socket, 'create_connection'))
        stack.enter_context(patch.object(socket, 'getaddrinfo', side_effect=AssertionError('DNS forbidden')))
        # Do not use the OS trust store or a real TLS socket to inspect the SNI and request boundary.
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.defaults = stack.enter_context(patch.object(ssl, 'create_default_context', return_value=self.context))
        self.wrap = stack.enter_context(patch.object(self.context, 'wrap_socket'))
        self.output = StringIO()
        stack.enter_context(redirect_stdout(self.output))
        stack.enter_context(redirect_stderr(self.output))
        self.wires = []

    def tearDown(self):
        self.assertFalse(self.output.getvalue(), 'transport wrote diagnostics')
        self.assertEqual(self.defaults.call_count, len(self.wires))
        self.assertEqual(self.dial.call_count, len(self.wires))
        for plain, tls in self.wires:
            self.assertTrue(tls.closed or plain.closed)

    def route(self, host, port, data, *, connect=b'HTTP/1.1 200 OK\r\n\r\n', tls_error=None):
        plain, tls = Wire(connect), Wire(data)
        self.wires.append((plain, tls))

        def dial(address, timeout, *args, **kwargs):
            self.assertEqual(address, ('127.0.0.1', port) if port else (host, 443))
            self.assertTrue(0 < timeout <= 4)
            return plain

        def wrap(sock, *, server_hostname):
            self.assertIs(sock, plain)
            self.assertEqual(server_hostname, host)
            self.assertTrue(self.context.check_hostname)
            self.assertEqual(self.context.verify_mode, ssl.CERT_REQUIRED)
            if port:
                self.assertTrue(plain.sent.startswith(f'CONNECT {host}:443 HTTP/'.encode()))
                for line in plain.sent.split(b'\r\n')[1:]:
                    self.assertIn(line, (b'', f'Host: {host}:443'.encode(), f'Host: {host}'.encode()))
            else:
                self.assertFalse(plain.sent)
            if tls_error:
                raise tls_error
            return tls

        self.dial.side_effect, self.wrap.side_effect = dial, wrap
        return tls

    def test_direct_by_default_and_after_reset(self):
        for port in (None, 1024, 65535, 0):
            if port is not None:
                client.set_proxy_port(port)
            tls = self.route(client.OFFICIAL, port, reply(b'{"id":7}'))
            self.assertEqual(client.me(key='synthetic')['id'], 7)
            self.assertIn(b'GET /api/v1/me HTTP/', tls.sent)
            self.assertIn(b'Host: civitai.com\r\n', tls.sent)
            self.assertIn(b'Authorization: Bearer synthetic\r\n', tls.sent)

    def test_rejects_invalid_port_without_changing_route(self):
        client.set_proxy_port(8080)
        for invalid in (None, True, False, '8080', 0.0, 8080.0, -1, 1, 1023, 65536, [], {}):
            with self.assertRaises(client.ClientError) as error:
                client.set_proxy_port(invalid)
            self.assertEqual(error.exception.code, 'bad_param')
        tls = self.route(client.OFFICIAL, 8080, reply())
        client.models()
        self.assertNotIn(b'Authorization', tls.sent)

    def test_daily_get_and_post_keep_auth_inside_official_tls(self):
        client.set_proxy_port(8888)
        api = daily.BuzzClient('synthetic', 'com', 10)
        rpc = reply(b'{"result":{"data":{"json":[]}}}')
        read = self.route(client.OFFICIAL, 8888, rpc)
        self.assertEqual(api.get_buzz_account(), [])
        write = self.route(client.OFFICIAL, 8888, rpc)
        api._request('buzz.claimDailyBoostReward', None)
        self.assertTrue(read.sent.startswith(b'GET /api/trpc/buzz.getUserAccount?'))
        self.assertTrue(write.sent.startswith(b'POST /api/trpc/buzz.claimDailyBoostReward HTTP/'))
        self.assertTrue(write.sent.endswith(b'{"json":null}'))
        for wire in (read, write):
            self.assertIn(b'Authorization: Bearer synthetic\r\n', wire.sent)
            self.assertNotIn(b'Proxy-Authorization', wire.sent)

    def test_mirror_and_cdn_always_anonymous(self):
        client.set_proxy_port(3128)
        headers = {'Authorization': 'synthetic', 'proxy-authorization': 'synthetic', 'Cookie': 'synthetic'}
        for host, path in ((client.MIRROR, '/api/v1/images'), ('image.civitai.com', '/cdn/image.png'),
                           ('blobs-b2.civitai.com', '/file/blobs-managed-public/' + 'aZ7'*8 + '00')):
            tls = self.route(host, 3128, reply())
            with client._https(host, path, headers, time.monotonic()+5) as (status, _, _):
                self.assertEqual(status, 200)
            self.assertTrue(tls.sent.startswith(f'GET {path} HTTP/'.encode()))
            self.assertNotIn(b'synthetic', tls.sent)

    def test_fixed_blob_path_and_post_origin_before_dial(self):
        client.set_proxy_port(8080)
        host, path = 'blobs-b2.civitai.com', '/file/blobs-managed-public/' + 'a'*26
        for target, url, data in ((host, path[:-1], None), (host, path+'a', None), (host, path+'?x', None),
                                  (host, path[:-1]+'-', None), (host, path+'\n', None), (host, path, b'{}'),
                                  (host+'.invalid', path, None), (client.MIRROR, path, b'{}')):
            with self.assertRaises(client.ClientError):
                with client._https(target, url, {}, time.monotonic()+5, post_body=data):
                    self.fail('unexpected request')

    def test_connect_rejection_tls_failure_and_redirect_do_not_replay(self):
        client.set_proxy_port(8888)
        blocked = self.route(client.OFFICIAL, 8888, reply(), connect=b'HTTP/1.1 407 synthetic\r\n\r\n')
        with self.assertRaises(client.ClientError) as error:
            client.me(key='synthetic')
        self.assertEqual(str(error.exception), 'network')
        self.wrap.assert_not_called()
        self.assertFalse(blocked.sent)
        tls = self.route(client.OFFICIAL, 8888, reply(), tls_error=ssl.SSLCertVerificationError('synthetic'))
        with self.assertRaises(client.ClientError) as error:
            client.images(key='synthetic', allow_mirror=True)
        self.assertEqual(str(error.exception), 'tls')
        self.assertFalse(tls.sent)
        self.route(client.OFFICIAL, 8888, reply(status=307))
        with self.assertRaises(client.ClientError) as error:
            daily.BuzzClient('synthetic', 'com', 10)._request('buzz.claimDailyBoostReward')
        self.assertEqual(str(error.exception), 'redirect')


if __name__ == '__main__':
    unittest.main()
