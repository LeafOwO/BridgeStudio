"""工作流编辑：字段 / 默认值 / 节点 / 元信息 / 改名 / 复制 / 删除 / 备份。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from agentbridge import config, registry, workflow_store
from agentbridge.services import workflow as wf_svc

from . import store
from .errors import E_BAD_PARAM, E_NOT_FOUND, CliError


def _spec_graph(wf_id: str, variant: str | None = None):
    spec = registry.get(wf_id)
    values = None
    if variant is not None and registry.variants(spec):
        values = {str(spec.get("variant_field")): variant}
    return spec, registry.load_graph(spec, values)


def _check_fields_against_graph(wf_id: str, fields: list[dict]) -> None:
    spec = registry.get(wf_id)
    variant_ids = sorted(registry.variants(spec))
    cache: dict[str | None, dict] = {}

    def graph_for(variant: str | None) -> dict:
        if variant not in cache:
            _spec, graph = _spec_graph(wf_id, variant)
            cache[variant] = graph
        return cache[variant]

    for f in fields:
        if f.get("virtual"):
            continue
        nid0 = str(f.get("node") or "")
        inp0 = str(f.get("input") or "")
        if not nid0 and not inp0:
            continue
        vs: list[str | None]
        if isinstance(f.get("variants"), list) and f.get("variants"):
            vs = [str(x) for x in f["variants"]]
        else:
            vs = list(variant_ids) if variant_ids else [None]
        if isinstance(f.get("targets"), dict):
            for k in f["targets"]:
                sk = str(k)
                if sk not in vs:
                    vs.append(sk)
        if not variant_ids:
            vs = [None]
        for vid in vs:
            graph = graph_for(vid)
            node_id, inp = registry.field_target(f, vid if variant_ids else None)
            if not node_id or not inp:
                continue
            node = graph.get(node_id)
            if node is None:
                raise CliError(E_BAD_PARAM, f"字段 {f.get('key')} 指向不存在的节点 {node_id}（模式 {vid or 'default'}）")
            if inp not in (node.get("inputs") or {}):
                raise CliError(E_BAD_PARAM, f"字段 {f.get('key')} 指向不存在的输入 {node_id}.{inp}（模式 {vid or 'default'}）")
            val = (node.get("inputs") or {})[inp]
            if isinstance(val, list) and len(val) == 2 and isinstance(val[1], int):
                raise CliError(E_BAD_PARAM, f"字段 {f.get('key')} 指向链接输入，不能直接覆盖")


def update_fields(wf_id: str, fields: list[dict], prompt_slot=...) -> dict:
    cleaned = wf_svc.validate_fields(fields)
    _check_fields_against_graph(wf_id, cleaned)
    wf_svc.replace_fields(wf_id, cleaned, prompt_slot)
    store.write_analysis  # noqa: B018
    return registry.describe(registry.get(wf_id), full=False)


def update_defaults(wf_id: str, defaults: dict) -> dict:
    if not isinstance(defaults, dict):
        raise CliError(E_BAD_PARAM, "defaults 必须是对象")
    spec = registry.get(wf_id)
    keys = {f.get("key") for f in spec.get("fields") or []}
    allowed = keys | {"negative", "lora_stack", spec.get("prompt_slot")}
    bad = [k for k in defaults if k not in allowed]
    if bad:
        raise CliError(E_BAD_PARAM, f"defaults 含未知键：{bad}")

    def mutate(data):
        data["defaults"] = defaults

    workflow_store.mutate(wf_id, "edit_defaults", mutate_spec=mutate)
    return registry.describe(registry.get(wf_id), full=False)


def update_node(wf_id: str, node_id: str, input_name: str, value,
                target: str = "auto") -> dict:
    if target not in ("auto", "graph", "defaults"):
        raise CliError(E_BAD_PARAM, f"target 不支持：{target!r}")
    spec = registry.get(wf_id)
    defaults = spec.get("defaults") or {}
    key = None
    for f in spec.get("fields") or []:
        if str(f.get("node")) == str(node_id) and str(f.get("input")) == str(input_name):
            key = f.get("key")
            break
    use_defaults = target == "defaults" or (target == "auto" and key and key in defaults)

    if use_defaults:
        if not key:
            raise CliError(E_BAD_PARAM, "该节点参数没有对应字段，不能写 defaults")
        new_defaults = dict(defaults)
        new_defaults[key] = value
        return update_defaults(wf_id, new_defaults)

    def mutate_in_graph(graph):
        node = graph.get(str(node_id))
        if node is None:
            raise CliError(E_NOT_FOUND, f"图中没有节点 {node_id}")
        ins = node.setdefault("inputs", {})
        if input_name not in ins:
            raise CliError(E_BAD_PARAM, f"节点 {node_id} 没有输入 {input_name}")
        old = ins[input_name]
        if isinstance(old, list) and len(old) == 2 and isinstance(old[1], int):
            raise CliError(E_BAD_PARAM, "不能覆盖链接输入")
        if isinstance(value, (dict, list)) and input_name != "loras":
            raise CliError(E_BAD_PARAM, "节点参数只允许标量/下拉值")
        new_value = value
        if input_name != "loras":
            try:
                if isinstance(old, bool):
                    new_value = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")
                elif isinstance(old, int) and not isinstance(old, bool):
                    new_value = int(value)
                elif isinstance(old, float):
                    new_value = float(value)
            except (TypeError, ValueError):
                raise CliError(E_BAD_PARAM, f"节点 {node_id}.{input_name} 需要 {type(old).__name__}")
        ins[input_name] = new_value
        if input_name == "loras":
            entries = new_value.get("__value__") if isinstance(new_value, dict) else new_value
            if isinstance(entries, list) and isinstance(ins.get("text"), str):
                ins["text"] = " ".join(
                    f"<lora:{e.get('name')}:{e.get('strength', 1.0)}>"
                    for e in entries if isinstance(e, dict) and e.get("name") and e.get("active", True)
                )

    variant_ids = sorted(registry.variants(spec))
    if variant_ids:
        vf = str(spec.get("variant_field"))
        default_variant = registry.variant_id(spec, None)
        graphs = {vid: registry.load_graph(spec, {vf: vid}) for vid in variant_ids}
        present = [vid for vid, g in graphs.items() if str(node_id) in g]
        if not present:
            raise CliError(E_NOT_FOUND, f"图中没有节点 {node_id}")
        default_src = graphs.get(default_variant) if default_variant in present else None

        def make_mutator(source):
            def mut(target):
                mutate_in_graph(source)
                target.clear()
                target.update(source)
            return mut

        res = workflow_store.mutate(
            wf_id, "edit_node",
            mutate_graph=make_mutator(default_src) if default_src is not None else None,
            mutate_variant_graphs={
                vid: make_mutator(graphs[vid]) for vid in present if vid != default_variant
            } or None,
        )
    else:
        res = workflow_store.mutate(wf_id, "edit_node", mutate_graph=mutate_in_graph)
    return {"workflow": wf_id, "target": "graph", "node": node_id,
            "input": input_name, "backup": res.get("backup")}


def update_meta(wf_id: str, name: str | None = None, description: str | None = None) -> dict:
    def mutate(data):
        if name is not None:
            data["name"] = str(name)
        if description is not None:
            data["description"] = str(description)

    workflow_store.mutate(wf_id, "edit_meta", mutate_spec=mutate)
    return registry.describe(registry.get(wf_id), full=False)


def set_default(wf_id: str | None) -> dict:
    wf_id = str(wf_id or "").strip()
    if wf_id:
        registry.get(wf_id)
    config.update(lambda cfg: cfg.__setitem__("default_workflow", wf_id))
    return {"default_workflow": wf_id}


def rename(wf_id: str, new_id: str, scope: str = "effective", force_refs: bool = False) -> dict:
    return workflow_store.rename(wf_id, new_id, scope=scope, force_refs=force_refs)


def copy(wf_id: str, new_id: str, name: str | None = None, force: bool = False) -> dict:
    res = workflow_store.copy(wf_id, new_id, name=name, force=force)
    # core 只搬 spec/graph/_src；raw 旁路与 analysis 缓存由插件补齐（失败只记 warning）
    warnings = list(res.get("warnings") or [])
    spec_path = Path(str(res.get("spec_path") or ""))
    src_spec = Path(str(registry.get(wf_id).get("_file") or ""))
    if src_spec.parent.is_dir() and spec_path.parent.is_dir():
        for pattern, new in (
            (f"{wf_id}.raw.json", f"{new_id}.raw.json"),
            (f"{wf_id}.api.raw.json", f"{new_id}.api.raw.json"),
        ):
            for folder in dict.fromkeys((src_spec.parent, spec_path.parent)):
                raw = folder / pattern
                if not raw.is_file():
                    continue
                try:
                    shutil.copy2(raw, spec_path.parent / new)
                except OSError as exc:
                    warnings.append(f"raw 迁移失败：{exc}")
                break
    try:
        old_analysis = store.analysis_path(wf_id)
        if old_analysis.is_file():
            data = json.loads(old_analysis.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                data["workflow"] = new_id
                src = data.get("source")
                if isinstance(src, dict) and str(src.get("file") or "").startswith(f"_src_{wf_id}"):
                    src["file"] = str(src["file"]).replace(f"_src_{wf_id}", f"_src_{new_id}", 1)
                try:
                    data["spec_sha256"] = store.file_sha256(spec_path)
                    data["api_sha256"] = store.file_sha256(Path(str(res.get("api_path") or "")))
                except OSError:
                    pass
                store.write_analysis(new_id, data)
    except (OSError, ValueError) as exc:
        warnings.append(f"analysis 复制失败：{exc}")
    if warnings:
        res["warnings"] = warnings
    return res


def delete(wf_id: str, scope: str = "effective", force_refs: bool = False) -> dict:
    return workflow_store.delete(wf_id, scope=scope, force_refs=force_refs)


def backups(wf_id: str) -> list[dict]:
    items = workflow_store.backups(wf_id)
    return [
        {"ts": m.get("ts"), "reason": m.get("reason"), "created": m.get("created"),
         "spec_sha256": m.get("spec_sha256"), "api_sha256": m.get("api_sha256")}
        for m in items
    ]


def restore(wf_id: str, ts: str, target_layer: str = "auto") -> dict:
    # builtin 只读：core 只在写回时避开 _builtin，这里把「还原 builtin」直接拒绝
    if workflow_store.is_builtin(str(wf_id or "")):
        raise CliError("forbidden", "builtin 工作流是只读的，不能还原")
    return workflow_store.restore(wf_id, ts, target_layer=target_layer)


def set_lora_stack(wf_id: str, node: str, items: list[dict]) -> dict:
    spec = registry.get(wf_id)
    graph = registry.load_graph(spec)
    target = graph.get(str(node))
    if target is None:
        raise CliError(E_NOT_FOUND, f"图中没有 LoRA 节点 {node}")
    cls = str(target.get("class_type") or "")
    if "Power" in cls:
        raise CliError("unsupported", "Power Lora Loader 暂不支持写回")
    normalized = []
    for e in items:
        if not isinstance(e, dict) or not e.get("name"):
            continue
        strength = e.get("strength", 1.0)
        clip = e.get("clip_strength", e.get("clipStrength", strength))
        normalized.append({
            "name": str(e["name"]),
            "strength": float(strength) if strength is not None else 1.0,
            "clipStrength": float(clip) if clip is not None else 1.0,
            "active": bool(e.get("active", True)),
        })

    def mutate_graph(g):
        n = g.get(str(node))
        if n is None:
            raise CliError(E_NOT_FOUND, f"图中没有 LoRA 节点 {node}")
        ins = n.setdefault("inputs", {})
        if isinstance(ins.get("loras"), (dict, list)):
            ins["loras"] = {"__value__": normalized}
            if isinstance(ins.get("text"), str):
                ins["text"] = " ".join(
                    f"<lora:{e['name']}:{e['strength']}>" for e in normalized if e.get("active", True)
                )
        elif isinstance(ins.get("lora_name"), str):
            if len(normalized) == 1:
                ins["lora_name"] = normalized[0]["name"]
                ins["strength_model"] = normalized[0]["strength"]
                if "strength_clip" in ins:
                    ins["strength_clip"] = normalized[0]["clipStrength"]
            else:
                from agentbridge.services.lora import rebuild_chain

                rebuilt = rebuild_chain(g, normalized)
                g.clear()
                g.update(rebuilt)
        else:
            raise CliError("unsupported", f"节点 {node} 不是可写的 LoRA 栈")

    res = workflow_store.mutate(wf_id, "edit_lora_stack", mutate_graph=mutate_graph)
    return {"workflow": wf_id, "node": node, "count": len(normalized), "backup": res.get("backup")}


def set_prompt(wf_id: str, text: str, slot: str | None = None,
               node: str | None = None) -> dict:
    spec = registry.get(wf_id)
    fmap = {f.get("key"): f for f in spec.get("fields") or []}
    field = fmap.get(slot or spec.get("prompt_slot"))
    if not field and not node:
        raise CliError(E_BAD_PARAM, "没有可写的提示词字段；请给 slot 或 node")
    graph = registry.load_graph(spec)
    if field:
        node = str(field.get("node"))
        input_name = str(field.get("input"))
    else:
        target = graph.get(str(node))
        if target is None:
            raise CliError(E_NOT_FOUND, f"图中没有节点 {node}")
        inputs = target.get("inputs")
        if not isinstance(inputs, dict):
            raise CliError(E_BAD_PARAM, f"节点 {node} 没有可写输入")
        for candidate in ("text", "prompt", "value"):
            if candidate in inputs:
                input_name = candidate
                break
        else:
            raise CliError(E_BAD_PARAM, f"无法确定节点 {node} 的提示词输入，请指定 slot 或字段映射")
    target = graph.get(str(node))
    if target is None:
        raise CliError(E_NOT_FOUND, f"图中没有节点 {node}")
    old = (target.get("inputs") or {}).get(input_name)
    if isinstance(old, list) and len(old) == 2 and isinstance(old[1], int):
        raise CliError(E_BAD_PARAM, "不能覆盖链接输入；请编辑上游 Primitive 节点")

    def mutate_graph(g):
        n = g.get(str(node))
        n.setdefault("inputs", {})[input_name] = str(text)

    res = workflow_store.mutate(wf_id, "edit_prompt", mutate_graph=mutate_graph)
    return {"workflow": wf_id, "node": node, "input": input_name,
            "length": len(str(text)), "backup": res.get("backup")}
