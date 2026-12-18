"""可重入的跨进程文件锁（Windows LK_NBLCK / POSIX flock）+ 原子备份写。

供宿主与插件共用；独立模式插件如需使用请自行 try-import 回退。
"""
from __future__ import annotations

import errno
import os
import threading
import time
from pathlib import Path


class FileLock:
    """可重入的跨进程排它锁；进程内 RLock 串行化，最外层 acquire 才拿系统锁。"""

    def __init__(self, path: str | Path, timeout: float = 15.0, *, required: bool = False):
        self.path = Path(path)
        self.required = required
        self.timeout = float(timeout)
        self._rlock = threading.RLock()
        self._depth = 0
        self._fh = None
        self._degraded = False

    def _open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a+b")
        self._fh.seek(0)

    def _os_lock(self) -> None:
        deadline = time.monotonic() + self.timeout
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
                if not busy or time.monotonic() >= deadline:
                    raise TimeoutError(f"file lock timeout: {self.path}") from exc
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

    def acquire(self) -> "FileLock":
        self._rlock.acquire()
        try:
            if self._fh is None and not self._degraded:
                try:
                    self._open()
                except OSError:
                    if self.required:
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
        if self._depth <= 0:
            raise RuntimeError("lock not held")
        self._depth -= 1
        try:
            if self._depth == 0:
                self._os_unlock()
                if self._fh is not None:
                    try:
                        self._fh.close()
                    except OSError:
                        pass
                    self._fh = None
        finally:
            self._rlock.release()

    def __enter__(self) -> "FileLock":
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()
