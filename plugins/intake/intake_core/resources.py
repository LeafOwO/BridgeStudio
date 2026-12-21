"""统一资源读写与本机复核能力。临时上传、兼容导出由调用方负责。"""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path

from . import thumbs
from .assets import AssetIndex, _describe
from .errors import CliError


def paths(state, settings):
    def location(key, default):
        raw = str(settings.get(key) or '').strip()
        return (Path(state) / raw if raw else default).resolve()

    root = location('asset_root', Path(state))
    return {'asset_root': root, 'asset_index': location('asset_index', root / 'index' / 'assets.sqlite3'),
            'original_image_dir': location('original_image_dir', root / 'originals'),
            'preview_dir': location('preview_dir', root / 'previews')}


def open_index(state=None, settings=None):
    from . import api
    state = api.state_dir(state)
    if settings is None:
        settings, _ = api.load_settings(state)
    dirs = paths(state, settings)
    return AssetIndex(dirs['asset_index'], dirs['original_image_dir'], preview_root=dirs['preview_dir'])


def check_move(state, previous, updated):
    old, new = paths(state, previous), paths(state, updated)
    if new['asset_index'].suffix.lower() not in ('.sqlite', '.sqlite3', '.db') or new['asset_index'].is_dir():
        raise CliError('bad_param', '索引应为 .sqlite3、.sqlite 或 .db 文件。')
    if old['asset_index'] == new['asset_index'] and old['asset_index'].is_file():
        if any(old[k] != new[k] for k in ('preview_dir', 'original_image_dir')):
            if open_index(state, previous).search(include_deleted=True, limit=1):
                raise CliError('asset_move_required', '此索引已有资源。请先迁移文件，或同时指定新索引以切换空库。')


def _validate_tags(tags):
    if not isinstance(tags, list) or len(tags) > 64 or any(not isinstance(t, str) or len(t) > 80 for t in tags):
        raise CliError('bad_param', '最多 64 个标签，单个不超过 80 字。')


def archive(src, state, settings, meta, libraries, slug, tags):
    _validate_tags(tags)
    types = {lib['type'] for lib in libraries}
    model = meta.get('model') or {}
    data = dict(positive=str(meta.get('positive') or ''), negative=str(meta.get('negative') or ''),
                sampler=meta.get('sampler') or {}, source=str(meta.get('source') or ''),
                model=str(model.get('unet') or ''), groups=meta.get('groups') or [],
                size=meta.get('size') or [], clip=str(model.get('clip') or ''), vae=str(model.get('vae') or ''))
    if data['sampler'].get('seed') is not None:
        data['sampler'] = dict(data['sampler'], seed_text=str(data['sampler']['seed']))
    index = open_index(state, settings)
    with tempfile.TemporaryDirectory(dir=state) as folder:
        preview = None
        try:
            image = thumbs.pillow_image()
        except ImportError:
            image = None
        if image is not None:
            preview = Path(folder) / 'preview.webp'
            try:
                with image.open(src) as source:
                    source.thumbnail((160, 160), image.Resampling.LANCZOS)
                    thumbs._fit_mode(source).save(preview, 'WEBP', quality=75, method=4)
            except (OSError, ValueError, KeyError, image.DecompressionBombError) as error:
                raise CliError('thumb_failed', '无法生成 WebP 预览，未保存本次资源。') from error
        row = index.import_image(src, preview=preview, tags=tags,
                                 collections=[lib['id'] for lib in libraries],
                                 prompt=data if 'prompt-json' in types else None,
                                 style=dict(data, slug=slug) if 'style-md' in types else None)
    item = index.get(row['id'], include_deleted=True)
    original = next(v for v in item['variants'] if v['role'] == 'original')
    row['scope'] = index_scope(index.database)
    row['preview_ready'] = any(v['role'] == 'preview' and v['sha256'] != row['sha256'] for v in item['variants'])
    return row, {'ok': True, 'skipped': row['duplicate'], 'path': str(index.object_path(original['storage_key']))}


def _number(value):
    try:
        n = int(value)
        if not -(1 << 63) <= n < 1 << 63:
            raise ValueError
        return n
    except (TypeError, ValueError, OverflowError):
        raise CliError('bad_param', '资源 ID 或分页参数无效。') from None


def read_item(index, key, deleted=False):
    item = index.get(_number(key), include_deleted=deleted)
    if not item:
        raise CliError('not_found', '资源不存在或已移入回收站。')
    return item


def public(item):
    data = dict(item)
    for key in ('prompt', 'style'):
        fields = data.get(key)
        sampler = (fields or {}).get('sampler') or {}
        if isinstance(sampler.get('seed'), int):
            data[key] = dict(fields, sampler=dict(sampler, seed_text=str(sampler['seed'])))
        elif sampler.get('seed') is None and sampler.get('seed_text') == 'None':
            data[key] = dict(fields, sampler=dict(sampler, seed_text=None))
    data['variants'] = [{k: v for k, v in x.items() if k != 'storage_key'} for x in item['variants']]
    roles = {x['role']: x['sha256'] for x in data['variants']}
    return _describe(data, roles.get('original'), roles.get('preview'))


def index_scope(path):
    return hashlib.sha256(os.path.normcase(str(Path(path).resolve())).encode('utf-8')).hexdigest()[:24]


def locate(query, ctx):
    """Exact read-only lookup before pagination; never use request strings as paths."""
    from . import api
    if not ctx.can_write():
        raise CliError('forbidden', '请使用管理员账号。')
    kind, library, key = (api._query_value(query, field) for field in ('type', 'library', 'key'))
    if not key or not library or len(key) > 2048 or len(library) > 256:
        raise CliError('bad_param', '定位键不完整。')
    if kind in ('vault', 'upload'):
        rows = api.gallery(limit=2, locate=(kind, library, key))['items']
    elif kind in ('prompt', 'intake-style'):
        state = api.state_dir()
        settings, _ = api.load_settings(state)
        vault = api.vault_of(None, settings)
        if kind == 'prompt':
            registry = api.libs.load_registry(api.registry_path(state), vault)
            lib = api.pick_prompt_lib(registry, library)
            rows = [dict(item, library_id=library, annotation_key=key)
                    for item in (api.read_prompt_entries(lib) if lib else []) if api.prompt_key(item) == key][:1]
        else:
            rows = [item for item in api.collect_styles(vault, state, with_thumbs=False)
                    if item['library_id'] == library and item['file'] == key]
    else:
        raise CliError('bad_param', '不支持此来源。')
    if len(rows) != 1:
        raise CliError('not_found', '来源已移动、不可用或无法唯一定位。')
    return rows[0]


def list_items(payload):
    from .api import truthy
    index = open_index()
    trash = truthy(payload.get('trash'))
    rows = index.search(str(payload.get('q') or ''), collection=payload.get('collection') or None,
                        tag=payload.get('tag') or None, deleted_only=trash,
                        limit=_number(payload.get('limit', 40)), offset=_number(payload.get('offset', 0)))
    scope = index_scope(index.database)
    return {'scope': scope, 'items': [dict(row, scope=scope) for row in rows]}


def source(payload):
    """跨插件消费仅按 ID 取选中记录，不传递磁盘路径或文件内容。"""
    index = open_index()
    _check_scope(index, payload)
    scope = index_scope(index.database)
    if payload.get('id') is not None:
        item = read_item(index, payload['id'])
        return dict(scope=scope, **{k: item[k] for k in ('id', 'prompt', 'style', 'collections', 'tags')})
    kind = str(payload.get('kind') or '')
    if kind not in ('prompt', 'style'):
        raise CliError('bad_param', '请选择提示词或画风。')
    return {'scope': scope, 'ids': index.candidates(kind, payload.get('collection'), payload.get('tag'))}


def _check_scope(index, request, *, query=False):
    # Legacy callers without a scope explicitly address the current index.
    # A supplied scope must match the very object used for the operation.
    if 'scope' not in request:
        return
    scope = request['scope']
    if query and isinstance(scope, (list, tuple)) and len(scope) == 1:
        scope = scope[0]
    if not isinstance(scope, str) or scope != index_scope(index.database):
        raise CliError('not_found', '资源索引已切换，请切回原索引或刷新。')


def get(query):
    from .api import _query_value, truthy
    p = {k: _query_value(query, k) for k in query}
    if not p.get('id'):
        return list_items(p)
    index = open_index()
    scope = index_scope(index.database)
    _check_scope(index, query, query=True)
    return dict(public(read_item(index, p['id'], truthy(p.get('trash')))), scope=scope)


def _image(query, role, *, index=None, expected=None):
    from .api import _query_value
    values = query.get('id')
    raw = _query_value(query, 'id')
    if (set(query) - {'id', 't', 'scope'} or not re.fullmatch(r'[1-9][0-9]{0,18}', raw)
            or isinstance(values, (tuple, list)) and len(values) != 1):
        raise CliError('bad_param', '只接受单个正整数资源 ID。')
    key = _number(raw)
    index = index or open_index()
    _check_scope(index, query, query=True)
    obj = index.image_variant(key, role)
    if not obj or (expected and obj['original_sha256'] != expected):
        raise CliError('not_found', '资源不存在或已移入回收站。')
    if role == 'preview' and (obj['sha256'] == obj['original_sha256'] or max(obj['width'], obj['height']) > 160):
        raise CliError('not_found', '无独立微型预览，请安装 Pillow 后重新导入。')
    mime = obj['mime']
    ext = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp'}.get(mime)
    sha = obj['sha256']
    if not ext or obj['storage_key'].removeprefix('preview:') != f'{sha[:2]}/{sha}.{ext}':
        raise CliError('asset_conflict', '对象格式或存储键与索引不符。')
    try:
        path = index.object_path(obj['storage_key'])
        data = path.read_bytes()
    except OSError:
        raise CliError('not_found', '资源文件不可用，请检查当前索引和对象目录。') from None
    if len(data) != obj['size'] or hashlib.sha256(data).hexdigest() != sha:
        raise CliError('asset_conflict', '对象内容与索引不符。')
    return 200, {'Content-Type': mime, 'Cache-Control': 'private, no-store',
                 'X-Content-Type-Options': 'nosniff'}, data


def style_preview(digest):
    index = open_index()
    for row in index.lookup(digest):
        if row['role'] == 'original':
            return _image({'id': [str(row['asset_id'])]}, 'preview', index=index, expected=digest)
    raise CliError('not_found', '画风样图不在当前资源库或已回收。')


def preview(query):
    return _image(query, 'preview')


def original(query):
    return _image(query, 'original')


def change(body):
    index = open_index()
    _check_scope(index, body)
    if body.get('action') == 'tags':
        _validate_tags(body.get('tags'))
        return index.replace_tags(_number(body.get('id')), body['tags'])
    which = {'trash': index.soft_delete, 'restore': index.restore}.get(body.get('action'))
    if not which:
        raise CliError('bad_param', '仅支持修改标签、移入回收站和恢复。')
    key = _number(body.get('id'))
    read_item(index, key, True)
    return {'id': key, 'changed': which(key)}


def _inspect(payload):
    from .inspect_media import inspect_media
    return inspect_media(payload)


def _contribute(payload):
    from .contribution import contribute
    return contribute(payload)


def _local_admin_route(fn):
    import functools

    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            from agentbridge import plugins as _bridge_plugins
        except ImportError:
            raise CliError('forbidden', '仅本机管理员可访问画风档案库。') from None
        role = _bridge_plugins.current_role()
        if role != 'admin' or not _bridge_plugins.is_loopback(_bridge_plugins.current_remote()):
            raise CliError('forbidden', '仅本机管理员可访问画风档案库。')
        return fn(*args, **kwargs)

    wrapped.local_browser_only = True
    return wrapped


def routes(ctx):
    ctx.register_route('GET', '/api/intake/locate', _local_admin_route(lambda q: locate(q, ctx)))
    ctx.register_route('GET', '/api/intake/assets/scope', _local_admin_route(lambda: {'scope': index_scope(open_index().database)}))
    ctx.register_route('GET', '/api/intake/assets', _local_admin_route(get))
    ctx.register_route('GET', '/api/intake/assets/preview', _local_admin_route(preview))
    ctx.register_route('GET', '/api/intake/assets/original', _local_admin_route(original))
    ctx.register_route('GET', '/api/intake/assets/facets', _local_admin_route(lambda: open_index().facets()))
    ctx.register_route('GET', '/api/intake/assets/lookup', _local_admin_route(lookup))
    ctx.register_route('POST', '/api/intake/assets', _local_admin_route(lambda q, b: change(b)))
    from . import api
    ctx.register_capability('asset.libraries', lambda p: {'libraries': api.library_options()},
                            kind='source', title='资源来源库', admin_only=True)
    ctx.register_capability('asset.source', source, kind='source', title='统一库抽取数据', admin_only=True,
                            public=lambda result: result)
    ctx.register_capability('asset.list', list_items, kind='source', title='检索资源', admin_only=True)
    ctx.register_capability('asset.inspect', _inspect, kind='source', title='检查待审素材',
                            scope='local', admin_only=True, public=lambda result: result)
    ctx.register_capability('asset.contribute', _contribute, kind='sink', title='复核后写入统一资源库',
                            scope='local', admin_only=True, public=lambda result: result)


def lookup(query):
    from .api import _query_value
    return {'items': open_index().lookup(_query_value(query, 'sha256'))}
