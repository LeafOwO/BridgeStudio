"""跨库去重索引层：提示词/画风内容指纹、源图 SHA-1 缓存与去重索引。"""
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

from .lib_io import _as_float, _atomic_write_text, _json_text, _read_text, _sanitize, _sha1_file
from .lib_md import _structure_text

def _normalize_prompt(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()

def _prompt_key(text) -> str:
    return hashlib.sha1(_normalize_prompt(text).lower().encode("utf-8")).hexdigest()

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}

_SRC_SHA1_RE = re.compile(r"<!--\s*intake-src-sha1:\s*([0-9a-f]{40})\s*-->", re.I)

_IMAGE_SHA1_RE = re.compile(r"<!--\s*intake-image-sha1:\s*([0-9a-f]{40})\s*-->", re.I)

_IMAGE_LINE_RE = re.compile(r"(?m)^-\s*(?:\*\*)?示例图(?:\*\*)?\s*[：:].*$")

def _style_hash_pair(text: str) -> tuple[str, str]:
    """md 里的 `(intake-src-sha1, intake-image-sha1)`；只认 header 块、围栏外。"""
    scan = _structure_text(text, header_only=True)
    src = _SRC_SHA1_RE.search(scan)
    img = _IMAGE_SHA1_RE.search(scan)
    return (src.group(1).lower() if src else "",
            img.group(1).lower() if img else "")

def _source_index_path(lib_dir: Path, kind: str) -> Path:
    return Path(lib_dir) / f".intake-sources-{kind}.json"

def _load_source_index(lib_dir: Path, kind: str) -> dict:
    path = _source_index_path(lib_dir, kind)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}

def _save_source_index(lib_dir: Path, kind: str, data: dict) -> None:
    """Best-effort sidecar: a failed index write must not block the import."""
    with contextlib.suppress(OSError, ValueError, TypeError):
        _atomic_write_text(_source_index_path(lib_dir, kind), _json_text(data))

def _image_digest(image_src) -> tuple[str, int]:
    src = Path(image_src) if image_src else None
    if src is None or not src.is_file():
        return "", 0
    try:
        return _sha1_file(src), int(src.stat().st_size)
    except OSError:
        return "", 0

def _find_image_duplicate(lib_dir: Path, kind: str, digest: str, size: int) -> dict | None:
    """同一库内是否已经有这张源图（先查 sidecar，再按大小过滤后比 sha1）。"""
    if not digest:
        return None
    lib_dir = Path(lib_dir)
    index = _load_source_index(lib_dir, kind)
    hit = index.get(digest)
    if isinstance(hit, dict):
        raw_path = str(hit.get("path") or "")
        image_rel = str(hit.get("image") or "")
        candidates = []
        if raw_path:
            p = Path(raw_path)
            candidates.append(p if p.is_absolute() else lib_dir / p)
        if image_rel:
            candidates.append(lib_dir / image_rel)
        image_sha1 = str(hit.get("image_sha1") or "")
        valid_path = None
        for path in candidates:
            try:
                if path.is_file() and (not image_sha1 or _sha1_file(path) == image_sha1):
                    valid_path = path
                    break
            except OSError:
                continue
        if valid_path is not None:
            return {
                "path": str(valid_path),
                "image": image_rel or f"images/{valid_path.name}",
                "sha1": digest,
                "source": "index",
            }
        index.pop(digest, None)
        _save_source_index(lib_dir, kind, index)

    images = lib_dir / "images"
    if images.is_dir():
        try:
            candidates = sorted(images.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            candidates = []
        for candidate in candidates:
            if not candidate.is_file() or candidate.suffix.lower() not in _IMAGE_EXTS:
                continue
            try:
                if int(candidate.stat().st_size) != size:
                    continue
                if _sha1_file(candidate) != digest:
                    continue
            except OSError:
                continue
            rel = f"images/{candidate.name}"
            return {"path": str(candidate), "image": rel, "sha1": digest,
                    "source": "image"}
    return None

def _free_image_stem(lib_dir: Path, slug: str) -> str:
    """不同档案共用 slug 时不覆盖已有样图：slug → slug-2 → slug-3…"""
    base = _sanitize(str(slug or "")) or "imported"
    images = Path(lib_dir) / "images"
    candidate = base
    index = 2
    while (images / f"{candidate}.jpg").exists():
        candidate = f"{base}-{index}"
        index += 1
    return candidate

def _record_source_image(lib_dir: Path, kind: str, digest: str, image_rel: str) -> None:
    # 没有成功落盘的样图时不要登记：否则下一次同图导入会误判为“库里已有”。
    if not digest or not image_rel:
        return
    lib_dir = Path(lib_dir)
    target = lib_dir / image_rel
    if not target.is_file():
        return
    index = _load_source_index(lib_dir, kind)
    try:
        image_sha1 = _sha1_file(target)
    except OSError:
        image_sha1 = ""
    index[digest] = {
        # 相对路径跟着库走；旧 sidecar 的绝对路径仍由 _find_image_duplicate 兼容
        "path": image_rel,
        "image": image_rel,
        "image_sha1": image_sha1,
        "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    _save_source_index(lib_dir, kind, index)

def _round_weight(value) -> float:
    # 落盘 md 用 `_fmt_w` 保留 2 位小数；指纹也必须按同一精度归一，
    # 否则 0.6966 这类真实 rgthree 权重永远匹配不上 md 回读的 0.70。
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return 0.0

def _canonical_lora_list(loras) -> list[dict]:
    """同名 LoRA 统一规范化：active 优先；同 active 取权重 max；最后按名字排序。"""
    by_name = {}
    for lora in loras or []:
        if not isinstance(lora, dict):
            continue
        name = _lora_key(lora.get("name"))
        if not name:
            continue
        row = dict(lora)
        old = by_name.get(name)
        if old is None:
            by_name[name] = row
            continue
        row_active = bool(row.get("active", True))
        old_active = bool(old.get("active", True))
        if row_active and not old_active:
            by_name[name] = row
        elif row_active == old_active:
            row_key = (_as_float(row.get("model_weight"), 0.0),
                       _as_float(row.get("clip_weight"), 0.0))
            old_key = (_as_float(old.get("model_weight"), 0.0),
                       _as_float(old.get("clip_weight"), 0.0))
            if row_key > old_key:
                by_name[name] = row
    return sorted(
        by_name.values(),
        key=lambda row: (
            _lora_key(row.get("name")),
            bool(row.get("active", True)),
            _as_float(row.get("model_weight"), 0.0),
            _as_float(row.get("clip_weight"), 0.0),
        ),
    )

def _canonical_weight_rows(rows) -> list[dict]:
    """同组同名 active 行收敛为一行（取 (model, clip) max），避免重复行顺序影响。"""
    by_name = {}
    for row in rows or []:
        name = str(row.get("name") or "")
        if not name:
            continue
        old = by_name.get(name)
        if old is None or (row.get("model", 0.0), row.get("clip", 0.0)) > (
            old.get("model", 0.0), old.get("clip", 0.0)
        ):
            by_name[name] = row
    return sorted(by_name.values(), key=lambda row: (
        row.get("name", ""), row.get("model", 0.0), row.get("clip", 0.0)
    ))

def _style_core_key(model, positive, negative, groups, all_loras, sampler_text,
                    trigger_text: str = "", note_text: str = "") -> str:
    """画风正文指纹：底模 + 正负词 + LoRA 分组/权重 + 采样/触发词/备注。"""
    group_rows = []
    for group in groups or []:
        rows = []
        for lora in group.get("loras") or []:
            if not bool(lora.get("active", True)):
                continue
            rows.append({
                "name": _lora_key(lora.get("name")),
                "model": _round_weight(lora.get("model_weight")),
                "clip": _round_weight(lora.get("clip_weight")),
            })
        if rows:
            group_rows.append({
                "stage": str(group.get("stage") or "main"),
                "loras": _canonical_weight_rows(rows),
            })
    group_rows.sort(key=lambda group: (
        group["stage"],
        json.dumps(group["loras"], sort_keys=True, ensure_ascii=False),
    ))
    # md 回读的 all_loras 是“active 先、未启用后”，payload 可能交错；
    # 用同一套规范化（active 优先、同 active 取 max、排序）保证指纹一致。
    all_rows = [
        {
            "name": _lora_key(lora.get("name")),
            "model": _round_weight(lora.get("model_weight")),
            "clip": _round_weight(lora.get("clip_weight")),
            "active": bool(lora.get("active", True)),
        }
        for lora in _canonical_lora_list(all_loras)
        if _lora_key(lora.get("name"))
    ]
    payload = {
        "model": _normalize_prompt(model),
        "positive": _normalize_prompt(positive),
        "negative": _normalize_prompt(negative),
        "groups": group_rows,
        "all_loras": all_rows,
        "sampler": _normalize_prompt(sampler_text),
        "trigger": _normalize_prompt(trigger_text),
        "note": _normalize_prompt(note_text),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()

def _stored_image_sha1(lib_dir: Path, image_rel: str) -> str:
    if not image_rel:
        return ""
    path = Path(lib_dir) / str(image_rel)
    try:
        return _sha1_file(path) if path.is_file() else ""
    except OSError:
        return ""

def _find_prompt_source(data: list, lib_dir: Path, digest: str) -> dict | None:
    """sidecar 丢失时，用 prompt 行里的 src_sha1 + image_sha1 兜底判重。

    只有样图仍在且 hash 未变才算命中；样图被删除/覆盖时必须允许重新录入，
    否则会返回一个已失效的 image 路径并误判 duplicate。
    """
    if not digest:
        return None
    for item in data or []:
        if not isinstance(item, dict) or str(item.get("src_sha1") or "") != digest:
            continue
        image = str(item.get("image") or "")
        image_sha1 = str(item.get("image_sha1") or "")
        if image and image_sha1 and _stored_image_sha1(lib_dir, image) == image_sha1:
            return item
    return None

def _read_prompt_list(path: Path) -> list:
    if not path.is_file():
        return []
    text = _read_text(path)
    if not text.strip():
        return []
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise CliError("bad_json", f"库不是合法 JSON：{path}") from exc
    if isinstance(data, dict):
        for key in ("prompts", "items", "data", "list"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, list):
        raise CliError("bad_json", f"库结构不是数组：{path}")
    return data

_INDEX_CACHE: dict[str, tuple] = {}

_INDEX_CACHE_LIMIT = 48

_INDEX_LOCK = threading.Lock()

def _file_cache_key(path: Path) -> tuple | None:
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return (str(Path(path)), int(st.st_mtime_ns), int(st.st_size))

def _file_signature(path: Path) -> tuple:
    try:
        stat = Path(path).stat()
    except OSError:
        return ("", 0, 0)
    return (str(Path(path)).lower(), int(stat.st_mtime_ns), int(stat.st_size))

def _prompt_signature(path: Path) -> tuple:
    return (_file_signature(path),
            _file_signature(Path(path).parent / ".intake-sources-prompt.json"),
            _file_signature(Path(path).parent / "images"))

def _cache_fetch(cache_key: str, signature: tuple):
    with _INDEX_LOCK:
        hit = _INDEX_CACHE.get(cache_key)
        if hit and hit[0] == signature:
            return hit[1]
    return None

def _cache_store(cache_key: str, signature: tuple, value) -> None:
    with _INDEX_LOCK:
        if len(_INDEX_CACHE) >= _INDEX_CACHE_LIMIT:
            _INDEX_CACHE.clear()
        _INDEX_CACHE[cache_key] = (signature, value)

def _valid_source_hit(lib_dir: Path, image_rel: str, image_sha1: str) -> bool:
    if not image_rel:
        return False
    path = Path(lib_dir) / str(image_rel)
    if not path.is_file():
        return False
    if not image_sha1:
        return True
    try:
        return _sha1_file(path) == str(image_sha1).lower()
    except OSError:
        return False

def _index_prompt_library(path: Path) -> dict:
    """提示词库判重索引：正文 key → 条目；源图 sha1 → 条目。"""
    path = Path(path)
    lib_dir = path.parent
    signature = _prompt_signature(path)
    cache_key = "prompt:" + str(path).lower()
    cached = _cache_fetch(cache_key, signature)
    if cached is not None:
        return cached
    index = {"text": {}, "source": {}}
    try:
        data = _read_prompt_list(path)
    except CliError:
        data = []
    for item in data:
        if not isinstance(item, dict):
            continue
        key = _prompt_key(item.get("p"))
        if key and key not in index["text"]:
            index["text"][key] = {
                "path": str(path),
                "name": str(item.get("n") or ""),
                "index": str(item.get("i") or ""),
                "image": str(item.get("image") or ""),
            }
        digest = str(item.get("src_sha1") or "").strip().lower()
        image = str(item.get("image") or "")
        stored_hash = str(item.get("image_sha1") or "")
        if digest and _valid_source_hit(lib_dir, image, stored_hash):
            index["source"].setdefault(digest, {
                "path": str(path),
                "image": image,
                "name": str(item.get("n") or ""),
            })
    for digest, hit in _load_source_index(lib_dir, "prompt").items():
        if not isinstance(hit, dict):
            continue
        image = str(hit.get("image") or "")
        image_sha1 = str(hit.get("image_sha1") or "")
        if _valid_source_hit(lib_dir, image, image_sha1):
            index["source"].setdefault(str(digest).lower(), {
                "path": str(path),
                "image": image,
                "name": "",
            })
    _cache_store(cache_key, signature, index)
    return index

def _lora_key(name) -> str:
    """画风签名的名字归一：basename、去 `.safetensors`、casefold。"""
    text = str(name or "").strip().replace("/", "\\").rsplit("\\", 1)[-1]
    return re.sub(r"\.safetensors$", "", text, flags=re.I).casefold()
