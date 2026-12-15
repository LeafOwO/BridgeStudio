"""标签查询：FTS/trigram/LIKE、卡片/长尾/版权角色与排名缓存。"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import datetime, timezone

from . import taxonomy
from .text import trim_shared

TAG_LIBRARY_TOP_RESULT_LIMIT = 100
TAG_LIBRARY_DYNAMIC_SUB_CATEGORY_LIMIT = 80
MATCH_MODES = {"prefix", "token", "suffix"}
HAIR_FILTER_RES = (
    re.compile(r"(?:^|_)(body|arm|leg|chest|armpit|pubic|facial)_hair(?:_|$)", re.I),
    re.compile(r"(?:^|_)(beard|mustache|moustache|sideburns|stubble)(?:_|$)", re.I),
    re.compile(r"(?:^|_)fur(?:_|$)", re.I),
    re.compile(r"(?:^|_)furry(?:_|$)", re.I),
)


def is_hair_filtered(tag_name, primary_id: str) -> bool:
    if primary_id != "hair" or not isinstance(tag_name, str) or not tag_name:
        return False
    return any(rx.search(tag_name) for rx in HAIR_FILTER_RES)


def parse_artist_style_column(value):
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except Exception:
            return text
        return parsed if isinstance(parsed, dict) else text
    return None


def serialize_artist_style(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return None
    if not isinstance(value, dict):
        return None
    styles = []
    if isinstance(value.get("styles"), list):
        for item in value["styles"]:
            if isinstance(item, str) and item.strip() and item.strip() not in styles:
                styles.append(item.strip())
    if not styles:
        return None
    out = {"styles": styles}
    description = value.get("description")
    if isinstance(description, str) and description.strip():
        out["description"] = description.strip()
    out["confidence"] = value.get("confidence") if value.get("confidence") in ("high", "medium") else "low"
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


def shape_tag_row(row) -> dict:
    def get(key, default=None):
        try:
            value = row[key]
        except (KeyError, IndexError, TypeError):
            return default
        return value

    out = {
        "id": get("id"),
        "name": get("name"),
        "post_count": get("post_count"),
        "category": get("category"),
    }
    if get("translated"):
        out["translated"] = get("translated")
    if get("translation_category"):
        out["translationCategory"] = get("translation_category")
    if get("translation_source"):
        out["translationSource"] = get("translation_source")
    if get("translation_character_work"):
        out["characterWork"] = get("translation_character_work")
    if get("translation_card_group"):
        out["cardGroup"] = get("translation_card_group")
    style = parse_artist_style_column(get("translation_artist_style"))
    if style is not None:
        out["artistStyle"] = style
    if get("translation_classification_revision") is not None:
        out["classificationRevision"] = get("translation_classification_revision")
    return out


def escape_like_pattern(value: str) -> str:
    return re.sub(r"[\\%_]", lambda m: "\\" + m.group(0), value)


def escape_fts5_term(value: str) -> str:
    return value.replace('"', '""')


def build_search_params(query: str) -> dict:
    r = trim_shared(query).lower()
    e = r.replace("_", " ")
    a = re.sub(r"\s+", "_", r)
    o = re.sub(r"[\s_]+", "", r)
    return {
        "exact": r,
        "compact": o,
        "contains": "%" + escape_like_pattern(r) + "%",
        "containsSpaced": "%" + escape_like_pattern(e) + "%",
        "containsUnderscored": "%" + escape_like_pattern(a) + "%",
        "containsCompact": "%" + escape_like_pattern(o) + "%",
    }


def build_fts_query(query: str, match_mode: str = "prefix") -> str:
    n = trim_shared(query).lower()
    if not n:
        return ""
    e = re.sub(r"\s+", "_", n)
    a = re.sub(r"[\s_]+", "", n)
    star = "" if match_mode == "token" else "*"
    parts = []
    tokens = [t for t in re.split(r"[\s_]+", n) if t]
    if len(tokens) > 1:
        parts.append(" ".join(f'"{escape_fts5_term(t)}"{star}' for t in tokens))
    parts.append(f'"{escape_fts5_term(a)}"{star}')
    if e != a:
        parts.append(f'"{escape_fts5_term(e)}"{star}')
    return " OR ".join(parts)


def build_trigram_match_query(query: str):
    n = trim_shared(query).lower()
    if not n:
        return None
    spaced = n.replace("_", " ")
    compact = re.sub(r"[\s_]+", "", n)
    targets = [("translated", n), ("translated", spaced), ("translated_compact", compact)]
    if any(len(value) < 3 for _col, value in targets):
        return None
    seen = set()
    clauses = []
    for col, value in targets:
        clause = f'{col} : "{escape_fts5_term(value)}"'
        if clause not in seen:
            seen.add(clause)
            clauses.append(clause)
    return " OR ".join(clauses)


def build_trigram_filter(query: str):
    trigram_match = build_trigram_match_query(query)
    if trigram_match:
        return (
            "t.rowid IN (SELECT rowid FROM tags_fts_trigram WHERE tags_fts_trigram MATCH @trigramMatch)",
            trigram_match,
        )
    return (
        "t.rowid IN (\n"
        "            SELECT t2.rowid FROM tag_translations tj JOIN tags t2 ON t2.name = tj.tag_name COLLATE NOCASE\n"
        "            WHERE tj.translated LIKE @contains ESCAPE '\\'\n"
        "               OR tj.translated LIKE @containsSpaced ESCAPE '\\'\n"
        "               OR REPLACE(tj.translated, ' ', '') LIKE @containsCompact ESCAPE '\\'\n"
        "          )",
        None,
    )


def _clamp_limit(limit) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError):
        value = 50
    if not value:
        value = 50
    return min(300, max(1, value))


def _norm_offset(offset) -> int:
    try:
        value = int(offset)
    except (TypeError, ValueError):
        value = 0
    return max(0, value)


def _shape_rows(rows) -> list:
    return [shape_tag_row(row) for row in rows]


def _split_legacy_category(value: str):
    text = value if isinstance(value, str) else ""
    index = text.find("/")
    if index <= 0:
        return text, None
    return text[:index], text[index + 1:]


def list_long_tail_spellings(db: sqlite3.Connection, category: str) -> list:
    suffix = f"{taxonomy.fold_long_tail_key(category)}_long_tail"
    rows = db.execute(
        "SELECT DISTINCT card_group FROM tag_translations "
        "WHERE category = ? AND card_group IS NOT NULL AND TRIM(card_group) <> ''",
        (category,),
    ).fetchall()
    return [row[0] for row in rows if taxonomy.fold_long_tail_key(row[0]) == suffix]


def query_long_tail_card(db: sqlite3.Connection, category: str, query_text: str) -> dict:
    spellings = list_long_tail_spellings(db, category)
    if not spellings:
        return {"items": [], "total": 0, "query": query_text, "limit": 0, "offset": 0}
    placeholders = ",".join("?" for _ in spellings)
    count = int(db.execute(
        f"SELECT COUNT(*) FROM tag_translations tr JOIN tags t ON t.name = tr.tag_name COLLATE NOCASE "
        f"WHERE tr.category = ? AND tr.card_group IN ({placeholders})",
        (category, *spellings),
    ).fetchone()[0] or 0)
    if count == 0:
        return {"items": [], "total": 0, "query": query_text, "limit": 0, "offset": 0}
    rows = db.execute(
        f"SELECT t.id, t.name, t.post_count, t.category, tr.translated, "
        f"tr.category AS translation_category, tr.source AS translation_source, "
        f"tr.character_work AS translation_character_work, tr.card_group AS translation_card_group, "
        f"tr.artist_style AS translation_artist_style "
        f"FROM tag_translations tr JOIN tags t ON t.name = tr.tag_name COLLATE NOCASE "
        f"WHERE tr.category = ? AND tr.card_group IN ({placeholders}) "
        f"ORDER BY t.post_count DESC, t.name COLLATE NOCASE ASC",
        (category, *spellings),
    ).fetchall()
    items = _shape_rows(rows)
    return {"items": items, "total": count, "query": query_text, "limit": len(items), "offset": 0}


def _card_query(db: sqlite3.Connection, category: str, card_group, query_text: str) -> dict:
    if card_group:
        where = "tr.category = @category AND tr.card_group = @cardGroup"
        params = {"category": category, "cardGroup": card_group}
    else:
        where = "tr.category = @category AND (tr.card_group IS NULL OR TRIM(tr.card_group) = '')"
        params = {"category": category}
    count = int(db.execute(
        "SELECT COUNT(*) AS total FROM tag_translations tr JOIN tags t ON t.name = tr.tag_name COLLATE NOCASE "
        f"WHERE {where}",
        params,
    ).fetchone()["total"] or 0)
    if count == 0:
        return {"items": [], "total": 0, "query": query_text, "limit": 0, "offset": 0}
    rows = db.execute(
        "SELECT t.id, t.name, t.post_count, t.category, tr.translated, "
        "tr.category AS translation_category, tr.source AS translation_source, "
        "tr.character_work AS translation_character_work, tr.card_group AS translation_card_group, "
        "tr.artist_style AS translation_artist_style "
        "FROM tag_translations tr JOIN tags t ON t.name = tr.tag_name COLLATE NOCASE "
        f"WHERE {where} ORDER BY t.post_count DESC, t.name COLLATE NOCASE ASC",
        params,
    ).fetchall()
    items = _shape_rows(rows)
    return {"items": items, "total": count, "query": query_text, "limit": len(items), "offset": 0}


def search_tags(db: sqlite3.Connection, *, query: str = "", category=None, limit=50, offset=0,
                match_mode: str = "prefix", taxonomy_category=None) -> dict:
    c = _clamp_limit(limit)
    l = _norm_offset(offset)
    cat = int(category) if isinstance(category, (int, float)) and not isinstance(category, bool) else None
    # 与前端 trim 对齐（含 FEFF），并去掉 NUL：SQLite FTS5 遇到 NUL 会抛语法错误。
    original_q = trim_shared(str(query or "")).replace("\x00", "")
    tax = trim_shared(taxonomy_category) if isinstance(taxonomy_category, str) else ""
    if tax:
        cat_name, card_group = _split_legacy_category(tax)
        if taxonomy.is_long_tail_card_group(cat_name, card_group):
            return query_long_tail_card(db, cat_name, original_q)
        return _card_query(db, cat_name, card_group, original_q)
    mode = match_mode if match_mode in MATCH_MODES else "prefix"
    if not original_q:
        if cat is not None:
            total = int(db.execute("SELECT COUNT(*) AS total FROM tags WHERE category = ?", (cat,)).fetchone()[0] or 0)
            if total == 0:
                return {"items": [], "total": 0, "query": "", "limit": c, "offset": l}
            rows = db.execute(
                "SELECT t.id, t.name, t.post_count, t.category, tr.translated, "
                "tr.category AS translation_category, tr.source AS translation_source, "
                "tr.character_work AS translation_character_work, tr.artist_style AS translation_artist_style "
                "FROM tags t LEFT JOIN tag_translations tr ON tr.tag_name = t.name "
                "WHERE t.category = ? ORDER BY t.post_count DESC, t.name COLLATE NOCASE ASC "
                "LIMIT ? OFFSET ?",
                (cat, c, l),
            ).fetchall()
        else:
            total = int(db.execute("SELECT COUNT(*) AS total FROM tags").fetchone()[0] or 0)
            if total == 0:
                return {"items": [], "total": 0, "query": "", "limit": c, "offset": l}
            rows = db.execute(
                "SELECT t.id, t.name, t.post_count, t.category, tr.translated, "
                "tr.category AS translation_category, tr.source AS translation_source, "
                "tr.character_work AS translation_character_work, tr.artist_style AS translation_artist_style "
                "FROM tags t LEFT JOIN tag_translations tr ON tr.tag_name = t.name "
                "ORDER BY t.post_count DESC, t.name COLLATE NOCASE ASC LIMIT ? OFFSET ?",
                (c, l),
            ).fetchall()
        return {"items": _shape_rows(rows), "total": total, "query": "", "limit": c, "offset": l}
    if mode == "suffix":
        suffix_like = "%\\_" + escape_like_pattern(re.sub(r"^_+", "", original_q))
        params = {"suffixLike": suffix_like}
        cat_sql = "category = @category AND " if cat is not None else ""
        if cat is not None:
            params["category"] = cat
        total = int(db.execute(
            f"SELECT COUNT(*) AS total FROM tags WHERE {cat_sql}name LIKE @suffixLike ESCAPE '\\'",
            params,
        ).fetchone()[0] or 0)
        if total == 0:
            return {"items": [], "total": 0, "query": original_q, "limit": c, "offset": l}
        params.update({"limit": c, "offset": l})
        rows = db.execute(
            "SELECT t.id, t.name, t.post_count, t.category, tr.translated, "
            "tr.category AS translation_category, tr.source AS translation_source, "
            "tr.character_work AS translation_character_work, tr.artist_style AS translation_artist_style "
            f"FROM tags t LEFT JOIN tag_translations tr ON tr.tag_name = t.name "
            f"WHERE {'t.' + cat_sql if cat is not None else ''}t.name LIKE @suffixLike ESCAPE '\\' "
            "ORDER BY t.post_count DESC, t.name COLLATE NOCASE ASC LIMIT @limit OFFSET @offset",
            params,
        ).fetchall()
        return {"items": _shape_rows(rows), "total": total, "query": original_q, "limit": c, "offset": l}
    fts_query = build_fts_query(original_q, mode)
    params = build_search_params(original_q)
    params["ftsQuery"] = fts_query
    trigram_filter, trigram_match = build_trigram_filter(original_q)
    if trigram_match:
        params["trigramMatch"] = trigram_match
    if cat is not None:
        params["category"] = cat
    params["limit"] = c
    params["offset"] = l
    cat_sql = "AND t.category = @category" if cat is not None else ""
    sql = f"""
      WITH search_results(id, name, post_count, category, translated, translation_category, translation_source, translation_character_work, translation_artist_style, relevance) AS (
        SELECT t.id, t.name, t.post_count, t.category,
               tr.translated, tr.category AS translation_category, tr.source AS translation_source,
               tr.character_work AS translation_character_work,
               tr.artist_style AS translation_artist_style,
               CASE
                 WHEN LOWER(t.name) = @exact OR LOWER(REPLACE(t.name, '_', ' ')) = @exact OR LOWER(IFNULL(tr.translated, '')) = @exact THEN 0
                 WHEN LOWER(t.name) LIKE (@exact || '%') ESCAPE '\\' OR LOWER(REPLACE(t.name, '_', ' ')) LIKE (@exact || '%') ESCAPE '\\' OR LOWER(IFNULL(tr.translated, '')) LIKE (@exact || '%') ESCAPE '\\' THEN 1
                 WHEN LOWER(REPLACE(t.name, '_', '')) LIKE (@compact || '%') ESCAPE '\\' OR LOWER(REPLACE(IFNULL(tr.translated, ''), ' ', '')) LIKE (@compact || '%') ESCAPE '\\' THEN 2
                 ELSE 3
               END AS relevance
        FROM tags t
        JOIN tags_fts f ON t.rowid = f.rowid
        LEFT JOIN tag_translations tr ON tr.tag_name = t.name
        WHERE tags_fts MATCH @ftsQuery {cat_sql}

        UNION

        SELECT t.id, t.name, t.post_count, t.category,
               tr.translated, tr.category AS translation_category, tr.source AS translation_source,
               tr.character_work AS translation_character_work,
               tr.artist_style AS translation_artist_style,
               CASE
                 WHEN LOWER(IFNULL(tr.translated, '')) = @exact THEN 0
                 WHEN LOWER(IFNULL(tr.translated, '')) LIKE (@exact || '%') ESCAPE '\\' THEN 1
                 WHEN LOWER(REPLACE(IFNULL(tr.translated, ''), ' ', '')) LIKE (@compact || '%') ESCAPE '\\' THEN 2
                 ELSE 3
               END AS relevance
        FROM tags t
        LEFT JOIN tag_translations tr ON tr.tag_name = t.name
        WHERE (
          {trigram_filter}
        ) {cat_sql}
      )
      SELECT id, name, post_count, category,
             translated, translation_category, translation_source, translation_character_work,
             translation_artist_style,
             relevance, COUNT(*) OVER() AS _total
      FROM search_results
      ORDER BY relevance ASC, post_count DESC, name COLLATE NOCASE ASC
      LIMIT @limit OFFSET @offset
    """
    rows = db.execute(sql, params).fetchall()
    total = int(rows[0]["_total"]) if rows else 0
    return {"items": _shape_rows(rows), "total": total, "query": original_q, "limit": c, "offset": l}


def get_tags_by_names(db: sqlite3.Connection, names, category=None) -> list:
    unique = []
    seen = set()
    for name in names if isinstance(names, (list, tuple)) else []:
        if not isinstance(name, str):
            continue
        text = trim_shared(name)
        if text and text not in seen:
            seen.add(text)
            unique.append(text)
    if not unique:
        return []
    placeholders = ",".join("?" for _ in unique)
    params = list(unique)
    sql = (
        "SELECT t.id, t.name, t.post_count, t.category, tr.translated, "
        "tr.category AS translation_category, tr.source AS translation_source, "
        "tr.character_work AS translation_character_work, tr.card_group AS translation_card_group, "
        "tr.classification_revision AS translation_classification_revision, "
        "tr.artist_style AS translation_artist_style "
        "FROM tags t LEFT JOIN tag_translations tr ON tr.tag_name = t.name "
        f"WHERE t.name COLLATE NOCASE IN ({placeholders})"
    )
    if isinstance(category, (int, float)) and not isinstance(category, bool):
        sql += " AND t.category = ?"
        params.append(int(category))
    sql += " ORDER BY t.post_count DESC, t.name COLLATE NOCASE ASC"
    return _shape_rows(db.execute(sql, params).fetchall())


def load_search_aliases(db: sqlite3.Connection) -> dict:
    out = {}
    for row in db.execute("SELECT tag_name, aliases FROM copyright_search_aliases").fetchall():
        try:
            parsed = json.loads(row[1])
        except Exception:
            continue
        if isinstance(parsed, list):
            items = [x for x in parsed if isinstance(x, str) and x]
            if items:
                out[row[0]] = items
    return out


def build_copyright_search_terms(copyrights, aliases_map: dict | None = None) -> list:
    terms = []
    seen = set()

    def add(value):
        if isinstance(value, str) and value and value not in seen:
            seen.add(value)
            terms.append(value)

    aliases = aliases_map or {}
    for name in copyrights if isinstance(copyrights, (list, tuple)) else []:
        if not name:
            continue
        add(name)
        for alias in aliases.get(name, []):
            add(alias)
        if re.search(r"_3rd$", name, re.I):
            add(re.sub(r"_3rd$", "", name, flags=re.I))
    return terms


def matches_copyright_disambiguation(disambig: str, terms: list, exact_set: set) -> bool:
    if disambig in exact_set:
        return True
    return any(term in disambig or disambig in term for term in terms)


def filter_tags_by_copyright_disambiguation(tags: list, terms: list) -> list:
    exact_set = set(terms)
    out = []
    for tag in tags:
        name = tag.get("name") if isinstance(tag, dict) else ""
        if not isinstance(name, str):
            continue
        match = re.search(r"\(([^)]+)\)$", name)
        if not match:
            continue
        if matches_copyright_disambiguation(match.group(1), terms, exact_set):
            out.append(tag)
    return out


def get_character_tags_by_copyrights(db: sqlite3.Connection, terms, limit=100, min_post_count=0) -> list:
    normalized = []
    seen = set()
    for term in terms if isinstance(terms, (list, tuple)) else []:
        if not isinstance(term, str):
            continue
        text = trim_shared(term).lower()
        if text and text not in seen:
            seen.add(text)
            normalized.append(text)
    if not normalized:
        return []
    try:
        lim = int(limit)
    except (TypeError, ValueError):
        lim = 100
    lim = min(300, max(1, lim or 100))
    try:
        minimum = max(0, int(min_post_count or 0))
    except (TypeError, ValueError):
        minimum = 0
    placeholders = ",".join("?" for _ in normalized)
    contains_expr = " OR ".join("INSTR(LOWER(t.name), ?) > 0" for _ in normalized)
    params = list(normalized)
    min_sql = ""
    if minimum > 0:
        min_sql = " AND t.post_count >= ?"
    sql = (
        "WITH mapped(name) AS MATERIALIZED ("
        "  SELECT cc.character_tag FROM character_copyrights cc "
        "  WHERE json_valid(cc.copyrights) "
        f"    AND EXISTS (SELECT 1 FROM json_each(cc.copyrights) WHERE LOWER(value) IN ({placeholders}))"
        ") "
        "SELECT t.id, t.name, t.post_count, t.category, tr.translated, "
        "tr.category AS translation_category, tr.source AS translation_source, "
        "tr.character_work AS translation_character_work, tr.artist_style AS translation_artist_style "
        "FROM tags t LEFT JOIN tag_translations tr ON tr.tag_name = t.name "
        f"WHERE t.category = 4{min_sql} AND (({contains_expr}) OR EXISTS ("
        "  SELECT 1 FROM mapped m WHERE t.name = m.name "
        "    OR (INSTR(m.name, '(') = 0 AND INSTR(t.name, m.name || '_(') = 1)"
        ")) ORDER BY t.post_count DESC, t.name COLLATE NOCASE ASC LIMIT ?"
    )
    if minimum > 0:
        params.append(minimum)
    params.extend(normalized)
    params.append(lim)
    return _shape_rows(db.execute(sql, params).fetchall())


def load_ranking_cache(db: sqlite3.Connection, ranking_type: str):
    row = db.execute(
        "SELECT tags_json, last_update_date, last_attempt_date, updated_at "
        "FROM tag_library_ranking_cache WHERE ranking_type = ?",
        (ranking_type,),
    ).fetchone()
    if not row:
        return None
    try:
        tags = json.loads(row[0])
    except Exception:
        return None
    if not isinstance(tags, list):
        return None
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return {
        "tags": tags,
        "shouldUpdate": row[2] != today,
        "lastUpdateDate": row[1],
        "lastAttemptDate": row[2],
    }


def save_ranking_cache_locked(db: sqlite3.Connection, ranking_type: str, tags: list, success: bool) -> None:
    """契约：调用方已在 immediate_tx(conn) 内；只做单行 upsert，不控制事务、不加锁。"""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if success:
        last_update = today
    else:
        row = db.execute(
            "SELECT last_update_date FROM tag_library_ranking_cache WHERE ranking_type = ?",
            (ranking_type,),
        ).fetchone()
        last_update = row[0] if row and row[0] else today
    payload = json.dumps(tags, ensure_ascii=False, sort_keys=False, allow_nan=False)
    db.execute(
        "INSERT INTO tag_library_ranking_cache(ranking_type, tags_json, last_update_date, last_attempt_date, updated_at) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(ranking_type) DO UPDATE SET "
        "tags_json = excluded.tags_json, last_update_date = excluded.last_update_date, "
        "last_attempt_date = excluded.last_attempt_date, updated_at = excluded.updated_at",
        (ranking_type, payload, last_update, today, int(time.time() * 1000)),
    )


def list_stored_cards(db: sqlite3.Connection) -> list:
    rows = db.execute(
        "SELECT category, card_group, COUNT(*) AS total FROM tag_translations "
        "WHERE card_group IS NOT NULL AND TRIM(card_group) <> '' "
        "GROUP BY category, card_group ORDER BY total DESC, category ASC, card_group ASC"
    ).fetchall()
    return [{"category": row[0], "cardGroup": row[1], "total": int(row[2] or 0)} for row in rows]


def list_overview_categories(db: sqlite3.Connection) -> list:
    rows = db.execute(
        "SELECT tr.category, COUNT(*) AS total FROM tag_translations tr "
        "JOIN tags t ON t.name = tr.tag_name COLLATE NOCASE "
        "WHERE tr.card_group IS NULL OR TRIM(tr.card_group) = '' "
        "GROUP BY tr.category HAVING total > 0"
    ).fetchall()
    return [str(row[0]) for row in rows if row[0] is not None]


def load_category_items(db: sqlite3.Connection) -> dict:
    rows = db.execute(
        "SELECT item_id, sub_group_label, kind, item_name, position "
        "FROM tag_library_category_items ORDER BY position ASC"
    ).fetchall()
    grouped: dict[tuple, dict] = {}
    for item_id, sub_label, kind, item_name, _pos in rows:
        key = (item_id, sub_label)
        bucket = grouped.get(key)
        if bucket is None:
            grouped[key] = {"kind": kind, "names": [item_name]}
        else:
            bucket["names"].append(item_name)
    return grouped


def is_ranking_all(sub: dict) -> bool:
    copyrights = sub.get("copyrights")
    return bool(sub.get("isPredefined") and isinstance(copyrights, list) and len(copyrights) > 10
                and "总榜" in str(sub.get("name") or ""))


def get_ranking_type(sub: dict):
    if not is_ranking_all(sub):
        return None
    name = str(sub.get("name") or "")
    if "游戏" in name:
        return "game"
    if "番剧" in name:
        return "anime"
    return None


def build_structure_groups(db: sqlite3.Connection) -> list:
    groups = taxonomy.taxonomy_groups()
    item_map = load_category_items(db)
    for group in groups:
        for item in group.get("items", []):
            subs = item.get("subGroups")
            if not isinstance(subs, list):
                continue
            for sub in subs:
                found = item_map.get((item["id"], sub.get("label")))
                if not found:
                    continue
                if found["kind"] == "artists":
                    sub["artists"] = list(found["names"])
                else:
                    sub["copyrights"] = list(found["names"])
    return groups
