"""独立资源索引。调用方指定新库、对象根和已获准读取的图片，不查找旧库或配置。

原图以完整 SHA-256 标识；无原图时按审核内容和可选预览去重。不同角色可以共用同一份文件。
重复导入补全关联，不覆盖已有提示词、画风和独立预览，也不自动恢复已删除项。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
import unicodedata
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from . import metadata
from .errors import CliError

_APP_ID = int.from_bytes(b'ABAS', 'big')
_VERSION = 1
_MIME = {'png': 'image/png', 'jpg': 'image/jpeg', 'webp': 'image/webp'}
_SCHEMA = (
    """CREATE TABLE assets (
        id INTEGER PRIMARY KEY, kind TEXT NOT NULL DEFAULT 'image',
        canonical_role TEXT NOT NULL DEFAULT 'original' CHECK(canonical_role='original'),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, deleted_at TEXT)""",
    # 文件属性只存一次；相同的预览也能在多个资源间共享。
    """CREATE TABLE dedupe (
        sha256 TEXT PRIMARY KEY NOT NULL CHECK(length(sha256)=64),
        size INTEGER NOT NULL CHECK(size>0), storage_key TEXT NOT NULL UNIQUE,
        mime TEXT NOT NULL, width INTEGER NOT NULL CHECK(width>0),
        height INTEGER NOT NULL CHECK(height>0))""",
    """CREATE TABLE variants (
        asset_id INTEGER NOT NULL REFERENCES assets(id),
        role TEXT NOT NULL CHECK(role IN ('original','preview','derived')),
        sha256 TEXT NOT NULL REFERENCES dedupe(sha256),
        PRIMARY KEY(asset_id,role,sha256))""",
    "CREATE UNIQUE INDEX one_role ON variants(asset_id,role) WHERE role!='derived'",
    "CREATE UNIQUE INDEX one_original ON variants(sha256) WHERE role='original'",
    'CREATE INDEX by_digest ON variants(sha256)',
    'CREATE TABLE collections (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE)',
    """CREATE TABLE collection_assets (
        collection_id INTEGER NOT NULL REFERENCES collections(id),
        asset_id INTEGER NOT NULL REFERENCES assets(id), PRIMARY KEY(collection_id,asset_id))""",
    'CREATE INDEX by_asset ON collection_assets(asset_id)',
    'CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE)',
    """CREATE TABLE asset_tags (
        asset_id INTEGER NOT NULL REFERENCES assets(id), tag_id INTEGER NOT NULL REFERENCES tags(id),
        PRIMARY KEY(asset_id,tag_id))""",
    'CREATE INDEX by_tag ON asset_tags(tag_id)',
    """CREATE TABLE prompts (
        asset_id INTEGER PRIMARY KEY REFERENCES assets(id), positive TEXT NOT NULL,
        negative TEXT NOT NULL, extra TEXT NOT NULL)""",
    """CREATE TABLE styles (
        asset_id INTEGER PRIMARY KEY REFERENCES assets(id), slug TEXT NOT NULL, model TEXT NOT NULL,
        positive TEXT NOT NULL, negative TEXT NOT NULL, extra TEXT NOT NULL)""",
    """CREATE TABLE node_deliveries (
        id INTEGER PRIMARY KEY, asset_id INTEGER NOT NULL REFERENCES assets(id),
        target TEXT NOT NULL, request_id TEXT NOT NULL, status TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(asset_id,target,request_id))""",
)


def _names(values, *, tags=False):
    if isinstance(values, (str, bytes)):
        raise CliError('bad_param', '集合和标签需要名称列表。')
    for value in values:
        if not isinstance(value, str) or not value.strip():
            raise CliError('bad_param', '名称不能为空。')
        name = unicodedata.normalize('NFC', value.strip())
        yield name.casefold() if tags else name


def _fields(data, keys):
    if not isinstance(data, dict):
        raise CliError('bad_param', '提示词和画风必须是对象。')
    extra = data.copy()
    fields = [extra.pop(key, '') for key in keys]
    if not all(isinstance(v, str) for v in fields):
        raise CliError('bad_param', '提示词、画风名和模型名必须是文本。')
    return (*fields, json.dumps(extra, ensure_ascii=False, allow_nan=False))


@dataclass(frozen=True)
class _Object:
    temp: Path
    sha256: str
    size: int
    ext: str
    width: int
    height: int

    @property
    def key(self):
        return f'{self.sha256[:2]}/{self.sha256}.{self.ext}'


def _stage(source: Path | bytes, temp: Path) -> _Object:
    """散列、格式和尺寸均以本次暂存的同一份字节为准，不信扩展名。"""
    digest = hashlib.sha256()
    stream = io.BytesIO(source) if isinstance(source, bytes) else Path(source).open('rb')
    with stream as src, temp.open('xb') as dst:
        for block in iter(lambda: src.read(1 << 20), b''):
            digest.update(block)
            dst.write(block)
        size = dst.tell()
        dst.flush()
        os.fsync(dst.fileno())
    with temp.open('rb') as stream:
        header = stream.read(1 << 20)
        ext = metadata.sniff_ext(header)
        width, height = metadata._image_size(header)
        if size >= 12:
            stream.seek(-12, os.SEEK_END)
        end = stream.read(12)
    complete = ((ext == 'png' and end == b'\0\0\0\0IEND\xaeB`\x82') or
                (ext == 'jpg' and end.endswith(b'\xff\xd9')) or
                (ext == 'webp' and int.from_bytes(header[4:8], 'little') + 8 == size))
    if not complete or not width or not height:
        raise CliError('invalid_image', '图片格式、尺寸或文件结尾无效。')
    return _Object(temp, digest.hexdigest(), size, ext, width, height)


def _verify(path: Path, obj: _Object):
    digest = hashlib.sha256()
    if path.is_file() and path.stat().st_size == obj.size:
        with path.open('rb') as src:
            for block in iter(lambda: src.read(1 << 20), b''):
                digest.update(block)
        if digest.hexdigest() == obj.sha256:
            return
    raise CliError('asset_conflict', '已存在的对象与完整文件散列不符。')


def _describe(item, original, preview):
    # 旧表的 CHECK 只允许 original。读模型以实际变体为准，不改旧表和历史记录。
    item['has_original'] = original is not None
    item['preview_ready'] = preview is not None and preview != original
    item['canonical_role'] = 'original' if original else ('preview' if preview else None)
    return item


def _record(db, asset_id, role):
    row = db.execute(f'SELECT * FROM {role}s WHERE asset_id=?', (asset_id,)).fetchone()
    if not row:
        return None
    fields = dict(row)
    del fields['asset_id']
    return {**json.loads(fields.pop('extra')), **fields}


def _object_root(directory: Path) -> Path:
    path = Path(directory).resolve()
    # 分片目录、摘要及扩展名最多再占 73 个 UTF-16 单元。
    if (os.name == 'nt' and re.fullmatch(r'[A-Za-z]:', path.drive)
            and len(str(path).encode('utf-16-le', 'surrogatepass')) // 2 + 73 >= 260):
        return Path('\\\\?\\' + str(path))
    return path


class AssetIndex:
    """每次操作独立连接；同一索引的并发导入由 SQLite 写事务串行提交。"""

    def __init__(self, database: Path, object_root: Path, *, preview_root=None):
        if not str(database or '').strip() or not str(object_root or '').strip():
            raise CliError('bad_param', '必须指定索引和对象根。')
        self.database = Path(database).resolve()
        self.root = _object_root(object_root)
        self.preview_root = _object_root(preview_root) if preview_root else self.root
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self._transaction(write=True) as db:
            app = db.execute('PRAGMA application_id').fetchone()[0]
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if not app and not version and not db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone():
                for sql in _SCHEMA:
                    db.execute(sql)
                db.execute(f'PRAGMA application_id={_APP_ID}')
                db.execute(f'PRAGMA user_version={_VERSION}')
            elif (app, version) != (_APP_ID, _VERSION):
                raise CliError('wrong_index', '不是受支持的资源索引，未执行迁移。')
            self.root.mkdir(parents=True, exist_ok=True)
            self.preview_root.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _transaction(self, *, write=False, created=None):
        with closing(sqlite3.connect(self.database, timeout=15, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            try:
                yield db
                db.commit()
            except BaseException:
                # 仅在仍持有写锁时撤销本轮发布。若 SQLite 已自动回滚，保留可复用对象，
                # 避免误删其他导入刚复用的文件；暂存目录由外层上下文负责清理。
                if db.in_transaction:
                    try:
                        for path in created or ():
                            path.unlink(missing_ok=True)
                    finally:
                        db.rollback()
                raise

    def object_path(self, key):
        base = self.preview_root if key.startswith('preview:') else self.root
        key = key.removeprefix('preview:')
        if not re.fullmatch(r'[a-f0-9]{2}/[a-f0-9]{64}\.(png|webp|jpg)', key):
            raise CliError('asset_conflict', '存储键无效。')
        path = base / key
        if path.resolve() != path:
            raise CliError('asset_conflict', '对象路径不能经过链接。')
        return path

    def _publish(self, db, obj, created, is_preview):
        row = db.execute('SELECT size,storage_key FROM dedupe WHERE sha256=?', (obj.sha256,)).fetchone()
        key = row['storage_key'] if row else ('preview:' if is_preview and self.preview_root != self.root else '') + obj.key
        dest = self.object_path(key)
        if dest.parent.resolve() != dest.parent or dest.is_symlink():
            raise CliError('asset_conflict', '对象路径不能经过链接。')
        dest.parent.mkdir(exist_ok=True)
        if row and (row['size'] != obj.size or key.removeprefix('preview:') != obj.key):
            raise CliError('asset_conflict', '对象大小或存储键与索引不符。')
        try:
            # 同一文件系统内原子发布，绝不替换同名对象。Windows rename 也支持非 NTFS 盘。
            if dest.exists():
                raise FileExistsError
            with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
                staged = obj.temp
                if dest.parent.parent != self.root:
                    # 预览目录可以是其他卷，先复制到目标卷再发布。
                    import shutil
                    staged = Path(temp) / 'object'
                    shutil.copyfile(obj.temp, staged)
                    _verify(staged, obj)
                if os.name == 'nt':
                    os.rename(staged, dest)
                else:
                    os.link(staged, dest)
        except FileExistsError:
            _verify(dest, obj)
        else:
            if not row:  # 补回已有索引缺失的对象，不属于本轮新建记录。
                created.append(dest)
        if not row:
            db.execute('INSERT INTO dedupe VALUES(?,?,?,?,?,?)',
                       (obj.sha256, obj.size, key, _MIME[obj.ext], obj.width, obj.height))

    def import_text(self, *, prompt=None, style=None, preview: bytes | None = None,
                    collections=(), tags=()) -> dict:
        """无原图的审核结果。集合、标签不参与身份，相同提交可增补关联。"""
        if prompt is None and style is None:
            raise CliError('bad_param', '请选择提示词或画风。')
        if preview is not None and not isinstance(preview, bytes):
            raise CliError('invalid_image', '预览必须是已检查的图片字节。')
        staging = (tempfile.TemporaryDirectory(dir=self.preview_root, prefix='.import-')
                   if preview is not None else nullcontext())
        with staging as folder:
            thumb = _stage(preview, Path(folder) / 'preview') if folder else None
            if thumb and (thumb.ext != 'webp' or max(thumb.width, thumb.height) > 160):
                raise CliError('invalid_image', '仅支持最长边 160px 的 WebP 预览。')
            identity = json.dumps([prompt, style, thumb.sha256 if thumb else None],
                                  sort_keys=True, ensure_ascii=False, allow_nan=False)
            digest = hashlib.sha256(identity.encode('utf-8')).hexdigest()
            created = []
            with self._transaction(write=True, created=created) as db:
                db.execute("""CREATE TABLE IF NOT EXISTS text_dedupe (
                    sha256 TEXT PRIMARY KEY NOT NULL, asset_id INTEGER NOT NULL UNIQUE REFERENCES assets(id))""")
                row = db.execute('SELECT a.id,a.deleted_at FROM text_dedupe t JOIN assets a ON a.id=t.asset_id '
                                 'WHERE t.sha256=?', (digest,)).fetchone()
                if row and row['deleted_at'] is not None:
                    raise CliError('asset_deleted', '该资源已在回收站，请先恢复。', data={'id': row['id']})
                if row:
                    asset_id = row['id']
                else:
                    asset_id = db.execute("INSERT INTO assets(kind) VALUES('text')").lastrowid
                    db.execute('INSERT INTO text_dedupe VALUES(?,?)', (digest, asset_id))
                self._attach(db, asset_id, collections, tags, prompt, style)
                if thumb:
                    self._publish(db, thumb, created, True)
                    if not row:
                        db.execute("INSERT INTO variants VALUES(?,'preview',?)", (asset_id, thumb.sha256))
        return {'id': asset_id, 'duplicate': row is not None}

    def import_image(self, original: Path | bytes, *, preview: Path | bytes | None = None, derived=(),
                     collections=(), tags=(), prompt=None, style=None, check_edit=None) -> dict:
        """可传已生成的预览；缺省共用原图，之后首次提供独立预览时升级。"""
        with tempfile.TemporaryDirectory(dir=self.root, prefix='.import-') as tmp:
            folder = Path(tmp)
            source = _stage(original, folder / 'original')
            thumb = source if preview is None else _stage(preview, folder / 'preview')
            extras = [_stage(path, folder / str(n)) for n, path in enumerate(derived)]
            created = []
            with self._transaction(write=True, created=created) as db:
                row = db.execute("""SELECT a.id,a.deleted_at,p.sha256 FROM assets a
                    JOIN variants v ON v.asset_id=a.id AND v.role='original'
                    JOIN variants p ON p.asset_id=a.id AND p.role='preview' WHERE v.sha256=?""",
                                 (source.sha256,)).fetchone()
                if row and row['deleted_at'] is not None:
                    raise CliError('asset_deleted', '该资源已在回收站，请先恢复。', data={'id': row['id']})
                asset_id = row['id'] if row else db.execute('INSERT INTO assets DEFAULT VALUES').lastrowid
                # 复核与关联必须同持写锁；旧图片导入不传检查器，仍只补缺。
                if row and check_edit:
                    for role, incoming in (('prompt', prompt), ('style', style)):
                        if incoming is not None:
                            current = _record(db, asset_id, role)
                            if current is not None:
                                check_edit(current, incoming)
                self._attach(db, asset_id, collections, tags, prompt, style)
                objects = {obj.sha256: obj for obj in [source, *extras]}
                if not row or row['sha256'] == source.sha256:
                    objects[thumb.sha256] = thumb
                for obj in objects.values():
                    self._publish(db, obj, created, obj is thumb and thumb.sha256 != source.sha256)
                if not row:
                    db.executemany('INSERT INTO variants VALUES(?,?,?)',
                                   [(asset_id, 'original', source.sha256), (asset_id, 'preview', thumb.sha256)])
                elif row['sha256'] == source.sha256 and thumb.sha256 != source.sha256:
                    db.execute("UPDATE variants SET sha256=? WHERE asset_id=? AND role='preview'",
                               (thumb.sha256, asset_id))
                db.executemany("INSERT INTO variants VALUES(?,'derived',?) ON CONFLICT DO NOTHING",
                               [(asset_id, obj.sha256) for obj in extras])
        return {'id': asset_id, 'sha256': source.sha256, 'duplicate': row is not None}

    @staticmethod
    def _attach(db, asset_id, collections, tags, prompt, style):
        for name in _names(collections):
            db.execute('INSERT INTO collections(name) VALUES(?) ON CONFLICT DO NOTHING', (name,))
            db.execute('INSERT OR IGNORE INTO collection_assets SELECT id,? FROM collections WHERE name=?',
                       (asset_id, name))
        for name in _names(tags, tags=True):
            db.execute('INSERT INTO tags(name) VALUES(?) ON CONFLICT DO NOTHING', (name,))
            db.execute('INSERT OR IGNORE INTO asset_tags SELECT ?,id FROM tags WHERE name=?', (asset_id, name))
        if prompt is not None:
            db.execute('INSERT INTO prompts VALUES(?,?,?,?) ON CONFLICT(asset_id) DO NOTHING',
                       (asset_id, *_fields(prompt, ('positive', 'negative'))))
        if style is not None:
            db.execute('INSERT INTO styles VALUES(?,?,?,?,?,?) ON CONFLICT(asset_id) DO NOTHING',
                       (asset_id, *_fields(style, ('slug', 'model', 'positive', 'negative'))))

    def get(self, asset_id: int, *, include_deleted=False) -> dict | None:
        with self._transaction() as db:
            row = db.execute('SELECT * FROM assets WHERE id=?', (asset_id,)).fetchone()
            if not row or (row['deleted_at'] and not include_deleted):
                return None
            item = dict(row)
            item['variants'] = [dict(r) for r in db.execute('''SELECT v.role,d.* FROM variants v
                JOIN dedupe d USING(sha256) WHERE v.asset_id=? ORDER BY v.role,d.sha256''', (asset_id,))]
            item['collections'] = [r[0] for r in db.execute('''SELECT c.name FROM collections c
                JOIN collection_assets m ON m.collection_id=c.id WHERE m.asset_id=? ORDER BY c.name''', (asset_id,))]
            item['tags'] = [r[0] for r in db.execute('''SELECT t.name FROM tags t
                JOIN asset_tags m ON m.tag_id=t.id WHERE m.asset_id=? ORDER BY t.name''', (asset_id,))]
            for key in ('prompt', 'style'):
                item[key] = _record(db, asset_id, key)
            roles = {v['role']: v['sha256'] for v in item['variants']}
            return _describe(item, roles.get('original'), roles.get('preview'))

    def search(self, q='', *, collection=None, tag=None, include_deleted=False, deleted_only=False, limit=50, offset=0) -> list[dict]:
        """返回摘要，检索文本按字面匹配，不将 % 和 _ 解释为通配符。"""
        clauses = ['a.deleted_at IS NOT NULL' if deleted_only else ('1' if include_deleted else 'a.deleted_at IS NULL')]
        args = []
        if collection is not None:
            clauses.append('''a.id IN (SELECT m.asset_id FROM collection_assets m
                           JOIN collections c ON c.id=m.collection_id WHERE c.name=?)''')
            args.extend(_names([collection]))
        if tag is not None:
            clauses.append('''a.id IN (SELECT m.asset_id FROM asset_tags m
                           JOIN tags t ON t.id=m.tag_id WHERE t.name=?)''')
            args.extend(_names([tag], tags=True))
        if q:
            fields = ('p.positive', 'p.negative', 's.slug', 's.model', 's.positive', 's.negative')
            matches = [f'instr(lower({f}),lower(?))>0' for f in fields]
            # 提示词的底模及纯 LoRA 画风都在 extra 中，只搜值，不匹配 JSON 键名。
            for role in ('p', 's'):
                matches.append(f"""EXISTS (SELECT 1 FROM json_tree({role}.extra)
                    WHERE key IN ('model','name','unet') AND instr(lower(atom),lower(?))>0)""")
            clauses.append('(' + ' OR '.join(matches) + ')')
            args.extend([q] * len(matches))
        args.extend((max(1, min(int(limit), 200)), max(0, int(offset))))
        with self._transaction() as db:
            rows = db.execute(f'''SELECT a.*,o.sha256,v.sha256 AS preview_sha256,
                substr(coalesce(nullif(p.positive,''),nullif(s.positive,''),nullif(p.negative,''),
                    nullif(s.negative,''),json_extract(coalesce(s.extra,p.extra),'$.groups[0].loras[0].name'),''),
                    1,180) AS caption,s.slug,
                p.asset_id IS NOT NULL AS has_prompt,s.asset_id IS NOT NULL AS has_style
                FROM assets a LEFT JOIN variants o ON o.asset_id=a.id AND o.role='original'
                LEFT JOIN variants v ON v.asset_id=a.id AND v.role='preview'
                LEFT JOIN prompts p ON p.asset_id=a.id LEFT JOIN styles s ON s.asset_id=a.id
                WHERE {' AND '.join(clauses)} ORDER BY a.id DESC LIMIT ? OFFSET ?''', args)
            return [_describe(dict(r), r['sha256'], r['preview_sha256']) for r in rows]

    def lookup(self, sha256: str, *, include_deleted=False) -> list[dict]:
        if not re.fullmatch('[a-fA-F0-9]{64}', sha256):
            raise CliError('bad_param', '去重查询需要完整 SHA-256。')
        with self._transaction() as db:
            return [dict(r) for r in db.execute('''SELECT v.asset_id,v.role,a.deleted_at
                FROM variants v JOIN assets a ON a.id=v.asset_id
                WHERE v.sha256=? AND (? OR a.deleted_at IS NULL) ORDER BY v.asset_id,v.role''',
                                               (sha256.lower(), bool(include_deleted)))]

    def candidates(self, kind, collection=None, tag=None):
        table = {'prompt': 'prompts', 'style': 'styles'}[kind]
        sql = f'SELECT a.id FROM assets a JOIN {table} d ON d.asset_id=a.id WHERE a.deleted_at IS NULL'
        args = []
        if collection:
            sql += ' AND a.id IN (SELECT asset_id FROM collection_assets m JOIN collections c ON c.id=m.collection_id WHERE c.name=?)'
            args.extend(_names([collection]))
        if tag:
            sql += ' AND a.id IN (SELECT asset_id FROM asset_tags m JOIN tags t ON t.id=m.tag_id WHERE t.name=?)'
            args.extend(_names([tag], tags=True))
        with self._transaction() as db:
            return [r[0] for r in db.execute(sql + ' ORDER BY a.id', args)]

    def image_variant(self, asset_id, role):
        """只读需要的对象，不为每张缩略图反序列化两份元数据。"""
        with self._transaction() as db:
            row = db.execute("""SELECT d.*, o.sha256 AS original_sha256 FROM assets a
                LEFT JOIN variants o ON o.asset_id=a.id AND o.role='original'
                JOIN variants v ON v.asset_id=a.id AND v.role=?
                JOIN dedupe d ON d.sha256=v.sha256
                WHERE a.id=? AND a.deleted_at IS NULL""", (role, asset_id)).fetchone()
            return dict(row) if row else None

    def replace_tags(self, asset_id, tags):
        names = sorted(set(_names(tags, tags=True)))
        with self._transaction(write=True) as db:
            if not db.execute('SELECT 1 FROM assets WHERE id=? AND deleted_at IS NULL', (asset_id,)).fetchone():
                raise CliError('not_found', '资源不存在或已移入回收站。')
            old = [r[0] for r in db.execute('''SELECT t.name FROM tags t JOIN asset_tags m ON m.tag_id=t.id
                WHERE m.asset_id=? ORDER BY t.name''', (asset_id,))]
            if old != names:
                db.execute('DELETE FROM asset_tags WHERE asset_id=?', (asset_id,))
                self._attach(db, asset_id, (), names, None, None)
                db.executemany('DELETE FROM tags WHERE name=? AND NOT EXISTS '
                               '(SELECT 1 FROM asset_tags WHERE tag_id=tags.id)', [(name,) for name in old])
        return {'id': asset_id, 'changed': old != names, 'tags': names}

    def facets(self):
        with self._transaction() as db:
            return {table: [r[0] for r in db.execute(f'SELECT name FROM {table} ORDER BY name')]
                    for table in ('collections', 'tags')}

    def soft_delete(self, asset_id: int) -> bool:
        with self._transaction(write=True) as db:
            return bool(db.execute('UPDATE assets SET deleted_at=CURRENT_TIMESTAMP WHERE id=? AND deleted_at IS NULL',
                                   (asset_id,)).rowcount)

    def restore(self, asset_id: int) -> bool:
        with self._transaction(write=True) as db:
            return bool(db.execute('UPDATE assets SET deleted_at=NULL WHERE id=? AND deleted_at IS NOT NULL',
                                   (asset_id,)).rowcount)
