"""统一模型下载队列（K-05）。

- 仅允许下载到模型目录白名单（当前实例 models 根 / 配置 download_dirs）；
- `.part` 临时文件 + 断点续传（Range）+ 完成后 SHA-256 校验再原子改名；
- 支持暂停/继续/取消/重试；状态持久化到 `.state/downloads/jobs.json`；
- 不记录请求头与凭据，日志与 API 不回显凭据。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path

from . import config
from .output import CliError

MAX_RECORDS = 100
CHUNK = 64 * 1024
MAX_REDIRECTS = 5
_SHA = re.compile(r"^[a-f0-9]{64}\Z")
_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class _Cancelled(Exception):
    pass


_lock = threading.RLock()
_queues: dict[Path, OrderedDict[str, dict]] = {}


def _all_jobs():
    for queue in _queues.values():
        yield from queue.values()


def _busy(job: dict) -> bool:
    return job.get("_thread") is not None or job["status"] in ("queued", "running", "paused")


def _reserve_target(target: Path, owner=None) -> None:
    for job in _all_jobs():
        if job is not owner and _busy(job) and Path(job["target_dir"]) / job["filename"] == target:
            raise CliError("download_busy", "同名文件正在下载，请等待完成或取消原任务。")


@contextmanager
def retiring_instance(instance_id: str):
    # Keep enqueue and archive mutually exclusive, including when an id is reused.
    with _lock:
        root = config.global_state_root()
        if instance_id != "default":
            root = root / "instances" / instance_id
        path = root / "downloads" / "jobs.json"
        if any(_busy(j) for j in _queues.get(path, {}).values()):
            raise CliError("download_busy", "实例仍有下载任务，请先完成或取消下载。")
        yield
        _queues.pop(path, None)


def reset_for_tests() -> None:
    with _lock:
        for job in list(_all_jobs()):
            ev = job.get("_cancel")
            if ev is not None:
                ev.set()
            resume = job.get("_resume")
            if resume is not None:
                resume.set()
        _queues.clear()


def _now() -> float:
    return time.time()


def _bad(msg: str, hint: str = "") -> CliError:
    return CliError("bad_param", msg, hint=hint)


def allowed_roots() -> list[Path]:
    cfg = config.load()
    roots: list[Path] = []
    comfy = str(cfg.get("comfy_dir") or "").strip()
    if comfy:
        try:
            models = Path(comfy).expanduser().resolve() / "models"
            roots.append(models)
        except (OSError, ValueError):
            pass
    try:
        lora = config.lora_dir()
        if lora is not None:
            roots.append(lora.parent)
    except Exception:
        pass
    for extra in (cfg.get("download_dirs") or []):
        if isinstance(extra, str) and extra.strip():
            try:
                roots.append(Path(extra).expanduser().resolve())
            except (OSError, ValueError):
                pass
    out = []
    seen = set()
    for root in roots:
        key = str(root).casefold()
        if key not in seen:
            seen.add(key)
            out.append(root)
    return out


def _resolve_target(target_dir: Path, *, require_exists: bool = False) -> Path:
    try:
        resolved = Path(os.path.realpath(str(target_dir)))
    except (OSError, ValueError):
        raise _bad("目标目录无法解析")
    if not any(resolved == root or _is_within(root, resolved) for root in allowed_roots()):
        raise CliError("forbidden", "下载目录不在模型库白名单内",
                       hint="请在实例 comfy_dir/models 下选择分类目录，或配置 download_dirs。")
    if require_exists and not resolved.is_dir():
        raise CliError("not_found", "下载目标目录不存在")
    return resolved


def _is_within(root: Path, target: Path) -> bool:
    try:
        return target == root or target.is_relative_to(root)
    except ValueError:
        return False


def _clean_filename(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise _bad("文件名不能为空")
    name = name.strip()
    if len(name) > 180 or "/" in name or "\\" in name or name in (".", "..") or _BAD_NAME.search(name):
        raise _bad("文件名不合法（不能包含路径分隔符或非法字符）")
    if name.endswith((" ", ".")):
        raise _bad("文件名不能以空格或点结尾")
    if name.casefold() in {"con", "prn", "aux", "nul"} or re.match(r"^(com|lpt)[1-9]$", name, re.I):
        raise _bad("文件名是系统保留名")
    if name.startswith("."):
        raise _bad("文件名不能以点开头")
    return name


def _valid_url(url: str) -> bool:
    if not isinstance(url, str) or not url or len(url) > 2048 or any(c.isspace() or ord(c) < 32 for c in url):
        return False
    try:
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            return False
        if u.username is not None or u.password is not None:
            return False
        return True
    except ValueError:
        return False


_SENSITIVE_QUERY = frozenset((
    "token", "api_key", "apikey", "key", "signature", "sig", "auth", "authorization",
    "access_token", "x-amz-signature", "x-amz-credential", "x-amz-security-token",
    "x-goog-signature", "x-goog-credential", "secret", "password", "passwd", "credential",
))
_SENSITIVE_PARTS = ("token", "secret", "signature", "credential", "password", "passwd")


def _sensitive_query_key(key: str) -> bool:
    low = str(key or "").lower()
    if low in _SENSITIVE_QUERY:
        return True
    return any(part in low for part in _SENSITIVE_PARTS)


def _url_has_sensitive(url: str) -> bool:
    try:
        u = urllib.parse.urlsplit(str(url))
    except Exception:
        return False
    q = urllib.parse.parse_qsl(u.query, keep_blank_values=True)
    return any(_sensitive_query_key(k) for k, _v in q)


def _redact_url(url: str) -> str:
    try:
        u = urllib.parse.urlsplit(str(url))
        q = urllib.parse.parse_qsl(u.query, keep_blank_values=True)
        if not q and not u.fragment:
            return url
        clean = [(k, "<已隐藏>" if _sensitive_query_key(k) else v) for k, v in q]
        return urllib.parse.urlunsplit((u.scheme, u.netloc, u.path,
                                        urllib.parse.urlencode(clean) if q else "", ""))
    except Exception:
        return url


def _public(job: dict) -> dict:
    out = {k: v for k, v in job.items() if not k.startswith("_")}
    total = job.get("bytes_total")
    done = job.get("bytes_done") or 0
    out["percent"] = round(min(100.0, 100.0 * done / total), 1) if total else None
    raw_url = str(job.get("url", ""))
    redacted = _redact_url(raw_url)
    out["url"] = redacted
    out["url_redacted"] = bool(job.get("url_redacted")) or redacted != raw_url
    return out


def _state_path() -> Path:
    return config.state_dir("downloads") / "jobs.json"


def _save(path: Path) -> None:
    with _lock:
        rows = []
        _prune(_queues[path])
        for job in _queues[path].values():
            row = {k: v for k, v in job.items() if not k.startswith("_")}
            raw_url = str(row.get("url") or "")
            redacted = _redact_url(raw_url)
            if redacted != raw_url:
                # 含凭据的地址只以脱敏形式落盘；内存中的 job.url 仍保留原始值供当前任务使用。
                row["url"] = redacted
                row["url_redacted"] = True
            rows.append(row)
        data = {"version": 1, "jobs": rows}
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except OSError:
            pass
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass


def _load(path: Path) -> OrderedDict[str, dict]:
    if path in _queues:
        return _queues[path]
    jobs = OrderedDict()
    rows = []
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict) and isinstance(data.get("jobs"), list):
                rows = data["jobs"]
        except Exception:
            rows = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        job = {k: row.get(k) for k in (
            "id", "url", "target_dir", "filename", "expected_sha256", "status", "bytes_done",
            "bytes_total", "speed_bps", "eta_sec", "error", "error_code", "created_at",
            "updated_at", "finished_at", "attempts", "checksum", "size_limit", "overwrite",
            "url_redacted")}
        job["bytes_done"] = int(job.get("bytes_done") or 0)
        job["bytes_total"] = int(job["bytes_total"]) if job.get("bytes_total") is not None else None
        job["attempts"] = int(job.get("attempts") or 1)
        job["error"] = str(job.get("error") or "")
        job["error_code"] = str(job.get("error_code") or "")
        job["size_limit"] = int(job["size_limit"]) if job.get("size_limit") else None
        job["url_redacted"] = job.get("url_redacted") is True or (
            _url_has_sensitive(job.get("url") or "") and "<已隐藏>" in str(job.get("url") or ""))
        if job["status"] in ("queued", "running", "paused"):
            job["status"] = "failed"
            job["error"] = "服务重启后下载已中断，可重试"
            job["error_code"] = "interrupted"
        job["_cancel"] = threading.Event()
        job["_resume"] = threading.Event()
        job["_resume"].set()
        job["_thread"] = None
        job["_path"] = path
        jobs[job["id"]] = job
    _prune(jobs)
    _queues[path] = jobs
    return jobs


def _prune(jobs) -> None:
    finished = [jid for jid, j in jobs.items() if not _busy(j)]
    while len(finished) > MAX_RECORDS:
        jid = finished.pop(0)
        jobs.pop(jid, None)


def _active_count() -> int:
    """并发计数按仍存活的下载线程统计（暂停中的线程同样占用并发槽）。"""
    count = 0
    for job in _all_jobs():
        thread = job.get("_thread")
        if thread is not None and thread.is_alive():
            count += 1
    return count


def _schedule() -> None:
    with _lock:
        if _active_count() >= max(1, int(config.load().get("download_max_concurrent") or 2)):
            return
        for job in _all_jobs():
            if job["status"] == "queued" and job.get("_thread") is None:
                thread = threading.Thread(target=_run, args=(job,), name=f"bridge-dl-{job['id']}", daemon=True)
                job["_thread"] = thread
                job["status"] = "running"
                job["updated_at"] = _now()
                try:
                    thread.start()
                except Exception:
                    job["status"] = "failed"
                    job["error"] = "无法启动下载线程"
                    job["_thread"] = None
                break


def enqueue(url: str, target_dir: str | Path, filename: str, *, expected_sha256: str | None = None,
            headers: dict | None = None, size_limit: int | None = None, overwrite: bool = False) -> dict:
    if not _valid_url(url):
        raise _bad("下载地址必须是 http/https 且不能内嵌凭据")
    clean_headers = {}
    for k, v in (headers or {}).items():
        if str(k).lower() not in ("authorization", "accept", "user-agent"):
            raise _bad("不支持的请求头")
        text = str(v)
        if "\r" in text or "\n" in text or len(text) > 4096:
            raise _bad("请求头不合法")
        clean_headers[str(k)] = text
    sha = None
    if expected_sha256:
        sha = str(expected_sha256).strip().lower()
        if not _SHA.match(sha):
            raise _bad("expected_sha256 必须是 64 位十六进制")
    filename = _clean_filename(filename)
    path = config.state_root() / "downloads" / "jobs.json"
    root = _resolve_target(Path(target_dir))
    if not root.exists():
        root.mkdir(parents=True, exist_ok=True)
    final = root / filename
    if final.exists() and not overwrite:
        raise CliError("file_exists", f"目标文件已存在：{filename}", hint="换一个文件名或删除现有文件后重试。")
    if size_limit is not None:
        if type(size_limit) is not int or not 1 <= size_limit <= 200 * 1024 ** 3:
            raise _bad("size_limit 不合法")
    with _lock:
        if path != _state_path():
            raise CliError("instance_changed", "当前实例已切换，请重新选择下载目录。")
        jobs = _load(path)
        _reserve_target(final)
        jid = uuid.uuid4().hex[:10]
        now = _now()
        job = {
            "id": jid, "url": url, "target_dir": str(root), "filename": filename,
            "expected_sha256": sha, "status": "queued", "bytes_done": 0, "bytes_total": None,
            "speed_bps": 0, "eta_sec": None, "error": "", "error_code": "",
            "created_at": now, "updated_at": now, "finished_at": None, "attempts": 1,
            "checksum": None, "size_limit": size_limit, "overwrite": bool(overwrite),
            "_cancel": threading.Event(), "_resume": threading.Event(), "_thread": None,
            "_path": path, "_headers": clean_headers, "_restart_used": False,
        }
        job["_resume"].set()
        jobs[jid] = job
        _save(job["_path"])
        _schedule()
        return _public(job)


def _fail(job: dict, code: str, message: str, *, cleanup: bool = False) -> None:
    part = Path(job["target_dir"]) / (job["filename"] + ".part")
    if cleanup:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
    with _lock:
        job["status"] = "failed"
        job["error_code"] = code
        job["error"] = message[:500]
        job["_thread"] = None
        job["updated_at"] = _now()
        job["finished_at"] = job["updated_at"]
        job["_resume"] = threading.Event()
        _save(job["_path"])
    _schedule()


class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, max_redirects=MAX_REDIRECTS):
        super().__init__()
        self.max_redirections = max_redirects

    def redirect_request(self, req, fp, code, msg, hdrs, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        if parsed.scheme not in ("http", "https") or parsed.username is not None or parsed.password is not None:
            raise urllib.error.HTTPError(newurl, code, "重定向地址不允许", hdrs, fp)
        new = super().redirect_request(req, fp, code, msg, hdrs, newurl)
        if new is not None:
            old_host = urllib.parse.urlsplit(req.full_url).netloc.lower()
            if parsed.netloc.lower() != old_host:
                for name in ("Authorization",):
                    if new.has_header(name):
                        new.remove_header(name)
        return new


def _run(job: dict) -> None:
    with _lock:
        url = job["url"]
        target_dir = Path(job["target_dir"])
        filename = job["filename"]
        expected = job.get("expected_sha256")
        size_limit = job.get("size_limit")
        headers = dict(job.get("_headers") or {})
        cancel = job["_cancel"]
        resume = job["_resume"]
    if job.get("url_redacted"):
        _fail(job, "url_redacted", "含凭据的地址已脱敏，请重新添加下载")
        return
    part = target_dir / (filename + ".part")
    final = target_dir / filename

    def check_cancel():
        if cancel.is_set():
            raise _Cancelled()

    def wait_if_paused():
        while not resume.is_set():
            check_cancel()
            time.sleep(0.05)
            check_cancel()

    try:
        if size_limit and final.exists() and final.stat().st_size > size_limit:
            _fail(job, "size_limit", "目标文件超过大小上限", cleanup=True)
            return
        offset = part.stat().st_size if part.exists() else 0
        # Without a checksum a leftover file may belong to a different model.
        if not expected or (size_limit and offset > size_limit):
            offset = 0
        req_headers = {"User-Agent": "BridgeStudio-downloader", "Accept": "*/*", "Accept-Encoding": "identity"}
        req_headers.update(headers)
        if offset:
            req_headers["Range"] = f"bytes={offset}-"
        req = urllib.request.Request(url, headers=req_headers, method="GET")
        opener = urllib.request.build_opener(_GuardedRedirect())
        try:
            resp = opener.open(req, timeout=30)
        except urllib.error.HTTPError as exc:
            http_code = exc.code
            try:
                exc.close()
            except Exception:
                pass
            if http_code == 416 and offset and not job.get("_restart_used"):
                part.unlink(missing_ok=True)
                job["_restart_used"] = True
                job["bytes_done"] = 0
                # 保持目标占用，直接重新入队，避免在两次调度之间被同名任务抢占。
                with _lock:
                    check_cancel()
                    job["_thread"] = None
                    job["status"] = "queued"
                    job["error"] = ""
                    job["error_code"] = ""
                    job["finished_at"] = None
                    job["attempts"] += 1
                    job["_cancel"] = threading.Event()
                    job["_resume"] = threading.Event()
                    job["_resume"].set()
                    _save(job["_path"])
                _schedule()
                return
            msg = {401: "需要登录或令牌无效（401）", 403: "无权限下载（403）", 404: "文件不存在（404）"}.get(
                http_code, f"下载服务器返回 {http_code}")
            _fail(job, f"http_{http_code}", msg)
            return
        except Exception as exc:  # noqa: BLE001
            _fail(job, "network", f"网络错误：{type(exc).__name__}")
            return
        with resp:
            status = getattr(resp, "status", 200) or 200
            final_url = resp.geturl()
            if urllib.parse.urlsplit(final_url).scheme not in ("http", "https"):
                _fail(job, "bad_redirect", "重定向到不允许的协议")
                return
            cl = resp.headers.get("Content-Length")
            length = int(cl) if cl and cl.isdigit() else None
            if status == 206:
                m = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", resp.headers.get("Content-Range") or "", re.I)
                if not m or int(m[1]) != offset or int(m[2]) + 1 != int(m[3]) or int(m[3]) <= offset or (
                        length is not None and length != int(m[3]) - offset):
                    _fail(job, "bad_range", "服务器返回的续传范围不完整或与本地文件不一致", cleanup=True)
                    return
                total = int(m[3])
                mode = "ab" if offset else "wb"
            elif status == 200:
                offset = 0
                total = length
                mode = "wb"
            else:
                _fail(job, "incomplete", f"下载服务器未返回文件（HTTP {status}）")
                return
            if size_limit and total is not None and total > size_limit:
                _fail(job, "size_limit", f"文件超过大小上限：{total} 字节")
                return
            remaining = (total - offset) if total is not None else None
            try:
                free = shutil.disk_usage(target_dir).free
            except OSError:
                free = None
            if free is not None and remaining is not None and remaining > free:
                _fail(job, "disk_space", f"磁盘空间不足：需要 {remaining} 字节，剩余 {free} 字节")
                return
            with _lock:
                job["bytes_total"] = total
                job["bytes_done"] = offset
                # 响应头到达前可能已被暂停：暂停时不要覆盖状态，由 resume 置位后继续。
                if resume.is_set() and job["status"] != "paused":
                    job["status"] = "running"
                job["updated_at"] = _now()
            last_save = time.monotonic()
            speed_window = []
            with open(part, mode) as fh:
                while True:
                    wait_if_paused()
                    check_cancel()
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    fh.write(chunk)
                    offset += len(chunk)
                    if size_limit and offset > size_limit:
                        raise ValueError("size_limit")
                    now = _now()
                    speed_window.append((now, len(chunk)))
                    while speed_window and now - speed_window[0][0] > 1.5:
                        speed_window.pop(0)
                    span = (speed_window[-1][0] - speed_window[0][0]) if len(speed_window) > 1 else 0
                    speed = int(sum(x[1] for x in speed_window) / span) if span > 0.05 else 0
                    with _lock:
                        job["bytes_done"] = offset
                        job["speed_bps"] = speed
                        job["eta_sec"] = int((total - offset) / speed) if speed and total else None
                        job["updated_at"] = now
                    if time.monotonic() - last_save > 1.0:
                        last_save = time.monotonic()
                        _save(job["_path"])
            check_cancel()
            if offset == 0 or (total is not None and offset != total):
                _fail(job, "incomplete", f"下载不完整：收到 {offset} 字节，预期 {total} 字节，请重试。")
                return

        if expected:
            h = hashlib.sha256()
            with open(part, "rb") as fh:
                while True:
                    wait_if_paused()
                    check_cancel()
                    chunk = fh.read(CHUNK)
                    if not chunk:
                        break
                    h.update(chunk)
            actual_sha = h.hexdigest()
            if actual_sha != expected:
                _fail(job, "sha_mismatch",
                      f"SHA-256 校验失败：期望 {expected[:12]}…，实际 {actual_sha[:12]}…", cleanup=True)
                return
        with _lock:
            check_cancel()
            if final.exists() and not job.get("overwrite"):
                _fail(job, "file_exists", f"目标文件已存在：{filename}", cleanup=False)
                return
            os.replace(part, final)
            job["status"] = "done"
            job["checksum"] = "ok" if expected else "not_required"
            job["bytes_done"] = offset
            job["_thread"] = None
            job["updated_at"] = _now()
            job["finished_at"] = job["updated_at"]
            _save(job["_path"])
    except _Cancelled:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        with _lock:
            job["status"] = "cancelled"
            job["error_code"] = ""
            job["error"] = ""
            job["_thread"] = None
            job["updated_at"] = _now()
            job["finished_at"] = job["updated_at"]
            _save(job["_path"])
        _schedule()
        return
    except ValueError:
        _fail(job, "size_limit", "文件超过大小上限", cleanup=True)
        return
    except Exception as exc:  # noqa: BLE001
        _fail(job, "io", f"写入或读取失败：{type(exc).__name__}: {exc}", cleanup=False)
        return

    _schedule()


def list_downloads(*, include_finished: bool = True, limit: int = 100) -> list[dict]:
    with _lock:
        jobs = _load(_state_path())
        rows = []
        for job in reversed(jobs.values()):
            if not include_finished and job["status"] in ("done", "failed", "cancelled"):
                continue
            rows.append(_public(job))
            if len(rows) >= max(1, min(int(limit or 100), 200)):
                break
        return rows


def get_download(job_id: str) -> dict | None:
    with _lock:
        jobs = _load(_state_path())
        job = jobs.get(str(job_id or ""))
        return _public(job) if job else None


def _find(job_id: str) -> dict:
    with _lock:
        jobs = _load(_state_path())
        job = jobs.get(str(job_id or ""))
        if job is None:
            raise CliError("not_found", f"下载任务不存在：{job_id}")
        return job


def pause(job_id: str) -> dict:
    with _lock:
        job = _find(job_id)
        if job["status"] in ("done", "failed", "cancelled", "paused"):
            return _public(job)
        if job["status"] == "queued" and job.get("_thread") is None:
            job["status"] = "paused"
            job["updated_at"] = _now()
            _save(job["_path"])
            return _public(job)
        job["_resume"].clear()
        job["status"] = "paused"
        job["speed_bps"] = 0
        job["updated_at"] = _now()
        _save(job["_path"])
        return _public(job)


def resume(job_id: str) -> dict:
    with _lock:
        job = _find(job_id)
        status = job["status"]
        if status not in ("paused", "failed"):
            # 极端竞态兜底：若状态已是 running 但恢复事件被清掉，重新置位避免卡死。
            ev = job.get("_resume")
            if status == "running" and ev is not None and not ev.is_set():
                ev.set()
            return _public(job)
        if status == "failed" and job.get("url_redacted"):
            raise CliError("bad_param", "含凭据的地址已脱敏，请重新添加下载")
        if status == "failed" and job["error_code"] not in ("network", "io", "interrupted", "http_416", "incomplete"):
            return _public(job)
        thread = job.get("_thread")
        alive = thread is not None and thread.is_alive()
        if status == "failed":
            _reserve_target(Path(job["target_dir"]) / job["filename"], job)
            job["error"] = ""
            job["error_code"] = ""
            job["finished_at"] = None
            job["attempts"] += 1
            if job.get("_cancel") is None or job["_cancel"].is_set():
                job["_cancel"] = threading.Event()
            job["_resume"] = threading.Event()
            job["_resume"].set()
            job["_thread"] = None
            job["status"] = "queued"
        elif alive:
            # 线程仍存活（例如在等待响应头时被暂停）：置位事件即可恢复，不重复调度。
            job["_resume"].set()
            job["status"] = "running"
            job["updated_at"] = _now()
            _save(job["_path"])
            return _public(job)
        else:
            job["_resume"].set()
            job["_thread"] = None
            job["status"] = "queued"
        job["updated_at"] = _now()
        _save(job["_path"])
        _schedule()
        return _public(job)


def cancel(job_id: str) -> dict:
    with _lock:
        job = _find(job_id)
        if job["status"] in ("done", "failed", "cancelled"):
            return _public(job)
        cancel_ev = job.get("_cancel")
        if cancel_ev is not None:
            cancel_ev.set()
        job["_resume"].set()
        thread = job.get("_thread")
        if thread is None:
            # 尚未开始（queued/paused）：直接取消并清理临时文件
            part = Path(job["target_dir"]) / (job["filename"] + ".part")
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            job["status"] = "cancelled"
            job["updated_at"] = _now()
            job["finished_at"] = job["updated_at"]
            _save(job["_path"])
        else:
            job["status"] = "cancelled"
            job["updated_at"] = _now()
            _save(job["_path"])
    if thread is not None and thread.is_alive() and thread is not threading.current_thread():
        thread.join(timeout=3.0)
    with _lock:
        return _public(job)


def retry(job_id: str) -> dict:
    with _lock:
        job = _find(job_id)
        if job["status"] not in ("failed", "cancelled"):
            raise CliError("bad_param", "只有失败或已取消的任务可以重试")
        if job.get("_thread") is not None:
            raise CliError("bad_param", "任务仍在运行")
        if job.get("url_redacted"):
            raise CliError("bad_param", "含凭据的地址已脱敏，请重新添加下载")
        _reserve_target(Path(job["target_dir"]) / job["filename"], job)
        job["error"] = ""
        job["error_code"] = ""
        job["finished_at"] = None
        job["checksum"] = None
        job["attempts"] = int(job.get("attempts") or 1) + 1
        job["_cancel"] = threading.Event()
        job["_resume"] = threading.Event()
        job["_resume"].set()
        job["status"] = "queued"
        job["bytes_done"] = 0
        job["updated_at"] = _now()
        _save(job["_path"])
        _schedule()
        return _public(job)


def remove_record(job_id: str) -> dict:
    with _lock:
        jobs = _load(_state_path())
        job = jobs.get(str(job_id or ""))
        if job is None:
            raise CliError("not_found", "下载任务不存在")
        if _busy(job):
            raise CliError("bad_param", "任务尚未结束，请先取消")
        jobs.pop(job["id"], None)
        _save(job["_path"])
        return {"id": job["id"], "removed": True}


def clear_finished() -> dict:
    with _lock:
        path = _state_path()
        jobs = _load(path)
        ids = [jid for jid, j in jobs.items() if not _busy(j)]
        for jid in ids:
            jobs.pop(jid, None)
        _save(path)
        return {"removed": len(ids)}


def wait(job_id: str, timeout: float = 10.0) -> dict | None:
    deadline = time.monotonic() + float(timeout)
    while time.monotonic() < deadline:
        job = get_download(job_id)
        if job is None or job["status"] in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.05)
    return get_download(job_id)


def shutdown() -> None:
    """退出时取消进行中的任务并尽量清理临时文件。"""
    with _lock:
        for job in _all_jobs():
            if job["status"] in ("running", "queued", "paused"):
                ev = job.get("_cancel")
                if ev is not None:
                    ev.set()
                res = job.get("_resume")
                if res is not None:
                    res.set()
