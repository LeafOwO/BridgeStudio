"""开发者日志：JSONL 追加写，2MB 轮转、保留 3 份。

只记录时间/级别/来源/消息/状态码/耗时，**不记请求体**，避免日志爆掉。
`dev_mode` 关闭时 `write()` 直接返回，零 IO。
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from .. import config

MAX_BYTES = 2 * 1024 * 1024
KEEP = 3
_LOCK = threading.Lock()


def _dir() -> Path:
    return config.state_dir("logs")


def _file() -> Path:
    return _dir() / "app.log"


def enabled() -> bool:
    return bool(config.load().get("dev_mode"))


def set_enabled(on: bool) -> dict:
    saved = config.update(lambda cfg: cfg.__setitem__("dev_mode", bool(on)))
    write("info", "dev", f"dev_mode set to {bool(on)}")
    return {"dev_mode": bool(on), "config": str(saved)}


def _rotate() -> None:
    f = _file()
    if not f.exists() or f.stat().st_size < MAX_BYTES:
        return
    for i in range(KEEP - 1, 0, -1):
        old = f.with_suffix(f".log.{i}")
        new = f.with_suffix(f".log.{i + 1}")
        if old.exists():
            if i + 1 >= KEEP:
                old.unlink(missing_ok=True)
            else:
                os.replace(old, new)
    os.replace(f, f.with_suffix(".log.1"))


def write(level: str, source: str, message: str, **extra) -> None:
    """写一条日志；dev_mode 关闭时什么都不做。"""
    if not enabled():
        return
    try:
        rec = {
            "t": round(time.time(), 3),
            "ts": time.strftime("%H:%M:%S", time.localtime()),
            "level": level,
            "src": source,
            "msg": str(message)[:2000],
        }
        if extra:
            rec["ctx"] = {k: (str(v)[:500] if not isinstance(v, (int, float, bool, type(None))) else v)
                          for k, v in extra.items()}
        with _LOCK:
            _rotate()
            with _file().open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def tail(n: int = 100, level: str | None = None) -> list[dict]:
    f = _file()
    if not f.exists():
        return []
    try:
        lines = f.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-max(1, min(n, 2000)):]:
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if level and rec.get("level") != level:
            continue
        out.append(rec)
    return out


def clear() -> dict:
    removed = 0
    with _LOCK:
        for p in _dir().glob("app.log*"):
            try:
                removed += p.stat().st_size
                p.unlink()
            except OSError:
                pass
    return {"cleared_bytes": removed}


def stats() -> dict:
    files = []
    total = 0
    for p in sorted(_dir().glob("app.log*")):
        try:
            size = p.stat().st_size
        except OSError:
            continue
        total += size
        files.append({"name": p.name, "bytes": size})
    return {
        "enabled": enabled(),
        "dir": str(_dir()),
        "files": files,
        "total_bytes": total,
        "max_bytes": MAX_BYTES,
        "keep": KEEP,
    }


# ---------------- CLI ----------------

def register(sub, root):
    p = sub.add_parser("dev", help="开发者模式与后台日志")
    sp = p.add_subparsers(dest="dev_action", required=True)

    a = sp.add_parser("status", help="看开发者模式和日志占用")
    a.set_defaults(handler=run_status)

    b = sp.add_parser("on", help="打开开发者模式（开始写日志）")
    b.set_defaults(handler=run_on)

    c = sp.add_parser("off", help="关闭开发者模式")
    c.set_defaults(handler=run_off)

    d = sp.add_parser("logs", help="看最近的日志")
    d.add_argument("--tail", type=int, default=50)
    d.add_argument("--level", choices=["debug", "info", "warn", "error"])
    d.set_defaults(handler=run_logs)

    e = sp.add_parser("clear", help="清空日志")
    e.set_defaults(handler=run_clear)


def _emit(data, human, args):
    from ..output import emit_ok

    emit_ok(data, human=human, as_json=not args.human)


def run_status(args) -> int:
    d = stats()
    human = (
        f"开发者模式: {'开' if d['enabled'] else '关'}\n"
        f"日志目录  : {d['dir']}\n"
        f"占用      : {d['total_bytes'] / 1024:.1f} KB（上限 {d['max_bytes'] // 1024} KB × {d['keep']} 份）"
    )
    _emit(d, human, args)
    return 0


def run_on(args) -> int:
    d = set_enabled(True)
    _emit(d, "已开启开发者模式", args)
    return 0


def run_off(args) -> int:
    d = set_enabled(False)
    _emit(d, "已关闭开发者模式", args)
    return 0


def run_logs(args) -> int:
    items = tail(args.tail, args.level)
    human = "\n".join(
        f"{i.get('ts', '')} {i.get('level', ''):<5} [{i.get('src', '')}] {i.get('msg', '')[:160]}"
        for i in items
    ) or "（没有日志；先 dev on 打开）"
    _emit({"count": len(items), "items": items}, human, args)
    return 0


def run_clear(args) -> int:
    d = clear()
    _emit(d, f"已清空日志（{d['cleared_bytes'] / 1024:.1f} KB）", args)
    return 0
