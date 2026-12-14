"""采样进度：后台连 ComfyUI 的 `/ws`，把每个 prompt 的步数记下来。

浏览器端不方便直接连 ComfyUI 的 WS（还要过认证），所以让服务端连一次，
面板轮询 `/api/progress?id=<prompt_id>` 就能显示 "12/30 步"。

只依赖标准库：`ws.py` 是自带的最小 WebSocket 客户端。
"""

from __future__ import annotations

import threading
import time

from .. import config
from ..ws import WSError, connect

_lock = threading.Lock()
_state: dict[str, dict] = {}
_thread: threading.Thread | None = None
_stop = threading.Event()
_last_error = ""
_IDLE_SECONDS = 60.0
_last_request = 0.0

# 容量上限（2026-11 性能修复）：WS 长时间运行会持续收到新的 prompt_id，
# 以前只靠 `snapshot()` 里顺手清 10 分钟旧记录——没人查的 prompt 永远不清理，
# 20,000 个事件后 `_state` 会无界增长。现在 _set/status 都会轻量清理，
# 后台循环每 60s 再兜底一次；超过硬上限按 updated 淘汰最旧的。
STATE_TTL = 600.0          # 10 分钟没更新就丢
STATE_LIMIT = 5000         # 硬上限
STATE_PRUNE_SLACK = 256    # 超过上限 256 条才排序淘汰，避免每条事件都 O(n log n)
CLEANUP_INTERVAL = 60.0
_last_cleanup = 0.0


def _cleanup_locked(now: float | None = None) -> None:
    """调用方必须已持有 `_lock`。"""
    global _last_cleanup
    now = time.time() if now is None else now
    if now - _last_cleanup >= CLEANUP_INTERVAL:
        for key in [k for k, v in _state.items() if now - v.get("updated", 0) > STATE_TTL]:
            _state.pop(key, None)
        _last_cleanup = now
    overflow = len(_state) - STATE_LIMIT
    if overflow > 0:
        oldest = sorted(_state.items(), key=lambda kv: kv[1].get("updated", 0))[:overflow]
        for key, _item in oldest:
            _state.pop(key, None)


def _set(pid: str, **fields) -> None:
    with _lock:
        item = _state.setdefault(pid, {"value": 0, "max": 0, "node": None, "state": "queued", "updated": time.time()})
        item.update(fields)
        item["updated"] = time.time()
        if len(_state) > STATE_LIMIT + STATE_PRUNE_SLACK:
            _cleanup_locked()



def _handle(msg: dict) -> None:
    if not isinstance(msg, dict):
        return
    mtype = str(msg.get("type") or "")
    data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
    pid = str(data.get("prompt_id") or msg.get("prompt_id") or "")

    if mtype == "progress" and pid:
        _set(
            pid,
            value=int(data.get("value") or 0),
            max=int(data.get("max") or 0),
            node=data.get("node"),
            state="running",
        )
        return

    if mtype == "progress_state" and pid:
        nodes = data.get("nodes") or {}
        if isinstance(nodes, dict) and nodes:
            total = 0
            done = 0
            running_node = None
            for nid, info in nodes.items():
                if not isinstance(info, dict):
                    continue
                mx = int(info.get("max") or 0)
                val = int(info.get("value") or 0)
                total += mx
                done += min(val, mx) if mx else val
                if info.get("state") == "running":
                    running_node = nid
            if total:
                _set(pid, value=done, max=total, node=running_node, state="running")
        return

    if mtype == "execution_start" and pid:
        _set(pid, state="running")
    elif mtype == "execution_success" and pid:
        with _lock:
            item = _state.setdefault(pid, {"value": 0, "max": 0, "node": None, "updated": time.time()})
            item["state"] = "done"
            item["value"] = item.get("max") or item.get("value") or 0
            item["updated"] = time.time()
            if len(_state) > STATE_LIMIT + STATE_PRUNE_SLACK:
                _cleanup_locked()
    elif mtype == "execution_error" and pid:
        _set(pid, state="error")
    elif mtype == "execution_interrupted" and pid:
        _set(pid, state="interrupted")


def _needed() -> bool:
    # 与 start 共用锁，在决定退役时同时放开线程槽，避免丢掉临界时刻的新请求。
    global _thread
    with _lock:
        if _thread is not threading.current_thread():
            return False
        if _stop.is_set() or time.monotonic() - _last_request >= _IDLE_SECONDS:
            _thread = None
            return False
        return True


def _loop(url: str) -> None:
    global _last_error
    backoff = 2.0
    while _needed():
        client = None
        try:
            client = connect(url, timeout=5.0)
            backoff = 2.0
            _last_error = ""
            while _needed():
                msg = client.recv_json(timeout=1.0)
                if msg is None:
                    if client.sock is None:  # 对端关闭
                        break
                    # 空闲也每秒醒一次：顺手做 TTL / 上限清理，不依赖有人调用 status()
                    with _lock:
                        _cleanup_locked()
                    continue
                _handle(msg)
                with _lock:
                    _cleanup_locked()
        except (WSError, OSError) as exc:
            _last_error = f"{type(exc).__name__}: {exc}"
        except Exception as exc:  # noqa: BLE001
            _last_error = f"{type(exc).__name__}: {exc}"
        finally:
            if client is not None:
                client.close()
        if not _needed():
            break
        _stop.wait(min(backoff, max(0.05, _IDLE_SECONDS - (time.monotonic() - _last_request))))
        backoff = min(30.0, backoff * 2)


def start() -> bool:
    """启动后台监听（幂等）。返回是否已在运行。"""
    global _thread, _last_request
    with _lock:
        if not config.get("progress_enabled", True):
            return False
        _last_request = time.monotonic()
        if _thread is not None and _thread.is_alive() and not _stop.is_set():
            return True
        base = str(config.get("comfy_url") or "http://127.0.0.1:8188").rstrip("/")
        ws_url = base.replace("http://", "ws://").replace("https://", "wss://") + f"/ws?clientId=agent-bridge-{int(time.time())}"
        _stop.clear()
        _thread = threading.Thread(target=_loop, args=(ws_url,), name="ab-progress", daemon=True)
        _thread.start()
        return True


def stop() -> None:
    global _thread
    with _lock:
        _thread = None
        _stop.set()


def snapshot(pid: str) -> dict:
    """取某个 prompt 的进度；顺手清理 10 分钟没更新的记录并压回硬上限。"""
    global _last_request
    now = time.time()
    with _lock:
        _last_request = time.monotonic()
        _cleanup_locked(now)
        item = _state.get(str(pid))
        if not item:
            return {"value": 0, "max": 0, "percent": 0, "state": "unknown", "node": None}
        value, maximum = int(item.get("value") or 0), int(item.get("max") or 0)
        return {
            "value": value,
            "max": maximum,
            "percent": round(value * 100 / maximum, 1) if maximum else 0,
            "state": item.get("state") or "unknown",
            "node": item.get("node"),
        }


def status() -> dict:
    with _lock:
        _cleanup_locked()
        alive = bool(_thread and _thread.is_alive())
        return {"running": alive, "tracked": len(_state), "last_error": _last_error}
