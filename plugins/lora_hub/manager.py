"""Explicit, bounded LoRA Manager operations. One Manager per plugin generation.

The host checks local admin, confirmation and the verified Civitai version. Only
explicit manager actions do I/O; no ambient HTTP session, general proxy or background polling.
"""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import stat
import threading
import time
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from agentbridge.output import CliError

_PREFIX = '/api/lm/loras/'
_PAGE_SIZE = 100
_MAX_PAGES = 100
_JSON_LIMIT = 8 << 20
_HTML_LIMIT = 1 << 20
_TOTAL_LIMIT = 32 << 20
_FILE_LIMIT = 4 << 30
_REQUEST_SECONDS = 6.0
_TOTAL_SECONDS = 45.0
_TTL = 15 * 60
_SLOTS = threading.BoundedSemaphore(2)
_SHA = re.compile(r'[0-9a-f]{64}')
_DEVICE = re.compile(r'(?:con|prn|aux|nul|clock\$|conin\$|conout\$|(?:com|lpt)[0-9¹²³])', re.I)
_UNSAFE = re.compile(r'[\x00-\x1f\x7f-\x9f\ud800-\udfff<>:"/\\|?*]')
_ABSOLUTE = re.compile(r'(?:[a-z]:[/\\]|\\|(?:^|[\s(=])\/|://|(?:^|[?&])(?:token|key|path)=)', re.I)
_LOGIN = re.compile(r'''<input\b[^>]*(?:password|autocomplete\s*=\s*['"]?username)|'''
                    r'''<(?:title|form)\b[^<]*(?:log[ -]?in|sign[ -]?in|登录|登入)|'''
                    r'''<meta\b[^>]*http-equiv\s*=\s*['"]?refresh|'''
                    r'''<meta\b[^>]*frame-ancestors''', re.I)


def _endpoint(base):
    # No URL normalization, DNS, implicit port, userinfo, path or query.
    match = re.fullmatch(r'http://(\[[0-9a-fA-F:]+\]|[0-9.]+):([1-9][0-9]{0,4})/?', base)
    if not match:
        return None
    host, port = match[1].strip('[]'), int(match[2])
    if not ipaddress.ip_address(host).is_loopback or port > 65535:
        return None
    from agentbridge import config
    if port == int(config.load().get('web_port') or 8196):
        return None
    return host, port


def _invalid():
    raise CliError('upstream', '管理器响应格式不兼容', data={'reason': 'format'})


def _stale():
    raise CliError('stale', '管理器快照、模型位置或内容已失效', '请重新同步核实。')


def _check(check):
    try:
        check()
    except CliError:
        raise
    except Exception:
        raise CliError('stale', '该任务已退役') from None


def _timeout():
    raise CliError('upstream', '管理器操作超时', data={'reason': 'timeout'})


def _too_large():
    raise CliError('upstream', '管理器响应超出容量限制', data={'reason': 'limit'})


def _http_error(status):
    if status in (401, 403, 407):
        reason, message = 'auth', '管理器需要认证或拒绝访问'
    elif status in (404, 405):
        reason, message = 'unsupported', '管理器未安装或不支持该接口'
    elif 300 <= status < 400:
        reason, message = 'redirect', '管理器返回重定向，已拒绝'
    else:
        reason, message = 'http', '管理器请求失败'
    raise CliError('upstream', f'{message}（HTTP {status}）', data={'reason': reason, 'status': status})


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        _invalid()
    return obj


def _can_embed(headers, body):
    if any(headers.get_all(k) for k in ('WWW-Authenticate', 'Proxy-Authenticate', 'Location',
                                        'Refresh', 'X-Frame-Options')):
        return False
    for policy in headers.get_all('Content-Security-Policy', []):
        for directive in re.split('[;,]', policy.lower()):
            parts = directive.split()
            if parts and parts[0] == 'frame-ancestors' and parts[1:] != ['*']:
                return False
    text = body.decode('utf-8-sig')
    return bool(re.search(r'<(?:!doctype\s+html|html|head|body)\b', text, re.I) and not _LOGIN.search(text))


def _interrupt(sock):
    # A socket inactivity timeout alone cannot bound trickled headers/chunks.
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class _Operation:
    def __init__(self, endpoint, check):
        self.endpoint = endpoint
        self.check = check
        self.deadline = time.monotonic() + _TOTAL_SECONDS
        self.remaining = _TOTAL_LIMIT

    def tick(self):
        _check(self.check)
        if time.monotonic() >= self.deadline:
            _timeout()

    def _read(self, response, html):
        if response.status != 200:
            _http_error(response.status)
        headers = response.headers
        if headers.get_content_type() != ('text/html' if html else 'application/json'):
            _invalid()
        if headers.get_all('Content-Encoding', ['identity']) != ['identity']:
            _invalid()
        lengths = headers.get_all('Content-Length', [])
        transfers = headers.get_all('Transfer-Encoding', [])
        if transfers and (lengths or len(transfers) != 1 or transfers[0].lower() != 'chunked'):
            _invalid()
        if lengths and (len(lengths) != 1 or not re.fullmatch('[0-9]{1,18}', lengths[0])):
            _invalid()
        declared = int(lengths[0]) if lengths else None
        limit = min(_HTML_LIMIT if html else _JSON_LIMIT, self.remaining)
        if declared is not None and declared > limit:
            _too_large()
        body = bytearray()
        while True:
            self.tick()
            block = response.read1(min(65536, limit + 1 - len(body)))
            if not block:
                break
            body.extend(block)
            self.remaining -= len(block)
            if len(body) > limit:
                _too_large()
        if declared is not None and declared != len(body):
            _invalid()
        if html:
            return _can_embed(headers, body)
        obj = json.loads(body.decode('utf-8'), object_pairs_hook=_unique_object,
                         parse_constant=lambda _: _invalid())
        if not isinstance(obj, dict):
            _invalid()
        return obj

    def request(self, path, *, payload=None, html=False, before_send=None):
        """Only called with fixed paths below. A scan GET is also a mutation."""
        self.tick()
        if self.remaining <= 0:
            _too_large()
        end = min(self.deadline, time.monotonic() + _REQUEST_SECONDS)
        conn = http.client.HTTPConnection(*self.endpoint, timeout=max(.001, end - time.monotonic()))
        headers = {'Accept': 'text/html' if html else 'application/json', 'Connection': 'close'}
        body = None
        if payload is not None:
            body = json.dumps(payload).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        sent = False
        timer = None
        try:
            conn.connect()
            timer = threading.Timer(max(.001, end - time.monotonic()), _interrupt, (conn.sock,))
            timer.daemon = True
            timer.start()
            if before_send:
                before_send()
            self.tick()
            if time.monotonic() >= end:
                _timeout()
            sent = True
            conn.request('POST' if body is not None else 'GET', path, body, headers)
            with conn.getresponse() as response:
                result = self._read(response, html)
            if time.monotonic() >= end:
                _timeout()
            self.tick()
            return result
        except (CliError, OSError, http.client.HTTPException, ValueError, RecursionError, OverflowError) as exc:
            if isinstance(exc, CliError) and (not sent or not before_send or
                    (exc.code == 'upstream' and (exc.data or {}).get('reason') in ('auth', 'unsupported'))):
                raise
            if sent and before_send:
                _unknown()
            if isinstance(exc, TimeoutError) or time.monotonic() >= end:
                _timeout()
            if isinstance(exc, OSError):
                raise CliError('upstream', '管理器离线或连接中断', data={'reason': 'offline'}) from None
            _invalid()
        finally:
            if timer:
                timer.cancel()
            conn.close()


def _unknown():
    raise CliError('upstream', '管理器操作结果未知，禁止自动重试', '请重新同步核实。',
                   data={'reason': 'unknown'}) from None


def _safe_part(part):
    return (isinstance(part, str) and 0 < len(part) <= 255 and not _UNSAFE.search(part)
            and not part.endswith(('.', ' ')) and not _DEVICE.fullmatch(part.split('.')[0].rstrip()))


def _text(value, maximum=256):
    if value is None:
        return ''
    if not isinstance(value, str):
        _invalid()
    if (len(value) > maximum or _ABSOLUTE.search(value) or
            re.search(r'[\x00-\x1f\x7f-\x9f\ud800-\udfff]', value)):
        return ''
    return value.strip()


def _strings(values):
    if values is None:
        return []
    if not isinstance(values, list) or len(values) > 256:
        _invalid()
    return [text for item in values if (text := _text(item))]


def _positive(value):
    return type(value) is int and 0 < value < 2**63


@dataclass(frozen=True)
class _Entry:
    row: dict
    # Private original spelling for the upstream; never part of row.
    location: str


def _project(item, root):
    if not isinstance(item, dict):
        _invalid()
    filename = item.get('file_name')
    folder = item.get('folder')
    folder = '' if folder is None else folder
    if not _safe_part(filename) or not isinstance(folder, str) or len(folder) > 2048:
        _invalid()
    parts = folder.replace('\\', '/').split('/') if folder else []
    if not all(_safe_part(part) for part in parts):
        _invalid()
    # Manager versions can supply a stem rather than the actual filename.
    original = item.get('file_path') or ''
    if not isinstance(original, str) or len(original) > 4096:
        _invalid()
    basename = original.replace('\\', '/').rsplit('/', 1)[-1]
    if basename.lower().endswith('.safetensors') and filename == basename[:-12]:
        filename = basename
    if not _safe_part(filename):
        _invalid()
    rel = '/'.join(parts + [filename])
    location = ''
    if (root is not None and filename.lower().endswith('.safetensors') and
            original.replace(os.sep, '/') == (root / rel).as_posix()):
        location = original
    sha = item.get('sha256')
    if sha is None:
        sha = ''
    if not isinstance(sha, str) or (sha and not _SHA.fullmatch(sha.lower())):
        _invalid()
    favorite = item.get('favorite', False)
    civitai = item.get('civitai') or {}
    if type(favorite) is not bool or not isinstance(civitai, dict):
        _invalid()
    model_id, version_id = civitai.get('modelId'), civitai.get('id')
    row = dict(id=sha.lower(), rel=rel, name=_text(item.get('model_name')) or filename,
               base_model=_text(item.get('base_model')), tags=_strings(item.get('tags')),
               favorite=favorite, words=_strings(civitai.get('trainedWords', item.get('trained_words'))),
               model_id=model_id if _positive(model_id) else None,
               version_id=version_id if _positive(version_id) else None)
    return _Entry(row, location)


def _inventory(op, root):
    rows, seen = [], set()
    size, expected = _PAGE_SIZE, None
    for page in range(1, _MAX_PAGES + 1):
        data = op.request(f'{_PREFIX}list?page={page}&page_size={size}')
        items = data.get('items')
        counts = tuple(data.get(k) for k in ('page', 'page_size', 'total', 'total_pages'))
        if not isinstance(items, list) or any(type(n) is not int for n in counts):
            _invalid()
        number, size, total, pages = counts
        if not (number == page and 1 <= size <= _PAGE_SIZE and 0 <= total <= _PAGE_SIZE * _MAX_PAGES
                and 0 <= pages <= _MAX_PAGES and (pages == (total + size - 1) // size or
                                                   (total == 0 and pages == 1))
                and len(items) == min(size, total - len(rows))):
            _invalid()
        if expected is not None and counts[1:] != expected:
            _invalid()
        expected = counts[1:]
        for item in items:
            entry = _project(item, root)
            key = os.path.normcase(entry.row['rel'])
            if key in seen:
                _invalid()
            seen.add(key)
            rows.append(entry)
        op.tick()
        if page >= pages:
            if len(rows) != total:
                _invalid()
            return rows
    _invalid()


def _inspect(path, *, file=False):
    """Walk from the filesystem anchor; never resolve through a reparse point."""
    if path is None or not path.is_absolute() or path.as_posix().startswith('//'):
        _stale()
    current = Path(path.anchor)
    try:
        for index, part in enumerate(path.parts[1:], 2):
            if not _safe_part(part):
                _stale()
            current /= part
            info = current.lstat()
            kind = stat.S_ISREG if file and index == len(path.parts) else stat.S_ISDIR
            if not kind(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                _stale()
        if current == Path(path.anchor):
            _stale()
        return info
    except (ValueError, OSError):
        _stale()


def _root_key(root):
    try:
        info = _inspect(root)
    except CliError:
        return None  # The independent manager view still works without a local root.
    return info.st_dev, info.st_ino


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _verify_file(path, sha, tick):
    info = _inspect(path, file=True)
    stamp = _stamp(info)
    if not 0 < info.st_size <= _FILE_LIMIT:
        _stale()
    digest = hashlib.sha256()
    try:
        with path.open('rb') as f:
            opened = _stamp(os.fstat(f.fileno()))
            # On Windows lstat and fstat can report creation vs change time
            # for ctime. Compare ctime only within the same API there.
            if opened != stamp and (os.name != 'nt' or opened[:-1] != stamp[:-1]):
                _stale()
            remaining = info.st_size
            while remaining:
                tick()
                block = f.read(min(1 << 20, remaining))
                if not block:
                    _stale()
                digest.update(block)
                remaining -= len(block)
            if _stamp(os.fstat(f.fileno())) != opened or digest.hexdigest() != sha:
                _stale()
    except OSError:
        _stale()
    return stamp


def _unique_target(rows, sha):
    matches = [e for e in rows if e.row['id'] == sha]
    if len(matches) > 1:
        raise CliError('ambiguous', '同一散列对应多个管理器位置，已停止写入')
    if not matches or not matches[0].location:
        _stale()
    return matches[0]


@dataclass(frozen=True)
class _Snapshot:
    token: str
    expires: float
    root_key: tuple | None
    rows: list
    by_sha: dict
    embed: bool


def _targets(op):
    try:
        reply = op.request('/api/lm/get-registry')
    except CliError as exc:
        if (exc.data or {}).get('status') == 408:
            raise CliError('upstream', '请在 ComfyUI 打开含 LoRA Manager 节点的工作流。') from None
        raise
    data = reply.get('data')
    if reply.get('success') is not True:
        raise CliError('upstream', '请在 ComfyUI 打开含 LoRA Manager 节点的工作流。')
    if not isinstance(data, dict) or not isinstance(data.get('nodes'), dict):
        _invalid()
    # The Manager broadcasts to every connected tab, and can fall back to
    # another tab's root graph when it cannot resolve the named subgraph.
    tabs = data.get('tabs', {})
    if not isinstance(tabs, dict):
        _invalid()
    if data.get('tab_count') != 1 or len(tabs) > 1:
        raise CliError('ambiguous', '请仅保留目标 ComfyUI 标签页，避免改动其他工作流的同编号节点。')
    tab = next(iter(tabs), None)
    targets = {}
    for node in data['nodes'].values():
        if not isinstance(node, dict) or node.get('exclude_send') or node.get('mode') not in (None, 0):
            continue
        caps = node.get('capabilities')
        supports = caps.get('supports_lora') if isinstance(caps, dict) else None
        if supports is None:
            supports = type(node.get('type')) is int and node['type'] in (1, 2, 3, 4)
        if supports is not True:
            continue
        identifier, graph = node.get('id'), node.get('graph_id')
        if type(identifier) not in (int, str) or not re.fullmatch(r'[0-9]{1,16}', str(identifier)):
            continue
        if graph is not None and (not isinstance(graph, str) or not graph or _text(graph) != graph):
            continue
        title = _text(node.get('title')) or _text(node.get('type_name')) or 'LoRA Manager'
        graph_name = _text(node.get('graph_name'))
        ref = dict(node_id=identifier, graph_id=graph)
        label = ' · '.join(filter(None, [graph_name, f'{title} #{identifier}']))
        key = hashlib.sha256(json.dumps([tab, ref, label, node.get('type_name')]).encode()).hexdigest()
        targets[key] = (label, ref)
    return targets


def _syntax(items):
    codes = []
    names = set()
    for item in items:
        if not item['active']:
            continue
        name = str(Path(item['name']).with_suffix('')).replace('\\', '/')
        if name in names:
            raise CliError('ambiguous', '管理器会合并同名项，请先移除组合中的重复 LoRA。')
        names.add(name)
        # Manager's tag parser accepts signed decimal notation, not exponents.
        model, clip = (format(Decimal(str(item[k])), 'f') for k in ('strength', 'clipStrength'))
        weight = model if model == clip else f'{model}:{clip}'
        codes.append(f'<lora:{name}:{weight}>')
    if not codes:
        raise CliError('bad_param', '请至少启用一个 LoRA。')
    return ' '.join(codes)


class Manager:
    def __init__(self, base: str, root: Path):
        self._targets = {}
        self._gate = threading.Lock()
        self._snapshot = None
        self._url = ''
        self._endpoint = None
        self._root = None
        try:
            self._root = Path(root)
            self._endpoint = _endpoint(base)
            if self._endpoint:
                self._url = base.rstrip('/') + '/loras'
        except (TypeError, ValueError, OSError, OverflowError):
            self._endpoint = None

    def _current(self):
        snapshot = self._snapshot
        if snapshot and time.monotonic() < snapshot.expires:
            return snapshot
        return None

    def status(self):
        snap = self._current()
        return dict(url=self._url, ready=snap is not None, embed=bool(snap and snap.embed),
                    total=len(snap.rows) if snap else 0, snapshot=snap.token if snap else '')

    def list(self, q='', offset=0, limit=48, *, favorite=False):
        if (type(favorite) is not bool or not isinstance(q, str) or len(q) > 256 or type(offset) is not int or offset < 0
                or type(limit) is not int or not 1 <= limit <= _PAGE_SIZE):
            raise CliError('bad_param', '无效的管理器查询或分页参数')
        snap = self._current()
        if not snap:
            return {'items': [], 'total': 0}
        key = q.strip().casefold()
        items = []
        total = 0
        for entry in snap.rows:
            r = entry.row
            if favorite and not r['favorite']:
                continue
            if key and not any(key in value.casefold() for value in
                               (r['id'], r['rel'], r['name'], r['base_model'], *r['tags'], *r['words'])):
                continue
            if offset <= total < offset + limit:
                items.append(deepcopy(r))
            total += 1
        return {'items': items, 'total': total, 'snapshot': snap.token}

    def lookup(self, sha):
        snap = self._current()
        if snap and isinstance(sha, str) and _SHA.fullmatch(sha):
            return deepcopy(snap.by_sha.get(sha))
        return None

    @contextmanager
    def _operation(self, check, *, consume=True):
        if not self._endpoint:
            raise CliError('upstream', '管理器已禁用或地址无效', data={'reason': 'disabled'})
        if not self._gate.acquire(False):
            raise CliError('busy', '管理器任务正在执行')
        try:
            if not _SLOTS.acquire(False):
                raise CliError('busy', '管理器任务已满')
            try:
                previous = self._current()
                if consume:
                    self._snapshot = None  # consume before any failure, including retirement
                op = _Operation(self._endpoint, check)
                op.tick()
                yield op, previous
            finally:
                _SLOTS.release()
        finally:
            self._gate.release()

    def nodes(self, check):
        with self._operation(check, consume=False) as (op, _):
            targets = _targets(op)
            self._targets = {secrets.token_urlsafe(18): (key, time.monotonic() + 120) for key in targets}
            return {'items': [{'target': token, 'label': targets[key][0]}
                              for token, (key, _) in self._targets.items()]}

    def send(self, target, mode, resolve, check):
        if mode not in ('append', 'replace'):
            raise CliError('bad_param', '请选择追加或替换。')
        with self._operation(check, consume=False) as (op, _):
            key, expires = self._targets.pop(target, (None, 0))
            if time.monotonic() >= expires or key not in (live := _targets(op)):
                raise CliError('stale', '目标已变化，请重新选择管理器节点。')
            _, ref = live[key]
            payload = dict(node_ids=[ref], mode=mode, lora_code=_syntax(resolve()))
            reply = op.request('/api/lm/update-lora-code', payload=payload, before_send=op.tick)
            rows = reply.get('results')
            if reply.get('success') is not True or not isinstance(rows, list) or len(rows) != 1:
                _unknown()
            row = rows[0]
            if (not isinstance(row, dict) or row.get('success') is not True or
                    str(row.get('node_id')) != str(ref['node_id']) or row.get('graph_id') != ref['graph_id']):
                _unknown()
            return {'sent': True}

    def sync(self, check):
        with self._operation(check) as (op, _):
            key = _root_key(self._root)
            rows = _inventory(op, self._root)
            try:
                embed = op.request('/loras', html=True)
            except CliError as exc:
                if exc.code != 'upstream':
                    raise
                embed = False  # The native UI is optional, not evidence for the API.
            by_sha = {}
            for entry in rows:
                sha = entry.row['id']
                if sha:
                    by_sha[sha] = None if sha in by_sha else entry.row
            if _root_key(self._root) != key:
                _stale()
            op.tick()
            self._snapshot = _Snapshot(secrets.token_hex(24), time.monotonic() + _TTL,
                                       key, rows, by_sha, embed)
            return self.status()

    def write(self, action, snapshot, check, *, sha='', favorite=None, model_id=None, version_id=None):
        with self._operation(check) as (op, snap):
            if not snap or not isinstance(snapshot, str) or not snapshot.isascii() or not secrets.compare_digest(
                    snap.token, snapshot):
                _stale()
            if not ((action == 'scan' and sha == '' and favorite is model_id is version_id is None) or
                    (isinstance(sha, str) and _SHA.fullmatch(sha) and (
                        (action == 'favorite' and type(favorite) is bool and model_id is version_id is None) or
                        (action == 'relink' and favorite is None and _positive(model_id) and _positive(version_id))))):
                raise CliError('bad_param', '管理器写操作或参数不合法')

            def current():
                op.tick()
                if time.monotonic() >= snap.expires or not snap.root_key or _root_key(self._root) != snap.root_key:
                    _stale()

            current()
            if action == 'scan':
                result = op.request(_PREFIX + 'scan?full_rebuild=true', before_send=current)
                if result.get('status') != 'success':
                    _unknown()
            else:
                old = _unique_target(snap.rows, sha)
                live = _unique_target(_inventory(op, self._root), sha)
                if live.location != old.location or live.row['rel'] != old.row['rel']:
                    _stale()
                current()
                path = self._root / live.row['rel']
                stamp = _verify_file(path, sha, op.tick)

                def before_send():
                    current()
                    if _stamp(_inspect(path, file=True)) != stamp:
                        _stale()

                if action == 'favorite':
                    route = 'save-metadata'
                    payload = dict(file_path=live.location, favorite=favorite)
                else:
                    route = 'relink-civitai'
                    payload = dict(file_path=live.location, model_id=model_id, model_version_id=version_id)
                result = op.request(_PREFIX + route, payload=payload, before_send=before_send)
                if result.get('success') is not True:
                    _unknown()
            # The response acknowledges the request, not the resulting inventory.
            return {'action': action, 'success': True, 'needs_sync': True}
