"""插件日志环形缓冲与诊断（K-10）。

每个插件最多保留最近 300 条，只在内存里；API 只对本机管理员开放。
写入前裁掉过长文本与常见凭据形态，避免令牌/密码混进日志。
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque

MAX_ITEMS = 300
MAX_MESSAGE = 1000
MAX_DETAIL = 3000
LEVELS = ("debug", "info", "warning", "error")

_lock = threading.RLock()
_rings: dict[str, deque] = {}

_PATTERNS = (
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1<已隐藏>"),
    (re.compile(r"(?i)((?:access_?token|api_?key|token|password|secret)\s*[=:]\s*)[^\s&\"']+"), r"\1<已隐藏>"),
    (re.compile(r"(?i)(https?://)[^/\s@]+:[^/\s@]+@"), r"\1<已隐藏>@"),
)


def _redact(text: str, limit: int) -> str:
    value = str(text or "")[:limit * 2]
    for pattern, repl in _PATTERNS:
        value = pattern.sub(repl, value)
    value = value.replace("\x00", "")
    return value[:limit]


def log(plugin_id: str, level: str, message: str, *, category: str = "runtime", detail: str = "") -> dict:
    pid = str(plugin_id or "host")[:64]
    lvl = str(level or "info").lower()
    if lvl not in LEVELS:
        lvl = "info"
    entry = {
        "ts": time.time(),
        "level": lvl,
        "category": str(category or "runtime")[:32],
        "plugin": pid,
        "message": _redact(message, MAX_MESSAGE),
        "detail": _redact(detail, MAX_DETAIL),
    }
    with _lock:
        ring = _rings.get(pid)
        if ring is None:
            ring = deque(maxlen=MAX_ITEMS)
            _rings[pid] = ring
        ring.append(entry)
    return dict(entry)


def tail(*, plugin: str | None = None, level: str | None = None, category: str | None = None,
         limit: int = 100) -> list[dict]:
    try:
        lim = max(1, min(int(limit), MAX_ITEMS))
    except (TypeError, ValueError):
        lim = 100
    want_level = str(level or "").lower() or None
    want_category = str(category or "") or None
    with _lock:
        if plugin:
            rings = [_rings.get(str(plugin)) or deque()]
        else:
            rings = list(_rings.values())
        rows = [dict(item) for ring in rings for item in ring]
    if want_level:
        rows = [r for r in rows if r["level"] == want_level]
    if want_category:
        rows = [r for r in rows if r["category"] == want_category]
    rows.sort(key=lambda r: r["ts"], reverse=True)
    return rows[:lim]


def clear(plugin: str | None = None) -> dict:
    with _lock:
        if plugin:
            ring = _rings.get(str(plugin))
            n = len(ring) if ring else 0
            if ring:
                ring.clear()
            return {"cleared": n, "plugin": str(plugin)}
        n = sum(len(r) for r in _rings.values())
        _rings.clear()
        return {"cleared": n}


def stats() -> dict:
    with _lock:
        return {pid: len(ring) for pid, ring in _rings.items()}


def reset() -> None:
    """测试隔离用。"""
    with _lock:
        _rings.clear()
