"""零依赖 Web 服务：手机面板 + JSON API。

安全基线（2026-11 加固）：
  · 默认只监听 127.0.0.1；来源 IP 必须命中 `web_allowed_cidrs`；
  · 所有 `/api/*` 都要令牌/会话；令牌比较用 `secrets.compare_digest`；
  · 登录成功只换 30 天 HttpOnly 会话 cookie，URL 里的长期 token 不再写 cookie；
  · 静态文件与图片一律走 `pathsafe` 的包含性校验，`..` 和符号链接都越不出去；
  · 图片只放行 png/jpg/jpeg/webp/gif/bmp，视频只放行 mp4/webm/mkv，别的后缀一律 404；
  · POST 校验 Origin/Referer、Host 必须在白名单内；请求体有上限、连接有超时；
  · 二维码只给 admin，且是一次性短期配对码，不携带 config.json 的长期 token；
  · 启动时若配置里没有 token 就生成一个写回 config.json，绝不打印 token。
"""

from __future__ import annotations

import hashlib
import re
from contextlib import contextmanager
import ipaddress
import json
import mimetypes
import os
import secrets
import shutil
import socket
import stat
import sys
from types import SimpleNamespace
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py"))

from agentbridge import __version__, config, downloads, gitmirror, instances, pathsafe, plugin_logs, plugin_packages, plugin_settings, plugins, registry, remote, tasks  # noqa: E402
from agentbridge import tray as tray_mod  # noqa: E402
from agentbridge.comfy import ComfyClient  # noqa: E402
from agentbridge.output import CliError  # noqa: E402
from agentbridge.services import queue_memory, run_api, update  # noqa: E402
from agentbridge.services.gallery import IMG_EXT, MEDIA_EXT, VIDEO_EXT, media_files  # noqa: E402

STATIC_DIR = Path(__file__).resolve().parent / "static"
API: dict[tuple[str, str], callable] = {}

MAX_BODY = 16 * 1024 * 1024      # 请求体上限 16 MB
MAX_SETUP_BODY = 2 * 1024 * 1024  # 设置向导（保存）请求体上限 2 MB
MAX_WORKFLOW_TEXT_BODY = 28 * 1024 * 1024  # 工作流文本上传体上限（20MB 文本 + JSON 转义余量）
MAX_SETUP_IMPORT_BODY = MAX_WORKFLOW_TEXT_BODY  # 设置向导导入工作流文本上限
MAX_LOGIN_BODY = 64 * 1024       # 登录表单上限 64 KB
MAX_PLUGIN_MANAGE_BODY = 64 * 1024  # 插件管理 POST 上限 64 KB
MAX_CONCURRENCY = 80             # 冷启动 70 并发探针 + 登录/静态留余量；上游仍限 12 槽
SOCKET_TIMEOUT = 30              # 单连接读写超时（秒）

# ComfyUI 上游隔离（2026-11 性能修复）：慢上游最多占 12 个请求线程，
# 剩下的连接槽留给登录页 / 静态资源 / 工作流列表；槽满时快速 503。
COMFY_CONCURRENCY = 12
COMFY_TIMEOUT = 2.5              # 面板轮询上游的硬超时
COMFY_STATS_TTL = 2.5            # /system_stats 共享缓存
COMFY_COUNTS_TTL = 2.0           # /queue 或 /api/jobs 计数共享缓存
COMFY_CURRENT_TTL = 4.0          # 当前任务摘要缓存（不保留完整 graph）
COMFY_STALE_TTL = 30.0           # 上游抖动时最多回退 30s 的旧数据
MEDIA_INDEX_TTL = 8.0            # 输出目录列表缓存（/api/images、/api/monitor）

MONITOR_IMG_EXT = {".png", ".jpg", ".jpeg", ".webp"}
COOKIE_MAX_AGE = 30 * 24 * 3600  # 30 天
PAIR_TTL = 120                   # 一次性配对码有效期（秒）
PAIR_EXCHANGE_PATH = "/api/pair/exchange"  # 唯一允许拿配对码换 cookie 的 API

from agentbridge.web_access import (
    DEFAULT_ALLOWED_CIDRS,
    _truthy,
    _allowed_networks,
    ip_allowed,
    _split_host,
    host_allowed,
    origin_allowed,
    is_proxied_headers,
    loopback_host_header,
    loopback_origin_ok,
)


# 这些 GET 只回给 admin：日志、令牌、路径、设置详情都属于管理面
ADMIN_ONLY_GET = {
    "/api/qr",
    "/api/logs",
    "/api/dev/status",
    "/api/setup/status",
    "/api/setup/scan",
    "/api/presets/export",
    "/api/images",
    "/api/gallery/file",
    "/api/net",
    "/api/update/status",
    "/api/workflows",
    "/api/lora-list",
    "/api/lora-preview",
    "/api/toolflow/v1/local-workflows",
    "/api/queue/memory",
    "/api/queue/memory/detail",
    "/api/instances",
    "/api/tasks",
    "/api/downloads",
    "/api/plugin-settings",
    "/api/plugins/logs",
    "/api/gitmirror",
    "/api/remote/status",
}

# 需要按更小 body 上限处理的路由
GALLERY_FILE = '/api/gallery/file'
GALLERY_TICKET = '/api/desktop/gallery-ticket'
DESKTOP_ACTIVATE = '/api/desktop/activate'
_INSPECTOR_ROUTES = {
    ('GET', '/api/status'), ('GET', '/api/intake/libraries'), ('GET', '/api/intake/assets'),
    ('POST', '/api/intake/scan'), ('POST', '/api/intake/import'), ('POST', '/api/intake/assets'),
    ('POST', DESKTOP_ACTIVATE),
}
SMALL_BODY_POST = {"/api/setup/import": MAX_SETUP_IMPORT_BODY, "/api/setup/save": MAX_SETUP_BODY,
                   "/api/toolflow/v1/import": MAX_WORKFLOW_TEXT_BODY,
                   "/api/toolflow/v1/analyze": MAX_WORKFLOW_TEXT_BODY,
                   PAIR_EXCHANGE_PATH: MAX_LOGIN_BODY,
                   GALLERY_TICKET: 256 * 1024,
                   "/api/qqinbox/approve": 24 * 1024 * 1024,  # 8 MiB 原图的 Base64 和正负向正文
                   "/api/plugins/disable": MAX_PLUGIN_MANAGE_BODY,
                   "/api/plugins/enable": MAX_PLUGIN_MANAGE_BODY,
                   "/api/plugins/uninstall": MAX_PLUGIN_MANAGE_BODY,
                   "/api/plugins/reload": MAX_PLUGIN_MANAGE_BODY,
                   "/api/plugins/rollback": MAX_PLUGIN_MANAGE_BODY,
                   "/api/plugins/logs/clear": MAX_PLUGIN_MANAGE_BODY,
                   "/api/plugins/install-local": 12 * 1024 * 1024,
                   "/api/instances": MAX_PLUGIN_MANAGE_BODY,
                   "/api/tasks": MAX_PLUGIN_MANAGE_BODY,
                   "/api/downloads": 2 * 1024 * 1024,
                   "/api/plugin-settings": 1024 * 1024,
                   "/api/gitmirror": MAX_PLUGIN_MANAGE_BODY,
                   "/api/remote/tunnel": MAX_PLUGIN_MANAGE_BODY}

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    # 插件面板是框架自己的同源 iframe；DENY 会把面板一起拦掉
    "X-Frame-Options": "SAMEORIGIN",
}

# 按路由分层下发 CSP：HTTP 头与页面 <meta> 保持同一份内容（严格交集）。
INDEX_CSP = (
    "default-src 'self'; script-src 'self' 'sha256-7daTJ2LpbYy/osJwjBaOKRSb8D6DQTclSIfF0dBGAS4='; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; "
    "connect-src 'self'; frame-src 'self'; font-src 'self' data:; object-src 'none'; "
    "base-uri 'none'; form-action 'self'"
)
BASE_PAGE_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
    "frame-src 'self'; font-src 'self' data:; base-uri 'none'; form-action 'self'; object-src 'none'"
)
PLUGIN_CSP = {
    "lora_hub": ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                 "img-src 'self' data:; frame-src 'self' http://127.0.0.1:* http://localhost:* http://[::1]:*; base-uri 'none'; form-action 'none'; object-src 'none'"),
    "civitai_hub": ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                    "connect-src 'self'; base-uri 'none'; form-action 'none'; object-src 'none'"),
}
LOGIN_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; "
    "frame-ancestors 'none'; object-src 'none'"
)


def page_csp(path: str) -> str | None:
    if path in ("/", "/index.html", "/static/index.html"):
        return INDEX_CSP
    match = re.match(r"^/plugin/([^/]+)(?:/|$)", str(path or ""))
    if not match:
        return None
    return PLUGIN_CSP.get(match.group(1), BASE_PAGE_CSP)

# 每个请求的线程局部状态：cookie 是否加 Secure、当前令牌/角色（仅供本请求内使用）
_req = threading.local()

# 一次性配对码与会话令牌：都在内存里，重启即失效
_pair_lock = threading.Lock()
_pair_tokens: dict[str, tuple[float, str]] = {}
_session_lock = threading.Lock()
_auth_rotate_lock = threading.Lock()
_sessions: dict[str, tuple[float, str]] = {}
SESSION_LIMIT = 512              # 防止静态 token/无 cookie 请求无限累积会话


class UpstreamBusy(RuntimeError):
    """ComfyUI 上游调用槽已满：快速失败，别把全局请求线程全占住。"""


_comfy_slots = threading.BoundedSemaphore(COMFY_CONCURRENCY)
_timed_lock = threading.Lock()
_timed_cache: dict[str, dict] = {}
_timed_locks: dict[str, threading.Lock] = {}
_media_lock = threading.Lock()
_media_cache: dict[str, dict] = {}
TIMED_CACHE_LIMIT = 512          # 按 prompt_id 增长的缓存条目上限
TIMED_CACHE_IDLE = 300.0         # 非活跃条目保留时间（秒）


def _reject_json_constant(_value):
    raise ValueError("non-finite JSON number")


def _prune_timed_locked(now: float) -> None:
    """调用方须持有 _timed_lock：移除过期/超限的非活跃缓存与未占用锁。"""
    for key, entry in list(_timed_cache.items()):
        if not entry.get("busy") and now - entry.get("ts", 0.0) > TIMED_CACHE_IDLE:
            _timed_cache.pop(key, None)
    overflow = len(_timed_cache) - TIMED_CACHE_LIMIT
    if overflow > 0:
        candidates = sorted(
            ((entry.get("ts", 0.0), key) for key, entry in _timed_cache.items()
             if not entry.get("busy")),
        )[:overflow]
        for _ts, key in candidates:
            _timed_cache.pop(key, None)
    if len(_timed_locks) > TIMED_CACHE_LIMIT * 2:
        for key in list(_timed_locks):
            if key not in _timed_cache and not _timed_locks[key].locked():
                _timed_locks.pop(key, None)


def _cached_value(key: str, ttl: float, fetch, *, stale_ttl: float = COMFY_STALE_TTL,
                  wait: float = COMFY_TIMEOUT):
    """带 TTL + 单飞 + 旧值回退的进程内缓存。

    面板的 status / monitor / job 三个轮询会同时命中 ComfyUI；以前每个请求
    各拉一次 `/queue`（1.6 MB）。现在同一个 key 只让一个线程打上游，其余
    线程等同一个结果（最多一个上游超时），而不是立刻回 503。
    """
    now = time.time()
    with _timed_lock:
        if len(_timed_cache) > 128 or len(_timed_locks) > 256:
            _prune_timed_locked(now)
        entry = _timed_cache.get(key)
        if entry is not None and now - entry["ts"] < ttl:
            return entry["value"]
        if entry is not None and entry.get("busy"):
            event = entry.get("event")
            stale = entry.get("value")
            stale_age = now - entry.get("ts", 0.0)
            lock = None
        else:
            event = None
            stale = None
            stale_age = 0.0
            lock = _timed_locks.setdefault(key, threading.Lock())
    if lock is None:
        if stale is not None and stale_age < stale_ttl:
            return stale
        if event is not None:
            event.wait(wait)
        with _timed_lock:
            entry = _timed_cache.get(key) or {}
        value = entry.get("value")
        if value is not None and time.time() - entry.get("ts", 0.0) < stale_ttl:
            return value
        raise UpstreamBusy(f"{key} 正在刷新，请稍后重试")

    with lock:
        now = time.time()
        with _timed_lock:
            entry = _timed_cache.get(key)
            if entry is not None and now - entry["ts"] < ttl:
                return entry["value"]
            event = threading.Event()
            _timed_cache[key] = {
                "ts": entry.get("ts", 0.0) if entry else 0.0,
                "value": entry.get("value") if entry else None,
                "busy": True,
                "event": event,
            }
        try:
            if not _comfy_slots.acquire(timeout=COMFY_TIMEOUT):
                raise UpstreamBusy(f"ComfyUI 调用槽已满（{COMFY_CONCURRENCY}）")
            try:
                value = fetch()
            finally:
                _comfy_slots.release()
        except Exception:
            with _timed_lock:
                item = _timed_cache.get(key) or {"ts": 0.0, "value": None}
                item["busy"] = False
                item["event"] = event
                _timed_cache[key] = item
            event.set()
            raise
        with _timed_lock:
            _timed_cache[key] = {"ts": time.time(), "value": value, "busy": False, "event": event}
        event.set()
        return value


def _comfy_call(fn):
    """非缓存的一次性 ComfyUI 调用也走小信号量；等一个上游超时再 503。"""
    if not _comfy_slots.acquire(timeout=COMFY_TIMEOUT):
        raise UpstreamBusy(f"ComfyUI 调用槽已满（{COMFY_CONCURRENCY}）")
    try:
        return fn()
    finally:
        _comfy_slots.release()


def _comfy_probe() -> dict:
    def fetch():
        client = ComfyClient(timeout=COMFY_TIMEOUT)
        stats = client.probe(COMFY_TIMEOUT)
        return {"up": stats is not None, "stats": stats or {}}

    try:
        return _cached_value("comfy:probe", COMFY_STATS_TTL, fetch)
    except (UpstreamBusy, CliError):
        # 冷启动并发时上游槽/单飞排队超时：状态接口降级返回 200，不把
        # 面板首屏打成 503；下一次轮询自然恢复。
        return {"up": False, "stats": {}, "degraded": True}


def _comfy_counts(up: bool | None = None) -> dict:
    if up is None:
        # 没有现成结论就先探一次：ComfyUI 离线时别在 /queue 上再白等 2.5s
        up = bool(_comfy_probe().get("up"))
    if not up:
        return {"running": 0, "pending": 0, "source": "offline"}

    def fetch():
        client = ComfyClient(timeout=COMFY_TIMEOUT)
        lite = client.queue_counts()
        if lite is not None:
            return lite
        qd = client.queue()
        return {
            "running": len(qd.get("queue_running") or []),
            "pending": len(qd.get("queue_pending") or []),
            "source": "queue",
        }

    try:
        return _cached_value("comfy:counts", COMFY_COUNTS_TTL, fetch)
    except (UpstreamBusy, CliError):
        return {"running": 0, "pending": 0, "source": "busy"}


def _comfy_current() -> dict | None:
    """当前运行/排队任务的精简摘要；没有任务时不再碰输出目录。"""
    counts = _comfy_counts()
    if not counts.get("running") and not counts.get("pending"):
        return None

    def fetch():
        from agentbridge.services import setup as st

        client = ComfyClient(timeout=COMFY_TIMEOUT)
        qd = client.queue()
        running = qd.get("queue_running") or []
        pending = qd.get("queue_pending") or []
        if running:
            item = running[0]
            graph = item[2] if len(item) > 2 and isinstance(item[2], dict) else {}
            return {"prompt_id": str(item[1]), "state": "running", **st.summarize_graph(graph)}
        if pending:
            item = pending[0]
            graph = item[2] if len(item) > 2 and isinstance(item[2], dict) else {}
            return {"prompt_id": str(item[1]), "state": "pending", "position": 1,
                    **st.summarize_graph(graph)}
        return None

    try:
        return _cached_value("comfy:current", COMFY_CURRENT_TTL, fetch)
    except (UpstreamBusy, CliError):
        return None


def _comfy_job_state(pid: str) -> dict | None:
    """任务在队列里吗？优先 `/api/jobs/<id>`（小响应），老版本回落 `/queue`。"""
    def fetch():
        client = ComfyClient(timeout=COMFY_TIMEOUT)
        try:
            if client.has_jobs_api():
                job = client.job(pid)
                if isinstance(job, dict):
                    state = str(job.get("status") or "").strip().lower()
                    if state in ("running", "in_progress", "executing", "started", "processing"):
                        return {"status": "running", "queue_pos": 0}
                    if state in ("pending", "queued", "waiting", "created"):
                        try:
                            pos = int(job.get("position") or job.get("queue_position") or 1)
                        except (TypeError, ValueError):
                            pos = 1
                        return {"status": "queued", "queue_pos": max(1, pos)}
        except CliError:
            pass
        qd = client.queue()
        running = [str(i[1]) for i in (qd.get("queue_running") or []) if len(i) > 1]
        pending = [str(i[1]) for i in (qd.get("queue_pending") or []) if len(i) > 1]
        if pid in running:
            return {"status": "running", "queue_pos": 0}
        if pid in pending:
            return {"status": "queued", "queue_pos": pending.index(pid) + 1}
        return None

    try:
        return _cached_value(f"comfy:job:{pid}", 1.5, fetch, stale_ttl=10.0)
    except (UpstreamBusy, CliError):
        return None


def _media_rows(root: Path) -> list[dict]:
    """同一输出目录只允许一次扫描；实例切换清空缓存时，旧请求不会重新发布。"""
    key = str(root)
    with _media_lock:
        if key not in _media_cache:
            _media_cache[key] = {"lock": threading.Lock()}
        entry = _media_cache[key]
    with entry["lock"]:
        try:
            info = root.stat()
        except OSError:
            return []
        signature = info.st_dev, info.st_ino, info.st_mtime_ns
        if entry.get("sig") == signature and time.monotonic() - entry["ts"] < MEDIA_INDEX_TTL:
            return entry["rows"]
        rows = [{"path": path, "rel": path.relative_to(root).as_posix(),
                 "mtime": st.st_mtime, "size": st.st_size} for path, st in media_files(root)]
        rows.sort(key=lambda row: row["mtime"], reverse=True)
        entry.update(ts=time.monotonic(), sig=signature, rows=rows)
        return rows


def route(method: str, path: str):
    def deco(fn):
        API[(method.upper(), path)] = fn
        return fn

    return deco


class FilePayload:
    """让 `_send` 流式回文件，而不是把整段读进内存。

    图片几十 KB 无所谓，但输出目录里现在也会出现几百 MB 的视频；`read_bytes()`
    等于拿请求线程的内存去扛文件大小，一个并发请求就能把进程顶爆。
    """

    __slots__ = ("path", "root")

    def __init__(self, path: Path, root: Path | None = None):
        self.path = path
        self.root = root


def _policy_within(path, root) -> bool:
    try:
        target = os.path.normcase(os.path.realpath(str(path)))
        base = os.path.normcase(os.path.realpath(str(root)))
        return os.path.commonpath([target, base]) == base
    except (OSError, ValueError):
        return False


def _json(obj, status: int = 200):
    return status, {"Content-Type": "application/json; charset=utf-8"}, json.dumps(
        obj, ensure_ascii=False
    ).encode("utf-8")


def ok(data):
    return _json({"ok": True, "data": data, "error": None})


def err(code: str, message: str, hint: str = "", status: int = 400):
    return _json({"ok": False, "data": None, "error": {"code": code, "message": message, "hint": hint}}, status)


# Only the gallery plugin owns index membership. No fallback to the legacy output directory.
_GALLERY_MIME = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
                 '.webp': 'image/webp', '.gif': 'image/gif', '.bmp': 'image/bmp',
                 '.mp4': 'video/mp4', '.webm': 'video/webm', '.mov': 'video/quicktime',
                 '.mkv': 'video/x-matroska'}
_DRAG_TTL = 6.0
_drag_lock = threading.Lock()
_drag_tickets = {}


class _GalleryError(Exception):
    def __init__(self, status=400):
        self.status = status


def _gallery_context():
    ctx = next((c for c in plugins.discover() if c.plugin_id == 'gallery'), None)
    if not all(callable(getattr(ctx, name, None)) for name in ('gallery_resolve', 'gallery_version')):
        raise _GalleryError(503)
    return ctx


def _gallery_key(row):
    if not isinstance(row, dict) or row.keys() != {'scope', 'relative', 'version'}:
        raise _GalleryError()
    scope, rel, version = (row[k] for k in ('scope', 'relative', 'version'))
    if not all(isinstance(s, str) and 0 < len(s) <= 256 and s.isprintable() and
               '/' not in s and chr(92) not in s and s.strip() for s in (scope, version)):
        raise _GalleryError()
    if (not isinstance(rel, str) or not 0 < len(rel) <= 2048 or chr(92) in rel or re.search(r'[:\x00-\x1f\x7f]', rel)
            or any(not p or p.endswith(('.', ' ')) for p in rel.split('/'))):
        raise _GalleryError()
    if Path(rel).suffix.lower() not in _GALLERY_MIME:
        raise _GalleryError(404)
    return scope, rel, version


@contextmanager
def _gallery_open(ctx, key):
    # Check the opened object, not just the stat performed by the resolver.
    try:
        path = ctx.gallery_resolve(*key)
        if (not isinstance(path, Path) or not path.is_absolute() or str(path).startswith(('\\', '//'))
                or path.suffix.lower() != Path(key[1]).suffix.lower() or path.resolve(strict=True) != path):
            raise _GalleryError(404)
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise _GalleryError(404)
        if ctx.gallery_version(before) != key[2]:
            raise _GalleryError(409)
        with path.open('rb') as stream:
            actual = os.fstat(stream.fileno())
            if (not stat.S_ISREG(actual.st_mode) or ctx.gallery_version(actual) != key[2]
                    or not os.path.samestat(actual, before) or not os.path.samestat(actual, path.lstat())
                    or path.resolve(strict=True) != path):
                raise _GalleryError(409)
            yield path, stream, actual.st_size
    except CliError as exc:
        # Never reflect resolver messages, paths or hints in an HTTP error.
        code = str(exc.code)
        if 'stale' in code or 'changed' in code or 'conflict' in code:
            raise _GalleryError(409) from None
        raise _GalleryError({'bad_param': 400, 'forbidden': 403}.get(code, 404)) from None
    except (OSError, ValueError, RuntimeError):
        raise _GalleryError(404) from None


def _gallery_range(values, size):
    if not values:
        return 200, 0, size
    match = re.fullmatch(r'bytes=([0-9]{0,20})-([0-9]{0,20})', values[0], re.I) if len(values) == 1 else None
    if match and size:
        left, right = match.groups()
        if left:
            start = int(left)
            end = min(int(right) + 1, size) if right else size
        else:
            start, end = max(0, size - int(right or 0)), size
        if start < end:
            return 206, start, end - start
    return 416, 0, 0


class _GallerySlice:
    def __init__(self, stream, count):
        self.stream, self.count = stream, count

    def send(self, output):
        remaining = self.count
        while remaining:
            chunk = self.stream.read(min(remaining, 256 * 1024))
            if not chunk:
                break
            output.write(chunk)
            remaining -= len(chunk)


def _drag_paths(keys):
    ctx = _gallery_context()
    paths = []
    for key in keys:
        with _gallery_open(ctx, key) as (path, _, _size):
            paths.append(str(path))
    if len(set(map(os.path.normcase, paths))) != len(paths):
        raise _GalleryError()
    return tuple(paths)


def _issue_gallery_ticket(session, body):
    if _session_role(session) != 'admin':
        raise _GalleryError(403)
    if (not isinstance(body, dict) or body.keys() != {'document', 'items'}
            or not isinstance(body['document'], str) or not re.fullmatch('[0-9a-f]{32}', body['document'])
            or not isinstance(body['items'], list) or not 1 <= len(body['items']) <= 64):
        raise _GalleryError()
    keys = tuple(_gallery_key(row) for row in body['items'])
    _drag_paths(keys)
    ticket = secrets.token_hex(32)
    with _drag_lock:
        now = time.monotonic()
        for token, entry in list(_drag_tickets.items()):
            if entry[0] <= now:
                del _drag_tickets[token]
        if len(_drag_tickets) >= 128:
            raise _GalleryError(429)
        _drag_tickets[ticket] = (now + _DRAG_TTL, session, body['document'], keys)
    return ticket


def _claim_gallery_ticket(ticket, document, session_tag):
    """Private desktop pipe only; no HTTP redemption. Consume before checking the batch."""
    with _drag_lock:
        entry = _drag_tickets.pop(ticket, None)
    if not entry:
        raise _GalleryError(403)
    expiry, session, issued_for, keys = entry
    if (not secrets.compare_digest(issued_for, document) or
            not secrets.compare_digest(hashlib.sha256(session.encode('ascii')).hexdigest(), session_tag)):
        raise _GalleryError(403)

    def check():
        if time.monotonic() >= expiry or _session_role(session) != 'admin':
            raise _GalleryError(403)
        with plugins.request_context('admin', '127.0.0.1'):
            paths = _drag_paths(keys)
        if time.monotonic() >= expiry or _session_role(session) != 'admin':
            raise _GalleryError(403)
        return paths

    approved = check()
    # After the client acquires deny-write/deny-delete handles, check the whole batch again.
    return approved, lambda: check() == approved


def lan_ip() -> str:
    """取本机局域网地址（不发起任何外网连接）。

    优先 RFC1918 私网；跳过回环与 169.254 链路本地，避免把 Radmin/公网地址
    当成「手机扫码地址」（那类地址会被 web_allowed_cidrs 403）。
    """
    candidates: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and ip not in candidates:
                candidates.append(ip)
    except Exception:
        return "127.0.0.1"
    parsed = []
    for ip in candidates:
        try:
            obj = ipaddress.ip_address(ip)
            if obj.is_loopback or obj.is_link_local or obj.is_unspecified:
                continue
            parsed.append((obj.is_private, ip))
        except ValueError:
            continue
    for private, ip in parsed:
        if private:
            return ip
    return "127.0.0.1"


ROLES = ("admin", "viewer")


def _new_session(role: str) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _session_lock:
        for key, (expiry, _role) in list(_sessions.items()):
            if expiry <= now:
                _sessions.pop(key, None)
        if len(_sessions) >= SESSION_LIMIT:
            overflow = len(_sessions) - SESSION_LIMIT + 1
            for key, _item in sorted(_sessions.items(), key=lambda kv: kv[1][0])[:overflow]:
                _sessions.pop(key, None)
        _sessions[token] = (now + COOKIE_MAX_AGE, role)
    return token


def _session_role(token: str) -> str | None:
    if not token:
        return None
    now = time.time()
    with _session_lock:
        item = _sessions.get(token)
        if not item:
            return None
        expiry, role = item
        if expiry <= now:
            _sessions.pop(token, None)
            return None
        return role


def _is_session(token: str) -> bool:
    return _session_role(token) is not None


def _revoke_session(token: str) -> None:
    if not token:
        return
    with _session_lock:
        _sessions.pop(token, None)


def _clear_sessions() -> None:
    with _session_lock:
        _sessions.clear()


def _new_pair(role: str = "admin") -> str:
    token = secrets.token_urlsafe(24)
    with _pair_lock:
        now = time.time()
        for key, (expiry, _role) in list(_pair_tokens.items()):
            if expiry <= now:
                _pair_tokens.pop(key, None)
        _pair_tokens[token] = (now + PAIR_TTL, role)
    return token


def _consume_pair(token: str) -> str | None:
    """取走一次性配对码；成功返回角色，失败/过期返回 None。"""
    if not token:
        return None
    now = time.time()
    with _pair_lock:
        item = _pair_tokens.pop(token, None)
    if not item:
        return None
    expiry, role = item
    return role if expiry > now else None


def _cookie_header(token: str, max_age: int = COOKIE_MAX_AGE) -> str:
    parts = [f"ab_token={token}", "Path=/", f"Max-Age={max_age}", "HttpOnly", "SameSite=Strict"]
    if getattr(_req, "secure", False):
        parts.append("Secure")
    return "; ".join(parts)


def _clear_cookie_header() -> str:
    return _cookie_header("", 0)


def _auth_tokens(cfg: dict) -> dict[str, str]:
    tokens: dict[str, str] = {}
    legacy = str(cfg.get("token") or "").strip()
    if legacy:
        tokens[legacy] = "admin"
    for item in cfg.get("users") or []:
        if not isinstance(item, dict):
            continue
        tok = str(item.get("token") or "").strip()
        role = str(item.get("role") or "viewer").strip().lower()
        if tok and role in ROLES:
            tokens[tok] = role
    return tokens


def ensure_auth() -> dict[str, str]:
    """返回 {token: role}；缺凭据时原子生成 admin token，已有凭据不写盘。"""
    cfg = config.load()
    tokens = _auth_tokens(cfg)
    if tokens:
        return tokens

    def mutate(latest: dict) -> None:
        if _auth_tokens(latest):
            return
        latest["token"] = secrets.token_urlsafe(24)

    config.update(mutate)
    return _auth_tokens(config.load())


# 兼容旧调用（外部脚本可能 import 过）
def ensure_token() -> str:
    return next(iter(ensure_auth()))


# 失败登录限速：每个 IP 60 秒内最多 20 次
_fail_lock = threading.Lock()
_fails: dict[str, list[float]] = {}
FAIL_WINDOW = 60
FAIL_MAX = 20


FAIL_TRACK_LIMIT = 512


def _prune_fails_locked(now: float) -> None:
    """调用方须持有 _fail_lock：移除过期的 IP 记录并限制键数量。"""
    for key, arr in list(_fails.items()):
        fresh = [t for t in arr if now - t < FAIL_WINDOW]
        if fresh:
            _fails[key] = fresh
        else:
            _fails.pop(key, None)
    if len(_fails) > FAIL_TRACK_LIMIT:
        for key in list(_fails)[: len(_fails) - FAIL_TRACK_LIMIT]:
            _fails.pop(key, None)


def _note_fail(ip: str) -> int:
    now = time.time()
    with _fail_lock:
        if len(_fails) > FAIL_TRACK_LIMIT:
            _prune_fails_locked(now)
        arr = [t for t in _fails.get(ip, []) if now - t < FAIL_WINDOW]
        arr.append(now)
        _fails[ip] = arr
        return len(arr)


def _too_many(ip: str) -> bool:
    now = time.time()
    with _fail_lock:
        arr = [t for t in _fails.get(ip, []) if now - t < FAIL_WINDOW]
        _fails[ip] = arr
        return len(arr) >= FAIL_MAX


LOGIN_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>agent-bridge 登录</title>
<style>body{background:#0b0d12;color:#e8ecf4;font:15px/1.6 -apple-system,"Microsoft YaHei",sans-serif;
display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0}
form{background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.12);border-radius:14px;
padding:24px;max-width:340px;width:86%}h1{font-size:17px;margin:0 0 4px}p{font-size:12px;color:#8b97ad;margin:0 0 16px}
input{width:100%;box-sizing:border-box;background:rgba(0,0,0,.3);border:1px solid rgba(255,255,255,.12);
border-radius:10px;color:#e8ecf4;padding:11px 12px;font:inherit;margin-bottom:12px}
button{width:100%;padding:12px;border:none;border-radius:11px;font:inherit;font-weight:700;
background:linear-gradient(135deg,#6ea8fe,#a78bfa);color:#08111f;cursor:pointer}
.err{color:#f87171;font-size:12px;margin-bottom:10px}</style></head>
<body><form method="post" action="/login">
<h1>agent-bridge</h1><p>输入 config.json 里的 token（或 users[].token）</p>
__ERR__
<input type="password" name="token" placeholder="token" autofocus autocomplete="current-password">
<button type="submit">进入面板</button></form></body></html>"""


def _first(qs: dict, key: str, default: str = "") -> str:
    return (qs.get(key) or [default])[0]


def _int_param(qs: dict, key: str, default: int, lo: int, hi: int) -> int:
    """解析整数 query 参数：非法值夹回默认，越界夹到 [lo, hi]，绝不抛 500。"""
    raw = _first(qs, key)
    if raw == "":
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, value))


# ---------------- API ----------------

@route("GET", "/api/status")
def api_status(q):
    c = ComfyClient(timeout=COMFY_TIMEOUT)
    probe = _comfy_probe()
    up = bool(probe.get("up"))
    stats = probe.get("stats") or {}
    cfg_now = config.load()
    inst_name = cfg_now.get("active_instance") or "default"
    for item in cfg_now.get("instances") or []:
        if isinstance(item, dict) and item.get("id") == inst_name:
            inst_name = item.get("name") or inst_name
            break
    d = {"comfy_url": c.base_url, "comfy_up": up, "version": __version__,
         "instance": {"id": cfg_now.get("active_instance") or "default", "name": inst_name}}
    d["local_launcher"] = (plugins.current_role() == "admin" and
                           plugins.is_loopback(plugins.current_remote()) and
                           any(c.plugin_id == "status" for c in plugins.discover()))
    if probe.get("degraded"):
        d["comfy_degraded"] = True
    if up:
        dev = (stats.get("devices") or [{}])[0]
        d["device"] = dev.get("name")
        if dev.get("vram_total"):
            total = dev["vram_total"] / 1024 ** 3
            free = dev["vram_free"] / 1024 ** 3
            d["vram"] = f"空闲 {free:.1f}G / 共 {total:.1f}G"
            d["vram_used_gb"] = round(max(0.0, total - free), 2)
    counts = _comfy_counts(up)
    d["queue"] = {"running": int(counts.get("running") or 0),
                  "pending": int(counts.get("pending") or 0)}
    try:
        from agentbridge.services import progress

        d["progress"] = progress.status()
    except Exception:
        pass
    try:
        d["workflows"] = sorted(registry.load_all())
        errors = registry.load_errors()
        if getattr(_req, "role", None) != "admin":
            errors = [{"file": e.get("file", "?"), "error": "工作流描述加载失败（详情仅管理员可见）"}
                      for e in errors]
        d["invalid_workflows"] = errors
    except Exception as exc:  # noqa: BLE001 - 面板必须永远能开
        d["workflows"] = []
        d["invalid_workflows"] = [{"file": "?", "error": str(exc) if getattr(_req, "role", None) == "admin"
                                   else "工作流描述加载失败（详情仅管理员可见）"}]
    return ok(d)


# 兼容 URL 始终保留在原权限表内。业务适配器只从已成功初始化的指定插件取得，
# 不扫描别的提供方，也不把宿主模块和会话对象暴露给适配器。
def _legacy_route(method, path, owner, name, arity):
    def dispatch(query, body=None):
        ctx = next((c for c in plugins.discover() if c.plugin_id == owner), None)
        handler = getattr(ctx, 'web_handlers', {}).get(name)
        if handler is None:
            return err('plugin_unavailable', f'该功能需要 {owner} 插件，请检查插件状态或重装。', status=503)
        web = SimpleNamespace(
            ok=ok, err=err, first=_first, integer=_int_param, media_rows=_media_rows,
            upstream=_comfy_call, job_state=_comfy_job_state, probe=_comfy_probe, timeout=COMFY_TIMEOUT,
            image_ext=IMG_EXT, video_ext=VIDEO_EXT, media_ext=MEDIA_EXT, max_body=MAX_BODY,
            file_payload=FilePayload,
        )
        if arity == 1:
            return handler(web, query)
        return handler(web, query, body if body is not None else {})

    dispatch.__name__ = name
    return route(method, path)(dispatch)


api_workflows = _legacy_route('GET', '/api/workflows', 'workflow', 'api_workflows', 1)
api_workflow_fields_get = _legacy_route('GET', '/api/workflow/fields', 'workflow', 'api_workflow_fields_get', 1)
api_workflow_fields_post = _legacy_route('POST', '/api/workflow/fields', 'workflow', 'api_workflow_fields_post', 2)
api_run = _legacy_route('POST', '/api/run', 'run', 'api_run', 2)
api_job = _legacy_route('GET', '/api/job', 'queue', 'api_job', 1)
api_progress = _legacy_route('GET', '/api/progress', 'queue', 'api_progress', 1)
api_progress_preview = _legacy_route('GET', '/api/progress/preview', 'queue', 'api_progress_preview', 1)
api_job_file = _legacy_route('GET', '/api/job/file', 'queue', 'api_job_file', 1)
api_interrupt = _legacy_route('POST', '/api/interrupt', 'queue', 'api_interrupt', 1)
api_free = _legacy_route('POST', '/api/free', 'queue', 'api_free', 1)
api_clear = _legacy_route('POST', '/api/clear', 'queue', 'api_clear', 1)
api_images = _legacy_route('GET', '/api/images', 'gallery', 'api_images', 1)
api_favorite = _legacy_route('POST', '/api/images/favorite', 'gallery', 'api_favorite', 2)
api_image = _legacy_route('GET', '/api/image', 'gallery', 'api_image', 1)
api_upload = _legacy_route('POST', '/api/upload', 'image', 'api_upload', 2)
api_models = _legacy_route('GET', '/api/models', 'models', 'api_models', 1)
api_presets = _legacy_route('GET', '/api/presets', 'preset', 'api_presets', 1)
api_presets_export = _legacy_route('GET', '/api/presets/export', 'preset', 'api_presets_export', 1)
api_presets_post = _legacy_route('POST', '/api/presets', 'preset', 'api_presets_post', 2)
api_lora = _legacy_route('GET', '/api/lora', 'lora', 'api_lora', 1)
api_lora_set = _legacy_route('POST', '/api/lora', 'lora', 'api_lora_set', 2)
api_lora_list = _legacy_route('GET', '/api/lora-list', 'lora', 'api_lora_list', 1)
api_lora_preview = _legacy_route('GET', '/api/lora-preview', 'lora', 'api_lora_preview', 1)
api_setup_status = _legacy_route('GET', '/api/setup/status', 'setup', 'api_setup_status', 1)
api_setup_scan = _legacy_route('GET', '/api/setup/scan', 'setup', 'api_setup_scan', 1)
api_setup_save = _legacy_route('POST', '/api/setup/save', 'setup', 'api_setup_save', 2)
api_setup_import = _legacy_route('POST', '/api/setup/import', 'setup', 'api_setup_import', 2)


@route("GET", "/api/plugins")
def api_plugins(q):
    snap = plugins.snapshot()
    role = plugins.current_role()
    local_admin = plugins.is_local_admin_context()
    if role != "admin":
        errors = [
            {
                "dir": plugins._clean_text(e.get("dir"), 64, "", scrub=True),
                "error": ("插件加载失败（详情仅管理员可见）" if e.get("error") else ""),
            }
            for e in snap["errors"]
        ]
        catalog = []
        for item in snap["catalog"]:
            row = dict(item)
            if row.get("error"):
                row["error"] = "插件加载失败（详情仅管理员可见）"
            catalog.append(row)
    else:
        errors = [dict(e) for e in snap["errors"]]
        catalog = [dict(item) for item in snap["catalog"]]
    return ok(
        {
            "plugins": snap["plugins"],
            "local_admin": local_admin,
            "can_reset_workers": local_admin and any(c.plugin_id == "meta" for c in plugins.discover()),
            "panels": snap["panels"],
            "errors": errors,
            "catalog": catalog,
        }
    )


def _require_plugin_admin():
    if not plugins.is_local_admin_context():
        raise CliError("forbidden", "仅本机管理员可管理插件。")


def _plugin_body(body, *, confirm=False):
    if not isinstance(body, dict):
        raise CliError("bad_param", "请求体必须是 JSON 对象")
    allowed = {"id", "confirm"} if confirm else {"id"}
    if set(body) - allowed:
        raise CliError("bad_param", "请求包含未知字段")
    pid = body.get("id")
    if not isinstance(pid, str) or not pid:
        raise CliError("bad_param", "缺少插件 id")
    if confirm and body.get("confirm") is not True:
        raise CliError("bad_param", "卸载需要 confirm: true")
    return pid


@route("POST", "/api/plugins/disable")
def api_plugins_disable(q, body):
    _require_plugin_admin()
    return ok(plugins.set_enabled(_plugin_body(body), False))


@route("POST", "/api/plugins/enable")
def api_plugins_enable(q, body):
    _require_plugin_admin()
    return ok(plugins.set_enabled(_plugin_body(body), True))


@route("POST", "/api/plugins/uninstall")
def api_plugins_uninstall(q, body):
    _require_plugin_admin()
    return ok(plugins.uninstall(_plugin_body(body, confirm=True)))


# ---------------- 多实例 / 任务中心 / 下载队列 / 插件平台扩展 ----------------

def _require_local_admin():
    if not plugins.is_local_admin_context():
        raise CliError("forbidden", "仅本机管理员可操作。")


def _clear_comfy_cache():
    with _timed_lock:
        _timed_cache.clear()
    with _media_lock:
        _media_cache.clear()


@route("GET", "/api/instances")
def api_instances(q):
    cfg = config.load()
    active = None
    for item in cfg.get("instances") or []:
        if isinstance(item, dict) and item.get("id") == cfg.get("active_instance"):
            active = item.get("id")
    return ok({"instances": instances.list_instances(), "active": cfg.get("active_instance"),
               "shared_model_dirs": instances.shared_model_dirs()})


@route("POST", "/api/instances")
def api_instances_post(q, body):
    _require_local_admin()
    if not isinstance(body, dict):
        raise CliError("bad_param", "请求体必须是 JSON 对象")
    action = body.get("action")
    if action == "scan":
        if set(body) != {"action"}:
            raise CliError("bad_param", "scan 不接受额外字段")
        from agentbridge import env_ops
        from agentbridge.services import setup
        candidates = []
        for item in setup.detect_comfy(shallow=True):
            path = item["path"]
            choices = env_ops.python_candidates({"comfy_dir": path}, include_path=False)
            python = next((x["path"] for x in choices if x["exists"]), "")
            candidates.append({"path": path, "python": python})
        return ok({"candidates": candidates})
    if action == "switch":
        if set(body) != {"action", "id"}:
            raise CliError("bad_param", "switch 只接受 action/id")
        res = instances.switch_instance(body.get("id"))
        _clear_comfy_cache()
    elif action == "add":
        if set(body) != {"action", "instance"} or not isinstance(body.get("instance"), dict):
            raise CliError("bad_param", "add 需要 instance 对象")
        res = instances.add_instance(body["instance"])
    elif action == "update":
        if set(body) != {"action", "id", "changes"} or not isinstance(body.get("changes"), dict):
            raise CliError("bad_param", "update 需要 id 与 changes 对象")
        res = instances.update_instance(body.get("id"), body["changes"])
        if body.get("id") == config.load().get("active_instance"):
            _clear_comfy_cache()
    elif action == "delete":
        if set(body) not in ({"action", "id"}, {"action", "id", "confirm"}):
            raise CliError("bad_param", "delete 需要 id 与 confirm")
        res = instances.delete_instance(body.get("id"), confirm=body.get("confirm") is True)
        _clear_comfy_cache()
    elif action == "set_shared_dirs":
        if set(body) - {"action", "dirs", "scope"} or "dirs" not in body:
            raise CliError("bad_param", "set_shared_dirs 需要 dirs（可带 scope）")
        res = instances.set_shared_model_dirs(body.get("dirs"), scope=str(body.get("scope") or "global"))
    else:
        raise CliError("bad_param", "未知实例操作")
    plugin_logs.log("host", "info", f"实例操作：{action}", category="instance")
    return ok(res)


api_instances_post.local_browser_only = True


@route("GET", "/api/tasks")
def api_tasks(q):
    include_done = _first(q, "include_done") not in ("0", "false")
    plugin = _first(q, "plugin") or None
    limit = _int_param(q, "limit", 50, 1, 200)
    rows = tasks.list_tasks(plugin=plugin, include_done=include_done, limit=limit, task_id=_first(q, "id"))
    active = sum(1 for t in tasks.list_tasks(include_done=False, limit=200))
    return ok({"tasks": rows, "active": active})


@route("POST", "/api/tasks")
def api_tasks_post(q, body):
    _require_local_admin()
    if not isinstance(body, dict) or body.get("action") not in ("cancel", "clear"):
        raise CliError("bad_param", "任务操作只支持 cancel / clear")
    action = body.get("action")
    if action == "clear":
        if set(body) != {"action"}:
            raise CliError("bad_param", "clear 不接受额外字段")
        return ok(tasks.clear_done())
    if set(body) != {"action", "id"} or not isinstance(body.get("id"), str) or not body["id"]:
        raise CliError("bad_param", "cancel 需要任务 id")
    try:
        row = tasks.cancel(body["id"])
    except KeyError:
        raise CliError("not_found", "任务不存在") from None
    except PermissionError as exc:
        raise CliError("forbidden", str(exc)) from None
    return ok(row)


api_tasks_post.local_browser_only = True


@route("GET", "/api/downloads")
def api_downloads(q):
    include_done = _first(q, "include_done") not in ("0", "false")
    limit = _int_param(q, "limit", 100, 1, 200)
    return ok({"downloads": downloads.list_downloads(include_finished=include_done, limit=limit),
               "roots": [str(r) for r in downloads.allowed_roots()]})


@route("POST", "/api/downloads")
def api_downloads_post(q, body):
    _require_local_admin()
    if not isinstance(body, dict):
        raise CliError("bad_param", "请求体必须是 JSON 对象")
    action = body.get("action")
    try:
        if action == "enqueue":
            allowed = {"action", "url", "target_dir", "filename", "expected_sha256", "headers", "overwrite", "size_limit"}
            extra = set(body) - allowed
            if extra:
                raise CliError("bad_param", "enqueue 包含未知字段：" + ", ".join(sorted(extra)[:5]))
            headers = body.get("headers")
            if headers is not None and not isinstance(headers, dict):
                raise CliError("bad_param", "headers 必须是对象")
            res = downloads.enqueue(
                body.get("url"), body.get("target_dir"), body.get("filename"),
                expected_sha256=body.get("expected_sha256"), headers=headers,
                overwrite=body.get("overwrite") is True, size_limit=body.get("size_limit"))
        elif action == "pause" and set(body) == {"action", "id"}:
            res = downloads.pause(body.get("id"))
        elif action == "resume" and set(body) == {"action", "id"}:
            res = downloads.resume(body.get("id"))
        elif action == "cancel" and set(body) == {"action", "id"}:
            res = downloads.cancel(body.get("id"))
        elif action == "retry" and set(body) == {"action", "id"}:
            res = downloads.retry(body.get("id"))
        elif action == "remove" and set(body) == {"action", "id"}:
            res = downloads.remove_record(body.get("id"))
        elif action == "clear" and set(body) == {"action"}:
            res = downloads.clear_finished()
        else:
            raise CliError("bad_param", "未知下载操作或参数不匹配")
    except CliError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CliError("bad_param", f"下载操作无效：{type(exc).__name__}") from None
    return ok(res)


api_downloads_post.local_browser_only = True


@route("GET", "/api/plugin-settings")
def api_plugin_settings(q):
    pid = _first(q, "id")
    if pid:
        schema = plugins.settings_schema(pid)
        return ok(plugin_settings.get_all(pid, schema))
    return ok({"plugins": plugins.settings_overview()})


@route("POST", "/api/plugin-settings")
def api_plugin_settings_post(q, body):
    _require_local_admin()
    if not isinstance(body, dict) or not isinstance(body.get("id"), str) or not body["id"]:
        raise CliError("bad_param", "缺少插件 id")
    allowed = {"id", "values", "reset", "keys"}
    if set(body) - allowed:
        raise CliError("bad_param", "plugin-settings 包含未知字段")
    pid = body["id"]
    schema = plugins.settings_schema(pid)
    if body.get("reset") is True:
        result = plugin_settings.reset(pid, schema, body.get("keys"))
    else:
        if not isinstance(body.get("values"), dict):
            raise CliError("bad_param", "缺少 values 对象")
        result = plugin_settings.set_values(pid, schema, body["values"])
    return ok(result)


api_plugin_settings_post.local_browser_only = True


@route("GET", "/api/plugins/logs")
def api_plugins_logs(q):
    _require_local_admin()
    return ok({"items": plugin_logs.tail(plugin=_first(q, "plugin") or None,
                                         level=_first(q, "level") or None,
                                         category=_first(q, "category") or None,
                                         limit=_int_param(q, "limit", 100, 1, 300)),
               "stats": plugin_logs.stats()})


@route("POST", "/api/plugins/logs/clear")
def api_plugins_logs_clear(q, body):
    _require_local_admin()
    if body is None:
        body = {}
    if not isinstance(body, dict) or set(body) - {"plugin"}:
        raise CliError("bad_param", "clear 只接受可选 plugin 字段")
    plugin = body.get("plugin")
    if plugin is not None and not isinstance(plugin, str):
        raise CliError("bad_param", "plugin 必须是字符串")
    return ok(plugin_logs.clear(plugin or None))


api_plugins_logs_clear.local_browser_only = True


@route("GET", "/api/plugins/diagnostics")
def api_plugins_diagnostics(q):
    _require_local_admin()
    return ok(plugins.diagnose_plugins())


@route("POST", "/api/plugins/reload")
def api_plugins_reload(q, body):
    _require_local_admin()
    pid = _plugin_body(body)
    res = plugins.reload_plugin(pid)
    plugin_logs.log("host", "info", f"重新加载插件 {pid}：{'成功' if res.get('loaded') else '失败'}",
                    category="plugin_manage")
    return ok(res)


api_plugins_reload.local_browser_only = True


@route("POST", "/api/plugins/install-local")
def api_plugins_install_local(q, body):
    _require_local_admin()
    if not isinstance(body, dict) or set(body) - {"archive_base64", "confirm", "upgrade"}:
        raise CliError("bad_param", "请求字段不合法")
    if body.get("confirm") is not True:
        raise CliError("bad_param", "安装本地插件包需要 confirm: true")
    import base64
    import binascii
    raw = body.get("archive_base64")
    if not isinstance(raw, str) or not raw or len(raw) > 12 * 1024 * 1024:
        raise CliError("bad_param", "缺少或不合法 archive_base64")
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise CliError("bad_param", "archive_base64 不是合法 base64") from None
    result = plugin_packages.install_local(data, confirm=True, upgrade=body.get("upgrade") is True, activate=True)
    return _package_response(result, "安装")


def _package_response(result, action):
    try:
        plugin_logs.log("host", "info", f"插件{action}：{result['id']} v{result['version']}", category="plugin_manage")
    except (OSError, RuntimeError, OverflowError) as exc:
        result["warnings"].append(f"写入管理日志失败：{type(exc).__name__}")
    return ok(result)


api_plugins_install_local.local_browser_only = True


@route("POST", "/api/plugins/rollback")
def api_plugins_rollback(q, body):
    _require_local_admin()
    pid = _plugin_body(body, confirm=True)
    result = plugin_packages.rollback_local(pid, confirm=True, activate=True)
    return _package_response(result, "回滚")


api_plugins_rollback.local_browser_only = True


@route("GET", "/api/gitmirror")
def api_gitmirror(q):
    return ok({"config": gitmirror.get_config()})


@route("POST", "/api/gitmirror")
def api_gitmirror_post(q, body):
    _require_local_admin()
    if not isinstance(body, dict) or body.get("action") not in ("save", "test", "resolve"):
        raise CliError("bad_param", "git 镜像操作只支持 save/test/resolve")
    action = body.get("action")
    if action == "save":
        if set(body) != {"action", "config"} or not isinstance(body.get("config"), dict):
            raise CliError("bad_param", "save 需要 config 对象")
        return ok({"config": gitmirror.set_config(body["config"])})
    if action == "test":
        if set(body) != {"action", "url"}:
            raise CliError("bad_param", "test 需要 url")
        return ok(gitmirror.test_connectivity(body["url"], timeout=8.0))
    if set(body) != {"action", "url"}:
        raise CliError("bad_param", "resolve 需要 url")
    return ok(gitmirror.resolve_git_url(body["url"]))


api_gitmirror_post.local_browser_only = True


@route("GET", "/api/remote/status")
def api_remote_status(q):
    cfg = config.load()
    tunnel = remote.tunnel_status()
    url = str(cfg.get("comfy_url") or "")
    loopback = remote.url_loopback(url)
    inst = None
    for item in cfg.get("instances") or []:
        if isinstance(item, dict) and item.get("id") == cfg.get("active_instance"):
            inst = item
            break
    allowed = loopback or bool(cfg.get("allow_remote_comfy")) or bool(inst and inst.get("remote") is True)
    out = {
        "instance": cfg.get("active_instance"),
        "url": url,
        "loopback": loopback,
        "allowed": allowed,
        "tunnel": tunnel,
    }
    if not allowed:
        out["probe"] = {"ok": False, "error_code": "remote_not_allowed",
                        "message": "远端地址未显式允许（需要在实例开启 remote 或配置 allow_remote_comfy）"}
    elif tunnel.get("configured") and not loopback and not tunnel.get("running"):
        out["probe"] = {"ok": False, "error_code": "tunnel_not_ready",
                        "message": "SSH 隧道尚未启动；启动隧道后再试"}
    else:
        out["probe"] = remote.probe(url, timeout=1.5)
        if not out["probe"].get("ok") and tunnel.get("configured") and tunnel.get("running"):
            out["probe"]["error_code"] = "tunnel_probe_failed"
            out["probe"]["message"] = "SSH 隧道已启动但远端 ComfyUI 无响应"
    return ok(out)


@route("POST", "/api/remote/tunnel")
def api_remote_tunnel(q, body):
    _require_local_admin()
    if not isinstance(body, dict) or body.get("action") not in ("start", "stop"):
        raise CliError("bad_param", "隧道操作只支持 start/stop")
    if set(body) - {"action", "instance", "confirm"}:
        raise CliError("bad_param", "隧道请求包含未知字段")
    iid = body.get("instance") if isinstance(body.get("instance"), str) else None
    if body["action"] == "start":
        if body.get("confirm") is not True:
            raise CliError("bad_param", "启动 SSH 隧道需要 confirm: true")
        return ok(remote.start_tunnel(iid, confirm=True))
    return ok(remote.stop_tunnel(iid))


api_remote_tunnel.local_browser_only = True


@route("GET", "/api/ui-slots")
def api_ui_slots(q):
    return ok({"slots": plugins.ui_slots()})


@route("GET", "/api/plugin_drops")
def api_plugin_drops(q):
    return ok({"drops": plugins.ui_drops()})


@route("GET", "/api/me")
def api_me(q):
    role = getattr(_req, "role", None)
    remote = plugins.current_remote()
    loopback = plugins.is_loopback(remote)
    return ok({
        "role": role,
        "admin": role == "admin",
        "viewer": role == "viewer",
        "loopback": bool(loopback),
        "local_admin": role == "admin" and bool(loopback),
    })


@route("GET", "/api/capabilities")
def api_capabilities(q):
    kind = _first(q, "kind") or None
    return ok({"capabilities": plugins.capabilities(kind)})


@route("GET", "/api/net")
def api_net(q):
    cfg = config.load()
    ip = lan_ip()
    port = int(cfg.get("web_port") or 8196)
    url = f"http://{ip}:{port}/"
    return ok({"lan_ip": ip, "port": port, "url": url, "host": cfg.get("web_host")})


@route("GET", "/api/qr")
def api_qr(q):
    """给 admin 生成一次性手机配对码（默认 120 秒、只能换一次会话）。

    二维码里**不放** config.json 里的长期 token；扫码后服务端把它换成
    30 天有效的 HttpOnly 会话 cookie，配对码随即作废。
    """
    from urllib.parse import quote

    if getattr(_req, "role", None) != "admin":
        return err("forbidden", "二维码只允许管理员生成", status=403)

    cfg = config.load()
    ip = lan_ip()
    port = int(cfg.get("web_port") or 8196)
    pair = _new_pair("admin")
    lan_url = f"http://{ip}:{port}/?t={quote(pair)}"
    local_url = f"http://127.0.0.1:{port}/"
    png = None
    try:
        import base64
        import io

        import segno

        buf = io.BytesIO()
        segno.make(lan_url, error="m").save(buf, kind="png", scale=7, border=2)
        png = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        pass
    return ok({
        "lan_url": lan_url,
        "local_url": local_url,
        "port": port,
        "png": png,
        "one_time": True,
        "expires_in": PAIR_TTL,
        "hint": "" if png else "没装 segno，二维码不可用；`pip install segno` 后刷新即可。",
    })


@route("POST", "/api/logout")
def api_logout(q):
    """清 cookie 并吊销当前会话。"""
    token = getattr(_req, "token", "")
    if token:
        _revoke_session(token)
    return 200, {
        "Content-Type": "application/json; charset=utf-8",
        "Set-Cookie": _clear_cookie_header(),
    }, json.dumps({"ok": True, "data": {"logged_out": True}, "error": None},
                  ensure_ascii=False).encode("utf-8")


@route("POST", "/api/auth/rotate")
def api_auth_rotate(q):
    """轮换 config.json 里的 token；旧 token 立即失效，当前会话换成新会话 cookie。

    返回新 token 供管理员保存（不打印旧 token、不写日志）。
    """
    if getattr(_req, "role", None) != "admin":
        return err("forbidden", "只有管理员可以轮换 token", status=403)
    with _auth_rotate_lock:
        new_token = secrets.token_urlsafe(24)
        config.update(lambda cfg: cfg.__setitem__("token", new_token))

        # 重新加载 token 映射，并吊销所有内存会话（旧 cookie 立即失效）
        Handler.tokens = ensure_auth()
        Handler.token = new_token
        _clear_sessions()
        with _pair_lock:
            _pair_tokens.clear()
        session = _new_session("admin")
    payload = json.dumps(
        {"ok": True, "data": {"token": new_token,
                              "warning": "旧 token 与现有会话已失效（users 列表凭据保持不变）"},
         "error": None},
        ensure_ascii=False,
    ).encode("utf-8")
    return 200, {
        "Content-Type": "application/json; charset=utf-8",
        "Set-Cookie": _cookie_header(session),
    }, payload


@route("GET", "/api/monitor")
def api_monitor(q):
    counts = _comfy_counts()
    running = int(counts.get("running") or 0)
    pending = int(counts.get("pending") or 0)
    cur = _comfy_current() if plugins.current_role() == "admin" else None

    # 空闲时不扫输出目录：以前 current 为空也 rglob 全量，白白烧 I/O。
    latest = []
    if cur:
        for row in _media_rows(config.output_dir()):
            p: Path = row["path"]
            if p.suffix.lower() not in MONITOR_IMG_EXT:
                continue
            latest.append({"name": p.name, "url": "/api/image?path=" + urllib.parse.quote(row["rel"]),
                           "mtime": int(row["mtime"])})
            if len(latest) >= 4:
                break

    return ok({"running": running, "pending": pending, "current": cur, "latest": latest})


@route("POST", "/api/config")
def api_config(q, body):
    allowed = ("dev_mode", "lora_manager")
    changes = {k: body[k] for k in allowed if k in body}
    has_default = "default_workflow" in body
    default_wf = str(body.get("default_workflow") or "").strip() if has_default else ""
    # 先校验再进入 config.update，避免持有 config 锁时再取 registry 锁（防死锁）。
    if has_default and default_wf and default_wf not in registry.load_all():
        return err("workflow_not_found", f"没有注册名为 {default_wf} 的工作流",
                   hint="先 `wf list` 看有哪些，或 `wf import` 导入。")

    def mutate(cfg):
        for key, value in changes.items():
            cfg[key] = value
        if has_default:
            cfg["default_workflow"] = default_wf

    p = config.update(mutate)
    cfg = config.load()
    return ok({"saved": str(p),
               "config": {**{k: cfg.get(k) for k in allowed},
                          "default_workflow": cfg.get("default_workflow")}})


@route("GET", "/api/update/status")
def api_update_status(q):
    return ok(update.status())


@route("POST", "/api/update/check")
def api_update_check(q, body):
    return ok(update.check_now())


@route("GET", "/api/dev/status")
def api_dev_status(q):
    from agentbridge.services import applog

    return ok(applog.stats())


@route("POST", "/api/dev/toggle")
def api_dev_toggle(q, body):
    from agentbridge.services import applog

    return ok(applog.set_enabled(bool(body.get("enabled"))))


@route("GET", "/api/logs")
def api_logs(q):
    from agentbridge.services import applog

    n = _int_param(q, "tail", 100, 1, 2000)
    level = _first(q, "level") or None
    return ok({"items": applog.tail(n, level), "stats": applog.stats()})


@route("POST", "/api/logs/clear")
def api_logs_clear(q, body):
    from agentbridge.services import applog

    return ok(applog.clear())


# ---------------- HTTP ----------------

def _inspector_payload(method, path, query, body):
    """The local node only sends image bytes and explicit library/tag operations."""
    if method == 'GET' and path == '/api/intake/assets':
        return set(query) == {'id'} and len(query['id']) == 1 and query['id'][0].isdigit()
    if query:
        return False
    if method == 'GET' or path == DESKTOP_ACTIVATE:
        return True
    if path == '/api/intake/assets':
        return set(body) == {'action', 'id', 'tags'} and body['action'] == 'tags'
    if path == '/api/intake/scan':
        return set(body) == {'name', 'data_b64', 'temporary'} and body['temporary'] is True
    required = {'name', 'data_b64', 'targets', 'tags', 'register_legacy'}
    return (path == '/api/intake/import' and required <= set(body) <= required | {'slug'}
            and body['register_legacy'] is False)


class Handler(BaseHTTPRequestHandler):
    server_version = f"agent-bridge/{__version__}"
    protocol_version = "HTTP/1.1"
    token = ""                     # 兼容：单 token（视为 admin）
    tokens: dict[str, str] = {}    # {token: role}
    # None = 读 config.json 的 local_auto_login；测试可显式覆盖
    local_auto_login: bool | None = None
    timeout = SOCKET_TIMEOUT  # 慢连接不无限占用线程

    def log_message(self, fmt, *args):
        pass

    def _given_token(self) -> str:
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        tok = (qs.get("t") or [""])[0]
        if tok:
            return tok
        cookie = self.headers.get("Cookie") or ""
        for part in cookie.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "ab_token":
                return v
        auth = self.headers.get("Authorization") or ""
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return ""

    def _is_https(self) -> bool:
        """只有回环入口+可信反代头才把 cookie 标成 Secure。

        原来的 X-Forwarded-Proto 无条件采信：局域网任意客户端发一个
        `X-Forwarded-Proto: https` 就能给明文 HTTP 会话套上 Secure，
        浏览器随后不再回传 cookie，会话直接失效；这里只信本机反代。
        """
        try:
            ip = ipaddress.ip_address(str(self.client_address[0]).split("%", 1)[0])
        except ValueError:
            return False
        mapped = getattr(ip, "ipv4_mapped", None)
        if mapped is not None:
            ip = mapped
        if not ip.is_loopback:
            return False
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",", 1)[0].strip().lower()
        if proto == "https":
            return True
        forwarded = (self.headers.get("Forwarded") or "").lower()
        return "proto=https" in forwarded

    def _local_auto_login(self) -> bool:
        """本机回环 + Host 也是回环时才免票；LAN/反代仍走 token。"""
        enabled = self.local_auto_login
        if enabled is None:
            enabled = config.load().get("local_auto_login")
        if not _truthy(enabled) or not plugins.is_loopback(self.server.server_address[0]):
            return False
        try:
            ip = ipaddress.ip_address(str(self.client_address[0]).split("%", 1)[0])
        except ValueError:
            return False
        mapped = getattr(ip, "ipv4_mapped", None)
        if mapped is not None:
            ip = mapped
        if not ip.is_loopback:
            return False
        # 只有直连本机页面才签发会话；显式凭据（含一次性配对码）优先。
        headers = self.headers
        query = urllib.parse.urlsplit(self.path).query
        if ('Authorization' in headers or 't' in urllib.parse.parse_qs(query, keep_blank_values=True)
                or is_proxied_headers(headers)):
            return False
        port = self.server.server_address[1]
        host = loopback_host_header(headers, port)
        if host is None:
            return False
        if headers.get_all('Sec-Fetch-Site', []) not in ([], ['none'], ['same-origin']):
            return False
        if not loopback_origin_ok(headers, host, 'GET'):
            return False
        refs = headers.get_all('Referer', [])
        return not refs or (len(refs) == 1 and refs[0].strip().lower().startswith('http://' + host + '/'))

    def _inspector_request(self, method, path):
        # The marker identifies the client, not a credential. Trust is limited to
        # direct local processes on a loopback-only listener with auto-login enabled.
        headers = self.headers
        return ((method, path) in _INSPECTOR_ROUTES
                and headers.get_all("X-Bridge-Client", []) == ["image-meta-inspector"]
                and not any(k in headers for k in ("Origin", "Referer", "Cookie", "Sec-Fetch-Site"))
                and (method != "POST" or headers.get_content_type() == "application/json")
                and (self._local_auto_login() or
                     ('Authorization' in headers and self._role() == 'admin'
                      and plugins.is_loopback(self.client_address[0])
                      and loopback_host_header(headers, self.server.server_address[1]) is not None
                      and not is_proxied_headers(headers))))

    def _api_role(self, method, path):
        role = self._role()
        if role is None and self._inspector_request(method, path):
            return "admin"
        return role

    def _api_auth_error(self, method: str, path: str, role: str | None) -> bool:
        """返回 True 表示已发送错误响应并结束请求。"""
        if role is None:
            ip = self.client_address[0]
            if _too_many(ip):
                self._send(err("too_many_requests", "登录失败次数过多，请 1 分钟后再试", status=429))
            else:
                _note_fail(ip)
                self._send(err("unauthorized", "缺少或错误的令牌：先访问 /login 或加 ?t=<token>", status=401))
            return True
        if method != "GET" and role != "admin" and path != "/api/logout":
            self._send(err("forbidden", "只读账号不能执行写操作", status=403))
            return True
        if method == "GET" and path in ADMIN_ONLY_GET and role != "admin":
            self._send(err("forbidden", "这个接口只允许管理员访问", status=403))
            return True
        return False

    def _guard(self, method: str) -> bool:
        """最前面的来源网段 / Host / Origin 校验；失败直接回 403。"""
        bind_host = str(self.server.server_address[0])
        if not ip_allowed(self.client_address[0]):
            self._send(err(
                "forbidden",
                "来源地址不在允许的网段内（config.json → web_allowed_cidrs）",
                hint="默认只允许本机与 10/8、172.16/12、192.168/16；Radmin 26.x 等公网地址会被拒绝。",
                status=403,
            ))
            return False
        if not host_allowed(self.headers.get("Host") or "", bind_host):
            self._send(err("forbidden", "Host 不被允许", status=403))
            return False
        if method == "POST" and not origin_allowed(self.headers, bind_host):
            self._send(err("forbidden", "跨源请求被拒绝（Origin/Referer 校验失败）", status=403))
            return False
        return True

    def _cookie_token_for(self) -> str | None:
        """给本次响应准备 cookie 值：静态 token 换成短期会话令牌。"""
        role = self._role()
        if role is None:
            return None
        given = self._given_token()
        if given and _is_session(given):
            return given
        return _new_session(role)

    @classmethod
    def _role_of(cls, token: str) -> str | None:
        mapping = dict(cls.tokens or {})
        if cls.token and cls.token not in mapping:
            mapping[cls.token] = "admin"
        token = str(token or "")
        if not token:
            return None
        for tok, role in mapping.items():
            try:
                if secrets.compare_digest(token.encode("utf-8"), tok.encode("utf-8")):
                    return role
            except Exception:
                continue
        role = _session_role(token)
        if role:
            return role
        # 配对码不是会话令牌：只在 `/` 或 /api/pair/exchange 显式兑换，
        # 绝不能拿来认证 /api/*（否则等于把一次性码当长期 admin bearer）。
        return None

    def _role(self) -> str | None:
        return self._role_of(self._given_token())

    def _authed(self) -> bool:
        return self._role() is not None

    @staticmethod
    def _log_internal(exc: BaseException, where: str) -> None:
        """内部异常只写日志，不回给客户端（避免泄漏路径/类型）。"""
        try:
            from agentbridge.services import applog

            applog.write("error", "http", f"{where}: {type(exc).__name__}: {exc}",
                         trace=traceback.format_exc()[-1500:])
        except Exception:
            pass

    def _pair_exchange(self, body: dict | None = None) -> None:
        """用一次性配对码换会话 cookie；原子消费，重放直接 401。

        这是配对码唯一能碰的 API；它不返回长期 token，也不会生成新配对码。
        """
        token = ""
        if isinstance(body, dict):
            token = str(body.get("pair") or body.get("token") or "").strip()
        if not token:
            token = self._given_token()
        ip = self.client_address[0]
        if _too_many(ip):
            self._send(err("too_many_requests", "配对码尝试次数过多，请 1 分钟后再试", status=429))
            return
        role = _consume_pair(token)
        if role is None:
            _note_fail(ip)
            self._send(err("unauthorized", "配对码无效、已使用或已过期", status=401))
            return
        session = _new_session(role)
        payload = json.dumps(
            {"ok": True, "data": {"role": role, "expires_in": COOKIE_MAX_AGE}, "error": None},
            ensure_ascii=False,
        ).encode("utf-8")
        self._send((
            200,
            {
                "Content-Type": "application/json; charset=utf-8",
                "Cache-Control": "no-store",
                "Set-Cookie": _cookie_header(session),
            },
            payload,
        ))

    def _local_browser_allowed(self, method: str, role: str | None) -> bool:
        port = self.server.server_address[1]
        host = loopback_host_header(self.headers, port)
        origins = self.headers.get_all("Origin", [])
        site_vals = self.headers.get_all("Sec-Fetch-Site", [])
        return (
            role == "admin"
            and plugins.is_loopback(self.client_address[0])
            and host is not None
            and not is_proxied_headers(self.headers)
            and site_vals in ([], ["same-origin"], ["none"])
            and loopback_origin_ok(self.headers, host, method)
            and (method != "POST" or origins == ["http://" + host])
        )

    def _browser_check(self, parsed):
        """Bind a sensitive local POST to the live browser session, never a static token."""
        headers = self.headers
        port = self.server.server_address[1]
        host = loopback_host_header(headers, port)
        if (parsed.params or parsed.query or headers.get_content_type() != 'application/json'
                or len(headers.get_all('Cookie', [])) != 1 or host is None
                or is_proxied_headers(headers) or 'Authorization' in headers
                or headers.get_all('Origin', []) != ['http://' + host]
                or headers.get_all('Sec-Fetch-Site', []) not in ([], ['same-origin'])):
            raise CliError('forbidden', '请从本机管理员面板操作。')
        token = _req.token
        if _session_role(token) != 'admin':
            raise CliError('forbidden', '请刷新面板，重新获取本机会话。')
        tag = hashlib.sha256(token.encode('ascii')).hexdigest()
        return lambda: tag if _session_role(token) == 'admin' else None

    def _gallery_request(self, method, parsed, body):
        port = self.server.server_address[1]
        host = loopback_host_header(self.headers, port)
        origins = self.headers.get_all('Origin', [])
        site_vals = self.headers.get_all('Sec-Fetch-Site', [])
        # Same-origin <img>/<video> loads commonly omit Origin and Referer.
        if (not plugins.is_loopback(self.client_address[0]) or _req.role != 'admin'
                or host is None or is_proxied_headers(self.headers)
                or 'Authorization' in self.headers
                or site_vals not in ([], ['same-origin'], ['none'])
                or not loopback_origin_ok(self.headers, host, method)
                or ((origins or method == 'POST') and origins != ['http://' + host])):
            self._send(err('forbidden', '仅限本机管理员面板。', status=403))
            return
        try:
            with plugins.request_context('admin', self.client_address[0]):
                if method == 'POST':
                    if parsed.query or parsed.params or self.headers.get_content_type() != 'application/json':
                        raise _GalleryError()
                    if not self.headers.get('Cookie') or self.headers.get('Authorization'):
                        raise _GalleryError(403)
                    ticket = _issue_gallery_ticket(_req.token, body)
                    status, headers, data = ok({'ticket': ticket})
                    self._send((status, {**headers, 'Cache-Control': 'private, no-store'}, data))
                    return
                try:
                    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True,
                                                  errors='strict', max_num_fields=3)
                except ValueError:
                    raise _GalleryError() from None
                if parsed.params or any(len(v) != 1 for v in query.values()):
                    raise _GalleryError()
                key = _gallery_key({k: v[0] for k, v in query.items()})
                with _gallery_open(_gallery_context(), key) as (path, stream, size):
                    status, start, count = _gallery_range(self.headers.get_all('Range', []), size)
                    headers = {'Content-Type': _GALLERY_MIME[path.suffix.lower()], 'Accept-Ranges': 'bytes',
                               'Cache-Control': 'private, no-store', 'Cross-Origin-Resource-Policy': 'same-origin'}
                    if status == 416:
                        headers['Content-Range'] = f'bytes */{size}'
                    elif status == 206:
                        headers['Content-Range'] = f'bytes {start}-{start + count - 1}/{size}'
                        stream.seek(start)
                    try:
                        self._send((status, headers, _GallerySlice(stream, count)))
                    except OSError:
                        self.close_connection = True  # video seek or cancellation
                    return
        except _GalleryError as exc:
            status = exc.status
        except Exception:
            status = 500
        code = {400: 'bad_param', 403: 'forbidden', 404: 'not_found', 409: 'stale_file',
                429: 'too_many_requests', 503: 'plugin_unavailable'}.get(status, 'internal_error')
        self._send(err(code, '图库媒体不可用，请刷新后重试。', status=status))

    def _dispatch(self, method: str, body: dict | None = None):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=(path == '/api/job/file'))
        role = None

        # 配对码兑换是唯一的匿名 API 入口：自己校验一次性码，不经过 /api/* 会话守卫。
        if path == PAIR_EXCHANGE_PATH:
            self._pair_exchange(body)
            return

        if path.startswith("/api/"):
            role = self._api_role(method, path)
            _req.role = role
            _req.token = self._given_token()
            if self._api_auth_error(method, path, role):
                return

        inspector = self._inspector_request(method, path)
        if inspector and not _inspector_payload(method, path, qs, body):
            self._send(err("forbidden", "不支持的节点操作。", status=403))
            return
        if (method, path) == ('POST', DESKTOP_ACTIVATE):
            if not inspector or body != {}:
                self._send(err("forbidden", "仅限本机节点唤起桌面窗口。", status=403))
                return
            from agentbridge.services import web
            self._send(ok({"activated": bool(web.activate_desktop and web.activate_desktop())}))
            return

        if (method, path) in (('GET', GALLERY_FILE), ('POST', GALLERY_TICKET)):
            self._gallery_request(method, parsed, body)
            return

        handler = API.get((method, path))
        if handler:
            try:
                if getattr(handler, "local_browser_only", False) and not self._local_browser_allowed(method, role):
                    self._send(err("forbidden", "请从本机管理员面板操作。", status=403))
                    return
                with plugins.request_context(role, self.client_address[0]):
                    result = plugins.call_route(handler, qs, body)
                self._send(result)
            except UpstreamBusy as exc:
                self._send(err("upstream_busy", "ComfyUI 调用繁忙，请稍后重试",
                               hint=str(exc), status=503))
            except CliError as exc:
                self._send(
                    err(
                        exc.code,
                        exc.message,
                        exc.hint,
                        status=run_api.http_status(exc.code, 400),
                    )
                )
            except Exception as exc:  # noqa: BLE001
                self._log_internal(exc, f"{method} {path}")
                self._send(err("internal_error", "服务器内部错误，详情见开发者日志", status=500))
            return

        for p_method, p_path, p_handler in plugins.all_routes():
            if p_method == method and p_path == path:
                try:
                    # 敏感的本机插件可选择更严格的浏览器来源校验，不改变旧 CLI 请求。
                    if getattr(p_handler, 'local_browser_only', False) and not inspector:
                        port = self.server.server_address[1]
                        host = loopback_host_header(self.headers, port)
                        origins = self.headers.get_all('Origin', [])
                        site_vals = self.headers.get_all('Sec-Fetch-Site', [])
                        if (role != 'admin' or not plugins.is_loopback(self.client_address[0])
                                or host is None or is_proxied_headers(self.headers)
                                or site_vals not in ([], ['same-origin'], ['none'])
                                or not loopback_origin_ok(self.headers, host, method)
                                or (method == 'POST' and origins != ['http://' + host])):
                            self._send(err('forbidden', '请从本机管理员面板操作。', status=403))
                            return
                    # 插件路由沿用框架 token/admin 守卫；这里把本次角色传给插件
                    check = self._browser_check(parsed) if getattr(p_handler, 'browser_session_only', False) else None
                    with plugins.request_context(role, self.client_address[0], browser_check=check):
                        result = plugins.call_route(p_handler, qs, body)
                    # 插件可以直接返回 (status, headers, payload) 控制状态码/响应头
                    if isinstance(result, tuple) and len(result) == 3:
                        self._send(result)
                    elif check or getattr(p_handler, 'no_store', False):
                        status, headers, data = ok(result)
                        if check or getattr(p_handler, 'no_store', False):
                            headers = {**headers, 'Cache-Control': 'private, no-store'}
                        self._send((status, headers, data))
                    else:
                        self._send(ok(result))
                except UpstreamBusy as exc:
                    self._send(err("upstream_busy", "ComfyUI 调用繁忙，请稍后重试",
                                   hint=str(exc), status=503))
                except CliError as exc:
                    self._send(
                        err(
                            exc.code,
                            exc.message,
                            exc.hint,
                            status=run_api.http_status(exc.code, 400),
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    self._log_internal(exc, f"plugin {p_path}")
                    try:
                        owner = plugins.route_owner(method, p_path)
                        if owner:
                            plugin_logs.log(owner, "error",
                                            f"路由 {p_path} 异常: {type(exc).__name__}: {exc}",
                                            category="runtime",
                                            detail=traceback.format_exc()[-1500:])
                    except Exception:
                        pass
                    self._send(err("plugin_error", "插件内部错误，详情见开发者日志", status=500))
                return

        if method == "GET":
            self._serve_static(path)
            return

        self._send(err("not_found", f"{method} {path}", status=404))

    def _send(self, result):
        status, headers, payload = result
        try:
            from agentbridge.services import applog

            applog.write(
                "info",
                "http",
                f"{getattr(self, '_method', '?')} {urllib.parse.urlparse(self.path).path}",
                status=status,
                ms=round((time.time() - getattr(self, "_t0", time.time())) * 1000, 1),
            )
        except Exception:
            pass
        merged = dict(SECURITY_HEADERS)
        merged.update(headers or {})
        if getattr(self, "close_connection", False) and not any(k.lower() == "connection" for k in merged):
            merged["Connection"] = "close"
        self.send_response(status)
        for k, v in merged.items():
            self.send_header(k, v)

        if isinstance(payload, _GallerySlice):
            self.send_header('Content-Length', str(payload.count))
            self.end_headers()
            payload.send(self.wfile)
            return

        if isinstance(payload, FilePayload):
            try:
                fh = payload.path.open("rb")
            except OSError:
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            try:
                actual = os.fstat(fh.fileno())
                before = payload.path.lstat()
                if (not stat.S_ISREG(actual.st_mode)
                        or not os.path.samestat(actual, before)
                        or payload.path.resolve(strict=True) != payload.path
                        or (payload.root is not None and not _policy_within(payload.path, payload.root))):
                    fh.close()
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_header("Content-Length", str(actual.st_size))
                self.end_headers()
                try:
                    while True:
                        chunk = fh.read(1 << 20)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
            finally:
                fh.close()
            return

        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _serve_static(self, path: str):
        fp: Path | None = None
        cookie_token = None

        # 静态资源与插件页面都要有效会话；登录页本身是内联 HTML，不依赖 /static。
        # 本机回环（local_auto_login）直接发 admin 会话，手机/LAN 仍走登录页。
        if path.startswith(("/static/", "/plugin/")):
            role = self._role()
            if role is None:
                if self._local_auto_login():
                    cookie_token = _new_session("admin")
                elif path.endswith((".html", "/")) or path.startswith("/plugin/"):
                    self._serve_login()
                    return
                else:
                    self._send(err("unauthorized", "需要先登录", status=401))
                    return
            else:
                cookie_token = self._cookie_token_for()

        if path in ("/", "/index.html"):
            fp = STATIC_DIR / "index.html"
            root = STATIC_DIR
        elif path.startswith("/static/"):
            root = STATIC_DIR
            fp = pathsafe.resolve_within(STATIC_DIR, path[len("/static/") :])
        else:
            root = None
            for prefix, directory in plugins.all_statics():
                if path == prefix or path.startswith(prefix + "/"):
                    rel = path[len(prefix) :].lstrip("/")
                    fp = pathsafe.resolve_within(directory, rel) if rel else directory
                    root = Path(directory)
                    break

        if fp is None or root is None or not _policy_within(fp, root):
            self._send(err("not_found", f"没有这个路由：{path}", status=404))
            return
        if fp.is_dir():
            fp = fp / "index.html"
        try:
            lst = fp.lstat()
        except OSError:
            self._send(err("not_found", "文件不存在", status=404))
            return
        if (not stat.S_ISREG(lst.st_mode) or pathsafe.is_reparse_info(lst)
                or fp.resolve() != fp or not _policy_within(fp, root)):
            self._send(err("not_found", "文件不存在", status=404))
            return

        try:
            st = fp.stat()
        except OSError:
            self._send(err("not_found", "文件不存在", status=404))
            return
        suffix = fp.suffix.lower()
        if suffix in (".js", ".mjs"):
            mime = "text/javascript; charset=utf-8"      # 不受 Windows 注册表污染影响
        elif suffix == ".css":
            mime = "text/css; charset=utf-8"
        elif suffix == ".html":
            mime = "text/html; charset=utf-8"
        elif suffix == ".json":
            mime = "application/json; charset=utf-8"
        else:
            mime = mimetypes.guess_type(str(fp))[0] or "application/octet-stream"
        etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
        headers = {"Content-Type": mime, "Cache-Control": "no-cache", "ETag": etag}
        if mime.startswith("text/html"):
            csp = page_csp(path)
            if csp:
                headers["Content-Security-Policy"] = csp
        if cookie_token:
            headers["Set-Cookie"] = _cookie_header(cookie_token)
        if (self.headers.get("If-None-Match") or "").strip() == etag:
            self._send((304, headers, b""))
            return
        self._send((200, headers, FilePayload(fp, root)))

    def _serve_login(self, error: str = "", status: int = 200) -> None:
        html = LOGIN_HTML.replace("__ERR__", f'<div class="err">{error}</div>' if error else "")
        body = html.encode("utf-8")
        self.send_response(status)
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", LOGIN_CSP)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _serve_index(self, cookie_token: str) -> None:
        body = (STATIC_DIR / "index.html").read_bytes()
        self.send_response(200)
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Security-Policy", INDEX_CSP)
        self.send_header("Set-Cookie", _cookie_header(cookie_token))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def do_GET(self):
        self._t0 = time.time()
        self._method = "GET"
        _req.secure = self._is_https()
        _req.token = self._given_token()
        _req.role = self._role()
        if not self._guard("GET"):
            return
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/login":
            if self._role() is None and _too_many(self.client_address[0]):
                self._serve_login("失败次数过多，请 1 分钟后再试", status=429)
                return
            if self._role() is None and self._local_auto_login():
                self.send_response(302)
                for k, v in SECURITY_HEADERS.items():
                    self.send_header(k, v)
                self.send_header("Location", "/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self._role() is None and self._given_token():
                _note_fail(self.client_address[0])
            self._serve_login()
            return
        if parsed.path in ("/", "/index.html"):
            role = self._role()
            if role is None:
                path_ip = self.client_address[0]
                if _too_many(path_ip):
                    self._serve_login("失败次数过多，请 1 分钟后再试", status=429)
                    return
                # 本机回环自动登录（config.json → local_auto_login）
                if self._local_auto_login():
                    self._serve_index(_new_session("admin"))
                    return
                # 扫码入口：配对码只能在这里换一次 cookie，换完立即作废
                pair_role = _consume_pair(self._given_token())
                if pair_role:
                    with _fail_lock:
                        _fails.pop(path_ip, None)
                    self._serve_index(_new_session(pair_role))
                    return
                if self._given_token():
                    _note_fail(path_ip)
                # 未通过直连或配对校验时，仅返回登录页。
                self._serve_login()
                return
            cookie_token = self._cookie_token_for()
            if cookie_token:
                self._serve_index(cookie_token)
            else:  # 理论上不会到这里；兜底只给页面，不发空 cookie
                body = (STATIC_DIR / "index.html").read_bytes()
                self.send_response(200)
                for k, v in SECURITY_HEADERS.items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Security-Policy", INDEX_CSP)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except BrokenPipeError:
                    pass
            return
        self._dispatch("GET")

    def _finish_rejected_post(self):
        """Avoid a TCP reset from closing with an unread small request body."""
        self.close_connection = True
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return
        if not 0 < size <= 65536 or self.headers.get("Transfer-Encoding"):
            return
        # The error response is already sent. Never dispatch or parse this body.
        deadline = time.monotonic() + 0.2
        try:
            self.wfile.flush()
            while size > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.connection.settimeout(remaining)
                chunk = self.rfile.read1(min(size, 8192))
                if not chunk:
                    break
                size -= len(chunk)
        except OSError:
            pass

    def do_POST(self):
        self._t0 = time.time()
        self._method = "POST"
        _req.secure = self._is_https()
        _req.token = self._given_token()
        _req.role = self._role()
        if not self._guard("POST"):
            self._finish_rejected_post()
            return
        parsed = urllib.parse.urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            self._send(err("bad_param", "Content-Length 不合法", status=400))
            return
        if length < 0:
            self.close_connection = True
            self._send(err("bad_param", "Content-Length 不合法", status=400))
            return
        if parsed.path == "/login":
            if length > MAX_LOGIN_BODY:
                self.close_connection = True
                self._serve_login("请求过大", status=413)
                return
            raw = self.rfile.read(length) if length else b""
            form = urllib.parse.parse_qs(raw.decode("utf-8", errors="replace"))
            token = (form.get("token") or [""])[0]
            ip = self.client_address[0]
            if _too_many(ip):
                self._serve_login("失败次数过多，请 1 分钟后再试", status=429)
                return
            role = self._role_of(token)
            if role:
                with _fail_lock:
                    _fails.pop(ip, None)
                session = _new_session(role)
                body = b"ok"
                self.send_response(302)
                for k, v in SECURITY_HEADERS.items():
                    self.send_header(k, v)
                self.send_header("Location", "/")
                self.send_header("Set-Cookie", _cookie_header(session))
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except BrokenPipeError:
                    pass
                return
            _note_fail(ip)
            if _too_many(ip):
                self._serve_login("失败次数过多，请 1 分钟后再试", status=429)
            else:
                self._serve_login("token 不对", status=401)
            return
        if parsed.path.startswith("/api/") and parsed.path != PAIR_EXCHANGE_PATH:
            role = self._api_role("POST", parsed.path)
            _req.role = role
            _req.token = self._given_token()
            if self._api_auth_error("POST", parsed.path, role):
                self._finish_rejected_post()
                return
        limit = SMALL_BODY_POST.get(parsed.path, MAX_BODY)
        if length > limit:
            self.close_connection = True
            if limit >= 1024 * 1024:
                shown = f"{limit // 1024 // 1024} MB"
            elif limit >= 1024:
                shown = f"{limit // 1024} KB"
            else:
                shown = f"{limit} B"
            self._send(err("bad_param", f"请求体过大（上限 {shown}）", status=413))
            return
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            body = {}
        else:
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("gbk", errors="replace")
            try:
                body = json.loads(text, parse_constant=_reject_json_constant)
            except (json.JSONDecodeError, ValueError):
                self._send(err("bad_param", "请求体不是合法 JSON"))
                return
            if not isinstance(body, dict):
                self._send(err("bad_param", "请求体必须是 JSON 对象"))
                return
        if parsed.path == '/api/service/exit':
            host = loopback_host_header(self.headers, self.server.server_address[1])
            if (_req.role != 'admin' or not plugins.is_loopback(self.client_address[0])
                    or not host or is_proxied_headers(self.headers) or 'Authorization' in self.headers
                    or self.headers.get_all('Origin', []) != ['http://' + host]
                    or self.headers.get_all('Sec-Fetch-Site', []) not in ([], ['same-origin'])
                    or not loopback_origin_ok(self.headers, host, 'POST')
                    or body != {'confirm': 'exit-bridge-studio'}):
                self._send(err('forbidden', '仅限本机管理员确认退出。', status=403))
                return
            self._send(ok({'stopping': True}))
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        self._dispatch("POST", body)


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """限制并发连接数；Windows 上端口独占（防止静默复用别人的监听）。"""

    daemon_threads = True
    request_queue_size = 64
    # Windows 的 SO_REUSEADDR 语义允许两个进程绑同一端口，必须关掉
    allow_reuse_address = os.name != "nt"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._slots = threading.BoundedSemaphore(MAX_CONCURRENCY)

    def server_bind(self):
        if os.name == "nt":
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except (AttributeError, OSError):
                pass
        super().server_bind()

    def process_request(self, request, client_address):
        # 主线程还要处理桌面端的停止中断，不能等待空槽或慢客户端读响应。
        if not self._slots.acquire(blocking=False):
            try:
                request.setblocking(False)
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\n"
                                b"Retry-After: 1\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass  # 对端断开或暂不可写，直接关闭，不重试。
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def _bind_host_problem(host: str) -> str:
    """启动前的绑定地址检查：公网 IP 字面量必须显式允许。"""
    text = str(host or "").strip().strip("[]")
    if text in ("", "0.0.0.0", "::", "localhost"):
        return ""
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return ""  # 主机名无法判定，交给操作系统解析；运行时会打印实际绑定
    if ip.is_loopback or ip.is_private or ip.is_link_local:
        return ""
    if config.load().get("web_allow_public") is True:
        return ""
    return (
        f"拒绝绑定公网地址 {text}：如确需公网监听，请先在 config.json 设置 "
        f"web_allow_public=true（不推荐），或改用 127.0.0.1 / 局域网 IP。"
    )


def main(host: str | None = None, port: int | None = None, open_browser: bool = False,
         tray: bool = False) -> int:
    try:
        config.ensure_migrated()
    except Exception:
        pass
    cfg = config.load()
    host = host or cfg.get("web_host") or "127.0.0.1"
    if port is None:
        port = int(cfg.get("web_port") or 8196)
    else:
        port = int(port)
    problem = _bind_host_problem(host)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    Handler.tokens = ensure_auth()
    # 首次启动会自动生成 token 写回配置；只写配置，绝不打印 token。
    Handler.token = next((t for t, r in Handler.tokens.items() if r == "admin"), "")
    if not Handler.tokens:
        print("没有可用的访问令牌，拒绝启动。请检查 config.json 的 token / users。", file=sys.stderr)
        return 2
    # 启动预热：插件只发现一次；装/删插件后重启生效
    try:
        plugins.discover(refresh=True)
        for p_method, p_path, _handler in plugins.all_routes():
            if (p_method, p_path) in API:
                print(f"[web] 路由冲突：{p_method} {p_path} 由核心覆盖插件路由", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print(f"[plugins] 预热失败：{exc}", file=sys.stderr)

    try:
        httpd = BoundedThreadingHTTPServer((host, port), Handler)
    except OSError as exc:
        print(f"端口 {port} 绑定失败：{exc}", file=sys.stderr)
        print("换个端口：`comfyctl web --port 8191`，或改 config.json 的 web_port。", file=sys.stderr)
        return 1

    ip = lan_ip()
    bound_port = httpd.server_address[1]
    print("agent-bridge Web UI", flush=True)
    login = "本机自动登录" if _truthy(cfg.get("local_auto_login")) and plugins.is_loopback(httpd.server_address[0]) else "请在登录页输入 token"
    print(f"本机：http://127.0.0.1:{bound_port}/   （{login}）", flush=True)
    print(f"局域网：http://{ip}:{bound_port}/", flush=True)
    print("token 已写入 config.json（不打印）；二维码请登录后在面板里点「配对」 生成（一次性、2 分钟有效）。", flush=True)
    if host in ("0.0.0.0", "::"):
        print(f"警告：正在监听所有网卡（实际地址 {ip}），来源仍受 web_allowed_cidrs 限制；", flush=True)
        print("      Radmin 26.x 等非私网地址会被 403 拒绝。", flush=True)
    elif host not in ("127.0.0.1", "::1", "localhost"):
        print(f"警告：监听地址是 {host}，请确认它只在可信网段内。", flush=True)
    print("Ctrl+C 退出", flush=True)

    # 纯后台运行（例如 `Bridge Studio.exe --start`）没有窗口入口，给通知区域一个图标：
    # 单击打开面板，右键菜单可打开程序目录或停止后台服务。失败不影响服务本身。
    tray_icon = None
    if tray_mod.wanted(tray) and tray_mod.supported():
        try:
            url = tray_mod.panel_url(host, bound_port)
            candidate = tray_mod.TrayIcon(
                url, title="Bridge Studio",
                root_dir=config.ROOT, on_exit=httpd.shutdown,
            )
            if candidate.start():
                tray_icon = candidate
        except Exception:
            tray_icon = None

    # 启动后尝试检查一次更新；后台线程、失败静默，不阻塞启动也不弹窗。
    try:
        update.start_check()
    except Exception:
        pass

    # 进度由实际消费者按需订阅，纯后台空闲时不连接 ComfyUI。

    # 任务记忆：启动时清空上次缓存并后台轮询 ComfyUI 队列；关闭时停止轮询。
    try:
        queue_memory.start()
    except Exception as exc:  # noqa: BLE001
        print(f"[queue-memory] 启动失败：{type(exc).__name__}", file=sys.stderr)

    if open_browser or os.environ.get("AGENT_BRIDGE_OPEN"):
        try:
            import webbrowser

            webbrowser.open(f"http://127.0.0.1:{bound_port}/")
        except Exception:
            pass

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出")
    finally:
        try:
            queue_memory.stop()
        except Exception:
            pass
        try:
            downloads.shutdown()
        except Exception:
            pass
        try:
            tasks.cancel_all()
        except Exception:
            pass
        try:
            remote.stop_all()
        except Exception:
            pass
        if tray_icon is not None:
            tray_icon.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
