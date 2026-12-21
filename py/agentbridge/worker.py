"""API 2 进程插件：一个插件一组常驻子进程，每个子进程同时只处理一条 JSON 请求。"""
from __future__ import annotations

import atexit
from functools import partial
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

from . import config, plugins
from .output import CliError

MAX_FRAME = 1024 * 1024

_pending_workers_lock = threading.Lock()
_pending_workers: list["Worker"] = []


def track_pending(worker: "Worker") -> None:
    """记住关闭失败的 Worker，供后续管理操作重试回收子进程。"""
    with _pending_workers_lock:
        if worker not in _pending_workers:
            _pending_workers.append(worker)


def _untrack_pending(worker: "Worker") -> None:
    with _pending_workers_lock:
        if worker in _pending_workers:
            _pending_workers.remove(worker)


def retry_pending() -> int:
    """重试关闭 pending Worker；返回仍残留的 Worker 数。"""
    with _pending_workers_lock:
        candidates = list(_pending_workers)
    remaining = 0
    for worker in candidates:
        try:
            worker.close()
        except BaseException as exc:
            print(f"[worker] 重试关闭失败：{type(exc).__name__}", file=sys.stderr)
        with worker.lock:
            still = bool(worker._children)
        if still:
            remaining += 1
        else:
            _untrack_pending(worker)
    return remaining


def encode(value) -> bytes:
    frame = (json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n').encode()
    if len(frame) > MAX_FRAME:
        raise ValueError('worker JSON 超过 1 MiB')
    return frame


class _Child:
    """管道只由 I/O 线程持有。超时覆盖写和读，不依赖子进程配合退出。"""

    def __init__(self):
        self.requests = queue.SimpleQueue()
        self.replies = queue.SimpleQueue()
        self.proc = subprocess.Popen(
            [sys.executable, '-I', '-B', '-X', 'utf8', str(Path(__file__).resolve().with_name('worker_child.py'))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=dict(os.environ, AGENT_BRIDGE_HOME=str(config.data_root()), AGENT_BRIDGE_ROOT=str(config.ROOT)),
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        self.thread = threading.Thread(target=self._pump, daemon=True)
        try:
            self.thread.start()
        except BaseException:
            self.proc.kill()
            self.proc.wait()
            raise

    def _pump(self):
        try:
            with self.proc.stdin as writer, self.proc.stdout as reader:
                for frame in iter(self.requests.get, None):
                    writer.write(frame)
                    writer.flush()
                    line = reader.readline(MAX_FRAME + 1)
                    if not line or len(line) > MAX_FRAME or not line.endswith(b'\n'):
                        break
                    self.replies.put(line)
        except OSError:
            pass
        finally:
            self.replies.put(None)

    def exchange(self, frame, timeout, *, starting=False):
        self.requests.put(frame)
        try:
            line = self.replies.get(timeout=timeout)
        except queue.Empty:
            phase = '初始化' if starting else '调用'
            raise CliError('worker_timeout', f'插件进程{phase}超时（{timeout}s）') from None
        if line is None:
            raise CliError('worker_crashed', '插件进程退出或通道中断')
        try:
            reply = json.loads(line)
        except (ValueError, RecursionError):
            reply = None
        if not isinstance(reply, dict) or not reply.keys() & {'result', 'error', 'failure'}:
            raise CliError('worker_protocol', '插件进程返回了无效的 JSON 响应')
        if 'failure' in reply:
            raise CliError('worker_init' if starting else 'worker_failed', reply['failure'])
        return reply

    def close(self):
        """幂等关闭；失败后再次调用会继续 kill/wait/join。"""
        try:
            self.requests.put(None)
        except Exception:
            pass
        proc = self.proc
        last_error: Exception | None = None
        for attempt in range(3):
            if proc.poll() is not None:
                break
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=2)
                break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                time.sleep(0.05 * (attempt + 1))
        if proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=1)
            except Exception as exc:  # noqa: BLE001
                last_error = exc
        if proc.poll() is None:
            raise last_error or RuntimeError('插件进程未能退出')
        try:
            self.thread.join(timeout=1)
        except Exception:
            pass
        if self.thread.is_alive():
            raise RuntimeError('插件进程读线程未退出')


class Worker:
    def __init__(self, ctx, entry):
        opts = ctx.manifest.get('worker', {})
        if not isinstance(opts, dict) or opts.keys() - {'startup_timeout', 'timeout', 'max_concurrency', 'max_failures'}:
            raise ValueError('worker 配置无效或含未知字段')

        def option(key, default, low, high):
            value = opts.get(key, default)
            types = (int,) if type(default) is int else (int, float)
            if type(value) not in types or not low <= value <= high:
                raise ValueError(f'worker.{key} 需要 {low}..{high} 范围内的数值')
            return value

        self.startup = option('startup_timeout', 5.0, 0.05, 60)
        self.timeout = option('timeout', 30.0, 0.05, 3600)
        self.limit = option('max_concurrency', 1, 1, 16)
        self.threshold = option('max_failures', 3, 1, 100)
        self.init = encode(dict(root=str(ctx.root.resolve()), entry=str(entry.resolve()), manifest=ctx.manifest,
                                config=str(Path(config.load()['_config_path']).resolve())))
        self.lock = threading.Lock()
        self.idle = []
        self._children = set()  # 包含正在握手、处理请求和空闲的所有进程
        self._closing = {}  # child -> (threading.Event, {"error": BaseException|None})
        self._starting = 0
        self.active = self.failures = 0
        self.closed = False
        self.schema = None
        atexit.register(self.close)
        try:
            child = self._start()
        except BaseException:
            with self.lock:
                children = list(self._children)
            if children:
                try:
                    self._dispose(children)
                except BaseException:
                    pass
            with self.lock:
                still = bool(self._children)
                if not still:
                    self.idle.clear()
            if still:
                track_pending(self)
            else:
                try:
                    atexit.unregister(self.close)
                except Exception:
                    pass
            raise
        with self.lock:
            closed = self.closed
            if not closed:
                self.idle.append(child)
        if closed:
            self._dispose([child])

    def _maybe_unregister_atexit(self):
        unregister = False
        with self.lock:
            if self.closed and not self._children and self.active == 0 and self._starting == 0:
                self.idle.clear()
                unregister = True
        if unregister:
            _untrack_pending(self)
            try:
                atexit.unregister(self.close)
            except Exception:
                pass

    def _start(self):
        with self.lock:
            if self.closed or self.failures >= self.threshold:
                reason = '插件已卸载' if self.closed else '插件进程已停用，请重启插件'
                raise CliError('worker_disabled', reason)
            self._starting += 1
        try:
            try:
                child = _Child()
            except (OSError, RuntimeError) as exc:
                raise CliError('worker_start', '插件进程启动失败') from exc
            try:
                with self.lock:
                    self._children.add(child)
                    closed = self.closed
                try:
                    if closed:
                        raise CliError('worker_disabled', '插件已卸载')
                    schema = child.exchange(self.init, self.startup, starting=True)['result']
                    if self.schema is not None and self.schema != schema:
                        raise CliError('worker_changed', '插件注册信息已变化，请重新发现插件')
                    self.schema = schema
                    return child
                except BaseException:
                    self._dispose([child])
                    with self.lock:
                        if self._children:
                            track = True
                        else:
                            track = False
                    if track:
                        track_pending(self)
                    raise
            except BaseException:
                raise
        finally:
            with self.lock:
                self._starting -= 1
            self._maybe_unregister_atexit()

    def _dispose(self, children):
        """并发安全的子进程回收；成功才移出 _children，失败保留可重试。"""
        first_error: Exception | None = None
        first_base: BaseException | None = None
        for child in list(children):
            owner = False
            with self.lock:
                if child not in self._children:
                    continue
                entry = self._closing.get(child)
                if entry is None:
                    event = threading.Event()
                    box: dict = {'error': None}
                    self._closing[child] = (event, box)
                    owner = True
                else:
                    event, box = entry
            if not owner:
                if not event.wait(timeout=15):
                    err: BaseException | None = RuntimeError('worker close 等待超时')
                else:
                    err = box.get('error')
                if isinstance(err, BaseException) and not isinstance(err, Exception):
                    err = RuntimeError(f'worker close interrupted: {type(err).__name__}')
                if isinstance(err, Exception) and first_error is None:
                    first_error = err
                continue
            err = None
            base_exc = None
            try:
                child.close()
            except BaseException as exc:  # noqa: BLE001
                err = exc
                if not isinstance(exc, Exception):
                    base_exc = exc
            finally:
                with self.lock:
                    self._closing.pop(child, None)
                    if err is None:
                        self._children.discard(child)
                        self.idle = [c for c in self.idle if c is not child]
                    box['error'] = err
                event.set()
                self._maybe_unregister_atexit()
            if isinstance(err, Exception) and first_error is None:
                first_error = err
            if base_exc is not None and first_base is None:
                first_base = base_exc
        if first_base is not None:
            raise first_base
        return first_error

    def status(self):
        with self.lock:
            return dict(active=self.active, max_concurrency=self.limit, failures=self.failures,
                        disabled=self.closed or self.failures >= self.threshold)

    def call(self, target, payload, body=None):
        try:
            frame = encode(dict(target=target, payload=payload, body=body,
                                role=plugins.current_role(), remote=plugins.current_remote()))
        except (TypeError, ValueError, RecursionError, OverflowError):
            raise CliError('bad_param', '插件请求必须是 1 MiB 以内的 JSON') from None
        with self.lock:
            if self.closed or self.failures >= self.threshold:
                raise CliError('worker_disabled', '插件进程已停用，请重启插件')
            if self.active >= self.limit:
                raise CliError('worker_busy', '插件并发已满，请稍后重试')
            self.active += 1
            child = self.idle.pop() if self.idle else None

        # 不持锁启动或等待；每个槽独占管道，崩溃/超时不重放有副作用的调用。
        healthy = False
        try:
            if child is None:
                child = self._start()
            reply = child.exchange(frame, self.timeout)
            healthy = True
            if 'error' in reply:
                err = reply.get('error')
                if (isinstance(err, dict) and isinstance(err.get('code'), str)
                        and isinstance(err.get('message'), str)
                        and (err.get('hint') is None or isinstance(err.get('hint'), str))):
                    raise CliError(err['code'], err['message'], err.get('hint') or '')
                raise CliError('worker_protocol', '插件进程返回了无效错误')
            return reply['result']
        finally:
            with self.lock:
                self.active -= 1
                if self.failures < self.threshold:
                    self.failures = 0 if healthy else self.failures + 1
                dispose = []
                if child is not None:
                    (self.idle if healthy else dispose).append(child)
                if self.closed or self.failures >= self.threshold:
                    dispose.extend(self.idle)
                    self.idle.clear()
            close_error = self._dispose(dispose)
            if close_error is not None:
                print(f'[worker] 回收子进程失败：{type(close_error).__name__}', file=sys.stderr)
                with self.lock:
                    still = bool(self._children)
                if still:
                    track_pending(self)
            self._maybe_unregister_atexit()

    def restart(self):
        with self.lock:
            if self.active or self.closed:
                raise CliError('worker_busy', '插件正忙或已卸载')
            old_failures = self.failures
            old, self.idle = self.idle, []
        err = self._dispose(old)
        if err is not None:
            with self.lock:
                self.failures = old_failures
                still = bool(self._children)
            if still:
                track_pending(self)
            raise CliError('worker_close_failed', '插件进程关闭失败')
        with self.lock:
            self.failures = 0
        self._maybe_unregister_atexit()

    def close(self):
        with self.lock:
            self.closed = True
            old = list(self._children)
        err = self._dispose(old)
        if err is not None:
            with self.lock:
                still = bool(self._children)
            if still:
                track_pending(self)
        self._maybe_unregister_atexit()
        if err is not None:
            raise err


def attach(ctx, entry):
    worker = Worker(ctx, entry)
    ctx._worker = worker
    try:
        for cap in worker.schema['capabilities']:
            ctx.register_capability(handler=partial(worker.call, cap['name']), **cap)
        for method, path in worker.schema['routes']:
            ctx.register_route(method, path, partial(worker.call, [method, path]))
    except BaseException:
        try:
            worker.close()
        except BaseException as exc:  # noqa: BLE001
            print(f'[plugin:{ctx.plugin_id}] 关闭失败进程出错：{type(exc).__name__}', file=sys.stderr)
        with worker.lock:
            still = bool(worker._children)
        if still:
            track_pending(worker)
        raise
