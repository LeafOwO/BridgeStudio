"""导入解析：JSON / JSONL / HTML 数据块 / 空行文本 / slots.json。

原则：
- HTML 只提取 `<script type="application/json">` 数据块，绝不执行脚本；
- 只认白名单键名（scenes/items/entries/text/prompt/caption/content/value...），
  避免把导出文件里的元数据当正文；
- 一切限制在解析阶段检查，超限明确报 LIMIT_EXCEEDED。
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable

from .errors import E_BAD_IMPORT, E_LIMIT, TerminalCoreError
from .normalize import normalize_newlines, prepare_body

MAX_IMPORT_ENTRIES = 20_000
MAX_IMPORT_BYTES = 8 * 1024 * 1024
SLOTS_SCHEMA_VERSION = 1

_ARRAY_KEYS = (
    "scenes",
    "items",
    "entries",
    "prompts",
    "texts",
    "manual",
    "custom",
    "data",
    "list",
)
_TEXT_KEYS = ("text", "prompt", "caption", "content", "value", "p")

_SCRIPT = re.compile(
    r"<script\b[^>]*\btype\s*=\s*([\"'])application/json\1[^>]*>(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_SAFE_NAME = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")


def detect_kind(raw: str, filename: str = "") -> str:
    """返回 html / json / jsonl / text。显式后缀优先，其次看内容首字符。"""
    name = (filename or "").lower()
    if name.endswith((".html", ".htm")):
        return "html"
    if name.endswith(".json"):
        return "json"
    if name.endswith((".jsonl", ".ndjson")):
        return "jsonl"
    if name.endswith((".txt", ".md")):
        return "text"
    stripped = raw.lstrip()
    if stripped.startswith("<"):
        return "html"
    if stripped.startswith(("[", "{")):
        return "json"
    return "text"


def _walk_json(obj: Any, out: list[str], depth: int = 0) -> None:
    if depth > 8:
        raise TerminalCoreError(E_BAD_IMPORT, "JSON 嵌套过深")
    if isinstance(obj, str):
        out.append(obj)
        return
    if isinstance(obj, list):
        for item in obj:
            _walk_json(item, out, depth + 1)
        return
    if isinstance(obj, dict):
        for key in _TEXT_KEYS:
            val = obj.get(key)
            if isinstance(val, str):
                out.append(val)
                return
        for key in _ARRAY_KEYS:
            if key in obj:
                _walk_json(obj[key], out, depth + 1)
                return
        return
    # 数字 / bool / null：忽略


def _parse_json_document(text: str, out: list[str]) -> None:
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise TerminalCoreError(E_BAD_IMPORT, f"JSON 解析失败：{exc}") from exc
    except RecursionError:
        raise TerminalCoreError(E_BAD_IMPORT, "JSON 嵌套过深") from None
    _walk_json(obj, out)


def _entries_from_html(raw: str) -> list[str]:
    out: list[str] = []
    blocks = []
    for index, match in enumerate(_SCRIPT.finditer(raw)):
        if index >= 500:
            raise TerminalCoreError(E_LIMIT, "HTML 数据块过多（上限 500）")
        blocks.append(match.groups())
    if not blocks:
        raise TerminalCoreError(E_BAD_IMPORT, "HTML 里没有 application/json 数据块")
    parsed = 0
    for _quote, body in blocks:
        try:
            obj = json.loads(body)
        except json.JSONDecodeError:
            continue  # 页面里其它 JSON 块解析失败不影响白名单块
        except RecursionError:
            continue
        parsed += 1
        _walk_json(obj, out)
    if parsed == 0:
        raise TerminalCoreError(E_BAD_IMPORT, "HTML 数据块都不是合法 JSON")
    return out


def _entries_from_jsonl(raw: str) -> list[str]:
    out: list[str] = []
    for lineno, line in enumerate(raw.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        if line.startswith(("[", "{")):
            try:
                _walk_json(json.loads(line), out)
            except json.JSONDecodeError as exc:
                raise TerminalCoreError(E_BAD_IMPORT, f"JSONL 第 {lineno} 行解析失败：{exc}") from exc
            except RecursionError:
                raise TerminalCoreError(E_BAD_IMPORT, f"JSONL 第 {lineno} 行嵌套过深") from None
        else:
            out.append(line)
    return out


def _entries_from_text(raw: str) -> list[str]:
    """空行分隔的文本卷。先统一换行，CRLF / CR-only 文件同样按空行切分。"""
    cleaned = normalize_newlines(raw)
    return [block for block in re.split(r"\n[^\S\n]*\n", cleaned)]


def extract_entries(
    kind: str,
    raw: str,
    *,
    max_entries: int = MAX_IMPORT_ENTRIES,
    max_bytes: int = MAX_IMPORT_BYTES,
) -> list[str]:
    """解析成正文列表（已 prepare_body，去空、保留顺序，未去重）。"""
    if not isinstance(raw, str):
        raise TerminalCoreError(E_BAD_IMPORT, "导入内容必须是字符串")
    if len(raw.encode("utf-8")) > max_bytes:
        raise TerminalCoreError(E_LIMIT, f"导入文件过大（上限 {max_bytes // 1024 // 1024} MB）")

    kind = (kind or "text").lower()
    if kind == "html":
        items = _entries_from_html(raw)
    elif kind == "json":
        items = []
        _parse_json_document(raw, items)
    elif kind == "jsonl":
        items = _entries_from_jsonl(raw)
    elif kind == "text":
        items = _entries_from_text(raw)
    else:
        raise TerminalCoreError(E_BAD_IMPORT, f"不支持的导入类型：{kind}")

    out: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        body = prepare_body(item)
        if body:
            out.append(body)
            if len(out) > max_entries:
                raise TerminalCoreError(E_LIMIT, f"条目数超过上限 {max_entries}")
    if not out:
        raise TerminalCoreError(E_BAD_IMPORT, "没有解析到任何条目")
    return out


def flatten_import_payload(payload: Any) -> list[str]:
    """已经解析成对象的导入（前端 JSON 直传）。"""
    out: list[str] = []
    _walk_json(payload, out)
    items = [prepare_body(x) for x in out if isinstance(x, str)]
    items = [x for x in items if x]
    if not items:
        raise TerminalCoreError(E_BAD_IMPORT, "payload 里没有条目")
    if len(items) > MAX_IMPORT_ENTRIES:
        raise TerminalCoreError(E_LIMIT, f"条目数超过上限 {MAX_IMPORT_ENTRIES}")
    return items


def normalize_slots(obj: Any) -> dict:
    """校验并复制 slots 结构；支持无 profiles 的旧形态（包成 default）。"""
    if not isinstance(obj, dict):
        raise TerminalCoreError(E_BAD_IMPORT, "slots 必须是 JSON 对象")
    raw_version = obj.get("schema_version")
    if raw_version is not None:
        if isinstance(raw_version, bool):
            raise TerminalCoreError(E_BAD_IMPORT, "slots.schema_version 非法")
        try:
            version = int(raw_version)
        except (TypeError, ValueError):
            raise TerminalCoreError(E_BAD_IMPORT, "slots.schema_version 非法")
        if version > SLOTS_SCHEMA_VERSION:
            raise TerminalCoreError(
                "SCHEMA_UNSUPPORTED",
                f"slots schema_version={version} 高于支持的 {SLOTS_SCHEMA_VERSION}",
                http=500,
            )
    raw_profiles = obj.get("profiles")
    if raw_profiles is None:
        # 旧形态：{slot: [候选]}；确保不是混进来的其它字段
        if any(k in obj for k in ("schema_version", "profiles")):
            raise TerminalCoreError(E_BAD_IMPORT, "slots 缺少 profiles")
        raw_profiles = {"default": {k: v for k, v in obj.items() if k != "schema_version"}}
    if not isinstance(raw_profiles, dict):
        raise TerminalCoreError(E_BAD_IMPORT, "slots.profiles 必须是对象")
    if len(raw_profiles) > 20:
        raise TerminalCoreError(E_LIMIT, "槽位 profile 过多（上限 20）")

    profiles: dict[str, dict] = {}
    for pname, slots in raw_profiles.items():
        if not isinstance(pname, str) or not _SAFE_NAME.match(pname):
            raise TerminalCoreError(E_BAD_IMPORT, f"profile 名称不合法：{pname!r}")
        if not isinstance(slots, dict):
            raise TerminalCoreError(E_BAD_IMPORT, f"profile {pname} 必须是对象")
        if len(slots) > 100:
            raise TerminalCoreError(E_LIMIT, f"profile {pname} 槽位过多（上限 100）")
        clean: dict[str, list[str]] = {}
        for sname, cands in slots.items():
            if not isinstance(sname, str) or not _SAFE_NAME.match(sname):
                raise TerminalCoreError(E_BAD_IMPORT, f"槽位名不合法：{sname!r}")
            if not isinstance(cands, list):
                raise TerminalCoreError(E_BAD_IMPORT, f"槽位 {sname} 的候选必须是数组")
            if len(cands) > 100:
                raise TerminalCoreError(E_LIMIT, f"槽位 {sname} 候选过多（上限 100）")
            vals: list[str] = []
            for c in cands:
                if not isinstance(c, str):
                    raise TerminalCoreError(E_BAD_IMPORT, f"槽位 {sname} 候选必须是字符串")
                c = c.strip()
                if not c:
                    continue
                if len(c) > 500:
                    raise TerminalCoreError(E_LIMIT, f"槽位 {sname} 候选过长（上限 500）")
                vals.append(c)
            clean[sname] = vals
        profiles[pname] = clean
    return {"schema_version": SLOTS_SCHEMA_VERSION, "profiles": profiles}


def iter_entry_bodies(items: Iterable[str]) -> Iterable[str]:
    for item in items:
        body = prepare_body(item)
        if body:
            yield body
