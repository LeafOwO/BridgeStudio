"""SQLite 连接、事务与一次性 schema 初始化公共底座。

约束（各插件必须遵守）：
  · `readonly=True` 用 `mode=ro` URI 且绝不执行 `PRAGMA journal_mode=WAL`；
  · 非只读连接统一切到 WAL + `busy_timeout=10000`，`isolation_level=None`；
  · 事务一律走显式 `immediate_tx()`，禁止依赖隐式 `with db:` 回滚；
  · 连接即开即关，不建跨请求长连接池（Windows 临时目录清理安全）。
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

BUSY_TIMEOUT_MS = 10000

_schema_lock = threading.Lock()
# 同一库的首次 WAL 切换不能并发升级读锁。固定分组避免长期持有每个路径。
_journal_locks = tuple(threading.Lock() for _ in range(64))
_schema_done: set[tuple[str, int, int, str]] = set()


def _identity(path: Path) -> tuple[str, int, int]:
    target = Path(path).absolute()
    try:
        info = os.stat(target)
    except OSError:
        return os.path.normcase(str(target)), 0, 0
    return (os.path.normcase(str(target)), int(getattr(info, "st_dev", 0) or 0),
            int(getattr(info, "st_ino", 0) or 0))


def _ensure_wal(db: sqlite3.Connection) -> None:
    # Another process may be changing the journal mode of a new database.
    deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000
    for delay in (0.01, 0.02, 0.05, 0.1, 0.2, None):
        try:
            if db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                db.execute("PRAGMA journal_mode=WAL").fetchone()
            return
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", 0) & 255
            if code not in (5, 6) and str(exc) not in ("database is locked", "database is busy"):
                raise
            if delay is None or time.monotonic() + delay > deadline:
                raise
            time.sleep(delay)


def connect(path: str | Path, *, readonly: bool = False, timeout: float = 10.0,
            create_parent: bool = True) -> sqlite3.Connection:
    """打开一个配置好 WAL / busy_timeout / 显式事务的独立连接。

    只读连接只设置 `query_only` 与 `busy_timeout`，不碰 journal_mode；
    调用方负责 `close()`（建议 `closing(connect(...))`）。
    """
    target = Path(path)
    if readonly:
        if not target.exists():
            raise sqlite3.OperationalError(f"database not found: {target}")
        db = sqlite3.connect(target.absolute().as_uri() + "?mode=ro", uri=True,
                             timeout=float(timeout), isolation_level=None)
        try:
            db.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
            db.execute("PRAGMA query_only=ON")
        except BaseException:
            db.close()
            raise
        return db
    if create_parent:
        target.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(target), timeout=float(timeout), isolation_level=None)
    try:
        db.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        with _journal_locks[hash(target.absolute()) % len(_journal_locks)]:
            _ensure_wal(db)
    except BaseException:
        db.close()
        raise
    return db


@contextmanager
def immediate_tx(db: sqlite3.Connection):
    """显式 `BEGIN IMMEDIATE` 事务：成功 commit，异常 rollback。"""
    if db.in_transaction:
        # 已在外部事务里：参与外层事务，由外层负责提交/回滚。
        yield db
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise
    else:
        if db.in_transaction:
            db.commit()


@contextmanager
def read_tx(db: sqlite3.Connection):
    """只读一致性快照（`BEGIN`）；不支持嵌套。"""
    if db.in_transaction:
        yield db
        return
    db.execute("BEGIN")
    try:
        yield db
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise
    else:
        if db.in_transaction:
            db.commit()


def ensure_schema(db: sqlite3.Connection, path: str | Path, key: str, builder) -> bool:
    """进程内按 `(path, dev, ino, key)` 只执行一次 DDL 初始化。

    `builder(db)` 必须是纯 DDL（CREATE / ALTER / PRAGMA），在 autocommit 下执行，
    不包事务；返回 True 表示本次真正执行了初始化。
    """
    ident = (*_identity(Path(path)), str(key))
    with _schema_lock:
        if ident[1] and ident[2] and ident in _schema_done:
            return False
        builder(db)
        # inode 为 0（部分虚拟/网络文件系统）时不做缓存，保证每次都能自愈。
        if ident[1] and ident[2]:
            _schema_done.add(ident)
    return True


def forget_schema(path: str | Path | None = None, key: str | None = None) -> None:
    """测试/重建数据库后清掉进程内 schema 缓存。"""
    with _schema_lock:
        if path is None:
            _schema_done.clear()
            return
        base = _identity(Path(path))
        _schema_done.difference_update({
            item for item in _schema_done
            if item[0] == base[0] and (key is None or item[3] == str(key))
        })
