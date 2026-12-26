"""Local media shelf. Source files are never edited to store user metadata."""
from __future__ import annotations

import io
import re
import json
import os
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from urllib.parse import urlencode

from agentbridge import config, plugins, sqlite_util
from agentbridge.output import CliError
from agentbridge.services import gallery
from . import folders, metadata
from .web_api import output_scope

PARSER_VERSION = 2

def _json_object(raw, fallback):
    if not raw:
        return fallback
    try:
        value = json.loads(raw)
    except (TypeError, ValueError, UnicodeError):
        return fallback
    return value if isinstance(value, dict) else fallback


_WRITE = threading.RLock()
_INDEX = threading.Lock()
_THUMBS = threading.BoundedSemaphore(2)


def require(ok, message='请检查图库参数。'):
    if not ok:
        raise CliError('bad_param', message)


def text(value, limit, *, empty=True):
    require(isinstance(value, str) and len(value) <= limit and '\0' not in value and (empty or value))
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise CliError('bad_param', '文本包含无效字符。') from None
    return value


def params(query):
    result = {}
    for k, values in query.items():
        if isinstance(values, (tuple, list)):
            require(len(values) == 1)
            values = values[0]
        result[k] = text(values, 2048)
    return result


def number(value, low, high):
    require(value.isascii() and value.isdecimal() and len(value) < 10)
    n = int(value)
    require(low <= n <= high)
    return n


def identity(row):
    require(isinstance(row, dict))
    return tuple(text(row.get(k), limit, empty=False) for k, limit in
                 (('scope', 128), ('relative', 1800), ('version', 256)))


def note_key(scope, relative):
    return json.dumps([scope, relative], ensure_ascii=False, separators=(',', ':'))


def notes_call(name, data):
    return plugins.call_capability('annotations.' + name, data, plugin='annotations')['result']


def annotations(query=None):
    """Fetch sparse marks rather than doing a lookup for every file on disk."""
    marks = {}
    offset = 0
    keys = query if isinstance(query, list) else [query]
    try:
        while True:
            request = {'type': 'gallery', 'offset': offset, 'limit': 100}
            if query is not None:
                request = {'keys': [{'type': 'gallery', 'id': k} for k in keys[offset:offset + 100]]}
            response = notes_call('query', request)
            for item in response['items']:
                marks[item['id']] = item
            if query is not None:
                offset += len(request['keys'])
                if offset >= len(keys):
                    return marks, True
            else:
                offset += len(response['items'])
                if offset >= response['total'] or not response['items']:
                    return marks, True
    except CliError as exc:
        if exc.code != 'capability_not_found':
            raise
        return {}, False


_SHELF_SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS media (
        scope TEXT, relative TEXT, version TEXT, parser INTEGER, auto TEXT,
        manual TEXT, PRIMARY KEY(scope, relative, version))''',
    '''CREATE TABLE IF NOT EXISTS stars (
        scope TEXT, relative TEXT, PRIMARY KEY(scope, relative))''',
)
_PREVIEWS_SCHEMA = '''CREATE TABLE IF NOT EXISTS previews(
    scope TEXT, relative TEXT, version TEXT, created INTEGER, data BLOB,
    PRIMARY KEY(scope,relative))'''


def _ensure_schema(db, path, key, statements):
    sqlite_util.ensure_schema(
        db, path, key,
        lambda conn: [conn.execute(sql) for sql in statements],
    )


@contextmanager
def database():
    path = config.state_dir('gallery') / 'shelf.sqlite3'
    db = sqlite_util.connect(path, timeout=10.0)
    try:
        db.row_factory = sqlite3.Row
        _ensure_schema(db, path, 'gallery.shelf.v1', _SHELF_SCHEMA)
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


def _cached(db, keys):
    return db.execute('SELECT * FROM media WHERE scope=? AND relative=? AND version=?', keys).fetchone()


def _family(auto):
    source = auto.get('source', '')
    model = str(auto.get('model') or '').lower()
    hits = set()
    if source == 'novelai' or re.search(r'(?:^|[^a-z])(?:novelai|nai)(?![a-z])', model):
        hits.add('NAI')
    if re.search(r'(?:^|[^a-z])moss(?![a-z])', model):
        hits.add('MOSS')
    if re.search(r'(?:^|[^a-z])(?:krea[ _.-]*2|k2)(?![a-z0-9])', model):
        hits.add('K2')
    return next(iter(hits)) if len(hits) == 1 else ''


def _json_metadata(path, verify):
    with path.open('rb') as fh:
        verify(os.fstat(fh.fileno()))
        raw = fh.read(4194305)
    if len(raw) > 4194304:
        return {}
    obj = json.loads(raw.decode('utf-8-sig'))
    if not isinstance(obj, dict):
        return {}
    result = metadata._parse({'parameters': obj}, False)
    if result:
        return result
    if isinstance(obj.get('nodes'), list) and any(isinstance(n, dict) and 'type' in n for n in obj['nodes']):
        return dict(source='comfyui')
    if isinstance(obj.get('positive'), str) and ('negative' in obj or 'settings' in obj):
        settings = obj.get('settings')
        return metadata._result('json', obj['positive'], obj.get('negative'),
                                metadata._settings(settings if isinstance(settings, dict) else {}),
                                metadata._basename(obj.get('model')))
    return {}


def _parse(db, keys):
    cached = _cached(db, keys)
    if cached and cached['parser'] == PARSER_VERSION and cached['auto']:
        return _json_object(cached['auto'], {})
    path = folders.metadata_path(*keys)
    def check_handle(st):
        if folders.version_for(st) != keys[2]:
            raise CliError('version_conflict', '读取期间文件已被替换，请刷新。')

    try:
        auto = (_json_metadata(path, check_handle) if path.suffix.lower() == '.json'
                else metadata.inspect_media(path, verify=check_handle))
    except OSError:
        # Leave this version pending. Retry on the next deliberate refresh, not in a loop.
        folders.metadata_path(*keys)
        return None
    except (ValueError, UnicodeError, RecursionError):
        # Cache damaged and unsupported media too. The fallback below preserves older values.
        auto = {'positive': '', 'negative': '', 'settings': {}, 'source': ''}
    folders.metadata_path(*keys)
    if not auto.get('source') and cached and cached['auto']:
        auto = _json_object(cached['auto'], {})
    db.execute('''INSERT INTO media(scope, relative, version, parser, auto) VALUES (?,?,?,?,?)
        ON CONFLICT(scope,relative,version) DO UPDATE SET parser=excluded.parser,auto=excluded.auto''',
        (*keys, PARSER_VERSION, json.dumps(auto, ensure_ascii=False)))
    return auto


def _sources():
    return {entry['scope']: entry for entry in folders.sources()}


def _decorate(row, default, favorite, marks, auto, manual, *, full=False):
    keys = identity(row)
    scope, rel, version = keys
    key = note_key(scope, rel)
    note = marks.get(key, {})
    query = urlencode(dict(scope=scope, relative=rel, version=version))
    data = {k: row[k] for k in ('scope', 'relative', 'version', 'kind', 'name', 'mtime', 'size')}
    data.update(default=default, favorite=favorite, tags=note.get('tags', []), annotation=note,
                url='/api/gallery/file?' + query, source=auto.get('source', ''),
                positive=manual.get('positive', auto.get('positive', '')),
                negative=manual.get('negative', auto.get('negative', '')))
    data['family'] = _family(auto)
    if row['kind'] == 'json':
        data['url'] = ''
    if row['kind'] == 'image':
        data['thumb'] = '/api/gallery/thumb?' + query
    if full:
        data.update(auto=auto, manual=manual, settings=auto.get('settings', {}))
    else:
        for field in ('positive', 'negative'):
            data[field] = data[field][:320]
    return data


def _favorite_set(db):
    return {(r['scope'], r['relative']) for r in db.execute('SELECT * FROM stars')}


def _is_star(keys, default, favorites, stars, root):
    return str(root / keys[1]) in favorites if default else keys[:2] in stars


# Cache identity includes the file generation. A manual-only row is not parsed.
_PENDING = "(m.parser IS NOT :parser OR m.auto IS NULL OR m.auto = '')"
_ORDER = ' ORDER BY i.mtime DESC, i.scope, i.relative'
_PAGE = ' LIMIT :limit OFFSET :offset'


def _enrich(db, candidates, args):
    if not _INDEX.acquire(blocking=False):
        return
    try:
        # Prioritize a requested later page, then spend the remaining budget
        # outside the viewport. Never retain a catalog cursor across filesystem IO.
        keys = 'SELECT i.scope, i.relative, i.version '
        wanted = {}
        if args['offset'] and not args['term']:
            visible = keys + ', ' + _PENDING + ' AS pending ' + candidates + _ORDER + _PAGE
            for row in db.execute(visible, args):
                if row['pending']:
                    wanted[tuple(row[:3])] = None
                    if len(wanted) == 64:
                        break
        if len(wanted) < 64:
            sql = keys + candidates + ' AND ' + _PENDING + _ORDER + ' LIMIT 64'
            for row in db.execute(sql, args):
                wanted[tuple(row)] = None
                if len(wanted) == 64:
                    break
        deadline = time.monotonic() + 0.65
        for key in wanted:
            if time.monotonic() >= deadline:
                break
            try:
                _parse(db, key)
            except (CliError, OSError, ValueError, UnicodeError):
                # The join still counts this generation as pending. Never substitute
                # a different generation or discard an unrelated page on IO failure.
                continue
    finally:
        _INDEX.release()


def listing(q):
    scope = q.get('scope', '')
    kind = q.get('kind', '')
    require(kind in ('', 'image', 'video', 'json'))
    folder = text(q.get('folder', ''), 2048)
    family = q.get('family', '')
    require(family in ('', 'NAI', 'MOSS', 'K2'))
    meta_only = q.get('meta') == '1'
    limit = number(q.get('limit', '48'), 1, 200)
    offset = number(q.get('offset', '0'), 0, 1000000)
    term = text(q.get('q', ''), 256).strip().casefold()
    tag = text(q.get('tag', ''), 40).strip().casefold()
    exact = q.get('file', '')
    require(isinstance(exact, str))
    favorite_only = q.get('fav') == '1'
    supplied_snapshot = q.get('snapshot', '')
    sources = _sources()
    if scope and (scope not in sources or not sources[scope]['available']):
        raise CliError('stale_root', '目录不可用或已更换，请刷新图库。')
    root = config.output_dir().resolve()
    favorites = gallery.load_fav()
    # Only callers explicitly continuing a view may reuse its snapshot.
    snapshot_id = supplied_snapshot or folders.latest_snapshot(scope) or folders.snapshot(scope)
    marks, enabled = annotations() if term or tag else ({}, False)
    args = dict(snapshot=snapshot_id, kind=kind, file=exact, parser=PARSER_VERSION,
                offset=offset, limit=limit, term=term, default_scope=output_scope(root))
    with folders.snapshot_index(snapshot_id, scope) as index, database() as db:
        db.execute('ATTACH DATABASE ? AS catalog', (str(index),))
        db.create_function('output_star', 1, lambda rel: str(root / rel) in favorites)
        star = '''CASE WHEN i.scope=:default_scope THEN output_star(i.relative)
                  ELSE EXISTS(SELECT 1 FROM stars s WHERE s.scope=i.scope AND s.relative=i.relative) END'''
        candidates = '''FROM catalog.media_index i LEFT JOIN media m USING(scope,relative,version)
                        WHERE i.snapshot_id=:snapshot'''
        children = []
        if 'folder' in q and not exact and scope:
            args['prefix'] = folder + '/' if folder else ''
            candidates += ' AND substr(i.relative,1,length(:prefix))=:prefix'
            tail = 'substr(i.relative,length(:prefix)+1)'
            sub = f"substr({tail},1,instr({tail},'/')-1)"
            children = [dict(name=r[0], count=r[1]) for r in db.execute(
                f"SELECT {sub} AS child,COUNT(*) " + candidates +
                f" AND instr({tail},'/')>0 GROUP BY child ORDER BY child COLLATE NOCASE", args)]
            if not (term or tag or favorite_only or family or meta_only or kind):
                candidates += f" AND instr({tail},'/')=0"
        if kind:
            candidates += ' AND i.kind=:kind'
        if exact:
            candidates += ' AND i.relative=:file'
        if favorite_only:
            candidates += ' AND ' + star
        if tag:
            def tagged(src, rel):
                note = marks.get(note_key(src, rel), {})
                return any(tag == t.casefold() for t in note.get('tags', ()))
            db.create_function('tagged', 2, tagged)
            candidates += ' AND tagged(i.scope,i.relative)'

        _enrich(db, candidates, args)
        # Count only unresolved candidates, including ones whose text match is
        # not yet knowable. Do not confuse off-page rows with unparsed rows.
        count, pending = db.execute('SELECT COUNT(*), COUNT(CASE WHEN ' + _PENDING +
                                    ' THEN 1 END) ' + candidates, args).fetchone()
        if family:
            db.create_function('family_of', 1, lambda raw: _family(_json_object(raw, {})))
            args['family'] = family
            candidates += ' AND family_of(m.auto)=:family'
        known = "coalesce(json_extract(CASE WHEN json_valid(m.auto) THEN m.auto END,'$.source'),'')<>''"
        candidates += ' AND ' + (known if meta_only else "(i.kind!='json' OR " + known + ")")
        count = db.execute('SELECT COUNT(*) ' + candidates, args).fetchone()[0]
        sql = 'SELECT i.*, m.auto, m.manual, ' + star + ' AS favorite ' + candidates + _ORDER
        if not term:
            sql += _PAGE
        else:
            count = 0
        page = []
        for row in db.execute(sql, args):
            auto = _json_object(row['auto'], {})
            manual = _json_object(row['manual'], {})
            if term:
                note = marks.get(note_key(row['scope'], row['relative']), {})
                if not any(term in value.casefold() for value in (
                        row['relative'], note.get('note', ''), *note.get('tags', ()),
                        auto.get('positive', ''), auto.get('negative', ''),
                        manual.get('positive', ''), manual.get('negative', ''))):
                    continue
                count += 1
                if not offset < count <= offset + limit:
                    continue
            page.append((folders._snapshot_row(row), bool(row['favorite']), auto, manual))
    if not (term or tag):
        marks, enabled = annotations([note_key(row['scope'], row['relative']) for row, *_ in page])
    items = [_decorate(row, sources[row['scope']]['default'], fav, marks, auto, manual)
             for row, fav, auto, manual in page]
    return dict(items=items, count=count, offset=offset, more=offset + len(items) < count,
                pending=pending, annotations=enabled, snapshot=snapshot_id, folders=children)


def detail(q):
    keys = identity(q)
    path = folders.metadata_path(*keys)
    source = _sources().get(keys[0])
    if not source:
        raise CliError('stale_root', '目录已切换。')
    with database() as db:
        auto = _parse(db, keys)
        cached = _cached(db, keys)
        if auto is None:
            auto = _json_object(cached['auto'], {}) if cached and cached['auto'] else {}
        manual = _json_object(cached['manual'], {}) if cached and cached['manual'] else {}
        fav = _is_star(keys, source['default'], gallery.load_fav(), _favorite_set(db), config.output_dir().resolve())
    marks, enabled = annotations(note_key(*keys[:2]))
    st = folders.metadata_path(*keys).stat()
    row = dict(scope=keys[0], relative=keys[1], version=keys[2], name=path.name, size=st.st_size,
               mtime=int(st.st_mtime), kind='json' if path.suffix.lower() == '.json' else 'video' if path.suffix.lower() in gallery.VIDEO_EXT else 'image')
    return dict(_decorate(row, source['default'], fav, marks, auto, manual, full=True), annotations=enabled)


def edit(body):
    keys = identity(body)
    require(any(k in body for k in ('positive', 'negative')), '请提供要补录的提示词。')
    with _WRITE, database() as db:
        db.execute('BEGIN IMMEDIATE')
        cached = _cached(db, keys)
        manual = _json_object(cached['manual'], {}) if cached and cached['manual'] else {}
        for name in ('positive', 'negative'):
            if name in body:
                if body[name] is None:
                    manual.pop(name, None)
                else:
                    manual[name] = text(body[name], 32768)
        folders.resolve(*keys)
        db.execute('''INSERT INTO media(scope,relative,version,manual) VALUES(?,?,?,?)
            ON CONFLICT(scope,relative,version) DO UPDATE SET manual=excluded.manual''',
            (*keys, json.dumps(manual, ensure_ascii=False)))
    return detail(body)


def change_source(body):
    with _WRITE:
        if body.get('action') == 'add':
            added = folders.add_source(text(body.get('path'), 4096, empty=False))
            return {'scope': added['scope'], 'items': folders.sources()}
        elif body.get('action') == 'rename':
            folders.rename_source(text(body.get('scope'), 128, empty=False), text(body.get('label'), 80, empty=False))
            return {'scope': body['scope'], 'items': folders.sources()}
        elif body.get('action') == 'remove':
            folders.remove_source(text(body.get('scope'), 128, empty=False))
        else:
            raise CliError('bad_param', '请选择添加或移除目录。')
    return {'items': folders.sources()}


def _change_one(action, body, item):
    keys = identity(item)
    if action == 'restore':
        new = folders.restore(text(item.get('trash_id'), 128, empty=False), *keys)
        if new['version'] != keys[2]:
            with database() as db:
                db.execute('''INSERT OR IGNORE INTO media(scope,relative,version,manual)
                              SELECT scope,relative,?,manual FROM media WHERE scope=? AND relative=? AND version=?''',
                           (new['version'], *keys))
        return {}
    if action == 'recycle':
        return {'trash_id': folders.recycle(*keys)['trash_id']}
    path = folders.resolve(*keys)
    if action == 'favorite':
        enabled = body.get('enabled')
        require(type(enabled) is bool)
        source = _sources().get(keys[0])
        require(source, '目录已移除，请刷新。')
        if source['default']:
            if keys[0] != output_scope(config.output_dir()):
                raise CliError('stale_root', '输出目录已更换。')
            # Reuse the CLI's single writer rather than maintaining a second default favorite set.
            folders.resolve(*keys)
            gallery.set_favorite(str(path), enabled)
        else:
            with database() as db:
                folders.resolve(*keys)
                db.execute('INSERT OR IGNORE INTO stars VALUES (?,?)' if enabled else
                           'DELETE FROM stars WHERE scope=? AND relative=?', keys[:2])
        return {'favorite': enabled}
    tags = body.get('tags')
    require(isinstance(tags, list) and len(tags) <= 16)
    tags = list(dict.fromkeys(text(t, 40, empty=False).strip() for t in tags))
    require(all(tags))
    mode = body.get('mode', 'add')
    require(mode in ('add', 'remove', 'set'))
    ident = note_key(*keys[:2])
    marks, enabled = annotations(ident)
    require(enabled, '请先启用收藏与标记插件。')
    current = marks.get(ident, {}).get('tags', [])
    if mode == 'add':
        tags = list(dict.fromkeys(current + tags))
    if mode == 'remove':
        tags = [item for item in current if item not in tags]
    folders.resolve(*keys)
    result = notes_call('update', dict(type='gallery', id=ident, tags=tags))
    return {'tags': result['tags']}


def batch(body):
    action, items = body.get('action'), body.get('items')
    require(action in ('favorite', 'recycle', 'restore', 'tags'))
    require(isinstance(items, list) and 1 <= len(items) <= 100, '一次请选择 1 到 100 个文件。')
    results = []
    for item in items:
        try:
            with _WRITE:
                results.append(dict(ok=True, **_change_one(action, body, item)))
        except CliError as exc:
            results.append(dict(ok=False, code=exc.code, error=exc.message))
        except (OSError, sqlite3.Error, UnicodeError):
            results.append(dict(ok=False, code='io_error', error='文件或索引不可用，请刷新并检查目录权限。'))
    count = sum(r['ok'] for r in results)
    return dict(results=results, success=count, failed=len(results) - count)


def _make_webp(path, version):
    from PIL import Image, ImageOps
    try:
        with path.open('rb') as fh:
            require(folders.version_for(os.fstat(fh.fileno())) == version, '文件已更新，请刷新。')
            with Image.open(fh) as im:
                require(im.width * im.height <= 48000000, '图片过大，请查看原图。')
                im.thumbnail((420, 420))
                out = io.BytesIO()
                ImageOps.exif_transpose(im).convert('RGBA').save(out, format='WEBP', quality=82)
                return out.getvalue()
    except (OSError, Image.DecompressionBombError, ValueError):
        raise CliError('image_missing', '无法解码这张图片。') from None


def thumbnail(q):
    keys = identity(q)
    path = folders.resolve(*keys)
    require(path.suffix.lower() in gallery.IMG_EXT)
    cache_path = config.state_dir('gallery') / 'previews.sqlite3'
    # Use a small independent cache, never the originals or the annotation DB.
    # Source registration and file generation are checked even on a cache hit.
    # Pixel encoding happens outside any SQLite transaction/connection.
    with _THUMBS:
        with closing(sqlite_util.connect(cache_path, timeout=5.0)) as db:
            _ensure_schema(db, cache_path, 'gallery.previews.v1', (_PREVIEWS_SCHEMA,))
            hit = db.execute('SELECT data FROM previews WHERE scope=? AND relative=? AND version=?', keys).fetchone()
        if hit:
            blob = hit[0]
        else:
            blob = _make_webp(path, keys[2])
            if len(blob) <= 262144:
                with closing(sqlite_util.connect(cache_path, timeout=5.0)) as db:
                    _ensure_schema(db, cache_path, 'gallery.previews.v1', (_PREVIEWS_SCHEMA,))
                    with sqlite_util.immediate_tx(db):
                        db.execute('INSERT OR REPLACE INTO previews VALUES(?,?,?,?,?)', (*keys, time.time_ns(), blob))
                        # Keep at most 1,024 thumbnails even across many source folders.
                        if db.execute('SELECT count(*) FROM previews').fetchone()[0] > 1024:
                            db.execute('''DELETE FROM previews WHERE rowid IN (
                                SELECT rowid FROM previews ORDER BY created LIMIT 64)''')
        folders.resolve(*keys)
    return 200, {'Content-Type': 'image/webp', 'Cache-Control': 'private, no-cache'}, blob


def register(ctx):
    from . import sharing
    ctx.gallery_resolve = sharing.resolve
    ctx.gallery_version = folders.version_for
    from . import reroll
    reroll.register(ctx)

    def mount(method, name, fn):
        def call(query, body=None):
            if ctx.current_role() != 'admin' or not ctx.current_remote() or not ctx.is_loopback():
                raise CliError('forbidden', '请使用本机管理员面板。')
            data = params(query) if method == 'GET' else body
            require(isinstance(data, dict))
            try:
                return fn(data)
            except (OSError, sqlite3.Error, UnicodeError):
                raise CliError('gallery_io', '目录或索引暂不可用，请检查文件与目录权限。') from None
        call.local_browser_only = True
        ctx.register_route(method, '/api/gallery/' + name, call)

    def trash(q):
        rows = folders.trash(q.get('scope', ''))
        return {'items': rows, 'count': len(rows)}

    mount('GET', 'copies', sharing.listing)
    mount('POST', 'copies', sharing.write)
    mount('GET', 'sources', lambda q: {'items': folders.sources()})
    mount('GET', 'list', listing)
    mount('GET', 'detail', detail)
    mount('GET', 'thumb', thumbnail)
    mount('GET', 'trash', trash)
    mount('POST', 'source', change_source)
    mount('POST', 'edit', edit)
    mount('POST', 'batch', batch)
