"""本机图库来源、文件代次和同盘回收。权限检查由路由负责。

移动前单独提交意图，随后持 SQLite 写锁复核、无覆盖移动、收尾。
中断时只按文件身份和 SHA-256 对账；无法确定的记录留待下次检查。
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import stat
import sys
import threading
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from typing import NamedTuple

from agentbridge import config, sqlite_util
from agentbridge.output import CliError
from agentbridge.services.gallery import MEDIA_EXT, VIDEO_EXT
from .web_api import output_scope


_LOCK = threading.RLock()
# Prevent another operation on the same generation from keeping the file
# open during a Windows rename. Unrelated files can still hash concurrently.
_MOVE_LOCKS = tuple(threading.Lock() for _ in range(64))
_PRIVATE = '.bridge-studio-trash'
_SNAPSHOT_TTL_NS = 120 * 1_000_000_000
_DEVICE = re.compile(r'(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])', re.I)
_INVALID = re.compile(r'[\x00-\x1f<>:"/\\|?*\ud800-\udfff]')
_ID = re.compile('[a-f0-9]{32}')
_SCHEMA = '''
CREATE TABLE IF NOT EXISTS sources(
  scope TEXT PRIMARY KEY, root TEXT NOT NULL UNIQUE, identity TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS source_names(scope TEXT PRIMARY KEY, label TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS source_bins(
  source_key TEXT PRIMARY KEY, identity TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS trash(
  trash_id TEXT PRIMARY KEY, scope TEXT NOT NULL, root TEXT NOT NULL,
  identity TEXT NOT NULL, is_default INTEGER NOT NULL, relative TEXT NOT NULL,
  version TEXT NOT NULL, size INTEGER NOT NULL, mtime INTEGER NOT NULL,
  sha256 TEXT NOT NULL, created_ns INTEGER NOT NULL,
  location TEXT NOT NULL DEFAULT 'state' CHECK(location IN ('state','source')), bin_identity TEXT,
  phase TEXT NOT NULL CHECK(phase IN ('pending','active','restoring')));
CREATE INDEX IF NOT EXISTS trash_phase ON trash(phase,scope,created_ns);
CREATE TABLE IF NOT EXISTS gallery_state(
  key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT OR IGNORE INTO gallery_state(key,value) VALUES('revision','0');
CREATE TABLE IF NOT EXISTS gallery_snapshots(
  snapshot_id TEXT PRIMARY KEY, scope TEXT NOT NULL, signature TEXT NOT NULL,
  tree_signature TEXT NOT NULL DEFAULT '',
  revision INTEGER NOT NULL DEFAULT 0, created_ns INTEGER NOT NULL, expires_ns INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS media_index(
  snapshot_id TEXT NOT NULL, scope TEXT NOT NULL, relative TEXT NOT NULL,
  version TEXT NOT NULL, size INTEGER NOT NULL, mtime INTEGER NOT NULL, kind TEXT NOT NULL,
  PRIMARY KEY(snapshot_id,scope,relative));
CREATE INDEX IF NOT EXISTS media_index_order
  ON media_index(snapshot_id,mtime DESC,scope,relative);
CREATE INDEX IF NOT EXISTS gallery_snapshots_expiry ON gallery_snapshots(expires_ns);
'''


class _Source(NamedTuple):
    scope: str
    root: Path
    identity: str
    default: bool = False


def version_for(stat_result: os.stat_result) -> str:
    """文件路径 lstat 与调用方打开后的 fstat 使用相同代次。"""
    s = stat_result
    return f'{s.st_dev}:{s.st_ino}:{s.st_size}:{s.st_mtime_ns}'


def _check(ok, code='path_denied', message='目录或文件路径不符合图库要求'):
    if not ok:
        raise CliError(code, message)


def _component(name):
    return (bool(name) and not _INVALID.search(name) and not name.endswith((' ', '.'))
            and not _DEVICE.fullmatch(name.partition('.')[0].rstrip()))


def _reserved(name):
    return name.casefold() == _PRIVATE


def _relative(raw):
    _check(isinstance(raw, str) and raw and all(map(_component, raw.split('/'))))
    _check(not any(map(_reserved, raw.split('/'))))
    _check(Path(raw).suffix.lower() in MEDIA_EXT, 'bad_param', '仅支持图片和视频')
    return raw


def _local(raw):
    _check(isinstance(raw, str) and raw and raw == raw.strip() and '\0' not in raw)
    p = Path(raw)
    _check(p.is_absolute() and p.parent != p and not raw.startswith(('\\\\', '//')))
    _check(all(map(_component, p.parts[1:])))
    if os.name == 'nt':
        _check(re.fullmatch('[A-Za-z]:', p.drive))
        import ctypes
        _check(ctypes.windll.kernel32.GetDriveTypeW(p.anchor) in (2, 3, 6),
               'path_denied', '请选择本机磁盘目录')
    return p


def _walk(path, *, missing=False):
    """绝对路径逐层 lstat，先拒绝链接，再允许规范化或打开。"""
    node = Path(path.anchor)
    _check(path.is_absolute() and node != path)
    for part in path.parts[1:]:
        node /= part
        try:
            st = os.lstat(node)
        except FileNotFoundError:
            if missing:
                return None
            raise
        _check(not _linked(st), 'path_denied', '拒绝链接或重解析点')
        _check(node == path or stat.S_ISDIR(st.st_mode))
    return st


def _linked(st):
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, 'st_file_attributes', 0) & 0x400)


def _directory(path):
    st = _walk(_local(str(path)))
    _check(stat.S_ISDIR(st.st_mode) and st.st_ino, 'source_unavailable', '目录身份不可用')
    # 文件 ID 可能超出 SQLite 有符号整数的范围。
    return f'{st.st_dev}:{st.st_ino}'


def _regular(st):
    return stat.S_ISREG(st.st_mode) and not _linked(st) and st.st_nlink == 1 and st.st_ino != 0


def _file(path, version):
    st = _walk(path)
    _check(_regular(st) and path.resolve(strict=True) == path)
    _check(version_for(st) == version, 'version_conflict', '文件已更换或修改，请刷新图库')
    return st


def _overlap(a, b):
    return a == b or a in b.parents or b in a.parents


def _protect(root, home):
    _check(not any(map(_reserved, root.parts)), 'path_denied', '回收目录及其子目录不能作为来源')
    protected = [Path(config.ROOT), home.parent, Path(sys.executable).parent]
    if os.name == 'nt':
        protected += [Path(os.environ[k]) for k in ('SystemRoot', 'WINDIR', 'ProgramFiles',
                      'ProgramFiles(x86)', 'ProgramW6432', 'ProgramData') if os.environ.get(k)]
    else:
        protected += list(map(Path, ('/etc', '/boot', '/usr', '/dev', '/sys', '/proc', '/bin', '/sbin')))
    _check(not any(_overlap(root, p) for p in protected), 'path_denied', '与程序、系统或状态目录重叠')


def _extra_scope(root, identity):
    value = os.path.normcase(str(root)) + '\0' + identity
    return hashlib.sha256(value.encode('utf-8')).hexdigest()[:24]


def _default():
    root = Path(config.output_dir())
    try:
        # 配置函数可能已经 realpath，原始配置含联接点也须拒绝。
        raw = config.get('output_dir') or config.get('comfy_dir')
        if raw:
            original = Path(os.path.expandvars(os.path.expanduser(str(raw).strip())))
            if not config.get('output_dir'):
                original /= 'output'
            _walk(_local(str(original.absolute())), missing=True)
        _walk(_local(str(root)), missing=True)
        return _Source(output_scope(root), root, '', True)
    except (CliError, OSError, ValueError, RuntimeError):
        # 禁用的来源仍可列出，不为取得展示标识而解析链接。
        key = hashlib.sha256(os.path.normcase(str(root)).encode('utf-8', 'replace')).hexdigest()[:24]
        return _Source(key, root, 'blocked', True)


def _catalog(db):
    return [_default(), *(_Source(r['scope'], Path(r['root']), r['identity'])
                           for r in db.execute('SELECT * FROM sources ORDER BY scope'))]


def _validate(src, catalog, home):
    _check(src.identity != 'blocked', 'path_denied', '默认输出路径不可用')
    _protect(src.root, home)
    identity = _directory(src.root)
    _check(src.root.resolve(strict=True) == src.root)
    _check(not src.identity or src.identity == identity, 'source_stale', '来源目录已更换')
    expected = output_scope(src.root) if src.default else _extra_scope(src.root, identity)
    _check(src.scope == expected, 'source_stale', '来源标识已变化')
    for other in catalog:
        if other is src:
            continue
        _check(other.scope != src.scope and not _overlap(other.root, src.root)
               and other.identity != identity, 'source_overlap', '来源目录重复或互为父子目录')
    return src._replace(identity=identity)


def _lookup(catalog, scope):
    _check(isinstance(scope, str) and scope, 'bad_param', '缺少来源标识')
    src = next((s for s in catalog if s.scope == scope), None)
    _check(src, 'source_stale', '来源已切换或移除')
    return src


def _item(src, available):
    return dict(scope=src.scope, name='默认输出' if src.default else src.root.name,
                default=src.default, available=available)


def _row(scope, relative, version, size, mtime):
    path = Path(relative)
    return dict(scope=scope, relative=relative, version=version, name=path.name,
                kind='json' if path.suffix.lower() == '.json' else 'video' if path.suffix.lower() in VIDEO_EXT else 'image',
                size=size, mtime=int(mtime))


def _scan(src, *, strict=False):
    stack = [src.root]
    while stack:
        directory = stack.pop()
        try:
            if not stat.S_ISDIR(_walk(directory).st_mode):
                continue
            with os.scandir(directory) as entries:
                for entry in entries:
                    if _reserved(entry.name) or not _component(entry.name):
                        continue
                    try:
                        # Windows DirEntry.stat() 可返回 dev/ino=0，不能生成打开代次。
                        st = os.lstat(entry.path)
                    except OSError:
                        if strict:
                            raise
                        continue
                    if _linked(st):
                        continue
                    path = Path(entry.path)
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(path)
                    elif _regular(st) and (path.suffix.lower() in MEDIA_EXT or (path.suffix.lower() == '.json' and st.st_size <= 4194304)):
                        yield _row(src.scope, path.relative_to(src.root).as_posix(),
                                   version_for(st), st.st_size, st.st_mtime)
        except (OSError, CliError):
            if strict:
                raise
            continue


def _home():
    home = _local(str(config.state_dir('gallery')))
    _directory(home)
    return home


def _schema(db):
    db.executescript(_SCHEMA)
    # 原版均在 state 下。原位补列，不扫描、移动或重写历史实体。
    def columns(table):
        return {r['name'] for r in db.execute('PRAGMA table_info(' + table + ')')}

    if not {'location', 'bin_identity'} <= columns('trash'):
        with sqlite_util.immediate_tx(db):
            existing = columns('trash')  # 其他进程可能已完成升级。
            if 'location' not in existing:
                db.execute("ALTER TABLE trash ADD COLUMN location TEXT NOT NULL DEFAULT 'state' "
                           "CHECK(location IN ('state','source'))")
            if 'bin_identity' not in existing:
                db.execute('ALTER TABLE trash ADD COLUMN bin_identity TEXT')
    if 'revision' not in columns('gallery_snapshots'):
        with sqlite_util.immediate_tx(db):
            if 'revision' not in columns('gallery_snapshots'):
                db.execute("ALTER TABLE gallery_snapshots ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
    if 'tree_signature' not in columns('gallery_snapshots'):
        with sqlite_util.immediate_tx(db):
            if 'tree_signature' not in columns('gallery_snapshots'):
                db.execute("ALTER TABLE gallery_snapshots ADD COLUMN tree_signature TEXT NOT NULL DEFAULT ''")


@contextmanager
def _store():
    try:
        home = _home()
        index = home / 'folders.sqlite3'
        for suffix in ('', '-journal', '-wal', '-shm'):
            st = _walk(Path(str(index) + suffix), missing=True)
            _check(st is None or _regular(st))
        with closing(sqlite_util.connect(index, timeout=15.0)) as db:
            db.row_factory = sqlite3.Row
            sqlite_util.ensure_schema(db, index, 'gallery.folders.v1', _schema)
            if db.execute("SELECT 1 FROM trash WHERE phase!='active' LIMIT 1").fetchone():
                with _LOCK, sqlite_util.immediate_tx(db):
                    _reconcile(db, home)
            yield db, home
    except FileExistsError as exc:
        raise CliError('restore_conflict', '已有同名对象，未覆盖') from exc
    except FileNotFoundError as exc:
        raise CliError('not_found', '目录或媒体文件不存在') from exc
    except sqlite3.Error as exc:
        raise CliError('storage_error', '图库清单读写失败') from exc
    except (OSError, RuntimeError) as exc:
        raise CliError('io_error', '图库文件不可用或正被占用') from exc
    except (ValueError, OverflowError) as exc:
        raise CliError('bad_param', '无效的图库参数') from exc


def sources() -> list[dict]:
    result = []
    with _store() as (db, home):
        catalog = _catalog(db)
        for src in catalog:
            try:
                _validate(src, catalog, home)
            except (OSError, CliError):
                result.append(_item(src, False))
            else:
                result.append(_item(src, True))
        names = dict(db.execute('SELECT scope,label FROM source_names'))
        for item in result:
            item['name'] = names.get(item['scope'], item['name'])
    return result


def rename_source(scope, label):
    with _store() as (db, home), _LOCK, db:
        _lookup(_catalog(db), scope)
        db.execute('INSERT OR REPLACE INTO source_names VALUES (?,?)', (scope, label))


def add_source(path: str) -> dict:
    root = _local(path)
    with _store() as (db, home), _LOCK, db:
        db.execute('BEGIN IMMEDIATE')
        identity = _directory(root)
        root = root.resolve(strict=True)
        src = _Source(_extra_scope(root, identity), root, identity)
        _validate(src, _catalog(db), home)
        db.execute('INSERT INTO sources VALUES(?,?,?)', (src.scope, str(root), identity))
        _bump_revision(db)
        return _item(src, True)


def remove_source(scope: str) -> None:
    with _store() as (db, _), _LOCK, db:
        db.execute('BEGIN IMMEDIATE')
        src = _lookup(_catalog(db), scope)
        _check(not src.default, 'source_default', '不能移除默认输出目录')
        db.execute('DELETE FROM sources WHERE scope=?', (scope,))
        _bump_revision(db)


def _revision(db):
    return int(db.execute("SELECT value FROM gallery_state WHERE key='revision'").fetchone()['value'])


def _bump_revision(db):
    db.execute("UPDATE gallery_state SET value=CAST(value AS INTEGER)+1 WHERE key='revision'")


def _snapshot_signature(db, home, scope):
    catalog = _catalog(db)
    parts = []
    for src in catalog:
        # Registration membership is fenced by revision; every registered root is
        # still checked so a replaced source cannot keep serving old pages.
        checked = _validate(src, catalog, home)
        parts.append((checked.scope, str(checked.root), checked.identity, bool(checked.default)))
    return hashlib.sha256(repr((scope, _directory(home), tuple(parts))).encode('utf-8')).hexdigest()


def _tree_fingerprint(src):
    """轻量文件树变更签名：目录 mtime + 媒体文件名/大小/mtime，不解析元数据。"""
    root = src.root
    parts = []
    stack = [root]
    while stack:
        directory = stack.pop()
        rel = directory.relative_to(root).as_posix() if directory != root else ''
        try:
            dst = os.lstat(directory)
            _check(not _linked(dst) and stat.S_ISDIR(dst.st_mode), 'source_stale', '来源目录已变化')
            with os.scandir(directory) as entries:
                rows = []
                for entry in entries:
                    if _reserved(entry.name) or not _component(entry.name):
                        continue
                    try:
                        st = os.lstat(entry.path)
                    except OSError:
                        continue
                    if _linked(st):
                        continue
                    path = Path(entry.path)
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(path)
                    elif _regular(st) and (path.suffix.lower() in MEDIA_EXT or (path.suffix.lower() == '.json' and st.st_size <= 4194304)):
                        rows.append((entry.name, st.st_size, st.st_mtime_ns))
                rows.sort()
                parts.append((rel, dst.st_mtime_ns, tuple(rows)))
        except OSError as exc:
            raise CliError('source_stale', '来源目录已变化，请刷新图库') from exc
    return hashlib.sha256(repr(tuple(sorted(parts))).encode('utf-8')).hexdigest()


def _snapshot_tree_signature(db, home, scope):
    catalog = _catalog(db)
    selected = [_lookup(catalog, scope)] if scope else catalog
    parts = []
    for src in selected:
        checked = _validate(src, catalog, home)
        parts.append((checked.scope, str(checked.root), checked.identity, bool(checked.default),
                      _tree_fingerprint(checked)))
    return hashlib.sha256(repr((scope, _directory(home), tuple(parts))).encode('utf-8')).hexdigest()


def _snapshot_row(row):
    return dict(scope=row['scope'], relative=row['relative'], version=row['version'],
                name=Path(row['relative']).name, kind=row['kind'], size=row['size'],
                mtime=row['mtime'])


def _drop_expired(db, now):
    old = [r['snapshot_id'] for r in db.execute(
        'SELECT snapshot_id FROM gallery_snapshots WHERE expires_ns<=?', (now,))]
    if old:
        db.executemany('DELETE FROM media_index WHERE snapshot_id=?', ((x,) for x in old))
        db.executemany('DELETE FROM gallery_snapshots WHERE snapshot_id=?', ((x,) for x in old))


def _build_snapshot(db, home, scope):
    _check(isinstance(scope, str), 'bad_param', '无效来源')
    _drop_expired(db, time.time_ns())
    revision = _revision(db)
    catalog = _catalog(db)
    selected = [_lookup(catalog, scope)] if scope else catalog
    # Validate the registration set and status directory before scanning. A failure
    # aborts the whole build; no source subset is ever published.
    signature = _snapshot_signature(db, home, scope)
    tree_signature = _snapshot_tree_signature(db, home, scope)
    # Stream into a connection-private SQLite table. Scanning does not hold the
    # catalog write lock; a failed scan cannot publish a partial snapshot.
    db.execute('''CREATE TEMP TABLE snapshot_stage AS
                  SELECT scope,relative,version,size,mtime,kind FROM media_index WHERE 0''')
    with db:
        db.execute('BEGIN')
        for src in selected:
            checked = _validate(src, catalog, home)
            db.executemany('INSERT INTO snapshot_stage VALUES (:scope,:relative,:version,:size,:mtime,:kind)',
                           _scan(checked, strict=True))
            _check(_directory(src.root) == checked.identity, 'source_stale', '扫描期间目录已变化')
    snapshot_id = uuid.uuid4().hex
    with _LOCK, db:
        db.execute('BEGIN IMMEDIATE')
        # Recheck the registration revision and identities at the publish boundary.
        _check(_revision(db) == revision, 'stale', '图库已变化，请重新加载')
        _check(_snapshot_signature(db, home, scope) == signature,
               'stale', '图库来源或状态目录已变化，请重新加载')
        db.execute('''INSERT INTO media_index(snapshot_id,scope,relative,version,size,mtime,kind)
                      SELECT ?,scope,relative,version,size,mtime,kind FROM snapshot_stage''', (snapshot_id,))
        now = time.time_ns()
        db.execute('''INSERT INTO gallery_snapshots
                      (snapshot_id, scope, signature, tree_signature, revision, created_ns, expires_ns)
                      VALUES(?,?,?,?,?,?,?)''',
                   (snapshot_id, scope, signature, tree_signature, revision, now, now + _SNAPSHOT_TTL_NS))
    return snapshot_id


def _check_snapshot(db, home, snapshot_id, scope):
    _check(isinstance(snapshot_id, str) and _ID.fullmatch(snapshot_id), 'bad_param', '无效图库快照')
    row = db.execute('SELECT * FROM gallery_snapshots WHERE snapshot_id=?',
                     (snapshot_id,)).fetchone()
    _check(row, 'stale', '图库快照已失效，请重新加载')
    _check(row['expires_ns'] > time.time_ns(), 'stale', '图库快照已过期，请重新加载')
    _check(row['revision'] == _revision(db), 'stale', '图库已变化，请重新加载')
    _check(not scope or row['scope'] == scope, 'stale', '图库快照来源已变化，请重新加载')
    _check(_snapshot_signature(db, home, row['scope']) == row['signature'],
           'stale', '图库来源或状态目录已变化，请重新加载')
    return row['revision']


@contextmanager
def snapshot_index(snapshot_id, scope):
    # Shelf reads join the cache with this catalog. Check the same revision and
    # source identities on both sides of the read, including an empty result.
    with _store() as (db, home):
        _check_snapshot(db, home, snapshot_id, scope)
        yield home / 'folders.sqlite3'
        _check_snapshot(db, home, snapshot_id, scope)


def _snapshot_page(db, home, snapshot_id, offset, limit, scope, kind='', relative=''):
    revision = _check_snapshot(db, home, snapshot_id, scope)
    clauses = ['snapshot_id=?']
    args = [snapshot_id]
    if kind:
        _check(kind in ('image', 'video'), 'bad_param', '无效媒体类型')
        clauses.append('kind=?')
        args.append(kind)
    if relative:
        clauses.append('relative=?')
        args.append(relative)
    where = ' AND '.join(clauses)
    query = ('SELECT * FROM media_index WHERE ' + where +
             ' ORDER BY mtime DESC,scope,relative LIMIT ? OFFSET ?')
    rows = [_snapshot_row(r) for r in db.execute(query, (*args, limit, offset))]
    count = db.execute('SELECT COUNT(*) FROM media_index WHERE ' + where, args).fetchone()[0]
    return rows, count, revision


def snapshot(scope: str = '') -> str:
    """Build and publish one complete, bounded-lifetime disk snapshot."""
    with _store() as (db, home):
        return _build_snapshot(db, home, scope)


def latest_snapshot(scope: str = '') -> str | None:
    """Return the newest still-valid snapshot without rescanning media."""
    _check(isinstance(scope, str), 'bad_param', '无效来源')
    with _store() as (db, home):
        now = time.time_ns()
        _drop_expired(db, now)
        row = db.execute('''SELECT snapshot_id,signature,tree_signature,revision
                            FROM gallery_snapshots
                            WHERE scope=? AND expires_ns>? ORDER BY created_ns DESC LIMIT 1''',
                         (scope, now)).fetchone()
        if row is not None:
            if (row['revision'] == _revision(db) and
                    row['signature'] == _snapshot_signature(db, home, scope) and
                    row['tree_signature'] and
                    row['tree_signature'] == _snapshot_tree_signature(db, home, scope)):
                return row['snapshot_id']
        return None


def iter_page(snapshot_id: str, offset: int = 0, limit: int = 48, scope: str = '',
              kind: str = '', relative: str = ''):
    _check(isinstance(snapshot_id, str) and _ID.fullmatch(snapshot_id), 'bad_param', '无效图库快照')
    _check(isinstance(offset, int) and 0 <= offset <= 1000000, 'bad_param', '无效分页位置')
    _check(isinstance(limit, int) and 1 <= limit <= 200, 'bad_param', '无效分页大小')
    _check(isinstance(kind, str) and isinstance(relative, str), 'bad_param', '无效筛选')
    if relative:
        relative = _relative(relative)
    with _store() as (db, home):
        return _snapshot_page(db, home, snapshot_id, offset, limit, scope, kind, relative)[:2]


def rows(scope: str = '') -> list[dict]:
    _check(isinstance(scope, str), 'bad_param', '无效来源')
    result = []
    with _store() as (db, home):
        catalog = _catalog(db)
        for src in ([_lookup(catalog, scope)] if scope else catalog):
            try:
                checked = _validate(src, catalog, home)
                items = list(_scan(checked))
                _check(_directory(src.root) == checked.identity, 'source_stale', '扫描期间目录已变化')
            except (OSError, CliError):
                if scope:
                    raise
                continue
            result.extend(items)
    return sorted(result, key=lambda r: (-r['mtime'], r['scope'], r['relative']))


def _target(db, home, scope, relative, version):
    _check(isinstance(version, str) and version, 'bad_param', '缺少文件代次')
    catalog = _catalog(db)
    src = _validate(_lookup(catalog, scope), catalog, home)
    path = src.root / _relative(relative)
    return src, path, _file(path, version)


def metadata_path(scope, relative, version):
    if not relative.lower().endswith('.json'):
        return resolve(scope, relative, version)
    # JSON is never eligible for file serving, dragging or recycling.
    _relative(relative + '.png')
    with _store() as (db, home):
        catalog = _catalog(db)
        src = _validate(_lookup(catalog, scope), catalog, home)
        path = src.root / relative
        _file(path, version)
        return path


def resolve(scope: str, relative: str, version: str) -> Path:
    """返回刚校验的路径；跨越打开边界时调用方仍须比较 version_for(fstat)。"""
    with _store() as (db, home):
        return _target(db, home, scope, relative, version)[1]


def _digest(path, version):
    _file(path, version)
    sha = hashlib.sha256()
    with path.open('rb') as f:
        _check(version_for(os.fstat(f.fileno())) == version, 'version_conflict', '打开时文件已变化')
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            sha.update(chunk)
        st = os.fstat(f.fileno())
        _check(_regular(st) and version_for(st) == version, 'version_conflict', '读取时文件已变化')
    return sha.hexdigest()


def _hide(directory):
    # 点前缀在 Windows 不会自动隐藏；只设置本实例新建的目录。
    if os.name == 'nt':
        import ctypes
        attrs = _walk(directory).st_file_attributes | stat.FILE_ATTRIBUTE_HIDDEN
        _check(ctypes.windll.kernel32.SetFileAttributesW(str(directory), attrs),
               'storage_error', '无法隐藏来源回收目录')


def _bin_path(home, root, location, identity):
    # 只按白名单策略推导固定相对位置，绝不拿清单中的任意路径作移动目标。
    _check(location in ('state', 'source'), 'storage_error', '未知回收位置')
    folder = home / 'trash' if location == 'state' else root / _PRIVATE
    actual = _directory(folder)
    _check((location == 'state' and identity is None) or identity == actual,
           'source_stale', '回收目录身份已变化')
    if location == 'source' and os.name == 'nt':
        _check(_walk(folder).st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN,
               'storage_error', '来源回收目录已不再隐藏')
    return folder


def _reserve_bin(db, home, src, st):
    # 持清单写锁建目录。附加来源注销、再次登记或清空回收项不解除目录绑定。
    if st.st_dev == _walk(home).st_dev:
        folder = home / 'trash'
        if _walk(folder, missing=True) is None:
            folder.mkdir(mode=0o700)
        location, identity = 'state', _directory(folder)
    else:
        location = 'source'
        folder = src.root / _PRIVATE
        key = _extra_scope(src.root, src.identity)
        known = db.execute('SELECT identity FROM source_bins WHERE source_key=?', (key,)).fetchone()
        if known is None:
            _check(_walk(folder, missing=True) is None, 'restore_conflict', '来源已有未登记的同名目录或文件')
            folder.mkdir(mode=0o700)
            identity = _directory(folder)
            _hide(folder)
            db.execute('INSERT INTO source_bins VALUES(?,?)', (key, identity))
        else:
            identity = known['identity']
    _same_volume(st, _bin_path(home, src.root, location, identity))
    return location, identity


def _blob(home, r):
    trash_id = r['trash_id']
    _check(isinstance(trash_id, str) and _ID.fullmatch(trash_id), 'bad_param', '无效回收编号')
    folder = _bin_path(home, Path(r['root']), r['location'], r['bin_identity'])
    return folder / (trash_id + '.gallery-trash')


def _same_volume(st, directory):
    _check(st.st_dev == _walk(directory).st_dev, 'cross_device', '仅支持同盘回收和恢复')


def _move_no_replace(source, dest, version):
    _check(_walk(dest, missing=True) is None, 'restore_conflict', '已有同名对象，未覆盖')
    _same_volume(_file(source, version), dest.parent)
    if os.name == 'nt':
        # Windows os.rename 不设 MOVEFILE_REPLACE_EXISTING，冲突由文件系统裁定。
        os.rename(source, dest)
    elif sys.platform.startswith('linux'):
        # POSIX rename 会替换已有目标；不支持原子 NOREPLACE 时直接拒绝。
        import ctypes
        rename = getattr(ctypes.CDLL(None, use_errno=True), 'renameat2', None)
        _check(rename is not None, 'unsupported', '当前平台不支持无覆盖移动')
        if rename(-100, os.fsencode(source), -100, os.fsencode(dest), 1):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
    else:
        raise CliError('unsupported', '当前平台不支持无覆盖移动')
    return _file(dest, version)


def _view(r):
    return dict(_row(r['scope'], r['relative'], r['version'], r['size'], r['mtime']),
                trash_id=r['trash_id'])


def _original(db, home, r):
    catalog = _catalog(db)
    src = next((s for s in catalog if s.scope == r['scope']), None)
    if src is None and not r['is_default']:
        # 仅注销的附加来源可通过清单恢复，不因此重新开放浏览。
        src = _Source(r['scope'], Path(r['root']), r['identity'])
    _check(src and src.default == bool(r['is_default']) and src.root == Path(r['root']),
           'source_stale', '请切回原输出目录后恢复')
    checked = _validate(src, catalog, home)
    _check(checked.identity == r['identity'], 'source_stale', '原目录已更换')
    return checked.root / _relative(r['relative'])


def _reconcile(db, home):
    # 只检查未完成意图；普通查询不重算整个回收站的哈希。
    changed = False
    for r in db.execute("SELECT * FROM trash WHERE phase!='active'").fetchall():
        try:
            if r['location'] == 'source':
                _original(db, home, r)  # 在访问来源内的实体前先验证原根目录。
            blob = _blob(home, r)
            if _walk(blob, missing=True) is not None:
                path, sql = blob, "UPDATE trash SET phase='active' WHERE trash_id=?"
            else:
                path, sql = _original(db, home, r), 'DELETE FROM trash WHERE trash_id=?'
            if _digest(path, r['version']) == r['sha256']:
                db.execute(sql, (r['trash_id'],))
                changed = True
        except (CliError, OSError):
            continue
    if changed:
        _bump_revision(db)


def _intent(db, trash_id, phase):
    # 预记独立提交后，另一进程可能已完成对账；持锁再认领，禁止无清单移动。
    db.execute('BEGIN IMMEDIATE')
    record = db.execute('SELECT * FROM trash WHERE trash_id=? AND phase=?', (trash_id, phase)).fetchone()
    _check(record, 'version_conflict', '回收项状态已变化，请重试')
    return record


def recycle(scope: str, relative: str, version: str) -> dict:
    with _MOVE_LOCKS[hash(str(version)) % len(_MOVE_LOCKS)], _store() as (db, home):
        src, path, st = _target(db, home, scope, relative, version)
        trash_id = uuid.uuid4().hex
        digest = _digest(path, version)
        with _LOCK, db:
            # 计算大文件哈希期间不占清单写锁。竞争失败者在预记前退出。
            db.execute('BEGIN IMMEDIATE')
            _check(_home() == home and src == _target(db, home, scope, relative, version)[0],
                   'source_stale', '来源或状态目录已变化')
            _check(not db.execute("""SELECT 1 FROM trash WHERE phase='pending' AND scope=?
                      AND relative=? AND version=?""", (scope, relative, version)).fetchone(),
                   'version_conflict', '此代文件正在回收')
            location, bin_id = _reserve_bin(db, home, src, st)
            db.execute("""INSERT INTO trash(trash_id,scope,root,identity,is_default,relative,
                          version,size,mtime,sha256,created_ns,phase,location,bin_identity)
                          VALUES(?,?,?,?,?,?,?,?,?,?,?,'pending',?,?)""",
                       (trash_id, scope, str(src.root), src.identity, src.default, relative,
                        version, st.st_size, int(st.st_mtime), digest, time.time_ns(), location, bin_id))
            db.commit()  # 移动前持久化；失败后可按文件身份和哈希对账。
            intent = _intent(db, trash_id, 'pending')
            _check(_home() == home and src == _target(db, home, scope, relative, version)[0],
                   'source_stale', '来源或状态目录已变化')
            _move_no_replace(path, _blob(home, intent), version)
            db.execute("UPDATE trash SET phase='active' WHERE trash_id=?", (trash_id,))
            _bump_revision(db)
        return dict(_row(scope, relative, version, st.st_size, st.st_mtime), trash_id=trash_id)


def trash(scope: str = '') -> list[dict]:
    _check(isinstance(scope, str), 'bad_param', '无效来源')
    with _store() as (db, _):
        return [_view(r) for r in db.execute("""SELECT * FROM trash WHERE phase='active'
                 AND (?='' OR scope=?) ORDER BY created_ns DESC,trash_id""", (scope, scope))]


def _parents(root, relative):
    parent = root
    for part in Path(relative).parts[:-1]:
        parent /= part
        if _walk(parent, missing=True) is None:
            parent.mkdir()
        _directory(parent)


def restore(trash_id: str, scope: str, relative: str, version: str) -> dict:
    with _MOVE_LOCKS[hash(str(version)) % len(_MOVE_LOCKS)], _store() as (db, home):
        _check(isinstance(trash_id, str) and _ID.fullmatch(trash_id), 'bad_param', '无效回收编号')
        r = db.execute("SELECT * FROM trash WHERE trash_id=? AND phase='active'", (trash_id,)).fetchone()
        _check(r, 'trash_not_found', '回收项不存在或已恢复')
        _check((scope, _relative(relative), version) == (r['scope'], r['relative'], r['version']),
               'version_conflict', '回收项来源、相对路径或代次不匹配')
        dest = _original(db, home, r)
        _check(_digest(_blob(home, r), version) == r['sha256'], 'trash_corrupt', '回收对象校验失败')
        with _LOCK, db:
            changed = db.execute("UPDATE trash SET phase='restoring' WHERE trash_id=? AND phase='active'",
                                 (trash_id,)).rowcount
            _check(changed == 1, 'version_conflict', '回收项已被其他操作处理')
            intent = _intent(db, trash_id, 'restoring')
            _check(_home() == home and _original(db, home, r) == dest, 'source_stale', '来源或状态目录已变化')
            _parents(Path(r['root']), relative)
            st = _move_no_replace(_blob(home, intent), dest, version)
            db.execute('DELETE FROM trash WHERE trash_id=?', (trash_id,))
            _bump_revision(db)
        return _row(scope, relative, version_for(st), st.st_size, st.st_mtime)
