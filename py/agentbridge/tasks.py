"""宿主统一后台任务中心（K-06）。

线程级取消（`threading.Event`）+ 可选子进程终止。任务表只在内存里保留最近
N 条，不落盘；HTTP 线程只负责登记/查询/请求取消，不阻塞执行。
"""

from __future__ import annotations

import sys
import threading
import time
import traceback
import uuid
from collections import OrderedDict, deque

MAX_ACTIVE = 32
HISTORY_KEEP = 50


class CancelledError(Exception):
    """任务被用户取消。"""


class TaskHandle:
    def __init__(self, task: dict, cancel_event: threading.Event):
        self._task = task
        self._event = cancel_event
        self._lock = threading.Lock()
        self._process = None

    @property
    def id(self) -> str:
        return self._task["id"]

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check_cancel(self) -> None:
        if self._event.is_set():
            raise CancelledError("任务已取消")

    def update(self, *, detail: str | None = None, progress: float | None = None) -> None:
        with self._lock:
            if detail is not None:
                self._task["detail"] = str(detail)[:500]
            if progress is not None:
                try:
                    value = float(progress)
                except (TypeError, ValueError):
                    value = None
                if value is not None:
                    self._task["progress"] = max(0.0, min(100.0, round(value, 1)))
            self._task["updated_at"] = time.time()

    def bind_process(self, proc) -> None:
        with self._lock:
            self._process = proc
            if self._event.is_set() and proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass
            if self._event.is_set():
                raise CancelledError("任务已取消")

    def on_cancel(self, callback) -> None:
        """登记取消回调（例如终止子进程/清理临时文件）。"""
        with self._lock:
            self._task.setdefault("_cancel_callbacks", []).append(callback)
            if self._event.is_set():
                try:
                    callback()
                except Exception:
                    pass

    def _fire_cancel(self) -> None:
        with self._lock:
            callbacks = list(self._task.get("_cancel_callbacks") or [])
            proc = self._process
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        for fn in callbacks:
            try:
                fn()
            except Exception:
                pass

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)


_lock = threading.RLock()
_tasks: "OrderedDict[str, dict]" = OrderedDict()
_handles: dict[str, TaskHandle] = {}
_events: dict[str, threading.Event] = {}


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _prune_locked() -> None:
    done = [tid for tid, t in _tasks.items() if t["status"] in ("done", "failed", "cancelled")]
    while len(done) > HISTORY_KEEP:
        tid = done.pop(0)
        _tasks.pop(tid, None)
        _handles.pop(tid, None)
        _events.pop(tid, None)


def _public(task: dict) -> dict:
    out = {k: v for k, v in task.items() if not k.startswith("_")}
    out["cancel_requested"] = bool(out.get("cancel_requested"))
    return out


def start(title: str, fn, *, subtitle: str = "", plugin: str = "", cancellable: bool = True,
          meta: dict | None = None) -> dict:
    """登记并在后台线程执行 fn(handle)。返回任务快照。"""
    if not isinstance(title, str) or not title.strip():
        raise ValueError("任务标题不能为空")
    title = title.strip()[:120]
    with _lock:
        active = sum(1 for t in _tasks.values() if t["status"] in ("queued", "running"))
        if active >= MAX_ACTIVE:
            raise RuntimeError("后台任务过多，请等待现有任务完成")
    tid = _new_id()
    event = threading.Event()
    now = time.time()
    task = {
        "id": tid,
        "title": title,
        "subtitle": str(subtitle or "")[:200],
        "detail": "",
        "progress": None,
        "status": "queued",
        "plugin": str(plugin or ""),
        "cancellable": bool(cancellable),
        "cancel_requested": False,
        "error": "",
        "error_type": "",
        "result": None,
        "meta": dict(meta) if isinstance(meta, dict) else {},
        "created_at": now,
        "updated_at": now,
        "finished_at": None,
    }
    handle = TaskHandle(task, event)
    with _lock:
        _tasks[tid] = task
        _handles[tid] = handle
        _events[tid] = event
        _prune_locked()

    def runner():
        with _lock:
            task["status"] = "running"
            task["updated_at"] = time.time()
        try:
            result = fn(handle)
            if event.is_set() or handle.cancelled:
                raise CancelledError("任务已取消")
            with _lock:
                task["status"] = "done"
                try:
                    import json
                    json.dumps(result)
                    task["result"] = result
                except (TypeError, ValueError):
                    task["result"] = None
                task["updated_at"] = time.time()
                task["finished_at"] = task["updated_at"]
        except CancelledError:
            with _lock:
                task["status"] = "cancelled"
                task["cancel_requested"] = True
                task["updated_at"] = time.time()
                task["finished_at"] = task["updated_at"]
        except BaseException as exc:  # noqa: BLE001 - 任务失败只落状态
            trace = traceback.format_exc()[-1500:]
            with _lock:
                task["status"] = "cancelled" if event.is_set() else "failed"
                task["error"] = str(exc)[:800]
                task["error_type"] = type(exc).__name__
                task["_trace"] = trace
                task["updated_at"] = time.time()
                task["finished_at"] = task["updated_at"]
            try:
                from . import plugin_logs
                plugin_logs.log(plugin or "host", "error", f"任务失败：{title}：{type(exc).__name__}: {exc}",
                                category="task", detail=trace)
            except Exception:
                pass

    thread = threading.Thread(target=runner, name=f"bridge-task-{tid}", daemon=True)
    with _lock:
        task["_thread"] = thread
    try:
        thread.start()
    except Exception:
        with _lock:
            task["status"] = "failed"
            task["error"] = "无法启动后台线程"
            task["finished_at"] = time.time()
    return get(tid) or _public(task)


def get(task_id: str) -> dict | None:
    with _lock:
        task = _tasks.get(str(task_id or ""))
        return _public(task) if task else None


def list_tasks(*, plugin: str | None = None, include_done: bool = True, limit: int = 50) -> list[dict]:
    with _lock:
        rows = []
        for task in reversed(_tasks.values()):
            if plugin and task.get("plugin") != plugin:
                continue
            if not include_done and task["status"] in ("done", "failed", "cancelled"):
                continue
            rows.append(_public(task))
            if len(rows) >= max(1, min(int(limit or 50), 200)):
                break
        return rows


def cancel(task_id: str) -> dict:
    tid = str(task_id or "")
    with _lock:
        task = _tasks.get(tid)
        if task is None:
            raise KeyError(tid)
        handle = _handles.get(tid)
        event = _events.get(tid)
        if task["status"] in ("done", "failed", "cancelled"):
            return _public(task)
        if not task.get("cancellable", True):
            raise PermissionError("该任务不支持取消")
        task["cancel_requested"] = True
        task["updated_at"] = time.time()
        if event is not None:
            event.set()
    if handle is not None:
        handle._fire_cancel()
    with _lock:
        task = _tasks.get(tid)
        if task and task["status"] in ("queued", "running"):
            # 立即反映取消请求；工作线程若及时响应会把状态标成 cancelled。
            task["detail"] = (task.get("detail") or "") + "（正在取消…）"
        return _public(task) if task else {"id": tid, "status": "cancelled"}


def clear_done() -> dict:
    with _lock:
        removed = [tid for tid, t in list(_tasks.items())
                   if t["status"] in ("done", "failed", "cancelled")]
        for tid in removed:
            _tasks.pop(tid, None)
            _handles.pop(tid, None)
            _events.pop(tid, None)
    return {"removed": len(removed)}


def wait(task_id: str, timeout: float = 10.0) -> dict | None:
    deadline = time.monotonic() + float(timeout)
    while time.monotonic() < deadline:
        task = get(task_id)
        if task is None or task["status"] in ("done", "failed", "cancelled"):
            return task
        time.sleep(0.02)
    return get(task_id)


def cancel_all() -> int:
    n = 0
    with _lock:
        ids = [tid for tid, t in _tasks.items() if t["status"] in ("queued", "running")]
    for tid in ids:
        try:
            cancel(tid)
            n += 1
        except Exception:
            pass
    return n


def cancel_for_plugin(plugin_id: str) -> int:
    n = 0
    with _lock:
        ids = [tid for tid, t in _tasks.items()
               if t.get("plugin") == plugin_id and t["status"] in ("queued", "running")]
    for tid in ids:
        try:
            cancel(tid)
            n += 1
        except Exception:
            pass
    return n


def clear_plugin(plugin_id: str) -> int:
    with _lock:
        removed = [tid for tid, t in list(_tasks.items())
                   if t.get("plugin") == plugin_id and t["status"] in ("done", "failed", "cancelled")]
        for tid in removed:
            _tasks.pop(tid, None)
            _handles.pop(tid, None)
            _events.pop(tid, None)
    return len(removed)
