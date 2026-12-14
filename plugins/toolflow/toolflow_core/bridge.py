"""能力：发布 workflow.*，消费 prompt.save / style.save 等。"""

from __future__ import annotations

import hashlib

from agentbridge import config, plugins, registry

from . import editor, importer, runner, store
from .errors import E_BAD_PARAM, CliError


def _sha(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _key_map(analysis: dict) -> dict[tuple[str, str], str]:
    out = {}
    for f in (analysis.get("prompts") or {}).get("fields") or []:
        out[(str(f.get("node")), str(f.get("input")))] = str(f.get("key"))
    return out


def _redacted_prompts(analysis: dict) -> dict:
    """提示词摘要：只给 node/role/key/length/sha256，正文永不出能力。"""
    prompts = analysis.get("prompts") or {}
    keys = _key_map(analysis)

    def row(s):
        text = str(s.get("text") or "")
        return {
            "node": s.get("node"), "role": s.get("role"),
            "key": keys.get((str(s.get("node")), str(s.get("input")))),
            "length": len(text), "sha256": _sha(text),
        }

    return {
        "prompt_slot": prompts.get("prompt_slot"),
        "composed_length": len(prompts.get("composed_text") or ""),
        "composed_sha256": _sha(prompts.get("composed_text") or "") if prompts.get("composed_text") else "",
        "positive": {"sources": [row(s) for s in (prompts.get("positive") or {}).get("sources") or []]},
        "negative": {"sources": [row(s) for s in (prompts.get("negative") or {}).get("sources") or []]},
        "others": [row(s) for s in prompts.get("others") or []],
        "bypassed_sources": [{"node": s.get("node"), "role": "bypassed", "key": None,
                              "length": len(str(s.get("text") or "")),
                              "sha256": _sha(str(s.get("text") or ""))}
                             for s in prompts.get("bypassed_sources") or []],
    }


def _public_summary(analysis: dict) -> dict:
    s = store.summary(analysis)
    s["lora_stacks"] = [
        {
            "node": st.get("node"), "class_type": st.get("class_type"),
            "bypassed": st.get("bypassed"), "format": st.get("format"),
            "stage": st.get("stage"),
            "items": [
                {"name": it.get("name"), "strength": it.get("strength"),
                 "active": it.get("active"), "status": it.get("status"),
                 "local": it.get("local")}
                for it in (st.get("items") or [])
            ],
        }
        for st in (analysis.get("lora") or {}).get("stacks") or []
    ]
    s["assets"] = [
        {"kind": a.get("kind"), "status": a.get("status"),
         "local_name": a.get("local_name"), "value": a.get("value")}
        for a in analysis.get("assets") or []
    ]
    return s


# ------------------------------------------------------------------ workflow.* handlers
def cap_catalog(payload=None):
    default = str(config.load().get("default_workflow") or "")
    rows = []
    for s in registry.load_all().values():
        rows.append({
            "id": s["id"], "name": s.get("name"),
            "fields": len(s.get("fields") or []),
            "source": s.get("_source", "user"),
            "default": s["id"] == default,
            "prompt_slot": s.get("prompt_slot"),
        })
    rows.sort(key=lambda x: (not x["default"], x["source"] != "builtin", x["id"]))
    return {"default": default, "workflows": rows}


def cap_get(payload=None):
    wf_id = str((payload or {}).get("id") or "")
    spec = registry.get(wf_id)
    return {
        "id": spec["id"],
        "name": spec.get("name"),
        "description": spec.get("description", ""),
        "prompt_slot": spec.get("prompt_slot"),
        "source": spec.get("_source", "user"),
        "source_format": spec.get("source_format") or "api",
        "field_keys": [f.get("key") for f in spec.get("fields") or []],
        "fields": registry.public_fields(spec),
        "has_defaults": bool(spec.get("defaults")),
    }


def cap_analysis(payload=None):
    wf_id = str((payload or {}).get("id") or "")
    analysis = importer.get_analysis(wf_id)
    return _public_summary(analysis)


def _import(payload, mode: str):
    payload = payload or {}
    wf_id = str(payload.get("id") or "").strip()
    if not wf_id:
        raise CliError(E_BAD_PARAM, "缺少 id")
    kwargs = {
        "wf_id": wf_id, "name": payload.get("name"),
        "apply": bool(payload.get("apply")), "force": bool(payload.get("force")),
        "allow_duplicate": bool(payload.get("allow_duplicate")),
    }
    if mode == "path":
        kwargs["path"] = str(payload.get("path") or "")
    else:
        kwargs["text"] = str(payload.get("text") or "")
    res = importer.import_workflow(**kwargs)
    if res.get("analysis"):
        res["analysis"] = _public_summary(res["analysis"])
    return res


def cap_import_text(payload=None):
    return _import(payload, "text")


def cap_import_path(payload=None):
    return _import(payload, "path")


def cap_edit(payload=None):
    payload = payload or {}
    wf_id = str(payload.get("id") or "")
    if not wf_id:
        raise CliError(E_BAD_PARAM, "缺少 id")
    out = []
    if "fields" in payload:
        out.append(editor.update_fields(wf_id, payload.get("fields") or [],
                                        payload["prompt_slot"] if "prompt_slot" in payload else ...))
    if "defaults" in payload:
        out.append(editor.update_defaults(wf_id, payload.get("defaults") or {}))
    if "name" in payload or "description" in payload:
        out.append(editor.update_meta(wf_id, payload.get("name"), payload.get("description")))
    return {"workflow": wf_id, "updated": len(out)}


def cap_validate(payload=None):
    payload = payload or {}
    return runner.validate(str(payload.get("id") or ""), payload.get("params") or {})


def cap_run(payload=None):
    payload = payload or {}
    return runner.submit(str(payload.get("id") or ""), payload.get("params") or {},
                         validate_first=bool(payload.get("validate")))


def cap_prompt_get(payload=None):
    wf_id = str((payload or {}).get("id") or "")
    return _redacted_prompts(importer.get_analysis(wf_id))


def cap_prompt_set(payload=None):
    payload = payload or {}
    return editor.set_prompt(str(payload.get("id") or ""), str(payload.get("text") or ""),
                             slot=payload.get("slot"), node=payload.get("node"))


def cap_lora_get(payload=None):
    wf_id = str((payload or {}).get("id") or "")
    analysis = importer.get_analysis(wf_id)
    return {
        "workflow": wf_id,
        "stacks": [
            {"node": st.get("node"), "class_type": st.get("class_type"),
             "format": st.get("format"), "bypassed": st.get("bypassed"),
             "stage": st.get("stage"),
             "items": [{"name": it.get("name"), "strength": it.get("strength"),
                        "clip_strength": it.get("clip_strength"),
                        "active": it.get("active"), "status": it.get("status"),
                        "local": it.get("local")} for it in st.get("items") or []]}
            for st in (analysis.get("lora") or {}).get("stacks") or []
        ],
    }


def cap_lora_set(payload=None):
    payload = payload or {}
    return editor.set_lora_stack(str(payload.get("id") or ""), str(payload.get("node") or ""),
                                 payload.get("items") or [])


# ------------------------------------------------------------------ sinks
def prompt_sinks() -> list[dict]:
    return plugins.capability_providers("prompt.save")


def style_sinks() -> list[dict]:
    return plugins.capability_providers("style.save")


def _pick_text(analysis: dict, source_node: str | None, composed: bool) -> str:
    prompts = analysis.get("prompts") or {}
    if composed:
        text = prompts.get("composed_text") or ""
        if text:
            return text
    if source_node:
        for group in ("positive", "negative"):
            for s in (prompts.get(group) or {}).get("sources") or []:
                if str(s.get("node")) == str(source_node):
                    return str(s.get("text") or "")
        for s in prompts.get("others") or []:
            if str(s.get("node")) == str(source_node):
                return str(s.get("text") or "")
        raise CliError(E_BAD_PARAM, f"没有这个提示词源：{source_node}")
    slot = prompts.get("prompt_slot")
    for f in prompts.get("fields") or []:
        if f.get("key") == slot:
            return str(f.get("default") or "")
    return str(prompts.get("composed_text") or "")


def save_prompt(wf_id: str, sink_plugin: str | None = None, library_id: str | None = None,
                source_node: str | None = None, composed: bool = False) -> dict:
    analysis = importer.get_analysis(wf_id)
    text = _pick_text(analysis, source_node, composed)
    if not text.strip():
        raise CliError(E_BAD_PARAM, "选中的提示词是空的")
    providers = prompt_sinks()
    if not providers:
        raise CliError("capability_not_found", "没有插件提供 prompt.save")
    sink = sink_plugin or providers[0]["plugin"]
    payload = {"text": text}
    if library_id:
        payload["library_id"] = library_id
    res = plugins.call_capability("prompt.save", payload, plugin=sink)
    return {
        "workflow": wf_id, "sink": sink, "library_id": library_id or "",
        "length": len(text), "sha256": _sha(text), "result": res.get("result"),
    }


def save_style(wf_id: str, sink_plugin: str | None = None, title: str | None = None,
               library_id: str | None = None) -> dict:
    analysis = importer.get_analysis(wf_id)
    prompts = analysis.get("prompts") or {}
    model = ""
    for a in analysis.get("assets") or []:
        if a.get("kind") in ("unet", "checkpoint") and a.get("value"):
            model = str(a["value"])
            break
    loras = []
    for st in (analysis.get("lora") or {}).get("stacks") or []:
        if st.get("bypassed"):
            continue
        for it in st.get("items") or []:
            if not it.get("active", True):
                continue
            loras.append({
                "name": it.get("name"), "strength": it.get("strength"),
                "clip_strength": it.get("clip_strength"),
                "active": True, "stage": st.get("stage") or "main",
                "local": bool(it.get("local")),
            })
    providers = style_sinks()
    if not providers:
        raise CliError("capability_not_found", "没有插件提供 style.save")
    sink = sink_plugin or providers[0]["plugin"]
    payload = {
        "library_id": library_id,
        "title": title or f"toolflow · {wf_id}",
        "slug": title or wf_id,
        "model": model,
        "source": f"workflow:{wf_id}",
        "trigger": "",
        "note": "由 toolflow 从工作流生成",
        "positive": prompts.get("composed_text") or "",
        "negative": ((prompts.get("negative") or {}).get("sources") or [{}])[0].get("text", ""),
        "sampler": analysis.get("sampler") or {},
        "loras": loras,
    }
    res = plugins.call_capability("style.save", payload, plugin=sink)
    return {"workflow": wf_id, "sink": sink, "loras": len(loras), "result": res.get("result")}


# ------------------------------------------------------------------ 注册
def register_capabilities(ctx) -> None:
    add = ctx.register_capability
    add("workflow.catalog", cap_catalog, title="工作流列表", kind="source",
        description="列出已注册工作流", result={"workflows": "array"})
    add("workflow.get", cap_get, title="工作流详情", kind="source",
        description="字段元数据，不含正文/路径")
    add("workflow.analysis", cap_analysis, title="工作流分析摘要", kind="source",
        description="提示词计数/哈希、LoRA 状态、资产匹配；不含正文")
    add("workflow.import_text", cap_import_text, title="按文本导入", kind="action",
        admin_only=True, description="UI/API JSON 文本；默认 dry-run")
    add("workflow.import_path", cap_import_path, title="按路径导入", kind="action",
        scope="local", admin_only=True, path_keys=("path",),
        description="本机 .json 路径；默认 dry-run")
    add("workflow.edit", cap_edit, title="编辑工作流", kind="action", admin_only=True,
        description="fields/defaults/name/description")
    add("workflow.validate", cap_validate, title="预检", kind="action", admin_only=True,
        description="对着 /object_info 校验")
    add("workflow.prompt.get", cap_prompt_get, title="提示词摘要", kind="source",
        description="只给节点/长度/哈希，不给正文")
    add("workflow.prompt.set", cap_prompt_set, title="写提示词", kind="action",
        admin_only=True, description="只写可编辑源，拒绝覆盖链接")
    add("workflow.lora.get", cap_lora_get, title="LoRA 栈", kind="source")
    add("workflow.lora.set", cap_lora_set, title="写 LoRA 栈", kind="action", admin_only=True)
    add("workflow.run", cap_run, title="提交工作流", kind="action", scope="local",
        admin_only=True, description="本机提交（远程请走 /api/run）")
