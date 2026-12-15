"""分析 API graph：提示词链、LoRA 多栈、资产引用。

不直接改图；只产出结构化报告，供面板展示与 importer 生成 fields。
"""

from __future__ import annotations

import re
import time
from typing import Any

SAMPLERS = {"KSampler", "KSamplerAdvanced", "SamplerCustom", "SamplerCustomAdvanced"}
TEXT_ENCODERS = {"CLIPTextEncode", "CLIPTextEncodeSDXL", "BNK_CLIPTextEncodeAdvanced"}
STRING_NODES = {"PrimitiveStringMultiline", "PrimitiveString", "String", "StringConcatenate"}
JOIN_NODES = {"JoinStringMulti", "JoinStringMulti?"}
LORA_CLASSES = {
    "LoraLoader", "LoraLoaderModelOnly", "Lora Loader (LoraManager)",
    "Power Lora Loader (rgthree)",
}
VIDEO_LOADERS = {
    "LoadVideo", "VHS_LoadVideo", "VHS_LoadVideoPath",
    "VHS_LoadVideoFFmpeg", "VHS_LoadVideoFFmpegPath", "VHS_LoadImages",
}
VIDEO_OUTPUTS = {"VHS_VideoCombine", "SaveVideo", "SaveAnimatedWEBP", "SaveAnimatedPNG"}
VIDEO_LOADER_FIELDS = (
    ("video", "输入视频", "text", {}),
    ("video_path", "输入视频路径", "text", {}),
    ("video_file", "输入视频文件", "text", {}),
    ("force_rate", "读取帧率", "float", {"min": 0, "max": 240, "step": 0.01}),
    ("force_size", "视频缩放模式", "text", {}),
    ("custom_width", "视频宽", "int", {"min": 64, "max": 8192, "step": 1}),
    ("custom_height", "视频高", "int", {"min": 64, "max": 8192, "step": 1}),
    ("frame_load_cap", "最多读取帧数", "int", {"min": 0, "max": 100000, "step": 1}),
    ("skip_first_frames", "跳过开头帧数", "int", {"min": 0, "max": 100000, "step": 1}),
    ("select_every_nth", "每 N 帧取 1", "int", {"min": 1, "max": 1000, "step": 1}),
)
VIDEO_OUTPUT_FIELDS = (
    ("frame_rate", "输出帧率", "float", {"min": 1, "max": 240, "step": 0.01}),
    ("format", "输出格式", "text", {}),
    ("filename_prefix", "输出文件名前缀", "text", {}),
    ("loop_count", "循环次数", "int", {"min": 0, "max": 100, "step": 1}),
    ("pingpong", "往返循环", "bool", {}),
    ("crf", "CRF 质量", "int", {"min": 0, "max": 51, "step": 1}),
)
MODEL_PASSTHROUGH_HINTS = ("SkipLayerGuidance", "ModelSampling", "Context", "Power Lora")
_ASSET_KEYS = {
    "unet_name": "unet",
    "ckpt_name": "checkpoint",
    "vae_name": "vae",
    "clip_name": "clip",
    "lora_name": "lora",
    "control_net_name": "controlnet",
    "upscale_model_name": "upscaler",
    "model_name": "upscaler",
}
_LORA_TAG = re.compile(r"<lora:([^:>]+):([-\d.]+)(?::([-\d.]+))?>", re.I)


def _link(v) -> tuple[str, int] | None:
    if isinstance(v, (list, tuple)) and len(v) == 2 and isinstance(v[1], int):
        return str(v[0]), int(v[1])
    return None


def _inputs(node: dict) -> dict:
    return node.get("inputs") if isinstance(node.get("inputs"), dict) else {}


def _title(node: dict) -> str:
    return str(((node.get("_meta") or {}).get("title")) or "")


def _parse_lora_items(node: dict) -> list[dict]:
    ins = _inputs(node)
    raw = ins.get("loras")
    if isinstance(raw, dict) and isinstance(raw.get("__value__"), list):
        raw = raw["__value__"]
    items: list[dict] = []
    if isinstance(raw, list):
        for e in raw:
            if not isinstance(e, dict) or not e.get("name"):
                continue
            strength = e.get("strength", 1.0)
            clip = e.get("clipStrength", strength)
            items.append({
                "name": str(e.get("name")),
                "strength": float(strength) if strength is not None else 1.0,
                "clip_strength": float(clip) if clip is not None else 1.0,
                "active": bool(e.get("active", True)),
                "local": False,
                "candidates": [],
                "status": "missing",
            })
    if not items and isinstance(ins.get("lora_name"), str) and ins["lora_name"].strip():
        strength = ins.get("strength_model", 1.0)
        clip = ins.get("strength_clip", strength)
        items.append({
            "name": ins["lora_name"].strip(),
            "strength": float(strength) if strength is not None else 1.0,
            "clip_strength": float(clip) if clip is not None else 1.0,
            "active": True,
            "local": False,
            "candidates": [],
            "status": "missing",
        })
    if not items:
        # rgthree Power Lora Loader：inputs 的 lora_1 / lora_2 ... 是字典槽。
        for key in sorted(ins, key=lambda k: (len(str(k)), str(k))):
            if not re.fullmatch(r"lora_\d+", str(key)):
                continue
            slot = ins.get(key)
            if not isinstance(slot, dict):
                continue
            name = slot.get("lora") if isinstance(slot.get("lora"), str) else slot.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            strength = slot.get("strength", slot.get("strength_model", 1.0))
            clip = slot.get("strengthTwo", slot.get("clipStrength"))
            if clip is None:
                clip = strength
            items.append({
                "name": name.strip(),
                "strength": float(strength) if strength is not None else 1.0,
                "clip_strength": float(clip) if clip is not None else 1.0,
                "active": bool(slot.get("on", slot.get("active", True))),
                "local": False,
                "candidates": [],
                "status": "missing",
            })
    if not items:
        text = ins.get("text")
        if isinstance(text, str):
            items = _items_from_text(text)
    return items


def _items_from_text(text: str) -> list[dict]:
    out = []
    for m in _LORA_TAG.finditer(str(text or "")):
        strength = float(m.group(2))
        clip = float(m.group(3)) if m.group(3) else strength
        out.append({
            "name": m.group(1).strip(),
            "strength": strength,
            "clip_strength": clip,
            "active": True,
            "local": False,
            "candidates": [],
            "status": "missing",
        })
    return out


def _bypass_lora_items(raw: dict) -> list[dict]:
    items: list[dict] = []
    wv = raw.get("widgets_values")
    if isinstance(wv, list):
        for v in wv:
            if isinstance(v, str):
                items.extend(_items_from_text(v))
            elif isinstance(v, dict):
                if isinstance(v.get("loras"), list):
                    for e in v["loras"]:
                        if isinstance(e, dict) and e.get("name"):
                            items.append({
                                "name": str(e["name"]),
                                "strength": float(e.get("strength", 1.0)),
                                "clip_strength": float(e.get("clipStrength", e.get("strength", 1.0))),
                                "active": bool(e.get("active", True)),
                                "local": False,
                                "candidates": [],
                                "status": "missing",
                            })
                elif isinstance(v.get("__value__"), list):
                    for e in v["__value__"]:
                        if isinstance(e, dict) and e.get("name"):
                            items.append({
                                "name": str(e["name"]),
                                "strength": float(e.get("strength", 1.0)),
                                "clip_strength": float(e.get("clipStrength", e.get("strength", 1.0))),
                                "active": bool(e.get("active", True)),
                                "local": False,
                                "candidates": [],
                                "status": "missing",
                            })
    return items


def _walk_model(api: dict, link, out: list[str], seen: set[str]):
    src = _link(link)
    if not src:
        return
    nid, _slot = src
    if nid in seen or nid not in api:
        return
    seen.add(nid)
    node = api[nid]
    cls = str(node.get("class_type") or "")
    if cls in LORA_CLASSES or "loras" in _inputs(node):
        out.append(nid)
    _walk_model(api, _inputs(node).get("model"), out, seen)


def _stage_for(api: dict, sampler_id: str, stack_node: str) -> str:
    # 从 sampler 沿 model 找 UNET/Checkpoint 名，粗略判 MOSS/Krea
    seen: set[str] = set()
    cur = api.get(sampler_id)
    while cur and cur_id(cur) not in seen:
        seen.add(cur_id(cur))
        nxt = _link(_inputs(cur).get("model"))
        if not nxt:
            break
        cur = api.get(nxt[0])
        if not cur:
            break
        ins = _inputs(cur)
        name = str(ins.get("unet_name") or ins.get("ckpt_name") or "").lower()
        if name:
            if "moss" in name:
                return "moss"
            if "krea" in name:
                return "krea"
    return "main"


def cur_id(node: dict) -> str:
    return str(node.get("_nid") or id(node))


def _text_sources(api: dict, link, role: str, seen: set[str] | None = None,
                  path: list[str] | None = None) -> list[dict]:
    """沿 conditioning/STRING 链收集文本源。返回 source 列表。"""
    seen = set(seen or ())
    path = list(path or ())
    src = _link(link)
    if not src:
        return []
    nid, _slot = src
    if nid in seen or nid not in api:
        return []
    seen.add(nid)
    node = api[nid]
    cls = str(node.get("class_type") or "")
    ins = _inputs(node)
    title = _title(node)
    if cls in TEXT_ENCODERS:
        text = ins.get("text")
        if isinstance(text, str):
            return [{
                "node": nid, "input": "text", "text": text, "title": title,
                "role": role, "editable": True, "path": path + [nid],
            }]
        return _text_sources(api, text, role, seen, path + [nid])
    if cls in STRING_NODES:
        name = "value" if cls.startswith("PrimitiveString") else ("string" if cls == "String" else "text")
        val = ins.get(name)
        if isinstance(val, str):
            return [{
                "node": nid, "input": name, "text": val, "title": title,
                "role": role, "editable": True, "path": path + [nid],
            }]
        return _text_sources(api, val, role, seen, path + [nid])
    if cls in JOIN_NODES:
        out = []
        count = int(ins.get("inputcount") or 0)
        for i in range(1, max(count, 1) + 1):
            val = ins.get(f"string_{i}")
            if val is None:
                continue
            if isinstance(val, str):
                if val.strip():
                    out.append({
                        "node": nid, "input": f"string_{i}", "text": val, "title": title,
                        "role": role, "editable": False, "path": path + [nid],
                    })
            else:
                out.extend(_text_sources(api, val, role, seen, path + [nid]))
        return out
    # 未知节点：若它有字符串型 text/value 输入，作为只读源
    for k in ("text", "value", "string"):
        val = ins.get(k)
        if isinstance(val, str) and val.strip():
            return [{
                "node": nid, "input": k, "text": val, "title": title,
                "role": role, "editable": False, "path": path + [nid],
            }]
        if val is not None:
            return _text_sources(api, val, role, seen, path + [nid])
    return []


def _composed(api: dict, sources: list[dict], link) -> str | None:
    """若 positive 直接/间接来自 JoinStringMulti，按 delimiter 拼 composed。"""
    src = _link(link)
    if not src:
        return None
    nid = src[0]
    node = api.get(nid) or {}
    if str(node.get("class_type")) in JOIN_NODES:
        ins = _inputs(node)
        count = int(ins.get("inputcount") or 0)
        delim = str(ins.get("delimiter") or " ")
        parts = []
        for i in range(1, max(count, 1) + 1):
            val = ins.get(f"string_{i}")
            if val is None:
                continue
            if isinstance(val, str):
                if val.strip():
                    parts.append(val)
                continue
            sub = _text_sources(api, val, "positive", set(), [nid])
            if sub:
                parts.append(sub[0].get("text") or "")
        if parts:
            return delim.join(parts)
    # 直接 CLIPTextEncode 常量 / 链接
    if str(node.get("class_type")) in TEXT_ENCODERS:
        text = _inputs(node).get("text")
        if isinstance(text, str):
            return text
        nxt = _link(text)
        if nxt:
            return _composed(api, sources, [nxt[0], nxt[1]])
    if sources:
        return " ".join(s.get("text") or "" for s in sources if s.get("text"))
    return None


def _sampler_info(api: dict, samplers: list[str]) -> dict:
    if not samplers:
        return {}
    node = api.get(samplers[0]) or {}
    cls = str(node.get("class_type") or "")
    ins = _inputs(node)
    info = {
        "steps": ins.get("steps"),
        "cfg": ins.get("cfg"),
        "sampler": ins.get("sampler_name"),
        "scheduler": ins.get("scheduler"),
        "denoise": ins.get("denoise"),
        "seed": ins.get("seed") if ins.get("seed") is not None else ins.get("noise_seed"),
    }
    if cls.startswith("SamplerCustom"):
        sig = _link(ins.get("sigmas"))
        if sig and sig[0] in api:
            s = _inputs(api[sig[0]])
            for k in ("steps", "scheduler", "denoise"):
                if s.get(k) is not None:
                    info[k] = s[k]
        sel = _link(ins.get("sampler"))
        if sel and sel[0] in api:
            s = _inputs(api[sel[0]])
            if s.get("sampler_name") is not None:
                info["sampler"] = s["sampler_name"]
    return {k: v for k, v in info.items() if v is not None}


def analyze(api_graph: dict, ui_graph: dict | None = None,
            bypass_nodes: list[dict] | None = None,
            muted_nodes: list[dict] | None = None,
            object_info: dict | None = None) -> dict:
    api = {str(k): v for k, v in (api_graph or {}).items() if isinstance(v, dict)}
    for nid, node in api.items():
        node["_nid"] = nid
    warnings: list[str] = []
    prompts: dict[str, Any] = {"positive": {"sources": []}, "negative": {"sources": []},
                               "others": [], "bypassed_sources": []}
    all_sources: list[dict] = []
    samplers = [nid for nid, n in api.items() if str(n.get("class_type")) in SAMPLERS]
    if not samplers:
        warnings.append("没有找到采样器节点")
    composed = None
    for sid in samplers:
        ins = _inputs(api[sid])
        for role in ("positive", "negative"):
            link = ins.get(role)
            if not link:
                continue
            srcs = _text_sources(api, link, role)
            for s in srcs:
                s["sampler"] = sid
                if not any(x["node"] == s["node"] and x["input"] == s["input"] for x in all_sources):
                    all_sources.append(s)
            if role == "positive" and composed is None:
                composed = _composed(api, srcs, link)

    def norm(s: dict) -> dict:
        return {k: s.get(k) for k in ("node", "input", "text", "title", "role", "editable", "path", "sampler") if k in s}

    pos = [norm(s) for s in all_sources if s.get("role") == "positive"]
    neg = [norm(s) for s in all_sources if s.get("role") == "negative"]
    prompts["positive"]["sources"] = pos
    prompts["negative"]["sources"] = neg
    prompts["composed_text"] = composed

    used = {(s["node"], s["input"]) for s in pos + neg}
    for nid, node in api.items():
        cls = str(node.get("class_type") or "")
        if cls not in STRING_NODES:
            continue
        for k in ("value", "string", "text"):
            val = _inputs(node).get(k)
            if isinstance(val, str) and val.strip() and (nid, k) not in used:
                prompts["others"].append({
                    "node": nid, "input": k, "text": val, "title": _title(node),
                    "role": "other", "editable": True, "path": [nid],
                })
                used.add((nid, k))

    for raw in bypass_nodes or []:
        cls = str(raw.get("class_type") or "")
        if cls in TEXT_ENCODERS or cls in STRING_NODES or cls in JOIN_NODES:
            wv = raw.get("widgets_values")
            text = ""
            if isinstance(wv, list):
                for v in wv:
                    if isinstance(v, str) and v.strip() and not v.startswith("{"):
                        text = v
                        break
            if text:
                prompts["bypassed_sources"].append({
                    "node": str(raw.get("node")), "class_type": cls,
                    "title": raw.get("title") or "", "text": text,
                    "bypassed": True, "editable": False,
                })

    # 字段：positive 主源 / negative / other
    editable_pos = [s for s in pos if s.get("editable")]
    editable_neg = [s for s in neg if s.get("editable")]
    if editable_pos:
        def score(s):
            title = str(s.get("title") or "").lower()
            return (1 if ("提示词" in title or "prompt" in title) else 0, len(s.get("text") or ""))
        main = max(editable_pos, key=score)
    else:
        main = None
    fields: list[dict] = []
    used_keys: set[str] = set()

    def add_field(key: str, label: str, s: dict):
        k = key
        n = 2
        while k in used_keys:
            k = f"{key}_{n}"
            n += 1
        used_keys.add(k)
        fields.append({
            "key": k, "label": label, "type": "textarea",
            "node": s["node"], "input": s["input"],
            "default": s.get("text") or "",
        })
        return k

    if main:
        add_field("positive", "正向提示词", main)
    for s in editable_neg:
        add_field("negative", "反向提示词", s)
        break
    for s in editable_pos:
        if s is main:
            continue
        add_field(f"prompt_{s['node']}", s.get("title") or f"提示词 {s['node']}", s)
    # other 可编辑源
    for s in prompts["others"]:
        if s.get("editable"):
            add_field(f"prompt_{s['node']}", s.get("title") or f"提示词 {s['node']}", s)

    # 视频工作流：加载节点与输出节点作为一等可编辑字段（而不是只读节点参数）
    def _is_link_value(value) -> bool:
        return (isinstance(value, (list, tuple)) and len(value) == 2
                and isinstance(value[1], int) and isinstance(value[0], (str, int))
                and not isinstance(value[0], bool))

    def _spec_options(cls_name: str, input_name: str):
        info = (object_info or {}).get(cls_name) or {}
        for section in ("required", "optional"):
            spec = ((info.get("input") or {}).get(section) or {}).get(input_name)
            if isinstance(spec, list) and spec:
                if isinstance(spec[0], list):
                    return [str(item) for item in spec[0][:100]]
                opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
                if isinstance(opts.get("options"), list):
                    return [str(item) for item in opts["options"][:100]]
        return None

    def add_video_field(nid, inp, label, typ, extra, ins):
        key = inp
        n = 2
        while key in used_keys:
            key = f"{inp}_{n}"
            n += 1
        used_keys.add(key)
        data = {"key": key, "label": label, "type": typ, "node": str(nid), "input": inp,
                "default": ins.get(inp)}
        data.update(extra)
        fields.append(data)

    for nid, node in api.items():
        cls = str(node.get("class_type") or "")
        ins = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}
        specs = VIDEO_LOADER_FIELDS if cls in VIDEO_LOADERS else (
            VIDEO_OUTPUT_FIELDS if cls in VIDEO_OUTPUTS else ())
        for inp, label, typ, extra in specs:
            if inp not in ins or _is_link_value(ins[inp]):
                continue
            extra2 = dict(extra)
            if inp in ("format", "force_size"):
                options = _spec_options(cls, inp)
                if options:
                    typ = "select"
                    extra2["options"] = options
            add_video_field(nid, inp, label, typ, extra2, ins)

    # LoRA：manager 一节点一栈；原生 LoraLoader 链合并成一栈（应用顺序）
    stacks: dict[str, dict] = {}
    covered: set[str] = set()
    bypass_ids = {str(b.get("node")) for b in (bypass_nodes or [])}
    for sid in samplers:
        chain: list[str] = []
        _walk_model(api, _inputs(api[sid]).get("model"), chain, set())
        order = list(reversed(chain))
        group: list[str] = []

        def flush_group(stage_sid: str, nodes_group: list[str]):
            if not nodes_group:
                return
            head = nodes_group[0]
            items = []
            for nid in nodes_group:
                items.extend(_parse_lora_items(api[nid]))
            covered.update(nodes_group)
            stacks[head] = {
                "id": f"node:{head}", "node": head, "nodes": nodes_group,
                "class_type": "LoraLoader chain",
                "format": "chain", "bypassed": False,
                "stage": _stage_for(api, stage_sid, head),
                "samplers": [stage_sid], "items": items,
            }

        for nid in order:
            node = api[nid]
            cls = str(node.get("class_type") or "")
            is_manager = "LoraManager" in cls or "Power Lora" in cls
            if is_manager:
                flush_group(sid, group)
                group = []
                if nid not in stacks:
                    covered.add(nid)
                    stacks[nid] = {
                        "id": f"node:{nid}", "node": nid, "nodes": [nid],
                        "class_type": cls,
                        "format": "manager" if "LoraManager" in cls else "power",
                        "bypassed": False,
                        "stage": _stage_for(api, sid, nid),
                        "samplers": [sid],
                        "items": _parse_lora_items(node),
                    }
            else:
                group.append(nid)
        flush_group(sid, group)
    # 未被 sampler 可达的 LoRA：仍列出（含 bypass）
    for nid, node in api.items():
        cls = str(node.get("class_type") or "")
        if nid in covered:
            continue
        if (cls in LORA_CLASSES or "loras" in _inputs(node)) and nid not in stacks:
            covered.add(nid)
            stacks[nid] = {
                "id": f"node:{nid}", "node": nid, "class_type": cls,
                "format": "manager" if "LoraManager" in cls else (
                    "power" if "Power" in cls else "chain"),
                "bypassed": nid in bypass_ids, "stage": "main", "samplers": [],
                "items": _parse_lora_items(node),
            }
    for raw in bypass_nodes or []:
        cls = str(raw.get("class_type") or "")
        if cls in LORA_CLASSES or "Lora" in cls:
            nid = str(raw.get("node"))
            if nid in stacks:
                stacks[nid]["bypassed"] = True
                continue
            stacks[nid] = {
                "id": f"node:{nid}", "node": nid, "class_type": cls,
                "format": "manager" if "LoraManager" in cls else ("power" if "Power" in cls else "chain"),
                "bypassed": True, "stage": "main", "samplers": [],
                "items": _bypass_lora_items(raw),
            }

    # 资产
    assets: list[dict] = []
    for nid, node in api.items():
        for name, val in _inputs(node).items():
            kind = _ASSET_KEYS.get(name)
            if not kind or not isinstance(val, str) or not val.strip():
                continue
            if name == "model_name" and kind == "upscaler" and "upscale" not in str(node.get("class_type", "")).lower():
                continue
            assets.append({
                "kind": kind, "node": nid, "input": name, "value": val.strip(),
                "status": "unknown", "local_name": "", "candidates": [],
            })

    prompts["fields"] = fields
    prompts["prompt_slot"] = "positive" if main else None
    for node in api.values():
        node.pop("_nid", None)
    return {
        "schema_version": 1,
        "generated_at": int(time.time()),
        "status": "ok",
        "prompts": prompts,
        "lora": {"stacks": list(stacks.values())},
        "assets": assets,
        "samplers": samplers,
        "sampler": _sampler_info(api, samplers),
        "warnings": warnings,
    }
