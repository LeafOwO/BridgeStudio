"""UI → API 转换（toolflow 版）。

相比 `tools/ui2api.py` 多做了：bypass 的 linked pass-through、Primitive/Set/Get、
autogrow 输入保留、blocking 判定、bypass/mute 节点清单；子图与 rgthree Context
明确判 unsupported，不产出可注册残图。
"""

from __future__ import annotations

from .errors import E_BAD_PARAM, CliError

MODE_MUTED = 2
MODE_BYPASS = 4
WIDGET_TYPES = {"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO"}
SEED_CONTROLS = {"fixed", "increment", "decrement", "randomize"}
SKIP_TYPES = {"Note", "MarkdownNote", "Reroute", "PrimitiveNode", "SetNode", "GetNode"}
FRONTEND_PREFIXES = ("Label", "Fast Groups Bypasser", "Context")
CONTEXT_TYPES = {"Context (rgthree)", "Context Big (rgthree)"}


def _bad(msg: str):
    raise CliError(E_BAD_PARAM, msg)


def _links(ui: dict) -> dict[int, dict]:
    out = {}
    for link in ui.get("links") or []:
        if isinstance(link, dict):
            out[int(link["id"])] = {
                "origin": int(link.get("origin_id")),
                "origin_slot": int(link.get("origin_slot") or 0),
                "type": link.get("type") or "",
            }
        elif isinstance(link, list) and len(link) == 6:
            out[int(link[0])] = {
                "origin": int(link[1]),
                "origin_slot": int(link[2]),
                "type": link[5] or "",
            }
    return out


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


def convert(ui: dict, object_info: dict, *, strict: bool = True) -> dict:
    warnings: list[str] = []
    nodes: dict[int, dict] = {}
    for raw in (ui.get("nodes") or []) if isinstance(ui, dict) else []:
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
    link_map = _links(ui if isinstance(ui, dict) else {})
    stats = {
        "ui_nodes": len(nodes), "api_nodes": 0, "bypassed": 0, "muted": 0,
        "reroutes": 0, "primitives": 0, "setget": 0, "subgraphs": 0,
        "dropped_links": 0,
    }
    blocking_warning = False
    unsupported: list[dict] = []
    missing: set[str] = set()
    bypass_nodes: list[dict] = []
    muted_nodes: list[dict] = []

    subs = ((ui.get("definitions") or {}).get("subgraphs") or [])
    if subs:
        stats["subgraphs"] = len(subs)
        unsupported.append({"reason": "subgraphs", "detail": [s.get("name") or s.get("id") for s in subs]})
    for n in nodes.values():
        if n.get("type") in CONTEXT_TYPES:
            unsupported.append({"reason": "context_nodes", "detail": [n.get("type")]})
            break
    if unsupported:
        return {
            "status": "unsupported", "graph": None, "stats": stats,
            "missing_classes": [], "unsupported": unsupported, "warnings": warnings,
            "bypass_nodes": bypass_nodes, "muted_nodes": muted_nodes,
        }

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
        if node.get("mode") == MODE_MUTED or typ in SKIP_TYPES:
            return None
        if typ.startswith("Label") or typ.startswith("Fast Groups Bypasser"):
            return None
        return ("link", str(l["origin"]), l["origin_slot"])

    def is_frontend(typ: str) -> bool:
        return typ in SKIP_TYPES or any(typ.startswith(p) for p in FRONTEND_PREFIXES)

    api: dict[str, dict] = {}
    for nid, n in nodes.items():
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
                if _input_kind(info, name) == "required":
                    dropped_required = True
                    blocking_warning = True
                    warnings.append(f"节点 {nid} 的必填输入 {name} 链路断开")
                else:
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
