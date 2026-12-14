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

from . import config, plugins
from .output import CliError

MAX_FRAME = 1024 * 1024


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
        self.requests.put(None)
        self.proc.kill()
        self.proc.wait(timeout=2)
        self.thread.join(timeout=1)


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
        self.active = self.failures = 0
        self.closed = False
        self.schema = None
        child = self._start()
        self.idle.append(child)
        atexit.register(self.close)

    def _start(self):
        try:
            child = _Child()
        except (OSError, RuntimeError) as exc:
            raise CliError('worker_start', '插件进程启动失败') from exc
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
            raise

    def _dispose(self, children):
        # 刷新/退出和请求线程可能同时回收同一子进程，只由先取到的一方负责。
        for child in children:
            with self.lock:
                if child not in self._children:
                    continue
                self._children.remove(child)
            child.close()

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
                raise CliError(**reply['error'])  # 业务错误不是进程故障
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
            self._dispose(dispose)

    def restart(self):
        with self.lock:
            if self.active or self.closed:
                raise CliError('worker_busy', '插件正忙或已卸载')
            old, self.idle = self.idle, []
            self.failures = 0
        self._dispose(old)

    def close(self):
        atexit.unregister(self.close)
        with self.lock:
            self.closed = True
            self.idle.clear()
            old = list(self._children)
        self._dispose(old)


def attach(ctx, entry):
    worker = Worker(ctx, entry)
    try:
        for cap in worker.schema['capabilities']:
            ctx.register_capability(handler=partial(worker.call, cap['name']), **cap)
        for method, path in worker.schema['routes']:
            ctx.register_route(method, path, partial(worker.call, [method, path]))
        ctx._worker = worker
    except BaseException:
        worker.close()
        raise
