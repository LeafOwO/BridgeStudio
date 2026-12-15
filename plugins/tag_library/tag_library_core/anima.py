"""Anima 外部词库本地数据包：clean-room 解析、规范化、脱敏与限额。"""
from __future__ import annotations

import hashlib
import json
import re
import time

from .errors import TagLibraryError, respond_data
from .text import sanitize_generated_by, safe_basename, trim_shared

ANIMA_SCHEMA_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*/pools@\d+$")
ANIMA_MAX_OPTIONS = 5000
ANIMA_MAX_INPUT_BYTES = 4 * 1024 * 1024
ANIMA_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
ANIMA_MAX_SECTIONS = 100
ANIMA_MAX_FIELDS = 500
ANIMA_MAX_CANON_ENTRIES = 200
ANIMA_MAX_CANON_VALUE = 2000
_PATH_FORBIDDEN_RE = re.compile(r"[\\/:]")


def get_schema(obj) -> str | None:
    if not isinstance(obj, dict):
        return None
    meta = obj.get("_meta")
    if isinstance(meta, dict) and isinstance(meta.get("schema"), str):
        return meta["schema"].strip()
    if isinstance(obj.get("schema"), str):
        return obj["schema"].strip()
    return None


def looks_like_anima(obj) -> bool:
    if not isinstance(obj, dict):
        return False
    schema = get_schema(obj)
    if not schema or not ANIMA_SCHEMA_RE.match(schema):
        return False
    if not isinstance(obj.get("sections"), list):
        return False
    if "canon" in obj and not isinstance(obj.get("canon"), dict):
        return False
    return True


def _expand_canon(entry: dict, known_keys) -> str:
    tokens = []
    seen = set()

    def add_value(value):
        for piece in str(value).split(","):
            piece = trim_shared(piece).lower()
            if piece and piece not in seen:
                seen.add(piece)
                tokens.append(piece)

    for key, value in entry.items():
        if key == "n_canon":
            continue
        if key not in known_keys:
            continue
        if not isinstance(value, str):
            continue
        if not value.strip():
            continue
        add_value(value)
    return ", ".join(tokens)


def _sanitize_source_counters(meta) -> dict:
    if not isinstance(meta, dict):
        return {}
    counters = meta.get("counters")
    if not isinstance(counters, dict):
        return {}
    out = {}
    for key, value in counters.items():
        if len(out) >= 50:
            break
        if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool):
            out[key] = value
    return out


def _sanitize_meta(meta, filename: str | None, schema: str, raw_bytes: bytes) -> dict:
    source_file = ""
    if isinstance(meta, dict):
        candidate = meta.get("source_file")
        if isinstance(candidate, str) and candidate.strip():
            source_file = safe_basename(candidate)
    if not source_file and isinstance(filename, str) and filename.strip():
        source_file = safe_basename(filename)
    if len(source_file) > 200:
        source_file = source_file[:200]
    generated_by = sanitize_generated_by(meta.get("generated_by") if isinstance(meta, dict) else None)
    out = {
        "schema": schema,
        "source_file": source_file,
        "source_sha256": hashlib.sha256(raw_bytes).hexdigest(),
    }
    if isinstance(meta, dict):
        meta_hash = meta.get("source_sha256")
        if isinstance(meta_hash, str) and re.fullmatch(r"[0-9a-fA-F]{32,128}", meta_hash):
            out["source_meta_sha256"] = meta_hash
    out["generated_by"] = generated_by
    out["source_counters"] = _sanitize_source_counters(meta)
    return out


def parse_anima_payload(obj, raw_bytes: bytes, filename: str | None = None,
                         *, imported_at: int | None = None) -> dict:
    if not isinstance(obj, dict):
        raise TagLibraryError("bad_param", "Anima 词库必须是 JSON 对象")
    schema = get_schema(obj)
    if not schema or not ANIMA_SCHEMA_RE.match(schema):
        raise TagLibraryError("bad_param", "Anima 词库缺少有效的 schema（形如 anima-wardrobe-v4/pools@1）")
    canon_raw = {}
    if "canon" in obj:
        if not isinstance(obj["canon"], dict):
            raise TagLibraryError("bad_param", "Anima 词库 canon 必须为对象")
        canon_raw = obj["canon"]
        if len(canon_raw) > ANIMA_MAX_CANON_ENTRIES:
            raise TagLibraryError("bad_param", "Anima 词库 canon 条目过多")
        for key, value in canon_raw.items():
            if not isinstance(key, str) or not isinstance(value, dict):
                raise TagLibraryError("bad_param", "Anima 词库 canon 结构不合法")
            for sub_key, sub_value in value.items():
                if not isinstance(sub_key, str) or not isinstance(sub_value, str) or len(sub_value) > ANIMA_MAX_CANON_VALUE:
                    raise TagLibraryError("bad_param", "Anima 词库 canon 值不合法")
    sections_raw = obj.get("sections")
    if not isinstance(sections_raw, list) or not (1 <= len(sections_raw) <= ANIMA_MAX_SECTIONS):
        raise TagLibraryError("bad_param", "Anima 词库 sections 必须为非空列表（1..100）")
    errors: list[str] = []
    warnings: list[dict] = []
    known_field_keys = set()
    for raw_section in sections_raw:
        if not isinstance(raw_section, dict):
            continue
        raw_fields = raw_section.get("fields")
        if not isinstance(raw_fields, list):
            continue
        for raw_field in raw_fields:
            if isinstance(raw_field, dict) and isinstance(raw_field.get("key"), str):
                raw_key = trim_shared(raw_field.get("key"))
                if raw_key:
                    known_field_keys.add(raw_key)
    normalized_sections = []
    total_fields = 0
    total_options = 0
    empty_options = 0
    for section_index, section in enumerate(sections_raw):
        if not isinstance(section, dict):
            if len(errors) < 20:
                errors.append(f"第 {section_index + 1} 段不是对象，已跳过")
            continue
        section_id = trim_shared(section.get("id")) if isinstance(section.get("id"), str) else ""
        title = trim_shared(section.get("title")) if isinstance(section.get("title"), str) else ""
        if not section_id or not title or len(section_id) > 200 or len(title) > 200:
            if len(errors) < 20:
                errors.append(f"第 {section_index + 1} 段缺少合法 id/title，已跳过")
            continue
        fields_raw = section.get("fields")
        if not isinstance(fields_raw, list) or not (1 <= len(fields_raw) <= ANIMA_MAX_FIELDS):
            if len(errors) < 20:
                errors.append(f"段 {section_id} 缺少合法 fields，已跳过")
            continue
        cls = section.get("cls") if isinstance(section.get("cls"), str) else ""
        if len(cls) > 200:
            cls = cls[:200]
        normalized_fields = []
        for field_index, field in enumerate(fields_raw):
            if not isinstance(field, dict):
                if len(errors) < 20:
                    errors.append(f"段 {section_id} 第 {field_index + 1} 个字段不是对象，已跳过")
                continue
            key = trim_shared(field.get("key")) if isinstance(field.get("key"), str) else ""
            lab = trim_shared(field.get("lab")) if isinstance(field.get("lab"), str) else ""
            if not key or not lab or len(key) > 200 or len(lab) > 200:
                if len(errors) < 20:
                    errors.append(f"段 {section_id} 第 {field_index + 1} 个字段缺少合法 key/lab，已跳过")
                continue
            raw_type = field.get("type")
            if raw_type in ("select", "preset", "text"):
                ftype = raw_type
            else:
                ftype = "text"
                if len(warnings) < 20:
                    warnings.append({
                        "code": "unknown_type", "section_id": section_id,
                        "field_key": key, "type": raw_type if isinstance(raw_type, str) else "",
                    })
            req = bool(field.get("req", False))
            tail = bool(field.get("tail", False))
            opts_raw = field.get("opts") if isinstance(field.get("opts"), list) else []
            options = []
            if ftype in ("select", "preset"):
                for opt_index, opt in enumerate(opts_raw):
                    if not isinstance(opt, (list, tuple)) or len(opt) < 2:
                        if len(errors) < 20:
                            errors.append(f"段 {section_id} 字段 {key} 第 {opt_index + 1} 个选项结构不合法，已跳过")
                        continue
                    raw_label, raw_value = opt[0], opt[1]
                    if not isinstance(raw_label, str) or not isinstance(raw_value, str):
                        if len(errors) < 20:
                            errors.append(f"段 {section_id} 字段 {key} 第 {opt_index + 1} 个选项类型不合法，已跳过")
                        continue
                    label = trim_shared(raw_label)
                    value = trim_shared(raw_value)
                    if not label or len(label) > 512 or len(value) > 512:
                        if len(errors) < 20:
                            errors.append(f"段 {section_id} 字段 {key} 第 {opt_index + 1} 个选项超长或为空，已跳过")
                        continue
                    if total_options + 1 > ANIMA_MAX_OPTIONS:
                        raise TagLibraryError("limit_exceeded", "Anima 词库选项数超过上限 5000", 413)
                    if ftype == "select":
                        item = {"label": label, "value": value}
                        if value == "":
                            item["placeholder"] = True
                            empty_options += 1
                        options.append(item)
                        total_options += 1
                    else:
                        if value == "":
                            item = {"label": label, "value": "", "raw": "", "placeholder": True}
                            empty_options += 1
                        else:
                            entry = canon_raw.get(value) if isinstance(canon_raw, dict) else None
                            if isinstance(entry, dict):
                                item = {"label": label, "value": _expand_canon(entry, known_field_keys), "raw": value}
                            else:
                                item = {"label": label, "value": value, "raw": value, "preset_missing": True}
                                if len(warnings) < 20:
                                    warnings.append({
                                        "code": "preset_missing",
                                        "section_id": section_id,
                                        "field_key": key,
                                        "label": label,
                                    })
                        options.append(item)
                        total_options += 1
            normalized_fields.append({
                "key": key, "lab": lab, "type": ftype, "req": req, "tail": tail, "options": options,
            })
            total_fields += 1
        if not normalized_fields:
            if len(errors) < 20:
                errors.append(f"段 {section_id} 没有合法字段，已跳过")
            continue
        normalized_sections.append({"id": section_id, "title": title, "cls": cls, "fields": normalized_fields})
    if not normalized_sections:
        raise TagLibraryError("bad_param", "Anima 词库没有任何合法 section")
    counters = {
        "sections": len(normalized_sections),
        "fields": total_fields,
        "options": total_options,
        "empty_options": empty_options,
        "canon_presets": len(canon_raw),
    }
    imported_at_ms = int(imported_at if imported_at is not None else time.time() * 1000)
    meta = _sanitize_meta(obj.get("_meta"), filename, schema, raw_bytes)
    meta["counters"] = counters
    meta["imported_at"] = imported_at_ms
    data = {"schema": schema, "sections": normalized_sections, "canon": canon_raw}
    view = build_anima_view(meta, data)
    check_response_limit(view)
    return {
        "schema": schema,
        "meta": meta,
        "data": data,
        "view": view,
        "counters": counters,
        "errors": errors[:20],
        "warnings": warnings[:20],
        "canon_count": len(canon_raw),
    }


def build_anima_view(meta: dict, data: dict) -> dict:
    sections = data.get("sections") if isinstance(data, dict) else []
    canon = data.get("canon") if isinstance(data, dict) else {}
    ordered_meta = {
        "schema": meta.get("schema", ""),
        "source_file": meta.get("source_file", ""),
        "source_sha256": meta.get("source_sha256", ""),
    }
    if "source_meta_sha256" in meta:
        ordered_meta["source_meta_sha256"] = meta["source_meta_sha256"]
    ordered_meta["generated_by"] = meta.get("generated_by", "")
    ordered_meta["counters"] = meta.get("counters") or {}
    ordered_meta["source_counters"] = meta.get("source_counters") or {}
    ordered_meta["imported_at"] = meta.get("imported_at", 0)
    return {
        "imported": True,
        "meta": ordered_meta,
        "sections": sections,
        "canon_count": len(canon) if isinstance(canon, dict) else 0,
    }


def empty_view() -> dict:
    return {"imported": False, "meta": None, "sections": [], "canon_count": 0}


def response_size_ok(view: dict) -> bool:
    return len(respond_data(view)[2]) <= ANIMA_MAX_RESPONSE_BYTES


def check_response_limit(view: dict) -> None:
    if not response_size_ok(view):
        raise TagLibraryError("limit_exceeded", "Anima 词库过大，超过响应上限 4MiB", 413)


def parse_raw_bytes(raw: bytes, filename: str | None = None, *, imported_at: int | None = None) -> dict:
    if len(raw) > ANIMA_MAX_INPUT_BYTES:
        raise TagLibraryError("limit_exceeded", "Anima 词库输入超过 4MB", 413)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise TagLibraryError("bad_param", "Anima 词库不是合法 UTF-8 文本") from exc
    try:
        obj = json.loads(text)
    except Exception as exc:
        raise TagLibraryError("bad_param", "Anima 词库不是合法 JSON") from exc
    return parse_anima_payload(obj, raw, filename, imported_at=imported_at)


def load_stored_view(meta_json: str, data_json: str) -> dict:
    try:
        meta = json.loads(meta_json)
        data = json.loads(data_json)
    except Exception as exc:
        raise TagLibraryError("internal_error", "Anima 词库存储损坏", 500) from exc
    if not isinstance(meta, dict) or not isinstance(data, dict):
        raise TagLibraryError("internal_error", "Anima 词库存储损坏", 500)
    view = build_anima_view(meta, data)
    check_response_limit(view)
    return view
