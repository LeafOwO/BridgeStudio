"""Local media shelf. Source files are never edited to store user metadata."""
from __future__ import annotations

import io
import re
import json
import os
import sqlite3
import threading
import time
from collections import Counter
from contextlib import closing, contextmanager
from datetime import date
from functools import lru_cache
from itertools import islice
from pathlib import Path
from urllib.parse import urlencode

from agentbridge import MAX_PROMPT_CHARS, config, pathsafe, plugins, sqlite_util
from agentbridge.output import CliError
from agentbridge.services import gallery
from . import folders, metadata
from .web_api import output_scope

PARSER_VERSION = 12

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
    require(isinstance(value, str) and len(value) <= limit and '\0' not in value and (empty or value),
            f'文字无效或超过 {limit:,} 字符。')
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
    '''CREATE TABLE IF NOT EXISTS tones (
        scope TEXT, relative TEXT, version TEXT, tone TEXT NOT NULL,
        PRIMARY KEY(scope, relative))''',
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
def database(home=None):
    path = folders._database_path(home or folders._home(), 'shelf.sqlite3')
    with closing(sqlite_util.connect(path, timeout=10.0, create_parent=False)) as db:
        db.row_factory = sqlite3.Row
        _ensure_schema(db, path, 'gallery.shelf.v2', _SHELF_SCHEMA)
        yield db


def _cached(db, keys):
    return db.execute('SELECT * FROM media WHERE scope=? AND relative=? AND version=?', keys).fetchone()


def _family(auto):
    model = str(auto.get('model') or '').lower()
    if auto.get('source') == 'novelai' or re.search(r'(?:^|[^a-z])(?:novelai|nai)(?![a-z])', model):
        version = re.search(r'(?:novelai|nai|stable diffusion)[ ._-]*(?:diffusion[ ._-]*)?v?(4[._-]5|5)(?!\d)', model)
        if version:
            return 'NAI 5' if version[1] == '5' else 'NAI 4.5'
        return 'NAI'
    hits = set()
    if re.search(r'(?:^|[^a-z])moss(?![a-z])', model):
        hits.add('MOSS')
    if re.search(r'(?:^|[^a-z])anima(?![a-z])', model):
        hits.add('Anima')
    if re.search(r'(?:^|[^a-z])(?:krea[ _.-]*2redmix(?=[0-9.]|$)|(?:krea[ _.-]*2|k2)(?![a-z0-9]))', model):
        hits.add('K2')
    return next(iter(hits)) if len(hits) == 1 else ''


def _families(auto):
    names = [_family({'model': name}) for name in auto.get('model_chain', [])]
    return list(dict.fromkeys(filter(None, names + [_family(auto)])))


def _json_metadata(path, verify):
    with path.open('rb') as fh:
        verify(os.fstat(fh.fileno()))
        raw = fh.read(folders.MAX_JSON_BYTES + 1)
        verify(os.fstat(fh.fileno()))
    if len(raw) > folders.MAX_JSON_BYTES:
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


def _parse(path, version, previous):
    def check_handle(st):
        if not folders._regular(st) or folders.version_for(st) != version:
            raise CliError('version_conflict', '读取期间文件已被替换，请刷新。')

    try:
        auto = (metadata.split_gallery_loras(_json_metadata(path, check_handle)) if path.suffix.lower() == '.json'
                else metadata.inspect_media(path, verify=check_handle))
    except metadata.PromptTooLong as exc:
        auto = dict(metadata._result(), warning=str(exc))
    except OSError:
        # Leave this version pending. Retry on the next deliberate refresh, not in a loop.
        folders._file(path, version)
        return None
    except (ValueError, UnicodeError, RecursionError):
        # Cache damaged and unsupported media too. The fallback below preserves older values.
        auto = {'positive': '', 'negative': '', 'settings': {}, 'source': ''}
    folders._file(path, version)
    if not auto.get('source') and not auto.get('warning') and previous:
        return metadata.split_gallery_loras(_json_object(previous, {}))
    return auto


def _check_index(db, snapshot):
    # Reusing the checked roots must not let the batch outlive their registration.
    active = db.execute('''SELECT 1 FROM catalog.gallery_snapshots s
        JOIN catalog.gallery_state g ON g.key='revision' AND s.revision=CAST(g.value AS INTEGER)
        WHERE s.snapshot_id=? AND s.expires_ns>?''', (snapshot, time.time_ns())).fetchone()
    if not active:
        raise CliError('stale', '图库已变化，请重新加载')


def _cache_metadata(db, parsed, *, snapshot=None, tones=()):
    if not parsed and not tones:
        return
    records = ((*key, PARSER_VERSION, json.dumps(auto, ensure_ascii=False)) for key, auto in parsed)
    with sqlite_util.immediate_tx(db):
        if snapshot:
            _check_index(db, snapshot)
        db.executemany('''INSERT INTO media(scope,relative,version,parser,auto) VALUES (?,?,?,?,?)
            ON CONFLICT(scope,relative,version) DO UPDATE SET parser=excluded.parser,auto=excluded.auto''',
            records)
        if tones:
            db.executemany('INSERT OR REPLACE INTO tones(scope,relative,version,tone) VALUES (?,?,?,?)', tones)


@lru_cache(maxsize=512)
def _local_identity(path, version):
    folders._file(path, version)
    with path.open('rb') as fh:
        if folders.version_for(os.fstat(fh.fileno())) != version:
            raise OSError('workflow changed')
        raw = fh.read(folders.MAX_JSON_BYTES + 1)
    if len(raw) > folders.MAX_JSON_BYTES:
        return ''
    try:
        graph = json.loads(raw.decode('utf-8-sig'))
    except (ValueError, RecursionError):
        return ''
    return metadata.workflow_identity(graph) if isinstance(graph, dict) else ''


def _resolve_workflows(rows):
    """Resolve display names only for the local shelf. Never derive paths from media tags."""
    pending = [(row, row.pop('workflow_identity', None)) for row in rows]
    if not any(key for _, key in pending):
        return
    base = config.path('comfy_dir')
    if not base:
        return
    root = base / 'user' / 'default' / 'workflows'
    names = {}
    remaining, budget = 1024, 64 * 1024 * 1024
    try:
        folders._directory(root)
        stack = [root]
        while stack:
            folder = stack.pop()
            with os.scandir(folder) as entries:
                for entry in entries:
                    remaining -= 1
                    if remaining < 0:
                        return
                    path = folder / entry.name
                    st = os.lstat(path)
                    if folders._linked(st) or entry.name.startswith('.'):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(path)
                    elif (path.suffix.lower() == '.json' and folders._regular(st)
                          and st.st_size <= folders.MAX_JSON_BYTES and not pathsafe.is_sensitive_path(path)):
                        budget -= st.st_size
                        if budget < 0:
                            return
                        key = _local_identity(path, folders.version_for(st))
                        title = metadata._text(path.stem, 160)
                        if key:
                            names[key] = title if key not in names and title.isprintable() else ''
    except (OSError, CliError, ValueError, RecursionError):
        return
    for row, key in pending:
        if isinstance(key, str) and names.get(key):
            row['workflow_match'] = names[key]


def _sources():
    return {entry['scope']: entry for entry in folders.sources()}


def _mark_filter(q):
    color = q.get('color', '')
    require(color in ('', 'red', 'orange', 'green', 'blue', 'purple'))
    mode = q.get('match', 'all')
    require(mode in ('any', 'all'))
    marked = q.get('marked') == '1'
    tagged = q.get('tagged') == '1'
    noted = q.get('noted') == '1'
    tags = {text(t.strip(), 40).casefold() for t in re.split('[,，]', text(q.get('tag', ''), 656)) if t.strip()}
    require(len(tags) <= 16, '最多筛选 16 个标签。')
    if not (marked or tagged or noted or color or tags):
        return None

    def matches(note):
        labels = note.get('tags', ())
        if marked and not (note.get('color') or labels or note.get('note')):
            return False
        if (color and note.get('color') != color) or (noted and not note.get('note')):
            return False
        if not tags:
            return bool(labels) or not tagged
        actual = {t.casefold() for t in labels}
        return bool(tags & actual) if mode == 'any' else tags <= actual

    return matches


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
    data['families'] = _families(auto)
    if auto.get('source') == 'comfyui':
        data['workflow_name'] = auto.get('workflow_name', '')
        data['workflow_match'] = auto.get('workflow_match', '')
        data['model'] = auto.get('model', '')
    if row['kind'] == 'json':
        data['url'] = ''
    if row['kind'] == 'image':
        data['thumb'] = '/api/gallery/thumb?' + query
    if full:
        data.update(auto=auto, manual=manual, settings=auto.get('settings', {}))
    return data


# Cache identity includes the file generation. A manual-only row is not parsed.
_PENDING = "(m.parser IS NOT :parser OR m.auto IS NULL OR m.auto = '')"
_TONE_PENDING = f"({_PENDING} OR NULLIF(t.tone, '') IS NULL)"
_SORTS = {
    'recent': ' ORDER BY i.mtime DESC, i.scope, i.relative',
    'oldest': ' ORDER BY i.mtime, i.scope, i.relative',
    'large': ' ORDER BY i.size DESC, i.scope, i.relative',
    'small': ' ORDER BY i.size, i.scope, i.relative',
    'name': ' ORDER BY filename(i.relative) COLLATE NOCASE, i.scope, i.relative',
    'reverse': ' ORDER BY filename(i.relative) COLLATE NOCASE DESC, i.scope, i.relative',
    'folder': ' ORDER BY i.scope, i.relative COLLATE NOCASE, i.relative',
}
_PAGE = ' LIMIT :limit OFFSET :offset'


def _enrich(db, candidates, args, sources):
    if not _INDEX.acquire(blocking=False):
        return
    try:
        # Prioritize a requested later page, then spend the remaining budget
        # outside the viewport. Never retain a catalog cursor across filesystem IO.
        pending = _TONE_PENDING if args['tone'] else _PENDING
        tone = 't.tone' if args['tone'] else 'NULL'
        keys = f'SELECT i.scope, i.relative, i.version, m.auto, {_PENDING} AS parse, {tone} AS tone '
        wanted = {}
        order = _SORTS[args['sort']]
        if args['offset'] and not args['term'] and not args['tone']:
            page = f'SELECT * FROM ({keys + candidates + order + _PAGE}) WHERE parse LIMIT 64'
            wanted = {row[:3]: row for row in db.execute(page, args)}
        if len(wanted) < 64:
            sql = keys + candidates + ' AND ' + pending + order + ' LIMIT 64'
            wanted.update((row[:3], row) for row in db.execute(sql, args))
        deadline = time.monotonic() + 0.65
        parsed, tones = [], []
        for key, row in islice(wanted.items(), 64):
            if time.monotonic() >= deadline:
                break
            _check_index(db, args['snapshot'])
            try:
                scope, relative, version = key
                _, path, _ = folders._source_file(sources[scope], relative, version, metadata=True)
                if row['parse']:
                    auto = _parse(path, version, row['auto'])
                    if auto is not None:
                        parsed.append((key, auto))
                if args['tone'] and not row['tone']:
                    tones.append((*key, _image_tone(path, version)))
            except (CliError, OSError, ValueError, UnicodeError):
                # The join still counts this generation as pending. Never substitute
                # a different generation or discard an unrelated page on IO failure.
                continue
        _cache_metadata(db, parsed, snapshot=args['snapshot'], tones=tones)
    finally:
        _INDEX.release()


def _read_page(db, candidates, args, star, marks, family, meta_only):
    # The total includes only visible rows. Pending includes candidates whose
    # metadata (and thus search match) isn't yet known, even outside the page.
    visible = []
    if args['tone']:
        visible.append('t.tone=:tone')
    if args.get('lora') or args.get('members'):
        def has_lora(raw):
            names = [metadata._basename(item.get('name')).casefold() for item in _json_object(raw, {}).get('loras', [])
                     if isinstance(item, dict)]
            return sorted(names) == args['members'] if args['members'] else args['lora'] in names
        db.create_function('has_lora', 1, has_lora)
        visible.append('has_lora(m.auto)')
    if family:
        def matches(raw):
            names = _families(_json_object(raw, {}))
            return family in names or family == 'NAI' and any(x.startswith('NAI ') for x in names)
        db.create_function('family_matches', 1, matches)
        visible.append('family_matches(m.auto)')
    if meta_only or args['kind'] not in ('image', 'video'):
        known = "coalesce(json_extract(CASE WHEN json_valid(m.auto) THEN m.auto END,'$.source'),'')<>''"
        visible.append(known if meta_only else "(i.kind!='json' OR " + known + ")")
    term = args['term']
    condition = ' AND '.join(visible)
    total = 'COUNT(*)' if term or not condition else f'COUNT(CASE WHEN {condition} THEN 1 END)'
    missing = _TONE_PENDING if args['tone'] else _PENDING
    count, pending = db.execute(f'SELECT {total}, COUNT(CASE WHEN {missing} THEN 1 END) ' +
                                candidates, args).fetchone()
    if condition:
        candidates += ' AND ' + condition
    sql = 'SELECT i.*, m.auto, m.manual, ' + star + ' AS favorite ' + candidates + _SORTS[args['sort']]
    if term:
        count = 0
    else:
        sql += _PAGE
    page = []
    for row in db.execute(sql, args):
        auto = _json_object(row['auto'], {})
        manual = _json_object(row['manual'], {})
        if term:
            note = marks.get(note_key(row['scope'], row['relative']), {}) if marks else {}
            if not any(term in value.casefold() for value in (
                    row['relative'], note.get('note', ''), *note.get('tags', ()),
                    auto.get('positive', ''), auto.get('negative', ''),
                    *(item['name'] for item in auto.get('loras', [])),
                    manual.get('positive', ''), manual.get('negative', ''))):
                continue
            count += 1
            if not args['offset'] < count <= args['offset'] + args['limit']:
                continue
        # 列表仅保留预览，全文搜索和详情读取完整缓存。
        for fields in (auto, manual):
            for key in ('positive', 'negative'):
                if key in fields:
                    fields[key] = fields[key][:320]
        page.append((folders._snapshot_row(row), bool(row['favorite']), auto, manual))
    return page, count, pending


def calendar(q):
    scope, kind = q.get('scope', ''), q.get('kind', 'image')
    require(kind in ('image', 'video'))
    # Group the complete source without parsing media or returning paths and prompts.
    hours = {}
    today = date.today().isoformat()
    with (folders.shelf_index(q.get('snapshot', ''), scope) as (snapshot_id, index, _),
          closing(sqlite_util.connect(index, readonly=True)) as db):
        for stamp, count in db.execute("""
                SELECT strftime('%Y-%m-%d %H', mtime, 'unixepoch', 'localtime'), COUNT(*)
                FROM media_index WHERE snapshot_id=? AND kind=? GROUP BY 1
                """, (snapshot_id, kind)):
            if stamp and stamp[:10] <= today:
                day = stamp[:10]
                if day not in hours:
                    hours[day] = [0] * 24
                hours[day][int(stamp[11:])] = count
    return dict(hours=hours, today=today, snapshot=snapshot_id)


def _date_filter(q):
    start, end = q.get('date_from', ''), q.get('date_to', '')
    if not start and not end:
        return None
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        raise CliError('bad_param', '请提供有效的起止日期（年-月-日）。') from None
    require(first.isoformat() == start and last.isoformat() == end and first <= last <= date.today(),
            '请按先后顺序选择起止日期，最晚可选今天。')
    return start, end


def listing(q):
    scope = q.get('scope', '')
    kind = q.get('kind', '')
    require(kind in ('', 'image', 'video', 'json'))
    folder = text(q.get('folder', ''), 2048)
    dates = _date_filter(q)
    family = q.get('family', '')
    tone = q.get('tone', '')
    require(tone in ('', 'gray', 'black', 'white', *_HUES))
    require(family in ('', 'NAI', 'NAI 4.5', 'NAI 5', 'Anima', 'MOSS', 'K2'))
    meta_only = q.get('meta') == '1'
    limit = number(q.get('limit', '48'), 1, 200)
    offset = number(q.get('offset', '0'), 0, 1000000)
    term = text(q.get('q', ''), 256).strip().casefold()
    tag = _mark_filter(q)
    sort = q.get('sort', 'recent')
    require(sort in _SORTS)
    exact = q.get('file', '')
    require(isinstance(exact, str))
    favorite_only = q.get('fav') == '1'
    supplied_snapshot = q.get('snapshot', '')
    members = []
    if 'members' in q:
        try:
            names = json.loads(q['members'])
        except (ValueError, RecursionError):
            raise CliError('bad_param', '组合成员无效。') from None
        require(kind == 'image' and not q.get('lora') and isinstance(names, list) and 1 <= len(names) <= 32)
        members = sorted(text(name, 512, empty=False).casefold() for name in names)
    with (folders.shelf_index(supplied_snapshot, scope) as (snapshot_id, index, sources),
          database(index.parent) as db):
        marks, enabled = annotations() if term or tag else ({}, False)
        default = next(src for src in sources.values() if src.default)
        favorites = gallery.load_fav() if not scope or scope == default.scope else set()
        args = dict(snapshot=snapshot_id, scope=scope, kind=kind, tone=tone, file=exact, parser=PARSER_VERSION,
                    offset=offset, limit=limit, term=term, default_scope=default.scope,
                    lora=text(q.get('lora', ''), 512).casefold(), members=members)
        db.execute('ATTACH DATABASE ? AS catalog', (str(index),))
        db.create_function('output_star', 1, lambda rel: bool(favorites) and str(default.root / rel) in favorites)
        star = '''CASE WHEN i.scope=:default_scope THEN output_star(i.relative)
                  ELSE EXISTS(SELECT 1 FROM stars s WHERE s.scope=i.scope AND s.relative=i.relative) END'''
        candidates = 'FROM catalog.media_index i LEFT JOIN media m USING(scope,relative,version)'
        if tone:
            candidates += ' LEFT JOIN tones t USING(scope,relative,version)'
        candidates += ' WHERE i.snapshot_id=:snapshot'
        if tone:
            candidates += " AND i.kind='image'"
        if dates:
            args['date_from'], args['date_to'] = dates
            # Match the calendar's local civil days, including daylight saving changes.
            candidates += " AND date(i.mtime, 'unixepoch', 'localtime') BETWEEN :date_from AND :date_to"
        children = []
        folder_media_count = 0
        if 'folder' in q and not exact and scope:
            args['prefix'] = folder + '/' if folder else ''
            candidates += ' AND substr(i.relative,1,length(:prefix))=:prefix'
            tail = 'substr(i.relative,length(:prefix)+1)'
            sub = f"substr({tail},1,instr({tail},'/')-1)"
            # Direct files group under the empty child. Include them in the
            # confirmed move count without joining or parsing their metadata.
            for child, count, media_count in db.execute(
                    f"SELECT {sub} AS child, COUNT(*), SUM(kind IN ('image','video')) "
                    "FROM catalog.media_index i WHERE snapshot_id=:snapshot AND scope=:scope "
                    "AND substr(relative,1,length(:prefix))=:prefix GROUP BY child ORDER BY child COLLATE NOCASE",
                    args):
                folder_media_count += media_count
                if child:
                    children.append(dict(name=child, count=count))
            if not (dates or term or tag or favorite_only or family or meta_only or kind or tone):
                candidates += f" AND instr({tail},'/')=0"
        if kind:
            candidates += ' AND i.kind=:kind'
        if exact:
            candidates += ' AND i.relative=:file'
        if favorite_only:
            candidates += ' AND ' + star
        if tag:
            db.create_function('marked', 2, lambda src, rel: tag(marks.get(note_key(src, rel), {})))
            candidates += ' AND marked(i.scope,i.relative)'
        args['sort'] = sort
        if sort in ('name', 'reverse'):
            db.create_function('filename', 1, lambda rel: rel.rsplit('/', 1)[-1])

        _enrich(db, candidates, args, sources)
        with sqlite_util.read_tx(db):
            page, count, pending = _read_page(db, candidates, args, star, marks, family, meta_only)
        if not (term or tag):
            marks, enabled = annotations([note_key(row['scope'], row['relative']) for row, *_ in page])
    _resolve_workflows(auto for _, _, auto, _ in page)
    items = [_decorate(row, sources[row['scope']].default, fav, marks, auto, manual)
             for row, fav, auto, manual in page]
    if members:
        for item, (_, _, auto, _) in zip(items, page):
            item['loras'] = [dict(row, name=metadata._basename(row['name'])) for row in auto['loras']]
    return dict(items=items, count=count, offset=offset, more=offset + len(items) < count,
                pending=pending, annotations=enabled, snapshot=snapshot_id, folders=children,
                folder_media_count=folder_media_count)


def detail(q):
    keys = identity(q)
    with folders._store() as (catalog, home):
        source, path, st = folders._target(catalog, home, *keys, metadata=True)
        with database(home) as db:
            cached = _cached(db, keys)
            previous = cached['auto'] if cached else None
            auto = None
            if not previous or cached['parser'] != PARSER_VERSION:
                auto = _parse(path, keys[2], previous)
                if auto is not None:
                    _cache_metadata(db, [(keys, auto)])
            if auto is None:
                auto = _json_object(previous, {})
            manual = _json_object(cached['manual'], {}) if cached else {}
            if source.default:
                fav = str(path) in gallery.load_fav()
            else:
                fav = bool(db.execute('SELECT 1 FROM stars WHERE scope=? AND relative=?', keys[:2]).fetchone())
        marks, enabled = annotations(note_key(*keys[:2]))
        if config.state_dir('gallery') != home or folders._target(catalog, home, *keys, metadata=True)[0] != source:
            raise CliError('stale_root', '目录已切换。')
    row = folders._row(*keys, st.st_size, st.st_mtime)
    _resolve_workflows([auto])
    return dict(_decorate(row, source.default, fav, marks, auto, manual, full=True), annotations=enabled)


def edit(body):
    keys = identity(body)
    require(any(k in body for k in ('positive', 'negative')), '请提供要补录的提示词。')
    with _WRITE, database() as db, sqlite_util.immediate_tx(db):
        cached = _cached(db, keys)
        manual = _json_object(cached['manual'], {}) if cached and cached['manual'] else {}
        for name in ('positive', 'negative'):
            if name in body:
                if body[name] is None:
                    manual.pop(name, None)
                else:
                    manual[name] = text(body[name], MAX_PROMPT_CHARS)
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


def _small_image(path, version, edge, *, optional=False):
    from PIL import Image, ImageOps
    with path.open('rb') as fh:
        require(folders.version_for(os.fstat(fh.fileno())) == version, '文件已更新，请刷新。')
        try:
            with Image.open(fh) as im:
                if im.width * im.height > 48000000:
                    if optional:
                        return None
                    raise CliError('bad_param', '图片过大，请查看原图。')
                im.thumbnail((edge, edge))
                return ImageOps.exif_transpose(im).convert('RGBA')
        except (OSError, Image.DecompressionBombError, ValueError) as exc:
            if isinstance(exc, PermissionError) or isinstance(exc, OSError) and exc.errno is not None:
                raise
            if optional:
                return None
            raise CliError('image_missing', '无法解码这张图片。') from None


_HUES = {'red': 15, 'orange': 45, 'yellow': 70, 'green': 165, 'cyan': 195,
         'blue': 255, 'purple': 295, 'pink': 345}


def _image_tone(path, version):
    # Only a tone query decodes pixels. Bucket by coverage so complementary colors don't average to gray.
    import colorsys
    with _THUMBS:
        sample = _small_image(path, version, 32, optional=True)
    folders._file(path, version)
    counts = Counter()
    pixels = sample.getcolors(1024) if sample is not None else ()
    for count, (red, green, blue, alpha) in pixels:
        if not alpha:
            continue
        hue, saturation, brightness = colorsys.rgb_to_hsv(red, green, blue)
        if brightness < 40:
            tone = 'black'
        elif saturation < .15:
            tone = 'white' if brightness >= 222 else 'gray'
        else:
            tone = next((name for name, end in _HUES.items() if hue * 360 < end), 'red')
        counts[tone] += count * alpha
    return counts.most_common(1)[0][0] if counts else 'none'


def _make_webp(path, version):
    from PIL import WebPImagePlugin  # noqa: F401
    out = io.BytesIO()
    try:
        _small_image(path, version, 420).save(out, format='WEBP', quality=82)
    except (OSError, ValueError):
        raise CliError('image_missing', '无法生成这张图片的缩略图。') from None
    return out.getvalue()


@contextmanager
def _previews(home):
    path = folders._database_path(home, 'previews.sqlite3')
    with closing(sqlite_util.connect(path, timeout=5.0, create_parent=False)) as db:
        _ensure_schema(db, path, 'gallery.previews.v1', (_PREVIEWS_SCHEMA,))
        yield db


def lora_info(body):
    """Resolve one lightbox stack in one scan. Never guess between same-name files."""
    from agentbridge.services import lora

    names = body.get('names')
    require(isinstance(names, list) and 1 <= len(names) <= 256)
    require(all(isinstance(name, str) and 0 < len(name) <= 512 for name in names))
    items = {entry['rel'].replace('\\', '/'): entry for entry in lora.scan_loras()
             if lora.relative_lora(entry.get('rel'))}
    index = lora.LoraIndex(items)
    result = []
    for name in names:
        matches = index.matches(name, allow_relocated=False)
        if len(matches) != 1:
            result.append({'warning': '存在同名模型' if matches else '本机未找到'})
            continue
        rel = matches[0]
        entry = items[rel]
        if not entry.get('model_name') and entry.get('path'):
            entry['model_name'] = lora._read_meta(Path(entry['path']), suffixes=('.metadata.json',))['model_name']
        result.append(dict(rel=rel, name=entry['name'], preview=entry.get('preview'),
                           model_name=entry.get('model_name')))
    return {'items': result}


def thumbnail(q):
    keys = identity(q)
    # Use a small independent cache, never the originals or the annotation DB.
    # Source registration and file generation are checked even on a cache hit.
    # Pixel encoding happens outside any SQLite transaction/connection.
    with _THUMBS:
        home = folders._home()
        with _previews(home) as db:
            hit = db.execute('SELECT data FROM previews WHERE scope=? AND relative=? AND version=?', keys).fetchone()
        path = folders.resolve(*keys)
        require(path.suffix.lower() in gallery.IMG_EXT)
        if hit:
            blob = hit[0]
        else:
            blob = _make_webp(path, keys[2])
            if len(blob) <= 262144:
                if folders._home() != home:
                    raise CliError('stale_root', '目录已切换。')
                with _previews(home) as db, sqlite_util.immediate_tx(db):
                    db.execute('INSERT OR REPLACE INTO previews VALUES(?,?,?,?,?)', (*keys, time.time_ns(), blob))
                    # Keep at most 1,024 thumbnails even across many source folders.
                    if db.execute('SELECT count(*) FROM previews').fetchone()[0] > 1024:
                        db.execute('''DELETE FROM previews WHERE rowid IN (
                            SELECT rowid FROM previews ORDER BY created LIMIT 64)''')
            folders.resolve(*keys)
        if config.state_dir('gallery') != home:
            raise CliError('stale_root', '目录已切换。')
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

    def semantic(body):
        from .semantic import execute
        return execute(body)

    mount('POST', 'semantic', semantic)
    mount('GET', 'copies', sharing.listing)
    mount('POST', 'copies', sharing.write)
    mount('GET', 'sources', lambda q: {'items': folders.sources()})
    mount('GET', 'list', listing)
    mount('GET', 'calendar', calendar)
    mount('GET', 'detail', detail)
    mount('POST', 'lora-info', lora_info)
    mount('GET', 'thumb', thumbnail)
    mount('GET', 'trash', trash)
    mount('POST', 'source', change_source)
    mount('POST', 'edit', edit)
    mount('POST', 'batch', batch)
