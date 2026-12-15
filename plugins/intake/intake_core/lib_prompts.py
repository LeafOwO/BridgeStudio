"""提示词 JSON 库层：追加导入与源图引用记录。"""
from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from .errors import CliError, resolve_within

from .lib_io import _CROSS_LOCK, _atomic_write_text, _backup, _json_text, _lib_lock, _library_path, _newline_of, _sanitize, _write_style_image
from .lib_dedupe import _find_image_duplicate, _find_prompt_source, _free_image_stem, _image_digest, _normalize_prompt, _prompt_key, _read_prompt_list, _record_source_image, _stored_image_sha1
from .lib_styles import _cross_duplicate_message, find_cross_duplicate

def _import_prompt_impl(lib: dict, entry: dict, vault: Path | None = None, *,
                        image_src: str | Path | None = None, slug: str = "",
                        cross_libs: list[dict] | None = None, allow_cross: bool = False) -> dict:
    lib_type = str((lib or {}).get("type") or "prompt-json")
    if lib_type != "prompt-json":
        raise CliError("bad_param", f"库类型不是 prompt-json：{lib_type}")
    text = _normalize_prompt((entry or {}).get("text"))
    if not text:
        raise CliError("bad_param", "提示词正文为空。")
    name = str((entry or {}).get("name") or "").strip() or "imported"
    path = _library_path(lib, vault)
    lib_dir = path.parent
    src = Path(image_src) if image_src else None
    base_tail = _sanitize(str(slug or (src.stem if src else "") or "imported")) or "imported"
    image_digest, image_size = _image_digest(src)
    if cross_libs and not allow_cross:
        payload = {"text": text, "digest": image_digest}
        # 目标库自己先查：已有同正文时走下面的原逻辑（补样图/报同库重复），
        # 不能被「另一个库也有同正文」的跨库检查提前拦掉。
        target_dup = find_cross_duplicate("prompt", payload, [lib])
        cross_dup = None
        if target_dup is None:
            cross_dup = find_cross_duplicate(
                "prompt", payload, cross_libs, exclude_path=path)
        if cross_dup is not None:
            return {
                "ok": True,
                "path": str(cross_dup.get("path") or ""),
                "skipped": True,
                "updated": False,
                "image": str(cross_dup.get("image") or ""),
                "duplicate": True,
                "duplicate_of": str(cross_dup.get("path") or ""),
                "duplicate_library": {
                    "id": cross_dup.get("library_id") or "",
                    "name": cross_dup.get("library_name") or "",
                    "type": "prompt-json",
                },
                "matched": {"library": cross_dup.get("library_name") or "",
                            "match": cross_dup.get("match") or ""},
                "message": _cross_duplicate_message(cross_dup, "prompt"),
            }
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lib_lock(path):
        data = _read_prompt_list(path)
        digest = _prompt_key(text)
        for item in data:
            if isinstance(item, dict) and _prompt_key(item.get("p")) == digest:
                changed = False
                image_rel = str(item.get("image") or "")
                recorded_hash = str(item.get("image_sha1") or "")
                current_hash = _stored_image_sha1(lib_dir, image_rel) if image_rel else ""
                image_bad = bool(image_rel) and (
                    not current_hash or (bool(recorded_hash) and current_hash != recorded_hash)
                )
                # 正文已经存在时不重复录入；缺样图/文件丢失/被覆盖时补一张
                if src is not None and (not image_rel or image_bad):
                    tail = _free_image_stem(lib_dir, base_tail)
                    if _write_style_image(lib_dir, tail, src):
                        image_rel = f"images/{tail}.jpg"
                        item["image"] = image_rel
                        if image_digest:
                            item["src_sha1"] = image_digest
                        stored_hash = _stored_image_sha1(lib_dir, image_rel)
                        if stored_hash:
                            item["image_sha1"] = stored_hash
                        changed = True
                        _record_source_image(lib_dir, "prompt", image_digest, image_rel)
                if changed:
                    newline = _newline_of(path) if path.is_file() else "\n"
                    _backup(path)
                    _atomic_write_text(path, _json_text(data, newline))
                return {
                    "ok": True,
                    "path": str(path),
                    "skipped": not changed,
                    "updated": changed,
                    "image": image_rel,
                    "duplicate": not changed,
                    "duplicate_of": f"{path}#{item.get('i') or ''}",
                    "matched": {"name": str(item.get("n") or ""),
                                "index": str(item.get("i") or "")},
                    "message": ("提示词正文与库中已有条目完全一致，已跳过录入。"
                                if not changed else
                                "提示词正文已存在，仅补上缺失的样图。"),
                }

        # 正文是新的，但这张源图已经在这个库里：不重复录入。
        # 先查 sidecar；sidecar 丢失时再用 prompt 行里持久化的 src_sha1。
        image_dup = _find_image_duplicate(lib_dir, "prompt", image_digest, image_size)
        source_item = None
        if image_dup is None:
            source_item = _find_prompt_source(data, lib_dir, image_digest)
            if source_item is not None:
                image_dup = {
                    "path": str(path),
                    "image": str(source_item.get("image") or ""),
                    "source": "prompt-row",
                }
        if image_dup is not None:
            return {
                "ok": True,
                "path": str(path),
                "skipped": True,
                "updated": False,
                "image": str(image_dup.get("image") or ""),
                "duplicate": True,
                "duplicate_of": str(image_dup.get("path") or ""),
                "message": "提示词库中已有完全相同的图片，已跳过录入。",
            }

        image_rel = ""
        if src is not None:
            tail = _free_image_stem(lib_dir, base_tail)
            if _write_style_image(lib_dir, tail, src):
                image_rel = f"images/{tail}.jpg"
        seq = max(
            (int(str(x.get("i"))) for x in data
             if isinstance(x, dict) and str(x.get("i", "")).isdigit()),
            default=0,
        ) + 1
        row = {"i": str(seq), "n": name, "p": text}
        if image_rel:
            row["image"] = image_rel
            if image_digest:
                row["src_sha1"] = image_digest
            stored_hash = _stored_image_sha1(lib_dir, image_rel)
            if stored_hash:
                row["image_sha1"] = stored_hash
        data.append(row)
        newline = _newline_of(path) if path.is_file() else "\n"
        _backup(path)
        _atomic_write_text(path, _json_text(data, newline))
        _record_source_image(lib_dir, "prompt", image_digest, image_rel)
    return {"ok": True, "path": str(path), "skipped": False, "updated": False,
            "image": image_rel, "duplicate": False, "message": ""}

def import_prompt(lib: dict, entry: dict, vault: Path | None = None, *,
                  image_src: str | Path | None = None, slug: str = "",
                  cross_libs: list[dict] | None = None, allow_cross: bool = False) -> dict:
    """跨库判重 + 写入串行化：避免两个并发导入各写一份。"""
    with _CROSS_LOCK:
        return _import_prompt_impl(
            lib, entry, vault,
            image_src=image_src, slug=slug,
            cross_libs=cross_libs, allow_cross=allow_cross,
        )
