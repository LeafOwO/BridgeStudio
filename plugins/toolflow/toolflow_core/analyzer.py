"""分析 API graph：提示词链、LoRA 多栈、资产引用。

不直接改图；只产出结构化报告，供面板展示与 importer 生成 fields。
"""

from __future__ import annotations

import re
import time
from typing import Any

from agentbridge import node_catalog
from agentbridge.services.workflow_fields import prompt_priority, prompt_sources

SAMPLERS = {"KSampler", "KSamplerAdvanced", "SamplerCustom", "SamplerCustomAdvanced"}
TEXT_ENCODERS = {"CLIPTextEncode", "CLIPTextEncodeSDXL", "BNK_CLIPTextEncodeAdvanced"}
STRING_NODES = {"PrimitiveStringMultiline", "PrimitiveString", "String"}
JOIN_NODES = {"JoinStringMulti", "JoinStringMulti?"}
CONCAT_NODES = {"StringConcatenate"}
LORA_CLASSES = {
    "LoraLoader", "LoraLoaderModelOnly", "Lora Loader (LoraManager)",
    "Power Lora Loader (rgthree)",
}
LOADER_FIELDS = {
    "UNETLoader": (("unet_name", "select", ("主模型",)), ("weight_dtype", "select", ("权重类型",))),
    "CheckpointLoaderSimple": (("ckpt_name", "select", ("检查点",)),),
    "CLIPLoader": (("clip_name", "select", ("文本编码器",)), ("type", "select", ("编码器类型",)),
                   ("device", "select", ("设备",))),
    "VAELoader": (("vae_name", "select", ("VAE",)),),
}
LATENT_CLASSES = {
    "EmptyLatentImage", "EmptySD3LatentImage", "EmptyFlux2LatentImage",
    "EmptyHunyuanLatentVideo", "EmptyLatentImagePresets",
}


def _is_link_value(value) -> bool:
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and isinstance(value[1], int) and not isinstance(value[1], bool)
            and isinstance(value[0], (str, int)) and not isinstance(value[0], bool))


def _spec_options(object_info: dict | None, cls_name: str, input_name: str):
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


def _unique_key(base: str, used: set[str]) -> str:
    key = base or "field"
    n = 2
    while key in used:
        key = f"{base}_{n}"
        n += 1
    used.add(key)
    return key


def _stage_tag(title: str) -> str:
    low = str(title or "").lower()
    if "moss" in low:
        return "moss"
    if "k2" in low or "krea" in low:
        return "k2"
    return ""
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
    """沿模型链收集 LoRA 栈节点；遇到开关 / 工具节点时跟踪全部上游分支。"""
    src = _link(link)
    if not src:
        return
    nid, _slot = src
    if nid in seen or nid not in api:
        return
    seen.add(nid)
    node = api[nid]
    cls = str(node.get("class_type") or "")
    ins = _inputs(node)
    if cls in LORA_CLASSES or "loras" in ins:
        out.append(nid)
    if _link(ins.get("model")):
        _walk_model(api, ins.get("model"), out, seen)
        return
    # 开关 / 透传节点：没有标准 model 输入时跟踪所有连线输入
    if node_catalog.is_switch_node(cls) or node_catalog.is_utility_node(cls) or node_catalog.passthrough_inputs(cls):
        for key, value in ins.items():
            if _is_link_value(value):
                _walk_model(api, value, out, seen)


def _stage_for(api: dict, sampler_id: str, stack_node: str) -> str:
    """从采样器标题或上游 UNET/Checkpoint 文件名判断 MOSS / K2（Krea）阶段。"""
    sampler = api.get(sampler_id) or {}
    tag = _stage_tag(_title(sampler))
    if tag:
        return tag
    seen: set[str] = set()
    queue = [sampler_id]
    while queue:
        nid = queue.pop(0)
        if nid in seen or nid not in api:
            continue
        seen.add(nid)
        node = api[nid]
        ins = _inputs(node)
        name = str(ins.get("unet_name") or ins.get("ckpt_name") or "").lower()
        if name:
            if "moss" in name:
                return "moss"
            if "krea" in name or "k2" in name:
                return "k2"
        model = ins.get("model")
        if _is_link_value(model):
            queue.append(str(model[0]))
        elif node_catalog.is_switch_node(str(node.get("class_type") or "")) or node_catalog.is_utility_node(str(node.get("class_type") or "")):
            for value in ins.values():
                if _is_link_value(value):
                    queue.append(str(value[0]))
    return "main"


def cur_id(node: dict) -> str:
    return str(node.get("_nid") or id(node))


def _safe_join_count(inputs: dict) -> int:
    raw = inputs.get("inputcount")
    if isinstance(raw, bool):
        return 1
    try:
        count = int(raw or 0)
    except (TypeError, ValueError, OverflowError):
        return 1
    return max(1, min(count, 256))


def _text_sources(api: dict, link, role: str, seen: set[str] | None = None,
                  path: list[str] | None = None, zeroed: bool = False) -> list[dict]:
    """沿 conditioning/STRING 链收集文本源。返回 source 列表。

    穿过 ConditioningZeroOut / 条件组合 / 显存清理 / 开关透传；被置零的条件
    标记 `zeroed=True`（负向词不生效）。开关节点不穿越，避免把触发词拼进提示词。
    """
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

    def mark(item: dict, editable: bool) -> dict:
        item["editable"] = bool(editable and not zeroed)
        if zeroed:
            item["zeroed"] = True
        return item

    if cls in TEXT_ENCODERS:
        text = ins.get("text")
        if isinstance(text, str):
            return [mark({
                "node": nid, "input": "text", "text": text, "title": title,
                "role": role, "path": path + [nid],
            }, True)]
        return _text_sources(api, text, role, seen, path + [nid], zeroed)
    if cls in CONCAT_NODES:
        out = []
        for key in ("string_a", "string_b"):
            val = ins.get(key)
            if val is None:
                continue
            if isinstance(val, str):
                if val.strip():
                    out.append(mark({
                        "node": nid, "input": key, "text": val, "title": title,
                        "role": role, "path": path + [nid],
                    }, False))
            elif _is_link_value(val):
                out.extend(_text_sources(api, val, role, seen, path + [nid], zeroed))
        return out
    if cls in STRING_NODES:
        name = "value" if cls.startswith("PrimitiveString") else ("string" if cls == "String" else "text")
        val = ins.get(name)
        if isinstance(val, str):
            return [mark({
                "node": nid, "input": name, "text": val, "title": title,
                "role": role, "path": path + [nid],
            }, True)]
        return _text_sources(api, val, role, seen, path + [nid], zeroed)
    if cls in JOIN_NODES:
        out = []
        count = _safe_join_count(ins)
        for i in range(1, count + 1):
            val = ins.get(f"string_{i}")
            if val is None:
                continue
            if isinstance(val, str):
                if val.strip():
                    out.append(mark({
                        "node": nid, "input": f"string_{i}", "text": val, "title": title,
                        "role": role, "path": path + [nid],
                    }, False))
            elif _is_link_value(val):
                out.extend(_text_sources(api, val, role, seen, path + [nid], zeroed))
        return out
    # 节点兼容目录中的条件后处理 / 工具透传（ConditioningZeroOut / Combine / VRAMCleanup 等）
    meta = node_catalog.meta(cls)
    if meta.get("zeroed") or meta.get("kind") in ("conditioning", "utility", "gate"):
        z = zeroed or bool(meta.get("zeroed"))
        out = []
        for key, val in ins.items():
            if isinstance(val, str) and val.strip() and key in ("text", "value", "string"):
                out.append(mark({
                    "node": nid, "input": key, "text": val, "title": title,
                    "role": role, "path": path + [nid],
                }, False))
            elif _is_link_value(val):
                out.extend(_text_sources(api, val, role, seen, path + [nid], z))
        return out
    # 其它字符串工具（StringConstant 等）
    text_in = node_catalog.text_primitive_input(cls)
    if text_in:
        val = ins.get(text_in)
        if isinstance(val, str):
            return [mark({
                "node": nid, "input": text_in, "text": val, "title": title,
                "role": role, "path": path + [nid],
            }, True)]
        return _text_sources(api, val, role, seen, path + [nid], zeroed)
    # 未知节点：若它有字符串型 text/value 输入，作为只读源
    for k in ("text", "value", "string"):
        val = ins.get(k)
        if isinstance(val, str) and val.strip():
            return [mark({
                "node": nid, "input": k, "text": val, "title": title,
                "role": role, "path": path + [nid],
            }, False)]
        if val is not None and not isinstance(val, (dict, bool, int, float)):
            sub = _text_sources(api, val, role, seen, path + [nid], zeroed)
            if sub:
                return sub
    return []


def _composed(api: dict, sources: list[dict], link, _seen: set[str] | None = None,
              _depth: int = 0) -> str | None:
    """若 positive 直接/间接来自 JoinStringMulti / StringConcatenate，按分隔符拼 composed。"""
    if _depth > 32:
        return None
    src = _link(link)
    if not src:
        return None
    nid = src[0]
    seen = set(_seen or ())
    if nid in seen:
        return None
    seen.add(nid)
    node = api.get(nid) or {}
    cls = str(node.get("class_type") or "")
    if cls in CONCAT_NODES:
        ins = _inputs(node)
        delim = str(ins.get("delimiter") or "")
        parts = []
        for key in ("string_a", "string_b"):
            val = ins.get(key)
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
    if cls in JOIN_NODES:
        ins = _inputs(node)
        count = _safe_join_count(ins)
        delim = str(ins.get("delimiter") or " ")
        parts = []
        for i in range(1, count + 1):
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
            return _composed(api, sources, [nxt[0], nxt[1]], seen, _depth + 1)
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
    diagnostics: dict[tuple[str, str], dict] = {}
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
                key = (s["node"], s["input"])
                if key not in diagnostics or (diagnostics[key].get("zeroed") and not s.get("zeroed")):
                    diagnostics[key] = s
            if role == "positive" and composed is None:
                composed = _composed(api, srcs, link)

    # Use the same writable endpoints and ordering as drag-and-drop import.
    # Keep toolflow's path diagnostics and read-only/zeroed sources in the report.
    endpoints = prompt_sources(api, [])
    all_sources = []
    included = set()
    for role in ("positive", "negative"):
        for key, title in endpoints[role].items():
            if key in included:
                continue
            included.add(key)
            nid, name = key
            old = diagnostics.pop(key, {})
            if old.get("role") != role or old.get("zeroed"):
                old = {}
            all_sources.append(dict(old, node=nid, input=name, role=role, title=title,
                                    text=_inputs(api[nid])[name], editable=True))
    all_sources.extend(diagnostics.values())

    def norm(s: dict) -> dict:
        return {k: s.get(k) for k in ("node", "input", "text", "title", "role", "editable",
                                      "zeroed", "path", "sampler") if k in s}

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

    # 字段：positive 主源 / negative / other + 采样器/尺寸/模型/保存/开关
    fields: list[dict] = []
    hidden: list[dict] = []
    used_keys: set[str] = set()
    used_targets: set[tuple[str, str]] = set()

    def push_field(base_key: str, label: str, nid, inp: str, typ: str,
                   extra: dict | None = None, default: Any = None) -> str | None:
        nid_s = str(nid)
        if (nid_s, inp) in used_targets:
            return None
        key = _unique_key(base_key, used_keys)
        data: dict[str, Any] = {
            "key": key, "label": label or key, "type": typ, "node": nid_s, "input": inp,
        }
        if default is not None:
            data["default"] = default
        if extra:
            data.update(extra)
        fields.append(data)
        used_targets.add((nid_s, inp))
        return key

    editable_pos = [s for s in pos if s.get("editable") and not s.get("zeroed")]
    editable_neg = [s for s in neg if s.get("editable") and not s.get("zeroed")]
    seen_hidden: set[tuple[str, str]] = set()
    for s in pos + neg:
        if not s.get("zeroed"):
            continue
        sig = (str(s["node"]), str(s["input"]))
        if sig in seen_hidden:
            continue
        seen_hidden.add(sig)
        hidden.append({
            "node": str(s["node"]), "input": str(s["input"]), "role": s.get("role"),
            "title": s.get("title") or "", "reason": "zeroed",
            "message": "条件被 ConditioningZeroOut 置零，提示词不生效",
        })
    for sources in (editable_pos, editable_neg):
        sources.sort(key=lambda s: prompt_priority(s.get("title") or ""))
    main = editable_pos[0] if editable_pos else None

    def add_field(key: str, label: str, s: dict):
        if (s["node"], s["input"]) in endpoints["negative"] and s["role"] == "positive":
            label += "（正反向共用）"
        return push_field(key, label, s["node"], s["input"], "textarea",
                          {"section": "提示词"} if s["role"] != "other" else {"section": "其他文本"},
                          default=s.get("text") or "")

    if main:
        add_field("positive", main.get("title") or "正向提示词", main)
    for index, s in enumerate(editable_neg, 1):
        add_field("negative" if index == 1 else f"negative_{index}",
                  s.get("title") or ("反向提示词" if index == 1 else f"反向提示词 {index}"), s)
    for s in editable_pos:
        if s is main:
            continue
        add_field(f"prompt_{s['node']}", s.get("title") or f"提示词 {s['node']}", s)
    # other 可编辑源
    for s in prompts["others"]:
        if s.get("editable") and not s.get("zeroed"):
            add_field(f"prompt_{s['node']}", s.get("title") or f"提示词 {s['node']}", s)

    # 采样器字段：每个采样器的字面量参数（多阶段按标题加 moss_/k2_ 前缀）
    sampler_specs = {
        "KSampler": (
            ("seed", "seed", "随机种子", {"typed": "seed"}),
            ("steps", "steps", "步数", {"min": 1, "max": 200}),
            ("cfg", "cfg", "CFG", {"min": 0, "max": 40, "step": 0.1, "typed": "float"}),
            ("sampler_name", "sampler", "采样器", {"select": True}),
            ("scheduler", "scheduler", "调度器", {"select": True}),
            ("denoise", "denoise", "降噪", {"min": 0, "max": 1, "step": 0.01, "typed": "float"}),
        ),
        "KSamplerAdvanced": (
            ("noise_seed", "seed", "随机种子", {"typed": "seed"}),
            ("steps", "steps", "步数", {"min": 1, "max": 200}),
            ("cfg", "cfg", "CFG", {"min": 0, "max": 40, "step": 0.1, "typed": "float"}),
            ("sampler_name", "sampler", "采样器", {"select": True}),
            ("scheduler", "scheduler", "调度器", {"select": True}),
            ("start_at_step", "start_step", "起始步", {"min": 0, "max": 10000}),
            ("end_at_step", "end_step", "结束步", {"min": 0, "max": 10000}),
            ("add_noise", "add_noise", "添加噪波", {"select": True}),
            ("return_with_leftover_noise", "leftover_noise", "返回剩余噪波", {"select": True}),
        ),
    }
    multi_sampler = len(samplers) > 1
    for idx, sid in enumerate(samplers):
        node = api.get(sid) or {}
        cls = str(node.get("class_type") or "")
        specs = sampler_specs.get(cls)
        if not specs:
            continue
        ins = _inputs(node)
        title = _title(node)
        prefix = ""
        if multi_sampler:
            prefix = (_stage_tag(title) or ("moss" if idx == 0 else f"s{idx + 1}")) + "_"
        for inp, base, label, opt in specs:
            if inp not in ins or _is_link_value(ins[inp]):
                continue
            extra: dict[str, Any] = {}
            if opt.get("select"):
                typ = "select"
                extra["lookup"] = [str(sid), inp]
                opts = _spec_options(object_info, cls, inp)
                if opts:
                    extra["options"] = opts
            elif opt.get("typed") == "seed":
                typ = "seed"
            else:
                typ = str(opt.get("typed") or ("float" if isinstance(ins[inp], float) else "int"))
            for k in ("min", "max", "step"):
                if k in opt:
                    extra[k] = opt[k]
            label_full = f"{label} · {title}" if multi_sampler and title else label
            push_field(prefix + base, label_full, sid, inp, typ, extra, default=ins[inp])

    # 尺寸：固定宽高直接暴露；接 ResolutionSelector 时暴露选择器的可调项
    for nid, node in api.items():
        cls = str(node.get("class_type") or "")
        if cls not in LATENT_CLASSES:
            continue
        ins = _inputs(node)
        for inp, label, extra in (
            ("width", "宽度", {"min": 64, "max": 4096, "step": 8}),
            ("height", "高度", {"min": 64, "max": 4096, "step": 16}),
        ):
            val = ins.get(inp)
            if val is not None and not _is_link_value(val):
                push_field(inp, label, nid, inp, "int", extra, default=val)
        if "batch_size" in ins and not _is_link_value(ins["batch_size"]) and not any(
            f["key"].startswith("batch") for f in fields
        ):
            push_field("batch", "每批张数", nid, "batch_size", "int",
                       {"min": 1, "max": 16}, default=ins["batch_size"])
        for inp in ("width", "height"):
            val = ins.get(inp)
            if not _is_link_value(val):
                continue
            src_id = str(val[0])
            src = api.get(src_id) or {}
            scls = str(src.get("class_type") or "")
            rfields = node_catalog.resolution_fields(scls)
            if not rfields:
                continue
            sin = _inputs(src)
            for fin, ftyp in rfields.items():
                if fin not in sin or _is_link_value(sin[fin]):
                    continue
                extra: dict[str, Any] = {}
                typ = ftyp
                if ftyp == "select":
                    extra["lookup"] = [src_id, fin]
                    opts = _spec_options(object_info, scls, fin)
                    if opts:
                        extra["options"] = opts
                elif ftyp == "float":
                    extra = {"min": 0.1, "max": 16, "step": 0.1}
                elif ftyp == "int":
                    extra = {"min": 8, "max": 128, "step": 4 if fin == "multiple" else 1}
                push_field(
                    fin, {"aspect_ratio": "画幅比例", "megapixels": "百万像素", "multiple": "尺寸倍数"}.get(fin, fin),
                    src_id, fin, typ, extra, default=sin[fin],
                )
            break

    # 模型 / CLIP / VAE 加载器
    loader_keys = {
        "unet_name": "unet", "ckpt_name": "checkpoint", "weight_dtype": "dtype",
        "clip_name": "clip", "type": "clip_type", "device": "clip_device", "vae_name": "vae",
    }
    for nid, node in api.items():
        cls = str(node.get("class_type") or "")
        specs = LOADER_FIELDS.get(cls)
        if not specs:
            continue
        ins = _inputs(node)
        title = _title(node)
        tag = _stage_tag(title) or {
            "UNETLoader": "unet", "CheckpointLoaderSimple": "ckpt",
            "CLIPLoader": "clip", "VAELoader": "vae",
        }.get(cls, "model")
        for inp, typ, (label,) in specs:
            if inp not in ins or _is_link_value(ins[inp]):
                continue
            extra = {"lookup": [str(nid), inp]}
            opts = _spec_options(object_info, cls, inp)
            if opts:
                extra["options"] = opts
            base = f"{tag}_{loader_keys.get(inp, inp)}"
            push_field(base, f"{label} · {title}" if title else label, nid, inp, typ, extra,
                       default=ins[inp])

    # 跳层引导 / SLG 参数（MOSS 等模型的常规可调项）
    for nid, node in api.items():
        cls = str(node.get("class_type") or "")
        if cls not in ("SkipLayerGuidanceDiTSimple", "SkipLayerGuidanceDiT"):
            continue
        ins = _inputs(node)
        title = _title(node)
        for inp, base, label, typ, extra in (
            ("double_layers", "slg_double_layers", "SLG 双流层", "text", {}),
            ("single_layers", "slg_single_layers", "SLG 单流层", "text", {}),
            ("start_percent", "slg_start_percent", "SLG 起始百分比", "float", {"min": 0, "max": 1, "step": 0.01}),
            ("end_percent", "slg_end_percent", "SLG 结束百分比", "float", {"min": 0, "max": 1, "step": 0.01}),
        ):
            if inp in ins and not _is_link_value(ins[inp]):
                push_field(base, f"{label} · {title}" if title else label, nid, inp, typ, extra,
                           default=ins[inp])

    # 保存文件名前缀
    save_idx = 0
    for nid, node in api.items():
        cls = str(node.get("class_type") or "")
        if cls not in ("SaveImage", "SaveImageKJ", "SaveImageLM"):
            continue
        val = _inputs(node).get("filename_prefix")
        if not isinstance(val, str):
            continue
        base = "filename_prefix" if save_idx == 0 else f"filename_prefix_{save_idx + 1}"
        save_idx += 1
        push_field(base, f"文件名前缀 · {_title(node) or nid}", nid, "filename_prefix", "text",
                   {}, default=val)

    # 门开关（PrimitiveBoolean -> easy blocker.continue）
    consumers: dict[str, list[tuple[str, str]]] = {}
    for nid, node in api.items():
        for key, val in _inputs(node).items():
            if _is_link_value(val):
                consumers.setdefault(str(val[0]), []).append((nid, key))
    for nid, node in api.items():
        cls = str(node.get("class_type") or "")
        ins = _inputs(node)
        if cls == "PrimitiveBoolean" and isinstance(ins.get("value"), bool):
            if any(key == "continue" for _c, key in consumers.get(str(nid), [])):
                push_field(f"flag_{nid}", _title(node) or f"开关 {nid}", nid, "value", "bool",
                           {}, default=ins["value"])

    # 记录被隐藏的内部节点（目录登记为 hidden 且不是 LoRA 栈）
    for nid, node in api.items():
        cls = str(node.get("class_type") or "")
        if cls in SAMPLERS or cls in TEXT_ENCODERS or cls in JOIN_NODES or cls in LORA_CLASSES:
            continue
        if cls in ("PrimitiveBoolean", "PrimitiveStringMultiline", "PrimitiveString") and (nid, "value") in used_targets:
            continue
        if node_catalog.is_hidden_node(cls):
            hidden.append({
                "node": str(nid), "class_type": cls, "title": _title(node),
                "reason": "internal", "message": "内部/辅助节点，不作为可调字段显示",
            })

    # 视频工作流：加载节点与输出节点作为一等可编辑字段（而不是只读节点参数）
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
                options = _spec_options(object_info, cls, inp)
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

    # LoRA 栈字段：活跃的 LoraManager 栈各生成一个 loras 字段（被旁路的隐藏）
    for st in sorted(stacks.values(), key=lambda x: (str(x.get("stage") or ""), str(x.get("node") or ""))):
        if st.get("bypassed") or not st.get("items"):
            continue
        nid = str(st.get("node") or "")
        node = api.get(nid) or {}
        ins = _inputs(node)
        if "loras" not in ins or _is_link_value(ins["loras"]):
            continue
        key_base = "lora_stack" if not any(f.get("type") == "loras" for f in fields) else f"lora_{nid}"
        push_field(key_base, _title(node) or f"LoRA 栈 {nid}", nid, "loras", "loras",
                   {"label_suffix": ""} if False else None)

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
    prompts["hidden"] = hidden
    prompts["hidden_count"] = len(hidden)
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
