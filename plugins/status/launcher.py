"""Windows 本机 ComfyUI 启动器。无持久状态，Web 请求不等待脚本或模型加载。"""
from __future__ import annotations

import http.client
import ipaddress
import json
import os
import socket
import subprocess
import sys
import time
from os.path import isfile
from pathlib import PureWindowsPath
from threading import Lock, Thread
from typing import NamedTuple
from urllib.parse import urlsplit

_WINDOWS = sys.platform == "win32"
_WAIT = 90
_COOLDOWN = 15
_POLL = 2


class Target(NamedTuple):
    hosts: tuple[str, ...]
    port: int
    https: bool


def _target(url: str) -> Target | None:
    if not isinstance(url, str) or any(c.isspace() or ord(c) < 32 for c in url):
        return None
    try:
        u = urlsplit(url)
        if (u.scheme not in ("http", "https") or u.username is not None or not u.hostname
                or u.path not in ("", "/") or u.query or u.fragment or u.netloc.endswith(":")
                or u.port == 0 or "%" in u.hostname):
            return None
        if u.hostname == "localhost":
            # 固定数值地址，不经过主机名解析、环境代理或 HTTP 重定向。
            hosts = ("127.0.0.1", "::1") if socket.has_ipv6 else ("127.0.0.1",)
        else:
            ip = ipaddress.ip_address(u.hostname)
            if not ip.is_loopback:
                return None
            hosts = (str(ip),)
        return Target(hosts, u.port or (443 if u.scheme == "https" else 80), u.scheme == "https")
    except ValueError:
        return None


def _script(raw: str) -> PureWindowsPath | None:
    if not isinstance(raw, str):
        return None
    path = PureWindowsPath(raw.strip())
    if (not path.is_absolute() or len(path.drive) != 2 or path.suffix.lower() != ".bat"
            or ".." in path.parts or any(c in '"<>|?*:%!^&' or ord(c) < 32 for c in str(path)[2:])):
        return None
    return path if isfile(path) else None


def _port_free(target: Target) -> bool:
    """只尝试独占绑定，不监听。即使其他进程尚未 listen，也不能再启动。"""
    for host in target.hosts:
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                sock.bind((host, target.port))
        except OSError:
            return False  # 包括无权绑定、端口已保留等无法确认空闲的情况
    return True


def _online(target: Target) -> bool:
    client = http.client.HTTPSConnection if target.https else http.client.HTTPConnection
    for host in target.hosts:
        conn = client(host, target.port, timeout=0.6)
        try:
            conn.request("GET", "/system_stats")
            with conn.getresponse() as response:
                if response.status != 200:
                    continue
                data = json.loads(response.read(65536))
                if (isinstance(data, dict) and isinstance(data.get("system"), dict)
                        and isinstance(data.get("devices"), list)):
                    return True
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            pass
        finally:
            conn.close()
    return False


def _spawn(script: PureWindowsPath):
    # 固定解释器、禁用 AutoRun/延迟扩展。/s /c 去掉外层引号，保留带空格的路径。
    cmd = PureWindowsPath(os.environ["SystemRoot"], "System32", "cmd.exe")
    return subprocess.Popen(
        f'"{cmd}" /d /v:off /s /c ""{script}""', executable=str(cmd), cwd=str(script.parent),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS,
    )


class Launcher:
    def __init__(self, load_config):
        self._config = load_config
        self._lock = Lock()
        self._starting = False
        self._retry_at = 0.0
        self._message = ""
        self._process = None

    def status(self, start=False) -> dict:
        result = dict(configured=False, online=False, starting=False, script="", message="")
        if not _WINDOWS:
            return {**result, "message": "仅支持 Windows 本机启动。"}
        try:
            cfg = self._config()
            target = _target(cfg.get("comfy_url"))
            if not target:
                return {**result, "message": "comfy_url 必须是本机回环地址。"}
            script = _script(cfg.get("comfy_start_bat"))
        except Exception:
            return {**result, "message": "读取 ComfyUI 启动配置失败。"}
        if script:
            result.update(configured=True, script=script.name)

        with self._lock:
            if self._starting:
                return {**result, "starting": True, "message": "正在启动 ComfyUI，请稍候。"}
            # 仅在锁内做瞬时端口检查和占位；HTTP、创建进程、等待均在锁外。
            free = _port_free(target)
            if free:
                if not script:
                    return {**result, "message": "请在 config.json 中配置有效的 comfy_start_bat 绝对路径。"}
                if time.monotonic() < self._retry_at:
                    return {**result, "message": self._message + "启动冷却中，请稍后重试。"}
                if self._process is not None and self._process.poll() is None:
                    return {**result, "message": self._message + "启动脚本仍在运行，未重复启动。"}
                if not start:
                    return {**result, "message": self._message or "ComfyUI 未在线。"}
                self._starting = True
                self._message = ""

        if not free:
            online = _online(target)
            return {**result, "online": online, "message": "ComfyUI 已在线。" if online else
                    "端口已占用或不可用，未启动 ComfyUI。"}

        try:
            Thread(target=self._run, args=(target, script), name="status-comfy-start", daemon=True).start()
        except Exception:
            message = "创建后台启动任务失败，请稍后重试。"
            self._finish(message)
            return {**result, "message": message}
        return {**result, "starting": True, "message": "正在启动 ComfyUI，请稍候。"}

    def _finish(self, message):
        with self._lock:
            self._retry_at = time.monotonic() + _COOLDOWN
            self._message = message
            self._starting = False

    def _run(self, target, script):
        message = "启动 ComfyUI 失败，请检查启动脚本。"
        try:
            # 即使前台独占绑定成功，后台也要复查服务及端口，防止排队期间状态变化。
            if _online(target):
                message = ""
                return
            if not _port_free(target):
                message = "端口已占用或不可用，未启动 ComfyUI。"
                return
            proc = _spawn(script)
            with self._lock:
                self._process = proc
            deadline = time.monotonic() + _WAIT
            while time.monotonic() < deadline:
                if _online(target):
                    message = ""
                    return
                if proc.poll() not in (None, 0):
                    return
                time.sleep(max(0, min(_POLL, deadline - time.monotonic())))
            message = "等待 ComfyUI 上线超时，请检查启动脚本。"
        except Exception:
            # 不向响应暴露子进程参数、绝对路径或原始异常。
            message = "启动 ComfyUI 失败，请检查启动脚本。"
        finally:
            self._finish(message)
