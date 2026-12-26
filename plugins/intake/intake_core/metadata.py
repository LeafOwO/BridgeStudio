"""图片元数据解析：ComfyUI PNG / A1111 / NovelAI V4–V5 / 未知源。

只用标准库（stealth_pnginfo/comp 需要可选的 Pillow）；对外四个函数永不抛异常，
失败以 ok=False + warnings 表达。
"""

from __future__ import annotations

import io
import json
import math
import re
import struct
import zlib
from pathlib import Path

try:  # 宿主框架内复用共享底座；standalone.py 独立运行时退回本地实现
    from agentbridge import media_meta as _shared_meta
except ImportError:  # pragma: no cover - 独立模式
    _shared_meta = None

MAX_DEPTH = 64
MAX_WARNINGS = 50

_PNG_SIG = b"\x89PNG\r\n\x1a\n"

# 底模节点：类名（小写比较）→ 取名字的输入键
_MODEL_LOADERS = (
    ("unetloader", "unet_name"),
    ("unetloadergguf", "unet_name"),
    ("unetloaderggufadvanced", "unet_name"),
    ("checkpointloadersimple", "ckpt_name"),
    ("checkpointloader", "ckpt_name"),
)

_LORA_TAG_RE = re.compile(r"<lora:([^:<>]+):([-+]?[0-9]*\.?[0-9]+)(?::([-+]?[0-9]*\.?[0-9]+))?>", re.I)
_STRING_KEY_RE = re.compile(r"string_(\d+)")
# rgthree Power Lora Loader：inputs 里每个槽是 `lora_<N>` dict，其余键（表头 widget、
# 加号按钮、model/clip 连线）不是 dict 或名字不匹配，遍历时跳过。
_POWER_LORA_KEY_RE = re.compile(r"lora_(\d+)", re.I)


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #

def _empty() -> dict:
    return {
        "ok": False,
        "source": "none",
        "positive": "",
        "negative": "",
        "model": {"unet": "", "clip": "", "vae": ""},
        "groups": [],
        "sampler": {"steps": None, "cfg": None, "sampler": "", "scheduler": "", "seed": None},
        "size": [0, 0],
        "warnings": [],
    }


def _warn(res: dict, code: str) -> None:
    warnings = res.setdefault("warnings", [])
    if code not in warnings and len(warnings) < MAX_WARNINGS:
        warnings.append(code)


def _as_float(value, default=None):
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def _as_int(value, default=None):
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip()
    if not text:
        return default
    try:
        return int(text)
    except ValueError:
        try:
            return int(float(text))
        except (TypeError, ValueError):
            return default


def _load_json(text):
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        return json.loads(text.lstrip("\ufeff"))
    except (ValueError, TypeError):
        return None


def _link(value, nodes: dict):
    """形如 ["28", 0] 的连线；指向的节点必须存在。"""
    if isinstance(value, (list, tuple)) and len(value) == 2 and isinstance(value[1], int):
        key = str(value[0])
        if key in nodes:
            return key
    return None


def _model_link(inputs: dict, nodes: dict):
    """模型输入端：标准节点用 model，ZML 中文节点用「模型」。"""
    for key in ("model", "模型"):
        linked = _link(inputs.get(key), nodes)
        if linked:
            return linked
    return None


def _id_key(node_id: str):
    try:
        return (0, int(node_id), "")
    except (TypeError, ValueError):
        return (1, 0, str(node_id))


# --------------------------------------------------------------------------- #
# 字节层：魔数 / 尺寸 / 文本块
# --------------------------------------------------------------------------- #

def sniff_ext(data: bytes) -> str:
    """按魔数返回 'png' / 'jpg' / 'webp'；未知返回 ''。"""
    if _shared_meta is not None:
        return _shared_meta.sniff_image(data)
    if not isinstance(data, (bytes, bytearray)) or not data:
        return ""
    if bytes(data[:8]) == _PNG_SIG:
        return "png"
    if bytes(data[:3]) == b"\xff\xd8\xff":
        return "jpg"
    if bytes(data[:4]) == b"RIFF" and bytes(data[8:12]) == b"WEBP":
        return "webp"
    return ""


def _png_chunks(data: bytes):
    offset = 8
    total = len(data)
    while offset + 8 <= total:
        (length,) = struct.unpack(">I", data[offset:offset + 4])
        ctype = bytes(data[offset + 4:offset + 8])
        body_start = offset + 8
        body_end = body_start + length
        if length > total or body_end > total:
            return
        yield ctype, bytes(data[body_start:body_end])
        if ctype == b"IEND":
            return
        offset = body_end + 4  # 跳过 CRC


def _text_value(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", "replace")


MAX_PNG_TEXT_BYTES = 16 * 1024 * 1024


def _decompress_limited(blob: bytes, limit: int = MAX_PNG_TEXT_BYTES) -> bytes:
    """有界解压单个 zTXt/iTXt 文本块：超限或流式解压未结束返回空串。"""
    if _shared_meta is not None:
        return _shared_meta.bounded_decompress(blob, limit)
    try:
        decompressor = zlib.decompressobj()
        out = decompressor.decompress(blob, limit + 1)
        if len(out) > limit or decompressor.unconsumed_tail:
            return b""
        return out
    except zlib.error:
        return b""


_PNG_TEXT_KEYS = ("prompt", "workflow", "parameters", "Comment", "Description", "Software", "Source", "Title")


def parse_png_text(data: bytes):
    """从 PNG 字节里取文本块；非 PNG 返回 None。

    ComfyUI 写 prompt/workflow；A1111 写 parameters；NovelAI 写 Comment/Description/
    Software/Source/Title。键总是存在，缺失为空串。先检查键名再解压；压缩块与总
    文本量共享同一预算，防止重复/未知块绕过限制。
    """
    if not isinstance(data, (bytes, bytearray)) or bytes(data[:8]) != _PNG_SIG:
        return None
    out = {key: "" for key in _PNG_TEXT_KEYS}
    budget = MAX_PNG_TEXT_BYTES
    chunks_seen = 0
    try:
        for ctype, body in _png_chunks(data):
            chunks_seen += 1
            if chunks_seen > 4096:
                break
            if ctype not in (b"tEXt", b"zTXt", b"iTXt"):
                continue
            if b"\x00" not in body:
                continue
            key_raw, rest = body.split(b"\x00", 1)
            key = key_raw.decode("latin-1", "replace")
            if key not in out:
                continue  # 未知键不解压
            if budget <= 0:
                break
            try:
                if ctype == b"tEXt":
                    if len(rest) > budget:
                        continue
                    raw = rest
                elif ctype == b"zTXt":
                    if not rest or rest[0] != 0:
                        continue
                    raw = _decompress_limited(rest[1:], budget)
                else:
                    if len(rest) < 2:
                        continue
                    comp_flag = rest[0]
                    if rest[1] != 0:
                        continue
                    # rest[1] = 压缩方法，随后 lang\0translated\0text
                    chunks = rest[2:].split(b"\x00", 2)
                    payload = chunks[2] if len(chunks) == 3 else b""
                    if comp_flag:
                        payload = _decompress_limited(payload, budget)
                    raw = payload
            except (zlib.error, IndexError):
                continue
            used = len(raw)
            if used > budget:
                break
            budget -= used
            value = _text_value(raw)
            if value:
                out[key] = value
    except (struct.error, ValueError):
        return out
    return out


def _png_size(data: bytes):
    try:
        for ctype, body in _png_chunks(data):
            if ctype == b"IHDR" and len(body) >= 8:
                width, height = struct.unpack(">II", body[:8])
                return [int(width), int(height)]
            if ctype == b"IDAT":
                break
    except (struct.error, ValueError):
        pass
    return [0, 0]


def _jpeg_size(data: bytes):
    index = 2
    total = len(data)
    while index + 4 <= total:
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        if index + 4 > total:
            break
        (length,) = struct.unpack(">H", data[index + 2:index + 4])
        if length < 2:
            break
        # SOF0..SOF15，排除 DHT(C4)/JPG(C8)/DAC(CC)
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            segment = data[index + 4:index + 2 + length]
            if len(segment) >= 5:
                height, width = struct.unpack(">HH", segment[1:5])
                return [int(width), int(height)]
            break
        index += 2 + length
    return [0, 0]


def _webp_size(data: bytes):
    try:
        offset = 12
        total = len(data)
        while offset + 8 <= total:
            fourcc = bytes(data[offset:offset + 4])
            (length,) = struct.unpack("<I", data[offset + 4:offset + 8])
            body = data[offset + 8:offset + 8 + length]
            if fourcc == b"VP8X" and len(body) >= 10:
                width = int.from_bytes(body[4:7], "little") + 1
                height = int.from_bytes(body[7:10], "little") + 1
                return [width, height]
            if fourcc == b"VP8 " and len(body) >= 10:
                width = struct.unpack("<H", body[6:8])[0] & 0x3FFF
                height = struct.unpack("<H", body[8:10])[0] & 0x3FFF
                return [int(width), int(height)]
            if fourcc == b"VP8L" and len(body) >= 5:
                if body[0] != 0x2F:
                    break
                bits = int.from_bytes(body[1:5], "little")
                width = (bits & 0x3FFF) + 1
                height = ((bits >> 14) & 0x3FFF) + 1
                return [int(width), int(height)]
            offset += 8 + length + (length & 1)
    except (struct.error, ValueError):
        pass
    return [0, 0]


def _image_size(data: bytes):
    if _shared_meta is not None:
        return _shared_meta.image_size(data)
    kind = sniff_ext(data)
    if kind == "png":
        return _png_size(data)
    if kind == "jpg":
        return _jpeg_size(data)
    if kind == "webp":
        return _webp_size(data)
    return [0, 0]


def _tiff_user_comment(tiff: bytes) -> str:
    if _shared_meta is not None:
        return _shared_meta.tiff_user_comment(tiff)
    if len(tiff) < 8:
        return ""
    order = tiff[:2]
    if order == b"II":
        endian = "<"
    elif order == b"MM":
        endian = ">"
    else:
        return ""
    try:
        (magic,) = struct.unpack(endian + "H", tiff[2:4])
        if magic != 42:
            return ""
        (ifd_offset,) = struct.unpack(endian + "I", tiff[4:8])
        if ifd_offset + 2 > len(tiff):
            return ""
        offsets = [ifd_offset]
        seen_offsets: set[int] = set()
        while offsets:
            offset = offsets.pop(0)
            if offset in seen_offsets or len(seen_offsets) >= 2 or offset + 2 > len(tiff):
                continue
            seen_offsets.add(offset)
            (count,) = struct.unpack(endian + "H", tiff[offset:offset + 2])
            for index in range(min(count, 512)):
                entry = offset + 2 + index * 12
                if entry + 12 > len(tiff):
                    return ""
                tag, dtype, amount = struct.unpack(endian + "HHI", tiff[entry:entry + 8])
                value_field = tiff[entry + 8:entry + 12]
                if tag == 0x8769:
                    # Exif 子 IFD（主 IFD 只有一个指针，防止畸形链无限展开）
                    if dtype in (3, 4, 13) and amount == 1:
                        (sub_offset,) = struct.unpack(endian + "I", value_field)
                        if sub_offset not in seen_offsets and sub_offset != offset:
                            offsets.append(sub_offset)
                    continue
                if tag not in (0x9286, 0x010E):
                    continue
                if amount <= 4:
                    payload = value_field[:amount]
                else:
                    (value_offset,) = struct.unpack(endian + "I", value_field)
                    if value_offset + amount > len(tiff):
                        continue
                    payload = tiff[value_offset:value_offset + amount]
                if tag == 0x9286 and payload[:8] in (b"UNICODE\x00", b"ASCII\x00\x00\x00"):
                    prefix, payload = payload[:8], payload[8:]
                    if prefix.startswith(b"UNICODE"):
                        try:
                            return payload.decode("utf-16-le", "replace").strip("\x00").strip()
                        except (UnicodeDecodeError, ValueError):
                            return ""
                    return payload.decode("latin-1", "replace").strip("\x00").strip()
                if tag == 0x010E:
                    text = payload.decode("latin-1", "replace").strip("\x00").strip()
                    if "Steps:" in text:
                        return text
    except (struct.error, ValueError):
        return ""
    return ""


def _jpeg_user_comment(data: bytes) -> str:
    index = 2
    total = len(data)
    while index + 4 <= total:
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        if marker == 0xDA:  # 进入扫描数据，后面不再有 APP 段
            return ""
        (length,) = struct.unpack(">H", data[index + 2:index + 4])
        if length < 2:
            return ""
        body = data[index + 4:index + 2 + length]
        if marker == 0xE1 and body[:6] == b"Exif\x00\x00":
            text = _tiff_user_comment(body[6:])
            if text:
                return text
        index += 2 + length
    return ""


def _webp_user_comment(data: bytes) -> str:
    try:
        offset = 12
        total = len(data)
        while offset + 8 <= total:
            fourcc = bytes(data[offset:offset + 4])
            (length,) = struct.unpack("<I", data[offset + 4:offset + 8])
            body = data[offset + 8:offset + 8 + length]
            if fourcc == b"EXIF":
                prefix = 6 if body[:6] == b"Exif\x00\x00" else 0
                return _tiff_user_comment(body[prefix:])
            offset += 8 + length + (length & 1)
    except (struct.error, ValueError):
        pass
    return ""


# --------------------------------------------------------------------------- #
# 图遍历工具
# --------------------------------------------------------------------------- #

def _link_of(node: dict, key: str, nodes: dict):
    return _link((node.get("inputs") or {}).get(key), nodes)


def _stack_entries(inputs):
    """Read structured loader slots only. Never infer an enabled Zml item from its name."""
    def unwrap(v):
        return v.get("__value__", v) if isinstance(v, dict) else v

    def pick(row, *keys):
        return next((unwrap(row[k]) for k in keys if k in row and unwrap(row[k]) is not None), None)

    def visit(value, depth=0):
        value = unwrap(value)
        if depth > 8:
            return
        if isinstance(value, list):
            for v in value:
                yield from visit(v, depth + 1)
        elif isinstance(value, dict):
            if any(k in value for k in ("item_type", "lora", "name", "lora_name", "file_name", "filename", "path")):
                yield value
            else:
                for v in value.values():
                    yield from visit(v, depth + 1)

    for key, val in inputs.items():
        strict = key == "lora_loader_data"
        slot = re.fullmatch(r"lora_?\d+", key, re.I)
        if not (strict or slot or key in ("loras", "lora_stack", "lora_list", "lora_data")):
            continue
        raw = unwrap(val)
        if isinstance(raw, str):
            if len(raw) > 4 * 1024 * 1024:
                continue
            try:
                raw = json.loads(raw)
            except (ValueError, RecursionError):
                continue
        if isinstance(raw, dict):
            raw = raw.get("entries", raw.get("loras", raw))
        for row in visit(raw):
            if strict and (row.get("item_type") != "lora" or row.get("enabled") is not True):
                continue
            if row.get("item_type", "lora") != "lora" or any(
                    str(unwrap(row.get(k, True))).lower() in ("false", "0", "no", "off", "") for k in ("enabled", "on", "active")):
                continue
            name = pick(row, "lora_name", "lora", "name", "filename", "file_name", "path")
            if not isinstance(name, str) or not name.strip():
                continue
            mw = pick(row, "weight", "model_weight", "strength", "strength_model", "model_strength", "lora_weight", "stength")
            cw = pick(row, "clip_weight", "clipStrength", "strength_clip", "clip_strength", "strengthTwo")
            yield name.strip(), mw if mw is not None else 1.0, cw, "lora_manager" if key == "loras" else key


def _node_loras(node: dict) -> list:
    """单个节点贡献的 LoRA 列表（已做 clip 回填、active 归一）。"""
    class_type = str(node.get("class_type") or "")
    inputs = node.get("inputs") or {}
    lowered = class_type.lower()

    if lowered == "zmlloraloadermodelonly":
        name = inputs.get("lora_name") or inputs.get("lora_名称")
        if isinstance(name, str) and name.strip() and name.strip().lower() not in ("none", "null", "undefined"):
            model_weight = _as_float(inputs.get("strength_model", inputs.get("模型_强度")), 1.0)
            return [{"name": name.strip(), "model_weight": model_weight,
                     "clip_weight": model_weight, "active": True}]
        return []

    if "lora_loader_data" in inputs or any(k in inputs for k in ("lora_stack", "lora_list", "lora_data")) or (
            "loras" in inputs and ("loramanager" not in lowered or isinstance(inputs["loras"], dict))):
        rows = []
        for name, mw, cw, origin in _stack_entries(inputs):
            weight = _as_float(mw, 1.0)
            rows.append(dict(name=name, model_weight=weight, clip_weight=_as_float(cw, weight), active=True, origin=origin))
        return rows

    if "power lora loader" in lowered:
        # rgthree 把槽位平铺在 inputs 上：只有 `lora_<N>` 且值为 dict 的才是槽，
        # 表头 widget / 加号按钮 / model / clip 这些键必须原样跳过。
        slots = []
        for key, value in inputs.items():
            match = _POWER_LORA_KEY_RE.fullmatch(key)
            if match is None or not isinstance(value, dict):
                continue
            name = value.get("lora")
            if not isinstance(name, str) or not name.strip():
                continue
            strength = _as_float(value.get("strength"), 1.0)
            on = value.get("on", True)
            if isinstance(on, str):
                active = on.strip().lower() not in ("false", "0", "no", "")
            else:
                active = bool(on)
            slots.append((int(match.group(1)), {
                "name": name.strip(),
                "model_weight": strength,
                "clip_weight": _as_float(value.get("strengthTwo", value.get("clip_strength")), strength),
                "active": active,
            }))
        slots.sort(key=lambda pair: pair[0])
        return [entry for _, entry in slots]

    if "loramanager" in lowered:
        items = _coerce_lora_items(inputs.get("loras"))
        loras = []
        for item in items:
            entry = _lora_entry(item)
            if entry:
                loras.append(entry)
        if not loras:
            loras = _loras_from_tags(inputs.get("text"))
        return loras

    if lowered == "loraloadermodelonly":
        name = inputs.get("lora_name")
        if not isinstance(name, str) or not name.strip():
            return []
        model_weight = _as_float(inputs.get("strength_model"), 1.0)
        return [{
            "name": name.strip(),
            "model_weight": model_weight,
            "clip_weight": model_weight,
            "active": True,
        }]

    if lowered == "loraloader":
        name = inputs.get("lora_name")
        if not isinstance(name, str) or not name.strip():
            return []
        model_weight = _as_float(inputs.get("strength_model"), 1.0)
        clip_weight = _as_float(inputs.get("strength_clip"), model_weight)
        return [{
            "name": name.strip(),
            "model_weight": model_weight,
            "clip_weight": clip_weight,
            "active": True,
        }]

    return []


def _coerce_lora_items(raw) -> list:
    if isinstance(raw, str):
        parsed = _load_json(raw)
        raw = parsed if isinstance(parsed, list) else None
    if isinstance(raw, dict):
        inner = raw.get("loras")
        raw = inner if isinstance(inner, list) else [raw]
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict) and item.get("name")]


def _lora_entry(item: dict):
    name = item.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    model_weight = _as_float(item.get("strength", item.get("stength")), 1.0)
    clip_weight = _as_float(item.get("clipStrength"), None)
    if clip_weight is None:
        clip_weight = model_weight
    active = item.get("active", True)
    if isinstance(active, str):
        active = active.strip().lower() not in ("false", "0", "no", "")
    else:
        active = bool(active)
    return {
        "name": name.strip(),
        "model_weight": model_weight,
        "clip_weight": clip_weight,
        "active": active,
    }


def _loras_from_tags(raw) -> list:
    if not isinstance(raw, str):
        return []
    out = []
    for match in _LORA_TAG_RE.finditer(raw):
        name = match.group(1).strip()
        if not name:
            continue
        model_weight = _as_float(match.group(2), 1.0)
        clip_weight = _as_float(match.group(3), model_weight)
        out.append({
            "name": name,
            "model_weight": model_weight,
            "clip_weight": clip_weight,
            "active": True,
        })
    return out


def _stage_of(unet_name: str) -> str:
    lowered = (unet_name or "").lower()
    if "moss" in lowered:
        return "moss"
    if "krea" in lowered:
        return "krea"
    return "main"


def _walk_model_chain(nodes: dict, start, acc: dict, res: dict, visited: set, depth: int) -> None:
    """沿 model 输入回溯，收集底模名与各层 LoRA 分块。"""
    if start is None:
        return
    if depth > MAX_DEPTH:
        _warn(res, "model_chain_depth_exceeded")
        return
    if start in visited:
        _warn(res, "model_chain_cycle")
        return
    visited.add(start)

    node = nodes.get(start) or {}
    class_type = str(node.get("class_type") or "")
    inputs = node.get("inputs") or {}
    acc["ids"].append(start)

    chunk = _node_loras(node)
    if chunk:
        acc["chunks"].append(chunk)

    lowered = class_type.lower()
    for loader_class, name_key in _MODEL_LOADERS:
        if lowered == loader_class:
            name = inputs.get(name_key)
            if isinstance(name, str) and name.strip():
                acc["unet"] = name.strip()
            return

    _walk_model_chain(nodes, _model_link(inputs, nodes), acc, res, visited, depth + 1)


MAX_TEXT_STEPS = 4096
MAX_TEXT_OUTPUT = 1024 * 1024


def _collect_text(nodes: dict, start, res: dict, visited=frozenset(), depth: int = 0,
                  _state: dict | None = None) -> str:
    """从 conditioning 节点回溯提示词文本。

    认 CLIPTextEncode / easy positive|negative / JoinStringMulti / PrimitiveString：
    JoinStringMulti 只取实际存在的 string_N；easy 节点的同名字段若是连线则继续回溯。
    共享步数预算 + 节点结果缓存，避免共享 DAG 指数展开。
    """
    if start is None:
        return ""
    if _state is None:
        _state = {"steps": 0, "memo": {}}
    _state["steps"] += 1
    if _state["steps"] > MAX_TEXT_STEPS:
        _warn(res, "text_budget_exceeded")
        return ""
    if depth > MAX_DEPTH:
        _warn(res, "text_depth_exceeded")
        return ""
    if start in visited:
        _warn(res, "text_cycle")
        return ""
    memo = _state["memo"]
    if start in memo:
        return memo[start]

    def _done(value: str) -> str:
        value = value[:MAX_TEXT_OUTPUT]
        memo[start] = value
        return value

    node = nodes.get(start) or {}
    class_type = str(node.get("class_type") or "")
    inputs = node.get("inputs") or {}
    lowered = class_type.lower()
    guarded = visited | {start}

    if "cliptextencode" in lowered:
        raw = inputs.get("text")
        if isinstance(raw, str) and raw.strip():
            return _done(raw.strip())
        linked = _link(raw, nodes)
        if linked:
            return _done(_collect_text(nodes, linked, res, guarded, depth + 1, _state))
        return _done("")

    # EasyUse 的「easy positive / easy negative」节点：正文在同名字段里，
    # 字段本身可能又是连线（例如再包一层 PrimitiveString），按引用继续回溯。
    easy_key = ""
    if lowered.startswith(("easy positive", "easypositive")):
        easy_key = "positive"
    elif lowered.startswith(("easy negative", "easynegative")):
        easy_key = "negative"
    if easy_key:
        raw = inputs.get(easy_key)
        if isinstance(raw, str) and raw.strip():
            return _done(raw.strip())
        linked = _link(raw, nodes)
        if linked:
            return _done(_collect_text(nodes, linked, res, guarded, depth + 1, _state))
        return _done("")

    if lowered.startswith("joinstringmulti") or lowered.startswith("joinstring"):
        delimiter = inputs.get("delimiter")
        if not isinstance(delimiter, str):
            delimiter = " "
        delimiter = delimiter[:32]
        keys = [k for k in inputs if _STRING_KEY_RE.fullmatch(k)]
        keys.sort(key=lambda k: int(_STRING_KEY_RE.fullmatch(k).group(1)))
        parts = []
        total = 0
        for key in keys:
            value = inputs.get(key)
            if isinstance(value, str):
                piece = value.strip()
            else:
                linked = _link(value, nodes)
                piece = _collect_text(nodes, linked, res, guarded, depth + 1, _state).strip() if linked else ""
            if piece:
                parts.append(piece)
                total += len(piece) + len(delimiter)
                if total > MAX_TEXT_OUTPUT:
                    break
        return _done(delimiter.join(parts))

    if lowered.startswith("primitivestring") or lowered in ("string", "stringliteral"):
        value = inputs.get("value")
        if isinstance(value, str):
            return _done(value)
        linked = _link(value, nodes)
        if linked:
            return _done(_collect_text(nodes, linked, res, guarded, depth + 1, _state))
        return _done("")

    # 多行文本节点（promptComposerTextMultiple 的 text_1..N）：保留 layout JSON 原文
    text_keys = []
    for key in inputs:
        match = re.fullmatch(r"text[_\-]?(\d+)", key, re.I)
        if match:
            text_keys.append((int(match.group(1)), key))
    if text_keys:
        active = inputs.get("active", True)
        if not (active is False or
                (isinstance(active, str) and active.strip().lower() in ("false", "0", "no", ""))):
            parts = []
            total = 0
            for _, key in sorted(text_keys):
                value = inputs.get(key)
                if isinstance(value, str):
                    piece = value.strip()
                else:
                    linked = _link(value, nodes)
                    piece = _collect_text(nodes, linked, res, guarded, depth + 1, _state).strip() if linked else ""
                if piece:
                    parts.append(piece)
                    total += len(piece) + 1
                    if total > MAX_TEXT_OUTPUT:
                        break
            if parts:
                return _done(" ".join(parts))

    for key in ("layout_json", "prompt_json", "json_prompt", "bbox_prompt", "bbox_json", "layout", "moss_prompt", "text", "value", "string", "prompt"):
        value = inputs.get(key)
        if isinstance(value, dict):
            value = json.dumps(value, ensure_ascii=False)
        if isinstance(value, str) and value.strip():
            return _done(value.strip())
        linked = _link(value, nodes)
        if linked:
            piece = _collect_text(nodes, linked, res, guarded, depth + 1, _state)
            if piece:
                return _done(piece)
    return _done("")


def _is_sampler(node: dict) -> bool:
    class_type = str(node.get("class_type") or "")
    if "ksampler" in class_type.lower():
        return True
    inputs = node.get("inputs") or {}
    return all(key in inputs for key in ("model", "positive", "negative", "steps"))


def _latent_parent(nodes: dict, node_id: str, sampler_set: set):
    current = node_id
    seen = {node_id}
    for _ in range(MAX_DEPTH):
        node = nodes.get(current) or {}
        nxt = _link((node.get("inputs") or {}).get("latent_image"), nodes)
        if nxt is None or nxt in seen:
            return None
        if nxt in sampler_set:
            return nxt
        seen.add(nxt)
        current = nxt
    return None


def _sampler_order(nodes: dict, samplers: list) -> list:
    """按 latent 链依赖排序：先基础采样器，后精修采样器。"""
    sampler_set = set(samplers)
    memo = {}

    def depth_of(node_id: str, stack: set) -> int:
        if node_id in memo:
            return memo[node_id]
        if node_id in stack:
            return 0
        parent = _latent_parent(nodes, node_id, sampler_set)
        value = 0 if parent is None else 1 + depth_of(parent, stack | {node_id})
        memo[node_id] = value
        return value

    for sampler in samplers:
        depth_of(sampler, set())
    return sorted(samplers, key=lambda nid: (memo.get(nid, 0), _id_key(nid)))


def _loader_in_chain(nodes: dict, start, key: str, prefixes: tuple, name_key: str) -> str:
    current = start
    seen = set()
    for _ in range(MAX_DEPTH):
        if current is None or current in seen:
            return ""
        seen.add(current)
        node = nodes.get(current) or {}
        class_type = str(node.get("class_type") or "").lower()
        inputs = node.get("inputs") or {}
        for prefix in prefixes:
            if class_type.startswith(prefix):
                name = inputs.get(name_key)
                if isinstance(name, str) and name.strip():
                    return name.strip()
        current = _link(inputs.get(key), nodes)
    return ""


def _sampler_fields(inputs: dict) -> dict:
    sampler_name = inputs.get("sampler_name")
    scheduler = inputs.get("scheduler")
    seed = _as_int(inputs.get("seed"))
    if seed is None:
        seed = _as_int(inputs.get("noise_seed"))
    return {
        "steps": _as_int(inputs.get("steps")),
        "cfg": _as_float(inputs.get("cfg")),
        "sampler": sampler_name.strip() if isinstance(sampler_name, str) else "",
        "scheduler": scheduler.strip() if isinstance(scheduler, str) else "",
        "seed": seed,
    }


def _decode_for(nodes: dict, sampler_id: str):
    fallback = None
    for node_id, node in nodes.items():
        class_type = str(node.get("class_type") or "").lower()
        if "vaedecode" not in class_type:
            continue
        if fallback is None:
            fallback = node_id
        if _link((node.get("inputs") or {}).get("samples"), nodes) == sampler_id:
            return node_id
    return fallback


def _fallback_group(nodes: dict, res: dict):
    """没有采样器节点时，用全图第一组底模 + LoRA 兜底。"""
    unet = ""
    chunks = []
    for node_id in sorted(nodes, key=_id_key):
        node = nodes.get(node_id) or {}
        class_type = str(node.get("class_type") or "").lower()
        for loader_class, name_key in _MODEL_LOADERS:
            if class_type == loader_class and not unet:
                name = (node.get("inputs") or {}).get(name_key)
                if isinstance(name, str) and name.strip():
                    unet = name.strip()
        chunk = _node_loras(node)
        if chunk:
            chunks.append(chunk)
    loras = [lora for chunk in chunks for lora in chunk]
    if not unet and not loras:
        _warn(res, "no_model_node")
        return None
    _warn(res, "group_from_scan")
    return {"stage": _stage_of(unet), "unet": unet, "loras": loras}


# --------------------------------------------------------------------------- #
# workflow（UI 格式）兜底
# --------------------------------------------------------------------------- #

def _widget_map(class_type: str, values: list) -> dict:
    lowered = class_type.lower()
    out = {}
    if lowered in ("unetloader", "unetloadergguf", "unetloaderggufadvanced") and values:
        out["unet_name"] = values[0]
    elif lowered.startswith("checkpointloader") and values:
        out["ckpt_name"] = values[0]
    elif "cliptextencode" in lowered and values:
        out["text"] = values[0]
    elif lowered == "loraloadermodelonly" and values:
        out["lora_name"] = values[0]
        if len(values) > 1:
            out["strength_model"] = values[1]
    elif lowered == "loraloader" and values:
        out["lora_name"] = values[0]
        if len(values) > 1:
            out["strength_model"] = values[1]
        if len(values) > 2:
            out["strength_clip"] = values[2]
    elif lowered == "ksampleradvanced" and values:
        out["noise_seed"] = values[1]
        out["steps"] = values[2]
        out["cfg"] = values[3]
        out["sampler_name"] = values[4]
        out["scheduler"] = values[5]
    elif lowered == "ksampler" and values:
        # UI 里 seed 后跟 "control_after_generate" 控件项，长度 7 才有它
        if len(values) >= 7:
            out.update({"seed": values[0], "steps": values[2], "cfg": values[3],
                        "sampler_name": values[4], "scheduler": values[5]})
        elif len(values) >= 6:
            out.update({"seed": values[0], "steps": values[1], "cfg": values[2],
                        "sampler_name": values[3], "scheduler": values[4]})
    return out


def _workflow_to_nodes(workflow: dict) -> dict:
    """把 UI 格式 workflow 折成 API 形状，只保留能可靠映射的字段。"""
    link_source = {}
    for link in workflow.get("links") or []:
        if isinstance(link, (list, tuple)) and len(link) >= 5:
            link_source[str(link[0])] = str(link[1])

    nodes = {}
    for raw in workflow.get("nodes") or []:
        if not isinstance(raw, dict):
            continue
        node_id = str(raw.get("id"))
        class_type = str(raw.get("type") or "")
        inputs = {}
        for entry in raw.get("inputs") or []:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            link_id = entry.get("link")
            if name and link_id is not None and str(link_id) in link_source:
                inputs[name] = [link_source[str(link_id)], 0]

        widgets = raw.get("widgets_values")
        if isinstance(widgets, dict):
            for key, value in widgets.items():
                if key in ("loras", "text", "value") or key.endswith("_name") or key in ("seed", "noise_seed"):
                    inputs.setdefault(key, value)
        elif isinstance(widgets, list):
            for key, value in _widget_map(class_type, widgets).items():
                inputs.setdefault(key, value)
            for value in widgets:
                if isinstance(value, list) and value and isinstance(value[0], dict) and value[0].get("name"):
                    inputs.setdefault("loras", value)
                    break
                if isinstance(value, str) and "<lora:" in value:
                    inputs.setdefault("text", value)
                    break

        nodes[node_id] = {"class_type": class_type, "inputs": inputs}
    return nodes


# --------------------------------------------------------------------------- #
# ComfyUI 解析
# --------------------------------------------------------------------------- #

def _parse_comfy(prompt_text: str, workflow_text: str, res: dict) -> bool:
    nodes = {}
    prompt_obj = _load_json(prompt_text)
    if isinstance(prompt_obj, dict):
        nodes = {
            str(key): value
            for key, value in prompt_obj.items()
            if isinstance(value, dict) and value.get("class_type")
        }
    if not nodes:
        workflow_obj = _load_json(workflow_text)
        if isinstance(workflow_obj, dict):
            nodes = _workflow_to_nodes(workflow_obj)
            if nodes:
                _warn(res, "prompt_chunk_absent")
    if not nodes:
        _warn(res, "prompt_chunk_unusable")
        return False

    res["source"] = "comfyui"

    samplers = [node_id for node_id, node in nodes.items() if _is_sampler(node)]
    order = _sampler_order(nodes, samplers)
    if not samplers:
        _warn(res, "no_sampler_node")

    groups = []
    seen_signatures = set()
    for sampler_id in order:
        node = nodes.get(sampler_id) or {}
        inputs = node.get("inputs") or {}
        acc = {"unet": "", "chunks": [], "ids": []}
        _walk_model_chain(nodes, _model_link(inputs, nodes), acc, res, set(), 0)
        loras = [lora for chunk in reversed(acc["chunks"]) for lora in chunk]
        signature = tuple(sorted(acc["ids"]))
        if not acc["unet"] and not loras:
            continue
        if signature in seen_signatures:
            continue
        seen_signatures.add(signature)
        groups.append({"stage": _stage_of(acc["unet"]), "unet": acc["unet"], "loras": loras})

    if not groups:
        fallback = _fallback_group(nodes, res)
        if fallback:
            groups.append(fallback)
    res["groups"] = groups

    first_sampler = order[0] if order else None
    if first_sampler:
        inputs = (nodes.get(first_sampler) or {}).get("inputs") or {}
        positive_id = _link(inputs.get("positive"), nodes)
        negative_id = _link(inputs.get("negative"), nodes)
        res["positive"] = _collect_text(nodes, positive_id, res)
        res["negative"] = _collect_text(nodes, negative_id, res)
        res["sampler"] = _sampler_fields(inputs)

        clip_start = _link(((nodes.get(positive_id) or {}).get("inputs") or {}).get("clip"), nodes)
        res["model"]["clip"] = _loader_in_chain(nodes, clip_start, "clip", ("cliploader",), "clip_name")

        decode_id = _decode_for(nodes, first_sampler)
        vae_start = _link(((nodes.get(decode_id) or {}).get("inputs") or {}).get("vae"), nodes)
        res["model"]["vae"] = _loader_in_chain(nodes, vae_start, "vae", ("vaeloader",), "vae_name")

    if groups:
        res["model"]["unet"] = groups[0]["unet"]
    if not res["model"]["clip"]:
        res["model"]["clip"] = _loader_in_chain(nodes, _first_of(nodes, "cliploader"), "clip",
                                                ("cliploader",), "clip_name")
    if not res["model"]["vae"]:
        res["model"]["vae"] = _loader_in_chain(nodes, _first_of(nodes, "vaeloader"), "vae",
                                               ("vaeloader",), "vae_name")

    if not res["positive"]:
        _warn(res, "positive_empty")
    if not res["negative"]:
        _warn(res, "negative_empty")
    if not groups:
        _warn(res, "groups_empty")

    res["ok"] = True
    return True


def _first_of(nodes: dict, class_prefix: str):
    for node_id in sorted(nodes, key=_id_key):
        class_type = str((nodes.get(node_id) or {}).get("class_type") or "").lower()
        if class_type.startswith(class_prefix):
            return node_id
    return None


# --------------------------------------------------------------------------- #
# A1111 解析
# --------------------------------------------------------------------------- #

def _split_top_level(line: str) -> list:
    """按逗号切分，引号内的逗号保留。"""
    parts = []
    buffer = []
    quote = ""
    for char in line:
        if quote:
            buffer.append(char)
            if char == quote:
                quote = ""
            continue
        if char in ("'", '"'):
            quote = char
            buffer.append(char)
            continue
        if char == ",":
            parts.append("".join(buffer))
            buffer = []
            continue
        buffer.append(char)
    parts.append("".join(buffer))
    return parts


def _parse_a1111_params(line: str) -> dict:
    params = {}
    for chunk in _split_top_level(line):
        if ":" not in chunk:
            continue
        key, value = chunk.split(":", 1)
        key = key.strip()
        if not key or len(key) > 40 or "\n" in key:
            continue
        params[key] = value.strip().strip('"')
    return params


def _swarmui_loras(raw):
    """SwarmUI 的 loras 字段："name:w1:w2, name:w, name"。"""
    if not isinstance(raw, str):
        return []
    out = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        fields = part.split(":")
        weights: list[str] = []
        while len(fields) > 1 and len(weights) < 2 and re.fullmatch(r"\s*[-+]?\d*\.?\d+\s*", fields[-1]):
            weights.insert(0, fields.pop())
        name = ":".join(fields).strip()
        if not name:
            continue
        model_weight = _as_float(weights[0]) if weights else 1.0
        clip_weight = _as_float(weights[1]) if len(weights) > 1 else model_weight
        out.append({"name": name, "model_weight": model_weight, "clip_weight": clip_weight,
                    "active": True})
    return out


def parse_swarmui(text):
    obj = _load_json(text) if isinstance(text, str) and text.lstrip().startswith("{") else None
    p = obj.get("sui_image_params") if isinstance(obj, dict) else None
    if not isinstance(p, dict):
        return None

    def field(k):
        return p[k].strip() if isinstance(p.get(k), str) else ""

    model, loras = field("model"), _swarmui_loras(p.get("loras"))
    out = _empty()
    out.update(ok=True, source="swarmui", positive=field("prompt"),
               negative=field("negativeprompt") or field("negative_prompt"),
               model=dict(unet=model, vae=field("vae"), clip=""),
               groups=[dict(stage=_stage_of(model), unet=model, loras=loras)] if model or loras else [],
               sampler=dict(seed=_as_int(p.get("seed")), steps=_as_int(p.get("steps")),
                            cfg=_as_float(p.get("cfgscale", p.get("cfg"))),
                            sampler=field("sampler"), scheduler=field("scheduler")))
    size = [_as_int(p.get(k)) for k in ("width", "height")]
    if all(size):
        out["size"] = size
    return out


def parse_a1111(text: str):
    """A1111 parameters 文本 → 结构；不匹配返回 None。"""
    if not isinstance(text, str) or not text.strip():
        return None
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    param_index = None
    for index in range(len(lines) - 1, -1, -1):
        if re.search(r"\bSteps:\s*\d", lines[index]):
            param_index = index
            break
    if param_index is None:
        return None

    params = _parse_a1111_params(lines[param_index])
    if not params:
        return None

    body = "\n".join(lines[:param_index])
    negative_match = re.search(r"(?m)^\s*Negative prompt:\s*", body)
    if negative_match:
        positive = body[:negative_match.start()].strip()
        negative = body[negative_match.end():].strip()
    else:
        positive = body.strip()
        negative = ""

    model_name = params.get("Model") or params.get("model") or ""
    loras = _loras_from_tags(positive)
    groups = []
    if model_name or loras:
        groups.append({"stage": _stage_of(model_name), "unet": model_name, "loras": loras})

    size = [0, 0]
    size_match = re.match(r"\s*(\d+)\s*[x×]\s*(\d+)", params.get("Size", ""))
    if size_match:
        size = [int(size_match.group(1)), int(size_match.group(2))]

    result = _empty()
    result.update({
        "ok": True,
        "source": "a1111",
        "positive": positive,
        "negative": negative,
        "model": {"unet": model_name, "clip": "", "vae": params.get("VAE", "")},
        "groups": groups,
        "sampler": {
            "steps": _as_int(params.get("Steps")),
            "cfg": _as_float(params.get("CFG scale")),
            "sampler": params.get("Sampler", ""),
            "scheduler": params.get("Schedule type", ""),
            "seed": _as_int(params.get("Seed")),
        },
        "size": size,
    })
    return result


MAX_NAI_TEXT = 16384
MAX_NAI_METADATA = 2 * 1024 * 1024
MAX_STEALTH_PIXELS = 16_000_000


def _nai_text(value) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:MAX_NAI_TEXT]


def parse_nai_json(payload):
    """解析 NovelAI V4/V5 元数据 JSON（Comment 或 stealth 解压文本）→ 标准结构。"""
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", "replace")
    if isinstance(payload, str):
        obj = _load_json(payload)
    elif isinstance(payload, dict):
        obj = payload
    else:
        return None
    if not isinstance(obj, dict):
        return None
    v4p = obj.get("v4_prompt") if isinstance(obj.get("v4_prompt"), dict) else None
    v4n = obj.get("v4_negative_prompt") if isinstance(obj.get("v4_negative_prompt"), dict) else None
    cap = v4p.get("caption") if isinstance(v4p, dict) else None
    ncap = v4n.get("caption") if isinstance(v4n, dict) else None
    prompt = obj.get("prompt")
    if not isinstance(prompt, str):
        prompt = cap.get("base_caption") if isinstance(cap, dict) else ""
    if not isinstance(prompt, str):
        prompt = ""
    if isinstance(cap, dict) and isinstance(cap.get("base_caption"), str) and cap["base_caption"].strip():
        prompt = cap["base_caption"]
    negative = obj.get("uc")
    if (isinstance(ncap, dict) and isinstance(ncap.get("base_caption"), str)
            and ncap["base_caption"].strip()):
        negative = ncap["base_caption"]
    if not isinstance(negative, str):
        negative = ""
    if not (isinstance(v4p, dict) or ("steps" in obj and ("uc" in obj or "scale" in obj
                                                          or "seed" in obj or "sampler" in obj))):
        return None
    if not (prompt.strip() or negative.strip() or isinstance(v4p, dict)):
        return None
    positive = _nai_text(prompt)
    chars = []
    if isinstance(cap, dict):
        for item in cap.get("char_captions") or []:
            if not isinstance(item, dict):
                continue
            text = _nai_text(item.get("char_caption"))
            if text:
                chars.append(text)
    if chars:
        extra = "\n".join(chars)
        room = MAX_NAI_TEXT - len(positive) - (1 if positive else 0)
        if room > 0:
            positive = (positive + "\n" if positive else "") + extra[:room]
    loras = []
    lw = obj.get("lora_unet_weights")
    cw = obj.get("lora_clip_weights")
    names = []
    if isinstance(lw, dict):
        names.extend(str(k) for k in lw)
    if isinstance(cw, dict):
        names.extend(str(k) for k in cw)
    seen = set()
    for name in names:
        name = name.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        if len(loras) >= 128:
            break
        raw_model = lw.get(name) if isinstance(lw, dict) else None
        raw_clip = cw.get(name) if isinstance(cw, dict) else None
        model_w = _as_float(raw_model) if raw_model is not None else None
        clip_w = _as_float(raw_clip) if raw_clip is not None else None
        if model_w is not None and not math.isfinite(model_w):
            model_w = None
        if clip_w is not None and not math.isfinite(clip_w):
            clip_w = None
        if model_w is None and clip_w is None:
            if raw_model is not None or raw_clip is not None:
                continue
            model_w = 1.0
            clip_w = 1.0
        elif model_w is None:
            model_w = clip_w
        elif clip_w is None:
            clip_w = model_w
        active = bool(model_w or clip_w)
        loras.append({"name": name[:256], "model_weight": float(model_w),
                      "clip_weight": float(clip_w), "active": active})
    groups = []
    model_name = obj.get("model_name") if isinstance(obj.get("model_name"), str) else ""
    if loras:
        groups.append({"stage": _stage_of(model_name), "unet": model_name, "loras": loras})
    width, height = _as_int(obj.get("width")), _as_int(obj.get("height"))
    size = [width, height] if width and height else [0, 0]
    steps = _as_int(obj.get("steps"))
    sampler = obj.get("sampler") if isinstance(obj.get("sampler"), str) else ""
    scheduler = obj.get("noise_schedule") if isinstance(obj.get("noise_schedule"), str) else ""
    result = _empty()
    result.update({
        "ok": True,
        "source": "novelai",
        "positive": positive,
        "negative": _nai_text(negative),
        "model": {"unet": model_name.strip()[:256], "clip": "", "vae": ""},
        "groups": groups,
        "sampler": {
            "steps": steps,
            "cfg": _as_float(obj.get("scale")),
            "sampler": sampler[:256],
            "scheduler": scheduler[:256],
            "seed": _as_int(obj.get("seed")),
        },
        "size": size,
    })
    return result


def _lsb_pack(values, bits: int) -> bytes:
    if bits <= 0 or len(values) < bits:
        return b""
    out = bytearray((bits + 7) // 8)
    for i in range(bits):
        if values[i] & 1:
            out[i >> 3] |= 1 << (7 - (i & 7))
    return bytes(out)


def _gunzip_limited(blob: bytes, limit: int = MAX_NAI_METADATA) -> bytes:
    for wbits in (16 + zlib.MAX_WBITS, zlib.MAX_WBITS):
        try:
            stream = zlib.decompressobj(wbits)
            out = stream.decompress(blob, limit + 1)
            if len(out) <= limit and not stream.unconsumed_tail:
                return out
        except zlib.error:
            continue
    return b""


def _stealth_bytes(data: bytes) -> bytes:
    """读取 stealth_pnginfo/comp 藏在 alpha 或 RGB 最低位的文本；无则空。"""
    try:
        from PIL import Image
    except ImportError:
        return b""
    try:
        with Image.open(io.BytesIO(bytes(data))) as image:
            if image.format != "PNG":
                return b""
            width, height = image.size
            if width <= 0 or height <= 0 or width * height > MAX_STEALTH_PIXELS:
                return b""
            alpha = image.mode == "RGBA"
            if alpha:
                values = image.getchannel("A").tobytes()
                sigs = {"stealth_pnginfo", "stealth_pngcomp"}
            else:
                values = image.convert("RGB").tobytes()
                sigs = {"stealth_rgbinfo", "stealth_rgbcomp"}
    except Exception:  # noqa: BLE001
        return b""
    if len(values) < 152:
        return b""
    try:
        signature = _lsb_pack(values[:120], 120).decode("ascii")
    except UnicodeDecodeError:
        return b""
    if signature not in sigs:
        return b""
    length_bytes = _lsb_pack(values[120:152], 32)
    if not length_bytes:
        return b""
    length = int.from_bytes(length_bytes, "big")
    if not 0 < length <= MAX_NAI_METADATA:
        return b""
    need = 152 + length * 8
    if len(values) < need:
        return b""
    payload = _lsb_pack(values[152:need], length * 8)
    if signature.endswith("comp"):
        return _gunzip_limited(payload)
    return payload


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #

MAX_IMAGE_BYTES = 64 * 1024 * 1024


def parse_image(path) -> dict:
    """解析图片元数据，返回 标准结构。永不抛异常，失败返回 ok=False。"""
    result = _empty()
    try:
        p = Path(path)
        if p.stat().st_size > MAX_IMAGE_BYTES:
            result["warnings"].append("too_large")
            return result
        data = p.read_bytes()
    except Exception as error:  # noqa: BLE001 - 对外契约要求绝不抛
        result["warnings"].append("read_failed:%s" % type(error).__name__)
        return result

    return parse_bytes(data)


def parse_bytes(data: bytes) -> dict:
    """临时查看直接解析内存中的图片。"""
    result = _empty()
    if not data:
        _warn(result, "empty_file")
        return result

    try:
        result["size"] = _image_size(data)
    except Exception as error:  # noqa: BLE001
        _warn(result, "size_failed:%s" % type(error).__name__)

    text = parse_png_text(data)
    if text is None:
        kind = sniff_ext(data)
        comment = ""
        try:
            if kind == "jpg":
                comment = _jpeg_user_comment(data)
            elif kind == "webp":
                comment = _webp_user_comment(data)
        except Exception as error:  # noqa: BLE001
            _warn(result, "exif_failed:%s" % type(error).__name__)
        text = {"prompt": "", "workflow": "", "parameters": comment,
                "Comment": "", "Description": "", "Software": "", "Source": "", "Title": ""}
    elif not any(text.values()):
        _warn(result, "no_text_chunk")

    prompt_text = text.get("prompt") or ""
    workflow_text = text.get("workflow") or ""
    params_text = text.get("parameters") or ""

    def _accept(parsed):
        merged = _empty()
        merged.update(parsed)
        merged["warnings"] = result["warnings"]
        if merged["size"] == [0, 0]:
            merged["size"] = result["size"]
        merged["ok"] = True
        return merged

    # NovelAI V4/V5：Comment JSON（Software 为 NovelAI 或字段形态匹配）
    comment_text = text.get("Comment") or (params_text if not params_text.lstrip().startswith("Steps:") else "")
    if comment_text:
        try:
            parsed = parse_nai_json(comment_text)
        except Exception as error:  # noqa: BLE001
            parsed = None
            _warn(result, "nai_parse_failed:%s" % type(error).__name__)
        if parsed:
            return _accept(parsed)

    if prompt_text or workflow_text:
        try:
            if _parse_comfy(prompt_text, workflow_text, result):
                return result
        except Exception as error:  # noqa: BLE001
            _warn(result, "comfy_parse_failed:%s" % type(error).__name__)

    if params_text and params_text.lstrip().startswith("{"):
        try:
            parsed = parse_swarmui(params_text)
            if parsed:
                return _accept(parsed)
        except (ValueError, TypeError, OverflowError, RecursionError) as error:
            _warn(result, "swarmui_parse_failed:%s" % type(error).__name__)

    if params_text:
        try:
            parsed = parse_a1111(params_text)
        except Exception as error:  # noqa: BLE001
            parsed = None
            _warn(result, "a1111_parse_failed:%s" % type(error).__name__)
        if parsed:
            return _accept(parsed)
        _warn(result, "a1111_unmatched")

    if text is not None and len(data) > 8 and bytes(data[:8]) == _PNG_SIG:
        try:
            hidden = _stealth_bytes(data)
        except Exception as error:  # noqa: BLE001
            hidden = b""
            _warn(result, "stealth_failed:%s" % type(error).__name__)
        if hidden:
            try:
                parsed = parse_nai_json(hidden)
            except Exception:  # noqa: BLE001
                parsed = None
            if not parsed:
                try:
                    parsed = parse_a1111(hidden.decode("utf-8", "replace"))
                except Exception:  # noqa: BLE001
                    parsed = None
            if parsed:
                return _accept(parsed)

    if result["source"] == "none":
        _warn(result, "no_metadata")
    result["ok"] = result["source"] != "none"
    return result
