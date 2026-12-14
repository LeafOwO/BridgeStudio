"""Civitai Hub generation input mapping.

This module deliberately accepts semantic fields only.  It never accepts a
ComfyUI graph, a filesystem path, or an arbitrary workflow field name.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Any

from agentbridge.output import CliError


# This is the public request vocabulary.  Workflow field names are never
# accepted as an alternative vocabulary.
ALLOWED_OPTION_KEYS = frozenset({
    "prompt", "positive", "negative", "seed_text", "width", "height",
    "steps", "cfg", "denoise", "sampler", "sampler_name", "scheduler",
    "loras", "lora_stack", "mode",
})

_FORBIDDEN_META_KEYS = frozenset({
    "graph", "workflow_graph", "path", "file", "api_file", "image_path",
})
_INT_RE = re.compile(r"^-?\d+$")
_MAX_SEED = 2**64 - 1
_LORA_TAG = re.compile(r"<\s*lora\s*:[^<>\r\n]+>", re.IGNORECASE)


@dataclass(frozen=True)
class WorkflowMapping:
    prompt: str
    negative: str | None = None
    seed: str | None = None
    width: str | None = None
    height: str | None = None
    steps: str | None = None
    cfg: str | None = None
    denoise: str | None = None
    sampler: str | None = None
    scheduler: str | None = None
    loras: str | None = None


class MappingFailure(CliError):
    """A stable, user-facing mapping rejection."""


def _fail(message: str, code: str = "bad_param", data: Any = None) -> None:
    raise MappingFailure(code, message, data=data)


def _text(value: Any, label: str, *, required: bool = False) -> str:
    if value is None:
        if required:
            _fail(f"缺少{label}")
        return ""
    if not isinstance(value, str):
        _fail(f"{label}必须是字符串")
    value = value.strip()
    if required and not value:
        _fail(f"缺少{label}")
    if re.search(r'(?i)(?:^|\s)(?:[a-z]:[\/]|file:|https?://|/|\.\.[\/])|\\|\x00|<\s*lora\s*:', value):
        _fail(f"{label}不接受路径、URL 或内嵌 LoRA", "path_denied")
    if len(value) > 200_000:
        _fail(f"{label}过长")
    return value


def _number(value: Any, label: str, *, integer: bool = False) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        _fail(f"{label}类型不合法")
    if isinstance(value, str) and not value.strip():
        _fail(f"{label}不能为空")
    try:
        result = int(value) if integer else float(value)
    except (TypeError, ValueError, OverflowError):
        _fail(f"{label}类型不合法")
    if integer and (isinstance(value, float) and not value.is_integer() or not 0 < result <= 2**31-1):
        _fail(f"{label}需要正整数")
    if not math.isfinite(float(result)):
        _fail(f"{label}必须是有限数字")
    return result


def _seed(value: Any) -> int:
    if isinstance(value, bool):
        _fail("seed_text 必须是十进制整数")
    text = str(value).strip()
    if len(text) > 20 or not text.isascii() or not _INT_RE.fullmatch(text):
        _fail("seed_text 必须是十进制整数")
    result = int(text)
    if result < -1 or result > _MAX_SEED:
        _fail("seed_text 超出允许范围")
    return result


def _field_candidates(spec: dict, aliases: tuple[str, ...], *, exclude: set[str] | None = None) -> list[dict]:
    exclude = exclude or set()
    result = []
    for field in spec.get("fields") or []:
        if not isinstance(field, dict) or not field.get("key"):
            continue
        key = str(field["key"])
        if key in exclude:
            continue
        key_l = key.casefold()
        input_l = str(field.get("input") or "").casefold()
        if key_l in aliases or input_l in aliases or ("seed" in aliases and field.get("type") == "seed"):
            result.append(field)
    return result


def _pick(fields: list[dict], label: str, *, required: bool = False) -> str | None:
    keys = [str(row["key"]) for row in fields]
    if len(keys) > 1:
        _fail(f"{label}映射有歧义：{', '.join(keys)}")
    if not keys:
        if required:
            _fail(f"工作流缺少{label}映射")
        return None
    return keys[0]


def resolve_mapping(spec: dict, *, values: dict | None = None) -> WorkflowMapping:
    """Resolve semantic slots from a registered workflow description."""
    if not isinstance(spec, dict):
        _fail("工作流描述无效", "workflow_invalid")
    fields = {str(f.get("key")): f for f in spec.get("fields") or []
              if isinstance(f, dict) and f.get("key")}
    prompt = str(spec.get("prompt_slot") or "")
    if not prompt or prompt not in fields:
        _fail("工作流缺少正向提示词映射", "mapping_missing")
    supplied = values or {}
    if supplied.get("mode") == "prompt":
        return WorkflowMapping(prompt)

    negative = str(spec.get("negative_slot") or "") or _pick(
        _field_candidates(spec, ("negative", "negative_prompt", "negativeprompt"),
                          exclude={prompt}),
        "负向提示词",
        required=bool(supplied.get("negative")),
    )
    seed = _pick(_field_candidates(spec, ("seed", "seed_text", "noise", "noise_seed")), "seed")
    width = _pick(_field_candidates(spec, ("width", "image_width")), "宽度")
    height = _pick(_field_candidates(spec, ("height", "image_height")), "高度")
    steps = _pick(_field_candidates(spec, ("steps", "step_count")), "steps")
    cfg = _pick(_field_candidates(spec, ("cfg", "cfg_scale", "guidance")), "CFG")
    denoise = _pick(_field_candidates(spec, ("denoise", "denoise_strength")), "denoise")
    sampler = _pick(_field_candidates(spec, ("sampler_name", "sampler")), "采样器")
    scheduler = _pick(_field_candidates(spec, ("scheduler",)), "scheduler")

    lora_fields = [f for f in fields.values()
                   if str(f.get("type") or "").casefold() == "loras"
                   or str(f.get("input") or "").casefold() in ("loras", "lora_stack")]
    lora_keys = list(dict.fromkeys(str(f["key"]) for f in lora_fields))
    if len(lora_keys) > 1 and ("loras" in supplied or "lora_stack" in supplied):
        _fail(f"LoRA 映射有歧义：{', '.join(lora_keys)}")
    loras = lora_keys[0] if lora_keys else None

    return WorkflowMapping(prompt, negative, seed, width, height, steps, cfg,
                           denoise, sampler, scheduler, loras)


def _nested(meta: dict, *names: str) -> Any:
    for name in names:
        if name in meta and meta[name] not in (None, ""):
            return meta[name]
    for parent in (meta.get("parameters"), meta.get("sampler")):
        if isinstance(parent, dict):
            for name in names:
                if name in parent and parent[name] not in (None, ""):
                    return parent[name]
    return None


def _clean_prompt(value: Any, label: str) -> str:
    # Only structured, independently checked LoRA entries can reach the stack.
    if isinstance(value, str) and _LORA_TAG.search(value):
        value = _LORA_TAG.sub("", value).strip().strip(" ,，")
    return _text(value, label)


def _group_loras(groups: Any) -> list[dict]:
    if not isinstance(groups, list):
        _fail("图片 LoRA 分组无效", "ticket_invalid")
    rows = []
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("loras"), list):
            _fail("图片 LoRA 分组无效", "ticket_invalid")
        for item in group["loras"]:
            if not isinstance(item, dict) or "model_weight" not in item:
                _fail("图片 LoRA 权重无效", "ticket_invalid")
            rows.append(dict(name=item.get("name"), strength=item["model_weight"],
                             clipStrength=item.get("clip_weight", item["model_weight"]),
                             active=item.get("active", True)))
    return rows


def normalize_ticket_metadata(metadata: Any, *, mode: str = "full") -> dict:
    """Project ticket metadata into the small semantic vocabulary."""
    if not isinstance(metadata, dict):
        _fail("image ticket 元数据无效", "ticket_invalid")
    if _FORBIDDEN_META_KEYS.intersection(metadata):
        _fail("image ticket 元数据含有被禁止的图或路径字段", "path_denied")
    source = metadata.get("fields", metadata.get("metadata", metadata))
    if not isinstance(source, dict):
        _fail("图片字段无效", "ticket_invalid")
    if _FORBIDDEN_META_KEYS.intersection(source):
        _fail("image ticket 元数据含有被禁止的图或路径字段", "path_denied")

    out: dict[str, Any] = {}
    positive = _nested(source, "positive", "prompt")
    if positive is not None:
        out["prompt"] = _clean_prompt(positive, "正向提示词")
    if mode == "prompt":
        return out
    negative = _nested(source, "negative", "negative_prompt")
    if negative is not None:
        out["negative"] = _clean_prompt(negative, "负向提示词")
    seed = _nested(source, "seed_text")
    if seed is None:
        seed = _nested(source, "seed", "noise_seed")
    if seed is not None:
        out["seed_text"] = str(seed)

    size = source.get("size")
    width = _nested(source, "width")
    height = _nested(source, "height")
    if isinstance(size, list) and size:
        if len(size) != 2:
            _fail("图片尺寸无效", "ticket_invalid")
        width, height = size
    elif isinstance(size, dict):
        width = width if width is not None else size.get("width")
        height = height if height is not None else size.get("height")
    if width is not None:
        out["width"] = width
    if height is not None:
        out["height"] = height

    for key in ("steps", "cfg", "denoise", "scheduler"):
        value = _nested(source, key)
        if value is not None:
            out[key] = value
    sampler = source.get("sampler")
    if isinstance(sampler, dict):
        sampler = _nested(sampler, "sampler_name", "sampler")
    sampler = sampler or _nested(source, "sampler_name")
    if sampler:
        out["sampler"] = sampler
    loras = _nested(source, "loras", "lora_stack")
    if loras is not None:
        out["loras"] = loras
    elif "groups" in source:
        stack = _group_loras(source["groups"])
        if stack:
            out["loras"] = stack
    return out


def normalize_options(options: Any) -> dict:
    if options is None:
        return {}
    if not isinstance(options, dict):
        _fail("options 必须是对象")
    if options.get("mode", "full") not in ("full", "prompt"):
        _fail("mode 必须是 prompt 或 full")
    unknown = sorted(set(options) - ALLOWED_OPTION_KEYS)
    if unknown:
        _fail(f"不支持的生成参数：{', '.join(unknown)}")
    out: dict[str, Any] = {}
    aliases = (("prompt", "positive"), ("sampler", "sampler_name"), ("loras", "lora_stack"))
    for canonical, alias in aliases:
        present = [key for key in (canonical, alias) if key in options]
        if len(present) > 1 and options[present[0]] != options[present[1]]:
            _fail(f"{canonical} 参数重复且值不同")
        if present:
            out[canonical] = options[present[0]]
    for key in ALLOWED_OPTION_KEYS - {x for pair in aliases for x in pair}:
        if key in options:
            out[key] = options[key]
    if out.get("mode") == "prompt" and set(out) - {"mode", "prompt"}:
        _fail("仅正向模式不接受其他参数")
    return out


def _loras(value: Any) -> list[dict]:
    if not isinstance(value, list) or len(value) > 128:
        _fail("LoRA 必须是最多 128 项的数组")
    result = []
    allowed = {"name", "strength", "clipStrength", "active"}
    for item in value:
        if not isinstance(item, dict) or set(item) - allowed or not item.get("name"):
            _fail("LoRA 条目字段不合法")
        if not isinstance(item["name"], str) or any(ch in item["name"] for ch in "/\\:\x00") or item["name"] in (".", ".."):
            _fail("LoRA 只接受模型名，不接受路径", "path_denied")
        strength = _number(item.get("strength", 1.0), "LoRA model 权重")
        clip = _number(item.get("clipStrength", strength), "LoRA CLIP 权重")
        if not -10 <= float(strength) <= 10 or not -10 <= float(clip) <= 10:
            _fail("LoRA 权重超出范围")
        active = item.get("active", True)
        if type(active) is not bool:
            _fail("LoRA active 必须是布尔值")
        result.append({"name": _text(item["name"], "LoRA 名称", required=True),
                       "strength": float(strength), "clipStrength": float(clip),
                       "active": active})
    return result


def map_ticket_to_params(metadata: Any, spec: dict, options: dict | None = None, *,
                         warnings: list[str] | None = None) -> tuple[dict, WorkflowMapping]:
    """Build registry field values from ticket metadata and whitelisted options."""
    overrides = normalize_options(options)
    mode = overrides.get("mode", "full")
    values = normalize_ticket_metadata(metadata, mode=mode)
    for name in ("prompt", "negative"):
        if name in overrides:
            overrides[name] = _clean_prompt(overrides[name], name)
    values.update(overrides)
    if warnings is not None:
        if mode == "prompt":
            warnings.append("只使用正向正文，其他参数和 LoRA 沿用工作流。")
        elif values.get("loras"):
            warnings.append("仅使用结构化 LoRA，确认时核对上游完整名称；缺失或歧义将阻断提交。")
        else:
            warnings.append("未提供可用的结构化 LoRA，正文标记不会触发加载。")
    mapping = resolve_mapping(spec, values=values)
    fields = {f['key']: f for f in spec['fields']}
    used = set()
    types = {'prompt': ('text', 'textarea', 'string'), 'negative': ('text', 'textarea', 'string'),
             'seed': ('seed', 'int'), 'width': ('int',), 'height': ('int',), 'steps': ('int',),
             'cfg': ('float', 'int'), 'denoise': ('float',), 'sampler': ('select', 'text', 'string'),
             'scheduler': ('select', 'text', 'string'), 'loras': ('loras',)}
    if len(fields) != len(spec['fields']):
        _fail('工作流字段重复')
    for role, key in vars(mapping).items():
        if not key or ('seed_text' if role == 'seed' else role) not in values:
            continue
        f = fields.get(key, {})
        target = (str(f.get('node') or ''), f.get('input'))
        if not all(target) or target in used or f.get('type', 'text') not in types[role]:
            _fail('工作流映射缺失、重复或类型错误', 'mapping_missing')
        used.add(target)
    params: dict[str, Any] = {}

    params[mapping.prompt] = _text(values.get("prompt"), "正向提示词", required=True)
    if values.get("negative") not in (None, "") or ("negative" in values and mapping.negative):
        if not mapping.negative:
            _fail("工作流缺少负向提示词映射", "mapping_missing")
        params[mapping.negative] = _text(values["negative"], "负向提示词")

    scalar_map = (
        ("seed_text", mapping.seed, True), ("width", mapping.width, True),
        ("height", mapping.height, True), ("steps", mapping.steps, True),
        ("cfg", mapping.cfg, False), ("denoise", mapping.denoise, False),
        ("sampler", mapping.sampler, False), ("scheduler", mapping.scheduler, False),
    )
    for name, field, integer in scalar_map:
        if values.get(name) in (None, ""):
            continue
        if not field:
            _fail(f"工作流缺少{name}映射", "mapping_missing")
        if name == "seed_text":
            params[field] = _seed(values[name])
        elif name in ("width", "height", "steps"):
            params[field] = int(_number(values[name], name, integer=True))
        elif name in ("cfg", "denoise"):
            params[field] = float(_number(values[name], name))
        else:
            params[field] = _text(values[name], name, required=True)
            if any(ch in params[field] for ch in '/\\:'):
                _fail('采样选项不接受路径')

    if "loras" in values:
        if not mapping.loras:
            _fail("工作流缺少 LoRA 映射", "mapping_missing")
        params[mapping.loras] = _loras(values["loras"])
    return params, mapping


__all__ = [
    "ALLOWED_OPTION_KEYS", "MappingFailure", "WorkflowMapping",
    "map_ticket_to_params", "normalize_options", "normalize_ticket_metadata",
    "resolve_mapping",
]
