"""抽取器终端存储 · 卷与收藏域：手动卷追加/重写、跨卷写锁、收藏集合与 JSON 续写。"""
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
    SCHEMA_VERSION,
    _now,
)

class StoreVolumesMixin:
    def manual_volumes(self) -> list[dict]:
        """旧 `/manual/list` 用：每个 manual-C*.txt 的区间与条目数（按数值区间排序）。"""
        out: list[dict] = []
        directory = self.manual_dir
        if not directory.is_dir():
            return out
        for start, end, fp in self._volume_files(directory):
            try:
                raw = fp.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError):
                continue
            blocks = [b for b in re.split(r"\n[^\S\n]*\n", raw) if b.strip()]
            out.append({"range": f"C{start}-{end}", "file": fp.name, "count": len(blocks)})
        return out

    def manual_volume_items(self, range_name: str) -> list[str]:
        if not re.match(r"^C\d+-\d+$", str(range_name or "")):
            raise TerminalCoreError(E_BAD_PARAM, "range 不合法")
        fp = self.manual_dir / f"manual-{range_name}.txt"
        if not fp.is_file():
            raise TerminalCoreError(E_NOT_FOUND, f"没有这个卷：{range_name}")
        try:
            raw = fp.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise TerminalCoreError(E_DATA_CORRUPT, f"卷读取失败：{range_name}") from exc
        return [prepare_body(b) for b in re.split(r"\n[^\S\n]*\n", raw) if b.strip()]

    def save(self, text: str, library_id: str | None = None) -> dict:
        body = prepare_body(text)
        if not body:
            raise TerminalCoreError(E_EMPTY, "正文为空")
        if len(body) > MAX_TEXT:
            raise TerminalCoreError(E_TOO_LONG, f"正文过长：{len(body)} 字符（上限 {MAX_TEXT}）")

        with self._lock:
            self._ensure_layout()
            cache = self._ensure_index()
            lib = self._resolve_library(cache, library_id)
            item = cache["libraries"][lib["id"]]
            eid = entry_id(lib["id"], body)
            if eid in item["by_id"]:
                return {
                    "id": eid,
                    "library_id": lib["id"],
                    "added": False,
                    "duplicate": True,
                    "count": len(item["entries"]),
                }
            seq = len(item["entries"]) + 1
            if lib.get("storage") == "volumes":
                self._append_manual(lib, body)
            else:
                self._append_jsonl(lib, body)
            item["meta"]["count"] = seq
            self._sync_library_count(cache, lib["id"], seq)
            self._invalidate()
        return {
            "id": eid,
            "library_id": lib["id"],
            "added": True,
            "duplicate": False,
            "seq": seq,
            "count": seq,
        }

    def _append_manual(self, lib: dict, body: str) -> None:
        directory = self._library_dir(lib)
        ensure_dir(directory)
        if has_blank_line(body):
            append_line(
                directory / "entries.jsonl",
                json.dumps({"text": body, "added_at": _now()}, ensure_ascii=False) + "\n",
                backup_dir=self.root / "backups",
            )
            return
        volumes = self._volume_files(directory)
        last = volumes[-1] if volumes else None
        if last is not None:
            try:
                raw = last[2].read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as exc:
                raise TerminalCoreError(E_DATA_CORRUPT, f"手动卷读取失败：{last[2].name}") from exc
            blocks = [b for b in re.split(r"\n[^\S\n]*\n", raw) if b.strip()]
            if len(blocks) < self.volume_size:
                text = raw.rstrip("\n")
                atomic_write_text(last[2], (text + "\n\n" + body + "\n") if text else body + "\n")
                return
            start = last[1] + 1
        else:
            start = 1
        end = start + self.volume_size - 1
        atomic_write_text(directory / f"manual-C{start}-{end}.txt", body + "\n")

    def _append_jsonl(self, lib: dict, body: str) -> None:
        directory = self._library_dir(lib)
        ensure_dir(directory)
        append_line(
            directory / "entries.jsonl",
            json.dumps({"text": body, "added_at": _now()}, ensure_ascii=False) + "\n",
            backup_dir=self.root / "backups",
        )

    def _append_many(self, lib: dict, bodies: list[str]) -> None:
        """批量导入：同一卷/同一 JSONL 只写一次并 fsync，避免逐条重写。"""
        if not bodies:
            return
        directory = self._library_dir(lib)
        ensure_dir(directory)
        if lib.get("storage") != "volumes":
            lines = "".join(
                json.dumps({"text": body, "added_at": _now()}, ensure_ascii=False) + "\n"
                for body in bodies
            )
            append_line(directory / "entries.jsonl", lines, backup_dir=self.root / "backups")
            return
        blanks = [body for body in bodies if has_blank_line(body)]
        normal = [body for body in bodies if not has_blank_line(body)]
        if blanks:
            lines = "".join(
                json.dumps({"text": body, "added_at": _now()}, ensure_ascii=False) + "\n"
                for body in blanks
            )
            append_line(directory / "entries.jsonl", lines, backup_dir=self.root / "backups")
        if not normal:
            return
        volumes = self._volume_files(directory)
        last = volumes[-1] if volumes else None
        offset = 0
        if last is not None:
            try:
                raw = last[2].read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as exc:
                raise TerminalCoreError(E_DATA_CORRUPT, f"手动卷读取失败：{last[2].name}") from exc
            blocks = [b for b in re.split(r"\n[^\S\n]*\n", raw) if b.strip()]
            capacity = self.volume_size - len(blocks)
            if capacity > 0:
                taken = normal[:capacity]
                text = raw.rstrip("\n")
                addition = "\n\n".join(taken)
                atomic_write_text(last[2], (text + "\n\n" + addition + "\n") if text else addition + "\n")
                offset = len(taken)
            start = last[1] + 1
        else:
            start = 1
        while offset < len(normal):
            chunk = normal[offset:offset + self.volume_size]
            end = start + self.volume_size - 1
            atomic_write_text(directory / f"manual-C{start}-{end}.txt", "\n\n".join(chunk) + "\n")
            start = end + 1
            offset += len(chunk)

    def _sync_library_count(self, cache: dict, lib_id: str, count: int) -> None:
        for lib in cache["raw"]["libraries"]:
            if lib.get("id") == lib_id:
                lib["count"] = int(count)
                break
        self._write_index(cache["raw"])

    def _load_json_checked(self, path: Path, default: Any, label: str) -> Any:
        """核心 JSON：损坏先备份再 `DATA_CORRUPT`，schema 过新 `SCHEMA_UNSUPPORTED`。"""
        if not path.exists():
            return default
        try:
            data = read_json(path, default)
        except (ValueError, OSError) as exc:
            dest = self._index_corrupt(path)
            raise TerminalCoreError(
                E_DATA_CORRUPT, f"{label} 损坏，已备份到 {dest.name}"
            ) from exc
        if isinstance(data, dict):
            self._schema_guard(data, path, label)
        return data

    def _favorites_set(self) -> set[str]:
        data = self._load_json_checked(
            self.favorites_path, None, "favorites.json"
        )
        if data is None:
            return set()
        if not isinstance(data, dict):
            raise self._corrupt(self.favorites_path, "favorites.json")
        items = data.get("items")
        if not isinstance(items, list):
            return set()
        out = set()
        for it in items:
            if isinstance(it, dict) and it.get("library_id") and it.get("entry_id"):
                eid = str(it["entry_id"])
                lib_id = str(it["library_id"])
                # 新格式 entry_id 已含库前缀；旧格式可能只存裸 id，补全
                out.add(eid if eid.startswith(lib_id + ":") else f"{lib_id}:{eid}")
        return out

    def favorites(self) -> list[dict]:
        data = self._load_json_checked(
            self.favorites_path,
            {"schema_version": SCHEMA_VERSION, "items": []},
            "favorites.json",
        )
        if not isinstance(data, dict):
            raise self._corrupt(self.favorites_path, "favorites.json")
        items = data.get("items")
        if not isinstance(items, list):
            return []
        return [dict(x) for x in items if isinstance(x, dict)]

    def set_favorite(self, library_id: str, entry_id_value: str, on: bool) -> dict:
        cache = self._ensure_index()
        lib = self._resolve_library(cache, library_id)
        item = cache["libraries"][lib["id"]]
        row = item["by_id"].get(str(entry_id_value))
        if row is None:
            raise TerminalCoreError(E_ENTRY_NOT_FOUND, "条目不属于该库或不存在")
        key = row["id"]
        with self._lock:
            self._ensure_layout()
            data = self._load_json_checked(self.favorites_path, None, "favorites.json")
            if data is None:
                data = {"schema_version": SCHEMA_VERSION, "items": []}
            if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                raise self._corrupt(self.favorites_path, "favorites.json")
            items = []
            found = False
            for it in data["items"]:
                if not isinstance(it, dict):
                    continue
                raw_eid = str(it.get("entry_id") or "")
                same = raw_eid == key or f"{it.get('library_id')}:{raw_eid}" == key
                if same:
                    found = True
                    if on:
                        items.append(it)
                else:
                    items.append(it)
            if on and not found:
                items.append(
                    {"library_id": lib["id"], "entry_id": row["id"], "added_at": _now()}
                )
            data["items"] = items
            data["schema_version"] = SCHEMA_VERSION
            atomic_write_json(self.favorites_path, data)
        return {"library_id": lib["id"], "entry_id": row["id"], "favorite": bool(on)}
