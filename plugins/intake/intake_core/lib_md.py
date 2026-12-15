"""画风 Markdown 结构解析公共层：围栏/header/备注区判定与结构文本清洗。"""
from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from .errors import CliError, resolve_within


def _structure_text(text: str, *, header_only: bool = False) -> str:
    """结构元数据扫描用文本：围栏（``` / ~~~）内的行清空；`header_only` 只留 header 块。

    提示词正文写在围栏里，正文里完全可能出现 `<!-- intake-clip-map: ... -->`、
    `<!-- intake-src-sha1: ... -->`、`- 示例图：x.png` 这类同形状文本。原先这些
    结构行都是全文件 `re.search`，正文一旦撞形状就会被当元数据读，把判重指纹与
    样图路径带偏。行数保持不变，行号仍与原文对齐。
    """
    lines = str(text or "").splitlines()
    fences = _fence_flags(lines)
    end = _header_end(lines, fences) if header_only else len(lines)
    return "\n".join("" if fences[index] else lines[index] for index in range(end))

_BOM = b"\xef\xbb\xbf"

_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")

_H2_RE = re.compile(r"^ {0,3}##(?!#)\s")

_TITLE_LINE_RE = re.compile(r"^#\s+")

_PIN_LINE_RE = re.compile(r"^-\s*\*\*置顶\*\*\s*[：:]")

_NOTE_LINE_RE = re.compile(r"^-\s*\*\*备注\*\*\s*[：:][ \t]*([^\r\n]*)")

_NOTE_HEAD_RE = re.compile(r"^ {0,3}##(?!#)\s*备注")

def _fence_flags(lines: list[str]) -> list[bool]:
    """每行是否属于 fenced code block（``` / ~~~ 的开关行与块内行都算）。

    代码块里可能出现 `# xxx` / `- **备注**：xxx` / `- **触发词**：xxx`，那是
    提示词正文；单行编辑只许碰正文之外的结构行，凡是 flags 为 True 的行一律跳过。
    """
    flags = [False] * len(lines)
    fence_char = ""
    fence_len = 0
    for index, current in enumerate(lines):
        match = _FENCE_RE.match(current)
        if fence_char:
            flags[index] = True
            if (
                match
                and match.group(1)[0] == fence_char
                and len(match.group(1)) >= fence_len
                and not match.group(2).strip()
            ):
                fence_char = ""
                fence_len = 0
            continue
        if match is None:
            continue
        marker, info = match.group(1), match.group(2)
        if marker[0] == "`" and "`" in info:
            continue  # CommonMark：反引号围栏的 info string 不允许再出现反引号
        fence_char = marker[0]
        fence_len = len(marker)
        flags[index] = True
    return flags

def _header_end(lines: list[str], fences: list[bool]) -> int:
    """头部块终点：第一个一级以下的 `## ` 标题行（围栏内不算）。"""
    for index, current in enumerate(lines):
        if not fences[index] and _H2_RE.match(current):
            return index
    return len(lines)

def _note_section(lines: list[str], fences: list[bool]) -> tuple[int | None, int]:
    """`## 备注` 节的 `(标题行号, 节尾行号)`；没有该节返回 `(None, len(lines))`。"""
    heading = None
    for index, current in enumerate(lines):
        if not fences[index] and _NOTE_HEAD_RE.match(current):
            heading = index
            break
    if heading is None:
        return None, len(lines)
    end = len(lines)
    for index in range(heading + 1, len(lines)):
        if not fences[index] and _H2_RE.match(lines[index]):
            end = index
            break
    return heading, end

def _clean_path_value(value: str) -> str:
    text = str(value or "").strip().strip("`'\"“”")
    return text.rstrip("。，,；;、 ").strip("`'\"“”")

def _md_image(text: str) -> str:
    """`- 示例图：<相对路径>`；围栏内的同形状行是正文，不算。"""
    match = re.search(r"(?m)^-\s*(?:\*\*)?示例图(?:\*\*)?\s*[：:]\s*(.*)$",
                      _structure_text(text))
    return _clean_path_value(match.group(1)) if match else ""
