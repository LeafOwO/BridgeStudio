"""从节点图推断可编辑字段。"""
from __future__ import annotations

from collections import deque
import re

from .. import node_catalog


SAMPLERS = ("KSampler", "KSamplerAdvanced")
TEXT_ENCODERS = ("CLIPTextEncode", "CLIPTextEncodeSDXL", "BNK_CLIPTextEncodeAdvanced")
LATENTS = ("EmptyLatentImage", "EmptySD3LatentImage", "EmptyFlux2LatentImage")
LORA_LOADERS = ("Lora Loader (LoraManager)", "LoraLoader", "LoraLoaderModelOnly")
UNET_LOADERS = ("UNETLoader", "CheckpointLoaderSimple")
VIDEO_LOADERS = (
    "LoadVideo", "VHS_LoadVideo", "VHS_LoadVideoPath",
    "VHS_LoadVideoFFmpeg", "VHS_LoadVideoFFmpegPath", "VHS_LoadImages",
)
VIDEO_OUTPUTS = ("VHS_VideoCombine", "SaveVideo", "SaveAnimatedWEBP", "SaveAnimatedPNG")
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


def _linked_inputs(node: dict) -> set[str]:
    return {k for k, v in (node.get("inputs") or {}).items() if isinstance(v, list) and len(v) == 2}


def _resolve_text_encoder(graph: dict, ref, max_depth: int = 24) -> str | None:
    """从 sampler 的 positive/negative 链接出发，有界向上游找文本编码器。

    允许穿过 ConditioningCombine/Concat/Reroute 等条件或中继节点；多个候选
    按「距离更近、节点有文本输入、标准 CLIPTextEncode 优先」选择。
    """
    if not isinstance(ref, list) or not ref:
        return None
    root = str(ref[0])
    if root not in graph:
        return None
    visited: set[str] = set()
    queue: deque[tuple[str, int]] = deque([(root, 1)])
    candidates: list[tuple[int, int, int, int, str]] = []
    order = 0
    while queue:
        nid, depth = queue.popleft()
        if depth > max_depth or nid in visited:
            continue
        visited.add(nid)
        node = graph.get(nid)
        if not isinstance(node, dict):
            continue
        cls = node.get("class_type")
        if cls in TEXT_ENCODERS:
            inputs = node.get("inputs") or {}
            raw_text = inputs.get("text") if isinstance(inputs, dict) else None
            has_text = isinstance(raw_text, str) or (
                raw_text is not None
                and not (isinstance(raw_text, list) and len(raw_text) >= 2)
            )
            candidates.append((
                depth,
                0 if has_text else 1,
                0 if cls == "CLIPTextEncode" else 1,
                order,
                nid,
            ))
            order += 1
            continue
        if depth >= max_depth:
            continue
        inputs = node.get("inputs") or {}
        if not isinstance(inputs, dict):
            continue
        for value in inputs.values():
            if isinstance(value, list) and len(value) >= 2:
                next_id = str(value[0])
                if next_id in graph and next_id not in visited:
                    queue.append((next_id, depth + 1))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[:4])
    return candidates[0][4]


def prompt_sources(graph: dict, notes: list[str]):
    """Trace conditioning and string inputs separately. Keep all writable endpoints."""
    queue = deque()
    for node in graph.values():
        ins = node.get("inputs") or {}
        cls = str(node.get("class_type") or "").lower()
        if not ("sampler" in cls or "guider" in cls or "positive" in ins and "negative" in ins):
            continue
        for key in ("positive", "negative", "conditioning"):
            if key in ins and (key != "conditioning" or "positive" not in ins):
                queue.append(("negative" if key == "negative" else "positive", ins[key], False, 0))
    seen = set()
    found = {"positive": {}, "negative": {}}
    zeroed = False
    while queue:
        side, ref, string_path, depth = queue.popleft()
        if depth > 40 or not isinstance(ref, list) or len(ref) != 2:
            continue
        nid = str(ref[0])
        mark = (nid, side, string_path)
        if mark in seen or nid not in graph:
            continue
        seen.add(mark)
        node = graph[nid]
        cls = str(node.get("class_type") or "")
        ins = node.get("inputs") or {}
        if node_catalog.is_zeroing_node(cls):
            zeroed = True
            continue
        encoder = cls in TEXT_ENCODERS or "textencode" in cls.lower() or "cliptext" in cls.lower()
        for key, value in ins.items():
            name = key.lower()
            if encoder or string_path:
                literal = (re.fullmatch(r"(?:text|prompt|string|str)(?:[_. ]?(?:\d+|[a-z]|prompt|positive|negative))?", name)
                           or name in ("t5xxl", "clip_l", "clip_g", "text_g", "text_l", "positive", "negative",
                                       "positive_prompt", "negative_prompt", "prompt_text", "text_input", "multiline_text")
                           or (string_path and name in ("value", "input", "any", "anything", "wildcard_text", "populated_text")))
                if not literal or (name in ("positive", "negative", "positive_prompt", "negative_prompt")
                                   and not name.startswith(side)):
                    continue
                if isinstance(value, list):
                    queue.append((side, value, True, depth + 1))
                elif isinstance(value, str):
                    meta = node.get("_meta") or {}
                    title = str(meta.get("title") or "")[:90].strip() if isinstance(meta, dict) else ""
                    if title == cls:
                        title = ""
                    found[side][nid, key] = title
            elif isinstance(value, list) and (name.startswith(("condition", "cond_", side))
                    or name in ("input", "anything", "any", "cond", "c", "data", "value", "in", "guidance")
                    or re.fullmatch(r"(?:input|in|c|cond)_?\d+", name)):
                queue.append((side, value, False, depth + 1))
    if zeroed:
        notes.append("条件置零分支不提供文本输入")
    if found["positive"] or found["negative"]:
        notes.append("已沿上游条件与文本节点定位可编辑提示词")
    return found


def prompt_priority(title: str) -> int:
    name = title.lower()
    if any(t in name for t in ("质量", "品质", "前缀", "后缀", "quality", "prefix", "suffix", "风格", "style")):
        return 2
    if any(t in name for t in ("提示词", "正文", "prompt", "main", "主体", "画面描述")):
        return 0
    return 1

def auto_fields(graph: dict, lora_loader: str | None = None) -> dict:
    """从 graph 推断可调参数（采样器 / 提示词 / 尺寸 / LoRA / 模型）。"""
    fields: list[dict] = []
    notes: list[str] = []

    def add(key, label, nid, inp, typ, **extra):
        f = {"key": key, "label": label, "node": str(nid), "input": inp, "type": typ}
        f.update(extra)
        fields.append(f)

    sampler = next(((nid, n) for nid, n in graph.items() if n.get("class_type") in SAMPLERS), None)
    if sampler:
        nid, node = sampler
        ins = node.get("inputs") or {}
        for key, label, typ, extra in (
            ("steps", "步数", "int", {"min": 1, "max": 100}),
            ("cfg", "CFG", "float", {"min": 0.5, "max": 20, "step": 0.1}),
            ("seed", "随机种子", "seed", {}),
            ("sampler", "采样器", "select", {"lookup": [str(nid), "sampler_name"]}),
            ("scheduler", "调度器", "select", {"lookup": [str(nid), "scheduler"]}),
        ):
            inp = "seed" if key == "seed" else ("sampler_name" if key == "sampler" else ("scheduler" if key == "scheduler" else key))
            if inp in ins and inp not in _linked_inputs(node):
                add(key, label, nid, inp, typ, **extra)

    sources = prompt_sources(graph, notes)
    used = set()
    for side, label in (("positive", "正向提示词"), ("negative", "反向提示词")):
        ranked = sorted(sources[side].items(), key=lambda item: prompt_priority(item[1]))
        index = 0
        for (source_id, name), title in ranked:
            if (source_id, name) in used:
                continue
            used.add((source_id, name))
            index += 1
            key = side if index == 1 else f"{side}_{index}"
            caption = title or (label if index == 1 else f"{label} {index}")
            if (source_id, name) in sources["positive"] and (source_id, name) in sources["negative"]:
                caption += "（正反向共用）"
            add(key, caption, source_id, name, "textarea", section="提示词")
    if not sources["positive"]:
        notes.append("未找到连接到采样器的正向文本源，可在字段映射中指定 prompt_slot")

    latent = next(((nid, n) for nid, n in graph.items() if n.get("class_type") in LATENTS), None)
    if latent:
        nid, node = latent
        ins = node.get("inputs") or {}
        linked = _linked_inputs(node)
        size_handled = False
        for inp in ("width", "height"):
            val = ins.get(inp)
            if not (isinstance(val, list) and len(val) >= 2):
                continue
            src = graph.get(str(val[0])) or {}
            rfields = node_catalog.resolution_fields(str(src.get("class_type") or ""))
            if not rfields:
                continue
            sin = src.get("inputs") or {}
            slinked = _linked_inputs(src)
            src_id = str(val[0])
            for fin, ftyp in rfields.items():
                if fin not in sin or fin in slinked:
                    continue
                extra = {}
                if ftyp == "select":
                    extra = {"lookup": [src_id, fin]}
                elif ftyp == "float":
                    extra = {"min": 0.1, "max": 16, "step": 0.1}
                elif ftyp == "int":
                    extra = {"min": 8, "max": 128, "step": 4 if fin == "multiple" else 1}
                add(fin, {"aspect_ratio": "画幅比例", "megapixels": "百万像素", "multiple": "尺寸倍数"}.get(fin, fin),
                    src_id, fin, ftyp, default=sin[fin], **extra)
            size_handled = True
            break
        if not size_handled:
            for key, label in (("width", "宽"), ("height", "高")):
                inp = key
                if inp in ins and inp not in linked:
                    add(key, label, nid, inp, "int", min=64, max=2048, step=16)
        if "batch_size" in ins and "batch_size" not in linked:
            add("batch", "每批张数", nid, "batch_size", "int", min=1, max=16, step=1)

    candidates = [(nid, node) for nid, node in graph.items()
                  if node.get("class_type") in LORA_LOADERS or
                  (lora_loader and node.get("class_type") == lora_loader)]
    candidates.sort(key=lambda row: row[1].get("class_type") != lora_loader)
    stacks = 0
    for nid, node in candidates:
        inputs = node.get("inputs") or {}
        slot = next((key for key in ("loras", "lora_name") if key in inputs), None)
        if not slot:
            continue
        stacks += 1
        key = "lora_stack" if stacks == 1 else f"lora_stack_{stacks}"
        label = "LoRA 栈" if len(candidates) == 1 else f"LoRA 栈 · #{nid}"
        add(key, label, nid, slot, "loras")

    unet = next(((nid, n) for nid, n in graph.items() if n.get("class_type") in UNET_LOADERS), None)
    if unet:
        nid, node = unet
        cls = node.get("class_type")
        inp = "unet_name" if cls == "UNETLoader" else "ckpt_name"
        if inp in (node.get("inputs") or {}):
            add("unet", "主模型", nid, inp, "select", lookup=[str(nid), inp])

    def add_video(key, label, nid, inp, typ, **extra):
        unique = key
        n = 2
        while any(f["key"] == unique for f in fields):
            unique = f"{key}_{n}"
            n += 1
        data = {"key": unique, "label": label, "node": str(nid), "input": inp, "type": typ}
        data.update(extra)
        fields.append(data)

    for vid, node in (graph or {}).items():
        cls = node.get("class_type")
        ins = node.get("inputs") or {}
        linked = _linked_inputs(node)
        specs = VIDEO_LOADER_FIELDS if cls in VIDEO_LOADERS else (
            VIDEO_OUTPUT_FIELDS if cls in VIDEO_OUTPUTS else ())
        for inp, label, typ, extra in specs:
            if inp not in ins or inp in linked:
                continue
            add_video(inp, label, vid, inp, typ, default=ins.get(inp), **extra)

    slot = "positive" if sources["positive"] else None
    defaults = {}
    return {"prompt_slot": slot, "fields": fields, "defaults": defaults, "notes": notes}
