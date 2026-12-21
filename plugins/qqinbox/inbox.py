"""Volatile review queue. Only approve() may call a writing capability."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import threading
import time
from collections import Counter, OrderedDict
from pathlib import Path

from agentbridge import plugins
from agentbridge.output import CliError
from .receiver import Receiver

MAX_ITEMS = 120
MAX_MEDIA = 48 * 1024 * 1024
MAX_RECORD = 256 * 1024
MAX_IMAGE = 8 * 1024 * 1024
_QQ = re.compile(r'[1-9][0-9]{0,19}')


def _qq_list(raw, label):
    if not isinstance(raw, list) or len(raw) > 64:
        raise CliError('bad_param', f'{label}最多 64 个 QQ 号。')
    out = []
    for item in raw:
        if isinstance(item, int) and not isinstance(item, bool):
            item = str(item)
        if not isinstance(item, str) or not _QQ.fullmatch(item.strip()):
            raise CliError('bad_param', f'{label}必须是 1–20 位数字 QQ 号且首位不为 0。')
        text = item.strip()
        if text not in out:
            out.append(text)
    return out


def _cap(name, data):
    try:
        return plugins.call_capability('asset.' + name, data, plugin='intake')['result']
    except CliError as exc:
        if exc.code == 'capability_not_found':
            raise CliError('unavailable', '请安装或启用本版图片入库插件，再重试。') from None
        raise


def _string(value, limit):
    if not isinstance(value, str) or len(value) > limit or '\x00' in value:
        raise CliError('bad_param', '请检查文字类型和长度。')
    try:
        value.encode('utf8')
    except UnicodeError:
        raise CliError('bad_param', '文字编码无效。') from None
    return value.strip()


def _decode(value):
    if not isinstance(value, str) or len(value) > 4 * ((MAX_IMAGE + 2) // 3):
        raise CliError('bad_param', '请选择不超过 8 MiB 的图片。')
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise CliError('bad_param', '图片编码无效。') from None
    if not raw or len(raw) > MAX_IMAGE:
        raise CliError('bad_param', '图片为空或超过 8 MiB。')
    return raw


def _media(value):
    raw = _decode(value)
    result = _cap('inspect', {'image_b64': value})
    return result, raw if result.get('has_metadata') else b''


def _summary(row, starred=()):
    meta = row['meta']
    sender = row.get('sender', '')
    return dict(id=row['id'], group=row['group'], created=row['created'], kind=row['kind'],
                title=(meta.get('positive') or meta.get('model') or 'LoRA 画风')[:124],
                reason=meta.get('reason', ''), has_image=bool(meta.get('preview_b64')),
                has_style=bool(meta.get('groups')), source=meta.get('source', ''),
                sender=sender, starred=bool(sender and sender in starred))


class Inbox:
    def __init__(self, slots=None, state_dir=None):
        self.slots = slots if slots is not None else threading.BoundedSemaphore(2)
        self.lock = threading.RLock()
        self.lifecycle = threading.Lock()
        self.receiver = None
        self.run = None
        self.retired = False
        self.groups = set()
        self.port = 18796
        self.rows = OrderedDict()
        self.seen = OrderedDict()
        self.stats = Counter()
        self.payload_bytes = 0
        self.revision = 0
        self.busy = set()
        self.blacklist: list[str] = []
        self.starred: list[str] = []
        self._filters_path = Path(state_dir) / 'filters.json' if state_dir else None
        self._load_filters()

    def _load_filters(self):
        if self._filters_path is None:
            return
        try:
            raw = json.loads(self._filters_path.read_text(encoding='utf-8-sig'))
            if not isinstance(raw, dict):
                return
            blacklist = _qq_list(raw.get('blacklist', []), '黑名单')
            starred = _qq_list(raw.get('starred', []), '特别关心')
            if set(blacklist) & set(starred):
                return
            self.blacklist, self.starred = blacklist, starred
        except (OSError, ValueError, CliError):
            pass

    def _write_filters_file(self, blacklist, starred):
        if self._filters_path is None:
            return
        tmp = self._filters_path.with_name(
            f'.filters.{os.getpid()}.{threading.get_ident()}.tmp')
        try:
            self._filters_path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps({'blacklist': blacklist, 'starred': starred},
                                      ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            os.replace(tmp, self._filters_path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    def set_filters(self, body):
        blacklist = _qq_list(body.get('blacklist', []), '黑名单')
        starred = _qq_list(body.get('starred', []), '特别关心')
        if set(blacklist) & set(starred):
            raise CliError('bad_param', '同一个 QQ 号不能同时在黑名单与特别关心中。')
        with self.lock:
            if self.retired:
                raise CliError('unavailable', '插件已重新加载，请刷新。')
            try:
                self._write_filters_file(blacklist, starred)
            except OSError:
                raise CliError('unavailable', '无法保存过滤设置，请检查状态目录权限。') from None
            self.blacklist, self.starred = blacklist, starred
            blocked = set(blacklist)
            removed = [uid for uid, row in self.rows.items()
                       if row.get('sender') and row.get('sender') in blocked]
            for uid in removed:
                self.payload_bytes -= len(self.rows.pop(uid)['raw'])
            self.revision += 1
        return self.status()

    def status(self):
        with self.lock:
            service = self.receiver
            blocked = set(self.blacklist)
            pending = sum(1 for r in self.rows.values()
                          if not (r.get('sender') and r.get('sender') in blocked))
            out = dict(running=service is not None, groups=sorted(self.groups), port=self.port,
                       pending=pending, revision=self.revision, counts=dict(self.stats),
                       media_bytes=self.payload_bytes, max_items=MAX_ITEMS, max_bytes=MAX_MEDIA,
                       blacklist=list(self.blacklist), starred=list(self.starred))
        out['transport'] = service.stats() if service else {}
        return out

    def start(self, data):
        groups, port, secret = data.get('groups'), data.get('port', 18796), data.get('secret')
        if (not isinstance(groups, list) or not 1 <= len(groups) <= 64 or
                not all(isinstance(g, str) and re.fullmatch('[1-9][0-9]{0,19}', g) for g in groups)):
            raise CliError('bad_param', '请填写 1–64 个完整数字群号。')
        if type(port) is not int or not 1024 <= port <= 65535:
            raise CliError('bad_param', '接收端口须为 1024–65535。')
        if (not isinstance(secret, str) or not re.fullmatch('[0-9a-f]{64}', secret)
                or len(set(secret)) < 8):
            raise CliError('bad_param', '请生成独立的 64 位小写十六进制配对密钥。')
        with self.lifecycle:
            with self.lock:
                if self.retired or self.receiver is not None:
                    raise CliError('bad_param', '当前实例不可重复开启，请检查状态。')
            run = secrets.token_hex(16)
            service = Receiver(port, secret, set(groups), run, self.receive)
            service.slots = self.slots
            service.can_accept = lambda: self._can_accept(run)
            try:
                service.start()
            except (OSError, RuntimeError, ValueError):
                service.stop()
                raise CliError('bad_param', '无法开启接收，请检查端口占用或更换端口。') from None
            with self.lock:
                if not self.retired:
                    self.run, self.receiver, self.port, self.groups = run, service, port, set(groups)
                    self.seen.clear()
                    self.stats.clear()
                    return self.status()
            service.stop()
            raise CliError('unavailable', '插件已重新加载。')

    def _detach(self):
        with self.lock:
            service = self.receiver
            self.run = self.receiver = None
            self.seen.clear()
            return service

    def stop(self):
        with self.lifecycle:
            service = self._detach()
            if service:
                service.stop()
        return self.status()

    def retire(self):
        # Called under the host's discovery lock. No joining or capability calls here.
        with self.lock:
            self.retired = True
            service = self._detach()
            self.rows.clear()
            self.payload_bytes = 0
            self.groups.clear()
            self.revision += 1
        if service:
            threading.Thread(target=service.stop, name='qqinbox-retire', daemon=True).start()

    def _can_accept(self, run):
        with self.lock:
            if self.run != run:
                return False
            if len(self.rows) >= MAX_ITEMS:
                self.stats['full'] += 1
                return False
            return True

    def receive(self, event):
        group, run = event.get('group'), event.get('run')
        key = (group, event.get('id'))
        sender = str(event.get('sender') or '')
        with self.lock:
            if not self.run or run != self.run or group not in self.groups:
                return {'accepted': False}
            if key in self.seen:
                self.stats['duplicate'] += 1
                return {'accepted': False}
            self.stats['received'] += 1
            if sender and sender in self.blacklist:
                self.stats['blacklisted'] += 1
                return {'accepted': False}
            if event.get('unavailable'):
                self.stats['unavailable'] += 1
                return {'accepted': False}
            if len(self.rows) >= MAX_ITEMS:
                self.stats['full'] += 1
                return {'accepted': False}
        try:
            # Receiver has no web session and is permitted to invoke only the parser.
            if 'image_b64' in event:
                meta, raw = _media(event['image_b64'])
                if not raw:
                    return self._skip(run, 'no_metadata')
                digest = hashlib.sha256(raw).digest()
            else:
                text = _string(event.get('text'), 16384)
                meta = _cap('inspect', {'text': text, 'manual': False})
                if not meta.get('matched'):
                    return self._skip(run, 'ignored')
                raw = b''
                digest = hashlib.sha256(text.encode()).digest()
            if len(json.dumps(meta, ensure_ascii=False, allow_nan=False).encode()) > MAX_RECORD:
                return self._skip(run, 'oversize')
        except Exception:
            return self._skip(run, 'failed')
        with self.lock:
            if run != self.run:
                return {'accepted': False}
            if sender and sender in self.blacklist:
                self.stats['blacklisted'] += 1
                return {'accepted': False}
            if any(r['group'] == group and r['digest'] == digest for r in self.rows.values()):
                return self._skip(run, 'duplicate')
            if len(self.rows) >= MAX_ITEMS or self.payload_bytes + len(raw) > MAX_MEDIA:
                return self._skip(run, 'full')
            self.seen[key] = None
            if len(self.seen) > 2048:
                self.seen.popitem(last=False)
            uid = secrets.token_hex(12)
            self.rows[uid] = dict(id=uid, group=group, created=int(time.time()),
                                  kind='image' if raw else 'text', raw=raw, digest=digest,
                                  meta=meta, sender=sender)
            self.payload_bytes += len(raw)
            self.revision += 1
            self.stats['accepted'] += 1
            return {'accepted': True}

    def _skip(self, run, name):
        with self.lock:
            if run == self.run:
                self.stats[name] += 1
        return {'accepted': False}

    def _get(self, uid):
        if not isinstance(uid, str) or uid not in self.rows:
            raise CliError('not_found', '候选已处理或已失效，请刷新列表。')
        row = self.rows[uid]
        sender = row.get('sender') or ''
        if sender and sender in self.blacklist:
            raise CliError('not_found', '候选已被黑名单过滤。')
        return row

    def items(self):
        with self.lock:
            blacklist = set(self.blacklist)
            starred = set(self.starred)
            rows = [r for r in reversed(self.rows.values())
                    if not (r.get('sender') and r.get('sender') in blacklist)]
            return {'items': [_summary(r, starred) for r in rows], 'revision': self.revision}

    def detail(self, uid):
        with self.lock:
            row = self._get(uid)
            return {**_summary(row, set(self.starred)), 'meta': row['meta']}

    def _discard(self, uid):
        self.payload_bytes -= len(self.rows.pop(uid)['raw'])
        self.revision += 1

    def discard(self, uid=None, *, clear=False):
        with self.lock:
            if clear:
                if self.busy:
                    raise CliError('bad_param', '正在归库，请稍后清空。')
                self.rows.clear()
                self.payload_bytes = 0
                self.revision += 1
            else:
                self._get(uid)
                if uid in self.busy:
                    raise CliError('bad_param', '正在归库，请稍后再试。')
                self._discard(uid)
        return self.status()

    def approve(self, body):
        if body.get('confirm') is not True or not isinstance(body.get('targets'), list) or not body['targets']:
            raise CliError('bad_param', '请选择目标库并明确确认。')
        uid = body.get('id')
        with self.lock:
            if self.retired:
                raise CliError('unavailable', '插件已重新加载，请刷新。')
            row = self._get(uid) if uid is not None else None
            key = uid or 'manual'
            if key in self.busy:
                raise CliError('bad_param', '此项正在归库，请勿重复确认。')
            self.busy.add(key)
        try:
            meta = row['meta'] if row else {}
            payload = {k: body.get(k, meta.get(k, '')) for k in ('positive', 'negative', 'model', 'slug')}
            for k, v in payload.items():
                payload[k] = _string(v, 16384 if k in ('positive', 'negative') else 256)
            payload.update(targets=body['targets'], tags=body.get('tags', []),
                           groups=body.get('groups', meta.get('groups', [])),
                           sampler=meta.get('sampler', {}), size=meta.get('size', []),
                           keep_original=body.get('keep_original') is True)
            # The browser must explicitly choose candidate, replacement or none.
            choice = body.get('media', 'none')
            if choice == 'candidate' and row and row['raw']:
                payload['image_b64'] = base64.b64encode(row['raw']).decode('ascii')
            elif choice == 'attachment' and body.get('image_b64'):
                payload['image_b64'] = body['image_b64']
            elif choice != 'none' or payload['keep_original']:
                raise CliError('bad_param', '例图已失效，请重新选择。')
            result = _cap('contribute', payload)
            if not result.get('id'):
                raise CliError('unavailable', '未收到资源编号，请先核对资源库。')
            with self.lock:
                if row and uid in self.rows:
                    self._discard(uid)
                self.stats['saved'] += 1
            return {k: result.get(k) for k in ('id', 'duplicate', 'has_original', 'preview_ready', 'legacy_status')}
        finally:
            with self.lock:
                self.busy.discard(key)
