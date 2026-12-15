"""抽取器终端存储 · 查询域：筛选、分页、多库列表、正文读取与槽位渲染。"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any
from .errors import (
    E_BAD_IMPORT,
    E_BAD_PARAM,
    E_BAD_PATH,
    E_CONFLICT,
    E_DATA_CORRUPT,
    E_EMPTY,
    E_ENTRY_NOT_FOUND,
    E_LIBRARY_NOT_FOUND,
    E_LIMIT,
    E_NOT_FOUND,
    E_SCHEMA,
    E_TOO_LONG,
    E_WRITE_FAILED,
    TerminalCoreError,
)
from .importers import (
    MAX_IMPORT_BYTES,
    MAX_IMPORT_ENTRIES,
    detect_kind,
    extract_entries,
    flatten_import_payload,
    normalize_slots,
)
from .jsonio import (
    FileLock,
    append_line,
    atomic_write_json,
    atomic_write_text,
    ensure_dir,
    read_json,
    write_probe,
)
from .normalize import (
    ID_SCHEME_VERSION,
    entry_id,
    has_blank_line,
    new_import_id,
    new_library_id,
    normalize_text,
    prepare_body,
    text_digest,
)
from .render import (
    MAX_TEXT,
    render_entry,
    validate_prompt,
)

from .store_core import (
    DEFAULT_PAGE,
    _page_limit,
)

class StoreSearchMixin:
    def _filtered_entries(self, item: dict, favs: set[str], favorite=None, query=None) -> list[dict]:
        rows = item["entries"]
        if favorite is not None:
            rows = [r for r in rows if (r["id"] in favs) == bool(favorite)]
        if not query:
            return rows
        needle = normalize_text(str(query))
        if not needle:
            return rows
        lib = item["meta"]
        directory = self._library_dir(lib)
        matched_ids: set[str] = set()
        by_jsonl: dict[str, dict[int, list[dict]]] = {}
        by_volume: dict[str, dict[int, list[dict]]] = {}
        fallback: list[dict] = []
        for row in rows:
            loc = row.get("loc") or {}
            kind, file = loc.get("type"), str(loc.get("file") or "")
            try:
                index = int(loc.get("line") if kind == "jsonl" else loc.get("block"))
            except (TypeError, ValueError):
                index = -1
            if kind == "jsonl" and file and index >= 0:
                by_jsonl.setdefault(file, {}).setdefault(index, []).append(row)
            elif kind == "volume" and file and index >= 0:
                by_volume.setdefault(file, {}).setdefault(index, []).append(row)
            else:
                fallback.append(row)
        # JSONL：每个文件只顺序读一遍，不再对每条记录从第 0 行重开。
        for name, needed in by_jsonl.items():
            fp = directory / name
            try:
                found: dict[int, bool] = {}
                with open(fp, "r", encoding="utf-8-sig") as fh:
                    for lineno, line in enumerate(fh):
                        targets = needed.get(lineno)
                        if targets is None:
                            continue
                        if not line.strip():
                            found[lineno] = False
                            continue
                        obj = json.loads(line)
                        body = obj if isinstance(obj, str) else obj.get("text")
                        found[lineno] = (isinstance(body, str) and
                                         needle in normalize_text(prepare_body(body)))
                for index, group in needed.items():
                    hit = found.get(index)
                    if hit:
                        matched_ids.update(row["id"] for row in group)
                    elif hit is None:
                        fallback.extend(group)
            except (OSError, ValueError, IndexError, json.JSONDecodeError):
                fallback.extend(row for group in needed.values() for row in group)
        # 手动卷：每个文件只读一次并切块，按块号核对命中。
        for name, needed in by_volume.items():
            fp = directory / name
            try:
                blocks = re.split(r"\n[^\S\n]*\n", fp.read_text(encoding="utf-8-sig"))
                for index, group in needed.items():
                    if 0 <= index < len(blocks):
                        body = prepare_body(blocks[index])
                        if needle in normalize_text(body):
                            matched_ids.update(row["id"] for row in group)
                    # 越界块与旧实现一样跳过
            except (OSError, UnicodeDecodeError):
                fallback.extend(row for group in needed.values() for row in group)
        for row in fallback:
            try:
                body = self._read_body(item, row)
            except TerminalCoreError:
                continue
            if needle in normalize_text(body):
                matched_ids.add(row["id"])
        return [row for row in rows if row["id"] in matched_ids]

    def list_entries(
        self,
        library_id: str | None = None,
        *,
        cursor: int | str | None = None,
        limit: int | None = None,
        favorite: bool | None = None,
        query: str | None = None,
    ) -> dict:
        cache = self._ensure_index()
        lib = self._resolve_library(cache, library_id)
        item = cache["libraries"][lib["id"]]
        favs = self._favorites_set()
        rows = self._filtered_entries(item, favs, favorite, query)

        total = len(rows)
        try:
            offset = max(0, int(cursor or 0))
        except (TypeError, ValueError):
            offset = 0
        if limit is None:
            limit = self.get_settings().get("page_size") or DEFAULT_PAGE
        limit = _page_limit(limit)
        page = rows[offset : offset + limit]
        next_cursor = offset + limit if offset + limit < total else None

        items = [
            {
                "id": r["id"],
                "library_id": lib["id"],
                "library_name": str(lib.get("name") or lib["id"]),
                "seq": r["seq"],
                "length": r["length"],
                "added_at": r["added_at"],
                "favorite": r["id"] in favs,
            }
            for r in page
        ]
        return {
            "library_id": lib["id"],
            "library_ids": [lib["id"]],
            "libraries": [{
                "id": lib["id"],
                "name": str(lib.get("name") or lib["id"]),
                "total": total,
            }],
            "total": total,
            "cursor": offset,
            "limit": limit,
            "next_cursor": next_cursor,
            "items": items,
        }

    def list_entries_multi(
        self,
        library_ids,
        *,
        cursor: int | str | None = None,
        limit: int | None = None,
        favorite: bool | None = None,
        query: str | None = None,
    ) -> dict:
        """多个库按请求顺序合并分页；条目保留自己的 library_id/library_name。"""
        ids: list[str] = []
        for raw in library_ids or []:
            text = str(raw or "").strip()
            if text and text not in ids:
                ids.append(text)
        if not ids:
            raise TerminalCoreError(E_BAD_PARAM, "至少选一个库")
        cache = self._ensure_index()
        favs = self._favorites_set()
        merged: list[tuple[dict, dict]] = []
        libraries = []
        for lib_id in ids:
            lib = self._resolve_library(cache, lib_id)
            item = cache["libraries"][lib["id"]]
            rows = self._filtered_entries(item, favs, favorite, query)
            libraries.append({
                "id": lib["id"],
                "name": str(lib.get("name") or lib["id"]),
                "total": len(rows),
            })
            merged.extend((lib, row) for row in rows)

        total = len(merged)
        try:
            offset = max(0, int(cursor or 0))
        except (TypeError, ValueError):
            offset = 0
        if limit is None:
            limit = self.get_settings().get("page_size") or DEFAULT_PAGE
        limit = _page_limit(limit)
        page = merged[offset : offset + limit]
        next_cursor = offset + limit if offset + limit < total else None
        items = [
            {
                "id": r["id"],
                "library_id": lib["id"],
                "library_name": str(lib.get("name") or lib["id"]),
                "seq": r["seq"],
                "length": r["length"],
                "added_at": r["added_at"],
                "favorite": r["id"] in favs,
            }
            for lib, r in page
        ]
        return {
            "library_id": ids[0],
            "library_ids": ids,
            "libraries": libraries,
            "total": total,
            "cursor": offset,
            "limit": limit,
            "next_cursor": next_cursor,
            "items": items,
        }

    def _read_body(self, item: dict, row: dict) -> str:
        lib = item["meta"]
        directory = self._library_dir(lib)
        loc = row.get("loc") or {}
        try:
            if loc.get("type") == "volume":
                fp = directory / str(loc.get("file"))
                raw = fp.read_text(encoding="utf-8-sig")
                blocks = re.split(r"\n[^\S\n]*\n", raw)
                idx = int(loc.get("block") or 0)
                if idx >= len(blocks):
                    raise IndexError(idx)
                return prepare_body(blocks[idx])
            if loc.get("type") == "jsonl":
                fp = directory / str(loc.get("file"))
                target = int(loc.get("line") or 0)
                with open(fp, "r", encoding="utf-8-sig") as fh:
                    for lineno, line in enumerate(fh):
                        if lineno != target:
                            continue
                        line = line.strip()
                        if not line:
                            break
                        obj = json.loads(line)
                        body = obj if isinstance(obj, str) else obj.get("text")
                        if isinstance(body, str):
                            return prepare_body(body)
                        break
        except (OSError, ValueError, IndexError, json.JSONDecodeError):
            pass
        # 文件被外部改动：指纹本会失效，这里再给一次机会
        self._invalidate()
        cache = self._ensure_index()
        fresh = cache["libraries"].get(lib["id"])
        if fresh and row["id"] in fresh["by_id"]:
            new_row = fresh["by_id"][row["id"]]
            if new_row is not row:
                return self._read_body(fresh, new_row)
        raise TerminalCoreError(E_ENTRY_NOT_FOUND, f"条目不存在：{row['id']}")

    def get_entry(self, library_id: str | None, entry_id_value: str) -> dict:
        if not entry_id_value:
            raise TerminalCoreError(E_BAD_PARAM, "缺少 entry id")
        cache = self._ensure_index()
        lib = self._resolve_library(cache, library_id)
        item = cache["libraries"][lib["id"]]
        row = item["by_id"].get(str(entry_id_value))
        if row is None:
            raise TerminalCoreError(E_ENTRY_NOT_FOUND, "条目不属于该库或不存在")
        body = self._read_body(item, row)
        # 完整性：正文重算 id 必须相等
        if entry_id(lib["id"], body) != row["id"]:
            raise TerminalCoreError(E_DATA_CORRUPT, "条目正文与索引不一致")
        return {
            "id": row["id"],
            "library_id": lib["id"],
            "seq": row["seq"],
            "length": row["length"],
            "added_at": row["added_at"],
            "text": body,
        }

    def render(self, library_id: str, entry_id_value: str, render: dict | None = None) -> dict:
        entry = self.get_entry(library_id, entry_id_value)
        render = render or {}
        if not isinstance(render, dict):
            raise TerminalCoreError(E_BAD_PARAM, "render 必须是对象")
        allowed = {"character", "slot_seed", "slot_profile"}
        unknown = sorted(set(render) - allowed)
        if unknown:
            raise TerminalCoreError(E_BAD_PARAM, f"render 不支持的字段：{', '.join(unknown)}")
        try:
            seed = int(render.get("slot_seed") or 0)
        except (TypeError, ValueError):
            raise TerminalCoreError(E_BAD_PARAM, "slot_seed 必须是整数")
        profile = str(render.get("slot_profile") or "default")
        slots = self.get_slots(library_id)
        text = render_entry(
            entry["text"],
            slots,
            character=str(render.get("character") or ""),
            slot_seed=seed,
            slot_profile=profile,
        )
        return {
            "entry": entry,
            "text": text,
            "aspect": None,
            "slot_profile": profile,
            "slot_seed": seed,
        }
