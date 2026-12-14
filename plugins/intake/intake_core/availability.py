# -*- coding: utf-8 -*-
"""画风本地可用性检查（纯函数，不依赖框架）。

输入是 `intake_core.api.styles()` 返回的单条画风，以及可选的本地 LoRA/底模清单；
输出缺项、候选替换。清单为 `None` 时退回 md 里的 `local` 标记（未知就不判缺）。
"""
from __future__ import annotations

import re

__all__ = ["check_style", "normalize_name", "lora_entries", "model_entries"]

_SUFFIXES = (".safetensors", ".ckpt", ".pt", ".pth", ".bin")
_TOKEN_RE = re.compile(r"[\s\\/_\-.]+")
_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]|^\\\\")
_MODEL_KEYS = ("checkpoints", "unets", "diffusion_models", "checkpoint", "unet")


def _safe_value(raw) -> str:
    """候选值不返回绝对路径：盘符/UNC 只保留 basename。"""
    text = str(raw or "").strip()
    if _ABS_RE.match(text):
        return text.replace("\\", "/").rsplit("/", 1)[-1]
    return text


def normalize_name(value) -> str:
    """basename → 去模型扩展名 → casefold；用于跨目录/扩展名比较。"""
    raw = str(value or "").strip().replace("\\", "/")
    base = raw.rsplit("/", 1)[-1].strip()
    low = base.casefold()
    for suffix in _SUFFIXES:
        if low.endswith(suffix):
            low = low[: -len(suffix)]
            break
    return low.strip()


def _display(value: str) -> str:
    return str(value or "").replace("/", "\\")


def lora_entries(items) -> list[dict]:
    """本地 LoRA → `{norm,value,label}`；value 优先 rel（工作流里可直接用）。"""
    out: list[dict] = []
    for item in items or []:
        if isinstance(item, str):
            raw = item
        elif isinstance(item, dict):
            raw = (
                item.get("rel")
                or item.get("name")
                or item.get("file")
                or item.get("file_path")
                or item.get("path")
                or ""
            )
        else:
            continue
        raw = str(raw or "").strip()
        raw = _safe_value(raw)
        norm = normalize_name(raw)
        if not norm:
            continue
        out.append({"norm": norm, "value": _display(raw), "label": _display(raw)})
    return out


def model_entries(models) -> list[dict]:
    """底模清单：支持 inventory dict（folders[] 或 unets/checkpoints）或字符串列表。"""
    raw_items = []
    if isinstance(models, dict):
        folders = models.get("folders")
        if isinstance(folders, (list, tuple)):
            for folder in folders:
                if not isinstance(folder, dict):
                    continue
                if str(folder.get("name") or "") not in _MODEL_KEYS:
                    continue
                files = folder.get("files")
                if isinstance(files, (list, tuple)):
                    raw_items.extend(files)
        for key in _MODEL_KEYS:
            value = models.get(key)
            if isinstance(value, (list, tuple)):
                raw_items.extend(value)
    elif isinstance(models, (list, tuple)):
        raw_items.extend(models)
    out: list[dict] = []
    seen: set[str] = set()
    for item in raw_items:
        if isinstance(item, dict):
            raw = item.get("name") or item.get("file") or item.get("path") or ""
        else:
            raw = item
        raw = str(raw or "").strip()
        raw = _safe_value(raw)
        if not raw or raw in seen:
            continue
        seen.add(raw)
        norm = normalize_name(raw)
        if not norm:
            continue
        out.append({"norm": norm, "value": _display(raw), "label": _display(raw)})
    return out


def _rank(norm: str, entries: list[dict], limit: int = 30) -> list[str]:
    tokens = {t for t in _TOKEN_RE.split(norm) if t}
    scored: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    for entry in entries:
        value = entry["value"]
        if value in seen:
            continue
        other = entry["norm"]
        score = 0
        if other == norm:
            score = 100
        elif norm and (norm in other or other in norm):
            score = 60
        else:
            overlap = len(tokens & {t for t in _TOKEN_RE.split(other) if t})
            score = overlap * 10
        if score > 0:
            scored.append((score, entry["label"].casefold(), value))
            seen.add(value)
    scored.sort(key=lambda row: (-row[0], row[1], row[2]))
    out = [value for _, _, value in scored[:limit]]
    if out:
        return out
    # 没有相似项时也给一份本地清单，用户仍可手动选（最多 30 条）
    for entry in entries:
        if entry["value"] in out:
            continue
        out.append(entry["value"])
        if len(out) >= limit:
            break
    return out


def _active_loras(item: dict) -> list[dict]:
    rows = item.get("all_loras")
    if isinstance(rows, list) and rows:
        return [row for row in rows if isinstance(row, dict) and row.get("active", True)]
    groups = item.get("groups")
    if not isinstance(groups, list):
        return []
    out = []
    for group in groups:
        for row in (group or {}).get("loras") or []:
            if isinstance(row, dict) and row.get("active", True):
                out.append(row)
    return out


def check_style(item: dict, *, local_loras=None, local_models=None) -> dict:
    """返回缺项与候选。

    - `local_loras` / `local_models` 为 `None` 表示没有清单，退回 md 的 `local` 标记；
    - 清单是空列表表示“本机一个都没有”，所有引用都会判缺；
    - `checked=false` 表示既无清单也无任何 local 标记，前端应跳过拦截。
    """
    item = item if isinstance(item, dict) else {}
    lora_pool = lora_entries(local_loras) if local_loras is not None else None
    model_pool = model_entries(local_models) if local_models is not None else None
    lora_norms = {entry["norm"] for entry in lora_pool or []}
    model_norms = {entry["norm"] for entry in model_pool or []}
    active = _active_loras(item)

    flags = [row.get("local") for row in active if isinstance(row.get("local"), bool)]
    lora_checked = lora_pool is not None or bool(flags)
    missing_loras: list[dict] = []
    for row in active:
        name = str(row.get("name") or "").strip()
        norm = normalize_name(name)
        if not norm:
            continue
        if lora_pool is not None:
            is_local = norm in lora_norms
        else:
            flag = row.get("local")
            is_local = flag if isinstance(flag, bool) else None
        if is_local is False:
            missing_loras.append({
                "name": name,
                "norm": norm,
                "model_weight": row.get("model_weight"),
                "clip_weight": row.get("clip_weight"),
                "candidates": _rank(norm, lora_pool or []),
            })

    model = str(item.get("model") or "").strip()
    model_checked = model_pool is not None and bool(model)
    model_local = None
    model_candidates: list[str] = []
    if model_checked:
        model_norm = normalize_name(model)
        model_local = model_norm in model_norms
        if not model_local:
            model_candidates = _rank(model_norm, model_pool or [])

    model_missing = bool(model_checked and not model_local)
    return {
        "file": str(item.get("file") or ""),
        "title": str(item.get("title") or ""),
        "model": model,
        "model_local": model_local,
        "model_candidates": model_candidates,
        "model_missing": model_missing,
        "missing_loras": missing_loras,
        "missing_count": len(missing_loras) + (1 if model_missing else 0),
        "has_missing": bool(missing_loras or model_missing),
        "lora_checked": lora_checked,
        "model_checked": model_checked,
        "checked": bool(lora_checked or model_checked),
        "active_lora_count": len(active),
        "local_lora_count": len(lora_pool or []),
        "local_model_count": len(model_pool or []),
    }
