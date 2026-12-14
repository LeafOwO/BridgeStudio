"""intake 能力：prompt.list / style.list / style.save。"""

from __future__ import annotations

import hashlib
from pathlib import Path

from agentbridge.output import CliError

from .intake_core import api as core
from .intake_core import libraries as libs


def _sha(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _style_row(item: dict) -> dict:
    active = []
    for g in item.get("groups") or []:
        for l in g.get("loras") or []:
            if l.get("active", True):
                active.append({
                    "name": l.get("name"),
                    "strength": l.get("model_weight"),
                    "clip_strength": l.get("clip_weight"),
                    "local": l.get("local"),
                })
    return {
        "file": item.get("file"),
        "title": item.get("title"),
        "model": item.get("model"),
        "trigger": item.get("trigger"),
        "note": item.get("note"),
        "loras": active,
        "all_loras": item.get("all_loras") or [],
    }


def _vault_libs():
    state = core.state_dir()
    settings, _ = core.load_settings(state)
    vault = core.vault_of(None, settings)
    registry = core.registry_path(state, None)
    return state, vault, libs.load_registry(registry, vault)


def cap_prompt_list(payload=None, ctx=None):
    payload = payload or {}
    data = core.prompts(
        lib=str(payload.get("lib") or ""),
        q=str(payload.get("q") or ""),
        limit=payload.get("limit") or 50,
        offset=payload.get("offset") or 0,
    )
    include_text = bool(payload.get("include_text")) and bool(ctx and ctx.can_write())
    items = []
    for e in data.get("items") or []:
        body = str(e.get("p") or "")
        row = {"i": e.get("i"), "n": e.get("n"), "length": len(body), "sha256": _sha(body)}
        if include_text:
            row["p"] = body
        items.append(row)
    return {"items": items, "total": data.get("total"), "include_text": include_text}


def cap_style_list(payload=None, ctx=None):
    payload = payload or {}
    data = core.styles(q=str(payload.get("q") or ""), limit=payload.get("limit") or 50)
    include_text = bool(payload.get("include_text")) and bool(ctx and ctx.can_write())
    items = []
    for it in data.get("items") or []:
        row = _style_row(it)
        if include_text:
            row["positive"] = it.get("positive")
            row["negative"] = it.get("negative")
        items.append(row)
    return {"items": items, "include_text": include_text}


def cap_style_libraries(payload=None):
    return core.libraries()


def cap_style_save(payload=None):
    payload = payload or {}
    state, vault, libraries = _vault_libs()
    wanted = str(payload.get("library_id") or "")
    lib = None
    candidates = [
        item for item in libraries
        if str(item.get("type") or "") == "style-md" and item.get("enabled") is not False
    ]
    if wanted:
        candidates = [
            item for item in candidates
            if wanted in (str(item.get("id")), str(item.get("name")))
        ]
    for item in candidates:
        if item.get("default"):
            lib = item
            break
    if lib is None and candidates:
        lib = candidates[0]
    if lib is None:
        raise CliError("not_found", f"没有可写的 style-md 库：{wanted or '（默认）'}")

    flat = payload.get("loras") or []
    # 逐条过滤 + 归组一次算完：以前先建过滤后的 loras 再 zip(flat) 取 stage，
    # 只要有一条没名字被跳过，后面的 stage 就整体错位（LoRA 落进错误的段）。
    by_stage: dict[str, list[dict]] = {}
    for raw in flat:
        if not isinstance(raw, dict) or not raw.get("name"):
            continue
        strength = raw.get("strength", 1.0)
        clip = raw.get("clip_strength", raw.get("clipStrength", strength))
        entry = {
            "name": str(raw["name"]),
            "model_weight": float(strength) if strength is not None else 1.0,
            "clip_weight": float(clip) if clip is not None else 1.0,
            "active": bool(raw.get("active", True)),
            "local": raw.get("local") if isinstance(raw.get("local"), bool) else None,
        }
        stage = str(raw.get("stage") or "main")
        by_stage.setdefault(stage, []).append(entry)
    groups = [{"stage": k, "loras": v} for k, v in by_stage.items()]
    body = {
        "slug": payload.get("slug") or payload.get("title") or "toolflow",
        "model": payload.get("model") or "",
        "source": payload.get("source") or "toolflow",
        "positive": payload.get("positive") or "",
        "negative": payload.get("negative") or "",
        "groups": groups,
        "sampler": payload.get("sampler") or {},
        "title": payload.get("title") or "",
        "trigger": payload.get("trigger") or "",
        "note": payload.get("note") or "",
    }
    res = libs.import_style(lib, body, vault, cross_libs=libraries)
    return {"ok": bool(res.get("ok")), "title": res.get("title"),
            "file": res.get("path"), "skipped": res.get("skipped"),
            "duplicate": bool(res.get("duplicate")),
            "duplicate_library": res.get("duplicate_library") or None,
            "message": str(res.get("message") or "")}


def scan_dirs(dirs):
    """只投递目录元数据；不读取库条目或导入记录。"""
    state = core.state_dir()
    settings, _ = core.load_settings(state)
    vault = core.vault_or_none(None, settings)
    registry = core.registry_path(state, None)
    rows = (libs.load_registry(registry, vault) if vault is not None
            else libs.load_registry_lenient(registry, None))
    paths = list(dirs)
    if vault is None:
        for key in ('prompt_library_dir', 'style_library_dir'):
            raw = settings.get(key)
            if raw:
                path = state / raw
                rows.append({'path': path, 'type': 'prompt-json' if key.startswith('prompt') else 'style-md'})
    for lib in rows:
        if not lib.get('path') or lib.get('enabled') is False:
            continue
        path = Path(lib['path'])
        if lib.get('type') == 'prompt-json' and path.suffix.lower() == '.json':
            path = path.parent
        if path.is_dir():
            paths.append(str(path))
    return list(dict.fromkeys(paths))


def register_capabilities(ctx) -> None:
    ctx.register_hook('library.scan_dirs', scan_dirs)
    add = ctx.register_capability
    add("prompt.list", lambda p=None: cap_prompt_list(p, ctx), title="提示词库（vault）", kind="source",
        description="默认只给 i/n/length/sha256；include_text 仅 admin")
    add("style.list", lambda p=None: cap_style_list(p, ctx), title="画风档案", kind="source",
        description="默认不含提示词正文；loras 为 active 扁平列表")
    add("style.libraries", cap_style_libraries, title="画风库列表", kind="source")
    add("style.save", cap_style_save, title="保存画风档案", kind="sink", admin_only=True,
        description="落点由 intake 的 vault/库注册表决定")
