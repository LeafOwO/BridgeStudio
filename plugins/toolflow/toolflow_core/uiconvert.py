"""UI → API 转换（toolflow 版，tools/ui2api.py 复用同一实现）。

    在基础转换之上支持：bypass 的 linked pass-through、Primitive/Set/Get、
    autogrow 输入保留、blocking 判定、bypass/mute 节点清单、输出可达性剪枝；
    ComfyUI Subgraph 递归展平、rgthree Context 字段路由与视频工作流节点。前端
    控制节点与第三方节点行为登记在 agentbridge.node_catalog（随框架发布）。
"""

from __future__ import annotations

import copy

from agentbridge import node_catalog

from .errors import E_BAD_PARAM, CliError

MODE_MUTED = 2
MODE_BYPASS = 4
WIDGET_TYPES = {"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO"}
SEED_CONTROLS = {"fixed", "increment", "decrement", "randomize"}
SKIP_TYPES = {"Note", "MarkdownNote", "Reroute", "PrimitiveNode", "SetNode", "GetNode"}
FRONTEND_PREFIXES = ("Label", "Fast Groups Bypasser", "Fast Groups Muter", "Context")
CONTEXT_TYPES = {"Context (rgthree)", "Context Big (rgthree)"}
_CONTEXT_SLOT_NAMES = {"base_ctx", "base_context", "context", "ctx"}
MAX_SUBGRAPH_DEPTH = 16
MAX_SUBGRAPH_DEFS = 256
MAX_UI_NODES = 10000
MAX_FLAT_NODES = 10000
MAX_FLAT_LINKS = 30000


def is_frontend_type(typ: str) -> bool:
    """仅前端 / 画布展示类节点：不进入 API 图（核心清单在内置节点目录登记）。"""
    s = str(typ or "")
    return (s in SKIP_TYPES or s in CONTEXT_TYPES or node_catalog.is_frontend_only(s)
            or any(s.startswith(prefix) for prefix in FRONTEND_PREFIXES))


def _bad(msg: str):
    raise CliError(E_BAD_PARAM, msg)


def _int_or(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _link_dicts(raw_links) -> list[dict]:
    out = []
    for link in raw_links or []:
        if isinstance(link, dict):
            if "id" not in link or "origin_id" not in link:
                continue
            out.append({
                "id": _int_or(link.get("id")),
                "origin_id": _int_or(link.get("origin_id")),
                "origin_slot": _int_or(link.get("origin_slot")),
                "target_id": _int_or(link.get("target_id")),
                "target_slot": _int_or(link.get("target_slot")),
                "type": link.get("type") or "",
            })
        elif isinstance(link, list) and len(link) == 6:
            out.append({
                "id": _int_or(link[0]),
                "origin_id": _int_or(link[1]),
                "origin_slot": _int_or(link[2]),
                "target_id": _int_or(link[3]),
                "target_slot": _int_or(link[4]),
                "type": link[5] or "",
            })
    return out


def _links(ui: dict) -> dict[int, dict]:
    out = {}
    for link in _link_dicts(ui.get("links") if isinstance(ui, dict) else None):
        out[link["id"]] = {
            "origin": link["origin_id"],
            "origin_slot": link["origin_slot"],
            "type": link["type"],
        }
    return out


def _boundary_id(boundary, default: int) -> int:
    if isinstance(boundary, dict) and boundary.get("id") is not None:
        return _int_or(boundary.get("id"), default)
    return default


def _widget_interface_values(instance: dict, definition: dict) -> dict[int, object]:
    """子图实例上的 widgets_values(_named) → 定义接口输入下标 → 常量值。"""
    def_inputs = definition.get("inputs") if isinstance(definition.get("inputs"), list) else []
    named = instance.get("widgets_values_named")
    named = named if isinstance(named, dict) else {}
    raw_wv = instance.get("widgets_values")
    list_wv = raw_wv if isinstance(raw_wv, list) else None
    dict_wv = raw_wv if isinstance(raw_wv, dict) else {}

    input_node_id = _boundary_id(definition.get("inputNode"), -10)
    def_nodes = definition.get("nodes") if isinstance(definition.get("nodes"), list) else []
    by_id = {}
    for n in def_nodes:
        if isinstance(n, dict):
            by_id[_int_or(n.get("id"))] = n
    widget_like: set[int] = set()
    for link in _link_dicts(definition.get("links") or []):
        if link["origin_id"] != input_node_id:
            continue
        target = by_id.get(link["target_id"])
        if not target:
            continue
        ins = target.get("inputs") if isinstance(target.get("inputs"), list) else []
        if 0 <= link["target_slot"] < len(ins) and isinstance(ins[link["target_slot"]], dict):
            if ins[link["target_slot"]].get("widget"):
                widget_like.add(link["origin_slot"])

    result: dict[int, object] = {}
    pos = 0
    for index, item in enumerate(def_inputs):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if name in named:
            result[index] = named[name]
        elif name in dict_wv:
            result[index] = dict_wv[name]
        elif str(index) in dict_wv:
            result[index] = dict_wv[str(index)]
        if index in widget_like:
            if list_wv is not None and pos < len(list_wv):
                if index not in result and list_wv[pos] is not None:
                    result[index] = list_wv[pos]
            pos += 1
    return result


def _flatten_subgraphs(ui: dict, warnings: list[str]) -> tuple[dict, int]:
    """把 definitions.subgraphs 实例递归展开成单层 UI 图。

    子图输入链接：实例输入有外部链接则重接到内部目标；没有则把实例 widgets_values
    变成内部目标的常量（经合成 PrimitiveNode 注入，保持 widget 语义）。
    子图输出链接：按定义 output 槽的上游来源重接给外部消费者。
    """
    defs: dict[str, dict] = {}
    for sub in ((ui.get("definitions") or {}).get("subgraphs") or []):
        if not isinstance(sub, dict) or sub.get("id") is None:
            continue
        defs[str(sub["id"])] = sub
        name = sub.get("name")
        if isinstance(name, str) and name:
            defs.setdefault(name, sub)
    raw_nodes = [n for n in (ui.get("nodes") or []) if isinstance(n, dict)]
    if len(defs) > MAX_SUBGRAPH_DEFS:
        _bad(f"子图定义数量超过上限（{MAX_SUBGRAPH_DEFS}）")
    if len(raw_nodes) > MAX_UI_NODES:
        _bad(f"工作流节点数量超过上限（{MAX_UI_NODES}）")
    if not defs or not any(str(n.get("type")) in defs for n in raw_nodes):
        return ui, 0

    flat_nodes: dict[int, dict] = {}
    flat_links: list[dict] = []
    link_seq = 0
    stats = {"subgraphs": 0}
    max_id = 0
    for n in raw_nodes:
        nid = _int_or(n.get("id"), 0)
        max_id = max(max_id, nid)
    next_id = max_id + 1

    def alloc_id() -> int:
        nonlocal next_id
        if len(flat_nodes) >= MAX_FLAT_NODES:
            _bad(f"子图展开后节点数量超过上限（{MAX_FLAT_NODES}）")
        value = next_id
        next_id += 1
        return value

    def add_wire(src, target_id: int, target_slot: int, link_type: str, target_inputs: list,
                 mode_override: int = 0):
        nonlocal link_seq
        if src is None:
            return
        if not (0 <= target_slot < len(target_inputs)):
            return
        slot = target_inputs[target_slot]
        if not isinstance(slot, dict):
            return
        slot_type = slot.get("type") or link_type or "*"
        if src[0] == "const":
            prim_id = alloc_id()
            flat_nodes[prim_id] = {
                "id": prim_id, "type": "PrimitiveNode",
                "mode": MODE_MUTED if mode_override == MODE_MUTED else 0,
                "title": "子图常量",
                "inputs": [],
                "outputs": [{"name": "value", "type": slot_type, "links": []}],
                "widgets_values": [src[1]],
            }
            src = ("wire", prim_id, 0)
        if src[0] != "wire":
            return
        if len(flat_links) >= MAX_FLAT_LINKS:
            _bad(f"子图展开后连线数量超过上限（{MAX_FLAT_LINKS}）")
        link_seq += 1
        origin_id, origin_slot = src[1], src[2]
        flat_links.append({
            "id": link_seq,
            "origin_id": origin_id,
            "origin_slot": origin_slot,
            "target_id": target_id,
            "target_slot": target_slot,
            "type": link_type or slot_type,
        })
        slot["link"] = link_seq

    def expand_scope(raw_scope_nodes, raw_scope_links, *, input_node_id, output_node_id,
                     incoming_inputs, mode_override, stack, preserve_ids=False) -> dict[int, object]:
        scope_nodes = [n for n in (raw_scope_nodes or []) if isinstance(n, dict)]
        links = _link_dicts(raw_scope_links or [])
        links_by_id = {l["id"]: l for l in links}
        descriptors: dict[int, dict] = {}
        pending_instances: set[int] = set()
        instance_order: list[int] = []
        expanding_instances: set[int] = set()

        # 1) 普通节点立即分配平面 id 并清空输入链接（后续统一重接）。
        for n in scope_nodes:
            if n.get("id") is None:
                continue
            nid = _int_or(n.get("id"), None)
            if nid is None:
                continue
            typ = n.get("type")
            if isinstance(typ, str) and typ in defs:
                pending_instances.add(nid)
                instance_order.append(nid)
                descriptors[nid] = {"kind": "pending", "node": n, "type": typ}
                continue
            node_copy = copy.deepcopy(n)
            flat_id = nid if preserve_ids and nid not in flat_nodes else alloc_id()
            node_copy["id"] = flat_id
            if mode_override == MODE_MUTED:
                node_copy["mode"] = MODE_MUTED
            elif mode_override == MODE_BYPASS:
                if node_copy.get("mode") not in (MODE_MUTED, MODE_BYPASS):
                    node_copy["mode"] = MODE_BYPASS
            ins = node_copy.get("inputs")
            if isinstance(ins, list):
                for slot in ins:
                    if isinstance(slot, dict):
                        slot["link"] = None
            elif ins is not None:
                node_copy["inputs"] = []
            flat_nodes[flat_id] = node_copy
            descriptors[nid] = {"kind": "node", "id": flat_id}

        def resolve_slot_source(origin_id: int, origin_slot: int):
            if input_node_id is not None and origin_id == input_node_id:
                return incoming_inputs.get(origin_slot)
            if origin_id in pending_instances:
                ensure_instance(origin_id)
            desc = descriptors.get(origin_id)
            if not desc:
                return None
            if desc.get("kind") == "node":
                return ("wire", desc["id"], origin_slot)
            if desc.get("kind") == "outputs":
                return (desc.get("sources") or {}).get(origin_slot)
            return None

        def ensure_instance(nid: int):
            if nid not in pending_instances:
                return
            desc = descriptors.get(nid)
            if not desc or desc.get("kind") != "pending":
                return
            if nid in expanding_instances:
                warnings.append(f"子图递归引用已截断：节点 {nid}")
                descriptors[nid] = {"kind": "outputs", "sources": {}}
                pending_instances.discard(nid)
                return
            node = desc["node"]
            typ = desc["type"]
            definition = defs.get(typ)
            if (not definition or typ in stack or len(stack) >= MAX_SUBGRAPH_DEPTH):
                warnings.append(f"子图展开已跳过（循环或嵌套过深）：{typ}")
                descriptors[nid] = {"kind": "outputs", "sources": {}}
                pending_instances.discard(nid)
                return
            expanding_instances.add(nid)
            try:
                widget_vals = _widget_interface_values(node, definition)
                def_inputs = definition.get("inputs") if isinstance(definition.get("inputs"), list) else []
                instance_slots = node.get("inputs") if isinstance(node.get("inputs"), list) else []
                slot_links: dict[str, object] = {}
                for slot in instance_slots:
                    if not isinstance(slot, dict):
                        continue
                    name = str(slot.get("name") or "")
                    if name and name not in slot_links:
                        slot_links[name] = slot.get("link")
                child_incoming: dict[int, object] = {}
                for di, item in enumerate(def_inputs):
                    if not isinstance(item, dict):
                        continue
                    name = str(item.get("name") or "")
                    src = None
                    if name in slot_links and slot_links[name] is not None:
                        link = links_by_id.get(_int_or(slot_links[name], -1))
                        if link:
                            src = resolve_slot_source(link["origin_id"], link["origin_slot"])
                    if src is None and di in widget_vals:
                        src = ("const", widget_vals[di])
                    child_incoming[di] = src
                child_mode = mode_override
                node_mode = node.get("mode")
                if mode_override == MODE_MUTED or node_mode == MODE_MUTED:
                    child_mode = MODE_MUTED
                elif node_mode == MODE_BYPASS:
                    child_mode = MODE_BYPASS
                child_input_id = _boundary_id(definition.get("inputNode"), -10)
                child_output_id = _boundary_id(definition.get("outputNode"), -20)
                outputs = expand_scope(
                    definition.get("nodes") or [], definition.get("links") or [],
                    input_node_id=child_input_id, output_node_id=child_output_id,
                    incoming_inputs=child_incoming, mode_override=child_mode,
                    stack=stack + (typ,), preserve_ids=False,
                )
                descriptors[nid] = {"kind": "outputs", "sources": outputs}
                pending_instances.discard(nid)
                stats["subgraphs"] += 1
            finally:
                expanding_instances.discard(nid)

        for nid in instance_order:
            ensure_instance(nid)
        while pending_instances:
            ensure_instance(next(iter(pending_instances)))

        output_sources: dict[int, object] = {}
        for link in links:
            src = resolve_slot_source(link["origin_id"], link["origin_slot"])
            target_id = link["target_id"]
            target_slot = link["target_slot"]
            if output_node_id is not None and target_id == output_node_id:
                output_sources[target_slot] = src
                continue
            desc = descriptors.get(target_id)
            if not desc or desc.get("kind") != "node":
                # 指向子图实例输入的链接已在实例展开时消费
                continue
            target_node = flat_nodes.get(desc["id"])
            ins = target_node.get("inputs") if isinstance(target_node, dict) else None
            if not isinstance(ins, list):
                continue
            add_wire(src, desc["id"], target_slot, link.get("type") or "", ins, mode_override)
        return output_sources

    expand_scope(raw_nodes, ui.get("links") or [], input_node_id=None, output_node_id=None,
                 incoming_inputs={}, mode_override=0, stack=(), preserve_ids=True)
    # 展平后按新 link 号重建各节点 outputs[].links，避免保留旧子图内编号。
    for node in flat_nodes.values():
        outs = node.get("outputs") if isinstance(node, dict) else None
        if isinstance(outs, list):
            for slot in outs:
                if isinstance(slot, dict):
                    slot["links"] = []
    for link in flat_links:
        origin = flat_nodes.get(link["origin_id"])
        outs = origin.get("outputs") if isinstance(origin, dict) else None
        if (isinstance(outs, list) and 0 <= link["origin_slot"] < len(outs)
                and isinstance(outs[link["origin_slot"]], dict)):
            outs[link["origin_slot"]].setdefault("links", []).append(link["id"])
    flat = {"nodes": list(flat_nodes.values()), "links": flat_links}
    return flat, stats["subgraphs"]


def flatten(ui: dict) -> dict:
    """公开给 importer 等调用方：返回展开子图后的单层 UI 图（不修改输入）。"""
    if not isinstance(ui, dict):
        return {"nodes": [], "links": []}
    warnings: list[str] = []
    flat, _ = _flatten_subgraphs(ui, warnings)
    return flat


def _widget_specs(info: dict) -> list[tuple[str, dict, bool]]:
    specs = []
    inp = (info or {}).get("input") or {}
    for section in ("required", "optional"):
        for name, spec in (inp.get(section) or {}).items():
            if not isinstance(spec, list) or not spec:
                continue
            typ = spec[0]
            opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
            if isinstance(typ, list):
                is_widget = True
            else:
                is_widget = str(typ).upper() in WIDGET_TYPES and not opts.get("forceInput")
            if is_widget:
                specs.append((name, opts, bool(opts.get("control_after_generate"))))
    return specs


def _input_kind(info: dict, name: str) -> str:
    """required / optional / autogrow / unknown"""
    inp = (info or {}).get("input") or {}
    required = inp.get("required") or {}
    optional = inp.get("optional") or {}
    if name in required:
        spec = required[name]
        if isinstance(spec, list) and spec and str(spec[0]).upper() == "COMFY_AUTOGROW_V3":
            return "autogrow"
        return "required"
    if name in optional:
        return "optional"
    parent = name.rpartition(".")[0]
    if parent and (parent in required or parent in optional):
        return "autogrow"
    if name.startswith("string_") and ("string_1" in required or "string_1" in optional):
        return "autogrow"
    return "unknown"


def _default_for(info: dict, name: str):
    inp = (info or {}).get("input") or {}
    for section in ("required", "optional"):
        spec = (inp.get(section) or {}).get(name)
        if isinstance(spec, list) and len(spec) > 1 and isinstance(spec[1], dict):
            if "default" in spec[1]:
                return spec[1]["default"]
    return None


def _norm_name(raw) -> str:
    return "".join(ch for ch in str(raw or "").strip().lower() if ch.isalnum() or ch == "_")


def convert(ui: dict, object_info: dict, *, strict: bool = True) -> dict:
    warnings: list[str] = []
    stats = {
        "ui_nodes": 0, "api_nodes": 0, "bypassed": 0, "muted": 0,
        "reroutes": 0, "primitives": 0, "setget": 0, "subgraphs": 0,
        "contexts": 0, "dropped_links": 0,
    }
    ui_obj = ui if isinstance(ui, dict) else {}
    flat_ui, sub_count = _flatten_subgraphs(ui_obj, warnings)
    stats["subgraphs"] = sub_count
    nodes: dict[int, dict] = {}
    for raw in (flat_ui.get("nodes") or []):
        if not isinstance(raw, dict):
            continue
        try:
            nid = int(raw.get("id"))
        except (TypeError, ValueError):
            continue
        typ = raw.get("type")
        if not isinstance(typ, str) or not typ.strip():
            warnings.append(f"节点 {nid} 缺少 type，已跳过")
            continue
        nodes[nid] = raw
    stats["ui_nodes"] = len(nodes)
    link_map = _links(flat_ui)
    stats["contexts"] = sum(1 for n in nodes.values() if n.get("type") in CONTEXT_TYPES)
    blocking_warning = False
    unsupported: list[dict] = []
    missing: set[str] = set()
    bypass_nodes: list[dict] = []
    muted_nodes: list[dict] = []

    # Set/Get 名字映射
    set_map: dict[str, object] = {}
    for nid, n in nodes.items():
        if n.get("type") != "SetNode":
            continue
        wv = n.get("widgets_values") or []
        name = str(wv[0]) if isinstance(wv, list) and wv else ""
        if not name:
            continue
        link_id = None
        for slot in n.get("inputs") or []:
            if slot.get("link") is not None:
                link_id = slot["link"]
                break
        if link_id is not None:
            set_map[name] = ("link", link_id)
        elif isinstance(wv, list) and len(wv) > 1:
            set_map[name] = ("const", wv[1])

    # bypass：输出槽 → 同类型输入槽（只认 linked / const，widget-only 不 pass）
    bypass_map: dict[tuple[int, int], object] = {}
    for nid, n in nodes.items():
        if n.get("mode") != MODE_BYPASS:
            continue
        out_slots = n.get("outputs") or []
        in_slots = n.get("inputs") or []
        for oi, out in enumerate(out_slots):
            typ = out.get("type")
            src = None
            for ins in in_slots:
                if typ and ins.get("type") == typ and ins.get("link") is not None:
                    src = ("link", ins["link"])
                    break
            bypass_map[(nid, oi)] = src
        bypass_nodes.append(
            {
                "node": str(nid),
                "class_type": n.get("type"),
                "title": n.get("title") or "",
                "inputs": n.get("inputs") or [],
                "outputs": out_slots,
                "widgets_values": n.get("widgets_values"),
                "loras": _bypass_loras(n),
            }
        )
        stats["bypassed"] += 1

    for nid, n in nodes.items():
        if n.get("mode") == MODE_MUTED:
            muted_nodes.append({"node": str(nid), "class_type": n.get("type")})
            stats["muted"] += 1

    context_cache: dict[int, dict] = {}
    context_warned: set[tuple[int, str]] = set()

    def resolve_link(link_id: int | None, depth: int = 0):
        if link_id is None or depth > 32:
            return None
        l = link_map.get(int(link_id))
        if not l:
            return None
        node = nodes.get(l["origin"])
        if node is None:
            return None
        typ = node.get("type")
        if typ in CONTEXT_TYPES:
            if node.get("mode") == MODE_MUTED:
                return None
            return resolve_context_output(l["origin"], l["origin_slot"])
        if typ == "Reroute":
            stats["reroutes"] += 1
            up = None
            for slot in node.get("inputs") or []:
                if slot.get("link") is not None:
                    up = slot["link"]
                    break
            return resolve_link(up, depth + 1)
        if typ == "GetNode":
            stats["setget"] += 1
            wv = node.get("widgets_values") or []
            name = str(wv[0]) if isinstance(wv, list) and wv else ""
            entry = set_map.get(name)
            if not entry:
                return None
            kind, val = entry
            return resolve_link(val, depth + 1) if kind == "link" else ("const", val)
        if typ == "PrimitiveNode":
            stats["primitives"] += 1
            wv = node.get("widgets_values") or []
            return ("const", wv[0] if isinstance(wv, list) and wv else None)
        if node.get("mode") == MODE_BYPASS:
            entry = bypass_map.get((l["origin"], l["origin_slot"]))
            if entry is None:
                return None
            kind, val = entry
            return resolve_link(val, depth + 1) if kind == "link" else ("const", val)
        if node.get("mode") == MODE_MUTED or is_frontend_type(typ):
            return None
        return ("link", str(l["origin"]), l["origin_slot"])

    def context_sources(node_id: int, stack: tuple[int, ...] = ()) -> dict[str, object]:
        cached = context_cache.get(node_id)
        if cached is not None:
            return cached
        node = nodes.get(node_id) or {}
        if node_id in stack or node.get("mode") == MODE_MUTED:
            return {}
        sources: dict[str, object] = {}
        slots = [s for s in (node.get("inputs") or []) if isinstance(s, dict)]
        # Context 级联：先继承上游 Context 的字段，再被本节点显式输入覆盖。
        for slot in slots:
            name = _norm_name(slot.get("name"))
            if name not in _CONTEXT_SLOT_NAMES or slot.get("link") is None:
                continue
            l = link_map.get(_int_or(slot.get("link"), -1))
            if not l:
                continue
            upstream = nodes.get(l["origin"])
            if upstream and upstream.get("type") in CONTEXT_TYPES:
                if upstream.get("mode") == MODE_MUTED:
                    continue
                sources.update(context_sources(l["origin"], stack + (node_id,)))
            else:
                src = resolve_link(slot.get("link"))
                if src is not None:
                    sources["context"] = src
        for slot in slots:
            raw_name = str(slot.get("name") or "").strip().lower()
            if not raw_name or _norm_name(raw_name) in _CONTEXT_SLOT_NAMES or slot.get("link") is None:
                continue
            src = resolve_link(slot.get("link"))
            if src is not None:
                sources[_norm_name(raw_name)] = src
        for key in ("widgets_values", "widgets_values_named"):
            wv = node.get(key)
            if isinstance(wv, dict):
                for k, v in wv.items():
                    sources.setdefault(_norm_name(k), ("const", v))
        if isinstance(node.get("widgets_values"), list):
            index = 0
            for slot in slots:
                if not slot.get("widget"):
                    continue
                name = str(slot.get("name") or (slot.get("widget") or {}).get("name") or "").strip().lower()
                if not name or _norm_name(name) in _CONTEXT_SLOT_NAMES:
                    continue
                if index < len(node["widgets_values"]):
                    sources.setdefault(_norm_name(name), ("const", node["widgets_values"][index]))
                index += 1
        context_cache[node_id] = sources
        return sources

    def resolve_context_output(node_id: int, origin_slot: int):
        node = nodes.get(node_id) or {}
        outs = node.get("outputs") if isinstance(node.get("outputs"), list) else []
        out_name = ""
        out_type = ""
        if 0 <= origin_slot < len(outs) and isinstance(outs[origin_slot], dict):
            out_name = str(outs[origin_slot].get("name") or "").strip().lower()
            out_type = str(outs[origin_slot].get("type") or "")
        sources = context_sources(node_id)
        if out_name and out_name in sources:
            return sources[out_name]
        if out_name:
            norm = _norm_name(out_name)
            for key, val in sources.items():
                if _norm_name(key) == norm:
                    return val
        if out_type:
            matches = []
            for slot in (node.get("inputs") or []):
                if not isinstance(slot, dict) or str(slot.get("type") or "") != out_type:
                    continue
                name = str(slot.get("name") or "").strip().lower()
                if name in ("context", "ctx") or slot.get("link") is None:
                    continue
                src = resolve_link(slot.get("link"))
                if src is not None:
                    matches.append(src)
            if len(matches) == 1:
                return matches[0]
        key = (node_id, out_name)
        if key not in context_warned:
            context_warned.add(key)
            warnings.append(f"Context 节点 {node_id} 的输出 {out_name or origin_slot} 没有对应上游输入，链路已断开")
        return None

    def is_frontend(typ: str) -> bool:
        return is_frontend_type(typ)

    def reachable_ids(seed_ids: set[int]) -> set[int]:
        """从输出节点反向收集执行期可达节点。

        与 ComfyUI 提交图一致：只有能走到输出节点的活跃节点才进入 API 图；
        被前端分组静音的孤立工具节点不会混进结果。找不到输出节点时返回空集，
        调用方按旧行为保留全部活跃节点。
        """
        if not seed_ids:
            return set()
        keep: set[int] = set()
        queue = list(seed_ids)
        while queue:
            nid = queue.pop()
            if nid in keep or nid not in nodes:
                continue
            keep.add(nid)
            for slot in nodes[nid].get("inputs") or []:
                if not isinstance(slot, dict) or slot.get("link") is None:
                    continue
                src = resolve_link(slot.get("link"))
                if src and src[0] == "link":
                    try:
                        upstream = int(src[1])
                    except (TypeError, ValueError):
                        continue
                    if upstream in nodes and upstream not in keep:
                        queue.append(upstream)
        return keep

    def _is_output_type(typ: str, node: dict | None = None) -> bool:
        if node_catalog.is_output_node(typ):
            return True
        meta = node_catalog.meta(typ)
        spec = object_info.get(typ)
        if meta:
            if meta.get("kind") in ("utility", "gate", "ui") and not meta.get("frontend"):
                if not isinstance(spec, dict) or not spec.get("output_node"):
                    return False
                # 有执行副作用的输出节点（cleanGpuUsed / VRAMCleanup / 比较器）：
                # 只有输入可从活跃链路解析时才作为根；被前端分组静音的孤立残留
                # 节点不应阻断其它模式的导入。
                if node is None:
                    return False
                for slot in node.get("inputs") or []:
                    if isinstance(slot, dict) and slot.get("link") is not None:
                        if resolve_link(slot.get("link")) is None:
                            return False
                return True
            # 已登记的计算/开关/LoRA/前端类即使 object_info 标了 output_node
            # 也不作为根（前端类另有 Note 等直接跳过）。
            return False
        if isinstance(spec, dict):
            return bool(spec.get("output_node"))
        # 未安装/未提供 object_info 的类保守当作输出根，避免静默丢弃后连
        # missing_classes 都不报；缺失类会在构建阶段明确报告。
        return True

    output_seeds = {
        nid for nid, n in nodes.items()
        if n.get("mode") not in (MODE_MUTED, MODE_BYPASS)
        and not is_frontend(str(n.get("type") or ""))
        and _is_output_type(str(n.get("type") or ""), n)
    }
    reachable = reachable_ids(output_seeds)
    stats["pruned"] = 0 if not reachable else sum(
        1 for nid, n in nodes.items()
        if nid not in reachable and n.get("mode") not in (MODE_MUTED, MODE_BYPASS)
        and not is_frontend(str(n.get("type") or ""))
    )

    api: dict[str, dict] = {}
    for nid, n in nodes.items():
        if reachable and nid not in reachable:
            continue
        typ = n.get("type")
        if n.get("mode") in (MODE_MUTED, MODE_BYPASS) or is_frontend(typ):
            continue
        info = object_info.get(typ)
        if info is None:
            missing.add(typ)
            continue
        inputs: dict[str, object] = {}
        linked_names: set[str] = set()
        dropped_required = False
        for slot in n.get("inputs") or []:
            link_id = slot.get("link")
            if link_id is None:
                continue
            name = slot.get("name") or ""
            if not name:
                continue
            src = resolve_link(link_id)
            if src is None:
                stats["dropped_links"] += 1
                kind = _input_kind(info, name)
                origin = link_map.get(_int_or(link_id, -1))
                origin_node = nodes.get(origin["origin"]) if origin else None
                # bypass/mute/前端节点断开的可选输入属于画布常态，不刷警告；
                # 必填输入断开仍按阻断处理。
                usual_drop = bool(
                    origin_node and (
                        origin_node.get("mode") in (MODE_MUTED, MODE_BYPASS)
                        or is_frontend(str(origin_node.get("type") or ""))
                    )
                )
                if kind == "required":
                    dropped_required = True
                    blocking_warning = True
                    warnings.append(f"节点 {nid} 的必填输入 {name} 链路断开")
                elif not usual_drop:
                    warnings.append(f"节点 {nid} 的可选输入 {name} 链路断开（bypass/mute）")
                continue
            if src[0] == "const":
                inputs[name] = src[1]
                continue
            linked_names.add(name)
            inputs[name] = [src[1], src[2]]
        wv = n.get("widgets_values")
        if isinstance(wv, dict):
            for k, v in wv.items():
                if k not in linked_names and k not in inputs:
                    inputs[k] = v
        else:
            values = list(wv or [])
            idx = 0
            for name, opts, takes_control in _widget_specs(info):
                if idx >= len(values):
                    break
                val = values[idx]
                idx += 1
                seedish = takes_control or ("seed" in name.lower())
                if seedish and idx < len(values) and values[idx] in SEED_CONTROLS:
                    idx += 1
                if name in linked_names or name in inputs:
                    continue
                inputs[name] = val
            leftover = [v for v in values[idx:] if not (isinstance(v, dict) and "version" in v)]
            required = (info.get("input") or {}).get("required") or {}
            unfilled = [name for name in required if name not in inputs and name not in linked_names]
            for name in unfilled:
                default = _default_for(info, name)
                if default is not None:
                    inputs[name] = default
                elif leftover:
                    inputs[name] = leftover.pop(0)
        # 必填但完全没值：用 object_info default 补，否则交给 validate 报
        required = (info.get("input") or {}).get("required") or {}
        for name in required:
            if name in inputs or name in linked_names:
                continue
            default = _default_for(info, name)
            if default is not None:
                inputs[name] = default
        api[str(nid)] = {
            "class_type": typ,
            "inputs": inputs,
            "_meta": {"title": n.get("title") or typ},
        }
        if dropped_required:
            blocking_warning = True
            warnings.append(f"节点 {nid} 有必填输入缺失，导入后无法运行")

    stats["api_nodes"] = len(api)
    blocking = bool(missing) or blocking_warning
    status = "blocked" if blocking else "ok"
    if strict and status != "ok":
        return {
            "status": status if missing else "blocked",
            "graph": None if strict else api,
            "stats": stats,
            "missing_classes": sorted(missing),
            "unsupported": [{"reason": "missing_classes", "detail": sorted(missing)}] if missing else [],
            "warnings": warnings,
            "bypass_nodes": bypass_nodes,
            "muted_nodes": muted_nodes,
        }
    return {
        "status": status,
        "graph": api,
        "stats": stats,
        "missing_classes": sorted(missing),
        "unsupported": [],
        "warnings": warnings,
        "bypass_nodes": bypass_nodes,
        "muted_nodes": muted_nodes,
    }


def _bypass_loras(node: dict) -> list[dict]:
    wv = node.get("widgets_values") or []
    for item in wv if isinstance(wv, list) else []:
        if isinstance(item, dict) and isinstance(item.get("loras"), list):
            return item["loras"]
        if isinstance(item, dict) and "__value__" in item and isinstance(item["__value__"], list):
            return item["__value__"]
    return []
