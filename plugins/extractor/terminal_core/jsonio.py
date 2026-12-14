"""原子写、JSON 读写、跨进程文件锁。

- 写入：同目录随机 tmp → flush + fsync → os.replace；失败清理 tmp。
- 锁：Windows 用 msvcrt.locking，POSIX 用 fcntl.flock；进程内再套 RLock。
- 所有 JSON 都由调用方保证带 schema_version。
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .errors import E_LOCK_TIMEOUT, E_WRITE_FAILED, TerminalCoreError

_MISSING = object()


def ensure_dir(path: Path) -> Path:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise TerminalCoreError(E_WRITE_FAILED, f"无法创建目录 {path}：{exc}") from exc
    return path


def atomic_write_bytes(path: Path, data: bytes) -> None:
    ensure_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise TerminalCoreError(E_WRITE_FAILED, f"写入失败 {path.name}：{exc}") from exc
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: Path, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def _last_newline_offset(fh, size: int, limit: int = 1 << 20) -> int:
    """从文件尾往前找最后一个 `\\n` 的字节偏移；找不到返回 -1。"""
    pos = size
    scanned = 0
    while pos > 0 and scanned < limit:
        step = min(4096, pos)
        pos -= step
        fh.seek(pos)
        chunk = fh.read(step)
        idx = chunk.rfind(b"\n")
        if idx >= 0:
            return pos + idx
        scanned += step
    return -1


def repair_trailing_partial(path: Path, *, backup_dir: Path | None = None, label: str = "") -> bool:
    """修复 JSONL 尾部的崩溃残留，返回是否改动过文件。

    追加写如果在 write 中途崩溃，会留下没有换行符的半行；之后任何读取都会
    把整份文件判成损坏。这里只处理**文件末尾**：

    - 最后是换行 → 无事；
    - 最后没有换行但内容本身是完整 JSON（写完没补换行）→ 补一个换行；
    - 否则把最后半行截掉（截断前先备份到 ``backup_dir``，有内容损失可追溯）。
    """
    try:
        size = path.stat().st_size
    except OSError:
        return False
    if size <= 0:
        return False
    try:
        with open(path, "rb+") as fh:
            fh.seek(-1, os.SEEK_END)
            if fh.read(1) == b"\n":
                return False
            offset = _last_newline_offset(fh, size)
            start = offset + 1
            fh.seek(start)
            tail = fh.read(size - start)
            complete = False
            if tail.strip():
                try:
                    json.loads(tail.decode("utf-8"))
                    complete = True
                except (UnicodeDecodeError, ValueError):
                    complete = False
            if complete:
                fh.seek(0, os.SEEK_END)
                fh.write(b"\n")
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
                return True
            if backup_dir is not None:
                try:
                    backup_dir.mkdir(parents=True, exist_ok=True)
                    dest = backup_dir / f"torn-{int(time.time() * 1000)}-{path.name}"
                    shutil.copy2(path, dest)
                except OSError:
                    pass
            fh.truncate(start)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
            return True
    except OSError:
        return False


def append_line(path: Path, line: str, *, backup_dir: Path | None = None) -> None:
    """追加一行并 fsync；调用方必须持有跨进程锁。

    追加前先修复尾部半行（M4）：崩溃留下的残行不会再被下一次追加“粘”成坏行。
    """
    ensure_dir(path.parent)
    repair_trailing_partial(path, backup_dir=backup_dir, label=path.name)
    data = line.encode("utf-8")
    if not data.endswith(b"\n"):
        data += b"\n"
    try:
        with open(path, "ab") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
    except OSError as exc:
        raise TerminalCoreError(E_WRITE_FAILED, f"追加失败 {path.name}：{exc}") from exc


def read_json(path: Path, default: Any = _MISSING) -> Any:
    """读取 JSON。文件不存在且给了 default 时返回 default；解析失败抛 ValueError。"""
    if not path.exists():
        if default is not _MISSING:
            return default
        raise FileNotFoundError(path)
    raw = path.read_text(encoding="utf-8-sig")
    return json.loads(raw)


def read_json_or(path: Path, default: Any) -> Any:
    try:
        return read_json(path, default)
    except (ValueError, OSError):
        return default


def write_probe(directory: Path) -> bool:
    """探测目录是否可写（不留下文件）。"""
    try:
        ensure_dir(directory)
        fd, tmp = tempfile.mkstemp(prefix=".write-probe-", dir=str(directory))
        os.close(fd)
        os.unlink(tmp)
        return True
    except (OSError, TerminalCoreError):
        return False


class FileLock:
    """可重入的跨进程排它锁。

    进程内用 RLock 串行化线程；真正的 OS 锁只在最外层 acquire/release 时拿。
    """

    def __init__(self, path: Path, timeout: float = 15.0):
        self.path = Path(path)
        self.timeout = float(timeout)
        self._rlock = threading.RLock()
        self._depth = 0
        self._fh = None
        # 只读数据根上锁文件建不出来：退化为进程内串行（读路径仍需可用）
        self._degraded = False

    # ---- 内部 ----
    def _open(self):
        ensure_dir(self.path.parent)
        try:
            self._fh = open(self.path, "a+b")
        except OSError as exc:
            raise TerminalCoreError(E_WRITE_FAILED, f"无法打开锁文件 {self.path}：{exc}") from exc
        self._fh.seek(0)

    def _os_lock(self) -> None:
        deadline = time.time() + self.timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError as exc:
                busy = exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or os.name == "nt"
                if not busy or time.time() >= deadline:
                    raise TerminalCoreError(
                        E_LOCK_TIMEOUT,
                        f"数据目录被其它进程占用：{self.path}",
                        data={"timeout": self.timeout},
                    ) from exc
                time.sleep(0.05)

    def _os_unlock(self) -> None:
        if self._fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass

    # ---- 公开 ----
    def acquire(self) -> "FileLock":
        self._rlock.acquire()
        try:
            if self._fh is None and not self._degraded:
                try:
                    self._open()
                except TerminalCoreError as exc:
                    if exc.code != E_WRITE_FAILED:
                        raise
                    self._degraded = True
            if self._fh is not None and self._depth == 0:
                self._os_lock()
            self._depth += 1
            return self
        except Exception:
            if self._fh is not None:
                try:
                    self._fh.close()
                except OSError:
                    pass
                self._fh = None
            self._rlock.release()
            raise

    def release(self) -> None:
        try:
            if self._depth > 0:
                self._depth -= 1
                if self._depth == 0 and self._fh is not None:
                    self._os_unlock()
                    # 不长期占用锁文件：Windows 上句柄不关会导致目录无法删除
                    if self._fh is not None:
                        try:
                            self._fh.close()
                        except OSError:
                            pass
                        self._fh = None
        finally:
            self._rlock.release()

    def close(self) -> None:
        with self._rlock:
            if self._fh is not None:
                try:
                    if self._depth == 0:
                        self._fh.close()
                finally:
                    self._fh = None

    def __enter__(self) -> "FileLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()
