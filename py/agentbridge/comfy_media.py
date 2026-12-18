"""输出媒体识别、路径检查与文件发现。"""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any
from . import pathsafe
from .output import CliError, E_NOT_FOUND


_MEDIA_EXT_IMAGE = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
_MEDIA_EXT_VIDEO = {".mp4", ".webm", ".mkv", ".mov"}
_DISCOVER_EXT = _MEDIA_EXT_IMAGE | _MEDIA_EXT_VIDEO
_MIME_BY_EXT = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
    ".mp4": "video/mp4", ".mov": "video/quicktime",
    ".webm": "video/webm", ".mkv": "video/x-matroska",
    ".mp3": "audio/mpeg", ".flac": "audio/flac", ".opus": "audio/ogg",
    ".ogg": "audio/ogg", ".wav": "audio/wav",
}
_MAGIC_BY_EXT = {
    ".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp",
    ".gif": "gif", ".bmp": "bmp", ".mp4": "isobmff", ".mov": "isobmff",
    ".webm": "ebml", ".mkv": "ebml", ".mp3": "mp3", ".flac": "flac",
    ".opus": "ogg", ".ogg": "ogg", ".wav": "wav",
}


_SILENT_DIR_ENTRIES = 2000
_SILENT_FILES_TOTAL = 8000
_SILENT_DIRS_TOTAL = 64
_SILENT_MATCHES = 64


def posix_sub(value: Any) -> str:
    """把 subfolder 归一成相对 POSIX 片段；空/'.' 归空串。"""
    text = str(value or "").replace("\\", "/").strip("/")
    while "//" in text:
        text = text.replace("//", "/")
    if text in ("", "."):
        return ""
    return text


def norm_sub(value: Any) -> str:
    return posix_sub(value).casefold()


def is_link_or_reparse(st: os.stat_result) -> bool:
    """符号链接 / Windows 重解析点（junction 等）一律拒绝。"""
    try:
        if stat.S_ISLNK(st.st_mode):
            return True
        return bool(getattr(st, "st_file_attributes", 0)
                    & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    except Exception:
        return True


def check_components(root: Path | str, rel: str) -> tuple[bool, bool]:
    """检查 root 下相对路径 rel 的组件；返回 (ok, exists)。

    ok=False：已存在组件是符号链接/重解析点、中间段不是目录、段非法或无法核验；
    组件缺失（FileNotFoundError）返回 (True, False)，由调用方决定代理或忽略。
    """
    text = str(rel or "").replace("\\", "/").strip("/")
    if text in ("", "."):
        try:
            return True, Path(root).exists()
        except OSError:
            return False, False
    parts = text.split("/")
    if any(part in ("", ".", "..") or ":" in part for part in parts):
        return False, False
    current = Path(root)
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            return True, False
        except OSError:
            return False, False
        if is_link_or_reparse(info):
            return False, False
        if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
            return False, False
    return True, True


def _safe_filename(value: Any) -> bool:
    if not isinstance(value, str) or not value or len(value) > 255:
        return False
    if value != value.strip() or value in (".", "..") or ".." in value:
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 or ch in '/\\:*?"<>|' for ch in value):
        return False
    return True


def _safe_subfolder(value: Any) -> str | None:
    if value is None:
        return ""
    if not isinstance(value, str):
        return None
    text = value.replace("\\", "/").strip("/")
    if text in ("", "."):
        return ""
    parts = text.split("/")
    if len(parts) > 8:
        return None
    for part in parts:
        if not part or part in (".", "..") or len(part) > 120:
            return None
        if ":" in part or any(ord(ch) < 32 or ord(ch) == 127 for ch in part):
            return None
    return "/".join(parts)


def _rel_under(root: Path, raw: Any) -> str | None:
    """把绝对/相对路径文本转成 root 下的相对 POSIX 路径（按字面路径判断，不解析链接）。"""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    root_abs = os.path.abspath(str(root))
    if os.path.isabs(text):
        target_abs = os.path.abspath(text)
        try:
            if os.path.commonpath([os.path.normcase(root_abs), os.path.normcase(target_abs)]) != os.path.normcase(root_abs):
                return None
        except ValueError:
            return None
        rel = os.path.relpath(target_abs, root_abs)
        if rel in ("", "."):
            return None
        return rel.replace("\\", "/")
    rel = text.replace("\\", "/").strip("/")
    if not rel or rel == ".":
        return None
    return rel


def _detect_magic_family(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if len(data) >= 12 and data[:4] == b"RIFF":
        if data[8:12] == b"WEBP":
            return "webp"
        if data[8:12] == b"WAVE":
            return "wav"
    if data.startswith(b"BM"):
        return "bmp"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return "isobmff"
    if data.startswith(b"\x1aE\xdf\xa3"):
        return "ebml"
    if data.startswith(b"fLaC"):
        return "flac"
    if data.startswith(b"OggS"):
        return "ogg"
    if data.startswith(b"ID3") or (len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0):
        return "mp3"
    return None


def _media_mime_for(filename: str, data: bytes, content_type: Any) -> str:
    suffix = Path(str(filename)).suffix.lower()
    expected = _MAGIC_BY_EXT.get(suffix)
    mime = _MIME_BY_EXT.get(suffix)
    if not expected or not mime:
        raise CliError(E_NOT_FOUND, "不是可预览的媒体文件")
    family = _detect_magic_family(data)
    if family != expected:
        raise CliError(E_NOT_FOUND, "不是可预览的媒体文件")
    if content_type:
        ct = str(content_type).split(";")[0].strip().lower()
        if ct and ct != "application/octet-stream":
            if "/" not in ct or ct.split("/")[0] not in ("image", "video", "audio"):
                raise CliError(E_NOT_FOUND, "不是可预览的媒体文件")
            if ct.split("/")[0] != mime.split("/")[0]:
                raise CliError(E_NOT_FOUND, "不是可预览的媒体文件")
    return mime


def _header_value(headers: Any, name: str) -> Any:
    if not headers:
        return None
    try:
        value = headers.get(name)
        if value is not None:
            return value
        low = name.lower()
        for key, item in headers.items():
            if str(key).lower() == low:
                return item
    except Exception:
        return None
    return None


def _history_graph(hist: dict) -> tuple[dict | None, str | None]:
    prompt = hist.get("prompt")
    if isinstance(prompt, (list, tuple)) and len(prompt) >= 3 and isinstance(prompt[2], dict):
        pid = prompt[1] if isinstance(prompt[1], str) and prompt[1] else None
        return (prompt[2] or None), pid
    if isinstance(prompt, dict):
        return (prompt or None), None
    return None, None


def _execution_window(status: Any) -> tuple[float, float] | None:
    if not isinstance(status, dict):
        return None
    messages = status.get("messages")
    if not isinstance(messages, list):
        return None
    start = end = None
    for entry in messages:
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            continue
        event, data = entry[0], entry[1]
        if not isinstance(data, dict):
            continue
        ts = data.get("timestamp")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            continue
        if event == "execution_start" and start is None:
            start = float(ts)
        elif event == "execution_success" and end is None:
            end = float(ts)
    if start is None or end is None:
        return None
    lower, upper = start / 1000.0 - 1.0, end / 1000.0 + 1.0
    if upper < lower:
        return None
    return lower, upper


def _resolve_input_string(inputs: dict, key: str, graph: dict) -> str | None:
    value = inputs.get(key)
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)) and len(value) == 2 and isinstance(value[0], (str, int)):
        node = graph.get(str(value[0]))
        if isinstance(node, dict) and isinstance(node.get("inputs"), dict):
            candidates = [v for k, v in node["inputs"].items()
                          if k in ("value", "text", "string") and isinstance(v, str)]
            unique = list(dict.fromkeys(candidates))
            if len(unique) == 1:
                return unique[0]
    return None


def _dir_ok(root: Path, rel: str) -> Path | None:
    ok, exists = check_components(root, rel)
    if not (ok and exists):
        return None
    target = root / rel if rel else root
    try:
        info = os.lstat(target)
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode) or is_link_or_reparse(info):
        return None
    return target


def _match_basename(name: str, base: str | None, wildcard: bool) -> bool:
    if wildcard or not base:
        return True
    if not name.startswith(base):
        return False
    if len(name) > len(base) and name[len(base)] not in "_-.":
        return False
    return True


def _abs_rel_or_root(root: Path, value: str) -> str | None:
    try:
        root_abs = os.path.normcase(os.path.abspath(str(root)))
        val_abs = os.path.normcase(os.path.abspath(str(value)))
        if val_abs == root_abs:
            return ""
    except (OSError, ValueError):
        return None
    return _rel_under(root, value)


def _node_scan_plan(root: Path, inputs: dict, graph: dict) -> tuple[str, str, str | None, bool] | None:
    """解析候选保存节点的扫描目录与前缀；返回 (mode, start_rel, base, wildcard) 或 None（跳过）。"""
    base_rel = ""
    base_mode = "dir"
    if "output_folder" in inputs:
        raw = inputs.get("output_folder")
        if isinstance(raw, (list, tuple)) or not isinstance(raw, str):
            return None
        value = raw.strip()
        if ".." in value.replace("\\", "/").split("/"):
            return None
        if value and value.lower() not in ("none", ".") and value != "output":
            if os.path.isabs(value) or ":" in value:
                rel = _abs_rel_or_root(root, value)
                if rel is None:
                    return None
                base_rel = rel
            else:
                base_rel = ""
        else:
            base_rel = ""
    if "output_path" in inputs:
        raw = inputs.get("output_path")
        if isinstance(raw, (list, tuple)) or not isinstance(raw, str):
            return None
        value = raw.strip()
        if ".." in value.replace("\\", "/").split("/"):
            return None
        if value == "" or value.lower() in ("none", "."):
            pass
        elif any(tok in value for tok in "%[{"):
            base_mode = "unknown"
        elif os.path.isabs(value) or ":" in value:
            rel = _abs_rel_or_root(root, value)
            if rel is None:
                return None
            base_rel = rel
        else:
            rel = posix_sub(value)
            if not rel or any(part in ("", ".", "..") for part in rel.split("/")):
                return None
            base_rel = rel
    prefix_raw = _resolve_input_string(inputs, "filename_prefix", graph)
    base: str | None = None
    wildcard = True
    prefix_dir = ""
    dir_has_ph = False
    if isinstance(prefix_raw, str) and prefix_raw:
        p = prefix_raw.replace("\\", "/")
        if os.path.isabs(p) or ":" in p:
            return None
        dir_part, base_part = (p.rsplit("/", 1) if "/" in p else ("", p))
        dir_has_ph = any(tok in dir_part for tok in "%[{")
        base_has_ph = any(tok in base_part for tok in "%[{")
        if dir_part and not dir_has_ph:
            if any(part in ("", ".", "..") for part in dir_part.split("/")):
                return None
            prefix_dir = posix_sub(dir_part)
        if base_part and not base_has_ph:
            base, wildcard = base_part, False
        else:
            base, wildcard = None, True
    if "filename_number_start" in inputs:
        val = inputs.get("filename_number_start")
        if not (val is False or (isinstance(val, str) and val.strip().lower() == "false")):
            base, wildcard = None, True
    if base_mode == "unknown":
        return "recursive", "", base, wildcard
    combined = f"{base_rel}/{prefix_dir}" if base_rel and prefix_dir else (base_rel or prefix_dir)
    if dir_has_ph:
        return "recursive", base_rel, base, wildcard
    return "dir", combined, base, wildcard


def _scan_silent_files(root: Path, mode: str, start_rel: str, base: str | None, wildcard: bool,
                       window: tuple[float, float], taken: set[tuple]) -> list[tuple]:
    """按目录/前缀/时间窗有界扫描候选保存文件；命中即写入 taken 防重复归属。"""
    matches: list[tuple] = []
    if _dir_ok(root, start_rel) is None:
        return matches
    low, high = window
    recursive = mode == "recursive"
    stack = [start_rel]
    dirs_visited = 0
    files_checked = 0
    while stack and dirs_visited < _SILENT_DIRS_TOTAL and files_checked < _SILENT_FILES_TOTAL:
        rel_dir = stack.pop()
        dirs_visited += 1
        dir_path = root / rel_dir if rel_dir else root
        entries = 0
        try:
            iterator = os.scandir(dir_path)
        except OSError:
            continue
        with iterator:
            for entry in iterator:
                entries += 1
                if entries > _SILENT_DIR_ENTRIES:
                    break
                try:
                    name = entry.name
                    is_dir = entry.is_dir(follow_symlinks=False)
                    is_file = entry.is_file(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    if not recursive or name.startswith("."):
                        continue
                    child_rel = f"{rel_dir}/{name}" if rel_dir else name
                    if _dir_ok(root, child_rel) is not None:
                        stack.append(child_rel)
                    continue
                if not is_file:
                    continue
                files_checked += 1
                if files_checked > _SILENT_FILES_TOTAL:
                    break
                suffix = Path(name).suffix.lower()
                if suffix not in _DISCOVER_EXT:
                    continue
                if not _match_basename(name, base, wildcard):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if is_link_or_reparse(info):
                    continue
                if not (low <= info.st_mtime <= high):
                    continue
                rel = f"{rel_dir}/{name}" if rel_dir else name
                sub = posix_sub(Path(rel).parent.as_posix())
                key = ("output", norm_sub(sub), name.casefold())
                if key in taken:
                    continue
                target = pathsafe.resolve_within(root, rel)
                if target is None:
                    continue
                taken.add(key)
                matches.append((info.st_mtime, name, sub, key, str(target)))
                if len(matches) >= _SILENT_MATCHES:
                    return matches
        if not recursive:
            break
    return matches
