"""从节点图推断可编辑字段。"""
from __future__ import annotations

from collections import deque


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


def auto_fields(graph: dict, lora_loader: str | None = None) -> dict:
    """从 graph 推断可调参数（采样器 / 提示词 / 尺寸 / LoRA / 模型）。"""
    fields: list[dict] = []
    notes: list[str] = []

    def add(key, label, nid, inp, typ, **extra):
        f = {"key": key, "label": label, "node": str(nid), "input": inp, "type": typ}
        f.update(extra)
        fields.append(f)

    sampler = next(((nid, n) for nid, n in graph.items() if n.get("class_type") in SAMPLERS), None)
    positive_id = negative_id = None
    positive_chained = negative_chained = False
    if sampler:
        nid, node = sampler
        ins = node.get("inputs") or {}
        for slot, target in (("positive", "pos"), ("negative", "neg")):
            ref = ins.get(slot)
            enc_id = _resolve_text_encoder(graph, ref)
            if enc_id:
                direct = isinstance(ref, list) and bool(ref) and str(ref[0]) == enc_id
                if target == "pos":
                    positive_id = enc_id
                    positive_chained = not direct
                else:
                    negative_id = enc_id
                    negative_chained = not direct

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

    if positive_id:
        add("positive", "正向提示词", positive_id, "text", "textarea")
        if positive_chained:
            notes.append(f"正向提示词经上游条件/中继节点定位到编码器 {positive_id}")
    else:
        notes.append("没找到接在 sampler.positive（含上游条件/中继节点）上的 CLIPTextEncode，需要手工指定 prompt_slot")
    if negative_id:
        add("negative", "反向提示词", negative_id, "text", "textarea")
        if negative_chained:
            notes.append(f"反向提示词经上游条件/中继节点定位到编码器 {negative_id}")

    latent = next(((nid, n) for nid, n in graph.items() if n.get("class_type") in LATENTS), None)
    if latent:
        nid, node = latent
        ins = node.get("inputs") or {}
        linked = _linked_inputs(node)
        for key, label in (("width", "宽"), ("height", "高")):
            inp = key
            if inp in ins and inp not in linked:
                add(key, label, nid, inp, "int", min=64, max=2048, step=16)
        if "batch_size" in ins and "batch_size" not in linked:
            add("batch", "每批张数", nid, "batch_size", "int", min=1, max=16, step=1)

    lora = None
    if lora_loader:
        lora = next(((nid, n) for nid, n in graph.items() if n.get("class_type") == lora_loader), None)
    if lora is None:
        lora = next(((nid, n) for nid, n in graph.items() if n.get("class_type") in LORA_LOADERS), None)
    if lora:
        nid, node = lora
        if "loras" in (node.get("inputs") or {}):
            add("lora_stack", "LoRA 栈", nid, "loras", "loras")
        elif "lora_name" in (node.get("inputs") or {}):
            add("lora_stack", "LoRA 栈", nid, "lora_name", "loras")
            notes.append("这个工作流用的是原生 LoraLoader（单 LoRA 输入），栈会自动改走 chain 重建")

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

    slot = "positive" if positive_id else None
    defaults = {}
    return {"prompt_slot": slot, "fields": fields, "defaults": defaults, "notes": notes}
