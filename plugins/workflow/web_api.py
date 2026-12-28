"""HTTP adapters for workflow; the host owns access checks and legacy URLs."""
from __future__ import annotations

from agentbridge import config, registry
from agentbridge.comfy import ComfyClient, list_options
from agentbridge.output import CliError

_OPTION_ERRORS = {
    "comfy_down": "ComfyUI 没在运行，下拉选项未刷新",
    "comfy_timeout": "ComfyUI 响应超时，下拉选项未刷新",
    "comfy_http_error": "ComfyUI 拒绝了选项请求，下拉选项未刷新",
}


def _option_error_text(exc: Exception, fallback: str) -> str:
    """简洁脱敏文案：不带路径、堆栈或原始异常字符串。"""
    if isinstance(exc, CliError):
        code = str(getattr(exc, "code", "") or "").strip()
        if code in _OPTION_ERRORS:
            return _OPTION_ERRORS[code]
        if code and len(code) <= 40 and all(ch.isalnum() or ch == "_" for ch in code):
            return f"{fallback}（{code}）"
    return fallback


def api_workflows(web, q):
    wf_id = web.first(q, "id")
    if wf_id:
        spec = registry.get(wf_id)
        d = registry.describe(spec, full=True)
        try:
            graph = registry.load_graph(spec)
            from agentbridge.services.lora import studio_fields
            declared = [f for f in d['fields'] if f['type'] == 'loras']
            if not declared or all(f.get('lora_draft_error') for f in declared):
                generated = []
                if registry.variants(spec):
                    for mode in registry.variants(spec):
                        branch = registry.load_graph(spec, {spec['variant_field']:mode})
                        generated.extend(studio_fields(branch, mode))
                else:
                    generated = studio_fields(graph)
                if generated:
                    d['fields'] = [f for f in d['fields'] if f not in declared] + generated
            wants: list[tuple[dict, str, str]] = []
            classes: list[str] = []
            for f in d["fields"]:
                lk = f.get("lookup")
                if not lk and f.get("sampler_index") and f.get("type") in ("int", "float") and f.get("input") in (
                        "steps", "cfg", "denoise", "start_at_step", "end_at_step"):
                    lk = (f.get("node"), f["input"])
                if not lk:
                    continue
                node = graph.get(str(lk[0])) or {}
                cls = node.get("class_type")
                if not cls:
                    continue
                wants.append((f, str(cls), str(lk[1])))
                if cls not in classes:
                    classes.append(str(cls))
        except CliError as exc:
            d["options_error"] = _option_error_text(exc, "工作流图形读取失败，下拉选项未刷新")
            d["options_partial"] = True
        except Exception:
            d["options_error"] = "工作流图形读取失败，下拉选项未刷新"
            d["options_partial"] = True
        else:
            if classes:
                try:
                    cache = web.upstream(
                        lambda: ComfyClient(timeout=web.timeout).object_info_for(classes)
                    )
                    for f, cls, field in wants:
                        if f.get('type') in ('int','float') and not f.get('lookup'):
                            inputs = (cache.get(cls) or {}).get('input', {})
                            decl = (inputs.get('required') or {}).get(field) or (inputs.get('optional') or {}).get(field)
                            if isinstance(decl, list) and len(decl)>1 and isinstance(decl[1],dict):
                                # The workflow's own bounds still apply during submission.
                                for k, combine in (('min', max), ('max', min)):
                                    bound = decl[1].get(k)
                                    if type(bound) in (int,float):
                                        f[k] = combine(bound, f[k]) if type(f.get(k)) in (int,float) else bound
                                step = decl[1].get('step')
                                if type(step) in (int,float) and step>0:
                                    f['step'] = step
                            continue
                        opts = list_options(cache, cls, field)
                        if opts:
                            f["options"] = opts
                except CliError as exc:
                    d["options_error"] = _option_error_text(exc, "下拉选项加载失败，未刷新")
                    d["options_partial"] = True
                except Exception:
                    d["options_error"] = "下拉选项加载失败，未刷新"
                    d["options_partial"] = True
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
