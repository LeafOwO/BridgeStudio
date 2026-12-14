"""HTTP adapters for workflow; the host owns access checks and legacy URLs."""
from __future__ import annotations

from agentbridge import config, registry
from agentbridge.comfy import ComfyClient, list_options
from agentbridge.output import CliError


def api_workflows(web, q):
    wf_id = web.first(q, "id")
    if wf_id:
        spec = registry.get(wf_id)
        d = registry.describe(spec, full=True)
        try:
            graph = registry.load_graph(spec)
            wants: list[tuple[dict, str, str]] = []
            classes: list[str] = []
            for f in d["fields"]:
                lk = f.get("lookup")
                if not lk:
                    continue
                node = graph.get(str(lk[0])) or {}
                cls = node.get("class_type")
                if not cls:
                    continue
                wants.append((f, str(cls), str(lk[1])))
                if cls not in classes:
                    classes.append(str(cls))
            cache: dict[str, dict] = {}
            if classes:
                cache = web.upstream(
                    lambda: ComfyClient(timeout=web.timeout).object_info_for(classes)
                )
            for f, cls, field in wants:
                opts = list_options(cache, cls, field)
                if opts:
                    f["options"] = opts
        except Exception:
            pass
        for field in d['fields']:
            if field.get('type') == 'seed' and isinstance(field.get('default'), int):
                field['default'] = str(field['default'])
        return web.ok(d)

    default_id = str(config.load().get("default_workflow") or "")
    rows = [
        {
            "id": s["id"],
            "name": s.get("name"),
            "description": s.get("description", ""),
            "prompt_slot": s.get("prompt_slot"),
            "fields": len(s.get("fields", [])),
            "source": s.get("_source", "user"),
            "default": s["id"] == default_id,
        }
        for s in registry.load_all().values()
    ]
    rows.sort(key=lambda x: (not x["default"], x["source"] != "builtin", x["id"]))
    return web.ok({"default": default_id, "workflows": rows})


def api_workflow_fields_get(web, q):
    wf = web.first(q, "id")
    if not wf:
        return web.err("bad_param", "缺少 id")
    spec = registry.get(wf)
    return web.ok({
        "workflow": wf,
        "prompt_slot": spec.get("prompt_slot"),
        "fields": spec.get("fields") or [],
    })


def api_workflow_fields_post(web, q, body):
    from agentbridge.services import workflow as wf_svc

    wf = body.get("workflow")
    if not wf:
        return web.err("bad_param", "缺少 workflow")
    try:
        registry.get(wf)  # 先确认工作流存在且 id 合法，再改 spec
        detail = wf_svc.replace_fields(
            wf,
            body.get("fields") or [],
            body["prompt_slot"] if "prompt_slot" in body else ...,
        )
    except CliError as exc:
        return web.err(exc.code, exc.message, exc.hint)
    return web.ok(detail)


HANDLERS = {
    'api_workflows': api_workflows,
    'api_workflow_fields_get': api_workflow_fields_get,
    'api_workflow_fields_post': api_workflow_fields_post,
}
