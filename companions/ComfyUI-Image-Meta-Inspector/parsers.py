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
    if text.lstrip().startswith(("{", "[")):
        return text.strip()
    cleaned = re.sub(r"[ \t]+", " ", LORA_TAG_RE.sub(" ", text))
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


_LAYOUT_KEYS = ("layout_json", "json_prompt", "prompt_json", "bbox_prompt", "bbox_json", "layout", "moss_prompt")


def _json_prompt_text(raw: str) -> str:
    # Keep the original token stream, including large numbers, escapes and unknown fields.
    return raw.strip()


def _layout_input(inputs, negative):
    for key in (*_LAYOUT_KEYS, "negative" if negative else "positive", "text", "prompt", "value", "string"):
        value = inputs.get(key)
        if isinstance(value, dict):
            return json.dumps(value, ensure_ascii=False)
        if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
            return value.strip()
    return ""


def _collect_text(nodes: dict[str, dict], link: Any, seen: set[str] | None = None, depth: int = 0,
                  flags: dict[str, bool] | None = None) -> tuple[list[str], bool]:
    """顺着条件链收集文本段；JoinString* 会按 delimiter 拼好。

    flags 回传兜底来源（temp_str_fallback），供上层在 notes 里标注。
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
                sub, z = _collect_text(nodes, val, seen, depth + 1, flags)
                segs += sub
                zeroed = zeroed or z
        return segs, True

    low = ctype.lower()
    negative = bool(flags and flags.get("negative"))
    layout = _layout_input(ins, negative)
    if layout:
        return [layout], False
    if ("join" in low and "string" in low) or "concatenate" in low:
        parts: list[str] = []
        for key in _text_part_keys(ins):
            val = ins[key]
            if _is_link(val):
                sub, z = _collect_text(nodes, val, seen, depth + 1, flags)
                zeroed = zeroed or z
                if sub and sub[0].strip():
                    parts.append(sub[0].strip())
            elif isinstance(val, str) and val.strip():
                chunk = _json_prompt_text(val) if val.lstrip().startswith("{") else val.strip()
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

    for key in (*TEXT_FIELDS, "negative"):
        if key == ("positive" if negative else "negative"):
            continue
        val = ins.get(key)
        if isinstance(val, str) and val.strip():
            chunk = val.strip()
            # PrimitiveStringMultiline 常被用来塞结构化提示词 JSON
            if chunk.startswith("{") and chunk.endswith("}"):
                parsed = _json_prompt_text(chunk)
                if parsed:
                    chunk = parsed
            collected.append(chunk)
    # 插件自定义键（如 K2EditorialBuilder 的 k2ed_提示词 / anima_v3_prompt 的 JSON 封装）
    json_meta = False
    for key, val in ins.items():
        if not isinstance(val, str) or not val.strip() or key in TEXT_FIELDS:
            continue
        if ("negative" in key.lower()) != negative:
            continue
        if not re.search(r"(?i)(prompt|提示词)", key):
            continue
        if val.lstrip().startswith(("{", "[")):
            chunk = _json_prompt_text(val)
            if chunk and chunk not in collected:
                collected.append(chunk)
                json_meta = True
            continue
        if val.strip() not in collected:
            collected.append(val.strip())
    # 多行文本节点（promptComposerTextMultiple 的 text_1..N）
    if not collected:
        for key in _text_part_keys(ins):
            val = ins[key]
            if isinstance(val, str) and val.strip():
                chunk = _json_prompt_text(val) if val.lstrip().startswith("{") else val.strip()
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
        if key == ("positive" if negative else "negative"):
            continue
        if key in ("clip", "vae", "model", "samples", "latent_image", "image"):
            continue
        if _is_link(val):
            sub, z = _collect_text(nodes, val, seen, depth + 1, flags)
            segs += sub
            zeroed = zeroed or z
    return segs, zeroed


def _unwrap(value: Any) -> Any:
    """LoraManager/部分节点会把值包成 {"__value__": ...}。"""
    if isinstance(value, dict) and "__value__" in value:
        return value["__value__"]
    return value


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


def _loras_of_node(node: dict) -> list[dict[str, Any]]:
    ins = node.get("inputs") or {}
    out: list[dict[str, Any]] = []

    def add(name: str, mw: Any, cw: Any, origin: str = "node") -> None:
        name = (name or "").strip()
        if not name:
            return
        mw_f, cw_f = _num(mw), _num(cw)
        out.append({"name": name, "model_weight": mw_f, "clip_weight": cw_f if cw_f is not None else mw_f, "origin": origin})

    for name, mw, cw, origin in _stack_entries(ins):
        add(name, mw, cw, origin)

    stack = ins.get("loras") if not any(x["origin"] == "lora_manager" for x in out) else None
    if isinstance(stack, str):
        text = stack.strip()
        try:
            stack = json.loads(text)
        except ValueError:
            try:
                stack = ast.literal_eval(text[:200_000]) if len(text) <= 200_000 else None  # LoraManager 有时写 Python repr（单引号）
            except (ValueError, SyntaxError):
                stack = None
    stack = _unwrap(stack)
    if isinstance(stack, list):
        for item in stack:
            if not isinstance(item, dict):
                continue
            if item.get("active") is False:
                continue
            add(_unwrap(item.get("name") or item.get("lora_name") or ""),
                _unwrap(item.get("strength")), _unwrap(item.get("clipStrength")), "lora_manager")

    lora_name = ins.get("lora_name")
    if not isinstance(lora_name, str):
        lora_name = ins.get("lora_名称")
    if isinstance(lora_name, str):
        add(lora_name, ins.get("strength_model", ins.get("模型_强度")), ins.get("strength_clip"))

    # rgthree Power Lora Loader 之类的嵌套 dict
    def scan(val: Any) -> None:
        if isinstance(val, dict):
            low = {str(k).lower(): k for k in val}
            name_key = low.get("lora") or low.get("lora_name")
            if name_key and any(k in low for k in ("strength", "model_strength", "lora_weight")):
                on = val.get(low.get("on", "__missing__"), val.get(low.get("active", "__missing__"), val.get(low.get("enabled", "__missing__"), True)))
                if on is not False:
                    strength_key = low.get("strength") or low.get("model_strength") or low.get("lora_weight")
                    add(val.get(name_key), val.get(strength_key), val.get(low.get("clip_strength") or low.get("strength_clip")))
            for item in val.values():
                scan(item)
        elif isinstance(val, list):
            for item in val:
                scan(item)

    scan({k: v for k, v in ins.items() if k not in ("lora_loader_data", "lora_stack", "lora_data", "lora_list", "loras") and not re.fullmatch(r"lora_?\d+", k, re.I)})

    text = ins.get("text")
    if isinstance(text, str):
        for entry in _parse_lora_tags(text):
            entry["origin"] = "text_widget"
            out.append(entry)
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
            neg_segs, zeroed = _collect_text(nodes, fb.get("negative"), flags={"negative": True})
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
        cur_ins = nodes[cursor].get("inputs") or {}
        link = bindings[cursor]["model"] if cursor in bindings else cur_ins.get("model")
        if not _is_link(link):
            link = cur_ins.get("模型")
        cursor = link[0] if _is_link(link) else None
    loras: list[dict[str, Any]] = []
    for nid in reversed(chain):
        loras += _loras_of_node(nodes[nid])

    # 链外（其他分支，例如二段式里第一段的 LoRA）单独记，混进去会污染最终栈
    chain_names = {_lora_key(l["name"]) for l in loras}
    other_loras: list[dict[str, Any]] = []
    for nid, node in nodes.items():
        if nid in chain:
            continue
        ctype = node.get("class_type", "").lower()
        if any(h in ctype for h in LORA_CLASS_HINTS):
            for entry in _loras_of_node(node):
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
        names = WIDGET_SCHEMAS.get(ctype, [])
        ins: dict[str, Any] = {}
        if isinstance(values, list):
            for idx, name in enumerate(names):
                if idx < len(values) and not name.startswith("__"):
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
        # UI 图里文本节点常无 link，只靠 widgets_values 已进 inputs.text / positive，直接扫
        texts: list[str] = []
        for n in nodes.values():
            for key in ("text", "positive"):
                value = n["inputs"].get(key)
                if isinstance(value, str) and value.strip():
                    texts.append(value.strip())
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
        if val.lstrip().startswith("{"):
            obj = _load_json(val)
            if isinstance(obj, dict):
                for field in ("positive", "prompt", "text", "caption"):
                    if isinstance(obj.get(field), str) and obj[field].strip():
                        text = obj[field].strip()
                        break
        else:
            text = _unescape_text(val).strip()
        if len(text) >= 40 and not text.startswith(("{", "[")):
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
