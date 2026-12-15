"""文本规则：共享 trim、占位译文、乱码判定、归一化与 FNV 证据指纹。"""
from __future__ import annotations

import re

# ECMAScript WhiteSpace + LineTerminator 完整集合（与前端/抽取器共享同一字符集）。
_TRIM_CHARS = (
    "\t\n\x0b\x0c\r \u00a0\u1680"
    + "".join(chr(c) for c in range(0x2000, 0x200B))
    + "\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_ESCAPED = re.escape(_TRIM_CHARS)
TRIM_RE = re.compile("^[" + _ESCAPED + "]+|[" + _ESCAPED + "]+$")
_SPACE_OR_UNDERSCORE_RE = re.compile(r"[\s_]+")
_SPACE_RE = re.compile(r"\s+")


def trim_shared(value) -> str:
    if not isinstance(value, str):
        return ""
    return TRIM_RE.sub("", value)


def normalize_name(value) -> str:
    text = trim_shared(value)
    return text.lower().replace("_", " ")


def is_placeholder_translation(name, translated, source) -> bool:
    return source != "identity" and normalize_name(name) == normalize_name(translated)


def is_gibberish(value) -> bool:
    if not isinstance(value, str):
        return False
    chars = [
        ch for ch in value
        if ("\u4e00" <= ch <= "\u9fff") or ("A" <= ch <= "Z") or ("a" <= ch <= "z") or ("0" <= ch <= "9")
    ]
    if len(chars) < 8:
        return False
    if len(set(chars)) <= 2:
        return True
    run = 1
    for i in range(1, len(chars)):
        run = run + 1 if chars[i] == chars[i - 1] else 1
        if run >= 6:
            return True
    return False


def display_name(name, translated=None) -> str:
    text = name if isinstance(name, str) else str(name or "")
    translated_text = translated.strip() if isinstance(translated, str) else ""
    if translated_text and not is_gibberish(translated_text):
        return translated_text
    return text.replace("_", " ")


def normalize_tag_list(values) -> dict:
    if not isinstance(values, list):
        return {"ok": False, "error": "empty"}
    tags = []
    seen = set()
    for value in values:
        if not isinstance(value, str):
            continue
        text = trim_shared(value)
        if not text or text in seen:
            continue
        seen.add(text)
        tags.append(text)
    if not tags:
        return {"ok": False, "error": "empty"}
    if len(tags) > 200:
        return {"ok": False, "error": "too_many"}
    for text in tags:
        if len(text) > 256:
            return {"ok": False, "error": "too_long_item"}
    joined = ", ".join(tags)
    if len(joined) > 200000:
        return {"ok": False, "error": "too_long_total"}
    return {"ok": True, "tags": tags}


def js_len(value) -> int:
    text = value if isinstance(value, str) else str(value)
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def fnv1a64_utf16_hex(value) -> str:
    text = value if isinstance(value, str) else str(value)
    data = text.encode("utf-16-le", "surrogatepass")
    h = 14695981039346656037
    mask = 0xFFFFFFFFFFFFFFFF
    for i in range(0, len(data), 2):
        unit = data[i] | (data[i + 1] << 8)
        h ^= unit
        h = (h * 1099511628211) & mask
    return format(h, "016x")


def evidence_fingerprint(kind: str, character_work: str) -> str:
    joined = f"{js_len(kind)}:{kind}|{js_len(character_work)}:{character_work}"
    return "ev-" + fnv1a64_utf16_hex(joined)


def safe_basename(value) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip().replace("\\", "/")
    return text.rsplit("/", 1)[-1]


_SAFE_REL_RE = re.compile(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*$")


def sanitize_generated_by(value) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or len(text) > 120:
        return ""
    if "\\" in text or ":" in text or not _SAFE_REL_RE.match(text):
        return ""
    if any(part == ".." for part in text.split("/")):
        return ""
    return text
