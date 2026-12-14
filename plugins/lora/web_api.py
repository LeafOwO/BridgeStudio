"""HTTP adapters for lora; the host owns access checks and legacy URLs."""
from __future__ import annotations

from agentbridge import config, registry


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
                {"name": e.get("name"), "strength": e.get("strength"), "active": e.get("active", True)}
                for e in entries
            ],
        }
    )


def api_lora_set(web, q, body):
    from agentbridge.services.lora import _lora_field, current_stack

    wf = body.get("workflow")
    action = body.get("action")
    name = body.get("name")
    strength = body.get("strength", 1.0)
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
        items = body.get("items") or []
        entries = [
            registry._lora_entry(e["name"], float(e.get("strength", 1.0)))
            | {"active": bool(e.get("active", True))}
            for e in items
            if e.get("name")
        ]
    elif action == "add":
        entries = [e for e in entries if key(e) != str(name).strip().lower()]
        entries.append(registry._lora_entry(name, float(strength)))
    elif action == "remove":
        entries = [e for e in entries if key(e) != str(name).strip().lower()]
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
    items = scan_loras(with_meta=True, source=source)
    if grep:
        items = [
            i
            for i in items
            if grep in i["name"].lower()
            or grep in str(i.get("model_name") or "").lower()
            or any(grep in str(t).lower() for t in (i.get("tags") or []))
        ]
    return web.ok(
        {
            "count": len(items),
            "manager": manager_available(),
            "source": items[0].get("source", "fs") if items else "fs",
            "items": items[:300],
        }
    )


def api_lora_preview(web, q):
    import re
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
        r = _rq.get(base + "/api/lm/previews", params={"path": path}, timeout=15,
                    stream=True, allow_redirects=False)
    except Exception:  # noqa: BLE001
        return web.err("preview_failed", "预览服务不可用", status=502)
    with r:
        if r.status_code >= 300 or not r.content:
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
