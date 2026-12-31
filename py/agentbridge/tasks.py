"""宿主统一后台任务中心（K-06）。

线程级取消（`threading.Event`）+ 可选子进程终止。任务表只在内存里保留最近
N 条，不落盘；HTTP 线程只负责登记/查询/请求取消，不阻塞执行。
"""

from __future__ import annotations

import json
import threading
import time
import traceback
import uuid
from collections import OrderedDict

MAX_ACTIVE = 32
HISTORY_KEEP = 50


class CancelledError(Exception):
    """任务被用户取消。"""


def _text(value, limit=None):
    return str(value)[:limit].encode("utf-8", "replace").decode()


def _timestamp(task):
    try:
        return time.time()
    except (OSError, OverflowError, RuntimeError) as exc:
        task["timestamp_error"] = type(exc).__name__
        return task["updated_at"]


def _report(task, stage, exc):
    # 插件异常的格式化与日志都可能失败，不能阻断取消或改写终态。
    try:
        from . import plugin_logs
        plugin_logs.log(task["plugin"], "error", f"{stage}：{task['title']}：{type(exc).__name__}",
                        category="task", detail=traceback.format_exc()[-1500:])
    except BaseException as failure:
        with _lock:
            task["log_error"] = f"{stage}：{type(exc).__name__}，记录失败：{type(failure).__name__}"


def _snapshot(value):
    # 与 Web 响应采用相同的编码，隔离任务返回后仍可能被修改的对象。
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")


class TaskHandle:
    def __init__(self, task: dict, cancel_event: threading.Event):
        self._task = task
        self._event = cancel_event
        self._cancel_observed = False
        self._process = None
        self._callbacks = []

    @property
    def id(self) -> str:
        return self._task["id"]

    @property
    def cancelled(self) -> bool:
        if self._event.is_set():
            self._cancel_observed = True
        return self._cancel_observed

    def check_cancel(self) -> None:
        if self._event.is_set():
            raise CancelledError("任务已取消")

    def update(self, *, detail: str | None = None, progress: float | None = None) -> None:
        with _lock:
            if detail is not None:
                self._task["detail"] = _text(detail, 500)
            if progress is not None:
                try:
                    value = float(progress)
                except (TypeError, ValueError):
                    value = None
                if value is not None:
                    self._task["progress"] = max(0.0, min(100.0, round(value, 1)))
            self._task["updated_at"] = _timestamp(self._task)

    def bind_process(self, proc) -> None:
        with _lock:
            if not self.cancelled:
                self._process = proc
                return
        self._stop_process(proc)
        raise CancelledError("任务已取消")

    def _stop_process(self, proc) -> None:
        try:
            if proc is not None and proc.poll() is None:
                proc.terminate()
        except BaseException as exc:
            _report(self._task, "终止子进程失败", exc)

    def _notify(self, callback) -> None:
        try:
            callback()
        except BaseException as exc:
            _report(self._task, "取消回调失败", exc)

    def on_cancel(self, callback) -> None:
        """取消前登记由取消方调用，取消后登记则立即执行一次。"""
        with _lock:
            if not self._event.is_set():
                self._callbacks.append(callback)
                return
        self._notify(callback)

    def _fire_cancel(self) -> None:
        # 事件置位后，新登记直接执行，不再修改原队列。
        callbacks, self._callbacks = self._callbacks, []
        proc, self._process = self._process, None
        self._stop_process(proc)
        for callback in callbacks:
            self._notify(callback)

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout) and self.cancelled


_lock = threading.RLock()
_tasks: "OrderedDict[str, dict]" = OrderedDict()


def _remove_done_locked(plugin_id: str | None = None, *, keep: int = 0) -> int:
    ids = [tid for tid, task in _tasks.items()
           if task["status"] in ("done", "failed", "cancelled")
           and (plugin_id is None or task["plugin"] == plugin_id)]
    if keep:
        ids = ids[:-keep]
    for tid in ids:
        del _tasks[tid]
    return len(ids)


def _public(task: dict) -> dict:
    out = {k: v for k, v in task.items() if not k.startswith("_")}
    out["meta"] = json.loads(out["meta"]) if out["meta"] else {}
    if out["result"] is not None:
        out["result"] = json.loads(out["result"])
    if out["status"] == "cancelled":
        out["detail"] = "任务已取消，已执行的操作可能仍然生效"
    elif out["cancel_requested"] and out["status"] in ("queued", "running"):
        out["detail"] = "正在取消…"
    return out


def start(title: str, fn, *, subtitle: str = "", plugin: str = "", cancellable: bool = True,
          meta: dict | None = None, owner=None) -> dict:
    """登记并在后台线程执行 fn(handle)。返回任务快照。"""
    if not isinstance(title, str) or not title.strip():
        raise ValueError("任务标题不能为空")
    title = _text(title.strip(), 120)
    tid = uuid.uuid4().hex[:12]
    now = time.time()
    task = {
        "id": tid,
        "title": title,
        "subtitle": _text(subtitle or "", 200),
        "detail": "",
        "progress": None,
        "status": "queued",
        "plugin": _text(plugin or ""),
        "cancellable": bool(cancellable),
        "cancel_requested": False,
        "error": "",
        "error_type": "",
        "result": None,
        "meta": _snapshot(meta) if isinstance(meta, dict) else None,
        "created_at": now,
        "updated_at": now,
        "finished_at": None,
    }
    handle = TaskHandle(task, threading.Event())
    with _lock:
        active = sum(t["status"] in ("queued", "running") for t in _tasks.values())
        if active >= MAX_ACTIVE:
            raise RuntimeError("后台任务过多，请等待现有任务完成")
        task["_handle"] = handle
        task["_owner"] = owner
        _tasks[tid] = task
        _remove_done_locked(keep=HISTORY_KEEP)

    def finish_locked(status, **fields):
        finished = _timestamp(task)
        task.update(status=status, updated_at=finished, finished_at=finished, **fields)
        del task["_handle"], task["_owner"]

    def runner():
        try:
            with _lock:
                task.update(status="running", updated_at=_timestamp(task))
            handle.check_cancel()
            result = fn(handle)
            # 兼容通过 wait 或 cancelled 响应取消的任务。迟到的取消请求不能抹掉已提交的结果。
            if handle._cancel_observed:
                raise CancelledError()
            try:
                fields = {"result": _snapshot(result)}
            except BaseException as exc:
                fields = {"result_error": f"任务已执行，结果无法显示：{type(exc).__name__}"}
            with _lock:
                finish_locked("done", **fields)
        except CancelledError:
            with _lock:
                finish_locked("cancelled", cancel_requested=True)
        except BaseException as exc:
            kind = type(exc).__name__
            try:
                message = _text(exc, 800)
            except BaseException as failure:
                message = f"{kind}，异常描述不可用：{type(failure).__name__}"
            with _lock:
                finish_locked("failed", error=message or kind, error_type=kind)
            _report(task, "任务失败", exc)

    try:
        threading.Thread(target=runner, name=f"bridge-task-{tid}", daemon=True).start()
    except Exception:
        with _lock:
            finish_locked("failed", error="无法启动后台线程")
    return get(tid) or _public(task)


def get(task_id: str) -> dict | None:
    with _lock:
        task = _tasks.get(str(task_id or ""))
        return _public(task) if task else None


def list_tasks(*, plugin: str | None = None, include_done: bool = True, limit: int = 50,
               task_id: str | None = None) -> list[dict]:
    with _lock:
        rows = []
        for task in reversed(_tasks.values()):
            if task_id and task["id"] != task_id:
                continue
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
        if task["status"] in ("done", "failed", "cancelled") or task["cancel_requested"]:
            return _public(task)
        if not task.get("cancellable", True):
            raise PermissionError("该任务不支持取消")
        task["cancel_requested"] = True
        handle = task["_handle"]
        handle._event.set()
        task["updated_at"] = _timestamp(task)
    handle._fire_cancel()
    with _lock:
        return _public(task)


def clear_done() -> dict:
    with _lock:
        return {"removed": _remove_done_locked()}


def wait(task_id: str, timeout: float = 10.0) -> dict | None:
    deadline = time.monotonic() + float(timeout)
    while time.monotonic() < deadline:
        task = get(task_id)
        if task is None or task["status"] in ("done", "failed", "cancelled"):
            return task
        time.sleep(0.02)
    return get(task_id)


def cancel_all() -> int:
    return _cancel_running()


def cancel_for_plugin(plugin_id: str, *, owner=None) -> int:
    """未指定 owner 时取消该插件全部任务，重载退役时只取消旧上下文的任务。"""
    return _cancel_running(plugin_id, owner)


def _cancel_running(plugin_id=None, owner=None) -> int:
    with _lock:
        ids = [tid for tid, task in _tasks.items()
               if task["status"] in ("queued", "running")
               and (plugin_id is None or task["plugin"] == plugin_id)
               and (owner is None or task.get("_owner") is owner)]
    count = 0
    for tid in ids:
        try:
            cancel(tid)
            count += 1
        except (KeyError, PermissionError):
            continue
    return count


def clear_plugin(plugin_id: str) -> int:
    with _lock:
        return _remove_done_locked(plugin_id)
