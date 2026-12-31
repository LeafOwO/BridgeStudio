"""Isolated wire tests: synthetic payloads, ephemeral IPv4 loopback sockets only."""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import http.client
import importlib.util
import io
import json
from pathlib import Path
import secrets
import select
import socket
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / 'plugins' / 'qqinbox' / 'receiver.py'
spec = importlib.util.spec_from_file_location('qqreceiver_under_test', SOURCE)
receiver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(receiver)
HOST = '127.0.0.1'
PERMIT = '/v1/permit'
EVENT = '/v1/event'
GROUP = '12345678'


def sign(secret, direction, path, stamp, nonce, body):
    prefix = '\n'.join((direction, path, stamp, nonce, '')).encode()
    return hmac.new(bytes.fromhex(secret), prefix + body, hashlib.sha256).hexdigest()


def response(sock):
    with http.client.HTTPResponse(sock) as reply:
        reply.begin()
        return reply.status, reply.headers, reply.read()


class ReceiverTests(unittest.TestCase):
    def setUp(self):
        self.secret = secrets.token_hex(32)
        self.run = secrets.token_hex(16)
        self.events = []
        self.event = dict(group=GROUP, run=self.run, id='42:0', text='合成文本')
        self.permit = dict(group=GROUP, challenge=secrets.token_hex(16))

    def record(self, event):
        self.events.append(event)
        return {'accepted': True, 'private': self.secret}

    def start(self, port=0, callback=None, run=None, *, slots=None, can_accept=None, module=receiver):
        r = module.Receiver(port, self.secret, {GROUP}, run or self.run, callback or self.record)
        if slots is not None:
            r.slots = slots
        if can_accept is not None:
            r.can_accept = can_accept
        self.addCleanup(r.stop)
        r.start()
        self.port = r.port
        return r

    def connect(self):
        return socket.create_connection((HOST, self.port), timeout=3)

    def wire(self, data, path=EVENT, *, stamp=None, nonce=None, direction='request',
             signed_path=None, headers=None, extra='', method='POST'):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        stamp = str(int(time.time()) if stamp is None else stamp)
        nonce = nonce or secrets.token_hex(16)
        sig = sign(self.secret, direction, signed_path or path, stamp, nonce, body)
        fields = {'Host': f'{HOST}:{self.port}', 'Content-Type': 'application/json',
                  'Content-Length': str(len(body)), 'X-Studio-Time': stamp,
                  'X-Studio-Nonce': nonce, 'X-Studio-Signature': sig}
        fields.update(headers or {})
        head = f'{method} {path} HTTP/1.1\r\n' + ''.join(
            f'{name}: {value}\r\n' for name, value in fields.items())
        return (head + extra + '\r\n').encode() + body

    def exchange(self, packet):
        with self.connect() as sock:
            sock.sendall(packet)
            return response(sock)

    def post(self, *args, **kwargs):
        return self.exchange(self.wire(*args, **kwargs))

    def test_conflict_retry_and_repeated_stop_rebind(self):
        with socket.socket() as reserved:
            reserved.bind((HOST, 0))
            reserved.listen()
            self.port = reserved.getsockname()[1]
            r = receiver.Receiver(self.port, self.secret, {GROUP}, self.run, self.record)
            self.addCleanup(r.stop)
            with self.assertRaises(OSError):
                r.start()
        r.start()
        r.start()
        self.assertEqual(r._listener.getsockname(), (HOST, self.port))
        self.assertEqual(self.post(self.event)[0], 200)
        r.stop()
        r.stop()
        self.assertIsNone(r._key)
        for _ in range(3):
            self.run = secrets.token_hex(16)
            r = self.start(self.port)
            self.assertEqual(self.post(dict(self.event, run=self.run))[0], 200)
            r.stop()

    def test_permit_signature_and_event_variants(self):
        r = self.start()
        status, headers, raw = self.post(self.permit, PERMIT, headers={
            'Content-Type': 'application/json; charset=UTF-8'})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), 'application/json')
        self.assertEqual(json.loads(raw), dict(self.permit, run=self.run))
        stamp, nonce = headers['X-Studio-Time'], headers['X-Studio-Nonce']
        self.assertRegex(nonce, r'^[a-f0-9]{32}$')
        self.assertLessEqual(abs(int(stamp) - time.time()), 60)
        self.assertEqual(headers['X-Studio-Signature'],
                         sign(self.secret, 'response', PERMIT, stamp, nonce, raw))
        events = [self.event, dict(group=GROUP, run=self.run, id='42:1', image_b64='YWJj'),
                  dict(group=GROUP, run=self.run, id='42:2', unavailable=True)]
        for event in events:
            raw = b'  ' + json.dumps(event, ensure_ascii=False).encode() + b'\n'
            status, _, body = self.post(raw)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {'accepted': True})
        self.assertEqual(self.events, events)
        stats = r.stats()
        self.assertEqual((stats['permits'], stats['events'], stats['accepted']), (1, 3, 3))
        self.assertTrue(all(type(value) is int for value in stats.values()))
        stats.clear()
        self.assertEqual(r.stats()['accepted'], 3)

    def test_auth_before_json_and_exact_raw_bytes(self):
        self.start()
        nonce = secrets.token_hex(16)
        packet = self.wire(self.event, nonce=nonce)
        changed = packet[:-1] + b'!'
        self.assertEqual(self.exchange(changed)[0], 401)
        for opts in ({'direction': 'response'}, {'signed_path': PERMIT},
                     {'headers': {'X-Studio-Signature': 'A' * 64}}, {'nonce': 'A' * 32},
                     {'nonce': '0' * 31}, {'stamp': '+123'}, {'stamp': '1.5'}):
            self.assertEqual(self.post(self.event, **opts)[0], 401)
        self.assertEqual(self.events, [])
        self.assertEqual(self.exchange(packet)[0], 200)  # Bad MAC did not reserve the nonce.
        self.assertEqual(self.post(self.permit, PERMIT, nonce=nonce)[0], 409)
        self.assertEqual(self.events, [self.event])

    def test_clock_edges_and_replay_cache_does_not_evict_live_entries(self):
        r = self.start()
        now = 1900000000
        clock = SimpleNamespace(time=lambda: now, monotonic=time.monotonic)
        with patch.object(receiver, 'time', clock), patch.object(receiver, '_NONCE_LIMIT', 2):
            for skew in (-61, 61):
                self.assertEqual(self.post(self.event, stamp=now + skew)[0], 401)
            future = self.wire(self.event, stamp=now + 60)
            self.assertEqual(self.exchange(future)[0], 200)
            self.assertEqual(self.post(self.event, stamp=now - 60)[0], 200)
            self.assertEqual(self.post(self.event, stamp=now)[0], 503)
            now += 120
            self.assertEqual(self.post(self.event, stamp=now)[0], 200)
            self.assertEqual(self.exchange(future)[0], 409)
            now += 1
            self.assertEqual(self.exchange(future)[0], 401)
            self.assertEqual(self.post(self.event, stamp=now)[0], 200)
        self.assertEqual(r.stats()['replay'], 1)
        self.assertEqual(len(self.events), 4)

    def test_only_fixed_paths_json_and_unambiguous_framing(self):
        self.start()
        for opts in ({'path': EVENT + '?a=1'}, {'path': '//' + EVENT[1:]},
                     {'path': f'http://{HOST}:{self.port}{EVENT}'}, {'method': 'GET'},
                     {'headers': {'Host': 'example.invalid'}}, {'headers': {'Via': 'proxy'}},
                     {'headers': {'Transfer-Encoding': 'chunked'}},
                     {'headers': {'Content-Encoding': 'gzip'}},
                     {'headers': {'Content-Type': 'text/plain'}},
                     {'headers': {'Content-Type': 'application/json; charset=gbk'}},
                     {'headers': {'Content-Length': '-1'}}, {'extra': 'content-length: 9\r\n'},
                     {'extra': 'x-studio-time: 1\r\n'}, {'extra': ' folded\r\n'}):
            with self.subTest(opts=opts):
                self.assertIn(self.post(self.event, **opts)[0], (400, 404, 405, 415))
        self.assertEqual(self.post(b'', headers={'Content-Length': 12 * 1024**2 + 1})[0], 413)
        self.assertFalse(self.events)

    def test_group_run_and_exact_field_types(self):
        self.start()
        for overrides in ({'challenge': 'A' * 32}, {'challenge': 1}, {'challenge': 'a' * 31},
                          {'group': GROUP + '0'}, {'group': int(GROUP)}, {'run': self.run}):
            self.assertIn(self.post(dict(self.permit, **overrides), PERMIT)[0], (400, 403))
        base = dict(group=GROUP, run=self.run, id='42:0')
        invalid = [b'\xff', b'{', b'[]', b'{"id":"duplicate",' + json.dumps(self.event).encode()[1:],
                   dict(self.event, group=GROUP + ' '), dict(self.event, run=secrets.token_hex(16)),
                   dict(self.event, sender='private'), dict(self.event, id='a' * 129),
                   dict(self.event, id=42), dict(self.event, id=''), dict(self.event, text=12),
                   dict(self.event, text='\ud800'), dict(self.event, image_b64='YWJj'),
                   dict(self.event, unavailable=True), base, dict(base, unavailable=1),
                   dict(base, unavailable=False), dict(base, image_b64='bad%'),
                   dict(base, image_b64='AA='), dict(base, image_b64=1)]
        for item in invalid:
            self.assertIn(self.post(item)[0], (400, 403))
        self.assertEqual(self.events, [])

    def test_text_image_and_json_inclusive_limits(self):
        self.start(callback=lambda data: {'accepted': False})
        text = '文' * 1_000_000
        self.assertEqual(self.post(dict(self.event, id='a' * 128, text=text))[0], 200)
        self.assertEqual(self.post(dict(self.event, text=text + '文'))[0], 413)
        # 8 MiB is 2 mod 3: removing its one padding character adds exactly one byte.
        prefix = b'A' * (((8 * 1024**2 + 2) // 3) * 4 - 1)
        image = json.dumps(dict(group=GROUP, run=self.run, id='42:1', image_b64='')).encode()
        raw = image[:-2] + prefix + b'="}'
        self.assertEqual(self.post(raw.ljust(12 * 1024**2))[0], 200)
        self.assertEqual(self.post(raw[:-3] + b'A"}')[0], 413)

    def test_callback_failure_is_private_and_releases_slot(self):
        def callback(data):
            if data['id'] == '42:0':
                raise RuntimeError(self.secret + data['text'])
            return {'accepted': False, 'private': self.secret}

        r = self.start(callback=callback)
        output = io.StringIO()
        with contextlib.redirect_stderr(output), contextlib.redirect_stdout(output):
            status, _, body = self.post(self.event)
            self.assertEqual(status, 500)
            self.assertEqual(json.loads(body), {'accepted': False})
            status, _, body = self.post(dict(self.event, id='43:0'))
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {'accepted': False})
        self.assertEqual(output.getvalue(), '')
        self.assertEqual(r.stats()['errors'], 1)

    def test_total_read_deadline_not_per_chunk(self):
        r = self.start()
        packet = self.wire(self.event)
        cut = packet.index(b'\r\n\r\n') + 5
        with patch.object(receiver, '_READ_SECONDS', 0.6), self.connect() as sock:
            sock.sendall(packet[:cut])
            # Stop writing halfway through the budget. A per-chunk timeout would
            # wait a further 600 ms after the final byte.
            for _ in range(3):
                self.assertFalse(select.select([sock], [], [], 0.1)[0])
                sock.sendall(packet[cut:cut + 1])
                cut += 1
            self.assertTrue(select.select([sock], [], [], 0.48)[0])
            self.assertEqual(response(sock)[0], 408)
        self.assertEqual(r.stats()['timeouts'], 1)
        self.assertFalse(self.events)

    def test_late_body_at_timeout_releases_slot(self):
        slots = threading.BoundedSemaphore(1)
        r = self.start(slots=slots)
        packet = self.wire(self.event)
        sending, finish = threading.Event(), threading.Event()
        send = receiver._send

        def pause(sock, response):
            sending.set()
            finish.wait(2)
            send(sock, response)

        with patch.object(receiver, '_READ_SECONDS', 0.15), patch.object(receiver, '_send', pause), self.connect() as sock:
            sock.sendall(packet[:-1])
            try:
                self.assertTrue(sending.wait(2))
                sock.sendall(packet[-1:])
            finally:
                finish.set()
            self.assertTrue(slots.acquire(timeout=2))
            slots.release()
        stats = r.stats()
        self.assertEqual((stats['timeouts'], stats['events'], stats['active']), (1, 0, 0))
        self.assertFalse(self.events)

    def test_stop_interrupts_partial_headers_and_body(self):
        r = self.start()
        packet = self.wire(self.event)
        with self.connect() as one, self.connect() as two:
            one.sendall(packet[:7])
            two.sendall(packet[:-1])
            deadline = time.monotonic() + 1
            while r.stats()['active'] != 2:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.005)
            with self.connect() as idle:
                self.assertEqual(response(idle)[0], 503)
            r.stop()
            for sock in (one, two):
                sock.settimeout(1)
                try:
                    self.assertEqual(sock.recv(1), b'')
                except (ConnectionResetError, ConnectionAbortedError):
                    pass
            self.assertEqual(r.stats()['active'], 0)
            self.assertFalse(self.events)
            self.start(self.port, run=secrets.token_hex(16))
            self.assertEqual(self.exchange(packet)[0], 403)

    def test_capacity_checked_only_for_authenticated_valid_permit_outside_lock(self):
        checks = []
        available = False

        def capacity():
            # Bound the wait even if a regression invokes this under the receiver lock.
            if not r._lock.acquire(timeout=0.5):
                raise RuntimeError('locked')
            r._lock.release()
            checks.append(r.stats()['permits'])
            return available

        r = self.start(can_accept=capacity)
        self.assertEqual(self.post(self.permit, PERMIT, direction='response')[0], 401)
        self.assertEqual(self.post(dict(self.permit, group='9'), PERMIT)[0], 403)
        self.assertEqual(self.post(dict(self.permit, challenge='bad'), PERMIT)[0], 400)
        self.assertEqual(self.post(self.event)[0], 200)  # Only permits consult queue capacity.
        self.assertEqual(checks, [])
        packet = self.wire(self.permit, PERMIT)
        status, headers, raw = self.exchange(packet)
        self.assertEqual(status, 503)
        self.assertNotIn('X-Studio-Signature', headers)
        self.assertEqual(json.loads(raw), {'accepted': False})
        self.assertEqual(r.stats()['busy'], 1)
        self.assertEqual(r.stats()['permits'], 0)
        available = True
        self.assertEqual(self.exchange(packet)[0], 409)
        self.assertEqual(self.post(self.permit, PERMIT)[0], 200)
        self.assertEqual(checks, [0, 0])
        self.assertEqual(r.stats()['permits'], 1)

    def test_capacity_error_fails_closed_without_leaking_or_losing_slots(self):
        def broken():
            raise OSError(self.secret)

        slots = threading.BoundedSemaphore(2)
        r = self.start(slots=slots, can_accept=broken)
        for _ in range(3):
            status, headers, raw = self.post(self.permit, PERMIT)
            self.assertEqual(status, 500)
            self.assertNotIn('X-Studio-Signature', headers)
            self.assertEqual(json.loads(raw), {'accepted': False})
        self.assertEqual(r.stats()['errors'], 3)
        self.assertEqual(r.stats()['permits'], 0)
        self.assertTrue(slots.acquire(timeout=1))
        self.assertTrue(slots.acquire(timeout=1))
        slots.release(2)

    def test_stop_during_capacity_check_does_not_issue_permit_or_release_early(self):
        slots = threading.BoundedSemaphore(2)
        entered, finish = threading.Event(), threading.Event()

        def slow_capacity():
            entered.set()
            finish.wait(5)
            return True

        old = self.start(slots=slots, can_accept=slow_capacity)
        self.addCleanup(finish.set)
        with self.connect() as client:
            client.sendall(self.wire(self.permit, PERMIT))
            self.assertTrue(entered.wait(1))
            start = time.monotonic()
            old.stop()
            self.assertLess(time.monotonic() - start, 1)
            self.assertTrue(slots.acquire(blocking=False))
            self.assertFalse(slots.acquire(blocking=False))
            finish.set()
            self.assertTrue(slots.acquire(timeout=1))
            slots.release(2)
        self.assertEqual(old.stats()['permits'], 0)

    def test_slots_shared_across_stop_reload_and_rebind_until_old_callbacks_finish(self):
        slots = threading.BoundedSemaphore(2)
        entered = [threading.Event(), threading.Event()]
        finish = [threading.Event(), threading.Event()]

        def blocked(event):
            i = int(event['id'][-1])
            entered[i].set()
            finish[i].wait(6)
            return {'accepted': True}

        old = self.start(slots=slots, callback=blocked)
        for flag in finish:
            self.addCleanup(flag.set)
        with self.connect() as a, self.connect() as b:
            for i, client in enumerate((a, b)):
                client.sendall(self.wire(dict(self.event, id=f'42:{i}')))
                self.assertTrue(entered[i].wait(1))
            old.stop()
            # Load a distinct module, as discovery does on a plugin refresh.
            reloaded = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(reloaded)
            new_run = secrets.token_hex(16)
            new = self.start(self.port, run=new_run, slots=slots, module=reloaded)
            fresh = dict(self.event, run=new_run)
            self.assertEqual(self.post(self.permit, PERMIT)[0], 503)
            self.assertEqual(self.post(fresh)[0], 503)
            self.assertEqual(new.stats()['busy'], 2)
            self.assertEqual(new.stats()['active'], 0)
            self.assertFalse(self.events)
            # Exactly one released slot; no polling or sleep to guess callback exit.
            finish[0].set()
            self.assertTrue(slots.acquire(timeout=1))
            self.assertFalse(slots.acquire(blocking=False))
            slots.release()
            self.assertEqual(self.post(fresh)[0], 200)
            self.assertEqual(self.events, [fresh])
            new.stop()
            newest = self.start(self.port, run=secrets.token_hex(16), slots=slots)
            self.assertTrue(slots.acquire(timeout=1))
            self.assertEqual(self.post(self.permit, PERMIT)[0], 503)
            finish[1].set()
            self.assertTrue(slots.acquire(timeout=1))
            slots.release(2)
            self.assertEqual(self.post(self.permit, PERMIT)[0], 200)
            self.assertEqual(newest.stats()['permits'], 1)
        self.assertEqual(old.stats()['accepted'], 0)

    def test_worker_start_failure_returns_shared_slot(self):
        slots = threading.BoundedSemaphore(2)
        r = self.start(slots=slots)
        with patch.object(threading.Thread, 'start', side_effect=RuntimeError('no worker')):
            self.assertEqual(self.post(self.permit, PERMIT)[0], 503)
        self.assertEqual(r.stats()['errors'], 1)
        self.assertTrue(slots.acquire(blocking=False))
        self.assertTrue(slots.acquire(blocking=False))
        slots.release(2)
        self.assertEqual(self.post(self.permit, PERMIT)[0], 200)

    def test_parallel_replay_overload_stop_and_new_generation(self):
        entered = [threading.Event(), threading.Event()]
        finished = [threading.Event(), threading.Event()]
        release = threading.Event()

        def slow(data):
            index = int(data['id'][-1])
            entered[index].set()
            release.wait(6)
            finished[index].set()
            return {'accepted': True}

        old = self.start(callback=slow)
        self.addCleanup(release.set)
        packet = self.wire(self.event)
        with self.connect() as one, self.connect() as two:
            one.sendall(packet)
            self.assertTrue(entered[0].wait(1))
            # The second connection already holds the second slot, even before headers.
            self.assertEqual(self.post(self.permit, PERMIT)[0], 503)
            two.sendall(packet)
            self.assertEqual(response(two)[0], 409)
        with self.connect() as third:
            third.sendall(self.wire(dict(self.event, id='42:1')))
            self.assertTrue(entered[1].wait(1))
            self.assertEqual(self.post(self.event)[0], 503)
            self.assertEqual(old.stats()['active'], 2)
            self.assertGreaterEqual(old.stats()['busy'], 2)
            start = time.monotonic()
            old.stop()
            self.assertLess(time.monotonic() - start, 1)
            self.assertFalse(any(event.is_set() for event in finished))
            new_run = secrets.token_hex(16)
            self.start(self.port, run=new_run)
            self.assertEqual(self.exchange(packet)[0], 403)
            fresh = dict(self.event, run=new_run)
            self.assertEqual(self.post(fresh)[0], 200)
            release.set()
            self.assertTrue(all(event.wait(1) for event in finished))
        self.assertEqual(old.stats()['accepted'], 0)
        self.assertEqual(self.events, [fresh])


if __name__ == '__main__':
    unittest.main()
