"""Local, versioned projects. Private preferences are never part of project history."""
import json
import re
import secrets
import sqlite3
import time
import zlib
from contextlib import contextmanager

from agentbridge.output import CliError


def require(ok, message="请检查工坊参数", code="bad_param"):
    if not ok:
        raise CliError(code, message)


def uid():
    return secrets.token_hex(10)


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def text(value, limit=32000):
    require(isinstance(value, str) and len(value) <= limit and '\0' not in value)
    return value


def ident(value):
    require(isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', value))
    return value


def blank():
    page = dict(id=uid(), title="第 1 页", negative="", boxes=[], panels=[], sections=[
        dict(id=uid(), title=label, text="", locked=False) for label in ("主体", "环境", "镜头与光影")])
    return dict(series=[dict(id=uid(), title="未命名系列", pages=[page], notes="", style="", chats=[])],
                characters=[], skills=[], version=1)


def pages(doc):
    for series in doc['series']:
        for page in series['pages']:
            yield series, page


def find_page(doc, key):
    for series, page in pages(doc):
        if page['id'] == key:
            return series, page
    raise CliError("not_found", "页面不存在")


def validate(doc, old=None):
    require(isinstance(doc, dict) and doc.get('version') == 1)
    seen = set()

    def group(obj, name, maximum, minimum=0):
        rows = obj.get(name)
        require(isinstance(rows, list) and minimum <= len(rows) <= maximum)
        for row in rows:
            require(isinstance(row, dict))
            key = ident(row.get("id"))
            require(key not in seen, "重复的项目编号")
            seen.add(key)
            text(row.get("title"), 256)
        return rows

    for c in group(doc, "characters", 3000):
        for key in ('traits', 'alias', 'ip', 'info', 'lora'):
            text(c.get(key, ''))
        require(isinstance(c.get("clothes"), list))
        if 'image' in c:
            require(isinstance(c['image'],str) and len(c['image']) < 1000000
                    and re.fullmatch(r'data:image/(?:jpeg|png|webp);base64,[A-Za-z0-9+/=]+',c['image']))
        for line in c.get("clothes", []):
            text(line)
    for item in group(doc, "skills", 200):
        text(item.get("text"))
    for series in group(doc, 'series', 300, 1):
        text(series.get('notes', ''))
        text(series.get('style', ''))
        for chat in group(series, 'chats', 60):
            require(isinstance(chat.get('messages'), list))
            for line in chat['messages']:
                require(isinstance(line, dict) and line.get('role') in ('user', 'assistant'))
                text(line.get('content'), 65536)
        for page in group(series, 'pages', 500, 1):
            require(type(page.get('autoSpatial', False)) is bool)
            text(page.get("negative", ""))
            require(isinstance(page.get('pending', []), list) and len(page.get('pending', [])) <= 500)
            for patch in page.get('pending', []):
                require(isinstance(patch, dict) and 'id' not in patch)
                ident(patch.get('section'))
                text(patch.get('title'), 256)
                text(patch.get('original'))
                text(patch.get('text'))
            if 'scene' in page:
                require(isinstance(page['scene'], dict) and isinstance(page['scene'].get('scene'), dict))
            for name in ("width", "height"):
                value = page.get(name, 1024)
                require(type(value) is int and 64 <= value <= 8192)
            for section in group(page, 'sections', 250, 1):
                text(section.get('text'))
                require(type(section.get('locked')) is bool)
                text(section.get('translation', ''))
            for name in ('boxes', 'panels'):
                for b in group(page, name, 250):
                    for dim in ('x', 'y', 'w', 'h'):
                        v = b.get(dim)
                        require(type(v) in (int, float) and 0 <= v <= 1)
                    require(b['w'] > 0 and b['h'] > 0 and b['x']+b['w'] <= 1.00001
                            and b['y']+b['h'] <= 1.00001)
                    text(b.get('text', ''))
                    for key in ('dialogue','character','shot','pose','shape','label'):
                        text(b.get(key, ''))
                    points=b.get('points', [])
                    require(isinstance(points,list) and len(points) <= 128)
                    for point in points:
                        require(isinstance(point,list) and len(point)==2 and all(
                            type(coord) in (int,float) and 0 <= coord <= 1 for coord in point))
    require(len(encode(doc).encode()) <= 8*1024*1024, "工程超过 8 MiB，请导出并清理历史对话")
    if old:
        current = {pg['id']: pg for _, pg in pages(doc)}
        for _, page in pages(old):
            for name in ('sections', 'boxes', 'panels'):
                items = {x['id']: x for x in current.get(page['id'], {}).get(name, [])}
                for item in page.get(name, []):
                    if item.get('locked'):
                        target = items.get(item['id'])
                        require(target and dict(target, locked=True) == item,
                                "有锁定的段落或图层，请先单独解锁并保存", "conflict")


def positive(series, page):
    return '\n'.join(x for x in [series.get('style', '').strip()] +
                     [s['text'].strip() for s in page['sections']] if x)


class Store:
    def __init__(self, base):
        self.base = base
        self.file = base / 'creative.sqlite3'

    @contextmanager
    def db(self):
        self.base.mkdir(exist_ok=True, parents=True)
        con = sqlite3.connect(self.file, timeout=6)
        try:
            with con:
                con.executescript("""
                CREATE TABLE IF NOT EXISTS revisions(
                  id INTEGER PRIMARY KEY, parent INTEGER, stamp INTEGER, title TEXT, data BLOB);
                CREATE TABLE IF NOT EXISTS private(k TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS jobs(
                  id TEXT PRIMARY KEY, page TEXT, stamp INTEGER, data TEXT);
                """)
                con.execute("BEGIN IMMEDIATE")
                if not con.execute("SELECT 1 FROM revisions LIMIT 1").fetchone():
                    self._insert(con, blank(), 0, '初始工程')
                yield con
        finally:
            con.close()

    @staticmethod
    def _insert(con, doc, parent, label):
        data = zlib.compress(encode(doc).encode(), 3)
        row = con.execute('INSERT INTO revisions(parent,stamp,title,data) VALUES(?,?,?,?)',
                          (parent, int(time.time()), label, data))
        con.execute("INSERT OR REPLACE INTO private VALUES('head',?)", (str(row.lastrowid),))
        return row.lastrowid

    @staticmethod
    def get(con, key, default=None):
        row = con.execute("SELECT value FROM private WHERE k=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    @staticmethod
    def put(con, key, value):
        con.execute("INSERT OR REPLACE INTO private VALUES(?,?)", (key, encode(value)))

    def read(self, con, rev=None):
        key = self.get(con, 'head') if rev is None else rev
        require(type(key) is int)
        row = con.execute("SELECT data FROM revisions WHERE id=?", (key,)).fetchone()
        require(row, "找不到指定版本", "not_found")
        decoder = zlib.decompressobj()
        raw = decoder.decompress(row[0], 8*1024*1024+1)
        require(decoder.eof and len(raw) <= 8*1024*1024, '版本内容损坏')
        return key, json.loads(raw)

    def state(self, _=None):
        with self.db() as con:
            rev, doc = self.read(con)
            return dict(rev=rev, doc=doc, suggestions=self.get(con, 'inbox', []))

    def history(self, payload):
        with self.db() as con:
            return dict(items=[dict(id=i, parent=p, stamp=t, title=s) for i,p,t,s in
                        con.execute('SELECT id,parent,stamp,title FROM revisions ORDER BY id DESC LIMIT 500')])

    def save(self, p):
        with self.db() as con:
            rev, old = self.read(con)
            require(p.get('rev') == rev, '工程已由其他窗口更新，请先导出当前副本', 'conflict')
            if 'restore' in p:
                target, doc = self.read(con, p['restore'])
                self.put(con, 'head', target)
                return dict(rev=target, doc=doc)
            doc = p.get('doc')
            validate(doc, old)
            if old != doc:
                rev = self._insert(con, doc, rev, text(p.get('label', '编辑'), 128))
            return dict(rev=rev)

    def catalog(self, p):
        with self.db() as con:
            rev, doc = self.read(con)
            rows = [dict(id=pg['id'], title=pg['title'], category=s['title']) for s,pg in pages(doc)]
            offset = p.get('offset', 0)
            return dict(version=rev, count=len(rows), items=rows[offset:offset+p.get('limit', 30)])

    def page(self, p):
        with self.db() as con:
            rev, doc = self.read(con)
            s, pg = find_page(doc, ident(p['id']))
            return dict(version=rev, id=pg['id'], title=pg['title'], positive=positive(s, pg),
                        negative=pg.get('negative', ''), items=[dict(id=x['id'], title=x['title'],
                        text=x['text'], enabled=not x['locked']) for x in pg['sections']])

    def suggest(self, p):
        with self.db() as con:
            rev, doc = self.read(con)
            _, pg = find_page(doc, ident(p.get('id')))
            target = next((x for x in pg['sections'] if x['id'] == p.get('section')), None)
            require(target and not target['locked'], "该段已锁定或不存在", 'conflict')
            require(target['text'] == p.get('original'), "原文已修改", 'conflict')
            items = self.get(con, 'inbox', [])
            require(len(items) < 60, "待审建议过多，请先处理")
            row = dict(id=uid(), page=pg['id'], section=target['id'], original=target['text'],
                       text=text(p.get('text')), title=target['title'])
            self.put(con, 'inbox', items+[row])
            return dict(id=row['id'], version=rev, status='pending')

    def dismiss(self, p):
        with self.db() as con:
            items = [x for x in self.get(con, 'inbox', []) if x['id'] != p.get('id')]
            self.put(con, 'inbox', items)
            return dict(suggestions=items)
