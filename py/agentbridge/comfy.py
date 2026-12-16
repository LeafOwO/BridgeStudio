"""ComfyUI HTTP 客户端：提交 / 等待 / 队列 / 历史 / 上传 / 任务诊断 / 输出。

只依赖 `requests`，不碰 ComfyUI 进程。所有网络异常都翻译成本项目的错误码，
这样上层（CLI / Web）不用再判断 `requests` 的异常类型。

两个版本面：`/api/jobs/*` 是 ComfyUI 0.3.x 之后才有的（节点级失败信息、原子取消），
老版本会自动回落到 `/history` + `/interrupt`，调用方不用关心。
"""

from __future__ import annotations

import json
import os
import stat
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote

from . import config, pathsafe
from .output import (
    CliError,
    E_BAD_PARAM,
    E_COMFY_DOWN,
    E_COMFY_HTTP,
    E_COMFY_TIMEOUT,
    E_EXECUTION_FAILED,
    E_IMAGE_MISSING,
    E_INTERRUPTED,
    E_INTERNAL,
    E_NOT_FOUND,
    E_TOO_LARGE,
    E_UPLOAD_FAILED,
)

# 输出节点用的键名 → 给调用方看的类别。ComfyUI 官方前端也按这套分。
_MEDIA_KIND = {
    "images": "image",
    "gifs": "video",      # VHS / AnimateDiff / 动图都落在这里
    "video": "video",
    "audio": "audio",
    "3d": "3d",
    "text": "text",
    "string": "text",
}

_PROCESS_CLIENT_ID = f"agent-bridge-{uuid.uuid4().hex[:8]}"
_PREVIEW_METHODS = {"default", "none", "auto", "latent2rgb", "taesd"}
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
_SILENT_CACHE_LOCK = threading.Lock()
_SILENT_CACHE: "OrderedDict[tuple[str, str], tuple[float, float, list[dict]]]" = OrderedDict()
_SILENT_CACHE_LIMIT = 128
_SILENT_TTL = 300.0
_SILENT_EMPTY_TTL = 30.0
_SILENT_DIR_ENTRIES = 2000
_SILENT_FILES_TOTAL = 8000
_SILENT_DIRS_TOTAL = 64
_SILENT_MATCHES = 64


def bridge_client_id() -> str:
    """提交 /prompt 与进度 WS 共用的 client_id；默认/空值用进程唯一值。"""
    raw = str(config.get("client_id") or "").strip()
    if not raw or raw == "agent-bridge":
        return _PROCESS_CLIENT_ID
    return raw


def preview_method_setting() -> str:
    """读取生成时实时预览方法；缺省用 latent2rgb，空串等同 default（不写字段）。"""
    raw_value = config.get("preview_method", None)
    if raw_value is None:
        return "latent2rgb"
    raw = str(raw_value).strip().lower()
    if raw == "":
        return "default"
    if raw in _PREVIEW_METHODS:
        return raw
    return "latent2rgb"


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

# ---------- 进程内共享缓存（2026-11 性能修复）----------
# `/object_info/<class>` 是面板枚举模型/采样器的唯一来源。真实环境里一次
# 全量 `/object_info` 几十 MB，按类拉已经小很多，但轮询仍会重复拉同一份；
# 这里按 (base_url, class) 做 60s TTL + 单飞，多个请求只打一次上游。
OBJECT_INFO_TTL = 60.0
OBJECT_INFO_MISS_TTL = 10.0
OBJECT_INFO_CACHE_LIMIT = 256
_obj_lock = threading.Lock()
_obj_cache: dict[tuple[str, str], tuple[float, dict]] = {}
_obj_class_locks: dict[tuple[str, str], threading.Lock] = {}


def _prune_object_cache_locked(now: float) -> None:
    """调用方须持有 _obj_lock：移除长期不用的节点类缓存与未被占用的类锁。"""
    cutoff = now - max(OBJECT_INFO_TTL, OBJECT_INFO_MISS_TTL) * 4
    for key, (ts, _data) in list(_obj_cache.items()):
        if ts < cutoff:
            _obj_cache.pop(key, None)
    overflow = len(_obj_cache) - OBJECT_INFO_CACHE_LIMIT
    if overflow > 0:
        for _ts, key in sorted((ts, key) for key, (ts, _data) in _obj_cache.items())[:overflow]:
            _obj_cache.pop(key, None)
    if len(_obj_class_locks) > OBJECT_INFO_CACHE_LIMIT * 2:
        for key in list(_obj_class_locks):
            if key not in _obj_cache and not _obj_class_locks[key].locked():
                _obj_class_locks.pop(key, None)

# `/api/jobs` 探测结果按 base_url 共享：以前每个 ComfyClient 实例都探一次，
# 面板每次请求 new 一个 client，等于每次白打一个 5s 超时的请求。
JOBS_API_TTL = 60.0
_jobs_lock = threading.Lock()
_jobs_cache: dict[str, tuple[float, bool]] = {}

_QUEUE_RUNNING = {"running", "in_progress", "executing", "started", "processing"}
_QUEUE_PENDING = {"pending", "queued", "waiting", "created"}
_QUEUE_DONE = {
    "completed", "complete", "done", "success", "succeeded",
    "failed", "error", "cancelled", "canceled",
}


def _rq():
    """延迟加载 requests：纯 import（能力查询 / 离线面板）不该被缺依赖卡住。"""
    try:
        import requests
    except ImportError as exc:
        raise CliError(
            E_INTERNAL,
            "缺少依赖 requests：先 `pip install -r requirements.txt` 再启动 Web 面板。",
        ) from exc
    return requests


class ComfyClient:
    def __init__(self, base_url: str | None = None, timeout: float = 20.0):
        cfg = config.load()
        self.base_url = (base_url or cfg["comfy_url"]).rstrip("/")
        self.timeout = timeout
        self.client_id = bridge_client_id()
        self._session = _rq().Session()
        # 本机回环上游不读取环境代理，避免工作流/提示词被系统代理转发。
        try:
            from urllib.parse import urlsplit
            host = (urlsplit(self.base_url).hostname or "").lower()
            if host in ("127.0.0.1", "localhost", "::1"):
                self._session.trust_env = False
        except Exception:
            pass
        # `/api/jobs/*` 是 ComfyUI 0.3.x 之后的新接口，老版本没有：探测一次就记住
        self._jobs_api: bool | None = None

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}" if path.startswith("/") else f"{self.base_url}/{path}"

    def get(self, path: str, **params) -> Any:
        try:
            r = self._session.get(
                self._url(path), params=params or None, timeout=self.timeout, allow_redirects=False
            )
        except _rq().ConnectionError:
            raise CliError(E_COMFY_DOWN, f"连不上 ComfyUI：{self.base_url}")
        except _rq().Timeout:
            raise CliError(E_COMFY_TIMEOUT, f"请求超时：{path}")
        if r.status_code >= 300:
            raise CliError(
                E_COMFY_HTTP,
                f"ComfyUI {path} 返回 {r.status_code}",
                data={"body": r.text[:800]},
            )
        if not r.content:
            return None
        try:
            return r.json()
        except ValueError:
            raise CliError(E_COMFY_HTTP, f"ComfyUI {path} 返回了非 JSON 响应")

    def post(self, path: str, payload: dict) -> Any:
        try:
            r = self._session.post(
                self._url(path), json=payload, timeout=self.timeout, allow_redirects=False
            )
        except _rq().ConnectionError:
            raise CliError(E_COMFY_DOWN, f"连不上 ComfyUI：{self.base_url}")
        except _rq().Timeout:
            raise CliError(E_COMFY_TIMEOUT, f"请求超时：{path}")
        if r.status_code >= 300:
            detail = r.text[:1200]
            hint = ""
            try:
                body = r.json()
                err = body.get("error") or {}
                if err.get("message"):
                    hint = str(err["message"])
                node_errors = body.get("node_errors")
                if node_errors:
                    hint += f" | node_errors={json.dumps(node_errors, ensure_ascii=False)[:600]}"
            except Exception:
                pass
            raise CliError(
                E_COMFY_HTTP,
                f"ComfyUI {path} 返回 {r.status_code}",
                hint=hint or "",
                data={"body": detail},
            )
        if not r.content:
            return None
        try:
            return r.json()
        except ValueError:
            raise CliError(E_COMFY_HTTP, f"ComfyUI {path} 返回了非 JSON 响应")

    def alive(self) -> bool:
        try:
            return self._session.get(
                self._url("/system_stats"), timeout=2.5, allow_redirects=False
            ).status_code < 400
        except Exception:
            return False

    def probe(self, timeout: float = 2.5) -> dict | None:
        """一次 `/system_stats` 同时回答「在不在」和显存/版本，失败返回 None。

        旧写法先 `alive()` 再 `system_stats()`，每个面板轮询要打两次上游；
        这里合并成一次，超时也收紧到 2.5s。
        """
        try:
            r = self._session.get(
                self._url("/system_stats"), timeout=timeout, allow_redirects=False
            )
            if r.status_code >= 400:
                return None
            data = r.json() if r.content else {}
            return data if isinstance(data, dict) else {}
        except Exception:
            return None

    def system_stats(self) -> dict:
        return self.get("/system_stats") or {}

    def object_info(self) -> dict:
        return self.get("/object_info") or {}

    def object_info_for(self, classes: list[str] | tuple[str, ...], *, refresh: bool = False) -> dict:
        """只拉需要的节点定义（`/object_info/<class>`），按类 60s 缓存。

        完整的 `/object_info` 在真实环境里几十 MB，为了几个枚举值拉全量太重；
        逐类拉取再叠加进程内 TTL + 单飞，面板轮询和设置向导共用同一份结果。
        确认随机批次时用 refresh 跳过旧清单，仍保留每类请求锁并更新缓存。
        """
        out: dict = {}
        failed = False
        for cls in dict.fromkeys(str(x) for x in classes):
            if failed:
                break
            key = (self.base_url, cls)
            with _obj_lock:
                if len(_obj_cache) > OBJECT_INFO_CACHE_LIMIT or len(_obj_class_locks) > OBJECT_INFO_CACHE_LIMIT * 2:
                    _prune_object_cache_locked(time.time())
                hit = _obj_cache.get(key)
                ttl = OBJECT_INFO_TTL if hit and hit[1] else OBJECT_INFO_MISS_TTL
                if not refresh and hit and time.time() - hit[0] < ttl:
                    data = hit[1]
                    lock = None
                else:
                    data = None
                    lock = _obj_class_locks.setdefault(key, threading.Lock())
            if lock is None:
                if data:
                    out.update(data)
                continue
            with lock:
                now = time.time()
                with _obj_lock:
                    hit = _obj_cache.get(key)
                    ttl = OBJECT_INFO_TTL if hit and hit[1] else OBJECT_INFO_MISS_TTL
                    if not refresh and hit and now - hit[0] < ttl:
                        data = hit[1]
                    else:
                        data = None
                if data is None:
                    try:
                        raw = self.get(f"/object_info/{quote(str(cls), safe='')}") or {}
                    except CliError as exc:
                        raw = {}
                        # 连不上 / 超时：后面的 class 也不用再等，一次失败就收手
                        if exc.code in (E_COMFY_DOWN, E_COMFY_TIMEOUT):
                            failed = True
                    data = raw if isinstance(raw, dict) else {}
                    with _obj_lock:
                        _obj_cache[key] = (time.time(), data)
            if data:
                out.update(data)
        return out

    def queue(self) -> dict:
        return self.get("/queue") or {}

    def history(self, prompt_id: str) -> dict:
        data = self.get(f"/history/{quote(str(prompt_id), safe='')}") or {}
        return data.get(prompt_id) or {}

    def history_all(self, limit: int = 20) -> dict:
        return self.get("/history", max_items=limit) or {}

    def submit(self, prompt: dict, extra_data: dict | None = None) -> str:
        extra = dict(extra_data) if isinstance(extra_data, dict) else {}
        if "preview_method" not in extra:
            method = preview_method_setting()
            if method and method != "default":
                extra["preview_method"] = method
        payload = {"prompt": prompt, "client_id": self.client_id}
        if extra:
            payload["extra_data"] = extra
        res = self.post("/prompt", payload) or {}
        pid = res.get("prompt_id")
        if not pid:
            raise CliError(E_COMFY_HTTP, "ComfyUI 没有返回 prompt_id", data=res)
        return str(pid)

    def interrupt(self) -> None:
        self.post("/interrupt", {})

    def free_memory(self, unload_models: bool = True, free_memory: bool = True) -> None:
        self.post("/free", {"unload_models": unload_models, "free_memory": free_memory})

    # ---------- 上传（img2img / inpaint / 参考图）----------

    def upload(
        self,
        path: str | Path,
        *,
        endpoint: str = "/upload/image",
        field: str = "image",
        subfolder: str = "",
        overwrite: bool = True,
        filename: str | None = None,
        extra: dict | None = None,
    ) -> dict:
        """把本地文件传进 ComfyUI 的 input 目录，返回 {name, subfolder, type, ref}。

        `ref` 就是能直接写进 `LoadImage.image` / `LoadImageMask.image` 的字符串
        （有 subfolder 时是 `子目录/文件名`）。同名文件默认覆盖，保证重复提交
        拿到的是同一份素材，而不是 `foo (1).png` 越堆越多。

        `filename` 只在需要「本地临时文件名 ≠ 目标文件名」时传（Web 的 base64 上传）。
        """
        fp = Path(path)
        if not fp.is_file():
            raise CliError(E_NOT_FOUND, f"要上传的文件不存在：{fp}")

        send_name = str(filename or fp.name)
        data: dict[str, str] = {"overwrite": "true" if overwrite else "false"}
        if subfolder:
            data["subfolder"] = subfolder
        if extra:
            data.update({k: str(v) for k, v in extra.items()})

        try:
            with fp.open("rb") as fh:
                r = self._session.post(
                    self._url(endpoint),
                    files={field: (send_name, fh, "application/octet-stream")},
                    data=data,
                    timeout=max(self.timeout, 120.0),
                )
        except _rq().ConnectionError:
            raise CliError(E_COMFY_DOWN, f"连不上 ComfyUI：{self.base_url}")
        except _rq().Timeout:
            raise CliError(E_COMFY_TIMEOUT, f"上传超时：{send_name}")
        except OSError as exc:      # 权限 / 文件被占用（requests 的异常不在这一支）
            raise CliError(E_UPLOAD_FAILED, f"读不到文件：{exc}", data={"file": str(fp)})

        if r.status_code >= 400:
            raise CliError(
                E_UPLOAD_FAILED,
                f"ComfyUI 拒绝上传（{r.status_code}）",
                hint=r.text[:400],
                data={"file": str(fp), "status": r.status_code},
            )
        body = r.json() if r.content else {}
        if not isinstance(body, dict):
            body = {}
        name = str(body.get("name") or send_name)
        sub = str(body.get("subfolder") or "")
        return {
            "name": name,
            "subfolder": sub,
            "type": str(body.get("type") or "input"),
            "ref": f"{sub}/{name}" if sub else name,
            "source": str(fp),
        }

    def upload_image(self, path: str | Path, **kw) -> dict:
        return self.upload(path, endpoint="/upload/image", field="image", **kw)

    # ---------- 任务接口（/api/jobs，比 /history 信息全）----------

    def has_jobs_api(self, timeout: float = 2.5) -> bool:
        """ComfyUI 有没有 `/api/jobs`（0.3.x 起）。结果按 base_url 缓存 60s。

        面板每次请求都会新建 ComfyClient；如果只靠实例字段，这个探测会跟着
        每个请求重打一次上游（还是 5s 超时），空闲时也会把线程占住。
        """
        if self._jobs_api is not None:
            return self._jobs_api

        now = time.time()
        with _jobs_lock:
            hit = _jobs_cache.get(self.base_url)
            ttl = JOBS_API_TTL if hit and hit[1] else 15.0
            if hit and now - hit[0] < ttl:
                self._jobs_api = hit[1]
                return hit[1]

        ok = False
        try:
            r = self._session.get(
                self._url("/api/jobs"), params={"limit": 1}, timeout=timeout
            )
            if r.status_code == 200:
                data = r.json()
                ok = isinstance(data, dict) and "jobs" in data
        except Exception:
            ok = False
        self._jobs_api = ok
        with _jobs_lock:
            _jobs_cache[self.base_url] = (time.time(), ok)
        return ok

    def jobs(self, **filters) -> dict:
        params = {k: v for k, v in filters.items() if v not in (None, "")}
        data = self.get("/api/jobs", **params) or {}
        return data if isinstance(data, dict) else {}

    def queue_counts(self) -> dict | None:
        """只要队列计数时优先 `/api/jobs`（小响应，不带 graph）。

        返回 None 表示「这个版本没有 jobs 接口 / 响应形状不认识」，调用方
        再回落 `/queue`。老版本 ComfyUI 没有 `/api/jobs`，不会因此变坏。
        """
        if not self.has_jobs_api():
            return None
        try:
            data = self.jobs(limit=200)
        except CliError:
            return None
        jobs = data.get("jobs")
        if not isinstance(jobs, list):
            return None
        running = pending = 0
        for job in jobs:
            if not isinstance(job, dict):
                return None
            state = str(job.get("status") or job.get("state") or "").strip().lower()
            if state in _QUEUE_RUNNING:
                running += 1
            elif state in _QUEUE_PENDING:
                pending += 1
            elif state in _QUEUE_DONE:
                continue
            else:
                # 状态字段缺失或出现未知值：计数不可靠，走 /queue 的准确路径
                return None
        return {"running": running, "pending": pending, "source": "jobs"}


    def job(self, prompt_id: str) -> dict | None:
        try:
            data = self.get(f"/api/jobs/{quote(str(prompt_id), safe='')}")
        except CliError:
            return None
        return data if isinstance(data, dict) else None

    def cancel_job(self, prompt_id: str) -> bool:
        """原子取消：排队中移除、运行中只中断「这一个」，已完成/不存在是 no-op。"""
        try:
            res = self.post(f"/api/jobs/{quote(str(prompt_id), safe='')}/cancel", {}) or {}
        except CliError as exc:
            # 接口存在但这次请求被拒（异常 id / 别的版本差异）：交给调用方走回落逻辑
            if exc.code == E_COMFY_HTTP:
                return False
            raise
        return bool(res.get("cancelled"))

    def delete_queued(self, prompt_ids: list[str]) -> None:
        self.post("/queue", {"delete": list(prompt_ids)})

    @staticmethod
    def history_status(hist: dict) -> tuple[str, str]:
        """把 history 归一成 (state, detail)。state ∈ success / error / cancelled / running。

        旧版 ComfyUI 只给 `status_str`；新版还会带 `completed`。执行报错时
        `status_str == "error"`，messages 里能拿到具体节点和异常。
        `execution_interrupted` 也算 error，但那是被取消/被杀，不该当成代码问题。
        """
        status = hist.get("status") or {}
        raw = str(status.get("status_str") or "").lower()
        if raw == "error":
            msgs = status.get("messages") or []
            for entry in msgs:
                if isinstance(entry, (list, tuple)) and entry and entry[0] == "execution_interrupted":
                    return "cancelled", "任务被中断"
            return "error", json.dumps(msgs, ensure_ascii=False)[:800]
        return "success", ""

    def failure_verdict(self, prompt_id: str, hist: dict | None = None) -> dict:
        """把一次失败归一成 AI 能直接照着改的结构。

        优先用 `/api/jobs/<id>` 的 `execution_error`（节点 id / 节点类型 / 异常类型 /
        堆栈尾），老版本 ComfyUI 没有这个接口时退回解析 history 的 messages。
        空字段会被剔除，所以返回值可能是 `{}`（例如 ComfyUI 自己没记下原因）。
        """
        err: dict = {}
        job: dict = {}
        if self.has_jobs_api():
            job = self.job(prompt_id) or {}
            if isinstance(job.get("execution_error"), dict):
                err = job["execution_error"]
        if not err:
            err = _execution_error_from_history(hist or {})

        out: dict = {
            "node_id": err.get("node_id"),
            "node_type": err.get("node_type"),
            "type": err.get("exception_type"),
            "message": err.get("exception_message"),
        }
        tb = err.get("traceback")
        if tb:
            lines = tb if isinstance(tb, list) else str(tb).splitlines()
            tail = "\n".join(str(x).rstrip() for x in lines[-15:])
            if tail:
                out["traceback_tail"] = tail[-2000:]
        for key in ("execution_start_time", "execution_end_time", "status"):
            if job.get(key):
                out[key] = job[key]
        return {k: v for k, v in out.items() if v not in (None, "", [], {})}

    def wait(
        self,
        prompt_id: str,
        timeout: float | None = None,
        interval: float | None = None,
        on_tick=None,
    ) -> dict:
        """轮询直到出图 / 报错 / 超时。返回 {prompt_id, images, elapsed, status}。"""
        cfg = config.load()
        timeout = timeout if timeout is not None else float(cfg["timeout_sec"])
        interval = interval if interval is not None else float(cfg["poll_interval_sec"])
        grace = float(cfg.get("image_grace_sec") or 10)
        started = time.time()
        last_state = "queued"
        last_queue_poll = 0.0
        ids: list[str] = []
        history_seen_at: float | None = None

        while True:
            elapsed = time.time() - started

            hist = self.history(prompt_id)
            if hist:
                if history_seen_at is None:
                    history_seen_at = elapsed
                state, detail = self.history_status(hist)
                if state == "cancelled":
                    raise CliError(
                        E_INTERRUPTED,
                        "任务被中断",
                        data={"prompt_id": prompt_id, "outputs": self.extract_outputs(hist)},
                    )
                if state == "error":
                    verdict = self.failure_verdict(prompt_id, hist)
                    raise CliError(
                        E_EXECUTION_FAILED,
                        "ComfyUI 执行失败",
                        hint=verdict_hint(verdict) or detail,
                        data={"prompt_id": prompt_id, "failure": verdict},
                    )
                outputs = self.extract_outputs(hist)
                if outputs:
                    return {
                        "prompt_id": prompt_id,
                        "images": [o for o in outputs if o["kind"] == "image"],
                        "outputs": outputs,
                        "elapsed": round(time.time() - started, 2),
                        "status": "done",
                    }
                # 历史里已经有记录却没图：从首次见到 history 起算宽限期（慢机器 / 大图落盘慢）
                if elapsed - history_seen_at > grace:
                    raise CliError(
                        E_IMAGE_MISSING,
                        f"执行完成但 {grace:.0f} 秒内没有输出图片",
                        data={"outputs": hist.get("outputs")},
                    )

            # /queue 会回传每个任务的完整 graph，队列长时很重；最多 5 秒查一次
            if elapsed - last_queue_poll >= 5 or not ids:
                last_queue_poll = elapsed
                q = self.queue()
                running = q.get("queue_running") or []
                pending = q.get("queue_pending") or []
                ids = [str(item[1]) for item in running + pending if len(item) > 1]
                if prompt_id in ids:
                    last_state = "running" if any(
                        str(i[1]) == prompt_id for i in running if len(i) > 1
                    ) else "queued"
                    if on_tick:
                        on_tick(elapsed, ids.index(prompt_id))
                elif last_state == "queued" and elapsed > 5:
                    last_state = "unknown"

            if elapsed > timeout:
                raise CliError(
                    E_COMFY_TIMEOUT,
                    f"等待超过 {timeout:.0f}s（当前状态：{last_state}）",
                    data={"prompt_id": prompt_id, "elapsed": round(elapsed, 2)},
                )

            time.sleep(interval)

    def iter_events(self, prompt_id: str, timeout: float | None = None, interval: float = 1.0) -> Iterator[dict]:
        """NDJSON 事件流：running / queued / done / error / timeout。"""
        cfg = config.load()
        timeout = timeout if timeout is not None else float(cfg["timeout_sec"])
        started = time.time()
        while True:
            elapsed = round(time.time() - started, 2)
            hist = self.history(prompt_id)
            if hist:
                state, detail = self.history_status(hist)
                outputs = self.extract_outputs(hist)
                if state == "cancelled":
                    yield {
                        "event": "cancelled",
                        "elapsed": elapsed,
                        "prompt_id": prompt_id,
                        "outputs": outputs,
                    }
                    return
                if state == "error":
                    verdict = self.failure_verdict(prompt_id, hist)
                    yield {
                        "event": "error",
                        "elapsed": elapsed,
                        "status": "error",
                        "detail": detail,
                        "failure": verdict,
                        "hint": verdict_hint(verdict),
                    }
                    return
                yield {
                    "event": "done",
                    "elapsed": elapsed,
                    "status": "success",
                    "images": [o for o in outputs if o["kind"] == "image"],
                    "outputs": outputs,
                }
                return
            q = self.queue()
            running = [str(i[1]) for i in (q.get("queue_running") or []) if len(i) > 1]
            pending = [str(i[1]) for i in (q.get("queue_pending") or []) if len(i) > 1]
            if prompt_id in running:
                yield {"event": "running", "elapsed": elapsed, "queue_pos": 0}
            elif prompt_id in pending:
                yield {"event": "queued", "elapsed": elapsed, "queue_pos": pending.index(prompt_id)}
            if elapsed > timeout:
                yield {"event": "timeout", "elapsed": elapsed, "prompt_id": prompt_id}
                return
            time.sleep(interval)

    def extract_outputs(self, hist: dict, *, discover_files: bool = True,
                        include_preview: bool = True) -> list[dict]:
        """把 `history.outputs` 摊平成统一列表，图 / 视频 / 音频 / 3D / 文本都认。

        支持 output 与 temp（PreviewImage 类预览节点）文件项；文本只来自
        text/string 键；files 路径列表解析到输出目录内时转为媒体项并去重；
        无 UI 返回的保存节点（如 SaveImageKJ）由有界时间窗扫描兜底发现。
        """
        out: list[dict] = []
        root = config.output_dir()
        seen: set[tuple] = set()
        media_nodes: set[str] = set()

        def add_media(row: dict) -> None:
            key = (row.get("type") or "output", norm_sub(row.get("subfolder", "")),
                   str(row.get("filename") or "").casefold())
            if key in seen:
                return
            seen.add(key)
            out.append(row)
            media_nodes.add(str(row.get("node")))

        for node_id, node_out in (hist.get("outputs") or {}).items():
            if not isinstance(node_out, dict):
                continue
            node_key = str(node_id)
            for media_type, items in node_out.items():
                if media_type in ("files", "animated") or not isinstance(items, list):
                    continue
                kind = _MEDIA_KIND.get(media_type, "file")
                for item in items:
                    if isinstance(item, str):
                        if media_type in ("text", "string"):
                            out.append({"kind": "text", "media_type": media_type,
                                        "node": node_key, "content": item})
                        continue
                    if not isinstance(item, dict):
                        continue
                    fn = item.get("filename")
                    if not isinstance(fn, str) or not fn:
                        continue
                    itype = item.get("type")
                    if itype in (None, "output"):
                        sub = posix_sub(item.get("subfolder", ""))
                        rel = f"{sub}/{fn}" if sub else fn
                        target = pathsafe.resolve_within(root, rel)
                        if target is None:
                            continue
                        ok, exists = check_components(root, rel)
                        if not ok:
                            continue
                        if exists:
                            try:
                                info = os.lstat(target)
                            except OSError:
                                continue
                            if not stat.S_ISREG(info.st_mode) or is_link_or_reparse(info):
                                continue
                        add_media({
                            "kind": kind,
                            "media_type": media_type,
                            "filename": fn,
                            "subfolder": sub,
                            "node": node_key,
                            "path": str(target),
                            "url": self.view_url(fn, sub, "output"),
                            "type": "output",
                        })
                    elif itype == "temp" and include_preview:
                        if kind not in ("image", "video", "audio"):
                            continue
                        if not _safe_filename(fn):
                            continue
                        sub = _safe_subfolder(item.get("subfolder", ""))
                        if sub is None:
                            continue
                        add_media({
                            "kind": kind,
                            "media_type": media_type,
                            "filename": fn,
                            "subfolder": sub,
                            "node": node_key,
                            "type": "temp",
                            "preview": True,
                            "url": self.view_url(fn, sub, "temp"),
                        })
            files = node_out.get("files")
            if isinstance(files, list):
                for item in files:
                    if not isinstance(item, str):
                        continue
                    rel = _rel_under(root, item)
                    if not rel:
                        continue
                    ok, exists = check_components(root, rel)
                    if not (ok and exists):
                        continue
                    target = pathsafe.resolve_within(root, rel)
                    if target is None or not target.is_file():
                        continue
                    try:
                        info = os.lstat(target)
                    except OSError:
                        continue
                    if not stat.S_ISREG(info.st_mode) or is_link_or_reparse(info):
                        continue
                    suffix = target.suffix.lower()
                    if suffix not in _DISCOVER_EXT:
                        continue
                    sub = posix_sub(Path(rel).parent.as_posix())
                    add_media({
                        "kind": "video" if suffix in _MEDIA_EXT_VIDEO else "image",
                        "media_type": "files",
                        "filename": target.name,
                        "subfolder": sub,
                        "node": node_key,
                        "path": str(target),
                        "url": self.view_url(target.name, sub, "output"),
                        "type": "output",
                    })
        if discover_files:
            try:
                found = self._discover_silent_outputs(hist, seen, media_nodes, root)
            except Exception:
                found = []
            for row in found:
                add_media(row)
        return out

    def _discover_silent_outputs(self, hist: dict, existing: set[tuple], media_nodes: set[str],
                                 root: Path) -> list[dict]:
        """为没有 UI 返回的保存节点按时间窗+前缀兜底发现新落盘文件（有界、带缓存）。"""
        graph, pid = _history_graph(hist)
        if not graph:
            return []
        window = _execution_window(hist.get("status"))
        if window is None:
            return []
        cache_key = None
        if pid:
            try:
                cache_key = (str(root.resolve()), pid)
            except OSError:
                cache_key = (str(root), pid)
            with _SILENT_CACHE_LOCK:
                hit = _SILENT_CACHE.get(cache_key)
                if hit and hit[0] > time.time():
                    _SILENT_CACHE.move_to_end(cache_key)
                    return [dict(row) for row in hit[2]]
        taken = set(existing)
        rows: list[dict] = []
        for node_id, node in graph.items():
            if not isinstance(node, dict) or str(node_id) in media_nodes:
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            if "filename_prefix" not in inputs or not any(k in inputs for k in ("image", "images", "frames")):
                continue
            plan = _node_scan_plan(root, inputs, graph)
            if plan is None:
                continue
            mode, start_rel, base, wildcard = plan
            try:
                matches = _scan_silent_files(root, mode, start_rel, base, wildcard, window, taken)
            except Exception:
                matches = []
            for _mtime, name, sub, _key, target in sorted(matches, key=lambda row: row[0]):
                suffix = Path(name).suffix.lower()
                if suffix not in _DISCOVER_EXT:
                    continue
                rows.append({
                    "kind": "video" if suffix in _MEDIA_EXT_VIDEO else "image",
                    "media_type": "file",
                    "filename": name,
                    "subfolder": sub,
                    "node": str(node_id),
                    "path": target,
                    "url": self.view_url(name, sub, "output"),
                    "type": "output",
                    "discovered": True,
                })
                if len(rows) >= _SILENT_MATCHES:
                    break
            if len(rows) >= _SILENT_MATCHES:
                break
        if cache_key:
            ttl = _SILENT_TTL if rows else _SILENT_EMPTY_TTL
            with _SILENT_CACHE_LOCK:
                _SILENT_CACHE[cache_key] = (time.time() + ttl, ttl, [dict(row) for row in rows])
                _SILENT_CACHE.move_to_end(cache_key)
                while len(_SILENT_CACHE) > _SILENT_CACHE_LIMIT:
                    _SILENT_CACHE.popitem(last=False)
        return rows

    def view_bytes(self, filename: str, subfolder: str = "", type_: str = "output", *,
                   max_bytes: int = 16 * 1024 * 1024,
                   timeout: float | None = None) -> tuple[bytes, str]:
        """从 ComfyUI `/view` 读取 temp/output 媒体字节并校验类型。"""
        if type_ not in ("output", "temp"):
            raise CliError(E_BAD_PARAM, "不支持的输出类型")
        if not _safe_filename(filename):
            raise CliError(E_BAD_PARAM, "文件名不合法")
        sub = _safe_subfolder(subfolder)
        if sub is None:
            raise CliError(E_BAD_PARAM, "子目录不合法")
        limit = max(1, int(max_bytes))
        req_timeout = min(float(timeout if timeout is not None else (self.timeout or 10.0)), 10.0)
        rq = _rq()

        def map_request_error(exc: Exception) -> CliError | None:
            if isinstance(exc, rq.Timeout):
                return CliError(E_COMFY_TIMEOUT, "读取 ComfyUI 输出超时")
            if isinstance(exc, rq.ConnectionError):
                return CliError(E_COMFY_DOWN, "ComfyUI 不可用")
            req_exc = getattr(rq, "RequestException", None)
            if req_exc is None:
                req_exc = getattr(getattr(rq, "exceptions", None), "RequestException", None)
            if isinstance(req_exc, type) and isinstance(exc, req_exc):
                return CliError(E_COMFY_DOWN, "ComfyUI 不可用")
            return None

        try:
            response = self._session.get(
                self._url("/view"),
                params={"filename": filename, "subfolder": sub, "type": type_},
                timeout=req_timeout, allow_redirects=False, stream=True,
            )
        except Exception as exc:
            mapped = map_request_error(exc)
            if mapped is not None:
                raise mapped from None
            raise
        try:
            status_code = int(getattr(response, "status_code", 0) or 0)
            if status_code != 200:
                raise CliError(E_COMFY_HTTP, f"ComfyUI /view 返回 {status_code}",
                               data={"status": status_code})
            headers = getattr(response, "headers", None)
            length = _header_value(headers, "Content-Length")
            if length is not None:
                try:
                    length_int = int(length)
                except (TypeError, ValueError):
                    length_int = None
                if length_int is not None and length_int > limit:
                    raise CliError(E_TOO_LARGE, "输出文件过大，无法通过预览接口读取")
            buf = bytearray()
            try:
                try:
                    chunks = response.iter_content(64 * 1024)
                except AttributeError:
                    raw = getattr(response, "content", b"") or b""
                    if len(raw) > limit:
                        raise CliError(E_TOO_LARGE, "输出文件过大，无法通过预览接口读取")
                    chunks = [raw]
                for chunk in chunks:
                    if not chunk:
                        continue
                    if len(buf) + len(chunk) > limit:
                        raise CliError(E_TOO_LARGE, "输出文件过大，无法通过预览接口读取")
                    buf.extend(chunk)
            except CliError:
                raise
            except Exception as exc:
                mapped = map_request_error(exc)
                if mapped is not None:
                    raise mapped from None
                raise
            data = bytes(buf)
            mime = _media_mime_for(filename, data, _header_value(headers, "Content-Type"))
            return data, mime
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

    def extract_images(self, hist: dict) -> list[dict]:
        """只要图片（老调用方继续用这个）。"""
        return [o for o in self.extract_outputs(hist) if o.get("kind") == "image"]

    def view_url(self, filename: str, subfolder: str = "", type_: str = "output") -> str:
        from urllib.parse import urlencode

        qs = urlencode({"filename": filename, "subfolder": subfolder, "type": type_})
        return f"{self.base_url}/view?{qs}"


def list_options(object_info: dict, class_type: str, input_name: str) -> list:
    """从 /object_info 里取某个节点的下拉候选值。"""
    spec = ((object_info.get(class_type) or {}).get("input") or {}).get("required") or {}
    if input_name not in spec:
        return []
    val = spec[input_name]
    if isinstance(val, list) and val and isinstance(val[0], list):
        return list(val[0])
    return []


def _execution_error_from_history(hist: dict) -> dict:
    """老版本没有 /api/jobs 时，从 history.status.messages 里挖执行错误。"""
    msgs = (hist.get("status") or {}).get("messages") or []
    for entry in msgs:
        if isinstance(entry, (list, tuple)) and len(entry) >= 2 and entry[0] == "execution_error":
            data = entry[1]
            return data if isinstance(data, dict) else {"exception_message": str(data)}
    return {}


def verdict_hint(v: dict) -> str:
    """把结构化失败判决压成一句给 AI 的下一步动作。"""
    if not v:
        return ""
    head = ""
    if v.get("node_id"):
        head = f"节点 {v['node_id']}"
        if v.get("node_type"):
            head += f"（{v['node_type']}）"
        head += " "
    typ = v.get("type") or ""
    msg = v.get("message") or ""
    detail = f"{typ}: {msg}" if typ and msg else (typ or msg)
    hint = f"{head}{str(detail)[:300]}".strip()
    tail = (
        "先 `comfyctl wf validate <id>` 核对节点和参数；"
        "模型 / LoRA 名字不对就 `comfyctl models` / `comfyctl lora list` 查。"
    )
    return f"{hint}。{tail}" if hint else tail


def stage_image(raw: str, client: "ComfyClient | None" = None) -> str:
    """把「本地图片路径」变成 ComfyUI 能引用的名字。

    返回的字符串可以直接写进 `LoadImage.image` / `LoadImageMask.image`：

      · 本地存在的文件 → 上传到 ComfyUI 的 input 目录，返回 `子目录/文件名`；
      · 相对路径（不带盘符）→ 认为它已经是 input 目录里的引用，原样返回
        —— 这样 `image upload --subfolder refs` 得到的 `refs/x.png` 能直接复用；
      · 带盘符的绝对路径但文件不存在 → bad_param：拼错的路径不该被静默塞进图里，
        让 ComfyUI 报一句看不懂的错。
    """
    text = str(raw or "").strip()
    if not text:
        return text
    fp = Path(text)
    if fp.is_file():
        c = client or ComfyClient()
        res = c.upload_image(fp)
        return str(res["ref"])
    if not fp.is_absolute() and ":" not in text:
        return text
    raise CliError(
        E_BAD_PARAM,
        f"图片路径不存在：{text}",
        hint="传本地文件的绝对路径；或先 `comfyctl image upload <文件>` 再传它返回的 ref。",
    )
