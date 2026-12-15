"""Local intake bridge. The route resolves image_ticket before calling contribute."""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path

from agentbridge import plugins, sqlite_util
from agentbridge.output import CliError
from . import normalize


def _require(ok, message='请检查请求字段。'):
    if not ok:
        raise CliError('bad_param', message)


def _call(name, payload):
    try:
        return plugins.call_capability('asset.' + name, payload, plugin='intake')['result']
    except CliError as exc:
        if exc.code == 'capability_not_found':
            raise CliError('unavailable', '请启用新版图片入库插件。') from None
        raise


def libraries():
    rows = _call('libraries', {})['libraries']
    return {'libraries': [dict(id=row['id'], name=row.get('name') or row['id'],
                               type=row['type'], enabled=True) for row in rows
                          if row.get('enabled') is True and row.get('id')
                          and row.get('type') in ('prompt-json', 'style-md')]}


def _name(raw):
    # Only an explicit name can become a models query. Never use caption, model or prompt.
    name = normalize.text(raw, 128)
    if name in ('.', '..') or re.search(r'[\\/<>\x00-\x1f]|^[a-zA-Z]:|\u2028|\u2029', name):
        return ''
    return name


def styles(body):
    _require(isinstance(body, dict) and body.keys() <= {'q', 'offset', 'limit'})
    q, offset, limit = body.get('q', ''), body.get('offset', 0), body.get('limit', 30)
    _require(isinstance(q, str) and len(q) <= 256 and type(offset) is int and 0 <= offset <= 10_000_000
             and type(limit) is int and 1 <= limit <= 100, '画风检索条件无效。')
    # The cursor addresses the unfiltered intake page; never count prompt rows as displayed styles.
    result = _call('list', dict(q=q.strip(), offset=offset, limit=limit))
    scope, rows = result['scope'], result['items']
    items = [dict(id=row['id'], scope=scope, name=_name(row.get('slug')) or f"画风 #{row['id']}")
             for row in rows if row.get('has_style')]
    return dict(items=items, scope=scope, offset=offset, limit=limit,
                next_offset=offset + len(rows) if len(rows) == limit else None)


def style_candidates(body):
    _require(isinstance(body, dict) and body.keys() == {'asset_id', 'scope'})
    key, scope = body['asset_id'], body['scope']
    _require(type(key) is int and 0 < key < 2**63 and isinstance(scope, str) and 0 < len(scope) <= 128)
    record = _call('source', dict(id=key, scope=scope))
    style = record.get('style')
    if record.get('scope') != scope or record.get('id') != key or not isinstance(style, dict):
        raise CliError('not_found', '画风不存在或索引已切换，请重新选择。')
    items, seen = [], set()

    def add(kind, raw):
        name = _name(raw)
        if name and (kind, name.casefold()) not in seen:
            items.append(dict(name=name, type=kind))
            seen.add((kind, name.casefold()))

    add('style', style.get('slug'))
    for group in style.get('groups') or []:
        for row in group.get('loras') or []:
            add('lora', row.get('name'))
    return {'items': items}


def _origin(image):
    _require(isinstance(image, dict) and isinstance(image.get('source'), dict), '请选择有效图卡。')
    src = image['source']
    iid = normalize.identifier(image.get('id'))
    _require(iid and normalize.identifier(src.get('image_id')) == iid
             and src.get('site') in ('civitai.com', 'civitai.red'), '图卡来源无效。')
    return dict(site=src['site'], image_id=iid, username=normalize.text(image.get('username'), 128),
                **{k: normalize.identifier(src.get(k)) for k in ('model_id', 'version_id', 'post_id')})


_SOURCE_SCHEMA = '''CREATE TABLE IF NOT EXISTS source_records (
    id INTEGER PRIMARY KEY, scope TEXT NOT NULL, asset_id INTEGER NOT NULL,
    site TEXT NOT NULL, image_id INTEGER NOT NULL, username TEXT NOT NULL,
    model_id INTEGER, version_id INTEGER, post_id INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(scope, asset_id, site, image_id))'''


def _save_source(state_dir, scope, asset_id, source):
    root = Path(state_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = root / 'source_records.sqlite3'
    if path.is_symlink():
        raise OSError('Invalid source store')
    with closing(sqlite_util.connect(path, timeout=5.0)) as db:
        sqlite_util.ensure_schema(db, path, 'civitai_hub.source_records',
                                  lambda conn: conn.execute(_SOURCE_SCHEMA))
        with sqlite_util.immediate_tx(db):
            params = dict(source, scope=scope, asset_id=asset_id)
            inserted = db.execute('''INSERT INTO source_records
                (scope, asset_id, site, image_id, username, model_id, version_id, post_id)
                VALUES (:scope, :asset_id, :site, :image_id, :username, :model_id, :version_id, :post_id)
                ON CONFLICT(scope, asset_id, site, image_id) DO NOTHING''', params)
            key = db.execute('''SELECT id FROM source_records WHERE scope=:scope AND asset_id=:asset_id
                                AND site=:site AND image_id=:image_id''', params).fetchone()[0]
    return dict(saved=True, id=key, duplicate=inserted.rowcount == 0)


def _payload(body, fields):
    _require(isinstance(fields, dict) and fields.keys() <= {'positive', 'negative', 'groups', 'model', 'sampler', 'size'})
    data = fields.copy()
    model = data.get('model', '')
    if isinstance(model, dict):
        model = model.get('name')
    _require(isinstance(model, str), '模型名无效。')
    sampler = data.get('sampler', {})
    _require(isinstance(sampler, dict) and sampler.keys() <= {
        'seed_text', 'seed', 'steps', 'cfg', 'sampler', 'sampler_name', 'scheduler', 'denoise'})
    groups = data.get('groups', [])
    _require(isinstance(groups, list) and len(groups) <= 128)
    for group in groups:
        _require(isinstance(group, dict) and group.keys() == {'loras'} and isinstance(group['loras'], list))
        _require(all(isinstance(row, dict) and row.keys() <= {'name', 'active', 'model_weight', 'clip_weight'}
                     for row in group['loras']), 'LoRA 字段无效。')
    data.update(model=model, targets=body['targets'], tags=body.get('tags', []), slug=body.get('slug', ''))
    return data


def contribute(body, image, state_dir):
    """Only reviewed text and styles cross the sink; never forward the ticket, source or media."""
    _require(isinstance(body, dict) and body.keys() <= {'image_ticket', 'targets', 'tags', 'slug', 'fields', 'confirm'})
    _require(body.get('confirm') is True and isinstance(body.get('image_ticket'), str)
             and body['image_ticket'].strip(), '请选择图卡并明确确认。')
    targets = body.get('targets')
    _require(isinstance(targets, list) and 1 <= len(targets) <= 64
             and all(isinstance(key, str) and key for key in targets), '请手选目标库。')
    origin = _origin(image)
    payload = _payload(body, body.get('fields', image.get('fields')))
    enabled = {lib['id'] for lib in libraries()['libraries']}
    _require(all(key in enabled for key in targets), '目标库不存在或已停用，请重新选择。')
    # The sink does not accept or return scope. Check the same index around the write.
    scope = _call('list', {'limit': 1}).get('scope')
    if not isinstance(scope, str) or not scope:
        raise CliError('unavailable', '未取得资源索引标识，未归库。')
    result = _call('contribute', payload)
    key = result.get('id') if isinstance(result, dict) else None
    if type(key) is not int or key <= 0:
        raise CliError('unavailable', '未收到资源编号，请先核对资源库，不要重复提交。')
    try:
        checked = _call('source', dict(id=key, scope=scope))
        if checked.get('scope') != scope or checked.get('id') != key:
            raise CliError('stale', '索引已切换。')
        record = _save_source(state_dir, scope, key, origin)
    except (CliError, OSError, sqlite3.Error):
        # A committed intake transaction is not rolled back by a failure in our own store.
        record = dict(saved=False, error='source_record_failed', message='资源已入库，来源记录失败，请先核对，勿重复提交。')
    return {**result, 'source_record': record}
