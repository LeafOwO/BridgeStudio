"""intake 导出域：附件下载、长度受限读取与导出类型白名单。"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import socket
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote
from . import availability
from . import importer
from . import libraries as libs
from . import metadata, thumbs
from .errors import CliError, resolve_within
from . import resources

from . import api as _api

IMAGE_TYPES = _api.IMAGE_TYPES
MAX_READ_BYTES = _api.MAX_READ_BYTES
TEXT_TYPES = _api.TEXT_TYPES

def load_settings(*args, **kwargs):
    return getattr(_api, "load_settings")(*args, **kwargs)

def resolve_allowed_path(*args, **kwargs):
    return getattr(_api, "resolve_allowed_path")(*args, **kwargs)

def state_dir(*args, **kwargs):
    return getattr(_api, "state_dir")(*args, **kwargs)

def vault_of(*args, **kwargs):
    return getattr(_api, "vault_of")(*args, **kwargs)

def vault_or_none(*args, **kwargs):
    return getattr(_api, "vault_or_none")(*args, **kwargs)

def _attachment_header(filename: str) -> str:
    """`Content-Disposition`：ASCII 回退 + RFC 5987 UTF-8 文件名（http.server 用 latin-1 编码头）。"""
    ascii_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename) or "download"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"

def _first_existing(roots: list[Path], raw: str) -> Path | None:
    for root in roots:
        candidate = resolve_within(root, raw)
        if candidate is not None and candidate.is_file():
            return candidate
    return None

def _read_limited(path: Path, limit: int = MAX_READ_BYTES) -> bytes:
    # 打开后按句柄复核同文件/普通文件/未在检查后被替换为链接，再按上限读取。
    try:
        with path.open("rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or not os.path.samestat(info, path.lstat()):
                raise CliError("not_found", "文件已更换，请刷新后重试")
            if path.resolve(strict=True) != path:
                raise CliError("not_found", "文件路径已变化，请刷新后重试")
            if info.st_size > limit:
                raise CliError("bad_param", f"文件过大（上限 {limit // (1024 * 1024)} MiB）")
            data = handle.read(limit + 1)
    except CliError:
        raise
    except OSError as error:
        raise CliError("not_found", f"读取文件失败：{error}") from None
    if len(data) > limit:
        raise CliError("bad_param", f"文件过大（上限 {limit // (1024 * 1024)} MiB）")
    return data

def export(kind, path) -> tuple:
    """HTTP GET /export：`kind=md|json|image` → `(200, headers, bytes)`（附件下载）。"""
    kind = str(kind or "").strip().lower()
    raw = str(path or "").strip()
    if not raw:
        raise CliError("bad_param", "缺少 path。", hint="给 md / json / 图片的路径。")

    state = state_dir()
    settings, _settings_file = load_settings(state)

    if kind in ("md", "json"):
        vault = vault_of(None, settings)
        resolved = _first_existing([Path(vault)], raw)
        if resolved is not None:
            # 默认 vault 就是 state：settings/registry 等内部配置不属于可导出资料。
            try:
                internal = {(Path(state) / name).resolve() for name in ("settings.json", "library-registry.json", "style-index.json")}
                if resolved.resolve() in internal or resolved.name.startswith(".intake-sources-"):
                    resolved = None
            except OSError:
                resolved = None
        if resolved is None:
            raise CliError("not_found", f"导出目标不存在：{raw}", hint="确认文件在 vault 内。")
        ext = resolved.suffix.lower().lstrip(".")
        if ext != kind:
            raise CliError("bad_param", f"kind={kind} 与文件扩展名 .{ext} 不匹配。", hint="md 只导 .md，json 只导 .json。")
        data = _read_limited(resolved)
        headers = {
            "Content-Type": TEXT_TYPES[kind],
            "Content-Disposition": _attachment_header(resolved.name),
            "Cache-Control": "no-store",
        }
        return 200, headers, data

    if kind == "image":
        vault = vault_or_none(None, settings)
        resolved = resolve_allowed_path(raw, state, vault)
        ext = resolved.suffix.lower().lstrip(".")
        ctype = IMAGE_TYPES.get(ext)
        if ctype is None:
            raise CliError("bad_param", f"不是可导出的图片：.{ext}", hint="支持 png / jpg / jpeg / webp / gif / bmp。")
        headers = {
            "Content-Type": ctype,
            "Content-Disposition": _attachment_header(resolved.name),
            "Cache-Control": "no-store",
        }
        return 200, headers, _read_limited(resolved)

    raise CliError("bad_param", f"未知 kind：{kind or '(空)'}", hint="只支持 md / json / image。")
