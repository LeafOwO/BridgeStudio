"""HTTP adapters for queue; the host owns access checks and legacy URLs."""
from __future__ import annotations

import os
import re
import stat
import threading
import time
import urllib.parse
from pathlib import Path

from agentbridge import config, pathsafe, plugins
from agentbridge.output import (
    CliError,
    E_BAD_PARAM,
    E_COMFY_DOWN,
    E_COMFY_HTTP,
    E_COMFY_TIMEOUT,
    E_NOT_FOUND,
    E_TOO_LARGE,
)
from agentbridge.services import queue, queue_memory
from agentbridge.comfy import (
    ComfyClient,
    check_components,
    is_link_or_reparse,
    norm_sub,
    posix_sub,
    verdict_hint,
)

_JOB_FILE_KEYS = {"type", "filename", "subfolder", "t"}
_JOB_FILE_EXTS = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp",
    ".mp4", ".webm", ".mkv", ".mov",
    ".mp3", ".flac", ".opus", ".wav", ".ogg",
}
_JOB_FILE_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mkv": "video/x-matroska",
    ".mov": "video/quicktime", ".mp3": "audio/mpeg", ".flac": "audio/flac",
    ".opus": "audio/ogg", ".wav": "audio/wav", ".ogg": "audio/ogg",
}
_PID_RE = re.compile(r"[A-Za-z0-9_-]{1,200}")

_GRANT_TTL = 600.0
_GRANT_LIMIT = 2048
_grant_lock = threading.Lock()
_output_grants: dict[tuple[str, str, str], float] = {}


def _grant_key(type_: str, subfolder: str, filename: str) -> tuple[str, str, str]:
    return str(type_), norm_sub(subfolder), str(filename).casefold()


def _grant_output(type_: str, subfolder: str, filename: str) -> None:
    key = _grant_key(type_, subfolder, filename)
    now = time.time()
    with _grant_lock:
        for old in [k for k, exp in _output_grants.items() if exp < now]:
            _output_grants.pop(old, None)
        _output_grants[key] = now + _GRANT_TTL
        if len(_output_grants) > _GRANT_LIMIT:
            overflow = len(_output_grants) - _GRANT_LIMIT
            for old, _exp in sorted(_output_grants.items(), key=lambda kv: kv[1])[:overflow]:
                _output_grants.pop(old, None)


def _has_grant(type_: str, subfolder: str, filename: str) -> bool:
    key = _grant_key(type_, subfolder, filename)
    now = time.time()
    with _grant_lock:
        expiry = _output_grants.get(key)
        if expiry is None:
            return False
        if expiry < now:
            _output_grants.pop(key, None)
            return False
        return True


def _reset_output_grants() -> None:
    with _grant_lock:
        _output_grants.clear()


def _valid_job_filename(value: str) -> bool:
    if not isinstance(value, str) or not (1 <= len(value) <= 255):
        return False
    if value != value.strip() or value in (".", "..") or ".." in value:
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return False
    if any(ch in '/\\:*?"<>|' for ch in value):
        return False
    return Path(value).suffix.lower() in _JOB_FILE_EXTS


def _valid_job_subfolder(value: str) -> bool:
    if not isinstance(value, str) or len(value) > 512:
        return False
    if ":" in value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return False
    text = value.replace("\\", "/")
    if text in ("", "."):
        return True
    if text.startswith("/") or text.endswith("/"):
        return False
    parts = text.split("/")
    if len(parts) > 8:
        return False
    return all(part and len(part) <= 120 and part not in (".", "..") for part in parts)


def _within(root: Path, target: Path) -> bool:
    try:
        base = os.path.normcase(os.path.realpath(str(root)))
        cand = os.path.normcase(os.path.realpath(str(target)))
        return os.path.commonpath([base, cand]) == base
    except (OSError, ValueError):
        return False


def _map_view_error(web, exc: CliError):
    if exc.code == E_COMFY_HTTP and (exc.data or {}).get("status") == 404:
        return web.err("not_found", "文件不存在或已被清理", status=404)
    if exc.code == E_NOT_FOUND:
        return web.err("not_found", "文件不存在或不可预览", status=404)
    if exc.code == E_TOO_LARGE:
        return web.err("too_large", "文件过大，无法通过预览接口读取", status=413)
    if exc.code == E_COMFY_TIMEOUT:
        return web.err("comfy_timeout", "读取 ComfyUI 输出超时", status=504)
    if exc.code == E_COMFY_DOWN:
        return web.err("comfy_down", "ComfyUI 不可用", status=503)
    if exc.code == E_BAD_PARAM:
        return web.err("bad_param", "参数不合法", status=400)
    return web.err("comfy_http_error", "ComfyUI 读取输出失败", status=502)


def api_cancel_pending(query, body):
    if plugins.current_role() != 'admin':
        raise CliError('forbidden', '只有管理员可以取消等待任务')
    if query:
        raise CliError('bad_param', '请在请求体中指定一个 prompt_id')
    return queue.cancel_pending(queue.payload_id(body))


def api_job(web, q):
    pid = web.first(q, 'id')
    if 'detail' in q:
        # The legacy job status GET is also available to viewers. Never broaden it.
        if plugins.current_role() != 'admin':
            return web.err('forbidden', '任务详情只允许管理员访问', status=403)
        if q['detail'] != ['1'] or len(q.get('id', [])) != 1:
            return web.err('bad_param', '请指定唯一的 id 和 detail=1')
        data = web.upstream(lambda: queue.detail(pid, timeout=web.timeout))
        status, headers, body = web.ok(data)
        return status, {**headers, 'Cache-Control': 'private, no-store'}, body
    if not pid:
        return web.err("bad_param", "缺少 id")
    is_admin = plugins.current_role() == "admin"
    c = ComfyClient(timeout=web.timeout)
    hist = web.upstream(lambda: c.history(pid))
    if hist:
        state, detail = c.history_status(hist)
        if state == "cancelled":
            return web.ok({"status": "cancelled", "detail": detail if is_admin else "任务已取消"})
        if state == "error":
            if not is_admin:
                return web.ok({"status": "error", "detail": "任务执行失败"})
            failure = c.failure_verdict(pid, hist)
            return web.ok(
                {
                    "status": "error",
                    "detail": detail,
                    "failure": failure,
                    "hint": verdict_hint(failure),
                }
            )
        outputs = c.extract_outputs(hist)
        items = []
        for o in outputs:
            row = dict(o)
            itype = str(row.get("type") or "output")
            kind = row.get("kind")
            fn = row.get("filename") if isinstance(row.get("filename"), str) else ""
            sub = posix_sub(row.get("subfolder", ""))
            if kind != "text":
                row["subfolder"] = sub
            if row.get("path"):
                row["name"] = fn or Path(row["path"]).name
            elif fn:
                row["name"] = fn
            url = None
            if kind in ("image", "video") and itype == "output" and row.get("path"):
                try:
                    rel = str(Path(row["path"]).relative_to(config.output_dir())).replace("\\", "/")
                except ValueError:
                    rel = None
                if rel and Path(row["path"]).is_file() and Path(row["path"]).suffix.lower() in web.media_ext:
                    url = "/api/image?path=" + urllib.parse.quote(rel)
            if url is None and kind in ("image", "video", "audio") and fn:
                target_type = "temp" if itype == "temp" else "output"
                if Path(fn).suffix.lower() in _JOB_FILE_EXTS:
                    query = urllib.parse.urlencode({
                        "type": target_type,
                        "filename": fn,
                        "subfolder": sub,
                    })
                    url = "/api/job/file?" + query
                    _grant_output(target_type, sub, fn)
            if url is not None:
                row["url"] = url
            elif kind != "text":
                row.pop("url", None)
            if not is_admin:
                row.pop("path", None)
                row.pop("content", None)
                if not row.get("url"):
                    row.pop("url", None)
            items.append(row)
        return web.ok({"status": "done", "images": [i for i in items if i.get("kind") == "image"], "outputs": items})

    state = web.job_state(pid)
    if state:
        return web.ok(state)
    return web.ok({"status": "unknown"})


def api_progress(web, q):
    from agentbridge.services import progress

    pid = web.first(q, "id")
    if not pid:
        return web.err("bad_param", "缺少 id")
    progress.start()
    return web.ok({"prompt_id": pid, **progress.snapshot(pid), "watcher": progress.status()})


def api_progress_preview(web, q):
    from agentbridge.services import progress

    pid = web.first(q, "id")
    if not isinstance(pid, str) or not _PID_RE.fullmatch(pid):
        return web.err("bad_param", "缺少或不合法的 id")
    item = progress.preview(pid)
    if not item:
        return web.err("not_found", "暂无实时预览", status=404)
    data, mime = item
    return 200, {"Content-Type": mime, "Cache-Control": "private, no-store"}, data


def api_job_file(web, q):
    if not isinstance(q, dict):
        return web.err("bad_param", "参数不合法", status=400)
    for key in q:
        if key not in _JOB_FILE_KEYS:
            return web.err("bad_param", "包含不支持的参数", status=400)
    raw: dict[str, str] = {}
    for key in ("type", "filename", "subfolder", "t"):
        values = q.get(key)
        if values is None:
            raw[key] = ""
            continue
        if isinstance(values, (list, tuple)):
            if len(values) != 1:
                return web.err("bad_param", "参数不唯一", status=400)
            values = values[0]
        if not isinstance(values, str):
            return web.err("bad_param", "参数不合法", status=400)
        raw[key] = values
    kind = raw["type"]
    filename = raw["filename"]
    subfolder = raw["subfolder"]
    if kind not in ("temp", "output"):
        return web.err("bad_param", "type 只支持 temp 或 output", status=400)
    if not _valid_job_filename(filename):
        return web.err("bad_param", "文件名不合法或类型不支持", status=400)
    if not _valid_job_subfolder(subfolder):
        return web.err("bad_param", "子目录不合法", status=400)
    sub = posix_sub(subfolder)
    if not _has_grant(kind, sub, filename):
        return web.err("not_found", "文件不存在或未授权访问", status=404)
    if kind == "output":
        root = config.output_dir()
        rel = f"{sub}/{filename}" if sub else filename
        resolved = pathsafe.resolve_within(root, rel)
        if resolved is None:
            return web.err("path_denied", "文件不在输出目录内", status=403)
        ok, exists = check_components(root, rel)
        if not ok:
            return web.err("path_denied", "文件路径不安全", status=403)
        if exists:
            if not resolved.is_file() or not _within(root, resolved):
                return web.err("not_found", "文件不存在或类型不支持", status=404)
            try:
                info = os.lstat(resolved)
            except OSError:
                return web.err("not_found", "文件不存在", status=404)
            if not stat.S_ISREG(info.st_mode) or is_link_or_reparse(info):
                return web.err("not_found", "文件不存在或类型不支持", status=404)
            if resolved.suffix.lower() not in _JOB_FILE_EXTS:
                return web.err("not_found", "文件不存在或类型不支持", status=404)
            mime = _JOB_FILE_MIME.get(resolved.suffix.lower(), "application/octet-stream")
            return 200, {"Content-Type": mime, "Cache-Control": "private, max-age=60"}, web.file_payload(resolved, root)
        try:
            data, mime = web.upstream(
                lambda: ComfyClient(timeout=10).view_bytes(filename, sub, "output")
            )
        except CliError as exc:
            return _map_view_error(web, exc)
        return 200, {"Content-Type": mime, "Cache-Control": "private, max-age=30"}, data
    try:
        data, mime = web.upstream(
            lambda: ComfyClient(timeout=10).view_bytes(filename, sub, "temp")
        )
    except CliError as exc:
        return _map_view_error(web, exc)
    return 200, {"Content-Type": mime, "Cache-Control": "private, max-age=30"}, data


def api_interrupt(web, q):
    web.upstream(lambda: ComfyClient(timeout=web.timeout).interrupt())
    return web.ok({"interrupted": True})


def api_free(web, q):
    """卸载模型、释放显存（等价于 `comfyctl free`）。

    ComfyUI 跑完不会主动卸模型，缓存会一直占着；存面板里给一只手点的地方。
    """
    def work():
        c = ComfyClient(timeout=web.timeout)
        if c.probe(web.timeout) is None:
            return False
        c.free_memory()
        return True

    if not web.upstream(work):
        return web.err("comfy_down", "ComfyUI 没在跑，无需释放显存")
    return web.ok({"freed": True})


def api_clear(web, q):
    def work():
        c = ComfyClient(timeout=web.timeout)
        qd = c.queue()
        ids = [str(i[1]) for i in (qd.get("queue_pending") or []) if len(i) > 1]
        if ids:
            c.delete_queued(ids)
            queue.confirm_removed(c, ids)
        return len(ids)

    return web.ok({"removed": web.upstream(work)})


def _admin_memory():
    if plugins.current_role() != "admin":
        raise CliError("forbidden", "只有管理员可以访问任务记忆")


def api_queue_memory(query, body):
    _admin_memory()
    if set(query or ()) - {"t"}:
        raise CliError(E_BAD_PARAM, "任务记忆列表不接受查询参数")
    return queue_memory.list_state()


def api_queue_memory_detail(query, body):
    _admin_memory()
    if set(query or ()) - {"t", "id"}:
        raise CliError(E_BAD_PARAM, "任务详情只接受 id 参数")
    values = (query or {}).get("id")
    if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], str):
        raise CliError(E_BAD_PARAM, "请指定唯一的 id")
    return queue_memory.detail(values[0])


def api_queue_rerun(query, body):
    _admin_memory()
    if query:
        raise CliError(E_BAD_PARAM, "不接受查询参数，请在请求体中指定")
    if body is None:
        body = {}
    if not isinstance(body, dict) or body.keys() - {"prompt_id"}:
        raise CliError(E_BAD_PARAM, "请求体只接受可选的 prompt_id")
    pid = body.get("prompt_id")
    if pid is not None:
        pid = queue_memory.require_id(pid)
    return queue_memory.rerun_unfinished(pid)


api_queue_memory.no_store = True
api_queue_memory_detail.no_store = True
api_queue_rerun.no_store = True

HANDLERS = {
    'api_job': api_job,
    'api_progress': api_progress,
    'api_progress_preview': api_progress_preview,
    'api_job_file': api_job_file,
    'api_interrupt': api_interrupt,
    'api_free': api_free,
    'api_clear': api_clear,
}
