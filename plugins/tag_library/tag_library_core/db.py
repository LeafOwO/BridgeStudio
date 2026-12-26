"""SQLite DDL、迁移/种子、静态表与 FTS 维护。"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from agentbridge import sqlite_util

from . import taxonomy

SCHEMA_KEY = "tag_library-schema-1"
SEED_VERSION = 5
SEED_VERSION_KEY = "static_tag_data_version"
SCHEMA_VERSION_KEY = "schema_version"
FTS_STAMP_KEY = "fts_tag_count"

OBSOLETE_CHARACTER_COPYRIGHTS = ("reimu_hakurei", "marisa_kirisame", "sakuya_izayoi", "beatrice")
ZWJ_CATEGORY_ITEM = ("anime", "\u200d海贼王 (One Piece)", "copyrights")

CARD_GROUP_RENAMES = (
    ("hair", "发饰 (Ornaments)", "发饰 (Hair Ornament)"),
    ("eyes", "泪目 (Tears/Crying)", "眼泪 (Tears)"),
    ("non_human", "精灵耳 (Elf)", "尖耳 (Pointy Ears)"),
    ("clothing_bottoms", "鞋履 (Footwear)", "靴子 (Boots)"),
    ("effects", "光环 (Glowing)", "辉光 (Glowing)"),
)

TRANSLATION_RENAMES = (
    ("anaxa_(honkai:_star_rail)", "阿那克萨戈拉斯", "那刻夏"),
    ("anaxa_(nanus)_(honkai:_star_rail)", "阿那克萨戈拉斯（Nanus）", "那刻夏（Nanus）"),
    ("anaxa_(whatsamatta)_(honkai:_star_rail)", "阿那克萨戈拉斯（Whatsamatta）", "那刻夏（Whatsamatta）"),
    ("anaxa_(impression)_(honkai:_star_rail)", "阿那克萨戈拉（印象）", "那刻夏（印象）"),
    ("anaxa_(ingenuity)_(honkai:_star_rail)", "阿那克萨（机巧）", "那刻夏（机巧）"),
    ("anaxa_(alternate_spacetime)_(honkai:_star_rail)", "阿那克萨（异时空）", "那刻夏（异度时空）"),
    ("anaxa_(chimerric_park)_(honkai:_star_rail)", "阿那克萨（嵌合兽乐园）", "那刻夏（嵌合兽乐园）"),
    ("anaxa_(hello_world!)_(honkai:_star_rail)", "阿那克萨（你好世界！）", "那刻夏（你好世界！）"),
    ("anaxa_(world_tour_2025)_(honkai:_star_rail)", "阿那克萨（世界巡演2025）", "那刻夏（世界巡演2025）"),
    ("anaxa_(honkai:_star_rail)_(cosplay)", "阿那克萨 Cosplay", "那刻夏 Cosplay"),
    ("evernight_(honkai:_star_rail)", "永夜", "长夜月"),
    ("evernight_(honkai:_star_rail)_(cosplay)", "恒夜 Cosplay", "长夜月 Cosplay"),
    ("evernight_(lurking)_(honkai:_star_rail)", "永夜（潜伏）", "长夜月（潜伏）"),
    ("evernight_(gummy_roll)_(honkai:_star_rail)", "永夜（软糖卷）", "长夜月（软糖卷）"),
    ("evernight_(alternate_spacetime)_(honkai:_star_rail)", "永夜（异度时空）", "长夜月（异度时空）"),
)

STATIC_TABLES = {
    "artist_styles": ("tag_name", "styles", "description", "confidence"),
    "character_copyrights": ("character_tag", "copyrights"),
    "copyrights": ("tag_name", "name", "type", "enhanced_type", "official_name", "description", "studio", "confidence"),
    "local_translations": ("tag_name", "translated"),
    "copyright_search_aliases": ("tag_name", "aliases"),
    "tag_library_category_items": ("item_id", "sub_group_label", "kind", "item_name", "position"),
}
STATIC_TABLE_PRIMARY = {
    "artist_styles": ("tag_name",),
    "character_copyrights": ("character_tag",),
    "copyrights": ("tag_name",),
    "local_translations": ("tag_name",),
    "copyright_search_aliases": ("tag_name",),
    "tag_library_category_items": ("item_id", "sub_group_label", "item_name"),
}

_BASE_DDL = """
CREATE TABLE IF NOT EXISTS tags (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  post_count INTEGER NOT NULL DEFAULT 0,
  category INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS tag_translations (
  tag_name TEXT PRIMARY KEY,
  translated TEXT NOT NULL,
  category TEXT NOT NULL,
  source TEXT,
  character_work TEXT,
  card_group TEXT
);
CREATE TABLE IF NOT EXISTS tag_classification_decisions (
  id TEXT PRIMARY KEY,
  tag_name TEXT NOT NULL,
  status TEXT NOT NULL,
  base_category TEXT,
  base_card_group TEXT,
  base_translated TEXT,
  base_classification_revision INTEGER NOT NULL DEFAULT 0,
  proposed_category TEXT,
  proposed_card_group TEXT,
  proposed_character_work TEXT,
  proposed_translated TEXT,
  rules_version INTEGER NOT NULL,
  evidence_fingerprint TEXT NOT NULL,
  reviewer TEXT,
  reason TEXT,
  attempt INTEGER NOT NULL DEFAULT 1,
  created_at INTEGER NOT NULL,
  resolved_at INTEGER
);
CREATE TABLE IF NOT EXISTS metadata (
  key TEXT PRIMARY KEY,
  value TEXT
);
CREATE TABLE IF NOT EXISTS artist_styles (
  tag_name TEXT PRIMARY KEY,
  styles TEXT NOT NULL,
  description TEXT,
  confidence TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS character_copyrights (
  character_tag TEXT PRIMARY KEY,
  copyrights TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS copyrights (
  tag_name TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  type TEXT,
  enhanced_type TEXT,
  official_name TEXT,
  description TEXT,
  studio TEXT,
  confidence TEXT
);
CREATE TABLE IF NOT EXISTS local_translations (
  tag_name TEXT PRIMARY KEY,
  translated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS copyright_search_aliases (
  tag_name TEXT PRIMARY KEY,
  aliases TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tag_library_category_items (
  item_id TEXT NOT NULL,
  sub_group_label TEXT NOT NULL,
  kind TEXT NOT NULL,
  item_name TEXT NOT NULL,
  position INTEGER NOT NULL,
  PRIMARY KEY (item_id, sub_group_label, item_name)
);
CREATE TABLE IF NOT EXISTS tag_library_ranking_cache (
  ranking_type TEXT PRIMARY KEY,
  tags_json TEXT NOT NULL,
  last_update_date TEXT,
  last_attempt_date TEXT,
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tag_library_anima_pack (
  id INTEGER PRIMARY KEY CHECK(id=1),
  schema TEXT NOT NULL,
  source_file TEXT,
  source_sha256 TEXT,
  meta_json TEXT NOT NULL,
  data_json TEXT NOT NULL,
  imported_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tags_name ON tags(name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_tags_category_post_count ON tags(category, post_count DESC);
CREATE INDEX IF NOT EXISTS idx_tags_post_count ON tags(post_count DESC);
CREATE INDEX IF NOT EXISTS idx_tags_category_post_count_name ON tags(category ASC, post_count DESC, name COLLATE NOCASE ASC);
CREATE INDEX IF NOT EXISTS idx_tag_translations_translated ON tag_translations(translated COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_tcd_tag_name ON tag_classification_decisions(tag_name);
CREATE INDEX IF NOT EXISTS idx_tcd_pending ON tag_classification_decisions(status, tag_name);
"""


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {str(row[1]) for row in db.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def _ddl(db: sqlite3.Connection) -> None:
    db.executescript(_BASE_DDL)
    # 兼容旧库：逐列补列（只做 DDL，不写数据）
    for table, additions in (
        ("tag_translations", (
            ("character_work", "TEXT"), ("card_group", "TEXT"), ("artist_style", "TEXT"),
            ("classification_revision", "INTEGER NOT NULL DEFAULT 0"), ("classification_decision_id", "TEXT"),
        )),
        ("tag_classification_decisions", (
            ("proposed_character_work", "TEXT"), ("base_translated", "TEXT"), ("proposed_translated", "TEXT"),
        )),
        ("copyrights", (("enhanced_type", "TEXT"),)),
    ):
        cols = _columns(db, table)
        for name, ddl in additions:
            if name not in cols:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    # 旧版 FTS 表列不匹配时重建（仅 DDL）
    if "translated" not in _columns(db, "tags_fts"):
        db.execute("DROP TABLE IF EXISTS tags_fts")
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS tags_fts USING fts5(name, translated, id UNINDEXED)")
    if "translated_compact" not in _columns(db, "tags_fts_trigram"):
        db.execute("DROP TABLE IF EXISTS tags_fts_trigram")
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS tags_fts_trigram USING fts5(translated, translated_compact, id UNINDEXED, tokenize='trigram')")


def ensure_schema(db: sqlite3.Connection, db_path: str | Path) -> bool:
    return sqlite_util.ensure_schema(db, db_path, SCHEMA_KEY, _ddl)


def read_metadata(db: sqlite3.Connection, key: str):
    row = db.execute("SELECT value FROM metadata WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def write_metadata(db: sqlite3.Connection, key: str, value) -> None:
    db.execute(
        "INSERT INTO metadata (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def _string_list(value):
    if not isinstance(value, (list, tuple)):
        return []
    out = []
    seen = set()
    for item in value:
        if isinstance(item, str) and item:
            if item not in seen:
                seen.add(item)
                out.append(item)
    return out if out else None


def seed_static_rows(seed: dict) -> dict:
    """把种子 JSON 形状转成各静态表的行元组。"""
    rows = {name: [] for name in STATIC_TABLES}
    artist_styles = seed.get("artistStyles") if isinstance(seed.get("artistStyles"), dict) else {}
    for tag_name, entry in artist_styles.items():
        if not isinstance(entry, dict):
            continue
        styles = _string_list(entry.get("styles"))
        if not styles:
            continue
        description = entry.get("description") if isinstance(entry.get("description"), str) else None
        confidence = entry.get("confidence") if isinstance(entry.get("confidence"), str) else "low"
        rows["artist_styles"].append((tag_name, json.dumps(styles, ensure_ascii=False), description, confidence))
    character_copyrights = seed.get("characterCopyrights") if isinstance(seed.get("characterCopyrights"), dict) else {}
    for character_tag, value in character_copyrights.items():
        items = _string_list(value)
        if items:
            rows["character_copyrights"].append((character_tag, json.dumps(items, ensure_ascii=False)))
    copyrights = seed.get("copyrights") if isinstance(seed.get("copyrights"), dict) else {}
    for tag_name, entry in copyrights.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        rows["copyrights"].append((
            tag_name, entry["name"],
            entry.get("type") if isinstance(entry.get("type"), str) else None,
            entry.get("enhancedType") if isinstance(entry.get("enhancedType"), str) else None,
            entry.get("officialName") if isinstance(entry.get("officialName"), str) else None,
            entry.get("description") if isinstance(entry.get("description"), str) else None,
            entry.get("studio") if isinstance(entry.get("studio"), str) else None,
            entry.get("confidence") if isinstance(entry.get("confidence"), str) else None,
        ))
    local_translations = seed.get("localTranslations") if isinstance(seed.get("localTranslations"), dict) else {}
    for tag_name, value in local_translations.items():
        if isinstance(value, str) and value.strip():
            rows["local_translations"].append((tag_name, value.strip()))
    aliases = seed.get("searchAliases") if isinstance(seed.get("searchAliases"), dict) else {}
    for tag_name, value in aliases.items():
        items = _string_list(value)
        if items:
            rows["copyright_search_aliases"].append((tag_name, json.dumps(items, ensure_ascii=False)))
    position = 0
    for entry in seed.get("categoryItems") or []:
        if not isinstance(entry, dict):
            continue
        item_id = entry.get("itemId")
        sub_label = entry.get("subGroupLabel")
        kind = entry.get("kind")
        if not isinstance(item_id, str) or not isinstance(sub_label, str) or not isinstance(kind, str):
            continue
        names = _string_list(entry.get("names"))
        if not names:
            continue
        for item_name in names:
            rows["tag_library_category_items"].append((item_id, sub_label, kind, item_name, position))
            position += 1
    return rows


def insert_static_rows(db: sqlite3.Connection, table: str, rows, *, mode: str = "upsert") -> int:
    cols = STATIC_TABLES[table]
    if not rows:
        return 0
    pk = STATIC_TABLE_PRIMARY[table]
    if mode == "ignore":
        sql = f"INSERT OR IGNORE INTO {table} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})"
    else:
        updates = [c for c in cols if c not in pk]
        action = "DO UPDATE SET " + ", ".join(f"{c} = excluded.{c}" for c in updates) if updates else "DO NOTHING"
        sql = (f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)}) "
               f"ON CONFLICT({','.join(pk)}) {action}")
    db.executemany(sql, rows)
    return len(rows)


def cleanup_known_static(db: sqlite3.Connection) -> None:
    for key in OBSOLETE_CHARACTER_COPYRIGHTS:
        db.execute("DELETE FROM character_copyrights WHERE character_tag = ?", (key,))
    db.execute(
        "DELETE FROM tag_library_category_items WHERE item_id = ? AND sub_group_label = ? AND kind = ?",
        ZWJ_CATEGORY_ITEM,
    )


def _cleanup_stale_seed_category_items(db: sqlite3.Connection, seed_rows: dict) -> int:
    seed_map: dict[tuple, set] = {}
    for item_id, sub_label, kind, item_name, _pos in seed_rows["tag_library_category_items"]:
        seed_map.setdefault((item_id, sub_label, kind), set()).add(item_name)
    deleted = 0
    existing = db.execute(
        "SELECT DISTINCT item_id, sub_group_label, kind FROM tag_library_category_items"
    ).fetchall()
    for item_id, sub_label, kind in existing:
        allowed = seed_map.get((item_id, sub_label, kind))
        if allowed is None:
            continue
        names = db.execute(
            "SELECT item_name FROM tag_library_category_items WHERE item_id = ? AND sub_group_label = ? AND kind = ?",
            (item_id, sub_label, kind),
        ).fetchall()
        for (item_name,) in names:
            if item_name not in allowed:
                db.execute(
                    "DELETE FROM tag_library_category_items WHERE item_id = ? AND sub_group_label = ? AND kind = ? AND item_name = ?",
                    (item_id, sub_label, kind, item_name),
                )
                deleted += 1
    return deleted


def apply_seed_static(db: sqlite3.Connection, *, seed_rows: dict | None = None) -> int:
    seed = taxonomy.seed_data()
    rows = seed_rows if seed_rows is not None else seed_static_rows(seed)
    written = 0
    for table in STATIC_TABLES:
        if table == "tag_library_category_items":
            continue
        written += insert_static_rows(db, table, rows[table], mode="upsert")
    cleanup_known_static(db)
    written += insert_static_rows(db, "tag_library_category_items", rows["tag_library_category_items"], mode="upsert")
    _cleanup_stale_seed_category_items(db, rows)
    return written


def ensure_static_seed(db: sqlite3.Connection) -> bool:
    if read_metadata(db, SEED_VERSION_KEY) == str(SEED_VERSION):
        return False
    apply_seed_static(db)
    write_metadata(db, SEED_VERSION_KEY, SEED_VERSION)
    return True


def migrate_legacy_categories(db: sqlite3.Connection) -> int:
    cur = db.execute(
        "UPDATE tag_translations SET category = substr(category, 1, instr(category, '/') - 1), "
        "card_group = substr(category, instr(category, '/') + 1) "
        "WHERE card_group IS NULL AND instr(category, '/') > 1"
    )
    return int(cur.rowcount or 0)


def apply_card_group_renames(db: sqlite3.Connection) -> int:
    changes = 0
    for category, wrong, right in CARD_GROUP_RENAMES:
        cur = db.execute(
            "UPDATE tag_translations SET card_group = ? WHERE category = ? AND card_group = ?",
            (right, category, wrong),
        )
        changes += int(cur.rowcount or 0)
    return changes


def apply_translation_renames(db: sqlite3.Connection) -> int:
    changes = 0
    for tag_name, wrong, right in TRANSLATION_RENAMES:
        cur = db.execute(
            "UPDATE tag_translations SET translated = ? WHERE tag_name = ? AND translated = ?",
            (right, tag_name, wrong),
        )
        changes += int(cur.rowcount or 0)
    return changes


def rebuild_fts(db: sqlite3.Connection) -> int:
    db.execute("DELETE FROM tags_fts")
    db.execute(
        "INSERT INTO tags_fts(rowid, name, translated, id) "
        "SELECT t.rowid, t.name, IFNULL(tr.translated, ''), t.id FROM tags t "
        "LEFT JOIN tag_translations tr ON tr.tag_name = t.name"
    )
    db.execute("DELETE FROM tags_fts_trigram")
    db.execute(
        "INSERT INTO tags_fts_trigram(rowid, translated, translated_compact, id) "
        "SELECT t.rowid, IFNULL(tr.translated, ''), REPLACE(IFNULL(tr.translated, ''), ' ', ''), t.id "
        "FROM tags t LEFT JOIN tag_translations tr ON tr.tag_name = t.name"
    )
    count = int(db.execute("SELECT COUNT(*) FROM tags").fetchone()[0] or 0)
    if count > 0:
        write_metadata(db, FTS_STAMP_KEY, count)
    else:
        db.execute("DELETE FROM metadata WHERE key = ?", (FTS_STAMP_KEY,))
    return count


def _fts_needs_work(db: sqlite3.Connection) -> bool:
    tag_count = int(db.execute("SELECT COUNT(*) FROM tags").fetchone()[0] or 0)
    if tag_count == 0:
        return False
    stamp = read_metadata(db, FTS_STAMP_KEY)
    if stamp != str(tag_count):
        return True
    fts_count = int(db.execute("SELECT COUNT(*) FROM tags_fts").fetchone()[0] or 0)
    if fts_count != tag_count:
        return True
    trigram_count = int(db.execute("SELECT COUNT(*) FROM tags_fts_trigram").fetchone()[0] or 0)
    return trigram_count != tag_count


def migrate_and_seed(db: sqlite3.Connection, db_path: str | Path) -> dict:
    """每次打开执行；已迁移时只做只读检查，不写不阻塞。"""
    schema_version = read_metadata(db, SCHEMA_VERSION_KEY)
    seed_version = read_metadata(db, SEED_VERSION_KEY)
    needs = schema_version != "1" or seed_version != str(SEED_VERSION) or _fts_needs_work(db)
    if not needs:
        return {"migrated": False, "seeded": False}
    seeded = False
    with sqlite_util.immediate_tx(db):
        migrate_legacy_categories(db)
        apply_card_group_renames(db)
        apply_translation_renames(db)
        seeded = ensure_static_seed(db)
        if _fts_needs_work(db):
            rebuild_fts(db)
        write_metadata(db, SCHEMA_VERSION_KEY, "1")
    return {"migrated": True, "seeded": seeded}


def connect(path, *, readonly: bool = False, **kwargs) -> sqlite3.Connection:
    conn = sqlite_util.connect(path, readonly=readonly, **kwargs)
    conn.row_factory = sqlite3.Row
    return conn


def open_for_read(db_path: Path) -> sqlite3.Connection:
    db = connect(db_path)
    try:
        ensure_schema(db, db_path)
        migrate_and_seed(db, db_path)
        return db
    except BaseException:
        db.close()
        raise


def replace_clear(db: sqlite3.Connection) -> None:
    for table in (
        "tags", "tag_translations", "tag_classification_decisions", "tag_library_ranking_cache",
        "tags_fts", "tags_fts_trigram", "artist_styles", "character_copyrights", "copyrights",
        "local_translations", "copyright_search_aliases", "tag_library_category_items",
    ):
        db.execute(f"DELETE FROM {table}")
    db.execute("DELETE FROM metadata WHERE key IN (?, 'anima_hf_revision')", (FTS_STAMP_KEY,))


def touch_indexed(db: sqlite3.Connection) -> None:
    write_metadata(db, "last_indexed_at", int(time.time() * 1000))


def bump_data_revision(db: sqlite3.Connection) -> int:
    raw = read_metadata(db, "data_revision")
    try:
        current = int(raw or 0)
    except (TypeError, ValueError):
        current = 0
    write_metadata(db, "data_revision", current + 1)
    return current + 1


def static_source_rows(rows_by_table: dict) -> list[str]:
    return [table for table in STATIC_TABLES if table in rows_by_table]
