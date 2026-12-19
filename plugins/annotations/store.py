"""An independent, sparse annotation index. Never open a source library."""
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from agentbridge import sqlite_util
from agentbridge.output import CliError

TYPES = {'gallery', 'vault', 'upload', 'asset', 'intake-style', 'prompt', 'style', 'extractor', 'preset', 'qqcollect'}
NATIVE = {'gallery', 'extractor'}
COLORS = {'', 'red', 'orange', 'green', 'blue', 'purple'}


def require(condition, message='请检查标记参数。'):
    if not condition:
        raise CliError('bad_param', message)


def string(value, limit):
    require(isinstance(value, str) and len(value) <= limit and '\0' not in value,
            '文字过长或格式不正确。')
    value.encode('utf-8')
    return value


def identity(data):
    require(isinstance(data, dict) and data.get('type') in TYPES, '不支持此来源。')
    key = string(data.get('id'), 2048)
    try:
        parts = json.loads(key)
    except (ValueError, RecursionError):
        parts = None
    require(isinstance(parts, list) and len(parts) == (1 if data['type'] == 'style' else 2)
            and all(isinstance(x, str) and '\0' not in x for x in parts) and parts[-1].strip()
            and (data['type'] == 'preset' or parts[0].strip())
            and json.dumps(parts, ensure_ascii=False, separators=(',', ':')) == key,
            '项目标识不完整，请刷新来源。')
    return data['type'], key


def number(value, low, high):
    require(type(value) is int and low <= value <= high, '分页参数不正确。')
    return value


def unpack(row):
    item = dict(row)
    item['tags'] = json.loads(item['tags'])
    item['favorite'] = None if item['type'] in NATIVE else bool(item['favorite'])
    return item


class Store:
    def __init__(self, directory):
        self.path = Path(directory) / 'annotations.sqlite3'

    @staticmethod
    def _schema(db):
        db.execute('''CREATE TABLE IF NOT EXISTS notes (
            type TEXT NOT NULL, id TEXT NOT NULL, favorite INTEGER NOT NULL,
            color TEXT NOT NULL, tags TEXT NOT NULL, note TEXT NOT NULL,
            translation TEXT NOT NULL, digest TEXT NOT NULL, target TEXT NOT NULL,
            updated INTEGER NOT NULL, PRIMARY KEY(type,id))''')
        db.execute('CREATE INDEX IF NOT EXISTS recent ON notes(updated DESC,type,id)')
        db.execute('''CREATE TABLE IF NOT EXISTS preferences (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), base_url TEXT, model TEXT, target TEXT)''')
        db.execute('''CREATE TABLE IF NOT EXISTS credential (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision TEXT, protected BLOB, needs_key INTEGER NOT NULL DEFAULT 0)''')
        if not any(row[1] == 'needs_key' for row in db.execute('PRAGMA table_info(credential)')):
            db.execute('ALTER TABLE credential ADD COLUMN needs_key INTEGER NOT NULL DEFAULT 0')

    @contextmanager
    def connection(self, write=False):
        db = sqlite_util.connect(self.path, timeout=5.0)
        db.row_factory = sqlite3.Row
        try:
            sqlite_util.ensure_schema(db, self.path, 'annotations.v1', self._schema)
            if write:
                with sqlite_util.immediate_tx(db):
                    yield db
            else:
                with sqlite_util.read_tx(db):
                    yield db
        finally:
            db.close()

    def settings(self, values=None):
        with self.connection(values is not None) as db:
            if values is not None:
                db.execute('INSERT OR REPLACE INTO preferences VALUES (1,:base_url,:model,:target)', values)
                db.execute('INSERT OR REPLACE INTO credential VALUES (1,:revision,:protected,:needs_key)', values)
            row = db.execute('SELECT base_url,model,target FROM preferences').fetchone()
            secret = db.execute('SELECT * FROM credential').fetchone()
            prefs = dict(row) if row else {'base_url': '', 'model': '', 'target': '简体中文'}
            return dict(prefs, **(dict(secret) if secret else {'revision': '', 'protected': None}))

    def query(self, data):
        require(isinstance(data, dict))
        if 'keys' in data:
            keys = data['keys']
            require(isinstance(keys, list) and len(keys) <= 100)
            pairs = list(dict.fromkeys(map(identity, keys)))
            with self.connection() as db:
                items = [unpack(row) for pair in pairs if (row := db.execute(
                    'SELECT * FROM notes WHERE type=? AND id=?', pair).fetchone())]
            return {'items': items, 'total': len(items)}
        limit = number(data.get('limit', 24), 1, 100)
        offset = number(data.get('offset', 0), 0, 10**8)
        clauses, args = ['1'], []
        for field, choices in [('type', TYPES), ('color', COLORS)]:
            if data.get(field):
                require(data[field] in choices)
                clauses.append(field + '=?')
                args.append(data[field])
        if data.get('favorite'):
            clauses.append('favorite=1')
        if data.get('marked'):
            clauses.append("(color<>'' OR tags<>'[]' OR note<>'')")
        if data.get('translated'):
            clauses.append("translation<>''")
        if data.get('tag'):
            clauses.append('EXISTS (SELECT 1 FROM json_each(tags) WHERE value=?)')
            args.append(string(data['tag'], 40))
        if data.get('q'):
            clauses.append("instr(lower(id||char(10)||tags||char(10)||note),lower(?))>0")
            args.append(string(data['q'], 128))
        where = ' FROM notes WHERE ' + ' AND '.join(clauses)
        with self.connection() as db:
            total = db.execute('SELECT count(*)' + where, args).fetchone()[0]
            rows = db.execute('SELECT *' + where + ' ORDER BY updated DESC,type,id LIMIT ? OFFSET ?',
                              args + [limit, offset])
            return {'items': list(map(unpack, rows)), 'total': total, 'offset': offset}

    def update(self, data, *, translated=None):
        kind, key = identity(data)
        require(set(data) <= {'type', 'id', 'favorite', 'color', 'tags', 'note', 'clear_translation'})
        require('favorite' not in data or kind not in NATIVE, '请通过原收藏入口操作。')
        with self.connection(True) as db:
            row = db.execute('SELECT * FROM notes WHERE type=? AND id=?', (kind, key)).fetchone()
            old = unpack(row) if row else {}
            favorite = data.get('favorite', old.get('favorite', False)) if kind not in NATIVE else False
            color = data.get('color', old.get('color', ''))
            note = string(data.get('note', old.get('note', '')), 2000).strip()
            tags = data.get('tags', old.get('tags', []))
            require(type(favorite) is bool and color in COLORS and isinstance(tags, list) and len(tags) <= 16
                    and type(data.get('clear_translation', False)) is bool)
            tags = list(dict.fromkeys(string(v, 40).strip() for v in tags if v != ''))
            require(all(tags), '标签不能为空。')
            translation, digest, target = translated or tuple(old.get(k, '') for k in ('translation', 'digest', 'target'))
            if data.get('clear_translation'):
                translation = digest = target = ''
            item = dict(type=kind, id=key, favorite=favorite, color=color, tags=json.dumps(tags, ensure_ascii=False),
                        note=note, translation=translation, digest=digest, target=target, updated=time.time_ns() // 1000)
            if favorite or color or note or tags or translation:
                db.execute('''INSERT OR REPLACE INTO notes VALUES
                    (:type,:id,:favorite,:color,:tags,:note,:translation,:digest,:target,:updated)''', item)
            else:
                db.execute('DELETE FROM notes WHERE type=? AND id=?', (kind, key))
            return unpack(item)
