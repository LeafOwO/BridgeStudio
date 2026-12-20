"""One generation of the loopback-only QQ inbox transport. No host routes or storage."""
from __future__ import annotations

import hashlib
import hmac
from http import HTTPStatus
import json
import re
import secrets
import socket
import threading
import time
from typing import Callable


_PERMIT = '/v1/permit'
_EVENT = '/v1/event'
_MAX_HEADER = 16 * 1024
_MAX_BODY = 12 * 1024 * 1024
_MAX_IMAGE = 8 * 1024 * 1024
_READ_SECONDS = 6
_CLOCK_WINDOW = 60
_NONCE_LIMIT = 4096
_HEX32 = re.compile('[0-9a-f]{32}')


class _Reject(Exception):
    def __init__(self, status: int):
        self.status = status


def _sign(key, direction, path, stamp, nonce, raw):
    prefix = f'{direction}\n{path}\n{stamp}\n{nonce}\n'.encode('ascii')
    mac = hmac.new(key, prefix, hashlib.sha256)
    mac.update(raw)
    return mac.hexdigest()


def _response(status, raw=b'{"accepted":false}', extra=''):
    head = (f'HTTP/1.1 {status} {HTTPStatus(status).phrase}\r\n'
            'Connection: close\r\nContent-Type: application/json\r\n'
            f'Content-Length: {len(raw)}\r\n{extra}\r\n')
    return head.encode('ascii') + raw


def _send(sock, packet):
    try:
        sock.settimeout(0.1)
        sock.sendall(packet)
    except OSError:
        pass  # Peer left, or stop() closed the connection.


def _read_request(sock, deadline, port):
    # A socket inactivity timeout alone would let a trickle extend the read forever.
    def read(size):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        sock.settimeout(remaining)
        chunk = sock.recv(size)
        if not chunk:
            raise _Reject(400)
        return chunk

    buf = bytearray()
    end = -1
    while end < 0:
        start = len(buf)
        if start >= _MAX_HEADER:
            raise _Reject(431)
        buf.extend(read(_MAX_HEADER - start))
        end = buf.find(b'\r\n\r\n', max(0, start - 3))

    # One strict origin-form request per socket. Never normalize a URL or follow a proxy.
    first, *lines = buf[:end].decode('ascii').split('\r\n')
    parts = first.split(' ')
    if len(parts) != 3 or parts[2] not in ('HTTP/1.0', 'HTTP/1.1'):
        raise _Reject(400)
    method, path, version = parts
    if method != 'POST':
        raise _Reject(405)
    if path not in (_PERMIT, _EVENT):
        raise _Reject(404)
    headers = {}
    for line in lines:
        name, sep, value = line.partition(':')
        name = name.lower()
        if (not sep or not re.fullmatch(r"[a-z0-9!#$%&'*+.^_`|~-]+", name)
                or name in headers or not re.fullmatch(r'[\t -~]*', value)):
            raise _Reject(400)
        if (name in ('transfer-encoding', 'content-encoding', 'forwarded', 'via', 'expect')
                or name.startswith(('proxy-', 'x-forwarded-'))):
            raise _Reject(400)
        headers[name] = value.strip(' \t')
    if version == 'HTTP/1.1' or 'host' in headers:
        if headers.get('host') != f'127.0.0.1:{port}':
            raise _Reject(400)
    if not re.fullmatch(r'application/json(?:\s*;\s*charset\s*=\s*(?:utf-8|"utf-8"))?',
                        headers.get('content-type', '').lower()):
        raise _Reject(415)
    length = headers.get('content-length', '')
    if not re.fullmatch('[0-9]{1,10}', length):
        raise _Reject(400)
    size = int(length)
    if size > _MAX_BODY:
        raise _Reject(413)
    raw = buf[end + 4:]
    if not size or len(raw) > size:
        raise _Reject(400)
    stamp = headers.get('x-studio-time', '')
    nonce = headers.get('x-studio-nonce', '')
    signature = headers.get('x-studio-signature', '')
    if (not re.fullmatch('[0-9]{1,12}', stamp) or not _HEX32.fullmatch(nonce)
            or not re.fullmatch('[0-9a-f]{64}', signature)):
        raise _Reject(401)
    while len(raw) < size:
        raw.extend(read(min(size - len(raw), 65536)))
    if time.monotonic() > deadline:
        raise TimeoutError
    return path, stamp, nonce, signature, raw


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise _Reject(400)
    return obj


def _validate_event(data):
    fields = data.keys() - {'group', 'run', 'id', 'sender'}
    msg_id = data.get('id')
    if not isinstance(msg_id, str) or not 1 <= len(msg_id) <= 128 or len(fields) != 1:
        raise _Reject(400)
    sender = data.get('sender')
    if sender is not None and (not isinstance(sender, str)
                               or not re.fullmatch(r'[1-9][0-9]{0,19}', sender)):
        raise _Reject(400)
    msg_id.encode('utf-8')  # Exclude lone surrogates from escaped JSON strings.
    field = fields.pop()
    value = data[field]
    if field == 'unavailable' and value is True:
        return
    if not isinstance(value, str) or not value:
        raise _Reject(400)
    if field == 'text':
        if len(value) > 16 * 1024:
            raise _Reject(413)
        value.encode('utf-8')
    elif field == 'image_b64':
        # Check exact decoded length without making a second copy of the image.
        padding = 2 if value.endswith('==') else int(value.endswith('='))
        if len(value) // 4 * 3 - padding > _MAX_IMAGE:
            raise _Reject(413)
        if len(value) % 4 or not re.fullmatch('[A-Za-z0-9+/]+={0,2}', value):
            raise _Reject(400)
    else:
        raise _Reject(400)


class Receiver:
    """start() binds synchronously. After stop(), create a new instance with a new run."""

    def __init__(self, port: int, secret: str, groups: set[str], run: str,
                 on_event: Callable[[dict], dict]):
        self.port = port
        # The host may replace these before start(), sharing slots across reloads.
        self.slots = threading.BoundedSemaphore(2)
        self.can_accept: Callable[[], bool] | None = None
        self._key = bytes.fromhex(secret)
        self._groups = frozenset(groups)
        self._run = run
        self._on_event = on_event
        self._lock = threading.Lock()
        self._listener = None
        self._thread = None
        self._clients = set()
        self._nonces = {}
        self._counts = dict(permits=0, events=0, accepted=0, rejected=0, replay=0,
                            busy=0, timeouts=0, errors=0)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts, active=len(self._clients))

    def start(self) -> None:
        with self._lock:
            if self._listener is not None:
                return
            if self._key is None:
                raise RuntimeError('receiver retired')
            listener = socket.create_server(('127.0.0.1', self.port), backlog=8)
            try:
                listener.settimeout(0.05)
                self.port = listener.getsockname()[1]
                self._listener = listener
                self._thread = threading.Thread(target=self._serve, args=(listener,),
                                                name='qqinbox-listen', daemon=True)
                self._thread.start()
            except BaseException:
                self._listener = self._thread = None
                listener.close()
                raise

    def stop(self) -> None:
        with self._lock:
            listener, thread = self._listener, self._thread
            self._listener = self._thread = None
            self._key = self._on_event = self.can_accept = None
            self._nonces.clear()
            clients, self._clients = self._clients, set()
        if listener is not None:
            listener.close()
        for sock in clients:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()
        if thread is not None:
            thread.join(timeout=0.25)  # Only the accept loop, never a callback thread.

    def _serve(self, listener):
        while True:
            try:
                sock, _ = listener.accept()
            except (TimeoutError, ConnectionAbortedError, ConnectionResetError):
                continue
            except OSError:
                return
            deadline = time.monotonic() + _READ_SECONDS
            with self._lock:
                if self._listener is None:
                    sock.close()
                    return
                slots = self.slots
                if slots.acquire(blocking=False):
                    self._clients.add(sock)
                    try:
                        threading.Thread(target=self._handle, args=(sock, deadline, slots),
                                         name='qqinbox-request', daemon=True).start()
                        continue
                    except RuntimeError:
                        self._clients.discard(sock)
                        slots.release()
                        self._counts['errors'] += 1
                self._counts['busy'] += 1
            with sock:
                # Avoid a Windows reset racing the client's write or the 503. Give
                # each side a bounded turn; no worker, parsing or full body drain.
                try:
                    sock.settimeout(0.02)
                    sock.recv(_MAX_HEADER)
                except OSError:
                    pass
                _send(sock, _response(503))
                try:
                    sock.shutdown(socket.SHUT_WR)
                    sock.settimeout(0.02)
                    sock.recv(_MAX_HEADER)
                except OSError:
                    pass

    def _authenticate(self, path, stamp, nonce, signature, raw):
        with self._lock:
            key = self._key
        if key is None or not hmac.compare_digest(
                signature, _sign(key, 'request', path, stamp, nonce, raw)):
            raise _Reject(401)
        with self._lock:
            now = int(time.time())
            if self._listener is None or abs(now - int(stamp)) > _CLOCK_WINDOW:
                raise _Reject(401)
            if self._nonces.get(nonce, -1) >= now:
                self._counts['replay'] += 1
                raise _Reject(409)
            # Keep even future-dated requests through the last valid second. Never
            # evict a live nonce to make room for new traffic.
            if len(self._nonces) >= _NONCE_LIMIT:
                self._nonces = {n: end for n, end in self._nonces.items() if end >= now}
                if len(self._nonces) >= _NONCE_LIMIT:
                    self._counts['busy'] += 1
                    raise _Reject(503)
            self._nonces[nonce] = int(stamp) + _CLOCK_WINDOW

    def _dispatch(self, path, stamp, nonce, signature, raw):
        self._authenticate(path, stamp, nonce, signature, raw)
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_object)
        if not isinstance(data, dict) or not isinstance(data.get('group'), str):
            raise _Reject(400)
        if data['group'] not in self._groups:
            raise _Reject(403)
        if path == _PERMIT:
            challenge = data.get('challenge')
            if (data.keys() != {'group', 'challenge'} or not isinstance(challenge, str)
                    or not _HEX32.fullmatch(challenge)):
                raise _Reject(400)
            # The controller may acquire its own lock or call stats(). Recheck
            # retirement under our lock before signing, not while consulting it.
            can_accept = self.can_accept
            if can_accept is not None:
                try:
                    available = can_accept()
                except Exception:
                    raise _Reject(500) from None
                if not available:
                    with self._lock:
                        self._counts['busy'] += 1
                    raise _Reject(503)
            body = json.dumps(dict(data, run=self._run), separators=(',', ':')).encode()
            stamp, nonce = str(int(time.time())), secrets.token_hex(16)
            with self._lock:
                if self._listener is None:
                    raise _Reject(503)
                sig = _sign(self._key, 'response', path, stamp, nonce, body)
                self._counts['permits'] += 1
            return _response(200, body, f'X-Studio-Time: {stamp}\r\nX-Studio-Nonce: {nonce}\r\n'
                             f'X-Studio-Signature: {sig}\r\n')

        if data.get('run') != self._run:
            raise _Reject(403)
        _validate_event(data)
        with self._lock:
            callback = self._on_event
            if callback is None:
                raise _Reject(503)
        # The controller checks run again before committing any late result.
        try:
            accepted = callback(data)['accepted']
            if not isinstance(accepted, bool):
                raise _Reject(500)
        except Exception:
            raise _Reject(500) from None
        with self._lock:
            if self._listener is None:
                raise _Reject(503)
            self._counts['events'] += 1
            self._counts['accepted'] += int(accepted)
        return _response(200, b'{"accepted":true}' if accepted else b'{"accepted":false}')

    def _handle(self, sock, deadline, slots):
        try:
            with sock:
                try:
                    packet = self._dispatch(*_read_request(sock, deadline, self.port))
                except _Reject as exc:
                    status = exc.status
                except TimeoutError:
                    status = 408
                except (ValueError, RecursionError):
                    status = 400
                except OSError:
                    return
                except Exception:
                    status = 500
                else:
                    _send(sock, packet)
                    return
                with self._lock:
                    if self._listener is None:
                        return
                    self._counts['errors' if status == 500 else 'rejected'] += 1
                    if status == 408:
                        self._counts['timeouts'] += 1
                _send(sock, _response(status))
        finally:
            # stop() closes sockets but cannot retire an in-flight callback's slot.
            with self._lock:
                self._clients.discard(sock)
                slots.release()
