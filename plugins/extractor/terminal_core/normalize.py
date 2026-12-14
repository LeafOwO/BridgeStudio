"""正文归一化与 id 规则（id_scheme_version = 1）。

单一实现：去 BOM → CRLF/CR 统一为 LF → Unicode NFKC → strip →
所有连续 Unicode 空白折叠成一个 ASCII 空格；保留大小写与标点。

保存、导入、迁移都调用 `normalize_text()` 计算 id，未来规则变化必须升
`ID_SCHEME_VERSION` 并提供显式迁移，不允许静默换 id。
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
import uuid

from .errors import E_BAD_TEXT, TerminalCoreError

ID_SCHEME_VERSION = 1

_BOM = "\ufeff"
_WS = re.compile(r"\s+", re.UNICODE)


def strip_bom(text: str) -> str:
    """只去掉开头的一个 BOM（中间出现的 U+FEFF 保留为普通字符）。"""
    if text.startswith(_BOM):
        return text[1:]
    return text


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def normalize_text(text: str) -> str:
    """id 归一化（唯一入口）。非字符串直接报 BAD_TEXT。"""
    if not isinstance(text, str):
        raise TerminalCoreError(E_BAD_TEXT, "正文必须是字符串")
    s = strip_bom(text)
    s = normalize_newlines(s)
    s = unicodedata.normalize("NFKC", s)
    s = s.strip()
    s = _WS.sub(" ", s)
    return s


def prepare_body(text: str) -> str:
    """存储用正文：去 BOM、统一换行、去首尾空白；保留内部换行与字符形态。

    id 仍用 `normalize_text()` 计算，因此仅空白不同的两条会被判重。
    """
    if not isinstance(text, str):
        raise TerminalCoreError(E_BAD_TEXT, "正文必须是字符串")
    s = strip_bom(text)
    s = normalize_newlines(s)
    return s.strip()


def has_blank_line(text: str) -> bool:
    """正文里是否含空行（手动卷无法无损表示，需落 JSONL）。"""
    return re.search(r"\n[^\S\n]*\n", text) is not None


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def text_digest(text: str) -> str:
    """对归一化正文取 sha256。"""
    return sha256_text(normalize_text(text))


def entry_id(library_id: str, text: str) -> str:
    """`<library_id>:<sha256(normalized_text)>`。"""
    if not library_id:
        raise TerminalCoreError(E_BAD_TEXT, "library_id 不能为空")
    return f"{library_id}:{text_digest(text)}"


def new_library_id() -> str:
    return str(uuid.uuid4())


def new_import_id() -> str:
    return uuid.uuid4().hex
