"""内置 ComfyUI 节点兼容目录。

随 Bridge Studio 发布，供工作流转换、分析、字段推断和预检识别
第三方 / 前端 / 工具节点。目录只登记类名、来源包、转换行为和字段提示，
不打包这些节点的源码。

条目字段（均可缺省）：
  package         来源节点包（给人看）
  kind            行为分类：frontend / ui / switch / utility / gate / primitive /
                  lora / text_join / resolution / output / conditioning / upscale / video
  frontend        仅存在于 ComfyUI 前端画布，不应进入 API 图
  hidden          自动字段推断时不暴露为可调字段（仍可作为显式字段目标）
  output          输出节点（转换后可达性剪枝的根）
  open_inputs     节点接受动态输入（预检不报 unexpected_input）
  dynamic_inputs  动态输入名正则（预检不报 unexpected_input）
  passthrough     分析文本/模型链时可穿透的输入名（true 表示全部输入）
  zeroed          对条件做置零（如 ConditioningZeroOut），负向提示词不生效
"""

from __future__ import annotations

import re
from typing import Any

# ---- 条目 ----

CATALOG: dict[str, dict[str, Any]] = {
    # ComfyUI 前端画布专用
    "Note": {"kind": "ui", "frontend": True, "hidden": True},
    "MarkdownNote": {"kind": "ui", "frontend": True, "hidden": True},
    "Reroute": {"kind": "frontend", "frontend": True, "hidden": True},
    "PrimitiveNode": {"kind": "frontend", "frontend": True, "hidden": True},
    "SetNode": {"kind": "frontend", "frontend": True, "hidden": True},
    "GetNode": {"kind": "frontend", "frontend": True, "hidden": True},
    # rgthree：前端分组开关（控制节点 bypass / mute，本身不进入 API 图）
    "Fast Groups Bypasser (rgthree)": {
        "package": "rgthree-comfy", "kind": "frontend_control",
        "frontend": True, "hidden": True,
    },
    "Fast Groups Muter (rgthree)": {
        "package": "rgthree-comfy", "kind": "frontend_control",
        "frontend": True, "hidden": True,
    },
    "Label (rgthree)": {"package": "rgthree-comfy", "kind": "ui", "frontend": True, "hidden": True},
    # rgthree：执行期开关 / 上下文
    "Any Switch (rgthree)": {
        "package": "rgthree-comfy", "kind": "switch", "hidden": True,
        "open_inputs": True, "dynamic_inputs": [r"^any_\d+$"],
        "passthrough": True, "switch_style": "first_nonnull",
    },
    "Context (rgthree)": {"package": "rgthree-comfy", "kind": "context", "hidden": True, "passthrough": True},
    "Context Big (rgthree)": {"package": "rgthree-comfy", "kind": "context", "hidden": True, "passthrough": True},
    "Power Lora Loader (rgthree)": {
        "package": "rgthree-comfy", "kind": "lora", "hidden": True,
        "open_inputs": True, "dynamic_inputs": [r"^lora_[A-Za-z0-9_]+$"],
        "passthrough": ["model", "clip"],
    },
    "Image Comparer (rgthree)": {"package": "rgthree-comfy", "kind": "ui", "hidden": True},
    "Seed (rgthree)": {"package": "rgthree-comfy", "kind": "primitive", "hidden": True},
    # Lora Manager
    "Lora Loader (LoraManager)": {
        "package": "ComfyUI-Lora-Manager", "kind": "lora_manager",
        "open_inputs": True, "passthrough": ["model", "clip"],
    },
    "LoRA Text Loader (LoraManager)": {
        "package": "ComfyUI-Lora-Manager", "kind": "lora_manager",
        "open_inputs": True, "passthrough": ["model", "clip"],
    },
    # Easy-Use
    "easy anythingIndexSwitch": {
        "package": "ComfyUI-Easy-Use", "kind": "switch", "hidden": True,
        "open_inputs": True, "dynamic_inputs": [r"^value\d+$"],
        "switch_index_input": "index", "switch_style": "index",
        "passthrough": [r"^value\d+$", "index"],
    },
    "easy cleanGpuUsed": {
        "package": "ComfyUI-Easy-Use", "kind": "utility", "hidden": True,
        "open_inputs": True, "passthrough": ["anything"],
    },
    "easy blocker": {
        "package": "ComfyUI-Easy-Use", "kind": "gate", "hidden": True,
        "open_inputs": True, "passthrough": ["in"],
    },
    # Impact Pack
    "ImpactInt": {
        "package": "ComfyUI-Impact-Pack", "kind": "primitive",
        "int_primitive_input": "value", "hidden": True,
    },
    "ImpactFloat": {"package": "ComfyUI-Impact-Pack", "kind": "primitive", "hidden": True},
    "ImpactBoolean": {"package": "ComfyUI-Impact-Pack", "kind": "primitive", "hidden": True},
    # KJNodes / Comfyroll / 核心字符串工具
    "JoinStringMulti": {
        "package": "ComfyUI-KJNodes", "kind": "text_join", "hidden": True,
        "open_inputs": True, "dynamic_inputs": [r"^string_\d+$"],
        "passthrough": True, "text_join_input": r"^string_\d+$",
    },
    "StringConstant": {"kind": "primitive", "text_primitive_input": "string"},
    "StringConstantMultiline": {"kind": "primitive", "text_primitive_input": "string"},
    "String": {"kind": "primitive", "text_primitive_input": "value"},
    "Text": {"kind": "primitive", "text_primitive_input": "text"},
    "Text Multiline": {"package": "ComfyUI_Comfyroll_CustomNodes", "kind": "primitive", "text_primitive_input": "text"},
    "PrimitiveString": {"kind": "primitive", "text_primitive_input": "value"},
    "PrimitiveStringMultiline": {"kind": "primitive", "text_primitive_input": "value"},
    "PrimitiveBoolean": {"kind": "primitive", "bool_primitive_input": "value"},
    "PrimitiveInt": {"kind": "primitive", "int_primitive_input": "value"},
    "PrimitiveFloat": {"kind": "primitive", "float_primitive_input": "value"},
    # 分辨率选择器（ComfyUI 0.42+ 核心）
    "ResolutionSelector": {
        "kind": "resolution",
        "resolution_fields": {"aspect_ratio": "select", "megapixels": "float", "multiple": "int"},
        "passthrough": [],
    },
    # 显存 / 内存清理与旁路辅助（保留在图里，但不暴露成参数字段）
    "VRAMCleanup": {
        "package": "Comfyui-Memory_Cleanup", "kind": "utility", "hidden": True,
        "passthrough": ["anything", "model"],
    },
    "MemMonitor": {"package": "nvfp4_fast_quant", "kind": "ui", "hidden": True},
    "SesquiLatentUpscale": {"package": "SesquiLSR", "kind": "upscale", "hidden": True,
                            "passthrough": ["samples"]},
    "LatentUpscaleBy": {"kind": "upscale", "hidden": True, "passthrough": ["samples"]},
    "LatentUpscale": {"kind": "upscale", "hidden": True, "passthrough": ["samples"]},
    # 条件后处理
    "ConditioningZeroOut": {"kind": "conditioning", "hidden": True, "zeroed": True,
                            "passthrough": ["conditioning"]},
    "ConditioningCombine": {"kind": "conditioning", "hidden": True,
                            "passthrough": ["conditioning_1", "conditioning_2"]},
    "ConditioningConcat": {"kind": "conditioning", "hidden": True,
                           "passthrough": ["conditioning_1", "conditioning_2"]},
    "ConditioningSetArea": {"kind": "conditioning", "hidden": True,
                            "passthrough": ["conditioning"]},
    "ConditioningSetTimestepRange": {"kind": "conditioning", "hidden": True,
                                     "passthrough": ["conditioning"]},
    "ConditioningSetProperties": {"kind": "conditioning", "hidden": True,
                                  "passthrough": ["conditioning"]},
    # 输出 / 预览
    "PreviewImage": {"kind": "ui", "output": True, "hidden": True},
    "PreviewAny": {"kind": "ui", "output": True, "hidden": True},
    "PreviewAudio": {"kind": "ui", "output": True, "hidden": True},
    "SaveImage": {"kind": "output", "output": True},
    "SaveImageKJ": {"package": "ComfyUI-KJNodes", "kind": "output", "output": True},
    "SaveImageLM": {"package": "ComfyUI-Lora-Manager", "kind": "output", "output": True},
    "SaveVideo": {"kind": "output", "output": True},
    "VHS_VideoCombine": {"package": "ComfyUI-VideoHelperSuite", "kind": "output", "output": True},
    "SaveAnimatedWEBP": {"kind": "output", "output": True},
    "SaveAnimatedPNG": {"kind": "output", "output": True},
    "SaveAudio": {"kind": "output", "output": True},
    "SaveWEBM": {"kind": "output", "output": True},
    "ImageMetaInspector": {"kind": "ui", "hidden": True},
    "MOSS_Layout_Editor": {"package": "ComfyUI-NewBie-LLM-Formatter", "kind": "ui", "hidden": True},
}

_CACHE: dict[str, dict[str, Any]] = {}


def entry(class_type: str) -> dict[str, Any]:
    cls = str(class_type or "")
    return CATALOG.get(cls) or {}


def _prefix_entry(class_type: str) -> dict[str, Any]:
    cls = str(class_type or "")
    if cls.startswith(("Label", "Fast Groups Bypasser", "Fast Groups Muter")):
        return {"kind": "frontend_control", "frontend": True, "hidden": True}
    if cls.startswith("Context"):
        return {"kind": "context", "hidden": True, "passthrough": True}
    return {}


def meta(class_type: str) -> dict[str, Any]:
    cls = str(class_type or "")
    hit = _CACHE.get(cls)
    if hit is None:
        base = dict(entry(cls))
        if not base:
            base = _prefix_entry(cls)
        if len(_CACHE) >= 512:
            _CACHE.clear()
        _CACHE[cls] = base
        return base
    return hit


def is_frontend_only(class_type: str) -> bool:
    m = meta(class_type)
    return bool(m.get("frontend"))


def is_hidden_node(class_type: str) -> bool:
    """自动字段推断时是否跳过（隐藏节点仍可被手工字段指向）。"""
    m = meta(class_type)
    return bool(m.get("hidden"))


def is_output_node(class_type: str) -> bool:
    return bool(meta(class_type).get("output"))


def is_switch_node(class_type: str) -> bool:
    return meta(class_type).get("kind") == "switch"


def is_zeroing_node(class_type: str) -> bool:
    return bool(meta(class_type).get("zeroed"))


def is_utility_node(class_type: str) -> bool:
    return meta(class_type).get("kind") in ("utility", "gate")


def is_conditioning_passthrough(class_type: str) -> bool:
    return meta(class_type).get("kind") == "conditioning"


def text_primitive_input(class_type: str) -> str | None:
    return meta(class_type).get("text_primitive_input")


def int_primitive_input(class_type: str) -> str | None:
    return meta(class_type).get("int_primitive_input")


def bool_primitive_input(class_type: str) -> str | None:
    return meta(class_type).get("bool_primitive_input")


def resolution_fields(class_type: str) -> dict[str, str]:
    raw = meta(class_type).get("resolution_fields")
    return dict(raw) if isinstance(raw, dict) else {}


def text_join_input_pattern(class_type: str) -> str | None:
    return meta(class_type).get("text_join_input")


def passthrough_inputs(class_type: str) -> list[str] | bool:
    """返回可穿透输入：True=全部输入；list=输入名或正则；空=不穿透。"""
    raw = meta(class_type).get("passthrough")
    if raw is True:
        return True
    if isinstance(raw, (list, tuple)):
        return [str(x) for x in raw]
    return []


def match_passthrough(class_type: str, input_name: str) -> bool:
    raw = passthrough_inputs(class_type)
    if raw is True:
        return True
    name = str(input_name or "")
    for pat in raw:
        try:
            if re.fullmatch(pat, name) or pat == name:
                return True
        except re.error:
            if pat == name:
                return True
    return False


def accepts_dynamic_input(class_type: str, input_name: str) -> bool:
    """预检用：输入不在 object_info 声明里时，是否应视为合法的动态输入。"""
    m = meta(class_type)
    if not m:
        return False
    name = str(input_name or "")
    patterns = m.get("dynamic_inputs") or []
    if patterns:
        for pat in patterns:
            try:
                if re.fullmatch(str(pat), name):
                    return True
            except re.error:
                continue
        # 有显式动态命名规则时不再放开任意输入，避免拼错的键被静默放过。
        return False
    return bool(m.get("open_inputs"))


def catalog() -> dict[str, dict[str, Any]]:
    """返回目录快照（只读副本）。"""
    return {k: dict(v) for k, v in CATALOG.items()}
