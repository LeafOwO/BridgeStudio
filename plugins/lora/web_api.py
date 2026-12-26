"""HTTP adapters for lora; the host owns access checks and legacy URLs."""
from __future__ import annotations

import math

from agentbridge import config, registry

_MISSING = object()


def _weight(web, raw, label):
    """校验有限数值权重：异常值一律 400，不把 500 留给调用方。"""
    if raw is None or isinstance(raw, bool):
        return None, web.err("bad_param", f"{label}必须是有限数值")
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None, web.err("bad_param", f"{label}必须是有限数值")
    if not math.isfinite(value):
        return None, web.err("bad_param", f"{label}必须是有限数值")
    return value, None


def _old_clip(web, old):
    if old is None:
        return None, None
    raw = old.get("clipStrength", old.get("strength", 1.0))
    return _weight(web, raw, "LoRA CLIP 权重")


def api_lora(web, q):
    from agentbridge.services.lora import current_stack, _lora_field

    wf = web.first(q, "wf")
    if not wf:
        return web.err("bad_param", "缺少 wf")
    spec = registry.get(wf)
    _lora_field(spec)
    entries, source = current_stack(spec)
    return web.ok(
        {
            "workflow": wf,
            "backend": spec.get("lora_backend") or "auto",
            "source": source,
            "items": [
                {
                    "name": e.get("name"),
                    "strength": e.get("strength"),
                    "clipStrength": e.get("clipStrength", e.get("strength")),
                    "active": e.get("active", True),
                }
                for e in entries
            ],
        }
    )


def api_lora_set(web, q, body):
    from agentbridge.services.lora import _lora_field, current_stack

    wf = body.get("workflow")
    action = body.get("action")
    name = body.get("name")
    if not wf or not action:
        return web.err("bad_param", "workflow 和 action 必填")

    spec = registry.get(wf)

    if action == "backend":
        backend = body.get("backend") or "auto"

        def _mut_backend(data):
            if backend == "auto":
                data.pop("lora_backend", None)
            else:
                data["lora_backend"] = backend

        registry.update_spec_file(wf, _mut_backend)
        return web.ok({"workflow": wf, "lora_backend": backend})

    _lora_field(spec)
    entries, _ = current_stack(spec)
    key = lambda e: str(e.get("name", "")).strip().lower()  # noqa: E731

    if action == "stack":
        items = body.get("items")
        if not isinstance(items, list):
            return web.err("bad_param", "items 必须是数组")
        old_by_key = {key(e): e for e in entries}
        rebuilt = []
        for item in items:
            if not isinstance(item, dict):
                return web.err("bad_param", "LoRA 条目必须是对象")
            raw_name = item.get("name")
            if not raw_name:
                continue
            item_name = str(raw_name)
            old = old_by_key.get(item_name.strip().lower())
            if "strength" in item:
                strength, error = _weight(web, item.get("strength"), "LoRA 权重")
                if error:
                    return error
            elif old is not None:
                strength, error = _weight(web, old.get("strength", 1.0), "LoRA 权重")
                if error:
                    return error
            else:
                strength = 1.0
            clip_raw = _MISSING
            if "clipStrength" in item:
                clip_raw = item.get("clipStrength")
            elif "clip_strength" in item:
                clip_raw = item.get("clip_strength")
            if clip_raw is not _MISSING and clip_raw is not None:
                clip, error = _weight(web, clip_raw, "LoRA CLIP 权重")
                if error:
                    return error
            elif old is not None:
                clip, error = _old_clip(web, old)
                if error:
                    return error
            else:
                clip = None
            entry = registry._lora_entry(item_name, strength, clip)
            entry["active"] = bool(item.get("active", True))
            rebuilt.append(entry)
        entries = rebuilt
    elif action == "add":
        target_key = str(name or "").strip().lower()
        if not target_key:
            return web.err("bad_param", "name 必填")
        old = next((e for e in entries if key(e) == target_key), None)
        if "strength" in body:
            strength, error = _weight(web, body.get("strength"), "LoRA 权重")
            if error:
                return error
        elif old is not None:
            strength, error = _weight(web, old.get("strength", 1.0), "LoRA 权重")
            if error:
                return error
        else:
            strength = 1.0
        clip_raw = _MISSING
        if "clipStrength" in body:
            clip_raw = body.get("clipStrength")
        elif "clip_strength" in body:
            clip_raw = body.get("clip_strength")
        if clip_raw is not _MISSING and clip_raw is not None:
            clip, error = _weight(web, clip_raw, "LoRA CLIP 权重")
            if error:
                return error
        elif old is not None:
            clip, error = _old_clip(web, old)
            if error:
                return error
        else:
            clip = None
        entries = [e for e in entries if key(e) != target_key]
        entries.append(registry._lora_entry(str(name), strength, clip))
    elif action == "remove":
        entries = [e for e in entries if key(e) != str(name or "").strip().lower()]
    elif action == "clear":
        entries = []
    else:
        return web.err("bad_param", f"未知 action：{action}")

    # 统一存列表形态：能保住 active（禁用）与 clipStrength，CLI 写字符串也仍可读
    registry.update_spec_file(
        wf,
        lambda data: data.setdefault("defaults", {}).__setitem__(
            "lora_stack", registry.dump_lora_specs(entries)
        ),
    )
    return web.ok({"workflow": wf, "count": len(entries)})


def api_lora_list(web, q):
    from agentbridge.services.lora import manager_available, scan_loras

    grep = web.first(q, "grep").lower()
    source = web.first(q, "source") or "auto"
    try:
        offset = max(0, int(web.first(q, "offset") or 0))
        limit = min(300, max(1, int(web.first(q, "limit") or 300)))
    except ValueError:
        return web.err("bad_param", "分页参数必须是整数")
    items = scan_loras(with_meta=True, source=source)
    if web.first(q, "favorites") == "1":
        items = [i for i in items if i.get("favorite")]
    if grep:
        items = [
            i
            for i in items
            if grep in i["name"].lower()
            or grep.replace("\\", "/") in i.get("rel", "").replace("\\", "/").lower()
            or grep in str(i.get("model_name") or "").lower()
            or any(grep in str(t).lower() for t in (i.get("tags") or []))
        ]
    return web.ok(
        {
            "count": len(items),
            "manager": config.load().get("lora_manager") is not False and manager_available(),
            "source": items[0].get("source", "fs") if items else "fs",
            "items": items[offset:offset + limit],
        }
    )


def api_lora_preview(web, q):
    import re
    from urllib.parse import urlsplit

    path = web.first(q, "path")
    if not path:
        return web.err("bad_param", "缺少 path")
    norm = str(path).replace("\\", "/")
    if (len(str(path)) > 1024 or "\x00" in str(path) or norm.startswith("/")
            or re.match(r"^[A-Za-z]:", norm) or norm.startswith("//")
            or any(seg in ("", ".", "..") for seg in norm.split("/"))):
        return web.err("bad_param", "path 必须是 LoRA 目录内的相对路径")
    import requests as _rq

    base = config.load().get("comfy_url", "http://127.0.0.1:8188").rstrip("/")
    try:
        host = (urlsplit(base).hostname or "").lower()
    except ValueError:
        host = ""
    local = host in ("127.0.0.1", "localhost", "::1")
    try:
        session = _rq.Session()
        session.trust_env = not local
        try:
            r = session.get(base + "/api/lm/previews", params={"path": path}, timeout=15,
                            stream=True, allow_redirects=False)
        finally:
            session.close()
    except Exception:  # noqa: BLE001
        return web.err("preview_failed", "预览服务不可用", status=502)
    with r:
        if r.status_code >= 300:
            return web.err("preview_failed", "上游没有返回可用预览", status=502)
        mime = (r.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if not mime.startswith("image/"):
            return web.err("preview_failed", "上游返回的不是图片", status=502)
        data = bytearray()
        try:
            for chunk in r.iter_content(65536):
                data.extend(chunk)
                if len(data) > 8 * 1024 * 1024:
                    return web.err("preview_failed", "预览图片过大", status=502)
        except Exception:  # noqa: BLE001
            return web.err("preview_failed", "读取预览失败", status=502)
    if not data:
        return web.err("preview_failed", "上游没有返回可用预览", status=502)
    return 200, {"Content-Type": mime, "Cache-Control": "private, max-age=60"}, bytes(data)


HANDLERS = {
    'api_lora': api_lora,
    'api_lora_set': api_lora_set,
    'api_lora_list': api_lora_list,
    'api_lora_preview': api_lora_preview,
}
