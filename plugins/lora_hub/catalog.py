"""Private, root-scoped LoRA catalog. The model files and their sidecars are never modified."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import sqlite3
import stat
import threading
import time
import unicodedata
from collections import OrderedDict
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from agentbridge.output import CliError
from agentbridge.services import lora
from . import sites

_APP_ID = int.from_bytes(b'ABLH', 'big')
_VERSION = 1
_EXT = '.safetensors'
_PREVIEWS = tuple(prefix + ext for prefix in ('.preview', '') for ext in ('.webp', '.png', '.jpg', '.jpeg'))
_SIDECARS = lora.META_SUFFIXES + _PREVIEWS
_SIDECAR_TABLE = '''CREATE TABLE sidecars (
    root TEXT NOT NULL, rel TEXT NOT NULL, sha TEXT NOT NULL, stamp TEXT NOT NULL,
    payload TEXT NOT NULL, searchable TEXT NOT NULL, PRIMARY KEY(root,rel,sha),
    FOREIGN KEY(root,rel,sha) REFERENCES locations(root,rel,sha))'''
_DEVICE = re.compile(r'(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])', re.I)
_BAD_CHARS = re.compile(r'[\x00-\x1f\x7f-\x9f\ud800-\udfff<>:"\\|?*]')
_SCHEMA = (
    '''CREATE TABLE models (
        sha TEXT PRIMARY KEY NOT NULL CHECK(length(sha)=64 AND sha NOT GLOB '*[^a-f0-9]*'),
        size INTEGER NOT NULL CHECK(size BETWEEN 1 AND 4294967296),
        category TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '[]',
        favorite INTEGER NOT NULL DEFAULT 0 CHECK(favorite IN (0,1)), note TEXT NOT NULL DEFAULT '')''',
    '''CREATE TABLE roots (root TEXT PRIMARY KEY NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
        last_scan INTEGER)''',
    '''CREATE TABLE locations (
        root TEXT NOT NULL REFERENCES roots(root), rel TEXT NOT NULL, sha TEXT NOT NULL REFERENCES models(sha),
        rel_key TEXT NOT NULL, stem_key TEXT NOT NULL, stamp TEXT NOT NULL,
        seen INTEGER NOT NULL, present INTEGER NOT NULL CHECK(present IN (0,1)),
        PRIMARY KEY(root,rel,sha))''',
    'CREATE UNIQUE INDEX current_path ON locations(root,rel) WHERE present=1',
    'CREATE INDEX by_model ON locations(root,sha,present)',
    'CREATE INDEX by_rel ON locations(root,rel_key) WHERE present=1',
    'CREATE INDEX by_stem ON locations(root,stem_key) WHERE present=1',
    '''CREATE TABLE sources (
        sha TEXT NOT NULL REFERENCES models(sha), provider TEXT NOT NULL, matched_by TEXT NOT NULL,
        url TEXT NOT NULL, payload TEXT NOT NULL, searchable TEXT NOT NULL,
        PRIMARY KEY(sha,provider,matched_by,url))''',
)


def _relative(rel):
    if not isinstance(rel, str) or not 1 <= len(rel) <= 1024 or _BAD_CHARS.search(rel):
        raise CliError('bad_param', '相对文件名无效。')
    for part in rel.split('/'):
        if (not part or len(part) > 255 or part.endswith((' ', '.'))
                or _DEVICE.fullmatch(part.split('.', 1)[0].rstrip(' '))):
            raise CliError('bad_param', '相对文件名含禁止的路径段。')
    return rel


def _reparse(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _check_path(path):
    # Do not resolve first: even a junction pointing back *inside* the root is not allowed.
    if '..' in path.parts or path.drive.startswith('\\\\'):
        raise CliError('bad_param', '目录配置不安全。')
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            break
        except OSError:
            raise CliError('missing', '无法检查目录或文件。') from None
        if _reparse(info) or (part != path and not stat.S_ISDIR(info.st_mode)):
            raise CliError('forbidden', '路径中不能有链接、重解析点或无效目录。')
    return path


def safe_path(root: Path, rel: str) -> Path:
    """Validate every existing component, including the root. A new leaf is allowed."""
    return _check_path(Path(root).absolute() / _relative(rel))


def _digest(sha):
    if not isinstance(sha, str) or not re.fullmatch('[0-9a-f]{64}', sha):
        raise CliError('bad_param', '需要完整的小写 SHA-256。')
    return sha


def _fold(value):
    return unicodedata.normalize('NFC', value).casefold()


def _text(value, limit, multiline=False):
    if not isinstance(value, str) or len(value) > limit or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]', value):
        raise CliError('bad_param', '文本类型、长度或字符无效。')
    if not multiline and any(c in value for c in '\r\n\t'):
        raise CliError('bad_param', '需要单行文本。')
    return unicodedata.normalize('NFC', value.strip())


def _stamp(info):
    return f'{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}'


def _location(root, rel, sha, size):
    _digest(sha)
    path = safe_path(root, rel)
    if path.suffix.lower() != _EXT or type(size) is not int or not 0 < size <= 4 << 30:
        raise CliError('bad_param', '请选择有效的 safetensors 文件。')
    try:
        info = path.lstat()
    except OSError:
        raise CliError('missing', '未找到已校验的模型。') from None
    if _reparse(info) or not stat.S_ISREG(info.st_mode) or info.st_size != size:
        raise CliError('stale', '模型在校验期间发生了变化。')
    return rel, sha, size, _stamp(info)


def _metadata(path, sidecars):
    suffixes = [suffix for suffix, _ in sidecars if suffix in lora.META_SUFFIXES]
    if not suffixes:
        return {}
    for suffix in suffixes:
        _check_path(path.with_suffix(suffix))
    raw = lora._read_meta(path, suffixes=suffixes, strict=True)
    result = dict(model_name=sites._text(raw['model_name']), base_model=sites._text(raw['base_model']),
                  sidecar_tags=sites._strings(raw['tags']), words=sites._strings(raw['trigger_words'], 256))
    for key in ('model_id', 'version_id'):
        if number := sites._number(raw.get(key)):
            result[key] = number
    if result['base_model'].casefold() in ('unknown', 'other'):
        result['base_model'] = ''
    return {key: value for key, value in result.items() if value}


def _thumbnail(path, edge):
    # Bounded, local, single-frame input. Never serve the original bytes or image metadata.
    from PIL import Image
    limit = 8 << 20
    info = path.lstat()
    if _reparse(info) or not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
        return ''
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) != info.st_size:
        return ''
    with Image.open(io.BytesIO(data), formats=('PNG', 'JPEG', 'WEBP')) as image:
        if image.width * image.height > 16_000_000 or getattr(image, 'is_animated', False):
            return ''
        image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        with image.convert('RGB') as small:
            small.info.clear()
            out = io.BytesIO()
            small.save(out, 'WEBP', quality=82, method=4)
    return 'data:image/webp;base64,' + base64.b64encode(out.getvalue()).decode('ascii')


class Catalog:
    def __init__(self, state: Path, root: Path):
        self.database = Path(state).absolute() / 'catalog.sqlite3'
        self.root = Path(root).absolute()
        self._key = hashlib.sha256(os.fsencode(os.path.normcase(str(self.root)))).hexdigest()
        scope = os.path.normcase(str(self.database)) + self._key
        self._scope = hashlib.sha256(os.fsencode(scope)).hexdigest()[:20]
        self._preview_cache: OrderedDict[tuple, str] = OrderedDict()
        self._preview_lock = threading.Lock()

    @contextmanager
    def _db(self, *, write=False, create=False, check=None):
        """Readers never initialize a catalog. A transaction owns both schema and data changes."""
        path = _check_path(self.database)
        try:
            if create:
                path.parent.mkdir(parents=True, exist_ok=True)
            elif not path.exists():
                if write:
                    raise CliError('missing', '尚未建立本地索引。')
                yield None
                return
            mode = 'rwc' if create else ('rw' if write else 'ro')
            with closing(sqlite3.connect(path.as_uri() + '?mode=' + mode, uri=True,
                                         timeout=5, isolation_level=None)) as db:
                db.row_factory = sqlite3.Row
                db.create_function('fold', 1, _fold)
                db.execute('PRAGMA foreign_keys=ON')
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                try:
                    app = db.execute('PRAGMA application_id').fetchone()[0]
                    version = db.execute('PRAGMA user_version').fetchone()[0]
                    if not app and not version and not db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone():
                        if not create:
                            if write:
                                raise CliError('missing', '尚未建立本地索引。')
                            yield None
                            return
                        for sql in _SCHEMA:
                            db.execute(sql)
                        db.execute(f'PRAGMA application_id={_APP_ID}')
                        db.execute(f'PRAGMA user_version={_VERSION}')
                    elif (app, version) != (_APP_ID, _VERSION):
                        raise CliError('wrong_index', '不支持此索引或版本，未执行迁移。')
                    # The original v1 catalog has no sidecar cache. Keep existing snapshots
                    # readable before the first scan and preserve compatibility with v1 writers.
                    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sidecars'").fetchone():
                        if create:
                            db.execute(_SIDECAR_TABLE)
                        else:
                            db.execute('CREATE TEMP TABLE sidecars (root,rel,sha,stamp,payload,searchable)')
                    yield db
                    if check:
                        check()
                    db.commit()
                finally:
                    if db.in_transaction:
                        db.rollback()
        except sqlite3.Error as exc:
            if getattr(exc, 'sqlite_errorcode', None) in (5, 6) or 'locked' in str(exc):
                raise CliError('busy', '本地索引正忙，请稍后重试。') from None
            raise CliError('wrong_index', '本地索引不可用，请检查目录或恢复一致快照。') from None
        except OSError:
            raise CliError('missing', '无法访问本地索引目录。') from None

    def _snapshot(self, db):
        row = db.execute('SELECT revision,last_scan FROM roots WHERE root=?', (self._key,)).fetchone() if db else None
        return tuple(row) if row else (0, None)

    def _revision(self, revision):
        return f'{self._scope}-{revision}'

    def _put(self, db, entry, generation):
        rel, sha, size, stamp = entry
        db.execute('INSERT INTO models(sha,size) VALUES(?,?) ON CONFLICT(sha) DO NOTHING', (sha, size))
        if db.execute('SELECT size FROM models WHERE sha=?', (sha,)).fetchone()[0] != size:
            raise CliError('stale', '相同散列的文件大小不一致。')
        db.execute('''INSERT INTO locations(root,rel,sha,rel_key,stem_key,stamp,seen,present)
                      VALUES(?,?,?,?,?,?,?,1) ON CONFLICT(root,rel,sha) DO UPDATE SET
                      stamp=excluded.stamp,seen=excluded.seen,present=1''',
                   (self._key, rel, sha, _fold(rel), _fold(Path(rel).stem), stamp, generation))

    def folders(self):
        """Only offer ordinary top-level directories in this instance's library."""
        with os.scandir(_check_path(self.root)) as entries:
            return sorted((entry.name for entry in entries if not entry.name.startswith('.')
                           and entry.name.casefold() not in ('imgs', 'recipes')
                           and entry.is_dir(follow_symlinks=False) and not _reparse(entry.stat(follow_symlinks=False))),
                          key=_fold)

    def _put_metadata(self, db, rel, sha, stamp, details):
        payload = json.dumps(details, ensure_ascii=False)
        searchable = _fold(' '.join(str(value) for value in details.values()))
        db.execute('INSERT OR REPLACE INTO sidecars VALUES(?,?,?,?,?,?)',
                   (self._key, rel, sha, stamp, payload, searchable))

    def record(self, rel: str, sha: str, size: int, *, fields=None, category=''):
        """Register a file just verified and published by the installer, not a full scan."""
        entry = _location(self.root, rel, sha, size)
        with self._db(write=True, create=True) as db:
            db.execute('INSERT OR IGNORE INTO roots(root) VALUES(?)', (self._key,))
            db.execute('UPDATE roots SET revision=revision+1 WHERE root=?', (self._key,))
            db.execute('UPDATE locations SET present=0 WHERE root=? AND rel=? AND present=1', (self._key, rel))
            self._put(db, entry, self._snapshot(db)[0])
            if category:
                db.execute("UPDATE models SET category=? WHERE sha=? AND category=''", (_text(category, 80), sha))
            if fields is not None:
                self._put_metadata(db, rel, sha, 'installed', fields)
            return self._item(db, sha)

    def _walk(self, check):
        pending = ['']
        while pending:
            check()
            folder = pending.pop()
            directory = safe_path(self.root, folder) if folder else _check_path(self.root)
            models, adjacent = [], {}
            with os.scandir(directory) as children:
                for child in children:
                    check()
                    rel = f'{folder}/{child.name}' if folder else child.name
                    info = child.stat(follow_symlinks=False)
                    if _reparse(info):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(_relative(rel))
                    elif stat.S_ISREG(info.st_mode):
                        name = os.path.normcase(child.name)
                        if name.lower().endswith(_EXT):
                            models.append((rel, name[:-len(_EXT)]))
                        elif name.endswith(_SIDECARS):
                            adjacent[name] = _stamp(info)
            for rel, stem in models:
                companions = [(suffix, adjacent[stem + suffix]) for suffix in _SIDECARS if stem + suffix in adjacent]
                # Windows DirEntry.stat() can omit the volume and file IDs returned by lstat().
                yield rel, _stamp((self.root / rel).lstat()), companions

    def scan(self, check, *, tick=None):
        from .files import cached_fields, inspect_file

        check()
        tick = tick or check
        with self._db() as db:
            revision, last_scan = self._snapshot(db)
            known = {}
            if db:
                for row in db.execute('''SELECT l.rel,l.sha,l.stamp,s.stamp AS sidecars FROM locations l
                                         LEFT JOIN sidecars s USING(root,rel,sha)
                                         WHERE l.root=? AND l.present=1''', (self._key,)):
                    known[row['rel']] = row
        # Hash outside the write lock. An install or a newer scan fences off an old snapshot.
        updates = []
        sidecar_updates = []
        retired = set(known)
        unique = set()
        skipped = 0
        reused = 0
        try:
            for rel, before, companions in self._walk(tick):
                previous = known.get(rel)
                # Old stamps only described adjacent files. Upgrade once on a cache hit.
                sidecar_stamp = 'header1:' + json.dumps(companions)
                if previous and previous['stamp'] == before:
                    retired.remove(rel)
                    sha = previous['sha']
                    unique.add(sha)
                    reused += 1
                    if sidecar_stamp == previous['sidecars']:
                        continue
                    fields = cached_fields(safe_path(self.root, rel))
                else:
                    path = safe_path(self.root, rel)
                    try:
                        result = inspect_file(path, tick)
                    except CliError as error:
                        if error.code not in ('bad_param', 'invalid_file', 'invalid_lora', 'invalid_safetensors'):
                            raise
                        tick()
                        skipped += 1
                        continue
                    sha = result['id']
                    entry = _location(self.root, rel, sha, result['size'])
                    if before != entry[3]:
                        raise CliError('stale', '模型在扫描期间发生了变化，请重新扫描。')
                    unique.add(sha)
                    updates.append(entry)
                    fields = result['fields']
                details = {**fields, **_metadata(self.root / rel, companions)}
                sidecar_updates.append((rel, sha, sidecar_stamp, details))
        except OSError:
            raise CliError('missing', '模型目录或文件不可读，保留上次扫描结果。') from None
        check()
        changed = bool(updates or sidecar_updates or retired or last_scan is None)
        generation = revision + int(changed)
        with self._db(write=True, create=True, check=check) as db:
            if self._snapshot(db)[0] != revision:
                raise CliError('stale', '扫描期间索引已更新，请重新扫描。')
            now = int(time.time())
            db.execute('''INSERT INTO roots(root,revision,last_scan) VALUES(?,?,?)
                          ON CONFLICT(root) DO UPDATE SET revision=excluded.revision,last_scan=excluded.last_scan''',
                       (self._key, generation, now))
            db.executemany('UPDATE locations SET present=0 WHERE root=? AND rel=? AND present=1',
                           ((self._key, rel) for rel in retired))
            for entry in updates:
                tick()
                self._put(db, entry, generation)
            for update in sidecar_updates:
                self._put_metadata(db, *update)
            missing = db.execute('''SELECT count(*) FROM (SELECT sha FROM locations WHERE root=?
                                    GROUP BY sha HAVING max(present)=0)''', (self._key,)).fetchone()[0]
        indexed = reused + len(updates)
        return dict(scanned=indexed + skipped, indexed=indexed, total=len(unique),
                    duplicates=indexed - len(unique), missing=missing, skipped=skipped,
                    reused=reused, last_scan=now, changed=changed, revision=self._revision(generation))

    def _item(self, db, sha, preferred=None):
        _digest(sha)
        if not db:
            raise CliError('missing', '当前目录没有该模型记录。')
        return self._items(db, [sha], preferred)[0]

    def get(self, sha):
        with self._db() as db:
            return self._item(db, sha)

    def current(self, sha):
        # A draft must not resolve a path whose content was replaced since scanning.
        with self._db() as db:
            item = self._item(db, sha)
            rows = db.execute('''SELECT rel,stamp FROM locations WHERE root=? AND sha=? AND present=1
                                 ORDER BY rel''', (self._key, sha)).fetchall()
            for rel, stamp in rows:
                try:
                    if _stamp(safe_path(self.root, rel).lstat()) == stamp:
                        return item if item['rel'] == rel else self._item(db, sha, rel)
                except FileNotFoundError:
                    continue
                except OSError:
                    raise CliError('missing', '无法读取模型，请检查目录后重新扫描。') from None
        raise CliError('missing', '本地 LoRA 已失联或发生变化，请重新扫描。')

    def _items(self, db, shas, preferred=None):
        shas = list(shas)
        if not shas:
            return []
        marks = ','.join('?' for _ in shas)
        models = {r['sha']: r for r in db.execute(
            f'SELECT * FROM models WHERE sha IN ({marks})', shas)}
        locations: dict[str, list] = {}
        for row in db.execute(
                f'SELECT l.sha,l.rel,l.present,s.payload FROM locations l LEFT JOIN sidecars s USING(root,rel,sha) '
                f'WHERE l.root=? AND l.sha IN ({marks}) ORDER BY l.sha,present DESC,seen DESC,l.rel', (self._key, *shas)):
            locations.setdefault(row['sha'], []).append(row)
        sources: dict[str, list] = {}
        for row in db.execute(
                f'SELECT sha,payload FROM sources WHERE sha IN ({marks}) '
                'ORDER BY sha,provider,matched_by,url', shas):
            sources.setdefault(row['sha'], []).append(json.loads(row['payload']))
        items = []
        for sha in shas:
            model = models.get(sha)
            rows = locations.get(sha)
            if not model or not rows:
                raise CliError('missing', '当前目录没有该模型记录。')
            live = sorted(row['rel'] for row in rows if row['present'])
            rel = preferred or (live[0] if live else rows[0]['rel'])
            metadata = next((json.loads(row['payload']) for row in rows if row['rel'] == rel and row['payload']), {})
            items.append(dict(id=sha, name=Path(rel).stem, rel=rel, **metadata,
                              locations=live or [r['rel'] for r in rows],
                              size=model['size'], category=model['category'],
                              tags=json.loads(model['tags']), favorite=bool(model['favorite']),
                              note=model['note'], missing=not live, sources=sources.get(sha, [])))
        return items

    def list(self, q='', category='', favorite=False, duplicates=False, missing=False, offset=0, limit=48):
        if (type(offset) is not int or not 0 <= offset <= 10_000_000 or type(limit) is not int or not 1 <= limit <= 100
                or any(type(v) is not bool for v in (favorite, duplicates, missing))):
            raise CliError('bad_param', '筛选条件或分页参数无效。')
        q, category = _fold(_text(q, 512)), _text(category, 80)
        with self._db() as db:
            revision, last_scan = self._snapshot(db)
            page = dict(items=[], total=0, categories=[], offset=offset, limit=limit,
                        last_scan=last_scan, revision=self._revision(revision))
            if db is None:
                return page
            page['categories'] = [r[0] for r in db.execute('''SELECT DISTINCT m.category FROM locations l
                JOIN models m USING(sha) WHERE l.root=? AND m.category!='' ORDER BY m.category''', (self._key,))]
            # Filter folded identities, not individual locations. Search must not reduce duplicate counts.
            sql = '''WITH grouped AS (
                SELECT sha,min(rel) AS first_rel,count(*) AS copies FROM locations l
                WHERE root=:root AND present=:live GROUP BY sha)
                SELECT g.sha FROM grouped g JOIN models m USING(sha)
                WHERE (:live OR NOT EXISTS (SELECT 1 FROM locations l WHERE l.root=:root AND l.sha=g.sha AND l.present=1))
                AND (NOT :duplicates OR g.copies>1) AND (NOT :favorite OR m.favorite=1)
                AND (:category='' OR m.category=:category)'''
            if q:
                sql += ''' AND (instr(g.sha,:q) OR instr(fold(m.category),:q) OR instr(fold(m.note),:q)
                    OR instr(fold(m.tags),:q) OR EXISTS (SELECT 1 FROM locations l LEFT JOIN sidecars s USING(root,rel,sha)
                    WHERE l.root=:root AND l.sha=g.sha AND l.present=:live
                    AND (instr(l.rel_key,:q) OR instr(s.searchable,:q)))
                    OR EXISTS (SELECT 1 FROM sources s WHERE s.sha=g.sha AND instr(s.searchable,:q)))'''
            args = dict(root=self._key, live=not missing, duplicates=duplicates, favorite=favorite,
                        category=category, q=q, limit=limit, offset=offset)
            page['total'] = db.execute('SELECT count(*) FROM (' + sql + ')', args).fetchone()[0]
            shas = [row[0] for row in db.execute(
                sql + ' ORDER BY fold(g.first_rel),g.first_rel,g.sha LIMIT :limit OFFSET :offset', args)]
            page['items'] = self._items(db, shas)
        return page

    def edit(self, sha, fields: dict):
        if not isinstance(fields, dict) or not fields or set(fields) - {'category', 'tags', 'favorite', 'note'}:
            raise CliError('bad_param', '仅可编辑分类、标签、收藏和备注。')
        updates = {}
        if 'category' in fields:
            updates['category'] = _text(fields['category'], 80)
        if 'note' in fields:
            updates['note'] = _text(fields['note'], 2048, multiline=True)
        if 'favorite' in fields:
            if type(fields['favorite']) is not bool:
                raise CliError('bad_param', '收藏状态必须为布尔值。')
            updates['favorite'] = fields['favorite']
        if 'tags' in fields:
            values = fields['tags']
            if not isinstance(values, list) or len(values) > 64:
                raise CliError('bad_param', '请提供至多 64 个标签。')
            tags = dict.fromkeys(_fold(_text(v, 80)) for v in values)
            if '' in tags:
                raise CliError('bad_param', '标签不能为空。')
            updates['tags'] = json.dumps(list(tags), ensure_ascii=False)
        with self._db(write=True) as db:
            self._item(db, sha)
            assignments = ','.join(f'{key}=?' for key in updates)
            db.execute(f'UPDATE models SET {assignments} WHERE sha=?', (*updates.values(), sha))
            return self._item(db, sha)

    def link(self, sha, source: dict):
        """Only accept the filtered sites.match projection, never a raw upstream response."""
        allowed = {'provider', 'url', 'model_id', 'version_id', 'matched_by', 'title', 'base_model', 'tags', 'words', 'time'}
        if not isinstance(source, dict) or set(source) - allowed:
            raise CliError('bad_param', '来源字段无效。')
        provider, match, url = (source.get(k) for k in ('provider', 'matched_by', 'url'))
        if (provider, match) not in (('manual', 'manual'), ('civitai', 'sha256'), ('huggingface', 'sha256')):
            raise CliError('bad_param', '手工链接和散列核对来源不能混用。')
        try:
            parts = urlsplit(_text(url, 1024))
            if (not parts.hostname or parts.scheme != 'https' or parts.username is not None or parts.fragment
                    or (parts.query and not re.fullmatch('modelVersionId=[0-9]+', parts.query))):
                raise ValueError
        except ValueError:
            raise CliError('bad_param', '需要公开的 HTTPS 模型链接。') from None
        record = dict(source)
        record.setdefault('time', int(time.time()))
        payload = json.dumps(record, ensure_ascii=False, allow_nan=False)
        searchable = _fold(' '.join(str(v) for k, v in record.items() if k != 'time'))
        with self._db(write=True) as db:
            if self._item(db, sha)['missing']:
                raise CliError('missing', '失联的模型不能关联新来源。')
            db.execute('''INSERT INTO sources VALUES(?,?,?,?,?,?)
                          ON CONFLICT(sha,provider,matched_by,url) DO UPDATE SET
                          payload=excluded.payload,searchable=excluded.searchable''',
                       (sha, provider, match, url, payload, searchable))
            return self._item(db, sha)

    def resolve(self, name):
        if not isinstance(name, str):
            raise CliError('bad_param', '模型名称无效。')
        name = _relative(name.replace('\\', '/'))
        has_ext = name.lower().endswith(_EXT)
        rel = name if has_ext else name + _EXT
        with self._db() as db:
            if db:
                def candidates(column, value):
                    return db.execute(f'''SELECT sha,rel FROM locations WHERE root=? AND present=1
                                      AND {column}=? ORDER BY rel''', (self._key, value)).fetchall()

                rows = []
                if '/' in name or has_ext:
                    rows = candidates('rel', rel) or candidates('rel_key', _fold(rel))
                if not rows and '/' not in name:
                    rows = candidates('stem_key', _fold(Path(rel).stem))
                if len({r['sha'] for r in rows}) > 1:
                    raise CliError('ambiguous', '同名文件内容不同，请指定完整相对名或手工绑定。')
                if rows:
                    return self._item(db, rows[0]['sha'], rows[0]['rel'])
        raise CliError('missing', '没有匹配的本地模型。')

    def preview(self, sha, *, large=False):
        _digest(sha)
        with self._db() as db:
            rows = db.execute('''SELECT rel,stamp FROM locations WHERE root=? AND sha=? AND present=1
                                 ORDER BY rel LIMIT 8''', (self._key, sha)).fetchall() if db else []
        return self._preview(rows, sha, edge=448 if large else 160)

    def model_preview(self, rel):
        """A local model need not have been hashed to show its adjacent thumbnail."""
        model = safe_path(self.root, rel)
        if model.suffix.lower() not in ('.safetensors', '.pt', '.ckpt', '.bin'):
            raise CliError('bad_param', '请指定 LoRA 模型。')
        try:
            info = model.lstat()
            if stat.S_ISREG(info.st_mode) and not _reparse(info):
                return self._preview([(rel, _stamp(info))], '')
        except OSError:
            pass
        return {'image': ''}

    def _preview(self, rows, sha, edge=160):
        for rel, stamp in rows:
            try:
                model = safe_path(self.root, rel)
                if _stamp(model.lstat()) != stamp:
                    continue
                for suffix in _PREVIEWS:
                    try:
                        candidate = safe_path(self.root, rel[:-len(model.suffix)] + suffix)
                        info = candidate.lstat()
                        if _reparse(info) or not stat.S_ISREG(info.st_mode):
                            continue
                        key = (self._key, sha, rel, stamp, str(candidate), _stamp(info), edge)
                        with self._preview_lock:
                            hit = self._preview_cache.get(key)
                            if hit is not None:
                                self._preview_cache.move_to_end(key)
                        if hit is not None:
                            if _stamp(safe_path(self.root, rel).lstat()) == stamp:
                                return {'image': hit}
                            continue
                        image = _thumbnail(candidate, edge)
                        if image and _stamp(safe_path(self.root, rel).lstat()) == stamp:
                            with self._preview_lock:
                                self._preview_cache[key] = image
                                self._preview_cache.move_to_end(key)
                                while len(self._preview_cache) > 64:
                                    self._preview_cache.popitem(last=False)
                            return {'image': image}
                    except (OSError, ImportError, ValueError, SyntaxError, CliError):
                        continue
            except (OSError, CliError):
                continue
        return {'image': ''}
