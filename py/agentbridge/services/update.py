"""GitHub 发行版本检查：启动尝试一次，手动检查单飞合并。

不抛错、不弹窗、不落盘；网络不可达时状态为 unreachable，由设置页在
「最新版本」处显示「无法链接至 GitHub」。所有状态读写都在同一把
Condition 锁内，任意时刻最多只有一个检查线程在发请求。
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.request

from .. import __version__

PROJECT_URL = "https://github.com/LeafOwO/BridgeStudio"
LATEST_RELEASE_API = "https://api.github.com/repos/LeafOwO/BridgeStudio/releases/latest"
LATEST_RELEASE_URL = PROJECT_URL + "/releases/latest"
UNREACHABLE_TEXT = "无法链接至 GitHub"
REQUEST_TIMEOUT = 4.0
WAIT_TIMEOUT = 5.5
MAX_RESPONSE_BYTES = 256 * 1024

_VERSION_RE = re.compile(r"[vV]?([0-9]+(?:\.[0-9]+){0,3})(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?")

_lock = threading.Condition()
_state = {
    "status": "idle",
    "latest_version": None,
    "release_url": LATEST_RELEASE_URL,
    "checked_at": None,
}
_thread: threading.Thread | None = None


def parse_version(value) -> tuple[tuple[int, ...], str] | None:
    """解析 vX.Y.Z / X.Y.Z[-pre]；不合法返回 None。"""
    if not isinstance(value, str) or len(value) > 128:
        return None
    match = _VERSION_RE.fullmatch(value.strip())
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split(".")), match.group(2) or ""


def is_newer(latest, current) -> bool:
    """latest 是否严格新于 current；无法解析时按否处理。"""
    left = parse_version(latest)
    right = parse_version(current)
    if left is None or right is None:
        return False
    lnum, lpre = left
    rnum, rpre = right
    width = max(len(lnum), len(rnum))
    lpad = lnum + (0,) * (width - len(lnum))
    rpad = rnum + (0,) * (width - len(rnum))
    if lpad != rpad:
        return lpad > rpad
    if lpre == rpre:
        return False
    if not lpre:
        return True
    if not rpre:
        return False
    def identifiers(pre):
        return tuple((0, int(part)) if part.isdigit() else (1, part) for part in pre.split("."))

    return identifiers(lpre) > identifiers(rpre)


def _fetch_latest_release() -> tuple[str, str]:
    req = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"BridgeStudio/{__version__}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as response:
        if getattr(response, "status", 200) != 200:
            raise ValueError("unexpected status")
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("response too large")
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("invalid payload")
    tag = payload.get("tag_name")
    if parse_version(tag) is None:
        raise ValueError("invalid tag")
    latest = tag.strip().lstrip("vV")
    url = payload.get("html_url")
    if not isinstance(url, str) or not url.startswith(PROJECT_URL + "/"):
        url = LATEST_RELEASE_URL
    return latest, url


def _snapshot_locked() -> dict:
    state = _state["status"]
    latest = _state["latest_version"] if state == "ok" else None
    current = __version__
    return {
        "current_version": current,
        "latest_version": latest,
        "status": state,
        "checking": state == "checking",
        "reachable": True if state == "ok" else (False if state == "unreachable" else None),
        "has_update": bool(state == "ok" and latest and is_newer(latest, current)),
        "project_url": PROJECT_URL,
        "release_url": _state["release_url"] if state == "ok" else LATEST_RELEASE_URL,
        "checked_at": _state["checked_at"],
        "message": UNREACHABLE_TEXT if state == "unreachable" else "",
    }


def status() -> dict:
    """返回当前状态快照（不触发网络）。"""
    with _lock:
        return _snapshot_locked()


def _run_check() -> None:
    global _thread
    latest = None
    url = LATEST_RELEASE_URL
    ok = False
    try:
        latest, url = _fetch_latest_release()
        ok = True
    except BaseException:  # noqa: BLE001 - 失败只落状态，绝不抛出
        ok = False
    with _lock:
        _state["checked_at"] = time.time()
        if ok:
            _state["status"] = "ok"
            _state["latest_version"] = latest
            _state["release_url"] = url
        else:
            _state["status"] = "unreachable"
            _state["latest_version"] = None
            _state["release_url"] = LATEST_RELEASE_URL
        _thread = None
        _lock.notify_all()


def _start_locked() -> None:
    global _thread
    _state["status"] = "checking"
    _state["latest_version"] = None
    _state["release_url"] = LATEST_RELEASE_URL
    thread = threading.Thread(target=_run_check, name="bridge-update-check", daemon=True)
    _thread = thread
    try:
        thread.start()
    except Exception:  # noqa: BLE001 - 线程创建失败也保持可读状态
        _thread = None
        _state["status"] = "unreachable"
        _state["checked_at"] = time.time()
        _lock.notify_all()


def start_check(wait: float = 0.0) -> dict:
    """开始一轮检查；已有检查在进行则直接加入等待，不并发发请求。

    wait<=0 立即返回当前快照；wait>0 最多等待指定秒数直到本轮检查结束。
    """
    with _lock:
        if not (_thread is not None and _thread.is_alive()):
            _start_locked()
        if wait and wait > 0:
            deadline = time.monotonic() + float(wait)
            while _state["status"] == "checking":
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                _lock.wait(remaining)
        return _snapshot_locked()


def check_now(timeout: float = WAIT_TIMEOUT) -> dict:
    """手动检查：触发（或加入）一轮检查并等待有限时间，返回状态快照。"""
    return start_check(wait=timeout)


def check_async() -> dict:
    """异步触发检查并立即返回当前快照。"""
    return start_check(wait=0.0)
