"""标签数据集导入：解析（sqlite/danbooru/JSON/CSV/TSV/TXT）与 merge/replace 写库。"""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from pathlib import Path

from agentbridge import sqlite_util

from . import db as dbmod
from . import taxonomy
from .decisions import ALL_DECISION_STATUSES
from .errors import TagLibraryError
from .query import serialize_artist_style
from .text import is_placeholder_translation, normalize_name, trim_shared

FIELD_ALIASES = {
    "id": "id", "ID": "id", "tag_id": "id", "tagId": "id", "tagid": "id",
    "name": "name", "Name": "name", "tag": "name", "tag_name": "name", "tagName": "name", "tagname": "name",
    "post_count": "post_count", "PostCount": "post_count", "postcount": "post_count",
    "count": "post_count", "posts": "post_count",
    "category": "category", "Category": "category", "cat": "category",
    "translated": "translated", "Translated": "translated", "translation": "translated",
    "Translation": "translated", "zh": "translated", "chinese": "translated", "中文": "translated", "翻译": "translated",
    "translatedCategory": "translatedCategory", "TranslatedCategory": "translatedCategory",
    "translation_category": "translatedCategory",
    "card_group": "card_group", "cardGroup": "card_group",
    "character_work": "character_work", "characterWork": "character_work",
    "artist_style": "artist_style", "artistStyle": "artist_style",
    "source": "source",
}

DECISION_COLUMNS = (
    "id", "tag_name", "status", "base_category", "base_card_group", "base_translated",
    "base_classification_revision", "proposed_category", "proposed_card_group",
    "proposed_character_work", "proposed_translated", "rules_version", "evidence_fingerprint",
    "reviewer", "reason", "attempt", "created_at", "resolved_at",
)

TAG_COLUMNS = ("id", "name", "post_count", "category")
TRANSLATION_COLUMNS = (
    "tag_name", "translated", "category", "source", "character_work", "card_group",
    "artist_style", "classification_revision", "classification_decision_id",
)

_JSON_FALSY = (None,)


def _safe_int(value, fallback=None):
    if isinstance(value, bool):
        return fallback
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return fallback
        return int(value // 1)
    if isinstance(value, str):
        match = re.match(r"^\s*([+-]?\d+)", value)
        if match:
            try:
                return int(match.group(1))
            except ValueError:
                return fallback
    return fallback


def _safe_str(value) -> str:
    return trim_shared(value) if isinstance(value, str) else ""


def _first_value(obj: dict, *keys):
    for key in keys:
        if key in obj and obj[key] is not None:
            return obj[key]
    return None


def _normalize_translation(tag_name, *, translated, category, source, character_work, card_group,
                           artist_style, revision, decision_id, split_mode="split_first"):
    name = tag_name if isinstance(tag_name, str) else ""
    translated_text = _safe_str(translated)
    if not name or not translated_text:
        return None, "empty"
    source_text = _safe_str(source) or None
    if is_placeholder_translation(name, translated_text, source_text):
        return None, "dropped"
    raw_category = _safe_str(category)
    raw_card = _safe_str(card_group) if isinstance(card_group, str) else ""
    if split_mode == "sqlite_legacy":
        if isinstance(category, str) and not isinstance(card_group, str):
            full = trim_shared(category)
            index = full.find("/")
            if index > 1:
                raw_category = trim_shared(full[:index])
                if not raw_card:
                    raw_card = trim_shared(full[index + 1:])
        elif raw_card is None:
            raw_card = ""
    elif split_mode == "split_first":
        if raw_category:
            index = raw_category.find("/")
            if index > 0:
                split_card = raw_category[index + 1:]
                raw_category = raw_category[:index]
                if not raw_card:
                    raw_card = split_card
    raw_category = trim_shared(raw_category) or "general"
    raw_card = trim_shared(raw_card) if raw_card else None
    character = _safe_str(character_work) or None
    style = serialize_artist_style(artist_style) if artist_style not in (None, "") else None
    rev = _safe_int(revision, 0)
    if rev is None or rev < 0:
        rev = 0
    decision = decision_id if isinstance(decision_id, str) and decision_id.strip() else None
    entry = {
        "tag_name": name,
        "translated": translated_text,
        "category": raw_category,
        "source": source_text,
        "character_work": character,
        "card_group": raw_card,
        "artist_style": style,
        "classification_revision": rev,
        "classification_decision_id": decision,
    }
    return entry, None


def _normalize_decision(row: dict) -> dict | None:
    if not isinstance(row, dict):
        return None
    decision_id = _safe_str(row.get("id"))
    tag_name = _safe_str(row.get("tag_name"))
    status = _safe_str(row.get("status"))
    if not decision_id or not tag_name or status not in ALL_DECISION_STATUSES:
        return None

    def text_or_none(key):
        value = row.get(key)
        if value is None:
            return None
        return value if isinstance(value, str) else str(value)

    def int_or(key, default):
        value = row.get(key)
        parsed = _safe_int(value, default)
        return default if parsed is None else parsed

    out = {
        "id": decision_id,
        "tag_name": tag_name,
        "status": status,
        "base_category": text_or_none("base_category"),
        "base_card_group": text_or_none("base_card_group"),
        "base_translated": text_or_none("base_translated"),
        "base_classification_revision": int_or("base_classification_revision", 0),
        "proposed_category": text_or_none("proposed_category"),
        "proposed_card_group": text_or_none("proposed_card_group"),
        "proposed_character_work": text_or_none("proposed_character_work"),
        "proposed_translated": text_or_none("proposed_translated"),
        "rules_version": int_or("rules_version", 3),
        "evidence_fingerprint": text_or_none("evidence_fingerprint") or "",
        "reviewer": text_or_none("reviewer"),
        "reason": text_or_none("reason"),
        "attempt": int_or("attempt", 1),
        "created_at": int_or("created_at", 0),
        "resolved_at": row.get("resolved_at") if isinstance(row.get("resolved_at"), int) else (
            _safe_int(row.get("resolved_at"), None)),
    }
    return out


def _new_dataset(fmt: str) -> dict:
    return {
        "format": fmt,
        "tags": [],
        "translations": [],
        "decisions": [],
        "static": {},
        "static_complete": False,
        "errors": [],
        "dropped_translations": 0,
    }


def _add_error(dataset: dict, message: str) -> None:
    if len(dataset["errors"]) < 20:
        dataset["errors"].append(message)


def _parse_static_snapshot(obj) -> dict:
    if not isinstance(obj, dict):
        return {}
    rows = dbmod.seed_static_rows(obj)
    present = {}
    key_map = {
        "artistStyles": "artist_styles",
        "characterCopyrights": "character_copyrights",
        "copyrights": "copyrights",
        "localTranslations": "local_translations",
        "searchAliases": "copyright_search_aliases",
        "categoryItems": "tag_library_category_items",
    }
    for key, table in key_map.items():
        if key in obj:
            present[table] = rows[table]
    return present


def _parse_snapshot(obj: dict) -> dict:
    dataset = _new_dataset("json")
    seen_names = set()
    for index, item in enumerate(obj.get("tags") if isinstance(obj.get("tags"), list) else []):
        if not isinstance(item, dict):
            _add_error(dataset, f"第 {index + 1} 项：不是有效对象，已跳过")
            continue
        name = _safe_str(_first_value(item, "name", "tag", "tag_name", "tagName"))
        if not name:
            _add_error(dataset, f"第 {index + 1} 项：缺少 name 字段，已跳过")
            continue
        if name in seen_names:
            continue
        seen_names.add(name)
        dataset["tags"].append({
            "id": _safe_int(_first_value(item, "id", "tag_id", "tagId"), None),
            "name": name,
            "post_count": _safe_int(_first_value(item, "post_count", "PostCount", "count", "posts"), 0) or 0,
            "category": _safe_int(_first_value(item, "category", "cat"), 0) or 0,
        })
    translations = obj.get("translations")
    entries = []
    if isinstance(translations, dict):
        for tag_name, entry in translations.items():
            if isinstance(entry, str):
                entry = {"translated": entry}
            if isinstance(entry, dict):
                entries.append((tag_name, entry))
    elif isinstance(translations, list):
        for entry in translations:
            if isinstance(entry, dict):
                entries.append((_first_value(entry, "tag_name", "name", "tag"), entry))
    for tag_name, entry in entries:
        name = _safe_str(tag_name)
        if not name:
            continue
        normalized, reason = _normalize_translation(
            name,
            translated=_first_value(entry, "translated", "translation"),
            category=_first_value(entry, "category", "translatedCategory"),
            source=_first_value(entry, "source"),
            character_work=_first_value(entry, "character_work", "characterWork"),
            card_group=_first_value(entry, "card_group", "cardGroup"),
            artist_style=_first_value(entry, "artist_style", "artistStyle"),
            revision=_first_value(entry, "classification_revision", "classificationRevision"),
            decision_id=_first_value(entry, "classification_decision_id", "classificationDecisionId"),
            split_mode="split_first",
        )
        if normalized is None:
            if reason == "dropped":
                dataset["dropped_translations"] += 1
            continue
        dataset["translations"].append(normalized)
    for row in obj.get("decisions") if isinstance(obj.get("decisions"), list) else []:
        decision = _normalize_decision(row)
        if decision is None:
            _add_error(dataset, "存在不合法的裁决记录，已跳过")
            continue
        dataset["decisions"].append(decision)
    dataset["static"] = _parse_static_snapshot(obj.get("static")) if isinstance(obj.get("static"), dict) else {}
    return dataset


def _parse_json_object(obj) -> dict:
    if isinstance(obj, dict) and isinstance(obj.get("tags"), list) and (
            "schema_version" in obj or "translations" in obj or "decisions" in obj or "static" in obj):
        return _parse_snapshot(obj)
    dataset = _new_dataset("json")
    items = obj if isinstance(obj, list) else [obj]
    seen_names = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            _add_error(dataset, f"第 {index + 1} 项：不是有效对象，已跳过")
            continue
        name = _safe_str(_first_value(item, "name", "tag", "tag_name", "tagName"))
        if not name:
            _add_error(dataset, f"第 {index + 1} 项：缺少 name 字段，已跳过")
            continue
        if name in seen_names:
            continue
        seen_names.add(name)
        dataset["tags"].append({
            "id": _safe_int(_first_value(item, "id", "tag_id", "tagId"), None),
            "name": name,
            "post_count": _safe_int(_first_value(item, "post_count", "PostCount", "count", "posts"), 0) or 0,
            "category": _safe_int(_first_value(item, "category", "cat"), 0) or 0,
        })
        translated = _safe_str(_first_value(item, "translated", "translation", "zh", "chinese", "中文", "翻译"))
        if translated:
            normalized, reason = _normalize_translation(
                name,
                translated=translated,
                category=_first_value(item, "translatedCategory", "translation_category") or "general",
                source=_first_value(item, "source") or "local",
                character_work=_first_value(item, "character_work", "characterWork"),
                card_group=_first_value(item, "card_group", "cardGroup"),
                artist_style=_first_value(item, "artist_style", "artistStyle"),
                revision=0,
                decision_id=None,
                split_mode="split_first",
            )
            if normalized is None:
                if reason == "dropped":
                    dataset["dropped_translations"] += 1
            else:
                dataset["translations"].append(normalized)
    return dataset


def parse_json_dataset(text: str) -> dict:
    try:
        obj = json.loads(text)
    except Exception as exc:
        raise TagLibraryError("bad_param", "JSON 解析失败，请检查文件格式") from exc
    return _parse_json_object(obj)


def _resolve_field(raw: str) -> str:
    text = trim_shared(raw)
    return FIELD_ALIASES.get(text, text)


def _parse_delimited(text: str, delimiter: str, require_header: bool) -> dict:
    fmt = "tsv" if delimiter == "\t" else "csv"
    dataset = _new_dataset(fmt)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [row for row in reader if any(str(cell).strip() for cell in row)]
    if not rows:
        _add_error(dataset, "文件为空")
        return dataset
    first = rows[0]
    header = [_resolve_field(cell) for cell in first]
    name_index = header.index("name") if "name" in header else -1
    headerless = False
    if name_index == -1:
        if delimiter == "," and len(first) >= 2 and re.match(r"^\d+$", trim_shared(first[0])):
            headerless = True
        else:
            if require_header:
                raise TagLibraryError("bad_param", "TSV 需要包含 name 列的表头")
            _add_error(dataset, "CSV 缺少 name 列，无法解析")
            return dataset
    seen_names = set()

    def add_row(fields, line_no, indices):
        name = trim_shared(fields[indices["name"]]) if indices["name"] < len(fields) else ""
        if not name:
            if fields:
                _add_error(dataset, f"第 {line_no} 行：缺少 tag name，已跳过")
            return
        if name in seen_names:
            return
        seen_names.add(name)
        id_value = _safe_int(fields[indices["id"]], None) if indices.get("id", -1) >= 0 and indices["id"] < len(fields) else None
        post_count = _safe_int(fields[indices["post_count"]], 0) if indices.get("post_count", -1) >= 0 and indices["post_count"] < len(fields) else 0
        category = _safe_int(fields[indices["category"]], 0) if indices.get("category", -1) >= 0 and indices["category"] < len(fields) else 0
        dataset["tags"].append({
            "id": id_value, "name": name, "post_count": post_count or 0, "category": category or 0,
        })
        if indices.get("translated", -1) >= 0 and indices["translated"] < len(fields):
            translated = trim_shared(fields[indices["translated"]])
        else:
            translated = ""
        if translated:
            cat_value = "general"
            if indices.get("translatedCategory", -1) >= 0 and indices["translatedCategory"] < len(fields):
                cat_value = trim_shared(fields[indices["translatedCategory"]]) or "general"
            def cell(key):
                idx = indices.get(key, -1)
                return fields[idx] if 0 <= idx < len(fields) else None
            normalized, reason = _normalize_translation(
                name,
                translated=translated,
                category=cat_value,
                source=cell("source") or "local",
                character_work=cell("character_work"),
                card_group=cell("card_group"),
                artist_style=cell("artist_style"),
                revision=0,
                decision_id=None,
                split_mode="split_first",
            )
            if normalized is None:
                if reason == "dropped":
                    dataset["dropped_translations"] += 1
            else:
                dataset["translations"].append(normalized)

    if headerless:
        indices = {"id": 0, "name": 1, "post_count": 2, "category": 3, "translated": 4, "translatedCategory": 5}
        for index, fields in enumerate(rows):
            if len(fields) < 2:
                continue
            add_row(fields, index + 1, indices)
        return dataset
    indices = {}
    for col in ("id", "name", "post_count", "category", "translated", "translatedCategory",
                "card_group", "character_work", "artist_style", "source"):
        indices[col] = header.index(col) if col in header else -1
    for index in range(1, len(rows)):
        add_row(rows[index], index + 1, indices)
    return dataset


def parse_text_dataset(text: str, fmt: str = "auto") -> dict:
    clean = text.lstrip("\ufeff")
    if fmt in ("json", "csv", "tsv", "txt"):
        if fmt == "json":
            return parse_json_dataset(clean)
        if fmt == "csv":
            return _parse_delimited(clean, ",", False)
        if fmt == "tsv":
            return _parse_delimited(clean, "\t", True)
        return parse_text_lines(clean)
    stripped = clean.strip()
    if not stripped:
        return parse_text_lines(clean)
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            obj = json.loads(clean)
        except Exception as exc:
            raise TagLibraryError("bad_param", "JSON 解析失败，请检查文件格式") from exc
        return _parse_json_object(obj)
    first_line = next((line for line in clean.splitlines() if line.strip()), "")
    if "\t" in first_line:
        return _parse_delimited(clean, "\t", True)
    if "," in first_line:
        try:
            first = next(csv.reader([first_line]))
        except Exception:
            first = []
        resolved = [_resolve_field(cell) for cell in first]
        if "name" in resolved or "id" in resolved or (
                first and re.match(r"^\d+$", trim_shared(first[0])) and len(first) >= 2):
            return _parse_delimited(clean, ",", False)
    return parse_text_lines(clean)


def parse_text_lines(text: str) -> dict:
    dataset = _new_dataset("txt")
    seen = set()
    for line in text.splitlines():
        name = trim_shared(line)
        if not name or name in seen:
            continue
        seen.add(name)
        dataset["tags"].append({"id": None, "name": name, "post_count": 0, "category": 0})
    return dataset


def _table_names(conn: sqlite3.Connection) -> set:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}


def _table_columns(conn: sqlite3.Connection, table: str) -> list:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def read_tag_database(path: str | Path, *, format_hint: str | None = None) -> dict:
    try:
        conn = dbmod.connect(path, readonly=True)
    except Exception as exc:
        raise TagLibraryError("unsupported_db", "无法打开 SQLite 数据库") from exc
    try:
        tables = _table_names(conn)
        if format_hint == "danbooru-dictionary" or ("danbooru_tags" in tables and "tags" not in tables):
            return _read_danbooru(conn, tables)
        if "tags" in tables and "tag_translations" in tables:
            return _read_qianhui(conn, tables)
        if "danbooru_tags" in tables:
            return _read_danbooru(conn, tables)
        raise TagLibraryError("unsupported_db", "未识别的标签数据库（需要 tags+tag_translations 或 danbooru_tags）")
    except TagLibraryError:
        raise
    except sqlite3.DatabaseError as exc:
        raise TagLibraryError("unsupported_db", "数据库文件无法读取或已损坏，不是有效的 SQLite 标签库") from exc
    finally:
        conn.close()


MAX_DB_ROWS = 1_000_000


def _read_qianhui(conn: sqlite3.Connection, tables: set) -> dict:
    dataset = _new_dataset("qianhui-tags-sqlite")
    tag_cols = set(_table_columns(conn, "tags"))
    if not {"id", "name"}.issubset(tag_cols):
        raise TagLibraryError("unsupported_db", "tags 表缺少必要列")
    post_expr = "post_count" if "post_count" in tag_cols else "0"
    cat_expr = "category" if "category" in tag_cols else "0"
    seen_tags = set()
    for row in conn.execute(f"SELECT id, name, {post_expr}, {cat_expr} FROM tags"):
        if len(dataset["tags"]) >= MAX_DB_ROWS:
            raise TagLibraryError("limit_exceeded", "标签数据库行数超过上限", 413)
        tag_id = _safe_int(row[0], None)
        name = _safe_str(row[1]) if isinstance(row[1], str) else ""
        if tag_id is None or not name:
            continue
        if tag_id in seen_tags:
            continue
        seen_tags.add(tag_id)
        dataset["tags"].append({
            "id": tag_id, "name": name,
            "post_count": _safe_int(row[2], 0) or 0,
            "category": _safe_int(row[3], 0) or 0,
        })
    tr_cols = set(_table_columns(conn, "tag_translations"))
    if not {"tag_name", "translated", "category"}.issubset(tr_cols):
        raise TagLibraryError("unsupported_db", "tag_translations 表缺少必要列")
    wanted = ["tag_name", "translated", "category", "source", "character_work", "card_group",
              "artist_style", "classification_revision", "classification_decision_id"]
    select_cols = [c if c in tr_cols else "NULL" for c in wanted]
    seen_tr = set()
    for row in conn.execute(f"SELECT {', '.join(select_cols)} FROM tag_translations"):
        if len(dataset["translations"]) >= MAX_DB_ROWS:
            raise TagLibraryError("limit_exceeded", "标签译名行数超过上限", 413)
        tag_name = row[0] if isinstance(row[0], str) else ""
        if not tag_name:
            continue
        if tag_name in seen_tr:
            continue
        seen_tr.add(tag_name)
        card_group_raw = row[5] if ("card_group" in tr_cols and row[5] is not None) else None
        normalized, reason = _normalize_translation(
            tag_name,
            translated=row[1],
            category=row[2],
            source=row[3],
            character_work=row[4],
            card_group=card_group_raw if isinstance(card_group_raw, str) else (None if card_group_raw is None else str(card_group_raw)),
            artist_style=row[6],
            revision=row[7],
            decision_id=row[8],
            split_mode="sqlite_legacy",
        )
        if normalized is None:
            if reason == "dropped":
                dataset["dropped_translations"] += 1
            continue
        dataset["translations"].append(normalized)
    if "tag_classification_decisions" in tables:
        cols = set(_table_columns(conn, "tag_classification_decisions"))
        if {"id", "tag_name", "status"}.issubset(cols):
            select = [c if c in cols else "NULL" for c in DECISION_COLUMNS]
            for raw in conn.execute(f"SELECT {', '.join(select)} FROM tag_classification_decisions"):
                if len(dataset["decisions"]) >= MAX_DB_ROWS:
                    raise TagLibraryError("limit_exceeded", "标签裁决行数超过上限", 413)
                row = {DECISION_COLUMNS[i]: raw[i] for i in range(len(DECISION_COLUMNS))}
                decision = _normalize_decision(row)
                if decision is None:
                    _add_error(dataset, "裁决状态或字段不合法，已跳过")
                    continue
                dataset["decisions"].append(decision)
    _read_static_from_conn(conn, dataset, present_tables=tables)
    return dataset


def _read_danbooru(conn: sqlite3.Connection, tables: set) -> dict:
    dataset = _new_dataset("danbooru-dictionary")
    tag_cols = set(_table_columns(conn, "danbooru_tags"))
    if not {"id", "name"}.issubset(tag_cols):
        raise TagLibraryError("unsupported_db", "danbooru_tags 表缺少必要列")
    post_expr = "post_count" if "post_count" in tag_cols else "0"
    cat_expr = "category" if "category" in tag_cols else "0"
    tag_category = {}
    for row in conn.execute(f"SELECT id, name, {post_expr}, {cat_expr} FROM danbooru_tags"):
        if len(dataset["tags"]) >= MAX_DB_ROWS:
            raise TagLibraryError("limit_exceeded", "标签数据库行数超过上限", 413)
        tag_id = _safe_int(row[0], None)
        name = _safe_str(row[1]) if isinstance(row[1], str) else ""
        if tag_id is None or not name:
            continue
        category = _safe_int(row[3], 0) or 0
        tag_category[name] = category
        dataset["tags"].append({
            "id": tag_id, "name": name,
            "post_count": _safe_int(row[2], 0) or 0, "category": category,
        })
    if "danbooru_tag_localizations" in tables:
        loc_cols = set(_table_columns(conn, "danbooru_tag_localizations"))
        required = {"tag_name", "label", "kind", "source", "confidence", "manual"}
        if required.issubset(loc_cols):
            seen = set()
            sql = (
                "SELECT tag_name, label, kind, source, confidence, manual FROM danbooru_tag_localizations "
                "WHERE locale IN ('zh-CN', 'zh', 'zh-TW') ORDER BY tag_name, manual DESC, "
                "CASE kind WHEN 'primary' THEN 0 WHEN 'alias' THEN 1 ELSE 2 END, confidence DESC"
            )
            for tag_name, label, _kind, source, _confidence, _manual in conn.execute(sql):
                if len(dataset["translations"]) >= MAX_DB_ROWS:
                    raise TagLibraryError("limit_exceeded", "标签译名行数超过上限", 413)
                if not isinstance(tag_name, str) or not isinstance(label, str) or not label.strip():
                    continue
                if tag_name in seen:
                    continue
                seen.add(tag_name)
                numeric = tag_category.get(tag_name, 0)
                cat_key = taxonomy.CATEGORY_KEY_MAP.get(numeric, "general")
                normalized, reason = _normalize_translation(
                    tag_name,
                    translated=label,
                    category=cat_key,
                    source="ai" if source == "ai" else "local",
                    character_work=None,
                    card_group=None,
                    artist_style=None,
                    revision=0,
                    decision_id=None,
                    split_mode="split_first",
                )
                if normalized is None:
                    if reason == "dropped":
                        dataset["dropped_translations"] += 1
                    continue
                dataset["translations"].append(normalized)
    return dataset


def _read_static_from_conn(conn: sqlite3.Connection, dataset: dict, *, present_tables):
    static = {}
    complete = True
    for table, cols in dbmod.STATIC_TABLES.items():
        if table not in present_tables:
            complete = False
            continue
        existing = set(_table_columns(conn, table))
        if not set(cols).issubset(existing):
            complete = False
            continue
        rows = conn.execute(f"SELECT {', '.join(cols)} FROM {table}").fetchall()
        static[table] = [tuple(row) for row in rows]
    dataset["static"] = static
    dataset["static_complete"] = complete and len(static) == len(dbmod.STATIC_TABLES)


def probe_db_tables(path: str | Path) -> dict:
    try:
        conn = dbmod.connect(path, readonly=True)
    except Exception:
        return {}
    try:
        tables = _table_names(conn)
        if "tags" in tables and "tag_translations" in tables:
            return {"format": "qianhui-tags-sqlite"}
        if "danbooru_tags" in tables:
            return {"format": "danbooru-dictionary"}
        return {}
    except sqlite3.DatabaseError:
        return {}
    finally:
        conn.close()


def assign_synthetic_ids(dataset: dict, next_id: int) -> int:
    existing_ids = {tag["id"] for tag in dataset["tags"] if isinstance(tag.get("id"), int)}
    used = set()
    for tag in dataset["tags"]:
        if isinstance(tag.get("id"), int):
            if tag["id"] in used:
                tag["id"] = None
            else:
                used.add(tag["id"])
    for tag in dataset["tags"]:
        if tag.get("id") is None:
            while next_id in used:
                next_id += 1
            tag["id"] = next_id
            used.add(next_id)
            next_id += 1
    return next_id


def next_synthetic_id(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT MAX(id) FROM tags").fetchone()
    max_id = int(row[0]) if row and row[0] is not None else 0
    stored = dbmod.read_metadata(conn, "next_synthetic_tag_id")
    try:
        stored_value = int(stored) if stored is not None else 0
    except (TypeError, ValueError):
        stored_value = 0
    return max(max_id + 1, stored_value, 1)


def _chunks(items, size=500):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def compute_stats(conn: sqlite3.Connection, dataset: dict, mode: str) -> dict:
    tags = dataset["tags"]
    translations = dataset["translations"]
    decisions = dataset["decisions"]
    if mode == "replace":
        new_tags, skipped_tags = len(tags), 0
        new_translations, skipped_translations = len(translations), 0
        new_decisions, skipped_decisions = len(decisions), 0
    else:
        tag_ids = [tag["id"] for tag in tags]
        existing_tags = set()
        for chunk in _chunks(tag_ids):
            placeholders = ",".join("?" for _ in chunk)
            existing_tags.update(int(r[0]) for r in conn.execute(
                f"SELECT id FROM tags WHERE id IN ({placeholders})", tuple(chunk)).fetchall())
        skipped_tags = sum(1 for value in tag_ids if value in existing_tags)
        new_tags = len(tag_ids) - skipped_tags
        tr_names = [item["tag_name"] for item in translations]
        existing_tr = set()
        for chunk in _chunks(tr_names):
            placeholders = ",".join("?" for _ in chunk)
            existing_tr.update(r[0] for r in conn.execute(
                f"SELECT tag_name FROM tag_translations WHERE tag_name IN ({placeholders})", tuple(chunk)).fetchall())
        skipped_translations = sum(1 for value in tr_names if value in existing_tr)
        new_translations = len(tr_names) - skipped_translations
        decision_ids = [item["id"] for item in decisions]
        existing_decisions = set()
        for chunk in _chunks(decision_ids):
            placeholders = ",".join("?" for _ in chunk)
            existing_decisions.update(r[0] for r in conn.execute(
                f"SELECT id FROM tag_classification_decisions WHERE id IN ({placeholders})", tuple(chunk)).fetchall())
        skipped_decisions = sum(1 for value in decision_ids if value in existing_decisions)
        new_decisions = len(decision_ids) - skipped_decisions
    return {
        "tags_processed": len(tags),
        "new_tags": new_tags,
        "skipped_tags": skipped_tags,
        "translations_processed": len(translations),
        "new_translations": new_translations,
        "skipped_translations": skipped_translations,
        "dropped_translations": int(dataset.get("dropped_translations") or 0),
        "decisions_processed": len(decisions),
        "new_decisions": new_decisions,
        "skipped_decisions": skipped_decisions,
        "static_tables": sorted(dataset.get("static", {}).keys()),
        "static_complete": bool(dataset.get("static_complete")),
    }


def _insert_tags(conn: sqlite3.Connection, tags: list, *, replace: bool) -> None:
    if replace:
        sql = ("INSERT INTO tags (id, name, post_count, category) VALUES (?, ?, ?, ?) "
               "ON CONFLICT(id) DO UPDATE SET name = excluded.name, post_count = excluded.post_count, "
               "category = excluded.category")
    else:
        sql = ("INSERT INTO tags (id, name, post_count, category) VALUES (?, ?, ?, ?) "
               "ON CONFLICT(id) DO UPDATE SET name = excluded.name, post_count = excluded.post_count, "
               "category = excluded.category")
    conn.executemany(sql, [(tag["id"], tag["name"], tag["post_count"], tag["category"]) for tag in tags])


def _insert_translations(conn: sqlite3.Connection, translations: list, *, replace: bool) -> None:
    cols = TRANSLATION_COLUMNS
    if replace:
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols if c != "tag_name")
        sql = (f"INSERT INTO tag_translations ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)}) "
               f"ON CONFLICT(tag_name) DO UPDATE SET {updates}")
    else:
        sql = (f"INSERT INTO tag_translations ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)}) "
               "ON CONFLICT(tag_name) DO NOTHING")
    conn.executemany(sql, [tuple(item.get(c) for c in cols) for item in translations])


def _insert_decisions(conn: sqlite3.Connection, decisions: list, *, replace: bool) -> None:
    cols = DECISION_COLUMNS
    if replace:
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols if c != "id")
        sql = (f"INSERT INTO tag_classification_decisions ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)}) "
               f"ON CONFLICT(id) DO UPDATE SET {updates}")
    else:
        sql = (f"INSERT OR IGNORE INTO tag_classification_decisions ({','.join(cols)}) "
               f"VALUES ({','.join('?' for _ in cols)})")
    conn.executemany(sql, [tuple(item.get(c) for c in cols) for item in decisions])


def _apply_seed_ignore(conn: sqlite3.Connection) -> None:
    seed_rows = dbmod.seed_static_rows(taxonomy.seed_data())
    for table in dbmod.STATIC_TABLES:
        dbmod.insert_static_rows(conn, table, seed_rows[table], mode="ignore")


def apply_merge(conn: sqlite3.Connection, dataset: dict, *, progress=None, cancel=None) -> dict:
    stats = compute_stats(conn, dataset, "merge")
    tags = dataset["tags"]
    translations = dataset["translations"]
    decisions = dataset["decisions"]
    for table, rows in (dataset.get("static") or {}).items():
        if table in dbmod.STATIC_TABLES:
            dbmod.insert_static_rows(conn, table, rows, mode="upsert")
    dbmod.cleanup_known_static(conn)
    total = max(1, len(tags) + len(translations) + len(decisions))
    processed = 0
    for chunk in _chunks(tags):
        if cancel and cancel():
            raise _Cancelled()
        _insert_tags(conn, chunk, replace=False)
        processed += len(chunk)
        if progress:
            progress("writing", processed, total)
    for chunk in _chunks(translations):
        if cancel and cancel():
            raise _Cancelled()
        _insert_translations(conn, chunk, replace=False)
        processed += len(chunk)
        if progress:
            progress("writing", processed, total)
    for chunk in _chunks(decisions):
        if cancel and cancel():
            raise _Cancelled()
        _insert_decisions(conn, chunk, replace=False)
        processed += len(chunk)
        if progress:
            progress("writing", processed, total)
    if progress:
        progress("indexing", total, total)
    dbmod.rebuild_fts(conn)
    dbmod.write_metadata(conn, "next_synthetic_tag_id", next_synthetic_id(conn))
    dbmod.touch_indexed(conn)
    dbmod.bump_data_revision(conn)
    return stats


def apply_replace(conn: sqlite3.Connection, dataset: dict, *, progress=None, cancel=None) -> dict:
    stats = compute_stats(conn, dataset, "replace")
    dbmod.replace_clear(conn)
    if dataset.get("static_complete"):
        for table, rows in (dataset.get("static") or {}).items():
            if table in dbmod.STATIC_TABLES:
                dbmod.insert_static_rows(conn, table, rows, mode="upsert")
        dbmod.cleanup_known_static(conn)
        _apply_seed_ignore(conn)
    else:
        dbmod.apply_seed_static(conn)
        for table, rows in (dataset.get("static") or {}).items():
            if table in dbmod.STATIC_TABLES:
                dbmod.insert_static_rows(conn, table, rows, mode="upsert")
    dbmod.write_metadata(conn, dbmod.SEED_VERSION_KEY, dbmod.SEED_VERSION)
    tags = dataset["tags"]
    translations = dataset["translations"]
    decisions = dataset["decisions"]
    total = max(1, len(tags) + len(translations) + len(decisions))
    processed = 0
    for chunk in _chunks(tags):
        if cancel and cancel():
            raise _Cancelled()
        _insert_tags(conn, chunk, replace=True)
        processed += len(chunk)
        if progress:
            progress("writing", processed, total)
    for chunk in _chunks(translations):
        if cancel and cancel():
            raise _Cancelled()
        _insert_translations(conn, chunk, replace=True)
        processed += len(chunk)
        if progress:
            progress("writing", processed, total)
    for chunk in _chunks(decisions):
        if cancel and cancel():
            raise _Cancelled()
        _insert_decisions(conn, chunk, replace=True)
        processed += len(chunk)
        if progress:
            progress("writing", processed, total)
    if progress:
        progress("indexing", total, total)
    dbmod.rebuild_fts(conn)
    dbmod.write_metadata(conn, "next_synthetic_tag_id", next_synthetic_id(conn))
    dbmod.touch_indexed(conn)
    dbmod.bump_data_revision(conn)
    return stats


class _Cancelled(Exception):
    pass


CancelledError = _Cancelled
