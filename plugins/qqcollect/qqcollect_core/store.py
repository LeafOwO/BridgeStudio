"""SQLite 索引：图片、收藏/书签、候选提示词与工作流、群游标、已见消息。"""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from agentbridge import sqlite_util
from agentbridge.output import CliError

_SCHEMA_KEY = "qqcollect.v1"
_ESCAPE = "\\"


def _like(raw: str) -> str:
    text = str(raw).replace(_ESCAPE, _ESCAPE + _ESCAPE).replace("%", _ESCAPE + "%").replace("_", _ESCAPE + "_")
    return "%" + text + "%"


def _norm_lora_text(names) -> str:
    clean = [str(x).strip() for x in (names or []) if str(x).strip()]
    return ("\x1f" + "\x1f".join(clean) + "\x1f") if clean else ""


def _split_loras(text: str) -> list[str]:
    return [x for x in str(text or "").split("\x1f") if x]


def _active_lora_names(meta: dict) -> list[str]:
    out = []
    for group in meta.get("groups") or []:
        if not isinstance(group, dict):
            continue
        for row in group.get("loras") or []:
            if isinstance(row, dict) and row.get("active", True) and row.get("name"):
                name = str(row["name"]).strip()
                if name and name not in out:
                    out.append(name)
    return out


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.db_path = self.root / "gallery.sqlite3"

    @staticmethod
    def _schema(db):
        db.execute("""CREATE TABLE IF NOT EXISTS images (
            md5 TEXT PRIMARY KEY,
            group_code TEXT NOT NULL,
            file TEXT NOT NULL,
            ext TEXT NOT NULL,
            size INTEGER NOT NULL DEFAULT 0,
            width INTEGER NOT NULL DEFAULT 0,
            height INTEGER NOT NULL DEFAULT 0,
            msg_time INTEGER NOT NULL DEFAULT 0,
            sender TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT '',
            positive TEXT NOT NULL DEFAULT '',
            negative TEXT NOT NULL DEFAULT '',
            lora_text TEXT NOT NULL DEFAULT '',
            meta_json TEXT NOT NULL DEFAULT '{}',
            ingested_asset_id INTEGER,
            created_at INTEGER NOT NULL,
            deleted_at INTEGER,
            trash_name TEXT
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS idx_images_group_time ON images(group_code, deleted_at, msg_time DESC)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_images_time ON images(deleted_at, msg_time DESC)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_images_source ON images(source)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_images_model ON images(model)")
        db.execute("""CREATE TABLE IF NOT EXISTS marks (
            md5 TEXT PRIMARY KEY,
            favorite INTEGER NOT NULL DEFAULT 0,
            bookmarked INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER NOT NULL DEFAULT 0
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS candidates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            format TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL,
            meta_json TEXT NOT NULL DEFAULT '{}',
            title TEXT NOT NULL DEFAULT '',
            image_md5 TEXT,
            group_code TEXT NOT NULL DEFAULT '',
            sender TEXT NOT NULL DEFAULT '',
            msg_time INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            ingested_asset_id INTEGER,
            UNIQUE(kind, sha256)
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS idx_candidates_kind ON candidates(kind, id DESC)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_candidates_image ON candidates(image_md5)")
        db.execute("""CREATE TABLE IF NOT EXISTS group_cursors (
            group_code TEXT PRIMARY KEY,
            last_ms INTEGER,
            last_run_at INTEGER,
            last_error TEXT NOT NULL DEFAULT ''
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS seen_msgs (
            group_code TEXT NOT NULL,
            msg_id TEXT NOT NULL,
            seen_at INTEGER NOT NULL,
            PRIMARY KEY(group_code, msg_id)
        )""")

    @contextmanager
    def _db(self, write: bool = False):
        db = sqlite_util.connect(self.db_path)
        db.row_factory = sqlite3.Row
        try:
            sqlite_util.ensure_schema(db, self.db_path, _SCHEMA_KEY, self._schema)
            tx = sqlite_util.immediate_tx if write else sqlite_util.read_tx
            with tx(db):
                yield db
        finally:
            db.close()

    # ---- 图片 ----
    def image(self, md5: str, *, include_deleted: bool = False) -> dict | None:
        with self._db() as db:
            row = db.execute(
                "SELECT i.*, COALESCE(m.favorite,0) AS favorite, COALESCE(m.bookmarked,0) AS bookmarked "
                "FROM images i LEFT JOIN marks m ON m.md5=i.md5 WHERE i.md5=?", (md5,)
            ).fetchone()
        if not row or (row["deleted_at"] is not None and not include_deleted):
            return None
        item = dict(row)
        try:
            item["meta"] = json.loads(item.pop("meta_json") or "{}")
        except ValueError:
            item["meta"] = {}
        item["favorite"] = bool(item["favorite"])
        item["bookmarked"] = bool(item["bookmarked"])
        item["loras"] = _split_loras(item.pop("lora_text", ""))
        return item

    def image_exists(self, md5: str, *, include_deleted: bool = True) -> bool:
        with self._db() as db:
            sql = "SELECT 1 FROM images WHERE md5=?" + ("" if include_deleted else " AND deleted_at IS NULL")
            return db.execute(sql, (md5,)).fetchone() is not None

    def insert_image(self, md5: str, record: dict, meta: dict) -> bool:
        now = int(time.time())
        model = str(meta.get("model") or "")
        positive = str(meta.get("positive") or "")
        negative = str(meta.get("negative") or "")
        lora_text = _norm_lora_text(_active_lora_names(meta))
        with self._db(True) as db:
            cur = db.execute(
                """INSERT OR IGNORE INTO images(
                    md5,group_code,file,ext,size,width,height,msg_time,sender,source,category,model,
                    positive,negative,lora_text,meta_json,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (md5, record["group_code"], record["file"], record["ext"], int(record.get("size") or 0),
                 int(record.get("w") or 0), int(record.get("h") or 0), int(record.get("time") or 0),
                 str(record.get("sender") or ""), str(meta.get("source") or ""), str(meta.get("category") or ""),
                 model, positive, negative, lora_text,
                 json.dumps(meta, ensure_ascii=False), now),
            )
            return cur.rowcount == 1

    def set_image_ingested(self, md5: str, asset_id: int) -> None:
        with self._db(True) as db:
            db.execute("UPDATE images SET ingested_asset_id=? WHERE md5=?", (int(asset_id), md5))

    def list_images(self, *, group: str = "", q: str = "", source: str = "", model: str = "", lora: str = "",
                    favorite: bool = False, bookmarked: bool = False, from_ms: int | None = None,
                    to_ms: int | None = None, sort: str = "latest", limit: int = 48, offset: int = 0):
        where = ["i.deleted_at IS NULL"]
        args: list = []
        if group:
            where.append("i.group_code=?")
            args.append(group)
        if q:
            where.append("(i.positive LIKE ? ESCAPE '\\' OR i.negative LIKE ? ESCAPE '\\' "
                         "OR i.sender LIKE ? ESCAPE '\\' OR i.md5 LIKE ? ESCAPE '\\' "
                         "OR i.model LIKE ? ESCAPE '\\' OR i.lora_text LIKE ? ESCAPE '\\')")
            like = _like(q)
            args.extend([like] * 6)
        if source:
            where.append("i.source=?")
            args.append(source)
        if model:
            where.append("i.model=?")
            args.append(model)
        if lora:
            where.append("i.lora_text LIKE ? ESCAPE '\\'")
            args.append("%\x1f" + lora.replace(_ESCAPE, _ESCAPE + _ESCAPE).replace("%", _ESCAPE + "%")
                        .replace("_", _ESCAPE + "_") + "\x1f%")
        if favorite:
            where.append("COALESCE(m.favorite,0)=1")
        if bookmarked:
            where.append("COALESCE(m.bookmarked,0)=1")
        if from_ms is not None:
            where.append("i.msg_time>=?")
            args.append(int(from_ms))
        if to_ms is not None:
            where.append("i.msg_time<=?")
            args.append(int(to_ms))
        order = {
            "latest": "i.msg_time DESC, i.md5",
            "oldest": "i.msg_time ASC, i.md5",
            "size": "i.size DESC, i.md5",
            "random": "RANDOM()",
        }.get(sort)
        if not order:
            raise CliError("bad_param", "排序方式不支持。")
        clause = " AND ".join(where)
        base = ("FROM images i LEFT JOIN marks m ON m.md5=i.md5 WHERE " + clause)
        with self._db() as db:
            total = db.execute("SELECT COUNT(*) " + base, args).fetchone()[0]
            rows = db.execute(
                "SELECT i.md5,i.group_code,i.file,i.ext,i.size,i.width,i.height,i.msg_time,i.sender,"
                "i.source,i.category,i.model,i.positive,i.negative,i.lora_text,i.ingested_asset_id,"
                "i.created_at,COALESCE(m.favorite,0) AS favorite,COALESCE(m.bookmarked,0) AS bookmarked "
                + base + " ORDER BY " + order + " LIMIT ? OFFSET ?",
                args + [int(limit), int(offset)],
            ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["favorite"] = bool(item["favorite"])
            item["bookmarked"] = bool(item["bookmarked"])
            item["loras"] = _split_loras(item.pop("lora_text", ""))
            item["group_name"] = ""
            items.append(item)
        return items, total

    def facets(self, group: str = "") -> dict:
        args = []
        where = "deleted_at IS NULL"
        if group:
            where += " AND group_code=?"
            args.append(group)
        with self._db() as db:
            rows = db.execute("SELECT source, model, lora_text, msg_time FROM images WHERE " + where, args).fetchall()
        sources: dict[str, int] = {}
        models: dict[str, int] = {}
        loras: dict[str, int] = {}
        times = []
        for row in rows:
            sources[row["source"] or "未知"] = sources.get(row["source"] or "未知", 0) + 1
            if row["model"]:
                models[row["model"]] = models.get(row["model"], 0) + 1
            for name in _split_loras(row["lora_text"]):
                loras[name] = loras.get(name, 0) + 1
            if row["msg_time"]:
                times.append(int(row["msg_time"]))
        def listing(counter):
            return [{"value": k, "count": v} for k, v in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))]
        return {
            "sources": listing(sources), "models": listing(models), "loras": listing(loras),
            "total": len(rows), "min_time": min(times) if times else 0, "max_time": max(times) if times else 0,
        }

    def recipes(self, group: str = "", limit: int = 100) -> list[dict]:
        args = []
        where = "deleted_at IS NULL"
        if group:
            where += " AND group_code=?"
            args.append(group)
        with self._db() as db:
            rows = db.execute(
                "SELECT model, lora_text, COUNT(*) AS count, MAX(msg_time) AS last_time FROM images WHERE "
                + where + " GROUP BY model, lora_text ORDER BY count DESC, model, lora_text LIMIT ?",
                args + [int(limit)],
            ).fetchall()
        return [{"model": r["model"] or "未知", "loras": _split_loras(r["lora_text"]),
                 "count": int(r["count"]), "last_time": int(r["last_time"] or 0)} for r in rows]

    def stats(self, group: str = "") -> dict:
        args = []
        where = "deleted_at IS NULL"
        if group:
            where += " AND group_code=?"
            args.append(group)
        with self._db() as db:
            rows = db.execute(
                "SELECT source, sender, lora_text, msg_time, size FROM images WHERE " + where, args
            ).fetchall()
        by_source: dict[str, int] = {}
        by_sender: dict[str, int] = {}
        by_lora: dict[str, int] = {}
        by_day: dict[str, int] = {}
        total_size = 0
        for r in rows:
            by_source[r["source"] or "未知"] = by_source.get(r["source"] or "未知", 0) + 1
            sender = r["sender"] or "未知"
            by_sender[sender] = by_sender.get(sender, 0) + 1
            total_size += int(r["size"] or 0)
            for name in _split_loras(r["lora_text"]):
                by_lora[name] = by_lora.get(name, 0) + 1
            if r["msg_time"]:
                day = time.strftime("%Y-%m-%d", time.localtime(int(r["msg_time"]) / 1000))
                by_day[day] = by_day.get(day, 0) + 1
        def listing(counter, max_items=50):
            return [{"value": k, "count": v} for k, v in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:max_items]]
        return {"total": len(rows), "total_size": total_size, "sources": listing(by_source),
                "senders": listing(by_sender, 30), "loras": listing(by_lora, 50),
                "days": [{"day": k, "count": v} for k, v in sorted(by_day.items())]}

    # ---- 收藏 / 书签 ----
    def set_mark(self, md5: str, field: str, enabled: bool) -> dict:
        if field not in ("favorite", "bookmarked"):
            raise CliError("bad_param", "不支持的标记类型。")
        if not isinstance(enabled, bool):
            raise CliError("bad_param", "标记开关必须是布尔值。")
        now = int(time.time())
        with self._db(True) as db:
            if not db.execute("SELECT 1 FROM images WHERE md5=? AND deleted_at IS NULL", (md5,)).fetchone():
                raise CliError("not_found", "图片不存在或已移入待删箱。")
            db.execute("INSERT OR IGNORE INTO marks(md5,favorite,bookmarked,updated_at) VALUES(?,0,0,?)",
                       (md5, now))
            db.execute(f"UPDATE marks SET {field}=?, updated_at=? WHERE md5=?", (1 if enabled else 0, now, md5))
            row = db.execute("SELECT favorite, bookmarked FROM marks WHERE md5=?", (md5,)).fetchone()
        return {"favorite": bool(row["favorite"]), "bookmarked": bool(row["bookmarked"])}

    # ---- 软删 / 待删 ----
    def mark_deleted(self, md5: str, trash_name: str, now: int) -> bool:
        with self._db(True) as db:
            cur = db.execute("UPDATE images SET deleted_at=?, trash_name=? WHERE md5=? AND deleted_at IS NULL",
                             (int(now), trash_name, md5))
            return cur.rowcount == 1

    def mark_restored(self, md5: str) -> bool:
        with self._db(True) as db:
            cur = db.execute("UPDATE images SET deleted_at=NULL, trash_name=NULL WHERE md5=? AND deleted_at IS NOT NULL",
                             (md5,))
            return cur.rowcount == 1

    def update_image_meta(self, md5: str, meta: dict) -> None:
        positive = str(meta.get("positive") or "")
        negative = str(meta.get("negative") or "")
        lora_text = _norm_lora_text(_active_lora_names(meta))
        with self._db(True) as db:
            db.execute(
                "UPDATE images SET source=?, category=?, model=?, positive=?, negative=?, lora_text=?, meta_json=? WHERE md5=?",
                (str(meta.get("source") or ""), str(meta.get("category") or ""), str(meta.get("model") or ""),
                 positive, negative, lora_text, json.dumps(meta, ensure_ascii=False), md5),
            )

    def list_trash(self, group: str = "") -> list[dict]:
        where = "deleted_at IS NOT NULL"
        args = []
        if group:
            where += " AND group_code=?"
            args.append(group)
        with self._db() as db:
            rows = db.execute(
                "SELECT md5,group_code,file,ext,size,width,height,msg_time,sender,deleted_at,trash_name "
                "FROM images WHERE " + where + " ORDER BY deleted_at DESC, md5 LIMIT 2000", args
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_record(self, md5: str) -> bool:
        """永久移除已软删记录（仅测试/维护用，不删文件）。"""
        with self._db(True) as db:
            cur = db.execute("DELETE FROM images WHERE md5=? AND deleted_at IS NOT NULL", (md5,))
            if cur.rowcount:
                db.execute("DELETE FROM marks WHERE md5=?", (md5,))
                db.execute("UPDATE candidates SET image_md5=NULL WHERE image_md5=?", (md5,))
            return cur.rowcount == 1

    # ---- 候选（提示词 / 工作流） ----
    def add_candidate(self, kind: str, sha256: str, fmt: str, content: str, meta: dict | None = None, *,
                      title: str = "", image_md5: str | None = None, group_code: str = "",
                      sender: str = "", msg_time: int = 0) -> tuple[bool, int | None]:
        now = int(time.time())
        with self._db(True) as db:
            cur = db.execute(
                """INSERT OR IGNORE INTO candidates(kind,sha256,format,content,meta_json,title,image_md5,
                       group_code,sender,msg_time,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (kind, sha256, fmt, content, json.dumps(meta or {}, ensure_ascii=False), title[:200],
                 image_md5, group_code, sender[:128], int(msg_time or 0), now),
            )
            inserted = cur.rowcount == 1
            row = db.execute("SELECT id FROM candidates WHERE kind=? AND sha256=?", (kind, sha256)).fetchone()
            return inserted, int(row["id"]) if row else None

    def list_candidates(self, *, kind: str = "", q: str = "", limit: int = 50, offset: int = 0):
        where = ["1=1"]
        args: list = []
        if kind:
            where.append("kind=?")
            args.append(kind)
        if q:
            where.append("(title LIKE ? ESCAPE '\\' OR content LIKE ? ESCAPE '\\' OR sender LIKE ? ESCAPE '\\' "
                         "OR group_code LIKE ? ESCAPE '\\')")
            like = _like(q)
            args.extend([like] * 4)
        clause = " AND ".join(where)
        with self._db() as db:
            total = db.execute("SELECT COUNT(*) FROM candidates WHERE " + clause, args).fetchone()[0]
            rows = db.execute(
                "SELECT id,kind,sha256,format,title,image_md5,group_code,sender,msg_time,created_at,"
                "ingested_asset_id,length(content) AS content_length,substr(content,1,160) AS preview "
                "FROM candidates WHERE " + clause + " ORDER BY id DESC LIMIT ? OFFSET ?",
                args + [int(limit), int(offset)],
            ).fetchall()
        return [dict(r) for r in rows], int(total)

    def candidate(self, cid: int) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM candidates WHERE id=?", (int(cid),)).fetchone()
        if not row:
            return None
        item = dict(row)
        try:
            item["meta"] = json.loads(item.pop("meta_json") or "{}")
        except ValueError:
            item["meta"] = {}
        return item

    def candidates_for_image(self, md5: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                "SELECT id,kind,format,title FROM candidates WHERE image_md5=? ORDER BY id DESC", (md5,)
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_candidate(self, cid: int) -> bool:
        with self._db(True) as db:
            cur = db.execute("DELETE FROM candidates WHERE id=?", (int(cid),))
            return cur.rowcount == 1

    def set_candidate_ingested(self, cid: int, asset_id: int) -> None:
        with self._db(True) as db:
            db.execute("UPDATE candidates SET ingested_asset_id=? WHERE id=?", (int(asset_id), int(cid)))

    # ---- 群游标 / 已见消息 ----
    def cursors(self) -> dict[str, dict]:
        with self._db() as db:
            rows = db.execute("SELECT group_code,last_ms,last_run_at,last_error FROM group_cursors").fetchall()
        return {r["group_code"]: dict(r) for r in rows}

    def set_cursor(self, group_code: str, last_ms: int | None = None, *, error: str | None = None,
                   run_at: int | None = None) -> None:
        now = int(time.time())
        with self._db(True) as db:
            db.execute("INSERT OR IGNORE INTO group_cursors(group_code,last_ms,last_run_at,last_error) VALUES(?,?,?,?)",
                       (group_code, None, None, ""))
            if last_ms is not None:
                db.execute("UPDATE group_cursors SET last_ms=? WHERE group_code=?", (int(last_ms), group_code))
            if run_at is not None:
                db.execute("UPDATE group_cursors SET last_run_at=? WHERE group_code=?", (int(run_at), group_code))
            if error is not None:
                db.execute("UPDATE group_cursors SET last_error=? WHERE group_code=?", (str(error)[:500], group_code))
            _ = now

    def seen_ids(self, group_code: str) -> set[str]:
        with self._db() as db:
            rows = db.execute("SELECT msg_id FROM seen_msgs WHERE group_code=?", (group_code,)).fetchall()
        return {r["msg_id"] for r in rows}

    def add_seen(self, group_code: str, msg_ids, now: int | None = None) -> None:
        ids = [str(m) for m in msg_ids if str(m)]
        if not ids:
            return
        stamp = int(now if now is not None else time.time())
        with self._db(True) as db:
            db.executemany("INSERT OR IGNORE INTO seen_msgs(group_code,msg_id,seen_at) VALUES(?,?,?)",
                           [(group_code, mid, stamp) for mid in ids])

    def prune_seen(self, keep: int = 50000) -> int:
        with self._db(True) as db:
            cur = db.execute(
                "DELETE FROM seen_msgs WHERE rowid NOT IN (SELECT rowid FROM seen_msgs ORDER BY seen_at DESC, rowid DESC LIMIT ?)",
                (int(keep),),
            )
            return cur.rowcount

    def counts(self) -> dict:
        with self._db() as db:
            row = db.execute(
                "SELECT (SELECT COUNT(*) FROM images WHERE deleted_at IS NULL) AS images,"
                " (SELECT COUNT(*) FROM images WHERE deleted_at IS NOT NULL) AS trash,"
                " (SELECT COUNT(*) FROM candidates WHERE kind='prompt') AS prompts,"
                " (SELECT COUNT(*) FROM candidates WHERE kind='workflow') AS workflows"
            ).fetchone()
        return {k: int(row[k] or 0) for k in ("images", "trash", "prompts", "workflows")}
