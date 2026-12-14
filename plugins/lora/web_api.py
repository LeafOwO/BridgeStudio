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
    path = web.first(q, "path")
    if not path:
        return web.err("bad_param", "缺少 path")
    import requests as _rq

    base = config.load().get("comfy_url", "http://127.0.0.1:8188").rstrip("/")
    try:
        r = _rq.get(base + "/api/lm/previews", params={"path": path}, timeout=15)
    except Exception as exc:  # noqa: BLE001
        return web.err("preview_failed", str(exc), status=502)
    if r.status_code >= 400 or not r.content:
        return web.err("preview_failed", f"上游返回 {r.status_code}", status=502)
    mime = r.headers.get("Content-Type") or "image/webp"
    return 200, {"Content-Type": mime, "Cache-Control": "max-age=600"}, r.content


HANDLERS = {
    'api_lora': api_lora,
    'api_lora_set': api_lora_set,
    'api_lora_list': api_lora_list,
    'api_lora_preview': api_lora_preview,
}
