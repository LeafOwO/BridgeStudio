"""元数据抽取与解析：PNG / JPEG / WebP → 统一结构 + 分类。

纯标准库（JPEG/WebP 的 EXIF 分支才用 PIL），不依赖 ComfyUI，方便离线测试。
支持三种来源，优先级从高到低：
  1. A1111 `parameters` 文本（PNG tEXt / JPEG EXIF UserComment / WebP EXIF）
  2. ComfyUI `prompt`（API 图，节点 inputs 里带链接）
  3. ComfyUI `workflow`（UI 图，靠 widgets_values + links 还原）
"""

from __future__ import annotations

import ast
import json
import math
import os
import re
import struct
import zlib
from typing import Any

# <lora:name:0.8> / <lora:name:0.8:0.6> / <lyco:name:0.5>
LORA_TAG_RE = re.compile(
    r"<(?:lora|lyco|lora-script|hypernet)[:\-]([^:>]+)(?::([-+]?\d*\.?\d+))?(?::([-+]?\d*\.?\d+))?>",
    re.I,
)
TEXT_FIELDS = ("populated_text", "text", "string", "value", "text_g", "text_l",
               "clip_l", "clip_g", "t5xxl", "prompt", "caption", "positive")
LORA_CLASS_HINTS = ("lora", "lyco", "adapter")
# 提示词编辑器类节点（WeiLinPromptUI 等）：实际生效文本在 positive；temp_str 是
# 编辑器 token 缓存，可能还停在上一次的草稿上，只能在没有 positive 时兜底。
PROMPT_UI_CLASS_HINTS = ("promptui", "prompt_ui", "提示词")
SAMPLER_TYPES = {"KSampler", "KSamplerAdvanced", "SamplerCustom", "SamplerCustomAdvanced",
                 "KSampler (Efficient)", "KSampler Adv. (Efficient)", "SamplerCustomSDXLV2"}


def _is_sampler(ctype: str) -> bool:
    """含第三方封装（XB_ROCmKSampler 等），但排除 KSamplerSelect 这类选择器。"""
    if ctype in SAMPLER_TYPES:
        return True
    low = (ctype or "").lower()
    if "select" in low:
        return False
    return low.endswith("ksampler")
MODEL_LOADER_HINTS = ("UNETLoader", "CheckpointLoader", "UnetLoaderGGUF", "DiffusionModelLoader")
KEY_RE = re.compile(r"\s*([A-Za-z][A-Za-z0-9 _/\-]*):\s*")

# UI workflow 里 widgets_values 的顺序（只收常用的，未收录的类直接跳过）
WIDGET_SCHEMAS: dict[str, list[str]] = {
    "KSampler": ["seed", "control_after_generate", "steps", "cfg", "sampler_name", "scheduler", "denoise"],
    "KSamplerAdvanced": ["add_noise", "noise_seed", "control_after_generate", "steps", "cfg",
                          "sampler_name", "scheduler", "start_at_step", "end_at_step",
                          "return_with_leftover_noise"],
    "CLIPTextEncode": ["text"],
    "CLIPTextEncodeSDXL": ["width", "height", "crop_w", "crop_h", "target_width", "target_height", "text_g", "text_l"],
    "CLIPTextEncodeFlux": ["clip_l", "t5xxl"],
    "CLIPTextEncodeSD3": ["clip_l", "clip_g", "t5xxl"],
    # widgets_values: [positive, auto_random, temp_str, random_template, 打开编辑器]
    "WeiLinPromptUIWithoutLora": ["positive", "__auto_random", "temp_str", "random_template", "__open_editor"],
    "BasicGuider": [],
    "BasicScheduler": ["scheduler", "steps", "denoise"],
    "RandomNoise": ["noise_seed", "control_after_generate"],
    "SamplerCustomAdvanced": [],
    "SamplerCustom": [],
    "KSamplerSelect": ["sampler_name"],
    "Seed (rgthree)": ["seed"],
    "SeedNode": ["seed", "control_after_generate"],
    "PrimitiveStringMultiline": ["value"],
    "PrimitiveString": ["value"],
    "String Literal": ["string"],
    "JoinStringMulti": ["inputcount", "delimiter", "return_list"],
    "JoinStrings": ["delimiter"],
    "UNETLoader": ["unet_name", "weight_dtype"],
    "CheckpointLoaderSimple": ["ckpt_name"],
    "CheckpointLoader": ["config_name", "ckpt_name"],
    "LoraLoader": ["lora_name", "strength_model", "strength_clip"],
    "LoraLoaderModelOnly": ["lora_name", "strength_model"],
    "Lora Loader (LoraManager)": ["__lm_meta", "text"],
    "CLIPLoader": ["clip_name", "type", "device"],
    "VAELoader": ["vae_name"],
    "EmptyLatentImage": ["width", "height", "batch_size"],
    "EmptySD3LatentImage": ["width", "height", "batch_size"],
    "ResolutionSelector": ["aspect_ratio", "megapixels", "multiple"],
    "LatentUpscaleBy": ["upscale_method", "scale_by"],
    "SaveImage": ["filename_prefix"],
}

FAMILY_RULES = (
    ("krea", "Krea 2"),
    ("moss", "MOSS-Image"),
    ("anima", "Anima DiT"),
    ("flux", "Flux"),
    ("qwen", "Qwen-Image"),
    ("illustrious", "Illustrious"),
    ("noob", "Illustrious"),
    ("pony", "Pony"),
    ("sd_xl", "SDXL"),
    ("sdxl", "SDXL"),
    ("sd15", "SD 1.5"),
    ("v1-5", "SD 1.5"),
)

MODEL_EXTS = (".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf")


def strip_model_ext(name: str) -> str:
    """只剥真正的模型扩展名：`Hybrid Style.FOza`、`-AURORAL-1.1` 里的点不能动。"""
    low = name.lower()
    for ext in MODEL_EXTS:
        if low.endswith(ext):
            return name[: -len(ext)]
    return name


def _lora_key(name: str) -> str:
    """去重键：统一斜杠、去扩展名、小写；保留子目录，避免不同目录同名被合并。"""
    return strip_model_ext((name or "").strip().replace("\\", "/").lstrip("./")).lower()

CLIP_TYPE_FAMILY = {
    "krea2": "Krea 2",
    "moss_image": "MOSS-Image",
    "flux": "Flux",
    "flux2": "Flux",
    "qwen_image": "Qwen-Image",
    "stable_diffusion": "SD/SDXL",
    "sd3": "SD3",
}


# ---------------------------------------------------------------- 小工具

def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    """整数原值保留：seed 常常超过 2^53，先 float 再 int 会丢精度。"""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"[-+]?\d+", value.strip()):
        return int(value.strip())
    n = _num(value)
    return int(n) if n is not None else None


def _is_link(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and isinstance(value[0], str)
        and isinstance(value[1], int)
    )


def _load_json(value: Any) -> dict | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = _decode_text(bytes(value))
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        obj = json.loads(value)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _decode_text(blob: bytes) -> str:
    if b"\x00" in blob[:64]:
        try:
            return blob.decode("utf-16-le").strip("\x00")
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8", "latin1"):
        try:
            return blob.decode(enc)
        except UnicodeDecodeError:
            continue
    return blob.decode("latin1", "replace")


def _strip_lora_tags(text: str) -> str:
    # 以 { 或 [ 开头的 JSON 提示词（结构化布局、已知/未知 JSON）一律原样保留：
    # 不做空白归一或 LoRA 标签剥离，也不递归解析，避免深层 JSON 触发 RecursionError。
    raw = str(text or "")
    if raw.lstrip().startswith(("{", "[")):
        return raw.strip()
    cleaned = re.sub(r"[ \t]+", " ", LORA_TAG_RE.sub(" ", raw))
    cleaned = re.sub(r"^[\s,;:\-]+", "", cleaned)
    return cleaned.strip(" ,;\n")


def _unescape_text(text: str) -> str:
    """部分插件把换行存成字面量 \\n，展示前还原（不动普通反斜杠路径）。"""
    return re.sub(r"\\(n|t|r|\"|\\\\)", lambda m: {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\\\": "\\"}[m.group(1)], text)


def _parse_lora_tags(text: str) -> list[dict[str, Any]]:
    out = []
    for name, w1, w2 in LORA_TAG_RE.findall(text or ""):
        name = name.strip()
        if not name:
            continue
        out.append({
            "name": name,
            "model_weight": _num(w1),
            "clip_weight": _num(w2) if w2 not in (None, "") else _num(w1),
            "origin": "tag",
        })
    return out


# ---------------------------------------------------------------- 容器读取

MAX_PNG_TEXT_BYTES = 16 * 1024 * 1024


def _decompress_limited(blob: bytes, limit: int = MAX_PNG_TEXT_BYTES) -> bytes:
    """压缩文本块解压设上限，防 zTXt/iTXt 炸弹。"""
    try:
        decompressor = zlib.decompressobj()
        out = decompressor.decompress(blob, limit + 1)
        if len(out) > limit or decompressor.unconsumed_tail:
            return b""
        return out
    except zlib.error:
        return b""


def _text_total(out: dict[str, str]) -> int:
    return sum(len(value) for value in out.values())


def _apply_png_text_chunk(ctype: bytes, chunk: bytes, out: dict[str, str], budget=None) -> None:
    """解压/解码单个文本块；共享 budget=[剩余字节]，重复同名块同样计费。"""
    if budget is None:
        budget = [MAX_PNG_TEXT_BYTES]
    if budget[0] <= 0:
        return
    if ctype == b"tEXt":
        key, _, raw = chunk.partition(b"\x00")
    elif ctype == b"iTXt":
        # keyword\0 compflag(1) compmethod(1) langtag\0 transkeyword\0 text
        key, _, rest = chunk.partition(b"\x00")
        if len(rest) < 2:
            return
        comp_flag = rest[0:1]
        rest = rest[2:]
        try:
            _, rest = rest.split(b"\x00", 1)
            _, val = rest.split(b"\x00", 1)
        except ValueError:
            val = rest
        raw = _decompress_limited(val, budget[0]) if comp_flag == b"\x01" else val
    elif ctype == b"zTXt":
        key, _, rest = chunk.partition(b"\x00")
        if len(rest) < 2:
            return
        raw = _decompress_limited(rest[1:], budget[0])
    else:
        return
    if len(raw) > budget[0]:
        return
    budget[0] -= len(raw)
    out[key.decode("latin1")] = _decode_text(raw)


def read_png_text(data: bytes) -> dict[str, str]:
    out: dict[str, str] = {}
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return out
    i = 8
    budget = [MAX_PNG_TEXT_BYTES]
    chunks = 0
    while i + 12 <= len(data) and budget[0] > 0 and chunks < 4096:
        chunks += 1
        length = struct.unpack(">I", data[i:i + 4])[0]
        if length > 32 * 1024 * 1024:
            break
        ctype = data[i + 4:i + 8]
        chunk = data[i + 8:i + 8 + length]
        try:
            _apply_png_text_chunk(ctype, chunk, out, budget)
        except Exception:  # 坏块不影响其余元数据
            pass
        i += 12 + length
    return out


def read_png_text_file(path: str) -> dict[str, str]:
    """流式扫 PNG 块：跳过 IDAT，tEXt 落在 IDAT 之后也能读到。"""
    out: dict[str, str] = {}
    budget = [MAX_PNG_TEXT_BYTES]
    chunks = 0
    with open(path, "rb") as fh:
        if fh.read(8) != b"\x89PNG\r\n\x1a\n":
            return out
        while budget[0] > 0 and chunks < 4096:
            chunks += 1
            head = fh.read(8)
            if len(head) < 8:
                break
            length = struct.unpack(">I", head[:4])[0]
            ctype = head[4:8]
            if ctype == b"IEND":
                break
            if ctype in (b"IDAT", b"fdAT"):
                fh.seek(length + 4, 1)
                continue
            if length > 32 * 1024 * 1024:  # 单块上限，防超大 tEXt 撑爆内存
                fh.seek(length + 4, 1)
                continue
            chunk = fh.read(length)
            fh.seek(4, 1)  # CRC
            if ctype in (b"tEXt", b"iTXt", b"zTXt"):
                try:
                    _apply_png_text_chunk(ctype, chunk, out, budget)
                except Exception:
                    pass
    return out


def png_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    w, h = struct.unpack(">II", data[16:24])
    return int(w), int(h)


def _clean_payload(text: str) -> str:
    """去掉 EXIF/XMP 解码后开头粘连的二进制垃圾，从第一段可读字符开始。"""
    match = re.search(r"[\x20-\x7e\u4e00-\u9fff]{8,}", text)
    if not match:
        return text.strip()
    start = match.start()
    # 尽量把紧贴着的 ASCII 关键字一起带上（如 "Negative prompt:" 之前的内容）
    return text[start:].strip("\x00\x01\x02\x03\x04\x05\x06\x07\x08\t\n\v\f\r\x0e\x0f\x10 ")


def _decode_user_comment(raw: bytes) -> str:
    """EXIF UserComment 有 8 字节字符集头，按头解码才能去干净前缀。"""
    if raw.startswith(b"UNICODE\x00"):
        body = raw[8:]
        if body[:2] == b"\xfe\xff":
            return body[2:].decode("utf-16-be", "ignore").strip("\x00").lstrip("\ufeff")
        text = body.decode("utf-16-le", "ignore").strip("\x00").lstrip("\ufeff")
        if "Negative prompt:" in text or re.search(r"\nSteps:\s*\d", text) or re.search(r"Steps:\s*\d", text):
            return text
        # 有写入方（如 ComfyUI-Lora-Manager）用无 BOM 的 UTF-16BE，LE 解出来是乱码，回退再试
        alt = body.decode("utf-16-be", "ignore").strip("\x00").lstrip("\ufeff")
        return alt if "Negative prompt:" in alt or re.search(r"Steps:\s*\d", alt) else text
    if raw.startswith(b"ASCII\x00\x00\x00"):
        return raw[8:].decode("utf-8", "ignore").strip("\x00").lstrip("\ufeff")
    if raw.startswith(b"JIS\x00\x00\x00\x00\x00"):
        return raw[8:].decode("shift_jis", "ignore").strip("\x00").lstrip("\ufeff")
    return _decode_text(raw).lstrip("\ufeff")


def _extract_a1111_blob(text: str) -> str:
    """从混杂字节里截出 A1111 参数串：以 Negative prompt/Steps 为锚点向前回退到控制字符。"""
    neg_idx = text.find("Negative prompt:")
    steps = re.search(r"\nSteps:\s*\d[^\n]*", text)
    if neg_idx < 0 and not steps:
        return ""
    anchor = neg_idx if neg_idx >= 0 else steps.start()
    controls = "\x00\x01\x02\x03\x04\x05\x06\x07\x08\x0b\x0c\x0e\x0f\x10\x11\x12\x13\x14\x15\x16\x17\x18\x19\x1a\x1b\x1c\x1d\x1e\x1f"
    start = anchor
    while start > 0 and text[start - 1] not in controls:
        start -= 1
    end = steps.end() if steps else len(text)
    value = text[start:end].strip(controls + " \t")
    # 只吃掉后面紧跟 NUL 的 EXIF 头碎片，避免误伤以 "jpeg"/"exif" 开头的真实提示词
    return re.sub(r"^(?:(?:UNICODE|ASCII|JIS|Exif|Ejpeg|JFIF)(?:\s*\x00)+\s*)+", "", value, flags=re.I)


def _sniff_blob(blob: bytes) -> dict[str, str]:
    """从 EXIF / XMP 原始字节里嗅出 JSON 或 A1111 参数串。"""
    out: dict[str, str] = {}
    text = _decode_text(blob)
    decoder = json.JSONDecoder()
    attempts = 0
    for match in re.finditer(r'\{\s*"(?:prompt|workflow|nodes|sui_image_params)"', text):
        attempts += 1
        if attempts > 32:
            break
        try:
            obj, _ = decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        if isinstance(obj, dict):
            if "sui_image_params" in obj:
                out.setdefault("parameters", json.dumps(obj, ensure_ascii=False))
            elif isinstance(obj.get("prompt"), (dict, str)):
                out.setdefault("prompt", obj["prompt"] if isinstance(obj["prompt"], str) else json.dumps(obj["prompt"], ensure_ascii=False))
            elif "nodes" in obj:
                out.setdefault("workflow", json.dumps(obj, ensure_ascii=False))
    if "Negative prompt:" in text or re.search(r"\nSteps:\s*\d", text):
        cleaned = _extract_a1111_blob(text).lstrip("\ufeff")
        if cleaned:
            out.setdefault("parameters", cleaned)
    return out


def read_generic_text(path: str) -> dict[str, str]:
    """JPEG / WebP：PIL 读 info + EXIF，嗅探元数据。"""
    out: dict[str, str] = {}
    try:
        from PIL import Image
    except ImportError:
        return out
    try:
        with Image.open(path) as im:
            info = dict(im.info)
            size = im.size
            comment = xmp = None
            try:
                exif = im.getexif()
                comment = exif.get(0x9286)  # UserComment
                xmp = exif.get(0x02BC)      # XMP
            except Exception:
                pass
    except Exception:
        return out
    for blob in (comment, xmp):
        if isinstance(blob, bytes):
            text = _decode_user_comment(blob) if blob is comment else _decode_text(blob)
            match = re.search(r"Negative prompt:|\nSteps:\s*\d", text)
            if match:
                out.setdefault("parameters", _extract_a1111_blob(text))
            for k, v in _sniff_blob(blob).items():
                out.setdefault(k, v)
    for key, value in info.items():
        if not isinstance(value, (str, bytes)):
            continue
        lk = key.lower()
        if lk in ("parameters", "comment", "description", "prompt", "workflow"):
            out.setdefault("parameters" if lk in ("parameters", "comment", "description") else lk,
                           value if isinstance(value, str) else _decode_text(value))
    for key in ("exif", "xmp", "xml:com.adobe.xmp"):
        blob = info.get(key)
        if isinstance(blob, bytes):
            for k, v in _sniff_blob(blob).items():
                out.setdefault(k, v)
    out.setdefault("__size__", f"{size[0]}x{size[1]}")
    return out


def load_metadata(path: str) -> tuple[dict[str, str], tuple[int, int] | None]:
    """返回 (元数据键值, 图像尺寸)。PNG 走流式扫块，不整块读入内存。"""
    with open(path, "rb") as fh:
        head = fh.read(33)
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return read_png_text_file(path), png_size(head)
    meta = read_generic_text(path)
    size = None
    if "__size__" in meta:
        w, h = meta.pop("__size__").split("x")
        size = (int(w), int(h))
    return meta, size


# ---------------------------------------------------------------- A1111

def _parse_kv(line: str) -> dict[str, str]:
    """单次线性扫描（旧版每字符切片，长 settings 行会 O(n²) 卡住 worker）。"""
    out: dict[str, str] = {}
    if len(line) > 200_000:
        line = line[:200_000]
    i, n = 0, len(line)
    while i < n:
        m = KEY_RE.match(line, i)
        if not m:
            nxt = line.find(", ", i)
            if nxt < 0:
                break
            i = nxt + 2
            continue
        key = m.group(1).strip()
        i = m.end()
        if i < n and line[i] == '"':
            j = line.find('"', i + 1)
            val = line[i + 1:j if j > 0 else n]
            i = (j + 1) if j > 0 else n
        else:
            j = line.find(",", i)
            val = line[i:j if j > 0 else n]
            i = (j + 1) if j > 0 else n
        out[key] = val.strip()
    return out


def parse_a1111(text: str) -> dict[str, Any]:
    raw = (text or "").replace("\r\n", "\n").strip("\n")
    if len(raw) > 8 * 1024 * 1024:
        raw = raw[:8 * 1024 * 1024]
    lines = raw.split("\n")
    settings_idx = None
    for i in range(len(lines) - 1, -1, -1):
        if re.match(r"^\s*Steps:\s*\d", lines[i]):
            settings_idx = i
            break
    body = "\n".join(lines[:settings_idx] if settings_idx is not None else lines)
    settings_line = lines[settings_idx] if settings_idx is not None else ""
    settings_line = settings_line[:200_000]

    negative = ""
    m = re.search(r"^Negative prompt:", body, re.M)
    if m:
        negative = body[m.end():].lstrip(" :\n")
        body = body[:m.start()]
    positive = body.strip("\n")

    settings = _parse_kv(settings_line)
    loras = _parse_lora_tags(positive) + _parse_lora_tags(negative)
    extra_models: list[str] = []

    # Lora hashes: "a: 1234abc, b: 5678def"（只有名字没有权重）
    hashes = settings.get("Lora hashes") or ""
    for part in hashes.split(","):
        name, _, digest = part.strip().partition(":")
        if name.strip() and not any(l["name"].lower() == name.strip().lower() for l in loras):
            loras.append({"name": name.strip(), "model_weight": None, "clip_weight": None, "origin": "hash", "hash": digest.strip()})

    # Civitai resources 的 JSON 带逗号，单独抓
    for match in re.finditer(r'Civitai resources:\s*(\[.*?\])(?=,\s*[A-Z][A-Za-z ]+:|$)', settings_line):
        try:
            resources = json.loads(match.group(1))
        except ValueError:
            continue
        for item in resources:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("type") or "").lower()
            name = item.get("modelName") or item.get("modelVersionName") or ""
            weight = _num(item.get("weight"))
            if not name:
                continue
            if kind in ("lora", "locon", "lycoris", "dora", "loha", ""):
                if not any(l["name"].lower() == str(name).lower() for l in loras):
                    loras.append({"name": str(name), "model_weight": weight, "clip_weight": weight, "origin": "civitai"})
            elif kind in ("checkpoint", "model", "unet"):
                extra_models.append(str(name))

    size = settings.get("Size") or ""
    width = height = None
    if re.match(r"^\d+x\d+$", size):
        width, height = (int(x) for x in size.split("x"))

    models: list[str] = []
    for name in [x.strip() for x in (settings.get("Model") or "").split(",") if x.strip()] + extra_models:
        if name not in models:
            models.append(name)

    return {
        "source": "a1111",
        "positive": positive.strip(),
        "negative": negative.strip(),
        "negative_zeroed": False,
        "negative_note": "text",
        "loras": loras,
        "settings": {
            "seed": _int(settings.get("Seed")),
            "steps": _int(settings.get("Steps")),
            "cfg": _num(settings.get("CFG scale")),
            "sampler": settings.get("Sampler") or None,
            "scheduler": settings.get("Schedule type") or None,
            "denoise": _num(settings.get("Denoising strength")),
            "start_at_step": None,
            "end_at_step": None,
            "width": width,
            "height": height,
        },
        "models": models,
        "clips": [],
        "vaes": [x.strip() for x in (settings.get("VAE") or "").split(",") if x.strip()],
        "samplers": [],
        "notes": ["来源：A1111 parameters 文本"],
        "raw_settings": settings,
        "other_loras": [],
    }


# ---------------------------------------------------------------- SwarmUI / MooshieUI

def _swarmui_loras(raw: Any) -> list[dict[str, Any]]:
    """SwarmUI 的 loras 字段："name:w1:w2, name:w, name"。"""
    if not isinstance(raw, str):
        return []
    out: list[dict[str, Any]] = []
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
        model_weight = _num(weights[0]) if weights else 1.0
        clip_weight = _num(weights[1]) if len(weights) > 1 else model_weight
        out.append({"name": name, "model_weight": model_weight, "clip_weight": clip_weight,
                    "origin": "swarmui"})
    return out


def parse_swarmui(obj: dict) -> dict[str, Any] | None:
    """SwarmUI / MooshieUI：parameters chunk 是 {"sui_image_params": {...}} 的 JSON。"""
    params = obj.get("sui_image_params")
    if not isinstance(params, dict):
        return None
    positive = params.get("prompt") if isinstance(params.get("prompt"), str) else ""
    negative = params.get("negativeprompt") or params.get("negative_prompt") or ""
    negative = negative if isinstance(negative, str) else ""
    model = params.get("model") if isinstance(params.get("model"), str) else ""
    vae = params.get("vae") if isinstance(params.get("vae"), str) else ""
    mode = params.get("generationmode") if isinstance(params.get("generationmode"), str) else "txt2img"
    return {
        "source": "swarmui",
        "positive": positive.strip(),
        "negative": negative.strip(),
        "negative_zeroed": not negative.strip(),
        "negative_note": "text" if negative.strip() else "no_negative",
        "loras": _swarmui_loras(params.get("loras")),
        "settings": {
            "seed": _int(params.get("seed")),
            "steps": _int(params.get("steps")),
            "cfg": _num(params.get("cfgscale", params.get("cfg"))),
            "sampler": params.get("sampler") or None,
            "scheduler": params.get("scheduler") or None,
            "denoise": _num(params.get("initimagecreativity")),
            "start_at_step": None,
            "end_at_step": None,
            "width": _int(params.get("width")),
            "height": _int(params.get("height")),
        },
        "models": [model] if model else [],
        "clips": [],
        "vaes": [vae] if vae else [],
        "samplers": [],
        "notes": [f"来源：SwarmUI/MooshieUI JSON（{mode}）"],
        # 只留扁平字段，嵌套的 controlnet 配置不进表格
        "raw_settings": {k: v for k, v in params.items() if isinstance(v, (str, int, float))},
        "other_loras": [],
    }


# ---------------------------------------------------------------- ComfyUI API 图

def _consumers(nodes: dict[str, dict]) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {}
    for nid, node in nodes.items():
        for name, val in (node.get("inputs") or {}).items():
            if _is_link(val):
                out.setdefault(val[0], []).append((nid, name))
    return out


def _distance_to(nodes: dict[str, dict], consumers: dict[str, list[tuple[str, str]]], start: str,
                 hints: tuple[str, ...]) -> int:
    """从采样器出发向下游走，到第一个类名含 hints 的节点要几步（到不了算无穷大）。"""
    seen = {start}
    from collections import deque
    frontier = deque([(start, 0)])
    best = 10 ** 6
    while frontier:
        nid, dist = frontier.popleft()
        for cid, _ in consumers.get(nid, []):
            if cid in seen:
                continue
            seen.add(cid)
            node = nodes.get(cid) or {}
            ctype = node.get("class_type", "").lower()
            if any(h in ctype for h in hints):
                best = min(best, dist + 1)
                continue
            frontier.append((cid, dist + 1))
    return best


def _resolve(nodes: dict[str, dict], value: Any, fields: tuple[str, ...], depth: int = 0) -> Any:
    if not _is_link(value):
        return value
    if depth > 8:
        return None
    node = nodes.get(value[0]) or {}
    ins = node.get("inputs") or {}
    for key in fields:
        if key in ins:
            return _resolve(nodes, ins[key], fields, depth + 1)
    return None


def _is_prompt_ui(ctype: str) -> bool:
    low = (ctype or "").lower()
    return any(h in low for h in PROMPT_UI_CLASS_HINTS)


def _tokens_to_text(raw: Any) -> str:
    """WeiLinPromptUI 的 temp_str 是 token 数组 JSON，按序还原成一句话。"""
    if not isinstance(raw, str):
        return ""
    raw = raw.strip()
    if not raw.startswith("["):
        return ""
    try:
        tokens = json.loads(raw)
    except ValueError:
        return ""
    if not isinstance(tokens, list):
        return ""
    parts: list[str] = []
    for tok in tokens:
        piece = tok.get("text") if isinstance(tok, dict) else None
        piece = piece.strip() if isinstance(piece, str) else ""
        if not piece:
            continue
        if parts and piece[0] not in ",.;:!?)]}，。；：！？）】":
            parts.append(" ")
        parts.append(piece)
    return "".join(parts).strip()


def _text_part_keys(ins: dict) -> list[str]:
    """拼接/多行文本节点的分段键：text_1 / text1 / string_2 / text_a..text_z。"""
    numbered: list[tuple[int, str]] = []
    lettered: list[tuple[str, str]] = []
    for key in ins:
        match = re.match(r"^(?:string|text)[_\-]?(\d+)$", key, re.I)
        if match:
            numbered.append((int(match.group(1)), key))
            continue
        match = re.match(r"^(?:string|text)[_\-]?([a-z])$", key, re.I)
        if match:
            lettered.append((match.group(1).lower(), key))
    return [k for _, k in sorted(numbered)] + [k for _, k in sorted(lettered)]


# ---- 提示词文本 / 结构化 JSON 识别 ----

PROMPT_JSON_GEOMETRY_KEYS = ("bbox", "box", "bounds", "bounding_box", "rect", "xyxy",
                             "src_bbox", "tgt_bbox", "coordinates")
PROMPT_JSON_LAYOUT_ITEM_KEYS = ("label", "bbox", "text", "tags", "palette", "type", "desc",
                                "color_palette", "from", "src_bbox", "tgt_bbox")
POSITIVE_WRAPPER_KEYS = ("positive_full", "positive", "positive_prompt")
NEGATIVE_WRAPPER_KEYS = ("negative_full", "negative", "negative_prompt", "neg")
GENERIC_WRAPPER_KEYS = ("prompt", "text", "caption", "caption_text", "description", "content", "instruction")
GENERIC_TEXT_KEYS = {
    "populated_text", "text", "string", "value", "text_g", "text_l", "clip_l", "clip_g", "t5xxl",
    "prompt", "caption", "caption_text", "text_input", "user_text", "prompt_text",
    "textbox", "text_box", "main", "supplement", "instruction", "description", "content",
}
POSITIVE_TEXT_KEYS = {"positive", "positive_prompt", "positive_full"}
NEGATIVE_TEXT_KEYS = {"negative", "negative_prompt", "negative_full", "neg"}


def _has_geometry(item: Any) -> bool:
    return isinstance(item, dict) and any(k in item for k in PROMPT_JSON_GEOMETRY_KEYS)


def _is_structured_prompt_obj(obj: Any) -> bool:
    """JSON 对象/数组本身是否为结构化提示词（布局/bbox/行表），而不是文本外壳。"""
    if isinstance(obj, list):
        return any(_has_geometry(it) for it in obj if isinstance(it, dict))
    if not isinstance(obj, dict):
        return False
    # MOSS-Image（编译 abs_centralized/yxyx 或草稿 abs/xyxy）与 Ideogram 4 的 Caption JSON
    if any(k in obj for k in ("bbox_coord_space", "bbox_format", "compositional_deconstruction")):
        return True
    if "style_description" in obj and "high_level_description" in obj:
        return True
    if "version" in obj and "width" in obj and "height" in obj and isinstance(obj.get("items"), list):
        return True                                    # MOSS Layout Editor 的 layout_state
    summary, items = obj.get("summary"), obj.get("items")
    if isinstance(items, list):
        if any(_has_geometry(it) for it in items if isinstance(it, dict)):
            return True
        if isinstance(summary, dict) and any(
                isinstance(it, dict) and any(k in it for k in PROMPT_JSON_LAYOUT_ITEM_KEYS) for it in items):
            return True
        if items and "width" in obj and "height" in obj:
            return True
    for key in ("elements", "regions", "boxes", "objects", "rows"):
        value = obj.get(key)
        if isinstance(value, list) and any(_has_geometry(it) for it in value if isinstance(it, dict)):
            return True
    return False


def _looks_like_structured_prompt(text: str) -> bool:
    raw = (text or "").strip()
    if not raw or raw[0] not in "{[":
        return False
    try:
        obj = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return False
    return _is_structured_prompt_obj(obj)


def _legacy_json_caption_text(obj: dict) -> str:
    """旧版 summary/items 纯 caption 外壳（没有 bbox/label 等结构字段）的展平。"""
    parts: list[str] = []
    summary = obj.get("summary")
    if isinstance(summary, dict):
        meta = summary.get("meta")
        if isinstance(meta, list):
            parts += [m.strip() for m in meta if isinstance(m, str) and m.strip()]
        caption = summary.get("caption")
        if isinstance(caption, str) and caption.strip():
            parts.append(caption.strip())
    items = obj.get("items")
    if isinstance(items, list):
        for item in items:
            caption = item.get("caption") if isinstance(item, dict) else None
            if isinstance(caption, str) and caption.strip():
                parts.append(caption.strip())
    return ", ".join(dict.fromkeys(parts))


def _compact_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _json_arg(value: Any) -> Any:
    if isinstance(value, str) and value.strip().startswith(("{", "[")):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return None
    return value


def _json_list(value: Any) -> list:
    parsed = _json_arg(value)
    return parsed if isinstance(parsed, list) else []


def _palette_upper(colors: Any) -> list[str]:
    if isinstance(colors, dict):
        colors = colors.values()
    if not isinstance(colors, list):
        return []
    return [str(c).upper() for c in colors if isinstance(c, str) and c.strip()]


def _nested_prompt_text(value: Any, role: str, depth: int = 0) -> str:
    if isinstance(value, (dict, list)):
        if _is_structured_prompt_obj(value):
            return _compact_json(value)
        return ""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if text.startswith(("{", "[")) and depth < 4:
        inner = _json_prompt_text(text, role=role, depth=depth + 1)
        if inner:
            return inner
    return text


def _json_prompt_text(raw: str, role: str = "positive", depth: int = 0) -> str:
    """JSON 文本 → 提示词正文。

    - 结构化提示词（MOSS/Ideogram/FLUX 3 等布局、bbox、行表）原样保留，不展平；
    - 文本外壳 JSON（Anima positive_full、composer 等）按角色取正文（negative 取 negative）；
    - 认不出的 JSON 原样保留，不能静默丢。
    """
    text = (raw or "").strip()
    if not text:
        return ""
    try:
        obj = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        return text
    if not isinstance(obj, dict):
        return text
    if _is_structured_prompt_obj(obj):
        return text
    keys = NEGATIVE_WRAPPER_KEYS if role == "negative" else POSITIVE_WRAPPER_KEYS
    for key in keys:
        if key in obj:
            chunk = _nested_prompt_text(obj.get(key), role, depth)
            if chunk:
                return chunk
    if role == "positive":
        legacy = _legacy_json_caption_text(obj)
        if legacy:
            return legacy
    for key in GENERIC_WRAPPER_KEYS:
        if key in obj:
            chunk = _nested_prompt_text(obj.get(key), role, depth)
            if chunk:
                return chunk
    return text


def _prompt_input_kind(key: str, role: str) -> str:
    """输入键 → 'text'（普通文本字段）/ 'prompt_key'（插件提示词键）/ ''（忽略）。

    positive 链不吃 negative 字样字段，反之亦然，避免正负向串台。
    """
    low = key.lower()
    if role == "negative":
        if low in NEGATIVE_TEXT_KEYS:
            return "prompt_key"
        if low in POSITIVE_TEXT_KEYS:
            return ""
    else:
        if low in NEGATIVE_TEXT_KEYS:
            return ""
        if low in POSITIVE_TEXT_KEYS:
            return "prompt_key"
    if low in GENERIC_TEXT_KEYS:
        return "text"
    if "提示词" in key or re.search(r"(?i)(prompt|caption|instruction)", key):
        if role == "negative":
            if "positive" in low:
                return ""
        elif "negative" in low:
            return ""
        return "prompt_key"
    if low.endswith("_text") or low.startswith("text_"):
        return "text"
    return ""


# ---- bbox / 布局提示词节点的离线还原（节点输出不落在元数据里，只能从自身输入重建） ----

def _moss_bbox_from_draft(box: Any, width: int, height: int) -> list | None:
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    try:
        x1, y1, x2, y2 = (float(v) for v in box)
    except (TypeError, ValueError):
        return None
    if not (x1 < x2 and y1 < y2):
        return None
    hx, hy = width // 2, height // 2
    return [math.floor(round(y1, 9)) - hy, math.floor(round(x1, 9)) - hx,
            math.ceil(round(y2, 9)) - hy, math.ceil(round(x2, 9)) - hx]


def _moss_bbox_from_fraction(box: dict, width: int, height: int) -> list[int]:
    vals = []
    for key in ("x", "y", "w", "h"):
        try:
            vals.append(float(box.get(key, 0.0) or 0.0))
        except (TypeError, ValueError):
            vals.append(0.0)
    x, y, w, h = vals
    x1, x2 = sorted((x, x + w))
    y1, y2 = sorted((y, y + h))
    x1, y1, x2, y2 = (max(0.0, min(1.0, v)) for v in (x1, y1, x2, y2))
    hx, hy = width // 2, height // 2
    return [math.floor(round(y1 * height, 9)) - hy, math.floor(round(x1 * width, 9)) - hx,
            math.ceil(round(y2 * height, 9)) - hy, math.ceil(round(x2 * width, 9)) - hx]


def _str_list(value: Any) -> list[str]:
    if isinstance(value, str):
        parsed = _json_arg(value)
        value = parsed if isinstance(parsed, list) else re.split(r"[,\n]", value)
    if not isinstance(value, list):
        return []
    return [v.strip() for v in value if isinstance(v, str) and v.strip()]


def _moss_layout_from_state(state: Any) -> str:
    """MOSS_Layout_Editor 的 layout_state（abs/xyxy 草稿）→ 节点输出的 abs_centralized/yxyx JSON。"""
    obj = _json_arg(state)
    if not isinstance(obj, dict):
        return ""
    width, height = _int(obj.get("width")), _int(obj.get("height"))
    items = obj.get("items")
    if not width or not height or not isinstance(items, list):
        return ""
    extra = obj.get("summary_extra") if isinstance(obj.get("summary_extra"), dict) else {}
    summary: dict[str, Any] = {}
    for key in ("meta", "canvas"):
        if key in extra:
            summary[key] = extra[key]
    caption = obj.get("summary")
    if isinstance(caption, str):
        summary["caption"] = caption.strip()
    if "palette" in extra:
        summary["palette"] = extra["palette"]
    out_items = []
    for item in items:
        if not isinstance(item, dict):
            continue
        label = item.get("label") if item.get("label") in ("character", "object", "text") else "object"
        bbox = _moss_bbox_from_draft(item.get("bbox"), width, height)
        if bbox is None:
            continue
        entry: dict[str, Any] = {"label": label, "caption": str(item.get("caption") or "")}
        if label == "text":
            entry["text"] = str(item.get("text") or "")
        for key in ("tags", "palette"):
            if isinstance(item.get(key), list) and item[key]:
                entry[key] = item[key]
        entry["bbox"] = bbox
        out_items.append(entry)
    if not out_items:
        return ""
    return _compact_json({"summary": summary, "items": out_items,
                          "bbox_coord_space": "abs_centralized", "bbox_format": "yxyx"})


def _moss_layout_from_kj(ins: dict, nodes: dict[str, dict] | None = None, seen: set[str] | None = None,
                         depth: int = 0, flags: dict[str, bool] | None = None) -> str:
    width, height = _int(ins.get("width")) or 0, _int(ins.get("height")) or 0
    prompt = _input_text(nodes, ins.get("prompt"), seen=seen, depth=depth, flags=flags).strip()
    boxes = _json_list(ins.get("elements_data"))
    import_mode = str(ins.get("import_mode") or "when empty")
    imported = _json_arg(_input_text(nodes, ins.get("import_json"), seen=seen, depth=depth, flags=flags))
    if (isinstance(imported, dict) and isinstance(imported.get("items"), list)
            and (import_mode == "always" or not boxes) and _is_structured_prompt_obj(imported)):
        return _compact_json(imported)
    if not boxes or not width or not height:
        return prompt.strip()
    items = []
    for box in boxes:
        if not isinstance(box, dict) or box.get("nobbox"):
            continue
        btype = box.get("type")
        label = btype if btype in ("character", "object", "text") else "object"
        entry: dict[str, Any] = {"label": label, "caption": str(box.get("desc") or "")}
        if label == "text":
            entry["text"] = str(box.get("text") or "")
        tags = _str_list(box.get("tags"))
        if tags:
            entry["tags"] = tags
        palette = _str_list(box.get("palette"))
        if palette:
            entry["palette"] = palette
        entry["bbox"] = _moss_bbox_from_fraction(box, width, height)
        items.append(entry)
    if not items:
        return prompt.strip()
    summary: dict[str, Any] = {}
    meta = _str_list(ins.get("meta"))
    if meta:
        summary["meta"] = meta
    canvas = ins.get("canvas")
    if canvas in ("single", "multi_panel", "collage"):
        summary["canvas"] = canvas
    if prompt.strip():
        summary["caption"] = prompt.strip()
    palette = _str_list(ins.get("style_palette_data"))
    if palette:
        summary["palette"] = palette
    layout = {"summary": summary, "items": items, "bbox_coord_space": "abs_centralized", "bbox_format": "yxyx"}
    if ins.get("output_format") == "pretty":
        return json.dumps(layout, ensure_ascii=False, indent=4)
    return _compact_json(layout)


def _elements_from_boxes(raw: Any, width: int, height: int) -> list[dict]:
    """CreateBoundingBoxes 的 editor_state / elements / bboxes 值 → 0-1000 网格元素列表。"""
    if isinstance(raw, dict):
        raw = [raw]
    if (isinstance(raw, list) and raw and isinstance(raw[0], list) and not _is_link(raw)):
        raw = raw[0]
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("bbox"), (list, tuple)) and len(item["bbox"]) == 4:
            etype = "text" if item.get("type") == "text" else "obj"
            el: dict[str, Any] = {"type": etype, "bbox": list(item["bbox"]), "desc": str(item.get("desc") or "")}
            if etype == "text":
                el["text"] = str(item.get("text") or "")
            pal = item.get("color_palette") or item.get("palette")
            if pal:
                el["color_palette"] = _palette_upper(pal)[:5]
            out.append(el)
            continue
        if all(k in item for k in ("x", "y")) and any(k in item for k in ("width", "w", "height", "h")) and width and height:
            try:
                x = float(item.get("x") or 0)
                y = float(item.get("y") or 0)
                bw = float(item.get("width", item.get("w", 0)) or 0)
                bh = float(item.get("height", item.get("h", 0)) or 0)
            except (TypeError, ValueError):
                continue
            if max(x + bw, y + bh) <= 1.0 and (width > 1 or height > 1):
                fx, fy, fw, fh = x, y, bw, bh
            else:
                fx, fy, fw, fh = x / width, y / height, bw / width, bh / height
            grid = lambda v: max(0, min(1000, round(v * 1000)))
            bbox = [grid(fy), grid(fx), grid(fy + fh), grid(fx + fw)]
            meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else item
            etype = "text" if meta.get("type") == "text" else "obj"
            el = {"type": etype, "bbox": bbox, "desc": str(meta.get("desc") or "")}
            if etype == "text":
                el["text"] = str(meta.get("text") or "")
            pal = meta.get("palette") or meta.get("color_palette")
            if pal:
                el["color_palette"] = _palette_upper(pal)[:5]
            out.append(el)
    return out


def _resolve_elements(nodes: dict[str, dict] | None, value: Any, width: int, height: int,
                      seen: set[str] | None = None, depth: int = 0) -> list[dict]:
    if isinstance(value, str):
        return _elements_from_boxes(_json_arg(value), width, height)
    if isinstance(value, list) and not _is_link(value):
        return _elements_from_boxes(value, width, height)
    if not _is_link(value) or not nodes or depth > 8:
        return []
    nid = value[0]
    if seen is not None and nid in seen:
        return []
    node = nodes.get(nid) or {}
    if str(node.get("class_type") or "") == "CreateBoundingBoxes":
        ins = node.get("inputs") or {}
        W = _int(ins.get("width")) or width
        H = _int(ins.get("height")) or height
        for key in ("editor_state", "bboxes"):
            els = _resolve_elements(None, ins.get(key), W, H, seen, depth + 1)
            if els:
                return els
    return []


def _moss_layout_from_core(ins: dict, nodes: dict[str, dict] | None,
                           seen: set[str] | None, depth: int, flags: dict[str, bool] | None = None) -> str:
    prompt = _input_text(nodes, ins.get("prompt"), seen=seen, depth=depth, flags=flags).strip()
    width, height = _int(ins.get("width")) or 0, _int(ins.get("height")) or 0
    elements = _resolve_elements(nodes, ins.get("element"), width, height, seen, depth + 1)
    if not elements or not width or not height:
        return prompt.strip()
    characters = {int(i) for i in re.findall(r"\d+", str(ins.get("character_boxes") or ""))}
    items = []
    for i, el in enumerate(elements):
        label = "text" if el.get("type") == "text" else ("character" if i + 1 in characters else "object")
        item: dict[str, Any] = {"label": label, "caption": str(el.get("desc") or "")}
        if label == "text":
            item["text"] = str(el.get("text") or "")
        if el.get("color_palette"):
            item["palette"] = el["color_palette"]
        bbox = el.get("bbox")
        if not (isinstance(bbox, (list, tuple)) and len(bbox) == 4):
            continue
        try:
            y0, x0, y1, x1 = (float(v) for v in bbox)
        except (TypeError, ValueError):
            continue
        item["bbox"] = [math.floor(round(y0 * height / 1000, 9)) - height // 2,
                        math.floor(round(x0 * width / 1000, 9)) - width // 2,
                        math.ceil(round(y1 * height / 1000, 9)) - height // 2,
                        math.ceil(round(x1 * width / 1000, 9)) - width // 2]
        items.append(item)
    if not items:
        return prompt.strip()
    layout = {"summary": {"caption": prompt.strip()}, "items": items,
              "bbox_coord_space": "abs_centralized", "bbox_format": "yxyx"}
    return _compact_json(layout)


def _norm_bbox_grid(box: dict, sx: int, sy: int, order: str = "yx") -> list[int]:
    try:
        x, y, w, h = (float(box.get(k, 0.0) or 0.0) for k in ("x", "y", "w", "h"))
    except (TypeError, ValueError):
        x = y = w = h = 0.0

    def cx(v: float) -> int:
        return max(0, min(sx, round(v * sx)))

    def cy(v: float) -> int:
        return max(0, min(sy, round(v * sy)))

    ymin, xmin, ymax, xmax = cy(y), cx(x), cy(y + h), cx(x + w)
    if ymin > ymax:
        ymin, ymax = ymax, ymin
    if xmin > xmax:
        xmin, xmax = xmax, xmin
    return [xmin, ymin, xmax, ymax] if order == "xy" else [ymin, xmin, ymax, xmax]


def _ideogram_dump(caption: dict, output_format: Any) -> str:
    if output_format == "pretty":
        return json.dumps(caption, ensure_ascii=False, indent=4)
    return _compact_json(caption)


def _ideogram4_prompt_from_kj(ins: dict) -> str:
    width, height = _int(ins.get("width")) or 0, _int(ins.get("height")) or 0
    boxes = _json_list(ins.get("elements_data"))
    import_mode = str(ins.get("import_mode") or "when empty")
    imported = _json_arg(ins.get("import_json"))
    if isinstance(imported, dict) and (import_mode == "always" or not boxes):
        return _ideogram_dump(imported, ins.get("output_format"))
    coord_mode = str(ins.get("coord_mode") or "normalized")
    border = "xy" if str(ins.get("bbox_order") or "yx") == "xy" else "yx"
    sx, sy = (width, height) if coord_mode == "absolute" else (1000, 1000)
    caption: dict[str, Any] = {}
    high = ins.get("high_level_description")
    if isinstance(high, str) and high.strip():
        caption["high_level_description"] = high
    style = ins.get("style")
    kind = style.get("style", "none") if isinstance(style, dict) else "none"
    if kind != "none":
        sd: dict[str, Any] = {"aesthetics": ins.get("aesthetics") or "", "lighting": ins.get("lighting") or ""}
        if kind == "photo":
            sd["photo"] = style.get("photo", "")
            sd["medium"] = ins.get("medium") or ""
        else:
            sd["medium"] = ins.get("medium") or ""
            sd["art_style"] = style.get("art_style", "")
        palette = _palette_upper(_str_list(ins.get("style_palette_data")))
        if palette:
            sd["color_palette"] = palette
        caption["style_description"] = sd
    elements = []
    for box in boxes:
        if not isinstance(box, dict):
            continue
        etype = "text" if box.get("type") == "text" else "obj"
        elem: dict[str, Any] = {"type": etype}
        if not box.get("nobbox"):
            elem["bbox"] = _norm_bbox_grid(box, sx, sy, border)
        if etype == "text":
            elem["text"] = box.get("text", "")
        elem["desc"] = box.get("desc", "")
        palette = _palette_upper(box.get("palette", []))[:5]
        if palette:
            elem["color_palette"] = palette
        elements.append(elem)
    caption["compositional_deconstruction"] = {"background": ins.get("background") or "", "elements": elements}
    return _ideogram_dump(caption, ins.get("output_format"))


def _ideogram4_prompt_from_core(ins: dict, nodes: dict[str, dict] | None,
                                seen: set[str] | None, depth: int, flags: dict[str, bool] | None = None) -> str:
    width, height = _int(ins.get("width")) or 0, _int(ins.get("height")) or 0
    elements_raw = _resolve_elements(nodes, ins.get("element"), width, height, seen, depth + 1)
    caption: dict[str, Any] = {}
    high = _input_text(nodes, ins.get("high_level_description"), seen=seen, depth=depth, flags=flags)
    if high.strip():
        caption["high_level_description"] = high
    style = ins.get("style")
    kind = style.get("style", "none") if isinstance(style, dict) else "none"
    if kind != "none":
        sd = {"aesthetics": ins.get("aesthetics") or "", "lighting": ins.get("lighting") or ""}
        if kind == "photo":
            sd["photo"] = style.get("photo", "")
            sd["medium"] = ins.get("medium") or ""
        else:
            sd["medium"] = ins.get("medium") or ""
            sd["art_style"] = style.get("art_style", "")
        palette = _palette_upper(ins.get("color_palette"))
        if palette:
            sd["color_palette"] = palette
        caption["style_description"] = sd
    elements = []
    for el in elements_raw:
        item: dict[str, Any] = {"type": el.get("type", "obj")}
        if "bbox" in el:
            item["bbox"] = el["bbox"]
        if el.get("type") == "text":
            item["text"] = el.get("text", "")
        item["desc"] = el.get("desc", "")
        if el.get("color_palette"):
            item["color_palette"] = el["color_palette"]
        elements.append(item)
    caption["compositional_deconstruction"] = {
        "background": _input_text(nodes, ins.get("background"), seen=seen, depth=depth, flags=flags),
        "elements": elements,
    }
    return _compact_json(caption)


def _grid_box_1000(bb: Any) -> dict | None:
    if not isinstance(bb, (list, tuple)) or len(bb) != 4:
        return None
    try:
        y1, x1, y2, x2 = (float(v) / 1000 for v in bb)
    except (TypeError, ValueError):
        return None
    return {"x": min(x1, x2), "y": min(y1, y2), "w": abs(x2 - x1), "h": abs(y2 - y1)}


def _flux3_rows_from_boxes(boxes: list, slots: list[int]) -> list[dict]:
    rank = {k: i for i, k in enumerate(slots)}
    order, src, tgt = [], {}, {}
    for b in boxes:
        if not isinstance(b, dict) or b.get("nobbox"):
            continue
        view = int(b.get("view") or 0)
        if view and view not in rank:
            continue
        rid = str(b.get("id") or "")
        if rid not in src and rid not in tgt:
            order.append(rid)
        (src if view else tgt).setdefault(rid, b)
    rows = []
    for rid in order:
        s, t = src.get(rid), tgt.get(rid)
        desc = (t or {}).get("desc") or (s or {}).get("desc") or ""
        if slots:
            rows.append({"id": rid, "from": f"ref_image_{rank[int(s['view'])]}" if s else "target",
                         "src_bbox": _norm_bbox_grid(s, 1000, 1000) if s else None,
                         "tgt_bbox": _norm_bbox_grid(t, 1000, 1000) if t else None, "desc": desc})
        elif t:
            rows.append({"id": rid, "bbox": _norm_bbox_grid(t, 1000, 1000), "desc": desc})
    return rows


def _find_trailing_json_array_start(text: str) -> int:
    """线性扫描定位「以文本末尾 ] 结束」的 JSON 数组起始下标，避免逐后缀 json.loads。"""
    if not text or text[-1] != "]":
        return -1
    stack: list[tuple[str, int]] = []
    pairs = {"]": "[", "}": "{"}
    in_str = False
    escaped = False
    last = len(text) - 1
    for idx, ch in enumerate(text):
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            stack.append((ch, idx))
        elif ch in "]}":
            if stack and stack[-1][0] == pairs[ch]:
                open_ch, start = stack.pop()
                if idx == last:
                    return start if open_ch == "[" else -1
            else:
                # prompt 文本里的孤立括号不应影响末尾 JSON 数组的配对
                stack.clear()
    if in_str:
        return -1
    return -1

def _split_caption_rows(text: str) -> tuple[str, list]:
    raw = str(text or "")
    stripped = raw.rstrip()
    if not stripped.endswith("]"):
        return raw.strip(), []
    tried: set[int] = set()
    candidates: list[int] = []
    start = _find_trailing_json_array_start(stripped)
    if start >= 0:
        candidates.append(start)
        tried.add(start)
    # 兜底：括号扫描被 prompt 里不成对的引号干扰时，只尝试末尾附近少量 '['，
    # 每次尝试都由 json.loads 完整解析后缀，但总次数固定，保持线性复杂度。
    extra = 0
    for i in range(len(stripped) - 1, -1, -1):
        if stripped[i] != "[" or i in tried:
            continue
        candidates.append(i)
        tried.add(i)
        extra += 1
        if extra >= 8:
            break
    for i in candidates:
        try:
            rows = json.loads(stripped[i:])
        except (TypeError, ValueError, RecursionError):
            continue
        if isinstance(rows, list):
            return stripped[:i].rstrip(), rows
    return raw.strip(), []


def _flux3_boxes_from_rows(rows: list) -> list[dict]:
    boxes = []
    for i, r in enumerate(rows):
        if not isinstance(r, dict):
            continue
        base = {"id": str(r.get("id") or f"obj_{i + 1}"), "desc": str(r.get("desc") or "")}
        origin = str(r.get("from") or "")
        src = _grid_box_1000(r.get("src_bbox"))
        if src and origin.startswith("ref_image_") and origin[10:].isdigit():
            boxes.append({**src, **base, "view": int(origin[10:]) + 1})
        tgt = _grid_box_1000(r["tgt_bbox"] if "tgt_bbox" in r else r.get("bbox"))
        if tgt:
            boxes.append({**tgt, **base, "view": 0})
    return boxes


def _flux3_prompt_from_kj(ins: dict, nodes: dict[str, dict] | None = None, seen: set[str] | None = None,
                          depth: int = 0, flags: dict[str, bool] | None = None) -> str:
    prompt = _input_text(nodes, ins.get("prompt"), seen=seen, depth=depth, flags=flags)
    boxes = _json_list(ins.get("elements_data"))
    import_caption = _input_text(nodes, ins.get("import_caption"), seen=seen, depth=depth, flags=flags)
    import_mode = str(ins.get("import_mode") or "when empty")
    if import_caption.strip() and (import_mode == "always" or not boxes):
        prompt, rows = _split_caption_rows(import_caption)
        boxes = _flux3_boxes_from_rows(rows)
    refs = ins.get("references")
    slots = []
    if isinstance(refs, dict):
        for name, ref in refs.items():
            k = str(name).rsplit("_", 1)[-1]
            if ref is not None and k.isdigit():
                slots.append(int(k))
    rows = _flux3_rows_from_boxes(boxes, sorted(slots))
    return (f"{prompt.rstrip()} {json.dumps(rows, ensure_ascii=False)}" if rows else prompt.strip()).strip()


def _flux3_layout_from_core(ins: dict, nodes: dict[str, dict] | None,
                           seen: set[str] | None, depth: int, flags: dict[str, bool] | None = None) -> str:
    prompt = _input_text(nodes, ins.get("prompt"), seen=seen, depth=depth, flags=flags).strip()
    elements = _resolve_elements(nodes, ins.get("element"), 0, 0, seen, depth + 1)
    rows = []
    for i, el in enumerate(elements):
        desc = str(el.get("desc") or "")
        if el.get("type") == "text" and el.get("text"):
            desc = f'{desc} "{el["text"]}"'.strip()
        rows.append({"id": f"obj_{i + 1}", "bbox": el.get("bbox"), "desc": desc})
    if not rows:
        return prompt.strip()
    return f"{prompt.rstrip()} {json.dumps(rows, ensure_ascii=False)}".strip()


def _input_text(nodes: dict[str, dict] | None, value: Any, role: str = "positive",
                seen: set[str] | None = None, depth: int = 0, flags: dict[str, bool] | None = None) -> str:
    """字符串输入值或连线输入 → 文本（连线时顺着同一条提示词链回溯）。"""
    if _is_link(value) and nodes:
        sub, _ = _collect_text(nodes, value, seen, depth + 1, flags, role)
        return " ".join(s.strip() for s in sub if s and s.strip())
    return value if isinstance(value, str) else ""


def _anima_assemble_prompt(ins: dict, nodes: dict[str, dict] | None,
                           seen: set[str] | None, depth: int, role: str = "positive") -> str:
    main = _input_text(nodes, ins.get("main"), role, seen, depth).strip().rstrip(",")
    sup = _input_text(nodes, ins.get("supplement"), role, seen, depth).strip().rstrip(",")
    mode = str(ins.get("mode") or "追加到末尾")
    if mode == "仅透传 main" or not sup:
        return main
    if mode == "追加到末尾":
        return f"{main}, {sup}" if main else sup
    seen_tags, out = set(), []
    for chunk in (main, sup):
        for tag in chunk.split(","):
            tag = tag.strip()
            if tag and tag.lower() not in seen_tags:
                seen_tags.add(tag.lower())
                out.append(tag)
    return ", ".join(out)


def _flux3_bbox_editutils_prompt(ins: dict) -> str:
    rows = _json_list(ins.get("bbox_rows"))
    return json.dumps(rows, ensure_ascii=False) if rows else ""


def _custom_prompt_node(ctype: str, ins: dict, role: str, nodes: dict[str, dict] | None,
                        seen: set[str] | None, depth: int, flags: dict[str, bool] | None = None) -> str:
    if role == "negative":
        return ""
    if ctype == "MOSS_Layout_Editor":
        return _moss_layout_from_state(ins.get("layout_state"))
    if ctype == "MossImagePromptBuilderKJ":
        return _moss_layout_from_kj(ins, nodes, seen, depth, flags)
    if ctype == "MOSSImageLayoutPrompt":
        return _moss_layout_from_core(ins, nodes, seen, depth, flags)
    if ctype == "Flux3LayoutPrompt":
        return _flux3_layout_from_core(ins, nodes, seen, depth, flags)
    if ctype == "Flux3PromptBuilderKJ":
        return _flux3_prompt_from_kj(ins, nodes, seen, depth, flags)
    if ctype == "Ideogram4PromptBuilderKJ":
        return _ideogram4_prompt_from_kj(ins)
    if ctype == "BuildJsonPromptIdeogram":
        return _ideogram4_prompt_from_core(ins, nodes, seen, depth, flags)
    if ctype in ("AnimaMossPromptAssemble", "AnimaV6PromptAssemble"):
        return _anima_assemble_prompt(ins, nodes, seen, depth, role)
    if ctype == "Flux3KleinBBox_EditUtils":
        return _flux3_bbox_editutils_prompt(ins)


_LAYOUT_KEYS = ("layout_json", "json_prompt", "prompt_json", "bbox_prompt", "bbox_json", "layout", "moss_prompt")


def _layout_input(inputs, negative=False):
    """显式布局字段（MossBBox.layout_json 等）→ 原始 JSON 文本；提示词字段交给 _collect_text 按角色解析。"""
    for key in _LAYOUT_KEYS:
        value = inputs.get(key)
        if isinstance(value, dict):
            return json.dumps(value, ensure_ascii=False)
        if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
            return value.strip()
    return ""


def _collect_text(nodes: dict[str, dict], link: Any, seen: set[str] | None = None, depth: int = 0,
                  flags: dict[str, bool] | None = None,
                  role: str = "positive") -> tuple[list[str], bool]:
    """顺着条件链收集文本段；JoinString* 会按 delimiter 拼好。

    flags 回传兜底来源（temp_str_fallback），供上层在 notes 里标注。
    role: positive / negative —— 决定 JSON 外壳取哪侧字段，正负向输入不串台。
    """
    seen = seen if seen is not None else set()
    segs: list[str] = []
    zeroed = False
    collected: list[str] = []
    if isinstance(link, str) and link.strip():
        return [link.strip()], False
    if not _is_link(link) or depth > 30:
        return segs, zeroed
    nid = link[0]
    if nid in seen:
        return segs, zeroed
    seen.add(nid)
    node = nodes.get(nid) or {}
    ctype = node.get("class_type", "")
    ins = node.get("inputs") or {}

    if "ConditioningZeroOut" in ctype:
        for val in ins.values():
            if _is_link(val):
                sub, z = _collect_text(nodes, val, seen, depth + 1, flags, role)
                segs += sub
                zeroed = zeroed or z
        return segs, True

    built = _custom_prompt_node(ctype, ins, role, nodes, seen, depth, flags)
    if built:
        segs.append(built.strip())
        return segs, zeroed

    low = ctype.lower()
    layout = _layout_input(ins, role == "negative")
    if layout:
        return [layout], False
    if ("join" in low and "string" in low) or "concatenate" in low:
        parts: list[str] = []
        for key in _text_part_keys(ins):
            val = ins[key]
            if _is_link(val):
                sub, z = _collect_text(nodes, val, seen, depth + 1, flags, role)
                zeroed = zeroed or z
                if sub and sub[0].strip():
                    parts.append(sub[0].strip())
            elif isinstance(val, str) and val.strip():
                chunk = _json_prompt_text(val, role) if val.lstrip().startswith(("{", "[")) else val.strip()
                if chunk:
                    parts.append(chunk)
        delim = ins.get("delimiter")
        if not isinstance(delim, str):
            delim = ins.get("separator")
        if not isinstance(delim, str):
            delim = " "
        if parts:
            segs.append(str(delim).join(parts))
            return segs, zeroed

    json_meta = False
    for key, val in ins.items():
        if not isinstance(val, str) or not val.strip():
            continue
        kind = _prompt_input_kind(key, role)
        if not kind:
            continue
        chunk = val.strip()
        if chunk.startswith(("{", "[")):
            parsed = _json_prompt_text(chunk, role)
            if parsed:
                chunk = parsed
        if chunk and chunk not in collected:
            collected.append(chunk)
        if kind == "prompt_key":
            json_meta = True
    # 多行文本节点（promptComposerTextMultiple 的 text_1..N）
    if not collected:
        for key in _text_part_keys(ins):
            val = ins[key]
            if isinstance(val, str) and val.strip():
                chunk = _json_prompt_text(val, role) if val.lstrip().startswith(("{", "[")) else val.strip()
                if chunk:
                    collected.append(chunk)
    if not collected and _is_prompt_ui(ctype):
        rebuilt = _tokens_to_text(ins.get("temp_str"))
        if rebuilt:
            collected.append(rebuilt)
            if flags is not None:
                flags["temp_str_fallback"] = True
    if collected:
        # SDXL/Flux 这类双文本节点（text_g + text_l / clip_l + t5xxl）
        segs.append(" ".join(dict.fromkeys(collected)))
    if collected and (_is_prompt_ui(ctype) or json_meta):
        # 编辑器/插件元数据节点：自带文本就是权威内容，跟连线会把中间草稿捞进来
        return segs, zeroed

    for key, val in ins.items():
        if key in ("clip", "vae", "model", "samples", "latent_image", "image"):
            continue
        low_key = key.lower()
        if role == "negative" and "positive" in low_key:
            continue
        if role != "negative" and "negative" in low_key:
            continue
        if _is_link(val):
            sub, z = _collect_text(nodes, val, seen, depth + 1, flags, role)
            segs += sub
            zeroed = zeroed or z
    return segs, zeroed


def _unwrap(value: Any) -> Any:
    """LoraManager/部分节点会把值包成 {"__value__": ...}。"""
    if isinstance(value, dict) and "__value__" in value:
        return value["__value__"]
    return value


def _jsonish(value: Any) -> Any:
    """解析 JSON / Python repr 字符串；不是字符串时透传并解 __value__。"""
    if isinstance(value, str):
        text = value.strip()
        if not text or len(text) > 4 * 1024 * 1024:
            return None
        try:
            return json.loads(text)
        except (ValueError, RecursionError):
            if len(text) > 200_000:
                return None
            try:
                return ast.literal_eval(text)  # LoraManager 有时写 Python repr（单引号）
            except (ValueError, SyntaxError, RecursionError):
                return None
    return _unwrap(value)


def _loras_of_node(node: dict, nodes: dict[str, dict] | None = None,
                   _seen: set[int] | None = None) -> list[dict[str, Any]]:
    ins = node.get("inputs") or {}
    out: list[dict[str, Any]] = []
    seen = _seen if _seen is not None else set()
    token = id(node)
    if token in seen:
        return out
    seen.add(token)

    def add(name: Any, mw: Any = None, cw: Any = None, origin: str = "node") -> None:
        name = ("" if name is None else str(name)).strip()
        if not name or name.lower() in ("none", "null", "undefined"):
            return
        mw_f, cw_f = _num(mw), _num(cw)
        out.append({"name": name, "model_weight": mw_f, "clip_weight": cw_f if cw_f is not None else mw_f, "origin": origin})

    def first_num(d: dict, *keys: str) -> Any:
        low = {str(k).lower(): k for k in d}
        for key in keys:
            actual = low.get(key.lower())
            if actual is not None and d.get(actual) is not None:
                return _unwrap(d.get(actual))
        return None

    def switched_off(value: Any) -> bool:
        return value is False or (isinstance(value, str) and value.strip().lower() in ("off", "false", "disabled", "0"))

    # ZmlPowerLoraLoader（ZML_强力lora加载器等）：整份列表以 JSON 字符串存在 lora_loader_data，
    # 只把 enabled:true 的 lora 条目算作生效；weight / clip_weight 对应模型 / CLIP 权重。
    zml = _jsonish(ins.get("lora_loader_data"))
    if isinstance(zml, dict):
        entries = _jsonish(zml.get("entries"))
        if isinstance(entries, dict):
            entries = list(entries.values())
        if isinstance(entries, list):
            for item in entries:
                if not isinstance(item, dict):
                    continue
                if str(item.get("item_type") or "lora").lower() != "lora":
                    continue
                if item.get("enabled") is not True:
                    continue
                add(_unwrap(item.get("lora_name") or item.get("name") or ""),
                    _unwrap(item.get("weight", item.get("strength_model"))),
                    _unwrap(item.get("clip_weight", item.get("strength_clip"))),
                    "lora_loader_data")

    # LoraManager / ComfyUI 核心 LoadLoraModel / LoadLoraTextEncoder 等：统一列表字段 loras
    stack = _jsonish(ins.get("loras"))
    if isinstance(stack, dict):
        stack = stack.get("entries")
        if isinstance(stack, dict):
            stack = list(stack.values())
        stack = _unwrap(stack)
    if isinstance(stack, list):
        for item in stack:
            if not isinstance(item, dict):
                continue
            if item.get("active") is False or item.get("enabled") is False:
                continue
            add(_unwrap(item.get("name") or item.get("lora_name") or item.get("lora") or ""),
                first_num(item, "strength", "strength_model", "model_weight", "weight"),
                first_num(item, "clipStrength", "clip_strength", "strength_clip", "clip_weight", "text_encoder_weight"),
                "lora_manager")
        # LoadLoraModel 的新式扁平序列化：loras.0.lora_name / loras.0.strength / loras.0.enabled
    dotted: dict[str, dict[str, Any]] = {}
    for key, val in ins.items():
        m = re.match(r"^loras\.(\d+)\.(.+)$", str(key), re.I)
        if not m:
            continue
        dotted.setdefault(m.group(1), {})[m.group(2).lower()] = val
    for idx in sorted(dotted, key=lambda x: _int(x) if _int(x) is not None else 10 ** 6):
        row = dotted[idx]
        if row.get("enabled") is False:
            continue
        add(row.get("lora_name") or row.get("name") or "", row.get("strength"),
            row.get("clip_strength") or row.get("strength_clip"), "lora_stack_row")

    # 单 LoRA 节点：标准 LoraLoader / LoraLoaderModelOnly / CR Load LoRA / EasyLoader / WAS 等
    # ZML 中文节点（ZmlLoraLoaderModelOnly 等）的输入键是 lora_名称 / 模型_强度。
    lora_name = ins.get("lora_name")
    zml_model_only = False
    if not isinstance(lora_name, str):
        lora_name = ins.get("lora_名称")
        zml_model_only = isinstance(lora_name, str)
    if isinstance(lora_name, str):
        off = any(switched_off(ins.get(k)) for k in ("switch", "toggle", "enable") if k in ins)
        if not off:
            model_weight = first_num(ins, "strength_model", "lora_model_strength", "model_strength",
                                     "model_weight", "strength", "模型_强度")
            clip_weight = first_num(ins, "strength_clip", "lora_clip_strength", "clip_strength",
                                    "clip_weight", "strength", "CLIP_强度")
            if zml_model_only and clip_weight is None:
                clip_weight = model_weight
            add(lora_name, model_weight, clip_weight, "zml_lora_model_only" if zml_model_only else "node")

    # rgthree Power Lora Loader 之类的嵌套 dict（lora_1: {on, lora, strength, strengthTwo}）
    def scan(val: Any) -> None:
        val = _unwrap(val)
        if isinstance(val, dict):
            low = {str(k).lower(): k for k in val}
            name_key = low.get("lora") or low.get("lora_name")
            if name_key and any(k in low for k in ("strength", "model_strength", "lora_weight", "strength_model")):
                on_key = low.get("on") or low.get("active") or low.get("enabled")
                on = val.get(on_key, True) if on_key else True
                if not switched_off(on):
                    strength_key = low.get("strength") or low.get("model_strength") or low.get("lora_weight") or low.get("strength_model")
                    clip_key = low.get("strengthtwo") or low.get("clip_strength") or low.get("strength_clip")
                    add(val.get(name_key), val.get(strength_key), val.get(clip_key) if clip_key else None, "nested")
            for item in val.values():
                scan(item)
        elif isinstance(val, list):
            for item in val:
                scan(item)

    skip_scan = {"loras", "lora_loader_data", "lora_str", "temp_lora_str", "lora_stack", "optional_lora_stack"}
    scan({k: v for k, v in ins.items() if str(k).lower() not in skip_scan})

    # WeiLin PromptUI / WeiLinLoraStack：lora_str 是 JSON 数组
    weilin = _jsonish(ins.get("lora_str"))
    if isinstance(weilin, dict):
        weilin = weilin.get("loras") or weilin.get("lora") or weilin.get("entries")
    if isinstance(weilin, list):
        for item in weilin:
            if not isinstance(item, dict):
                continue
            if item.get("enabled") is False or item.get("active") is False:
                continue
            add(item.get("lora") or item.get("lora_name") or item.get("name"),
                first_num(item, "weight", "strength", "model_weight", "strength_model"),
                first_num(item, "text_encoder_weight", "clip_weight", "clip_strength", "strength_clip", "strength"),
                "lora_str")

    # 旧式 LoraManager 文本 / WeiLin 文本：text 或 lora_syntax 里的 <lora:name:weight>
    for key, origin in (("text", "text_widget"), ("lora_syntax", "lora_syntax")):
        text = ins.get(key)
        if isinstance(text, str):
            for entry in _parse_lora_tags(text):
                entry["origin"] = origin
                out.append(entry)

    # Easy-Use easy loraStack / easy loraSwitcher：lora_N_name + lora_N_strength / model / clip
    easy_toggle = ins.get("toggle")
    if not switched_off(easy_toggle):
        if "select" in ins and isinstance(ins.get("lora_1_name"), str):
            idx = str(_int(ins.get("select")) or 1)
            name = ins.get(f"lora_{idx}_name")
            strength = ins.get("lora_strength")
            add(name, strength, strength, "easy_lora_switcher")
        else:
            max_n = _int(ins.get("num_loras")) or 10
            mode = ins.get("mode")
            for i in range(1, min(max_n, 50) + 1):
                name = ins.get(f"lora_{i}_name")
                if not isinstance(name, str):
                    continue
                simple = ins.get(f"lora_{i}_strength")
                if mode == "simple":
                    add(name, simple, simple, "easy_lora_stack")
                else:
                    add(name,
                        first_num(ins, f"lora_{i}_model_strength", f"lora_{i}_strength"),
                        first_num(ins, f"lora_{i}_clip_strength", f"lora_{i}_strength"),
                        "easy_lora_stack")

    # Comfyroll CR LoRA Stack / Random LoRA Stack / Easy-Use XY：lora_name_N + model_weight_N / clip_weight_N
    for key, val in ins.items():
        m = re.match(r"^lora_name_(\d+)$", str(key), re.I)
        if not m or not isinstance(val, str):
            continue
        idx = m.group(1)
        if switched_off(ins.get(f"switch_{idx}")):
            continue
        add(val,
            first_num(ins, f"model_weight_{idx}", f"model_strength_{idx}", f"strength_model_{idx}",
                      f"model_str_{idx}", f"lora_wt_{idx}", f"strength_{idx}"),
            first_num(ins, f"clip_weight_{idx}", f"clip_strength_{idx}", f"strength_clip_{idx}",
                      f"clip_str_{idx}", f"strength_{idx}"),
            "lora_indexed")

    # rgthree Lora Loader Stack（lora_01 + strength_01）/ Essentials LoRA params（lora_1 + strength_model_1）/ Efficiency 等
    for key, val in ins.items():
        m = re.match(r"^lora_(\d+)$", str(key), re.I)
        if not m or not isinstance(val, str):
            continue
        idx = m.group(1)
        mw = first_num(ins, f"strength_{idx}", f"strength_model_{idx}", f"model_strength_{idx}",
                       f"model_str_{idx}", f"lora_wt_{idx}")
        if _num(mw) == 0:
            continue
        add(val, mw, first_num(ins, f"clip_strength_{idx}", f"strength_clip_{idx}", f"clip_str_{idx}"),
            "lora_indexed")

    # ZML Five：lora_N_名称 / 权重_N_强度
    for key, val in ins.items():
        mz = re.match(r"^lora_(\d+)_名称$", str(key))
        if mz and isinstance(val, str):
            w = ins.get(f"权重_{mz.group(1)}_强度")
            add(val, w, w, "zml_lora_five")

    # ZML LoRA 加载器（仅模型）已由上面的单 LoRA 分支统一处理，这里不再重复追加。

    # CR LoRA List 旧键：lora_name1 + model_strength_1 / clip_strength_1（无下划线）
    for key, val in ins.items():
        m = re.match(r"^lora_name(\d+)$", str(key), re.I)
        if not m or not isinstance(val, str):
            continue
        idx = m.group(1)
        add(val, first_num(ins, f"model_strength_{idx}", f"model_weight_{idx}"),
            first_num(ins, f"clip_strength_{idx}", f"clip_weight_{idx}"), "lora_indexed")

    # LORA_STACK 链接：Apply 节点 / Loader 节点把 lora_stack / optional_lora_stack 指向 stack 构建节点
    for key, val in ins.items():
        low_key = str(key).lower()
        if "lora_stack" not in low_key:
            continue
        if _is_link(val) and nodes:
            src = nodes.get(val[0])
            if isinstance(src, dict):
                out.extend(_loras_of_node(src, nodes, seen))
        elif isinstance(val, (list, tuple)):
            for item in val:
                if isinstance(item, (list, tuple)) and len(item) >= 3 and isinstance(item[0], str):
                    add(item[0], item[1], item[2], "lora_stack")
                elif isinstance(item, dict):
                    add(item.get("lora_name") or item.get("name"),
                        first_num(item, "model_strength", "strength_model", "strength", "weight"),
                        first_num(item, "clip_strength", "strength_clip", "clip_weight"), "lora_stack")

    return out


def _model_name_of_node(node: dict) -> str | None:
    ins = node.get("inputs") or {}
    for key in ("unet_name", "ckpt_name", "model_name", "lora_name"):
        val = ins.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _sampler_bindings(nodes: dict[str, dict], nid: str) -> dict[str, Any]:
    """统一取 model / positive / negative / 参数：兼容 KSampler 与 SamplerCustom(Advanced)+Guider。"""
    node = nodes[nid]
    ins = node.get("inputs") or {}
    model_link = ins.get("model") if _is_link(ins.get("model")) else (ins.get("模型") if _is_link(ins.get("模型")) else None)
    pos_link = ins.get("positive") if _is_link(ins.get("positive")) else None
    neg_link = ins.get("negative") if _is_link(ins.get("negative")) else None

    guider_ins: dict = {}
    pos_links: list[Any] = []
    if _is_link(ins.get("guider")):
        guider = nodes.get(ins["guider"][0]) or {}
        guider_ins = guider.get("inputs") or {}
        model_link = model_link or (guider_ins.get("model") if _is_link(guider_ins.get("model")) else None)
        # CFGGuider: positive/conditioning；DualCFGGuider: cond1/cond2(+cfg_conds)
        for key in ("positive", "conditioning", "cond1", "cond2", "cfg_conds", "cond"):
            if _is_link(guider_ins.get(key)):
                pos_links.append(guider_ins[key])
        neg_link = neg_link or (guider_ins.get("negative") if _is_link(guider_ins.get("negative")) else None)
        if pos_link is None and pos_links:
            pos_link = pos_links[0]

    sampler_ins: dict = {}
    if _is_link(ins.get("sampler")):
        sampler_ins = (nodes.get(ins["sampler"][0]) or {}).get("inputs") or {}
    sigmas_ins: dict = {}
    if _is_link(ins.get("sigmas")):
        sigmas_ins = (nodes.get(ins["sigmas"][0]) or {}).get("inputs") or {}

    def pick(key: str, *sources: dict) -> Any:
        for source in sources:
            if key in source and source[key] not in (None, ""):
                return source[key]
        return None

    seed_raw = ins.get("seed", ins.get("noise_seed"))
    if seed_raw is None and _is_link(ins.get("noise")):
        noise_ins = (nodes.get(ins["noise"][0]) or {}).get("inputs") or {}
        seed_raw = noise_ins.get("noise_seed", noise_ins.get("seed"))

    steps = pick("steps", ins, sigmas_ins)
    sampler_name = pick("sampler_name", ins, sampler_ins)
    if sampler_name is None:
        sampler_name = pick("sampler", ins, sampler_ins)
    scheduler = pick("scheduler", ins, sigmas_ins)
    cfg = pick("cfg", ins, guider_ins)
    if cfg is None:
        cfg = guider_ins.get("cfg_conds")  # DualCFGGuider 的条件 CFG
    denoise = pick("denoise", ins, sigmas_ins)

    def resolved(value: Any, fields: tuple[str, ...]) -> Any:
        return _resolve(nodes, value, fields) if value is not None else None

    return {
        "model": model_link,
        "positive": pos_link,
        "pos_links": pos_links or ([pos_link] if pos_link else []),
        "negative": neg_link,
        "has_negative": neg_link is not None,
        "steps": _int(resolved(steps, ("value", "int", "steps"))),
        "cfg": _num(resolved(cfg, ("value", "float", "cfg"))),
        "sampler": resolved(sampler_name, ("sampler_name", "value", "string")) if not isinstance(sampler_name, (str, int, float)) else sampler_name,
        "scheduler": resolved(scheduler, ("scheduler", "value", "string")) if not isinstance(scheduler, (str, int, float)) else scheduler,
        "denoise": _num(resolved(denoise, ("value", "float", "denoise"))),
        "start_at_step": _int(pick("start_at_step", ins)),
        "end_at_step": _int(pick("end_at_step", ins)),
        "seed": _int(resolved(seed_raw, ("seed", "noise_seed", "value", "int", "number"))),
    }


def _upstream_sampler_ids(nodes: dict[str, dict], start_link: Any) -> list[str]:
    """从 latent/noise 入口向上游找所有采样器（用于判断段数与顺序）。"""
    out: list[str] = []
    from collections import deque
    seen: set[str] = set()
    queue: deque = deque([start_link[0]]) if _is_link(start_link) else deque()
    while queue:
        nid = queue.popleft()
        if nid in seen:
            continue
        seen.add(nid)
        node = nodes.get(nid) or {}
        if _is_sampler(node.get("class_type", "")) and node.get("_mode") not in (2, 4):
            out.append(nid)
        for val in (node.get("inputs") or {}).values():
            if _is_link(val):
                queue.append(val[0])
    return out


def _save_prefix_of(nodes: dict[str, dict], consumers: dict[str, list[tuple[str, str]]], start: str) -> str | None:
    """向下游找 SaveImage/PreviewImage 的 filename_prefix，用来对上本机文件名。"""
    from collections import deque
    seen = {start}
    queue = deque([start])
    while queue:
        nid = queue.popleft()
        for cid, _ in consumers.get(nid, []):
            if cid in seen:
                continue
            seen.add(cid)
            node = nodes.get(cid) or {}
            ctype = node.get("class_type", "").lower()
            if "save" in ctype or "preview" in ctype:
                prefix = (node.get("inputs") or {}).get("filename_prefix")
                if isinstance(prefix, str) and prefix:
                    return prefix
                continue
            queue.append(cid)
    return None


def parse_comfy_prompt(graph: dict, filename_hint: str | None = None) -> dict[str, Any]:
    nodes = {str(k): v for k, v in graph.items() if isinstance(v, dict) and "class_type" in v}
    consumers = _consumers(nodes)

    # bypass/muted 的采样器只是透传，不参与选段
    sampler_ids = [
        nid for nid, node in nodes.items()
        if node.get("_mode") not in (2, 4) and _is_sampler(node.get("class_type", ""))
    ]
    bindings = {nid: _sampler_bindings(nodes, nid) for nid in sampler_ids}

    # 二段式工作流里一段常只挂 PreviewImage：优先挑「通向 SaveImage」的那个采样器；
    # 多个 SaveImage 等距时，用「latent 上游还有几个采样器」判最终段，再看文件名前缀，最后才比步数。
    dist_save = {nid: _distance_to(nodes, consumers, nid, ("save",)) for nid in sampler_ids}
    if sampler_ids and min(dist_save.values()) >= 10 ** 6:
        dist_save = {nid: _distance_to(nodes, consumers, nid, ("preview",)) for nid in sampler_ids}
    latent_ups = {nid: _upstream_sampler_ids(nodes, (nodes[nid].get("inputs") or {}).get("latent_image")) for nid in sampler_ids}
    save_prefixes = {nid: _save_prefix_of(nodes, consumers, nid) for nid in sampler_ids}
    sampler_ids.sort(key=lambda nid: (
        dist_save.get(nid, 10 ** 6),
        -len(latent_ups.get(nid) or []),
        -int(nid) if nid.isascii() and nid.isdigit() else 0,
        -(bindings[nid].get("steps") or 0),
    ))

    if filename_hint:
        for nid in list(sampler_ids):
            prefix = save_prefixes.get(nid)
            if prefix and filename_hint.startswith(prefix):
                sampler_ids.remove(nid)
                sampler_ids.insert(0, nid)
                break

    final_id = sampler_ids[0] if sampler_ids else None
    sequence: list[str] = []
    if final_id:
        earlier = sorted(latent_ups.get(final_id) or [], key=lambda x: -dist_save.get(x, 10 ** 6))
        sequence = [nid for nid in earlier if nid in bindings and nid != final_id] + [final_id]

    sampler_info: list[dict[str, Any]] = []
    for nid in sequence:
        item = dict(bindings[nid])
        item.update({"node_id": nid, "class": nodes[nid].get("class_type")})
        for key in ("model", "positive", "negative", "has_negative", "pos_links"):
            item.pop(key, None)
        sampler_info.append(item)

    positive = negative = ""
    zeroed = False
    negative_note = None
    pos_flags: dict[str, bool] = {}
    if final_id:
        fb = bindings[final_id]
        pos_segs: list[str] = []
        for link in (fb.get("pos_links") or []):
            sub, _ = _collect_text(nodes, link, flags=pos_flags)
            pos_segs += sub
        if fb.get("has_negative"):
            neg_segs, zeroed = _collect_text(nodes, fb.get("negative"), role="negative")
            negative_note = "zero_out" if zeroed else "text"
        else:
            neg_segs, zeroed = [], True  # BasicGuider 这类没有 negative 输入
            negative_note = "no_negative"
        positive = "\n\n".join(dict.fromkeys(s for s in pos_segs if s.strip())).strip(" ,;\n")
        negative = "" if zeroed else "\n\n".join(dict.fromkeys(s for s in neg_segs if s.strip())).strip(" ,;\n")

    # LoRA：沿最终段的 model 链（base → sampler）
    chain: list[str] = []
    cursor = final_id
    while cursor and cursor in nodes and len(chain) < 300:
        chain.append(cursor)
        ins = nodes[cursor].get("inputs") or {}
        link = bindings[cursor].get("model") if cursor in bindings else None
        if not _is_link(link):
            link = ins.get("model")
        if not _is_link(link):
            # ZML 节点（ZmlLoraLoaderModelOnly 等）把模型输入端命名为「模型」。
            link = ins.get("模型")
        cursor = link[0] if _is_link(link) else None
    loras: list[dict[str, Any]] = []
    for nid in reversed(chain):
        loras += _loras_of_node(nodes[nid], nodes)

    # 链外（其他分支，例如二段式里第一段的 LoRA）单独记，混进去会污染最终栈
    chain_names = {_lora_key(l["name"]) for l in loras}
    other_loras: list[dict[str, Any]] = []
    for nid, node in nodes.items():
        if nid in chain:
            continue
        ctype = node.get("class_type", "").lower()
        if any(h in ctype for h in LORA_CLASS_HINTS):
            for entry in _loras_of_node(node, nodes):
                if _lora_key(entry["name"]) not in chain_names:
                    chain_names.add(_lora_key(entry["name"]))
                    other_loras.append(entry)

    models: list[str] = []
    for nid in chain:
        ctype = nodes[nid].get("class_type", "")
        if any(h.lower() in ctype.lower() for h in MODEL_LOADER_HINTS):
            name = _model_name_of_node(nodes[nid])
            if name and name not in models:
                models.append(name)
    clips = []
    for n in nodes.values():
        if "CLIPLoader" not in n.get("class_type", ""):
            continue
        ins = n.get("inputs") or {}
        name = ins.get("clip_name")
        ctype = ins.get("type")
        if isinstance(ctype, (list, tuple)):
            ctype = _resolve(nodes, ctype, ("type", "value", "string"))
        if isinstance(name, str):
            clips.append({"name": name, "type": ctype if isinstance(ctype, str) else None})
    vaes = [n["inputs"].get("vae_name") for n in nodes.values()
            if "VAELoader" in n.get("class_type", "") and isinstance(n.get("inputs", {}).get("vae_name"), str)]

    final = sampler_info[-1] if sampler_info else {}
    graph_fallback = False
    if not positive:
        # 自带采样器的节点（AnimaStyleRandom / 超分链）没有标准 KSampler 可追，
        # 退到全图最长文本字段；纯超分图（SeedVR2 等）不猜，保持空。
        has_sr = any(
            ("seedvr" in (n.get("class_type") or "").lower())
            or ("upscal" in (n.get("class_type") or "").lower())
            for n in nodes.values()
        )
        candidates: list[str] = []
        if not has_sr:
            for node in nodes.values():
                for key in ("text", "positive", "value"):
                    value = (node.get("inputs") or {}).get(key)
                    if isinstance(value, str) and value.strip():
                        candidates.append(value.strip())
        if candidates:
            positive = max(dict.fromkeys(candidates), key=len)
            graph_fallback = True
    notes = ([f"来源：ComfyUI API 图；采样节点 #{final.get('node_id')}（{final.get('class')}）"]
             if final else ["来源：ComfyUI API 图；未找到标准采样器节点"])
    if graph_fallback:
        notes.append("提示词取自全图最长文本字段（该工作流由节点自带采样）")
    if pos_flags.get("temp_str_fallback"):
        notes.append("提示词取自提示词编辑器的 temp_str 缓存（可能与成图不一致，请核对）")
    return {
        "source": "comfy-api",
        "positive": positive,
        "negative": negative,
        "negative_zeroed": zeroed,
        "negative_note": negative_note,
        "loras": loras,
        "settings": {
            "seed": final.get("seed"),
            "steps": final.get("steps"),
            "cfg": final.get("cfg"),
            "sampler": final.get("sampler"),
            "scheduler": final.get("scheduler"),
            "denoise": final.get("denoise"),
            "start_at_step": final.get("start_at_step"),
            "end_at_step": final.get("end_at_step"),
            "width": None,
            "height": None,
        },
        "samplers": sampler_info,
        "models": models,
        "clips": clips,
        "vaes": vaes,
        "other_loras": other_loras,
        "notes": notes,
        "raw_settings": {},
    }


# ---------------------------------------------------------------- ComfyUI UI 图

def parse_comfy_workflow(workflow: dict, filename_hint: str | None = None) -> dict[str, Any]:
    raw_nodes = [n for n in (workflow.get("nodes") or []) if isinstance(n, dict)]
    links = {int(l[0]): {"from": str(l[1]), "to": str(l[3])} for l in (workflow.get("links") or []) if isinstance(l, (list, tuple)) and len(l) >= 5}

    nodes: dict[str, dict] = {}
    for node in raw_nodes:
        nid = str(node.get("id"))
        mode = node.get("mode", 0)
        ctype = node.get("type") or ""
        values = node.get("widgets_values")
        if isinstance(values, dict):
            values = [values]
        ins: dict[str, Any] = {}
        # 新版前端按控件名存一份（任意自定义节点都能直接取到控件值），旧版只有位置数组。
        named = node.get("widgets_values_named")
        if isinstance(named, dict):
            ins.update({k: v for k, v in named.items() if isinstance(k, str)})
        names = WIDGET_SCHEMAS.get(ctype, [])
        if isinstance(values, list):
            for idx, name in enumerate(names):
                if idx < len(values) and not name.startswith("__") and name not in ins:
                    ins[name] = values[idx]
        for idx, entry in enumerate(node.get("inputs") or []):
            link_id = entry.get("link") if isinstance(entry, dict) else None
            name = (entry.get("name") if isinstance(entry, dict) else None) or f"input_{idx}"
            if link_id in links:
                ins[name] = [links[link_id]["from"], idx]
        if "Lora Loader (LoraManager)" in ctype and isinstance(values, list):
            # widgets_values = [meta, text]
            text = next((v for v in values if isinstance(v, str) and "<lora:" in v), "")
            if text:
                ins["text"] = text
        if mode == 2:  # muted：整节点失效
            ins = {}
        elif mode == 4:  # bypass：只透传连线值，自身控件不生效（LoRA 不加载）
            ins = {k: v for k, v in ins.items() if _is_link(v)}
        nodes[nid] = {"class_type": ctype, "inputs": ins, "_mode": mode}

    result = parse_comfy_prompt(nodes, filename_hint=filename_hint)
    result["source"] = "comfy-workflow"
    result["notes"] = [n.replace("API 图", "UI workflow") for n in result["notes"]]
    if not result["positive"]:
        # UI 图里文本节点常无 link，只靠 widgets_values 已进 inputs；自定义布局节点则从自身输入重建。
        texts: list[str] = []
        for nid, n in nodes.items():
            ins = n.get("inputs") or {}
            ctype = n.get("class_type") or ""
            built = _custom_prompt_node(ctype, ins, "positive", nodes, {nid}, 0)
            if built.strip():
                texts.append(built.strip())
            for key, value in ins.items():
                if isinstance(value, str) and value.strip() and _prompt_input_kind(key, "positive"):
                    chunk = (_json_prompt_text(value, "positive") if value.strip().startswith(("{", "["))
                             else value.strip())
                    if chunk:
                        texts.append(chunk)
        if texts:
            result["positive"] = max(dict.fromkeys(texts), key=len)
            result["notes"].append("提示词取自工作流内最长文本字段（无采样链可追）")
        else:
            rebuilt = [t for t in (_tokens_to_text(n["inputs"].get("temp_str")) for n in nodes.values()) if t]
            if rebuilt:
                result["positive"] = max(rebuilt, key=len)
                result["notes"].append("提示词取自提示词编辑器的 temp_str 缓存（可能与成图不一致，请核对）")
    return result


# ---------------------------------------------------------------- 汇总与分类

def _match_local(name: str, index: dict[str, str] | None) -> str | None:
    if not index or not name:
        return None
    normalized = name.strip().replace("\\", "/")
    stem = strip_model_ext(os.path.basename(normalized))
    for key in (normalized.lower(), stem.lower(), os.path.splitext(os.path.basename(normalized))[0].lower()):
        if key in index:
            return index[key]
    return None


def _family(base_model: str | None, clip_types: list[str]) -> str:
    low = (base_model or "").lower()
    for needle, family in FAMILY_RULES:
        if needle in low:
            return family
    for ctype in clip_types:
        if not isinstance(ctype, str):
            continue
        family = CLIP_TYPE_FAMILY.get(ctype.lower())
        if family and family != "SD/SDXL":
            return family
    for ctype in clip_types:
        if isinstance(ctype, str) and ctype.lower() == "stable_diffusion":
            return "SD/SDXL"
    return "未知"


def _orientation(width: int | None, height: int | None) -> str:
    if not width or not height:
        return "尺寸未知"
    ratio = width / height
    if ratio > 1.02:
        return "横版"
    if ratio < 0.98:
        return "竖版"
    return "方图"


def analyze_metadata(
    meta: dict[str, str],
    *,
    path: str | None = None,
    size: tuple[int, int] | None = None,
    lora_index: dict[str, str] | None = None,
    model_index: dict[str, str] | None = None,
    extra_metadata: str = "",
) -> dict[str, Any]:
    meta = dict(meta or {})
    if extra_metadata.strip():
        extra = extra_metadata.strip()
        obj = _load_json(extra)
        if obj is not None:
            if isinstance(obj.get("prompt"), dict):
                meta["prompt"] = json.dumps(obj["prompt"], ensure_ascii=False)
            elif "nodes" in obj:
                meta["workflow"] = extra
            else:
                meta["prompt"] = extra
        else:
            meta["parameters"] = extra

    parsed: dict[str, Any] | None = None
    notes: list[str] = []
    filename_hint = os.path.splitext(os.path.basename(path))[0] if path else None
    if isinstance(meta.get("parameters"), str) and meta["parameters"].strip():
        raw_params = meta["parameters"].strip()
        # SwarmUI / MooshieUI 把整份参数写成 JSON，先认它，别当 A1111 文本切
        obj = _load_json(raw_params) if raw_params.startswith("{") else None
        parsed = parse_swarmui(obj) if isinstance(obj, dict) else None
        if parsed is None:
            try:
                parsed = parse_a1111(raw_params)
            except Exception as exc:  # 解析失败仍要给出其余信息
                notes.append(f"A1111 解析失败：{exc}")
    if parsed is None:
        for key, source in (("prompt", "comfy-api"), ("workflow", "comfy-workflow")):
            obj = _load_json(meta.get(key))
            if not obj:
                continue
            # 兼容 {"prompt": {...}} / {"workflow": {...}} 的二次包装
            for _ in range(3):
                if not isinstance(obj, dict):
                    break
                looks_graph = isinstance(obj.get("nodes"), list) or any(
                    isinstance(v, dict) and "class_type" in v for v in obj.values()
                )
                if looks_graph:
                    break
                inner = obj.get("prompt") if "prompt" in obj else obj.get("workflow")
                if isinstance(inner, str):
                    loaded = _load_json(inner)
                    if loaded:
                        obj = loaded
                        continue
                if isinstance(inner, dict):
                    obj = inner
                    continue
                break
            try:
                parsed = (parse_comfy_prompt(obj, filename_hint=filename_hint) if source == "comfy-api"
                          else parse_comfy_workflow(obj, filename_hint=filename_hint))
                break
            except Exception as exc:
                notes.append(f"{key} 解析失败：{exc}")
    if parsed is None:
        parsed = {
            "source": "none", "positive": "", "negative": "", "negative_zeroed": False,
            "negative_note": None, "loras": [], "settings": {}, "samplers": [], "models": [],
            "clips": [], "vaes": [], "notes": ["无可用元数据"], "raw_settings": {},
        }
    elif not _strip_lora_tags(parsed.get("positive") or ""):
        pass  # 交给下面的元数据块回退

    # 插件自带的提示词块（K2-Editorial 的 k2ed_prompt / Anima 的 anima_v4_prompt…）：
    # 图里只有质量词前缀时也用它，条件是明显更长。
    chunk_positive, chunk_key = "", ""
    for key, val in meta.items():
        if key in ("prompt", "workflow", "parameters") or not isinstance(val, str) or len(val) < 40:
            continue
        if "negative" in key.lower() or not re.search(r"(?i)(prompt|提示词|layout|bbox)", key):
            continue
        if val.lstrip().startswith(("{", "[")) and re.search(r'"(?:bbox|items|layout|bbox_format)"\s*:', val):
            chunk_positive, chunk_key = val.strip(), key
            break
        text = ""
        structured_json = False
        if val.lstrip().startswith(("{", "[")):
            obj = _json_arg(val)
            if isinstance(obj, (dict, list)) and _is_structured_prompt_obj(obj):
                text = val.strip()                   # bbox/布局/行表 JSON 原样作为提示词
                structured_json = True
            elif isinstance(obj, dict):
                for field in ("positive", "prompt", "text", "caption", "positive_full",
                              "positive_prompt", "description", "content"):
                    if isinstance(obj.get(field), str) and obj[field].strip():
                        text = obj[field].strip()
                        break
        else:
            text = _unescape_text(val).strip()
        if len(text) >= 40 and (structured_json or not text.startswith(("{", "["))):
            chunk_positive, chunk_key = text, key
            break

    if parsed.get("source") != "a1111":
        graph_positive = _strip_lora_tags(parsed.get("positive") or "")
        if chunk_positive and not graph_positive.startswith(("{", "[")) and (not graph_positive or len(chunk_positive) > len(graph_positive) * 1.5):
            parsed = dict(parsed)
            parsed["positive"] = chunk_positive
            notes.append(f"提示词取自元数据块 {chunk_key}")

    # LoRA 去重 + 本地核对
    seen: set[str] = set()
    loras: list[dict[str, Any]] = []
    for entry in parsed.get("loras", []):
        key = _lora_key(entry["name"])
        if not key or key in seen:
            continue
        seen.add(key)
        local = _match_local(entry["name"], lora_index)
        entry = dict(entry)
        entry["found"] = bool(local)
        entry["local_path"] = local
        if local and entry.get("model_weight") is None:
            entry["model_weight"] = 1.0
        loras.append(entry)

    settings = dict(parsed.get("settings") or {})
    width = size[0] if size else settings.get("width")
    height = size[1] if size else settings.get("height")
    if settings.get("width") is None:
        settings["width"] = width
    if settings.get("height") is None:
        settings["height"] = height

    models = list(parsed.get("models") or [])
    base_model = models[0] if models else None
    base_local = _match_local(base_model, model_index) if base_model else None
    clip_types = [c.get("type") for c in parsed.get("clips") or [] if c.get("type")]
    family = _family(base_model, clip_types)

    missing = [f"LoRA: {l['name']}" for l in loras if not l["found"]]
    if base_model and model_index and not base_local:
        missing.append(f"模型: {base_model}")

    other_loras: list[dict[str, Any]] = []
    for entry in parsed.get("other_loras") or []:
        local = _match_local(entry["name"], lora_index)
        item = dict(entry)
        item["found"] = bool(local)
        item["local_path"] = local
        other_loras.append(item)

    all_notes = list(parsed.get("notes") or []) + notes
    if base_model:
        all_notes.append(f"底模：{base_model}" + ("（本地已找到）" if base_local else "（本地未找到）"))
    if loras:
        found = sum(1 for l in loras if l["found"])
        all_notes.append(f"LoRA {len(loras)} 个，本地 {found} 个")
    if other_loras:
        shown = [l["name"] if len(l["name"]) <= 60 else l["name"][:60] + "…" for l in other_loras[:8]]
        all_notes.append(f"另有 {len(other_loras)} 个 LoRA 在其他分支（未计入 lora_tags）：" + ", ".join(shown))
    if parsed.get("negative_zeroed"):
        if parsed.get("negative_note") == "no_negative":
            all_notes.append("该链路没有 negative 输入（如 BasicGuider），负向不参与采样")
        else:
            all_notes.append("负向被 ConditioningZeroOut 清零（CFG=1 时等同无效）")
    if not _strip_lora_tags(parsed.get("positive") or ""):
        if loras:
            all_notes.append("正向提示词只含 LoRA 标签，已全部拆到 lora_tags")
        else:
            all_notes.append("元数据里没有可恢复的正向提示词")
    if parsed.get("source") == "a1111" and parsed.get("raw_settings", {}).get("Civitai resources"):
        all_notes.append("含 Civitai resources 字段")

    stages = len(parsed.get("samplers") or [])
    report = {
        "file": path or "",
        "size_bytes": os.path.getsize(path) if path and os.path.exists(path) else None,
        "width": width,
        "height": height,
        "megapixels": round((width * height) / 1e6, 2) if width and height else None,
        "orientation": _orientation(width, height),
        "source": parsed.get("source"),
        "positive": _strip_lora_tags(parsed.get("positive") or ""),
        "positive_raw": parsed.get("positive") or "",
        "negative": _strip_lora_tags(parsed.get("negative") or ""),
        "negative_raw": parsed.get("negative") or "",
        "negative_zeroed": bool(parsed.get("negative_zeroed")),
        "negative_note": parsed.get("negative_note"),
        "settings": settings,
        "samplers": parsed.get("samplers") or [],
        "stages": stages,
        "models": models,
        "base_model": base_model,
        "base_model_local": base_local,
        "family": family,
        "clips": parsed.get("clips") or [],
        "vaes": parsed.get("vaes") or [],
        "loras": loras,
        "other_loras": other_loras,
        "missing": missing,
        "raw_settings": parsed.get("raw_settings") or {},
        "notes": all_notes,
        "meta_keys": sorted(k for k in meta if k not in ("__size__",)),
    }
    return report


def analyze(path: str, **kwargs: Any) -> dict[str, Any]:
    meta, size = load_metadata(path)
    return analyze_metadata(meta, path=path, size=size, **kwargs)


# ---------------------------------------------------------------- 文本输出

SOURCE_LABEL = {
    "a1111": "A1111 参数",
    "comfy-api": "ComfyUI API",
    "comfy-workflow": "ComfyUI 工作流",
    "none": "无元数据",
}


def _fmt_weight(value: float | None) -> str:
    return f"{value:g}" if value is not None else "1"


def lora_tags(report: dict[str, Any], with_path: bool = False) -> str:
    parts = []
    for entry in report.get("loras") or []:
        name = entry["name"]
        if with_path and entry.get("local_path"):
            name = strip_model_ext(entry["local_path"])
        else:
            name = strip_model_ext(os.path.basename(name.replace("\\", "/")))
        parts.append(f"<lora:{name}:{_fmt_weight(entry.get('model_weight'))}>")
    return " ".join(parts)


def lora_rows(report: dict[str, Any]) -> str:
    lines = []
    for entry in report.get("loras") or []:
        name = strip_model_ext(os.path.basename(entry["name"].replace("\\", "/")))
        model_w = _fmt_weight(entry.get("model_weight"))
        clip_w = entry.get("clip_weight")
        if clip_w is not None and _num(_fmt_weight(clip_w)) != _num(model_w):
            lines.append(f"{name}:{model_w}:{_fmt_weight(clip_w)}")
        else:
            lines.append(f"{name}:{model_w}")
    return "\n".join(lines)


def category_line(report: dict[str, Any]) -> str:
    source = SOURCE_LABEL.get(report.get("source") or "none", str(report.get("source")))
    width, height = report.get("width"), report.get("height")
    size_txt = f"{report.get('orientation')} {width}×{height}" if width and height else report.get("orientation")
    found = sum(1 for l in report.get("loras") or [] if l.get("found"))
    total = len(report.get("loras") or [])
    bits = [source, size_txt, report.get("family") or "未知"]
    if total:
        bits.append(f"{total} LoRA ({found} 本地)")
    else:
        bits.append("无 LoRA")
    if report.get("stages"):
        bits.append(f"{report['stages']} 段采样")
    if report.get("negative_zeroed"):
        bits.append("无负向" if report.get("negative_note") == "no_negative" else "负向清零")
    return " · ".join(str(b) for b in bits if b)


def summary(report: dict[str, Any], prompt_chars: int = 600) -> str:
    s = report.get("settings") or {}
    lines = [
        f"文件：{report.get('file') or '(无)'}",
        f"图像：{report.get('width')}×{report.get('height')} · {report.get('megapixels')} MP · {report.get('size_bytes') or '?'} bytes",
        f"分类：{category_line(report)}",
        f"元数据字段：{', '.join(report.get('meta_keys') or []) or '(无)'}",
        "",
        f"底模：{report.get('base_model') or '(未记录)'}"
        + (" · 本地 ✅" if report.get("base_model_local") else (" · 本地 ❌" if report.get("base_model") else "")),
    ]
    clip_txt = ", ".join(f"{c.get('name')} [{c.get('type')}]" for c in report.get("clips") or [] if c.get("name"))
    vae_txt = ", ".join(str(v) for v in report.get("vaes") or [] if v)
    if clip_txt:
        lines.append(f"文本编码器：{clip_txt}")
    if vae_txt:
        lines.append(f"VAE：{vae_txt}")
    stage_bits = []
    for idx, stage in enumerate(report.get("samplers") or [], 1):
        part = f"{idx}. #{stage.get('node_id')} {stage.get('class')} · {stage.get('steps')} 步"
        if stage.get("start_at_step") is not None:
            part += f" (start {stage.get('start_at_step')}/end {stage.get('end_at_step')})"
        part += f" · cfg {stage.get('cfg')} · {stage.get('sampler')}/{stage.get('scheduler')} · seed {stage.get('seed')}"
        stage_bits.append(part)
    if stage_bits:
        lines.append("采样：")
        lines.extend("  " + b for b in stage_bits)
    else:
        lines.append(
            f"采样：{s.get('steps')} 步 · cfg {s.get('cfg')} · {s.get('sampler')}/{s.get('scheduler')} · seed {s.get('seed')}"
        )
    loras = report.get("loras") or []
    if loras:
        lines.append("")
        lines.append(f"LoRA（{len(loras)}，本地 {sum(1 for l in loras if l.get('found'))}）：")
        for idx, entry in enumerate(loras, 1):
            flag = "✅" if entry.get("found") else "❌"
            name = entry["name"]
            if len(name) > 80:
                name = name[:80] + "…"
            lines.append(f"  {idx:>2}. {name}  {_fmt_weight(entry.get('model_weight'))}  {flag}")
    else:
        lines.append("")
        lines.append("LoRA：无")
    positive = report.get("positive") or ""
    lines.append("")
    lines.append(f"正向（{len(positive)} 字符）：")
    if positive:
        text = positive if prompt_chars <= 0 or len(positive) <= prompt_chars else positive[:prompt_chars] + " …"
        lines.extend("  " + ln for ln in text.split("\n"))
    else:
        lines.append("  (未记录)")
    negative = report.get("negative") or ""
    no_negative = report.get("negative_note") == "no_negative"
    lines.append("")
    lines.append("负向：" + (
        "(该链路无负向输入)" if no_negative
        else ("(被清零)" if report.get("negative_zeroed") else (f"{len(negative)} 字符" if negative else "(无)"))
    ))
    if negative:
        shown = negative if prompt_chars <= 0 or len(negative) <= prompt_chars else negative[:prompt_chars] + " …"
        lines.extend("  " + ln for ln in shown.split("\n"))
    if report.get("missing"):
        items = [m if len(m) <= 160 else m[:160] + "…" for m in report["missing"][:20]]
        extra = len(report["missing"]) - len(items)
        lines.append("")
        lines.append("缺失：" + "; ".join(items) + (f" …（另 {extra} 项）" if extra > 0 else ""))
    if report.get("notes"):
        lines.append("")
        lines.append("解析备注：")
        for note in report["notes"]:
            lines.append("  - " + (note if len(note) <= 300 else note[:300] + "…"))
    return "\n".join(lines)
