"""抽取器终端存储 · 设置域：设置读写、槽位、提交历史与轮转。"""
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
    DEFAULT_SETTINGS,
    HISTORY_KEYS,
    HISTORY_MAX_BYTES,
    HISTORY_MAX_LINES,
    MAX_PAGE,
    MAX_PATH_CHARS,
    SCHEMA_VERSION,
    SETTING_KEYS,
    _now,
    _page_limit,
)

class StoreSettingsMixin:
    def get_settings(self) -> dict:
        data = self._load_json_checked(self.settings_path, None, "settings.json")
        if data is None:
            return dict(DEFAULT_SETTINGS)
        if not isinstance(data, dict):
            raise self._corrupt(self.settings_path, "settings.json")
        out = dict(DEFAULT_SETTINGS)
        for key in SETTING_KEYS:
            if key in data:
                out[key] = data[key]
        return out

    def update_settings(self, patch: dict, *, dry_run: bool = False) -> dict:
        """更新设置。`dry_run=True` 只返回合并后的结果，不落盘。

        真正写入前把旧 settings.json 备份到 backups/<id>/（写 ROLLBACK.json），
        失败可用 `rollback_backup()` 恢复。读写合并全程在锁内完成，避免并发覆盖。
        """
        if not isinstance(patch, dict):
            raise TerminalCoreError(E_BAD_PARAM, "settings 必须是对象")
        unknown = sorted(set(patch) - set(SETTING_KEYS))
        if unknown:
            raise TerminalCoreError(E_BAD_PARAM, f"不支持的设置项：{', '.join(unknown)}")

        def merged(base: dict) -> dict:
            current = dict(base)
            for key, value in patch.items():
                if key == "page_size":
                    if value is None or (isinstance(value, str) and not value.strip()):
                        current[key] = DEFAULT_SETTINGS["page_size"]
                        continue
                    try:
                        n = int(value)
                    except (TypeError, ValueError):
                        raise TerminalCoreError(E_BAD_PARAM, "page_size 必须是整数")
                    if not 1 <= n <= MAX_PAGE:
                        raise TerminalCoreError(E_BAD_PARAM, f"page_size 超出范围 1..{MAX_PAGE}")
                    current[key] = n
                elif key == "slot_profile":
                    s = str(value or "").strip()
                    if not re.match(r"^[A-Za-z0-9_.\-]{1,64}$", s):
                        raise TerminalCoreError(E_BAD_PARAM, "slot_profile 名称不合法")
                    current[key] = s
                elif key == "default_workflow":
                    s = str(value or "").strip()
                    if len(s) > 128 or (s and not re.match(r"^[A-Za-z0-9_.\-]{1,128}$", s)):
                        raise TerminalCoreError(E_BAD_PARAM, "default_workflow 名称不合法")
                    current[key] = s
                elif key == "scan_dirs":
                    if isinstance(value, (list, tuple)):
                        lines = [str(x) for x in value]
                    else:
                        lines = re.split(r"[\r\n;]+", str(value or ""))
                    dirs = []
                    for line in lines:
                        text = str(line or "").strip()
                        if not text:
                            continue
                        if len(text) > MAX_PATH_CHARS:
                            raise TerminalCoreError(E_BAD_PARAM, "scan_dirs 里有路径过长")
                        if text not in dirs:
                            dirs.append(text)
                    if len(dirs) > 20:
                        raise TerminalCoreError(E_BAD_PARAM, "scan_dirs 最多 20 个目录")
                    current[key] = "\n".join(dirs)
                else:
                    s = str(value if value is not None else "").strip()
                    if len(s) > 200:
                        raise TerminalCoreError(E_BAD_PARAM, f"{key} 过长（上限 200）")
                    current[key] = s
            current["schema_version"] = SCHEMA_VERSION
            return current

        if dry_run:
            return {**merged(self.get_settings()), "dry_run": True, "backup_id": None}
        with self._lock:
            self._ensure_layout()
            current = merged(self.get_settings())
            backup_id = None
            if self.settings_path.exists():
                backup_id = self._backup_paths([self.settings_path], "settings")
            atomic_write_json(self.settings_path, current)
        out = dict(current)
        out["backup_id"] = backup_id
        return out

    def _slots_path(self, lib: dict) -> Path:
        return self._library_dir(lib) / "slots.json"

    def _checked_slots(self, fp: Path) -> dict | None:
        """checked 读取既有 slots.json：损坏 / 非法 / 版本过新都直接拒绝，绝不覆盖。"""
        data = self._load_json_checked(fp, None, "slots.json")
        if data is not None and not isinstance(data, dict):
            raise self._corrupt(fp, "slots.json")
        return data

    def get_slots(self, library_id: str | None = None) -> dict:
        cache = self._ensure_index()
        lib = self._resolve_library(cache, library_id)
        fp = self._slots_path(lib)
        data = self._checked_slots(fp)
        if data is None:
            return {"schema_version": SCHEMA_VERSION, "profiles": {}}
        try:
            return normalize_slots(data)
        except TerminalCoreError:
            raise self._corrupt(fp, "slots.json")

    def save_slots(self, library_id: str, slots: Any, *, dry_run: bool = False) -> dict:
        clean = normalize_slots(slots)
        cache = self._ensure_index()
        lib = self._resolve_library(cache, library_id)
        fp = self._slots_path(lib)
        # 写前 checked：既有 slots.json 若损坏或 schema 过新，一律拒绝且不写回 1
        self._checked_slots(fp)
        profiles = clean["profiles"]
        summary = {
            "dry_run": bool(dry_run),
            "library_id": lib["id"],
            "profiles": len(profiles),
            "slots": sum(len(v) for v in profiles.values()),
        }
        if dry_run:
            return summary
        with self._lock:
            self._ensure_layout()
            # 锁内二次确认，防“读后被换版本”的 TOCTOU
            self._checked_slots(fp)
            if fp.exists():
                self._backup_paths([fp], "slots")
            atomic_write_json(fp, clean)
        return summary

    def import_slots(self, library_id: str, payload: Any, *, dry_run: bool = False) -> dict:
        return self.save_slots(library_id, payload, dry_run=dry_run)

    def record_submission(self, **meta: Any) -> dict:
        extra = sorted(set(meta) - set(HISTORY_KEYS))
        if extra:
            raise TerminalCoreError(E_BAD_PARAM, f"历史只存元数据，不允许字段：{', '.join(extra)}")
        row = {k: meta.get(k) for k in HISTORY_KEYS}
        row["ts"] = row.get("ts") or _now()
        for key in ("library_id", "entry_id", "workflow", "aspect", "prompt_id", "status", "error_code"):
            if row.get(key) is not None:
                row[key] = str(row[key])[:300]
        with self._lock:
            self._ensure_layout()
            self._rotate_history()
            append_line(
                self.history_path,
                json.dumps(row, ensure_ascii=False) + "\n",
                backup_dir=self.root / "backups",
            )
        return row

    def try_record_submission(self, log=None, **meta: Any) -> dict | None:
        """历史是旁路：写入失败只记日志，绝不把已入队的提交变成错误。"""
        try:
            return self.record_submission(**meta)
        except Exception as exc:  # noqa: BLE001 - 旁路失败不允许影响主流程
            if log is not None:
                try:
                    log(exc)
                except Exception:  # noqa: BLE001
                    pass
            return None

    def _rotate_history(self) -> None:
        fp = self.history_path
        if not fp.exists():
            return
        try:
            size = fp.stat().st_size
        except OSError:
            return
        over_lines = False
        if size <= HISTORY_MAX_BYTES:
            try:
                with open(fp, "r", encoding="utf-8-sig") as fh:
                    over_lines = sum(1 for _ in fh) > HISTORY_MAX_LINES
            except OSError:
                return
        if not over_lines and size <= HISTORY_MAX_BYTES:
            return
        for i in range(2, 0, -1):
            src = fp.with_name(f"{fp.name}.{i}")
            if src.exists():
                src.replace(fp.with_name(f"{fp.name}.{i + 1}"))
        fp.replace(fp.with_name(f"{fp.name}.1"))

    def history(self, limit: int = 50) -> list[dict]:
        limit = _page_limit(limit)
        fp = self.history_path
        if not fp.exists():
            return []
        try:
            raw = fp.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise TerminalCoreError(E_DATA_CORRUPT, f"历史读取失败：{exc}") from exc
        rows: list[dict] = []
        for line in raw.splitlines()[-limit:]:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                rows.append({k: obj.get(k) for k in HISTORY_KEYS})
        return rows
