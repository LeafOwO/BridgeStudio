"""HTTP adapters for preset; the host owns access checks and legacy URLs."""
from __future__ import annotations

from agentbridge import registry


def api_presets(web, q):
    from agentbridge.services import presets as ps

    kind = web.first(q, "type")
    if not kind:
        return web.err("bad_param", "type 必须是 lora 或 prompt")
    name = web.first(q, "name")
    wf = web.first(q, "wf") or None
    if name:
        return web.ok({"preset": ps.get_preset(kind, name)})
    return web.ok({"items": ps.list_presets(kind, wf)})


def api_presets_export(web, q):
    from agentbridge.services import presets as ps

    kind = web.first(q, "type")
    if not kind:
        return web.err("bad_param", "type 必须是 lora 或 prompt")
    return web.ok(ps.export_presets(kind))


def api_presets_post(web, q, body):
    from agentbridge.services import presets as ps

    kind = body.get("type")
    action = body.get("action")
    name = body.get("name")
    wf = body.get("workflow")
    if not kind or not action:
        return web.err("bad_param", "type 和 action 必填")

    if action == "save":
        if not name:
            return web.err("bad_param", "name 必填")
        payload = body.get("data")
        if not payload:
            if kind == "lora":
                from agentbridge.services import lora as lora_svc

                spec = registry.get(wf)
                entries, _src = lora_svc.current_stack(spec)
                payload = {"workflow": wf, "items": entries}
            else:
                spec = registry.get(wf)
                defaults = spec.get("defaults") or {}
                slot = spec.get("prompt_slot")
                payload = {
                    "workflow": wf,
                    "positive": body.get("positive", defaults.get(slot, "") if slot else ""),
                    "negative": body.get("negative", defaults.get("negative", "")),
                    "params": body.get("params") or {},
                }
        return web.ok(ps.save_preset(kind, name, payload, wf))

    if action == "apply":
        item = ps.get_preset(kind, name)
        target = wf or item.get("workflow")
        if not target:
            return web.err("bad_param", "这条预设没有记录工作流，请传 workflow")
        spec_for_apply = registry.get(target)
        if kind != "lora":
            allowed = ({f.get("key") for f in (spec_for_apply.get("fields") or [])}
                       | set((spec_for_apply.get("defaults") or {}).keys())
                       | {"negative", spec_for_apply.get("prompt_slot") or ""})
            invalid = [k for k in (item.get("params") or {}) if k not in allowed]
            if invalid:
                return web.err("bad_param", f"预设参数不属于该工作流：{', '.join(invalid)}")

        def _mut(data):
            defaults = data.setdefault("defaults", {})
            if kind == "lora":
                defaults["lora_stack"] = registry.dump_lora_specs(item.get("items") or [])
            else:
                spec = registry.get(target)
                slot = spec.get("prompt_slot")
                if slot and item.get("positive") is not None:
                    defaults[slot] = item["positive"]
                if item.get("negative") is not None:
                    defaults["negative"] = item["negative"]
                for k, v in (item.get("params") or {}).items():
                    defaults[k] = v

        registry.update_spec_file(target, _mut)
        return web.ok({"kind": kind, "name": name, "workflow": target, "preset": item})

    if action == "delete":
        return web.ok(ps.delete_preset(kind, name))

    if action == "import":
        return web.ok(ps.import_presets(kind, body.get("presets") or {}, overwrite=body.get("overwrite", True)))

    return web.err("bad_param", f"未知 action：{action}")


HANDLERS = {
    'api_presets': api_presets,
    'api_presets_export': api_presets_export,
    'api_presets_post': api_presets_post,
}
