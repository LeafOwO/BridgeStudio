"""Fixed-origin Civitai HTTPS transport. No cookies, proxy discovery, redirects or stored credentials."""
from __future__ import annotations

import http.client
import json
import re
import ssl
import time
from contextlib import contextmanager
from urllib.parse import urlencode

from . import normalize

OFFICIAL = 'civitai.com'
MIRROR = 'civitai.red'
_proxy_port = 0
_MAX_BYTES = 8 * 1024 * 1024
_PATHS = {'images': '/api/v1/images', 'models': '/api/v1/models', 'me': '/api/v1/me'}
_SORTS = {'images': ('Most Reactions', 'Most Comments', 'Newest'),
          'models': ('Highest Rated', 'Most Downloaded', 'Newest')}
_TYPES = ('Checkpoint', 'TextualInversion', 'Hypernetwork', 'AestheticGradient', 'LORA',
          'LoCon', 'DoRA', 'Controlnet', 'Poses', 'Upscaler', 'MotionModule', 'VAE', 'Other')


class ClientError(Exception):
    def __init__(self, code, status=None):
        self.code = self.message = code
        self.status = status
        super().__init__(code)


def _require(ok):
    if not ok:
        raise ClientError('bad_param')


def set_proxy_port(port):
    """Use direct HTTPS (0) or an explicit loopback HTTP CONNECT port for new requests."""
    global _proxy_port
    _require(type(port) is int and (port == 0 or 1024 <= port <= 65535))
    _proxy_port = port


def _params(kind, p):
    allowed = {'images': {'username', 'model_id', 'version_id', 'has_prompt', 'keyword'},
               'models': {'query', 'types'}}
    _require(isinstance(p, dict) and not set(p) - allowed[kind] - {'sort', 'limit', 'page', 'cursor', 'period'})
    args = {'limit': p.get('limit', 20)}
    if kind == 'images':
        args['nsfw'] = 'false'
    _require(type(args['limit']) is int and 1 <= args['limit'] <= 100)
    for name, param in [('model_id', 'modelId'), ('version_id', 'modelVersionId'), ('page', 'page')]:
        if name in p:
            _require(type(p[name]) is int and 0 < p[name] < 2**53)
            args[param] = p[name]
    if 'cursor' in p:
        _require('page' not in p and normalize.cursor(p['cursor']) is not None)
        args['cursor'] = normalize.cursor(p['cursor'])
    for name in ('username', 'query', 'keyword'):
        if name in p:
            value = p[name]
            _require(isinstance(value, str) and len(value) <= 128 and normalize.text(value, 128)
                     and not re.search(r'[\x00-\x1f\\]|^[a-zA-Z]:/|^/', value))
            if name != 'keyword':
                args[name] = value.strip()
    for name, values in [('sort', _SORTS[kind]), ('period', ('AllTime', 'Year', 'Month', 'Week', 'Day'))]:
        if name in p:
            _require(p[name] in values)
            args[name] = p[name]
    if 'types' in p:
        types = [p['types']] if isinstance(p['types'], str) else p['types']
        _require(isinstance(types, list) and 1 <= len(types) <= len(_TYPES) and all(t in _TYPES for t in types))
        args['types'] = list(dict.fromkeys(types))
    _require(type(p.get('has_prompt', False)) is bool)
    return args


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return min(6, left)


@contextmanager
def _https(host, path, headers, deadline, *, post_body=None):
    if host == 'blobs-b2.civitai.com':
        _require(type(path) is str and re.fullmatch(r'/file/blobs-managed-public/[A-Za-z0-9]{26}', path))
    else:
        _require(host in (OFFICIAL, MIRROR, 'image.civitai.com'))
    _require(post_body is None or (host == OFFICIAL and type(post_body) is bytes))
    # Only origin headers go into the TLS request. CONNECT gets no caller headers.
    headers = {k: v for k, v in headers.items()
               if k in ('Accept', 'Accept-Encoding', 'User-Agent', 'Content-Type')
               or (host == OFFICIAL and k == 'Authorization')}
    port = _proxy_port  # One route per connection, even if settings change during I/O.
    target = ('127.0.0.1', port) if port else (host,)
    conn = http.client.HTTPSConnection(*target, timeout=min(4, _remaining(deadline)),
                                       context=ssl.create_default_context())
    try:
        conn.set_debuglevel(0)
        if port:
            # HTTPSConnection verifies the tunnel destination, not the loopback host.
            conn.set_tunnel(host, 443)
        if post_body is None:
            conn.request('GET', path, headers=headers)
        else:
            conn.request('POST', path, body=post_body, headers=headers)
        sock = conn.sock
        sock.settimeout(_remaining(deadline))
        with conn.getresponse() as response:
            def chunks():
                while True:
                    sock.settimeout(_remaining(deadline))
                    chunk = response.read1(32768)
                    if not chunk:
                        break
                    yield chunk
            yield response.status, response.headers, chunks()
    finally:
        conn.close()


def _reject_constant(_):
    raise ValueError


def _request(kind, host, args, key, transport, deadline):
    headers = {'Accept': 'application/json', 'Accept-Encoding': 'identity', 'User-Agent': 'BridgeStudio/1'}
    if host == OFFICIAL and key:
        headers['Authorization'] = 'Bearer ' + key
    path = _PATHS[kind] + ('?' + urlencode(args, doseq=True) if args else '')
    try:
        with transport(host, path, headers, deadline) as (status, h, chunks):
            if 300 <= status < 400:
                raise ClientError('redirect', status)
            if 500 <= status < 600:
                raise ClientError('server', status)
            if status != 200:
                raise ClientError({401: 'unauthorized', 403: 'forbidden', 429: 'rate_limited',
                                   404: 'missing'}.get(status, 'http'), status)
            mime = h.get('Content-Type', '').split(';')[0].strip().lower()
            if mime != 'application/json' or h.get('Content-Encoding', 'identity').lower() != 'identity':
                raise ClientError('format')
            length = h.get('Content-Length')
            if length is not None:
                if not re.fullmatch('[0-9]+', length):
                    raise ClientError('format')
                if len(length) > 12 or int(length) > _MAX_BYTES:
                    raise ClientError('too_large')
            raw = bytearray()
            for chunk in chunks:
                _remaining(deadline)
                if len(raw) + len(chunk) > _MAX_BYTES:
                    raise ClientError('too_large')
                raw.extend(chunk)
            if length is not None and len(raw) != int(length):
                raise ClientError('format')
            _remaining(deadline)
            data = json.loads(raw.decode('utf-8'), parse_constant=_reject_constant)
            if not isinstance(data, dict):
                raise ClientError('format')
            return data
    except ssl.SSLError:
        raise ClientError('tls') from None
    except (OSError, http.client.RemoteDisconnected):
        raise ClientError('network') from None
    except (ValueError, RecursionError, http.client.HTTPException):
        raise ClientError('format') from None


def _fetch(kind, args, key, allow_mirror, transport):
    _require(type(allow_mirror) is bool and isinstance(key, str) and
             (key == '' or re.fullmatch(r'[!-~]{1,1024}', key)))
    deadline = time.monotonic() + 18
    get = transport or _https
    try:
        return OFFICIAL, _request(kind, OFFICIAL, args, key, get, deadline)
    except ClientError as exc:
        if kind == 'me' or not allow_mirror or exc.code not in ('network', 'server'):
            raise
    return MIRROR, _request(kind, MIRROR, args, '', get, deadline)


def _search(kind, params, key, allow_mirror, transport, on_media=None):
    p = {} if params is None else params
    args = _params(kind, p)
    site, data = _fetch(kind, args, key, allow_mirror, transport)
    rows = data.get('items')
    if not isinstance(rows, list):
        raise ClientError('format')
    project = normalize.image if kind == 'images' else normalize.model
    projected = [(row, item) for row in rows[:args['limit']] if (item := project(row, site)) is not None]
    if rows and not projected:
        raise ClientError('format')
    if kind == 'images':
        from . import media
        word = p.get('keyword', '').strip().casefold()
        items, seen = [], set()
        for row, item in projected:
            positive = item['fields']['positive']
            if (not media.suitable(row) or item['id'] in seen or (p.get('has_prompt') and not positive)
                    or word not in positive.casefold()):
                continue
            seen.add(item['id'])
            items.append(item)
            if on_media is not None and media.valid_url(row.get('url')):
                on_media(site, item['id'], row['url'])
    else:
        items = [item for _, item in projected]
    meta = data.get('metadata')
    meta = meta if isinstance(meta, dict) else {}
    return {'site': site, 'items': items, 'next_cursor': normalize.cursor(meta.get('nextCursor')),
            'page': normalize.identifier(meta.get('currentPage')), 'total_pages': normalize.identifier(meta.get('totalPages'))}


def images(params=None, *, key='', allow_mirror=False, transport=None, on_media=None):
    # Only the local ticket owner receives CDN URLs; never include them in the projection.
    _require(on_media is None or callable(on_media))
    return _search('images', params, key, allow_mirror, transport, on_media)


def models(params=None, *, key='', allow_mirror=False, transport=None):
    return _search('models', params, key, allow_mirror, transport)


def me(*, key, transport=None):
    _require(bool(key))
    site, data = _fetch('me', {}, key, False, transport)
    uid = normalize.identifier(data.get('id'))
    name = normalize.text(data.get('username'), 128)
    if not uid and not name:
        raise ClientError('format')
    return {'site': site, 'id': uid, 'username': name}
