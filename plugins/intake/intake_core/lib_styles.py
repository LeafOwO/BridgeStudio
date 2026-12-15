"""画风 Markdown 层：解析、渲染、导入、置顶/编辑、资源检查与列表缓存。"""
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

from . import lib_io as _io

from .lib_io import SKIP_MD, _CROSS_LOCK, _active_vault, _as_bool, _as_float, _atomic_write_bytes, _atomic_write_text, _backup, _bind_vault, _fmt_w, _json_text, _lib_lock, _library_path, _read_text, _real, _resolve_lib, _sanitize, _sha1_file, _write_style_image, state_root
from .lib_md import _BOM, _H2_RE, _NOTE_LINE_RE, _PIN_LINE_RE, _fence_flags, _header_end, _md_image, _note_section, _structure_text
from .lib_dedupe import _IMAGE_LINE_RE, _IMAGE_SHA1_RE, _SRC_SHA1_RE, _cache_fetch, _cache_store, _canonical_lora_list, _file_cache_key, _find_image_duplicate, _free_image_stem, _image_digest, _index_prompt_library, _load_source_index, _lora_key, _prompt_key, _record_source_image, _stored_image_sha1, _style_core_key, _style_hash_pair, _valid_source_hit

STAGE_LABEL = {"moss": "MOSS 段", "krea": "Krea 段", "main": "主体段"}

def _sampler_dict_from_line(line: str) -> dict:
    """把画风 md 的「采样」行解析为可回填的 sampler 字段（不固化 seed）。"""
    out: dict = {}
    tokens = [part.strip() for part in str(line or "").split(" / ") if part.strip()]
    extras = []
    for token in tokens:
        low = token.lower()
        match = re.fullmatch(r"steps\s+([0-9]+)", low)
        if match:
            out["steps"] = int(match.group(1))
            continue
        match = re.fullmatch(r"cfg\s+([0-9]*\.?[0-9]+)", low)
        if match:
            out["cfg"] = float(match.group(1))
            continue
        if re.fullmatch(r"seed\s+-?[0-9]+", low):
            continue
        extras.append(token)
    if extras:
        out["sampler"] = extras[0]
    if len(extras) > 1:
        out["scheduler"] = extras[1]
    return out


def _md_sampler_line(text: str) -> str:
    for line in str(text or "").splitlines():
        match = re.match(r"^\s*-\s*\*\*采样\*\*\s*[：:]\s*(.*)$", line)
        if match:
            return match.group(1)
    return ""

def _find_style_duplicate(lib_dir: Path, model, positive, negative, groups,
                          sampler_text: str, trigger_text: str = "",
                          note_text: str = "") -> dict | None:
    """Scan every md in the library for the same body; ignore filename/date/title."""
    lib_dir = Path(lib_dir)
    try:
        files = sorted(lib_dir.glob("*.md"), key=lambda p: p.name.lower())
    except OSError:
        return None
    all_loras = [lora for group in (groups or []) for lora in (group.get("loras") or [])]
    wanted = _style_core_key(model, positive, negative, groups, all_loras, sampler_text,
                             trigger_text, note_text)
    for path in files:
        if path.name in SKIP_MD or not path.is_file():
            continue
        try:
            text = _read_text(path)
            groups_md, all_md = _md_groups(text)
            got = _style_core_key(
                _md_model(text), _md_block(text, "正向提示词"),
                _md_block(text, "负向提示词"), groups_md, all_md,
                _md_sampler_line(text), _md_trigger(text), _md_note(text),
            )
        except Exception:  # noqa: BLE001 - one broken md must not block import
            continue
        if got == wanted:
            return {"path": str(path), "sha1": wanted, "source": "md"}
    return None

def _find_style_source_duplicate(lib_dir: Path, digest: str) -> dict | None:
    """sidecar 丢失时，用 md 里的 source/image hash 注释兜底判重。

    注释必须同时记录源图 hash 和落盘样图 hash；样图缺失/被覆盖时不算命中。
    """
    if not digest:
        return None
    lib_dir = Path(lib_dir)
    try:
        files = sorted(lib_dir.glob("*.md"), key=lambda p: p.name.lower())
    except OSError:
        return None
    for path in files:
        if path.name in SKIP_MD or not path.is_file():
            continue
        try:
            text = _read_text(path)
        except OSError:
            continue
        src_hash, img_hash = _style_hash_pair(text)
        if not src_hash or not img_hash or src_hash != digest:
            continue
        image = _md_image(text)
        if image and _stored_image_sha1(lib_dir, image) == img_hash:
            return {"path": str(path), "image": image, "source": "md-source"}
    return None

_STYLE_INFO_CACHE: dict[tuple, dict] = {}

_STYLE_SHA1_CACHE: dict[tuple, str] = {}

_STYLE_IMAGE_BY_SHA1: dict[str, str] = {}

_STYLE_CACHE_LIMIT = 2048

_STYLE_CACHE_LOCK = threading.Lock()

def _cached_md_info(md_path: Path) -> dict:
    key = _file_cache_key(md_path)
    if key is None:
        raise OSError(f"无法读取画风档案：{md_path}")
    with _STYLE_CACHE_LOCK:
        hit = _STYLE_INFO_CACHE.get(key)
    if hit is not None:
        return hit
    info = read_md(md_path)
    with _STYLE_CACHE_LOCK:
        if len(_STYLE_INFO_CACHE) >= _STYLE_CACHE_LIMIT:
            _STYLE_INFO_CACHE.clear()
        _STYLE_INFO_CACHE[key] = info
    return info

def _cached_sha1(image_path: Path) -> str:
    key = _file_cache_key(image_path)
    if key is None:
        return ""
    with _STYLE_CACHE_LOCK:
        hit = _STYLE_SHA1_CACHE.get(key)
    if hit is not None:
        return hit
    try:
        value = _sha1_file(image_path)
    except OSError:
        return ""
    with _STYLE_CACHE_LOCK:
        if len(_STYLE_SHA1_CACHE) >= _STYLE_CACHE_LIMIT:
            _STYLE_SHA1_CACHE.clear()
        _STYLE_SHA1_CACHE[key] = value
    return value

def style_image_for_sha1(sha1: str) -> str:
    """缩略图懒生成用：最近一次 styles 扫描登记的 sha1 → 样图路径。"""
    with _STYLE_CACHE_LOCK:
        return _STYLE_IMAGE_BY_SHA1.get(str(sha1 or "").lower(), "")

def _style_signature(lib_dir: Path) -> tuple:
    rows = []
    try:
        children = sorted(Path(lib_dir).iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return ()
    for child in children:
        if not child.is_file() or child.suffix.lower() not in (".md", ".json"):
            continue
        try:
            stat = child.stat()
        except OSError:
            continue
        rows.append((child.name, int(stat.st_mtime_ns), int(stat.st_size)))
    # images/ 的目录 mtime 在样图增删时会变：缓存必须跟着失效
    try:
        stat = (Path(lib_dir) / "images").stat()
        rows.append((".__images__", int(stat.st_mtime_ns), 0))
    except OSError:
        pass
    return tuple(rows)

def _style_key_of_md(path: Path) -> str:
    text = _read_text(path)
    groups, all_loras = _md_groups(text)
    return _style_core_key(
        _md_model(text), _md_block(text, "正向提示词"), _md_block(text, "负向提示词"),
        groups, all_loras, _md_sampler_line(text), _md_trigger(text), _md_note(text),
    )

def _style_key_of_payload(payload: dict) -> str:
    groups = _normalize_groups((payload or {}).get("groups"))
    all_loras = [lora for group in groups for lora in group.get("loras") or []]
    sampler = (payload or {}).get("sampler")
    sampler_text = _sampler_text(sampler if isinstance(sampler, dict) else {})
    payload = payload if isinstance(payload, dict) else {}
    return _style_core_key(
        payload.get("model"), payload.get("positive"),
        payload.get("negative"), groups, all_loras, sampler_text,
        payload.get("trigger"), payload.get("note"),
    )

def _index_style_library(lib_dir: Path) -> dict:
    """画风库判重索引：正文指纹 → 档案；源图 sha1 → 档案。"""
    lib_dir = Path(lib_dir)
    signature = _style_signature(lib_dir)
    cache_key = "style:" + str(lib_dir).lower()
    cached = _cache_fetch(cache_key, signature)
    if cached is not None:
        return cached
    index = {"body": {}, "source": {}}
    try:
        files = sorted(lib_dir.glob("*.md"), key=lambda p: p.name.lower())
    except OSError:
        files = []
    for path in files:
        if path.name in SKIP_MD or not path.is_file():
            continue
        try:
            key = _style_key_of_md(path)
        except Exception:  # noqa: BLE001 - 单个坏档案不拖死索引
            continue
        if key and key not in index["body"]:
            index["body"][key] = {"path": str(path), "image": _md_image(_read_text(path))}
        try:
            text = _read_text(path)
        except OSError:
            continue
        src_hash, img_hash = _style_hash_pair(text)
        if src_hash and img_hash:
            image = _md_image(text)
            if _valid_source_hit(lib_dir, image, img_hash):
                index["source"].setdefault(src_hash, {
                    "path": str(path), "image": image,
                })
    for digest, hit in _load_source_index(lib_dir, "style").items():
        if not isinstance(hit, dict):
            continue
        image = str(hit.get("image") or "")
        image_sha1 = str(hit.get("image_sha1") or "")
        if _valid_source_hit(lib_dir, image, image_sha1):
            index["source"].setdefault(str(digest).lower(), {
                "path": str(hit.get("path") or ""),
                "image": image,
            })
    _cache_store(cache_key, signature, index)
    return index

def find_cross_duplicate(kind: str, payload: dict, libraries: list[dict],
                         exclude_path: Path | None = None) -> dict | None:
    """在所有已启用库中找完全一致条目；`exclude_path` 排除目标库自己。

    kind="prompt"：payload 需有 `text`（可选 `digest`）；
    kind="style"：payload 需有 `key`（可选 `digest`）。
    返回 `{library_id, library_name, path, image, match, sha1}` 或 None。
    """
    exclude = _real(exclude_path) if exclude_path is not None else None
    wanted_type = "prompt-json" if kind == "prompt" else "style-md"
    wanted_key = (_prompt_key(payload.get("text")) if kind == "prompt"
                  else str(payload.get("key") or ""))
    digest = str(payload.get("digest") or "").strip().lower()
    for lib in libraries or []:
        if not isinstance(lib, dict):
            continue
        if str(lib.get("type") or "") != wanted_type or lib.get("enabled") is False:
            continue
        try:
            lib_path = _library_path(lib)
        except CliError:
            continue
        if exclude is not None and _real(lib_path) == exclude:
            continue
        if kind == "prompt":
            index = _index_prompt_library(lib_path)
            hit = index["text"].get(wanted_key) if wanted_key else None
            match = "text"
            if hit is None and digest:
                hit = index["source"].get(digest)
                match = "source"
        else:
            index = _index_style_library(lib_path)
            hit = index["body"].get(wanted_key) if wanted_key else None
            match = "text"
            if hit is None and digest:
                hit = index["source"].get(digest)
                match = "source"
        if hit is None:
            continue
        return {
            "library_id": str(lib.get("id") or ""),
            "library_name": str(lib.get("name") or lib.get("id") or ""),
            "library_type": wanted_type,
            "path": str(hit.get("path") or ""),
            "image": str(hit.get("image") or ""),
            "match": match,
            "sha1": digest,
        }
    return None

def _cross_duplicate_message(dup: dict, kind: str) -> str:
    label = "提示词库" if kind == "prompt" else "画风库"
    library = dup.get("library_name") or dup.get("library_id") or "其它库"
    if dup.get("match") == "source":
        return f"{label}「{library}」已有完全相同的源图，已跳过录入。"
    return f"{label}「{library}」已有完全一致的{'提示词' if kind == 'prompt' else '档案'}，已跳过录入。"

def _one_line(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()

def _normalize_groups(raw) -> list[dict]:
    groups = []
    for group in raw or []:
        if not isinstance(group, dict):
            continue
        stage = str(group.get("stage") or "main").strip().lower() or "main"
        loras = []
        for item in group.get("loras") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            model_w = _as_float(item.get("model_weight"), 1.0)
            clip_w = _as_float(item.get("clip_weight"))
            loras.append({
                "name": name,
                "model_weight": model_w,
                "clip_weight": model_w if clip_w is None else clip_w,
                "active": _as_bool(item.get("active"), True),
                "local": item.get("local") if isinstance(item.get("local"), bool) else None,
            })
        groups.append({"stage": stage, "loras": loras})
    return groups

def _stage_label(stage: str) -> str:
    key = str(stage or "").strip().lower()
    if key in STAGE_LABEL:
        return STAGE_LABEL[key]
    if "moss" in key:
        return STAGE_LABEL["moss"]
    if "krea" in key or "k2" in key:
        return STAGE_LABEL["krea"]
    return f"{key} 段" if key else STAGE_LABEL["main"]

def _sampler_text(sampler: dict) -> str:
    parts = []
    steps = sampler.get("steps")
    if steps is not None:
        parts.append(f"steps {steps}")
    cfg = _as_float(sampler.get("cfg"))
    if cfg is not None and math.isfinite(cfg):
        parts.append(f"cfg {cfg:.1f}" if cfg == int(cfg) else f"cfg {cfg:g}")
    if sampler.get("sampler"):
        parts.append(str(sampler["sampler"]))
    if sampler.get("scheduler"):
        parts.append(str(sampler["scheduler"]))
    if sampler.get("seed") is not None:
        parts.append(f"seed {sampler['seed']}")
    return " / ".join(parts)

def _render_style_md(model: str, source: str, slug: str, date: str, positive: str,
                     negative: str, groups: list[dict], sampler: dict, image_rel: str,
                     title: str = "", trigger: str = "", note: str = "",
                     src_sha1: str = "", image_sha1: str = "") -> str:
    title_model = model or "未标注底模"
    head = _one_line(title) or f"{title_model} · {source or '未标注来源'} · {slug}（{date}）"
    lines = [f"# {head}", ""]
    if src_sha1:
        # 隐藏注释：sidecar 丢失/库目录移动后，仍能按源图精确判重；
        # image_sha1 用来确认样图没有被删除/覆盖。
        lines.append(f"<!-- intake-src-sha1: {src_sha1} -->")
    if image_sha1:
        lines.append(f"<!-- intake-image-sha1: {image_sha1} -->")
    lines.append(f"- **来源**：{_one_line(source)}")
    lines.append(f"- **底模**：{f'**{model}**' if model else ''}")
    lines.append(f"- **触发词**：{_one_line(trigger)}")
    lines.append("- **置顶**：否")
    lines.append("- **本地对照**：未检测")
    if image_rel:  # N9：没有样图（缺 Pillow / 写图失败）时整行省略，不写空值
        lines.append(f"- 示例图：{image_rel}")
    lines.append("")

    active_groups = [g for g in groups if any(l["active"] for l in g["loras"])]
    if active_groups:
        lines.append("## 启用清单（分组）")
        lines.append("")
        last = len(active_groups) - 1
        for index, group in enumerate(active_groups):
            active = [l for l in group["loras"] if l["active"]]
            lines.append(f"### {_stage_label(group['stage'])}")
            lines.append("")
            if index == last:
                # 末段用 4 列表格（旧脚本 parse() 只认这种），权重单值
                lines.append("| # | LoRA | 权重 | 本地 |")
                lines.append("|---|---|---:|---|")
                for row, lora in enumerate(active, 1):
                    local = lora.get("local")
                    mark = "✅" if local is True else "❌" if local is False else "未检测"
                    lines.append(f"| {row} | `{lora['name']}` | {_fmt_w(lora['model_weight'])} | {mark} |")
            else:
                for lora in active:
                    lines.append(f"- `{lora['name']}` {_fmt_w(lora['model_weight'])}")
            lines.append("")

    inactive = [lora for g in groups for lora in g["loras"] if not lora["active"]]
    if inactive:
        lines.append("## 未启用（不计入复制串）")
        lines.append("")
        for lora in inactive:
            lines.append(f"- `{lora['name']}` {_fmt_w(lora['model_weight'])}")
        lines.append("")

    lines.append("## 正向提示词")
    lines.append("")
    lines.append("```")
    lines.append(positive)
    lines.append("```")
    lines.append("")
    lines.append("## 负向提示词")
    lines.append("")
    lines.append("```")
    lines.append(negative)
    lines.append("```")
    lines.append("")
    lines.append("## 备注")
    lines.append("")
    note_line = _one_line(note)
    if note_line:
        lines.append(f"- **备注**：{note_line}")
    # diff 行顺序必须与 md 目标行一致：先 active 表格，再未启用小节；
    # 否则同名同 model 的 active/inactive diff 会互相错配。
    ordered_loras = [lora for g in groups for lora in g["loras"] if lora["active"]]
    ordered_loras += [lora for g in groups for lora in g["loras"] if not lora["active"]]
    diffs = [
        f"`{lora['name']}` 模型 {_fmt_w(lora['model_weight'])} / CLIP {_fmt_w(lora['clip_weight'])}"
        for lora in ordered_loras
        if abs(lora["model_weight"] - lora["clip_weight"]) > 1e-9
    ]
    # 隐藏的逐行 CLIP 映射：同名同 model 的重复行/active-inactive 混排时，
    # 只靠可见 diff 无法知道哪一行对应哪个 CLIP；解析时按 md 行序一一对应。
    if ordered_loras:
        clip_map = ",".join(_fmt_w(lora["clip_weight"]) for lora in ordered_loras)
        lines.append(f"<!-- intake-clip-map: {clip_map} -->")
    lines.append("- CLIP 权重差异：" + ("；".join(diffs) if diffs else "无"))
    lines.append(f"- **采样**：{_sampler_text(sampler)}")
    lines.append("")
    return "\n".join(lines)

def _free_md_path(lib_dir: Path, stem: str) -> Path:
    candidate = Path(lib_dir) / f"{stem}.md"
    index = 2
    while candidate.exists():
        candidate = Path(lib_dir) / f"{stem}-{index}.md"
        index += 1
    return candidate

def _update_style_image_refs(text: str, image_rel: str, src_sha1: str,
                             image_sha1: str, *, newline: str | None = None) -> str:
    """只改 md 的样图行与两个隐藏 hash 注释，保留正文/表格/备注。

    `newline` 缺省按原文件推断（CRLF 档案写回仍是 CRLF，不整份换成 LF）；
    围栏里的同形状行是提示词正文，删除/替换一律不碰。
    """
    raw = str(text or "")
    nl = newline or ("\r\n" if "\r\n" in raw else "\n")
    lines = raw.splitlines()
    fences = _fence_flags(lines)
    kept = [
        line for index, line in enumerate(lines)
        if fences[index]
        or (not _SRC_SHA1_RE.fullmatch(line.strip())
            and not _IMAGE_SHA1_RE.fullmatch(line.strip()))
    ]
    comments = []
    if src_sha1:
        comments.append(f"<!-- intake-src-sha1: {src_sha1} -->")
    if image_sha1:
        comments.append(f"<!-- intake-image-sha1: {image_sha1} -->")
    header = 1 if kept and kept[0].startswith("# ") else 0
    kept[header:header] = comments
    fences = _fence_flags(kept)
    image_line = f"- 示例图：{image_rel}"
    replaced = False
    for index, line in enumerate(kept):
        if fences[index]:
            continue
        if _IMAGE_LINE_RE.match(line):
            kept[index] = image_line
            replaced = True
            break
    if not replaced:
        insert_at = None
        for index, line in enumerate(kept):
            if fences[index]:
                continue
            if line.startswith("- **本地对照**") or line.startswith("- **置顶**"):
                insert_at = index + 1
        if insert_at is None:
            # 兜底插到标题/注释之后；若 header 本身落在围栏里（畸形档案），
            # 插到围栏之前，绝不把结构行写进提示词正文。
            base = min(header + len(comments) + 1, len(kept))
            first_fence = next((i for i, flag in enumerate(fences) if flag), None)
            insert_at = first_fence if first_fence is not None and first_fence < base else base
        kept.insert(insert_at, image_line)
    body = nl.join(kept).rstrip("\r\n")
    # 保留原文件末尾空行数（旧实现统一压成一个，畸形/手写档案会被改写形状）
    tail = raw[len(raw.rstrip("\r\n")):]
    return body + nl * tail.count("\n")

def _read_md_raw(path: Path) -> tuple[str, bool]:
    """读 md 并保留 BOM 信息：写回时 `_write_md_raw` 原样补回。"""
    raw = Path(path).read_bytes()
    has_bom = raw.startswith(_BOM)
    body = raw[len(_BOM):] if has_bom else raw
    return body.decode("utf-8", errors="replace"), has_bom

def _write_md_raw(path: Path, text: str, has_bom: bool) -> None:
    data = text.encode("utf-8")
    if has_bom:
        data = _BOM + data
    _backup(Path(path))
    _atomic_write_bytes(Path(path), data)

_DIFF_ANCHOR = "- CLIP 权重差异"

def _fmt_map(value) -> str:
    """`intake-clip-map` 的数值格式：定点小数、去尾零，保留原精度。

    `_fmt_w` 是给渲染用的两位小数格式；回填映射要跟旧档案的 diff 原值一致，
    量化会改变画风指纹。不能用 `%g`：`1e-05` / `1e+06` 这类科学计数法不在
    `_CLIP_MAP_RE` 的字符集里，写进去解析不到，二次回填会重复插行。
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "0"
    text = f"{number:.10f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0", "-") else text

def clip_map_candidate(text: str) -> tuple[str, str]:
    """推断可写回的 `intake-clip-map`：(映射串, 状态)。

    状态：
    - `has_map`：档案已有映射，什么都不做；
    - `no_diff`：没有 CLIP 差异行（或差异行为空），无需映射；
    - `ok`：每一条差异都能无歧义落到某一行 → 可以写回；
    - `ambiguous`：同名同 model 有多行、但只有部分行带 diff（无法知道是哪一行），
      或差异行指向 md 里解析不到的行 → 不猜、不改。

    无歧义的判据：按 `(名字, model 权重)` 分组后，差异条数必须为 0 或恰好等于
    该组行数——写档案时 diff 就是按行序生成的，条数对齐才能按行序一一对应。
    差异只可能来自含 `- CLIP 权重差异` 的行：没有该行即 `no_diff`。
    """
    raw = str(text or "")
    if _CLIP_MAP_RE.search(_structure_text(raw)):
        return "", "has_map"
    rows = _style_rows(raw)
    if not rows:
        return "", "no_diff"
    lines = raw.splitlines()
    fences = _fence_flags(lines)
    entries: list[tuple[str, str, str]] = []
    for index, line in enumerate(lines):
        if fences[index] or _DIFF_ANCHOR not in line:
            continue
        entries = _CLIP_DIFF_RE.findall(line)
        break
    if not entries:
        return "", "no_diff"
    buckets: dict[tuple, list[int]] = {}
    for pos, lora in enumerate(rows):
        key = (_lora_key(lora["name"]), round(float(lora["model_weight"]), 3))
        buckets.setdefault(key, []).append(pos)
    counts: dict[tuple, int] = {}
    for name, model_w, _clip in entries:
        key = (_lora_key(name), round(float(model_w), 3))
        counts[key] = counts.get(key, 0) + 1
    if set(counts) - set(buckets):
        return "", "ambiguous"
    for key, positions in buckets.items():
        found = counts.get(key, 0)
        if found not in (0, len(positions)):
            return "", "ambiguous"
    return ",".join(_fmt_map(lora["clip_weight"]) for lora in rows), "ok"

def backfill_clip_maps(lib_dirs: list[Path] | None, *, dry_run: bool = True) -> dict:
    """给旧画风档案补写 `<!-- intake-clip-map: ... -->`（受控重建）。

    默认 `dry_run=True` 只出报告；`False` 才落盘（写前 `backups/` 备份，保留
    BOM 与 CRLF）。有歧义的档案跳过并列进报告，不做猜测性写入。
    """
    report: dict = {"dry_run": bool(dry_run), "files": [], "written": 0, "skipped": {}}
    for lib_dir in lib_dirs or []:
        lib_dir = Path(lib_dir)
        try:
            files = sorted(lib_dir.glob("*.md"), key=lambda p: p.name.lower())
        except OSError:
            continue
        for path in files:
            if path.name in SKIP_MD or not path.is_file():
                continue
            try:
                text, has_bom = _read_md_raw(path)
            except OSError:
                continue
            clip_map, status = clip_map_candidate(text)
            row = {"file": str(path), "status": status, "clip_map": clip_map}
            if status == "ok" and not dry_run:
                nl = "\r\n" if "\r\n" in text else "\n"
                lines = text.splitlines()
                fences = _fence_flags(lines)
                anchor = None
                for index, line in enumerate(lines):
                    if not fences[index] and _DIFF_ANCHOR in line:
                        anchor = index
                        break
                if anchor is None:  # `clip_map_candidate` 已要求有 diff 行，理论不可达
                    row["status"] = status = "ambiguous"
                else:
                    lines.insert(anchor, f"<!-- intake-clip-map: {clip_map} -->")
                    new_text = nl.join(lines)
                    if text.endswith(("\n", "\r")):  # 保留原文件末尾换行
                        new_text += nl
                    _write_md_raw(path, new_text, has_bom)
                    report["written"] += 1
            report["files"].append(row)
            if status != "ok":
                report["skipped"][status] = report["skipped"].get(status, 0) + 1
    return report

def _import_style_impl(lib: dict, payload: dict, vault: Path | None = None, *,
                       cross_libs: list[dict] | None = None, allow_cross: bool = False) -> dict:
    lib_type = str((lib or {}).get("type") or "style-md")
    if lib_type != "style-md":
        raise CliError("bad_param", f"库类型不是 style-md：{lib_type}")
    payload = dict(payload or {})
    lib_dir = _library_path(lib, vault)

    slug = _sanitize(str(payload.get("slug") or "").strip() or "untitled")
    model = str(payload.get("model") or "").strip()
    source = str(payload.get("source") or "").strip()
    positive = str(payload.get("positive") or "").strip()
    negative = str(payload.get("negative") or "").strip()
    groups = _normalize_groups(payload.get("groups"))
    sampler = payload.get("sampler") if isinstance(payload.get("sampler"), dict) else {}
    title = _one_line(payload.get("title"))
    trigger = _one_line(payload.get("trigger"))
    note = _one_line(payload.get("note"))
    today = datetime.now().strftime("%Y-%m-%d")
    stem = f"{today}-{_sanitize(model or 'model')}-{slug}"
    thumb_src = str(payload.get("thumb_src") or "").strip()
    image_digest, image_size = _image_digest(thumb_src) if thumb_src else ("", 0)
    if cross_libs and not allow_cross:
        payload_key = _style_key_of_payload({
            "model": model,
            "positive": positive,
            "negative": negative,
            "groups": groups,
            "sampler": sampler,
            "trigger": trigger,
            "note": note,
        })
        match_keys = {"key": payload_key, "digest": image_digest}
        target_dup = find_cross_duplicate("style", match_keys, [lib])
        cross_dup = None
        if target_dup is None:
            cross_dup = find_cross_duplicate(
                "style", match_keys, cross_libs, exclude_path=lib_dir)
        if cross_dup is not None:
            return {
                "ok": True,
                "path": str(cross_dup.get("path") or ""),
                "title": title,
                "skipped": True,
                "updated": False,
                "image": str(cross_dup.get("image") or ""),
                "duplicate": True,
                "duplicate_of": str(cross_dup.get("path") or ""),
                "duplicate_library": {
                    "id": cross_dup.get("library_id") or "",
                    "name": cross_dup.get("library_name") or "",
                    "type": "style-md",
                },
                "matched": {"library": cross_dup.get("library_name") or "",
                            "match": cross_dup.get("match") or ""},
                "message": _cross_duplicate_message(cross_dup, "style"),
            }

    lib_dir.mkdir(parents=True, exist_ok=True)
    with _lib_lock(lib_dir):
        sampler_text = _sampler_text(sampler)
        # 先查正文：同一条画风换 slug/日期再导入也不该生成第二份档案
        body_dup = _find_style_duplicate(lib_dir, model, positive, negative, groups,
                                         sampler_text, trigger, note)
        if body_dup is not None:
            old_path = Path(body_dup["path"])
            old_text, old_bom = _read_md_raw(old_path)
            old_image = _md_image(old_text)
            _, old_img_hash = _style_hash_pair(old_text)
            current_hash = _stored_image_sha1(lib_dir, old_image)
            image_valid = bool(old_image) and (
                (current_hash == old_img_hash) if old_img_hash else bool(current_hash)
            )
            if not image_valid and thumb_src and Path(thumb_src).is_file():
                stem = _free_image_stem(lib_dir, slug)
                if _write_style_image(lib_dir, stem, Path(thumb_src)):
                    image_rel = f"images/{stem}.jpg"
                    stored_hash = _stored_image_sha1(lib_dir, image_rel)
                    updated_text = _update_style_image_refs(
                        old_text, image_rel, image_digest, stored_hash)
                    if updated_text != old_text:
                        _write_md_raw(old_path, updated_text, old_bom)
                    _record_source_image(lib_dir, "style", image_digest, image_rel)
                    return {
                        "ok": True,
                        "path": str(old_path),
                        "title": title,
                        "skipped": True,
                        "updated": True,
                        "image": image_rel,
                        "duplicate": True,
                        "duplicate_of": str(old_path),
                        "message": "画风正文已存在，已补上缺失/被覆盖的样图。",
                    }
            return {
                "ok": True,
                "path": str(old_path),
                "title": title,
                "skipped": True,
                "image": "" if not image_valid else old_image,
                "duplicate": True,
                "duplicate_of": str(old_path),
                "message": ("画风正文与库中已有档案完全一致，已跳过录入。"
                            if image_valid else
                            "画风正文已存在，但旧样图缺失/被覆盖；本次未带有效样图，未修复。"),
            }
        image_dup = _find_image_duplicate(lib_dir, "style", image_digest, image_size)
        if image_dup is None:
            image_dup = _find_style_source_duplicate(lib_dir, image_digest)
        if image_dup is not None:
            return {
                "ok": True,
                "path": str(image_dup.get("path") or ""),
                "title": title,
                "skipped": True,
                "image": str(image_dup.get("image") or ""),
                "duplicate": True,
                "duplicate_of": str(image_dup.get("path") or ""),
                "message": "画风库中已有完全相同的图片，已跳过录入。",
            }

        image_rel = ""
        image_stem = _free_image_stem(lib_dir, slug)
        if thumb_src and _write_style_image(lib_dir, image_stem, Path(thumb_src)):
            image_rel = f"images/{image_stem}.jpg"
        stored_image_hash = _stored_image_sha1(lib_dir, image_rel) if image_rel else ""
        text = _render_style_md(model, source, slug, today, positive, negative,
                                groups, sampler, image_rel, title=title,
                                trigger=trigger, note=note,
                                src_sha1=image_digest if image_rel else "",
                                image_sha1=stored_image_hash)
        # 内容摘要跨库稳定，切换索引后不会误用相同 ID 的另一张图。
        asset = str(payload.get('asset_sha256') or '')
        if re.fullmatch('[0-9a-f]{64}', asset):
            lines = text.splitlines(keepends=True)
            lines.insert(1, f'<!-- intake-asset-sha256: {asset} -->' + chr(10))
            text = ''.join(lines)
        md_path = lib_dir / f"{stem}.md"
        if md_path.is_file():
            if _read_text(md_path) == text:
                # 命中已有档案时也要把样图报回去，否则调用方/面板会误显示“无样图”
                existing_image = image_rel or _md_image(_read_text(md_path))
                return {"ok": True, "path": str(md_path), "title": title,
                        "skipped": True, "image": existing_image,
                        "duplicate": True, "duplicate_of": str(md_path),
                        "message": "画风正文与库中已有档案完全一致，已跳过录入。"}
            md_path = _free_md_path(lib_dir, stem)  # 不覆盖既有档案
        _atomic_write_text(md_path, text)
        _record_source_image(lib_dir, "style", image_digest, image_rel)
    return {"ok": True, "path": str(md_path), "title": title, "skipped": False,
            "image": image_rel, "duplicate": False, "message": ""}

def import_style(lib: dict, payload: dict, vault: Path | None = None, *,
                 cross_libs: list[dict] | None = None, allow_cross: bool = False) -> dict:
    """跨库判重 + 写入串行化：避免两个并发导入各写一份。"""
    with _CROSS_LOCK:
        return _import_style_impl(
            lib, payload, vault,
            cross_libs=cross_libs, allow_cross=allow_cross,
        )

def _replace_or_insert_pin(lines: list[str], line: str) -> None:
    """只在 header 块内替换「置顶」行；没有就在 header 块末尾插入，围栏内一律不动。"""
    fences = _fence_flags(lines)
    end = _header_end(lines, fences)
    for index in range(end):
        if not fences[index] and _PIN_LINE_RE.match(lines[index]):
            lines[index] = line
            return
    insert_at = end
    while insert_at > 0 and lines[insert_at - 1].strip() == "":
        insert_at -= 1
    lines.insert(insert_at, line)

def pin(md_path: Path, pinned: bool) -> dict:
    md_path = Path(md_path)
    vault = _active_vault()
    if vault is not None:
        resolved = resolve_within(vault, md_path)
        if resolved is None:
            raise CliError("bad_param", f"档案路径越出 vault：{md_path}")
        md_path = resolved
    if not md_path.is_file():
        # 允许只传文件名：在 vault 的库目录里找同名档案
        found = _find_md_by_name(md_path.name) if vault is not None else None
        if found is None:
            raise CliError("not_found", f"档案不存在：{md_path}")
        md_path = found
    flag = _as_bool(pinned, False)
    line = "- **置顶**：" + ("是" if flag else "否")
    with _lib_lock(md_path.parent):
        # 与 api.edit 同口径：BOM 只在读时剥离，写回时原样补上（pin 不许吞原文件 BOM）
        raw = md_path.read_bytes()
        has_bom = raw.startswith(_BOM)
        text = raw[len(_BOM):].decode("utf-8", errors="replace") if has_bom else raw.decode("utf-8", errors="replace")
        newline = "\r\n" if "\r\n" in text else "\n"
        lines = text.split(newline)
        _replace_or_insert_pin(lines, line)
        new_text = newline.join(lines)
        if new_text != text:
            data = new_text.encode("utf-8")
            if has_bom:
                data = _BOM + data
            _backup(md_path)
            _atomic_write_bytes(md_path, data)
    return {"file": str(md_path), "pinned": flag}

def _find_md_by_name(name: str) -> Path | None:
    vault = _io._ACTIVE_VAULT
    if vault is None:
        return None
    hits = sorted(p for p in vault.glob(f"libraries/*/{name}") if p.is_file())
    return hits[0] if len(hits) == 1 else None

def _md_sections(text: str, level: int) -> list[tuple[str, str]]:
    """`level` 级标题 → 正文；围栏内的同形状标题是提示词正文，不算小节。"""
    lines = str(text or "").splitlines()
    fences = _fence_flags(lines)
    text = "\n".join("" if fences[index] else line for index, line in enumerate(lines))
    head = re.compile(rf"(?m)^#{{{level}}}\s+(.+?)\s*$")
    higher = re.compile(rf"(?m)^#{{1,{level - 1}}}\s")
    marks = list(head.finditer(text))
    sections = []
    for index, mark in enumerate(marks):
        start = mark.end()
        end = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        cut = higher.search(text, start, end)
        if cut:
            end = cut.start()
        sections.append((mark.group(1), text[start:end]))
    return sections

def _parse_weight_cell(cell: str):
    cell = str(cell or "").strip()
    match = re.match(r"([+-]?\d+(?:\.\d+)?)\s*/\s*([+-]?\d+(?:\.\d+)?)", cell)
    if match:
        return float(match.group(1)), float(match.group(2))
    match = re.match(r"([+-]?\d+(?:\.\d+)?)", cell)
    if match:
        weight = float(match.group(1))
        return weight, weight
    return None

def _md_loras(text: str, active: bool = True) -> list[dict]:
    """LoRA 表格/列表行；围栏里的同形状行是提示词正文，跳过。"""
    loras = []
    lines = str(text or "").splitlines()
    fences = _fence_flags(lines)
    for index, line in enumerate(lines):
        if fences[index]:
            continue
        line = line.strip()
        match = re.match(r"\|\s*\d+\s*\|\s*`([^`]+)`[^|]*\|([^|]*)\|(.*)$", line)
        if match:
            name = match.group(1).strip()
            weights = _parse_weight_cell(match.group(2))
            rest = match.group(3)
            local = True if "✅" in rest else False if "❌" in rest else None
            if name and weights:
                loras.append({
                    "name": name,
                    "model_weight": weights[0],
                    "clip_weight": weights[1],
                    "active": active,
                    "local": local,
                })
            continue
        match = re.match(r"^-\s*`([^`]+)`\s*([+-]?\d+(?:\.\d+)?)\b", line)
        if match:
            name = match.group(1).strip()
            weight = float(match.group(2))
            if name:
                loras.append({
                    "name": name,
                    "model_weight": weight,
                    "clip_weight": weight,
                    "active": active,
                    "local": None,
                })
    return loras

def _drop_inactive_section(text: str) -> str:
    """剥掉 `## 未启用` 节（含标题行、到下一个 `## ` 为止），围栏内的行不动。

    只有老档案回退全文扫 LoRA 时才会用到；不剥的话未启用条目会被当成 active。
    """
    lines = text.splitlines()
    fences = _fence_flags(lines)
    kept = []
    skipping = False
    for index, line in enumerate(lines):
        if not fences[index] and _H2_RE.match(line):
            skipping = "未启用" in line
            if skipping:
                continue
        if not skipping:
            kept.append(line)
    return "\n".join(kept)

def _md_inactive_loras(text: str) -> list[dict]:
    """`## 未启用（不计入复制串）` 节里的 LoRA（active=False）。"""
    for title, body in _md_sections(text, 2):
        if "未启用" in title:
            return _md_loras(body, active=False)
    return []

def _stage_of_title(title: str) -> str:
    text = str(title or "").lower()
    if "moss" in text:
        return "moss"
    if "krea" in text or "k2" in text:
        return "krea"
    if "main" in text or "主体" in text:
        return "main"
    return _sanitize(str(title).replace("段", ""), "main")

def _guess_stage(model: str) -> str:
    text = str(model or "").upper()
    if "MOSS" in text:
        return "moss"
    if "KREA" in text or "K2" in text:
        return "krea"
    if "ANIMA" in text:
        return "anima"
    return "main"

_CLIP_DIFF_RE = re.compile(r"`([^`]+)`\s*模型\s*([+-]?\d+(?:\.\d+)?)\s*/\s*CLIP\s*([+-]?\d+(?:\.\d+)?)")

_CLIP_MAP_RE = re.compile(r"<!--\s*intake-clip-map:\s*([0-9.,+\- ]*)\s*-->", re.I)

def _apply_clip_diff(text: str, groups: list[dict],
                     extra_loras: list[dict] | None = None) -> None:
    """md 存单值权重，CLIP 差异在备注里；读回时补上，复制串才不丢件。

    `extra_loras` 用于未启用节：inactive 行也要恢复 CLIP 权重，否则正文指纹
    会把 clip=0.6 和 clip=0.8 当成同一条。

    隐藏注释与 `- CLIP 权重差异` 行都只认围栏外的行：提示词正文里出现同形状
    文本时（兼容格式）不能当结构数据用。
    """
    targets = [lora for group in groups for lora in group["loras"]]
    targets.extend(extra_loras or [])
    lines = str(text or "").splitlines()
    fences = _fence_flags(lines)
    map_match = _CLIP_MAP_RE.search(_structure_text(text))
    if map_match and targets:
        try:
            values = [float(part) for part in re.split(r"[, ]+", map_match.group(1).strip()) if part]
        except ValueError:
            values = []
        if len(values) == len(targets):
            for lora, value in zip(targets, values):
                lora["clip_weight"] = value
            return

    for index, line in enumerate(lines):
        if fences[index]:
            continue
        if "CLIP 权重差异" not in line:
            continue
        used = set()
        for name, model_w, clip_w in _CLIP_DIFF_RE.findall(line):
            # 旧 md 没有 clip map：保守地一行一 diff，避免覆盖全部同名行
            for pos, lora in enumerate(targets):
                if pos in used:
                    continue
                if lora["name"] == name and abs(lora["model_weight"] - float(model_w)) < 5e-3:
                    lora["clip_weight"] = float(clip_w)
                    used.add(pos)
                    break

def _md_groups(text: str) -> tuple[list[dict], list[dict]]:
    """读 md 的 LoRA 分组，同时返回完整 LoRA 列表（含未启用）。

    - `groups[].loras` 只含 active（显示 / 复制串用）；
    - `all_loras` 含 `## 未启用（不计入复制串）` 节里的条目（active=False），
      供 `style_signature` 计算「同一套 LoRA」——只改权重或启用状态不算换风格。

    老档案没有 `### xxx 段` 时回退全文扫；回退前先剥掉 `## 未启用` 节，
    否则未启用条目会被当成 active（N7）。
    """
    groups, _inactive, all_loras = _md_groups_detailed(text)
    return groups, all_loras

def _md_groups_detailed(text: str) -> tuple[list[dict], list[dict], list[dict]]:
    """`(groups, inactive, all_loras)`：inactive 已经过 `_apply_clip_diff`。

    `clipmap` 回填要按 md 行序写映射，必须拿到「补过 CLIP 的 inactive 行」；
    再调 `_md_inactive_loras` 重新解析会得到未补的 `clip_weight`（P1）。
    """
    groups = []
    for title, body in _md_sections(text, 3):
        if "段" not in title and not re.search(r"moss|krea|k2|main", title, re.I):
            continue
        loras = _md_loras(body)
        if loras:
            groups.append({"stage": _stage_of_title(title), "loras": loras})
    if not groups:
        loras = _md_loras(_drop_inactive_section(text))
        if loras:
            groups.append({"stage": _guess_stage(_md_model(text)), "loras": loras})
    inactive = _md_inactive_loras(text)
    _apply_clip_diff(text, groups, inactive)
    all_loras = []
    for group in groups:
        all_loras.extend(group["loras"])
    all_loras.extend(inactive)
    return groups, inactive, _canonical_lora_list(all_loras)

def _style_rows(text: str) -> list[dict]:
    """md 的 LoRA 行，按书写顺序：分段 active（md 序）→ 未启用（md 序）。

    `_render_style_md` 的 diff 行与 `intake-clip-map` 都按这个顺序生成；
    回填/解析必须用同一个顺序才能逐行对齐。inactive 行取自 `_md_groups_detailed`
    的同一份列表——已经补过 CLIP，不能重新解析（否则回填会写错未启用行的值）。
    """
    groups, inactive, _all_loras = _md_groups_detailed(text)
    return [lora for group in groups for lora in group["loras"]] + inactive

def _md_model(text: str) -> str:
    match = re.search(r"\*\*(?:底模|模型)\*\*\s*[：:]\s*\*\*(.+?)\*\*", text)
    if match:
        return match.group(1).strip()
    match = re.search(r"(?m)^-\s*\*\*(?:底模|模型)\*\*\s*[：:]\s*(.+)$", text)
    return match.group(1).strip() if match else ""

_PIN_VALUE_RE = re.compile(r"\*\*置顶\*\*\s*[：:]\s*(是|true|yes|1|否|false|no|0)", re.I)

def _md_pinned(text: str) -> bool:
    """置顶只看 header 块（首个 `## ` 之前、围栏外）。

    提示词正文里可能出现同形状的 `- **置顶**：是`，那是正文不是元数据；全文件
    `re.search` 会被它带偏（header 没置顶行时误判成已置顶），所以这里按行扫描
    header 块，命中第一条即返回。
    """
    lines = text.splitlines()
    fences = _fence_flags(lines)
    end = _header_end(lines, fences)
    for index in range(end):
        if fences[index]:
            continue
        match = _PIN_VALUE_RE.search(lines[index])
        if match:
            return match.group(1).lower() in ("是", "true", "yes", "1")
    return False

def _md_block(text: str, heading: str) -> str:
    pattern = rf"(?m)^##[^\n]*{re.escape(heading)}[^\n]*(?:\r?\n)+\s*```[^\n]*\r?\n(.*?)```"
    match = re.search(pattern, text, re.S)
    if not match:
        return ""
    return match.group(1).strip().replace("\r\n", "\n")

def _md_title(text: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return ""

def _md_trigger(text: str) -> str:
    """`- **触发词**：<文本>` 的值；编辑表单回填用。

    行尾不用 `$`：CRLF 文本里 `[^\\r\\n]*` 停在 `\\r` 前，`$` 只认 `\\n`。
    """
    match = re.search(r"(?m)^-\s*\*\*触发词\*\*\s*[：:][ \t]*([^\r\n]*)", text)
    return match.group(1).strip() if match else ""

def _md_note(text: str) -> str:
    """备注值：按优先级遍历所有候选，返回第一个非空值（G4'-FIX-4）。

    候选顺序（每一级都在围栏外取，每条规则取最后一条非空值）：

    1. `## 备注` 节内（标题行之后、下一个 `## ` 之前）的 `- **备注**：` 行；
    2. 没有该节、或节内没有非空值 → 回退 header 块（首个 `## ` 之前、围栏外）
       的 `- **备注**：` 旧行；
    3. 两处都没有非空值 → `""`。

    第 1 级为空必须继续往第 2 级走：节存在但节内只有 `- CLIP 权重差异` /
    `- **采样**` 这类行时，老档案的备注仍留在 header 里。曾经的实现在「找到节」
    时就 `return`，于是 `read_md().note == ""`；UI 的 saveEdit 每次提交
    title / trigger / pinned / note 四个字段，用户只改标题保存时就用空串覆盖
    header 旧值——旧值被抹掉（`api._apply_note` 删 header 行 + 节内写空）。

    读侧有这两级回退，写侧 `api._apply_note` 的迁移才不会丢值：UI 会把 header
    旧值回填进表单、随四字段一起提交；`_apply_note` 删除 header 旧行、把同一个
    值写进 `## 备注` 节，之后再读走第 1 级。有节且节内有值时 header 旧行只是
    残留，读侧优先返回节内值。
    """
    lines = text.splitlines()
    fences = _fence_flags(lines)

    # 1) `## 备注` 节内、围栏外的 `- **备注**：` 行：取最后一条非空值。
    heading, end = _note_section(lines, fences)
    if heading is not None:
        value = ""
        for index in range(heading + 1, end):
            if fences[index]:
                continue
            match = _NOTE_LINE_RE.match(lines[index])
            if match:
                current = match.group(1).strip()
                if current:
                    value = current
        if value:
            return value

    # 2) header 块（首个 `## ` 之前、围栏外）的旧行：同样取最后一条非空值。
    header_end = _header_end(lines, fences)
    if heading is not None:  # `##备注` 这类无空格标题：节首也算 header 的终点
        header_end = min(header_end, heading)
    value = ""
    for index in range(header_end):
        if fences[index]:
            continue
        match = _NOTE_LINE_RE.match(lines[index])
        if match:
            current = match.group(1).strip()
            if current:
                value = current

    # 3) 两处都没有非空值。
    return value

def read_md(md_path: Path) -> dict:
    md_path = Path(md_path)
    text = _read_text(md_path)
    # `_md_groups` 已把 CLIP diff（含 hidden clip map）应用到 groups/all_loras；
    # 这里不能再调用一次，否则只有 active groups 作为 targets 会与全量 map 错位。
    groups, all_loras = _md_groups(text)
    linked = re.search(r'^<!-- intake-asset-sha256: ([0-9a-f]{64}) -->$',
                       _structure_text(text, header_only=True), re.M)
    return {
        'asset_sha256': linked[1] if linked else '',
        "title": _md_title(text) or md_path.stem,
        "model": _md_model(text),
        "pinned": _md_pinned(text),
        "trigger": _md_trigger(text),
        "note": _md_note(text),
        "groups": groups,
        "all_loras": all_loras,
        "positive": _md_block(text, "正向提示词"),
        "negative": _md_block(text, "负向提示词"),
        "sampler": _sampler_dict_from_line(_md_sampler_line(text)),
        "image": _md_image(text),
    }

def style_signature(item) -> str:
    """画风签名：LoRA 名字集合（basename、去 .safetensors、casefold）。

    用 `all_loras`（**含未启用**）算：同一套 LoRA 只改权重、顺序或启用状态仍算
    同一风格；调用方没带 `all_loras` 时退回 groups 的 active 列表。
    没有任何 LoRA 的档案返回 `""`，不参与去重。
    """
    loras = item.get("all_loras")
    if not isinstance(loras, list) or not loras:
        loras = [l for g in item.get("groups", []) for l in g.get("loras", [])]
    names = {_lora_key(l.get("name")) for l in loras}
    names.discard("")
    return hashlib.sha1("|".join(sorted(names)).encode()).hexdigest() if names else ""

def _rel_posix(path: Path, root: Path) -> str:
    try:
        return Path(path).relative_to(root).as_posix()
    except ValueError:
        return Path(path).name

def _resolve_style_image(vault: Path, lib_dir: Path, relative: str) -> Path | None:
    """`image` 字段 → 真实文件：先所属库目录，再退到 vault/libraries/* 的其它库。"""
    if not relative:
        return None
    candidate = resolve_within(lib_dir, relative)
    if candidate is not None and candidate.is_file():
        return candidate
    try:
        children = sorted((Path(vault) / "libraries").iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return None
    for child in children:
        if not child.is_dir() or child == Path(lib_dir):
            continue
        candidate = resolve_within(child, relative)
        if candidate is not None and candidate.is_file():
            return candidate
    return None

def _thumb_encoder(thumbs, state):
    if thumbs is None or state is None:
        return False
    try:
        thumbs.pillow_image()
        return True
    except Exception:  # noqa: BLE001 - 缺 Pillow 时列表仍可用
        return False

def _style_item(md_path: Path, lib: dict, lib_dir: Path, vault: Path, *,
                state: Path | None, token: str, thumbs, style_index: dict,
                can_encode: bool, with_thumbs: bool) -> dict | None:
    try:
        info = _cached_md_info(md_path)
    except OSError:
        return None
    groups = []
    for group in info["groups"]:
        active = [l for l in group["loras"] if l.get("active", True)]
        if not active:
            continue
        groups.append({
            "stage": group["stage"],
            "loras": [
                {
                    "name": l["name"],
                    "model_weight": l["model_weight"],
                    "clip_weight": l["clip_weight"],
                }
                for l in active
            ],
            "loras_text": " ".join(
                f"<lora:{l['name']}:{_fmt_w(l['model_weight'])}:{_fmt_w(l['clip_weight'])}>"
                for l in active
            ),
            "loras_rows": "\n".join(
                f"{l['name']}:{_fmt_w(l['model_weight'])}:{_fmt_w(l['clip_weight'])}"
                for l in active
            ),
        })
    image = info.get("image") or ""
    sha1 = ""
    image_path = _resolve_style_image(vault, lib_dir, image)
    if image_path is not None:
        sha1 = _cached_sha1(image_path)
    if not image and not info.get("asset_sha256"):
        # md 没写「示例图」：用 style-index.json 按 md 文件名回填（F2）
        entry = style_index.get(md_path.name)
        if isinstance(entry, dict):
            image = str(entry.get("image") or "")
            sha1 = str(entry.get("sha1") or "").strip().lower()
        image_path = _resolve_style_image(vault, lib_dir, image)
        if image_path is not None:
            sha1 = _cached_sha1(image_path) or sha1
    if image_path is not None and sha1:
        with _STYLE_CACHE_LOCK:
            if len(_STYLE_IMAGE_BY_SHA1) >= _STYLE_CACHE_LIMIT:
                _STYLE_IMAGE_BY_SHA1.clear()
            _STYLE_IMAGE_BY_SHA1[sha1] = str(image_path)
    item = {
        "file": md_path.name,
        "path": _rel_posix(md_path, vault),
        "library_id": str(lib.get("id") or ""),
        "library_name": str(lib.get("name") or lib.get("id") or ""),
        "library_type": "style-md",
        "external": bool(lib.get("external")),
        "title": info["title"],
        "model": info["model"],
        "trigger": info.get("trigger") or "",
        "note": info.get("note") or "",
        "groups": groups,
        "all_loras": [
            {
                "name": l["name"],
                "model_weight": l["model_weight"],
                "clip_weight": l["clip_weight"],
                "active": bool(l.get("active", True)),
                "local": l.get("local") if isinstance(l.get("local"), bool) else None,
            }
            for l in info.get("all_loras") or []
        ],
        "positive": info["positive"],
        "negative": info["negative"],
        "sampler": info.get("sampler") or {},
        "pinned": bool(info["pinned"]),
        "image": image,
        "sha1": sha1,
        "thumb_url": "",
    }
    try:
        item["mtime"] = float(md_path.stat().st_mtime)
    except OSError:
        item["mtime"] = 0.0
    if with_thumbs and thumbs is not None and state is not None:
        try:
            if image_path is not None and sha1:
                # 懒缩略图：有缓存直接指向；没有缓存也返回 URL，由 /thumb 按需编码。
                cached_thumb = thumbs.thumb_path(Path(state), sha1).is_file()
                if cached_thumb or can_encode:
                    item["thumb_url"] = thumbs.thumb_url(sha1, token)
            elif info.get('asset_sha256'):
                item['thumb_url'] = '/api/intake/thumb?h=' + info['asset_sha256']
            elif sha1 and thumbs.thumb_path(Path(state), sha1).is_file():
                # 图不在盘上但索引里的缩略图已生成：仍给可取回的 URL
                item["thumb_url"] = thumbs.thumb_url(sha1, token)
        except Exception:
            pass
    return item

def style_item_for_path(vault: Path, lib: dict, md_path: Path, *, state: Path | None = None,
                        token: str = "", with_thumbs: bool = False) -> dict | None:
    """单条画风投影（style-check 等单文件场景用，不扫全库）。"""
    vault = Path(vault)
    _bind_vault(vault)
    if not isinstance(lib, dict) or md_path.name in SKIP_MD:
        return None
    try:
        lib_dir = _resolve_lib(lib, vault)
    except CliError:
        return None
    thumbs = None
    if with_thumbs and state is not None:
        try:
            from . import thumbs as thumbs_mod
            thumbs = thumbs_mod
        except Exception:
            thumbs = None
    can_encode = _thumb_encoder(thumbs, state) if thumbs is not None else False
    style_index = load_style_index(state) if state is not None else {}
    return _style_item(md_path, lib, lib_dir, vault, state=state, token=token,
                       thumbs=thumbs, style_index=style_index,
                       can_encode=can_encode, with_thumbs=with_thumbs)

def list_styles(vault: Path, registry: list[dict], *, state: Path | None = None,
                token: str = "") -> list[dict]:
    vault = Path(vault)
    _bind_vault(vault)
    thumbs = None
    if state is not None:
        try:
            from . import thumbs as thumbs_mod  # 缩略图是可选项，缺失也不影响列表
            thumbs = thumbs_mod
        except Exception:
            thumbs = None
    can_encode = _thumb_encoder(thumbs, state)
    # backfill 的产物：md 名 → {image, sha1}；只在 md 自己没写「示例图」时兜底
    style_index = load_style_index(state) if state is not None else {}

    items: list[dict] = []
    for lib in registry or []:
        if not isinstance(lib, dict) or str(lib.get("type") or "") != "style-md":
            continue
        if lib.get("enabled") is False:
            continue
        try:
            lib_dir = _resolve_lib(lib, vault)
        except CliError:
            continue
        if not lib_dir.is_dir():
            continue
        for md_path in sorted(lib_dir.glob("*.md"), key=lambda p: p.name):
            if md_path.name in SKIP_MD:
                continue
            item = _style_item(md_path, lib, lib_dir, vault, state=state, token=token,
                               thumbs=thumbs, style_index=style_index,
                               can_encode=can_encode, with_thumbs=True)
            if item is not None:
                items.append(item)
    items.sort(key=lambda it: it["file"], reverse=True)
    items.sort(key=lambda it: 0 if it["pinned"] else 1)
    return items

def load_style_index(state: Path) -> dict:
    path = Path(state_root(state)) / "style-index.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(_read_text(path))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}

def save_style_index(state: Path, index: dict) -> None:
    path = Path(state_root(state)) / "style-index.json"
    _atomic_write_text(path, _json_text(index if isinstance(index, dict) else {}))
