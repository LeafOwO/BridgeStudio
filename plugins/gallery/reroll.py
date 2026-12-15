"""Local browser-only gallery drafts. No image, prompt or graph is persisted here."""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from agentbridge import config, plugins, sqlite_util
from agentbridge.output import CliError
from agentbridge.services import run_api
from . import folders

_TTL = 15 * 60
_KEEP = 7 * 86400


def _require(ok, code='bad_param', message='请检查重抽参数。'):
    if not ok:
        raise CliError(code, message)


def _tag():
    tag = plugins.browser_session_tag()
    _require(tag and plugins.current_role() == 'admin' and plugins.current_remote()
             and plugins.is_loopback(plugins.current_remote()), 'forbidden', '请从本机管理员面板操作。')
    return tag


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, allow_nan=False,
                                     sort_keys=True, separators=(',', ':')).encode()).hexdigest()


_REROLL_SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS drafts (
        id TEXT PRIMARY KEY, owner TEXT, expires INTEGER, scope TEXT, relative TEXT, version TEXT,
        workflow TEXT, binding TEXT, preview TEXT, revision INTEGER DEFAULT 0)''',
    '''CREATE TABLE IF NOT EXISTS receipts (
        id TEXT PRIMARY KEY, owner TEXT, created INTEGER, request_id TEXT UNIQUE,
        status TEXT, prompt_id TEXT)''',
)


def _ensure_schema(db, path):
    sqlite_util.ensure_schema(
        db, path, 'gallery.reroll.v1', lambda conn: [conn.execute(sql) for sql in _REROLL_SCHEMA])


@contextmanager
def _db():
    path = folders._home() / 'reroll.sqlite3'
    for suffix in ('', '-journal', '-wal', '-shm'):
        st = folders._walk(Path(str(path) + suffix), missing=True)
        _require(st is None or folders._regular(st), 'gallery_io', '重抽记录目录不可用。')
    db = sqlite_util.connect(path, timeout=5.0)
    try:
        db.row_factory = sqlite3.Row
        _ensure_schema(db, path)
        try:
            yield db
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        else:
            if db.in_transaction:
                db.commit()
    finally:
        db.close()


def _draft(db, key, owner):
    row = db.execute('SELECT * FROM drafts WHERE id=? AND owner=? AND expires>?',
                     (key, owner, time.time())).fetchone()
    _require(row, 'draft_expired', '草稿已失效或已提交，请查看任务中心或重新打开重抽。')
    return row


def _receipt(db, key, owner):
    row = db.execute('SELECT request_id,status,prompt_id FROM receipts WHERE id=? AND owner=?',
                     (key, owner)).fetchone()
    if row:
        return dict(row)


def _build(source, workflow, params=None):
    from . import reroll_map
    keys = tuple(source[k] for k in ('scope', 'relative', 'version'))
    path = folders.resolve(*keys)

    def verify(st):
        _require(folders._regular(st) and folders.version_for(st) == keys[2],
                 'version_conflict', '原图已变化，请刷新图库。')

    view, graph, template = reroll_map.build(path, verify, workflow, params)
    digest = folders._digest(path, keys[2])
    _require(folders.resolve(*keys) == path, 'version_conflict', '原图已变化，请刷新图库。')
    binding = _hash([keys, digest, template, view['workflow'], config.load().get('comfy_url')])
    return view, graph, binding


def _prepare(body, owner):
    _require(set(body) in ({'source'}, {'source', 'workflow'}))
    source = body['source']
    _require(isinstance(source, dict) and set(source) == {'scope', 'relative', 'version'})
    for name, limit in (('scope', 128), ('relative', 1800), ('version', 256)):
        _require(isinstance(source[name], str) and 0 < len(source[name]) <= limit)
    workflow = body.get('workflow', '')
    _require(isinstance(workflow, str) and len(workflow) <= 256)
    view, graph, binding = _build(source, workflow)
    if not graph or view.get('blocked') or view['mode'] not in ('exact', 'mapped'):
        return dict(view, draft_id='', preview_id='')
    _require(view['workflow'] and (not workflow or workflow == view['workflow']))
    key = secrets.token_hex(24)
    preview = _preview_id(key, 0, view, graph)
    now = int(time.time())
    with _db() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('DELETE FROM drafts WHERE expires<=?', (now,))
        db.execute('DELETE FROM receipts WHERE created<?', (now - _KEEP,))
        db.execute('''INSERT INTO drafts(id,owner,expires,scope,relative,version,workflow,binding,preview)
                      VALUES (?,?,?,?,?,?,?,?,?)''',
                   (key, owner, now + _TTL, source['scope'], source['relative'], source['version'],
                    view['workflow'], binding, preview))
    return dict(view, draft_id=key, preview_id=preview)


def _preview_id(key, revision, view, graph):
    # Use server-normalized graph types. Browsers serialize integral floats as ints.
    return _hash([key, revision, view['mode'], graph, view.get('defaults'), view.get('warnings'), view.get('unmapped')])


def _rebuild(row, params):
    view, graph, binding = _build(row, row['workflow'], params)
    _require(row['binding'] == binding and graph and not view.get('blocked')
             and view['mode'] in ('exact', 'mapped') and view['workflow'] == row['workflow'],
             'draft_changed', '原图或工作流已变化，请重新打开重抽。')
    return view, graph, _preview_id(row['id'], row['revision'], view, graph)


def _preview(body, owner):
    _require(set(body) == {'draft_id', 'params'} and isinstance(body['params'], dict))
    key = body['draft_id']
    with _db() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute("UPDATE drafts SET revision=revision+1,preview='' WHERE id=? AND owner=?", (key, owner))
        row = _draft(db, key, owner)
    view, graph, preview = _rebuild(row, body['params'])
    with _db() as db:
        changed = db.execute('''UPDATE drafts SET preview=? WHERE id=? AND owner=? AND revision=?
                                AND expires>?''', (preview, key, owner, row['revision'], time.time()))
        _require(changed.rowcount == 1, 'preview_stale', '草稿已变更，请重新预览。')
    return dict(view, draft_id=key, preview_id=preview)


def _status(body, owner):
    _require(set(body) == {'draft_id'})
    key = body['draft_id']
    with _db() as db:
        db.execute('BEGIN')
        receipt = _receipt(db, key, owner)
        if receipt:
            return receipt
        row = _draft(db, key, owner)
        return {'status': 'ready' if row['preview'] else 'preview_required'}


def _submit(body, owner):
    _require(set(body) == {'draft_id', 'preview_id', 'params', 'confirm', 'accept_mapped'}
             and body['confirm'] is True and type(body['accept_mapped']) is bool
             and isinstance(body['params'], dict) and isinstance(body['preview_id'], str))
    key = body['draft_id']
    with _db() as db:
        db.execute('BEGIN')
        existing = _receipt(db, key, owner)
        if existing:
            return existing
        row = _draft(db, key, owner)
    view, graph, preview = _rebuild(row, body['params'])
    _require(preview == row['preview'] == body['preview_id'], 'preview_stale', '请先预览当前参数。')
    _require(view['mode'] == 'exact' or body['accept_mapped'], 'mapping_required', '请先确认参数映射差异。')
    request_id = secrets.token_hex(16)
    claimed = False

    def claim():
        nonlocal claimed
        # The upstream preflight may have taken seconds. Recheck everything under the
        # final write lock so no concurrent change slips between rebuild and receipt.
        with _db() as db, sqlite_util.immediate_tx(db):
            current = _draft(db, key, owner)
            _require(_rebuild(current, body['params'])[2] == preview,
                     'draft_changed', '预检期间参数已变化，请重新打开重抽。')
            _require(_tag() == owner, 'forbidden', '会话已过期。')
            current = _draft(db, key, owner)
            _require(current['preview'] == preview and current['revision'] == row['revision'],
                     'preview_stale', '当前参数已变更，请重新预览。')
            db.execute('DELETE FROM drafts WHERE id=?', (key,))
            # Unknown is deliberately durable before any bytes can reach /prompt.
            db.execute('INSERT INTO receipts VALUES(?,?,?,?,?,?)',
                       (key, owner, int(time.time()), request_id, 'unknown', ''))
        claimed = True

    try:
        result = run_api.submit_reroll(graph, claim)
        _require(claimed, 'preflight_failed', '预检未完成，未提交。')
        status = result['status']
        pid = result.get('prompt_id')
        if status == 'queued' and (not isinstance(pid, str) or not pid):
            status = 'unknown'
        if status not in ('queued', 'failed'):
            status = 'unknown'
        pid = pid if status == 'queued' else ''
        with _db() as db:
            saved = db.execute('UPDATE receipts SET status=?,prompt_id=? WHERE request_id=?',
                               (status, pid, request_id))
            _require(saved.rowcount == 1, 'receipt_unknown', '回执未确认。')
        return dict(request_id=request_id, status=status, prompt_id=pid, message=result.get('message', ''))
    except Exception:
        if claimed:
            return dict(request_id=request_id, status='unknown', message='提交结果未知，请到任务中心核对，勿重复发送。')
        with _db() as db:
            existing = _receipt(db, key, owner)
            if existing:
                return existing
        raise


def register(ctx):
    def mount(name, fn):
        def call(query, body):
            owner = _tag()
            _require(not query and isinstance(body, dict))
            if fn is not _prepare:
                _require(isinstance(body.get('draft_id'), str) and len(body['draft_id']) == 48)
            try:
                return fn(body, owner)
            except (sqlite3.Error, OSError):
                raise CliError('gallery_io', '重抽记录或原图暂不可用，请刷新图库。') from None
            except (ValueError, UnicodeError, OverflowError, RecursionError):
                raise CliError('bad_param', '元数据或参数无效。') from None
        call.local_browser_only = True
        call.browser_session_only = True
        ctx.register_route('POST', '/api/gallery/reroll/' + name, call)

    for name, fn in [('prepare', _prepare), ('preview', _preview), ('submit', _submit), ('status', _status)]:
        mount(name, fn)
