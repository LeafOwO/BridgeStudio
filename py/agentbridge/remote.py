"""远程 ComfyUI 连接与 SSH 隧道（K-17 方案 A/轻量 B）。

- 允许实例配置非回环 `comfy_url`，但必须显式 `remote: true` 或全局
  `allow_remote_comfy: true`，默认仍只放行本机回环；
- 可选 SSH 本地端口转发：只调用系统 `ssh`（密钥/ssh-agent，不接受密码），
  认证信息不落盘、不写日志；失败时区分「隧道未就绪」与「远端不可达」。
"""

from __future__ import annotations

import http.client
import ipaddress
import re
import shutil
import ssl
import subprocess
import threading
import time
import urllib.parse

from . import config
from .output import CliError

_lock = threading.RLock()
_tunnels: dict[str, dict] = {}


def _bad(msg: str, hint: str = "") -> CliError:
    return CliError("bad_param", msg, hint=hint)


def url_loopback(url: str) -> bool:
    try:
        u = urllib.parse.urlsplit(str(url))
        host = u.hostname
        if not host:
            return False
        if host == "localhost":
            return True
        ip = ipaddress.ip_address(host)
        if getattr(ip, "ipv4_mapped", None) is not None:
            ip = ip.ipv4_mapped
        return bool(ip.is_loopback)
    except ValueError:
        return False


def parse_target(url: str) -> dict:
    if not isinstance(url, str) or not url or any(c.isspace() or ord(c) < 32 for c in url):
        raise _bad("地址不合法")
    try:
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise _bad("只支持 http/https 地址")
        if u.username is not None or u.password is not None:
            raise _bad("地址不能内嵌用户名或密码")
        if u.path not in ("", "/") or u.query or u.fragment:
            raise _bad("ComfyUI 地址只允许协议+主机+端口")
        return {"scheme": u.scheme, "host": u.hostname, "port": u.port or (443 if u.scheme == "https" else 80),
                "loopback": url_loopback(url)}
    except ValueError:
        raise _bad("地址不合法") from None


def _active_instance_from_cfg(cfg: dict) -> dict | None:
    insts = cfg.get("instances") if isinstance(cfg, dict) else None
    if not isinstance(insts, list):
        return None
    active = cfg.get("active_instance")
    for item in insts:
        if isinstance(item, dict) and item.get("id") == active:
            return item
    if insts and isinstance(insts[0], dict):
        return insts[0]
    return None


def check_allowed(url: str, cfg: dict | None = None, instance: dict | None = None) -> dict:
    target = parse_target(url)
    if target["loopback"]:
        return target
    cfg = config.load() if cfg is None else cfg
    # 未显式传实例时按当前活动实例判断（实例 remote:true 与全局开关取或）。
    inst = instance if isinstance(instance, dict) else _active_instance_from_cfg(cfg)
    allowed = bool(cfg.get("allow_remote_comfy")) or bool(inst and inst.get("remote") is True)
    if not allowed:
        raise CliError(
            "remote_not_allowed",
            "ComfyUI 地址不是本机回环地址，默认被拒绝。",
            hint="在实例设置里勾选 remote 或把 config.json 的 allow_remote_comfy 设为 true 后再用（建议配合 SSH 隧道）。",
        )
    return target


def probe(url: str, *, timeout: float = 2.5) -> dict:
    """只读探测 /system_stats；返回结构化结果（不抛出网络异常）。"""
    try:
        target = parse_target(url)
    except CliError as exc:
        return {"ok": False, "error_code": "bad_url", "message": exc.message}
    host = target["host"]
    port = target["port"]
    cls = http.client.HTTPSConnection if target["scheme"] == "https" else http.client.HTTPConnection
    kwargs = {"timeout": max(0.3, float(timeout))}
    if target["scheme"] == "https":
        kwargs["context"] = ssl.create_default_context()
    conn = cls(host, port, **kwargs)
    try:
        conn.request("GET", "/system_stats", headers={"User-Agent": "BridgeStudio-probe"})
        resp = conn.getresponse()
        raw = resp.read(65536)
        if resp.status != 200:
            return {"ok": False, "error_code": "http_error", "message": f"ComfyUI 返回 HTTP {resp.status}"}
        stats = {}
        try:
            import json as _json
            parsed = _json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict):
                stats = parsed
        except Exception:
            stats = {}
        return {"ok": True, "error_code": "", "message": "", "stats": stats}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error_code": "unreachable", "message": f"无法连接：{type(exc).__name__}"}
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _spec_for(instance_id: str | None = None) -> tuple[str, dict]:
    from . import instances
    inst = instances.active() if not instance_id else instances.get_instance(instance_id)
    spec = inst.get("ssh") if isinstance(inst.get("ssh"), dict) else {}
    return str(inst.get("id") or "default"), dict(spec)


def build_ssh_argv(local_port: int, spec: dict) -> list[str]:
    if not isinstance(spec, dict) or spec.get("enabled") is not True:
        raise _bad("该实例没有启用 SSH 隧道配置")
    host = str(spec.get("host") or "").strip()
    user = str(spec.get("user") or "").strip()
    remote_host = str(spec.get("remote_host") or "127.0.0.1").strip()
    if not host or any(c in host for c in " @\\'\"`$;|&<>"):
        raise _bad("SSH 主机不合法")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", user):
        raise _bad("SSH 用户名不合法")
    if any(c in remote_host for c in " @\\'\"`$;|&<>"):
        raise _bad("远端主机不合法")
    for key, default in (("port", 22), ("local_port", local_port), ("remote_port", 8188)):
        val = spec.get(key, default)
        if type(val) is not int or not 1 <= val <= 65535:
            raise _bad(f"SSH 端口配置不合法：{key}")
    argv = [
        "ssh", "-N",
        "-L", f"127.0.0.1:{spec.get('local_port', local_port)}:{remote_host}:{spec.get('remote_port', 8188)}",
        "-p", str(spec.get("port", 22)),
        "-o", "ExitOnForwardFailure=yes",
        "-o", "BatchMode=yes",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
    ]
    ident = str(spec.get("identity_file") or "").strip()
    if ident:
        argv += ["-i", ident]
    argv += [f"{user}@{host}"]
    return argv


def tunnel_status(instance_id: str | None = None) -> dict:
    try:
        iid, spec = _spec_for(instance_id)
    except CliError as exc:
        return {"configured": False, "running": False, "error": exc.message}
    with _lock:
        entry = _tunnels.get(iid)
        running = bool(entry and entry["proc"].poll() is None)
        if entry and not running:
            _tunnels.pop(iid, None)
        out = {
            "instance": iid,
            "configured": spec.get("enabled") is True,
            "running": running,
            "local_port": spec.get("local_port") if isinstance(spec, dict) else None,
            "remote_host": spec.get("remote_host") if isinstance(spec, dict) else None,
            "remote_port": spec.get("remote_port") if isinstance(spec, dict) else None,
        }
        if running:
            out["pid"] = entry["proc"].pid
            out["started_at"] = entry["started_at"]
            out["exit_code"] = None
        else:
            out["exit_code"] = entry.get("exit_code") if entry else None
    return out


def start_tunnel(instance_id: str | None = None, *, confirm: bool = False) -> dict:
    if confirm is not True:
        raise _bad("启动 SSH 隧道需要 confirm: true")
    iid, spec = _spec_for(instance_id)
    if not spec or spec.get("enabled") is not True:
        raise _bad("该实例没有启用 SSH 隧道配置")
    with _lock:
        entry = _tunnels.get(iid)
        if entry and entry["proc"].poll() is None:
            return tunnel_status(iid)
    ssh_exe = shutil.which("ssh")
    if not ssh_exe:
        raise CliError("not_found", "未找到系统 ssh 命令", hint="安装 OpenSSH 客户端后重试。")
    argv = build_ssh_argv(int(spec.get("local_port") or 18188), spec)
    argv[0] = ssh_exe
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc = subprocess.Popen(argv, **kwargs)
    with _lock:
        _tunnels[iid] = {"proc": proc, "started_at": time.time(), "exit_code": None, "local_port": spec.get("local_port")}

    def watch():
        code = proc.wait()
        with _lock:
            cur = _tunnels.get(iid)
            if cur and cur["proc"] is proc:
                cur["exit_code"] = code

    threading.Thread(target=watch, name=f"bridge-ssh-{iid}", daemon=True).start()
    return tunnel_status(iid)


def stop_tunnel(instance_id: str | None = None) -> dict:
    iid, _spec = _spec_for(instance_id)
    with _lock:
        entry = _tunnels.pop(iid, None)
    if entry is not None:
        proc = entry["proc"]
        if proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
            except Exception:
                pass
    return {"instance": iid, "stopped": bool(entry), "running": False}


def stop_all() -> None:
    with _lock:
        ids = list(_tunnels)
    for iid in ids:
        try:
            stop_tunnel(iid)
        except Exception:
            pass
