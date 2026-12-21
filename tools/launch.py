# -*- coding: utf-8 -*-
"""一键入口：起 Web 面板 → 打印本机/手机地址 → 出二维码 → 开浏览器。

双击项目根目录的「启动面板.cmd」即可。已经在跑就直接复用，不会起第二个。
"""
from __future__ import annotations

import argparse
import http.client
import ipaddress
import os
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py"))

from agentbridge import config  # noqa: E402


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    s = socket.socket()
    s.settimeout(0.4)
    try:
        return s.connect_ex((host, port)) == 0
    finally:
        s.close()


def lan_ip() -> str:
    """取本机局域网地址（不发起任何外网连接）。

    优先 RFC1918；跳过回环 / 169.254，避免把 Radmin 或公网地址当成手机地址。
    """
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except Exception:
        return "127.0.0.1"
    parsed: list[tuple[bool, str]] = []
    seen: set[str] = set()
    for info in infos:
        ip = info[4][0]
        if not ip or ip in seen:
            continue
        seen.add(ip)
        try:
            obj = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if obj.is_loopback or obj.is_link_local or obj.is_unspecified:
            continue
        parsed.append((obj.is_private, ip))
    for private, ip in parsed:
        if private:
            return ip
    return "127.0.0.1"


def _probe_host() -> str:
    host = str(config.load().get("web_host") or "127.0.0.1").strip().lower()
    if host in ("", "0.0.0.0", "::", "localhost"):
        return "127.0.0.1"
    return host


def panel_identity(port: int, host: str | None = None) -> bool:
    """确认端口上真的是 Bridge Studio（避免复用无关服务或重复启动）。"""
    target = host or _probe_host()
    try:
        conn = http.client.HTTPConnection(target, port, timeout=2)
        try:
            host_text = f"[{target}]" if ":" in target else target
            conn.request("GET", "/api/status", headers={"Host": f"{host_text}:{port}"})
            response = conn.getresponse()
            server = str(response.getheader("Server") or "")
            response.read(256)
            return server.lower().startswith("agent-bridge/")
        finally:
            conn.close()
    except OSError:
        return False


def wait_up(port: int, limit: float = 40, host: str | None = None) -> bool:
    for _ in range(int(limit * 2)):
        if port_open(port, host or _probe_host()) and panel_identity(port, host):
            return True
        time.sleep(0.5)
    return False


def start_server(port: int) -> Path:
    log_dir = config.state_dir("logs")
    log_path = log_dir / f"web_{time.strftime('%Y%m%d_%H%M%S')}.log"
    log = open(log_path, "wb")
    flags = 0
    for name in ("CREATE_NEW_PROCESS_GROUP", "DETACHED_PROCESS"):
        flags |= getattr(subprocess, name, 0)
    try:
        subprocess.Popen(
            [sys.executable, str(ROOT / "py" / "main.py"), "web", "--port", str(port)],
            cwd=str(ROOT),
            env={**os.environ, "AGENT_BRIDGE_TRAY": "1"},
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )
    finally:
        log.close()
    return log_path


def firewall_rule_exists(port: int) -> bool:
    """看一眼受限入站规则在不在（只读，不需要管理员）。"""
    if sys.platform != "win32":
        return True
    try:
        out = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule",
             f"name=agent-bridge panel {port} (restricted)"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        )
        return out.returncode == 0
    except Exception:
        return True          # 查不到就别吓人


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-open", action="store_true", help="不自动开浏览器")
    ap.add_argument("--if-needed", action="store_true",
                    help="面板已在运行时不再打开浏览器（给 ComfyUI 随启插件做兜底）")
    ap.add_argument("--port", type=int)
    args = ap.parse_args()

    cfg = config.load()
    port = args.port or int(cfg.get("web_port") or 8196)

    started = False
    host = _probe_host()
    if port_open(port, host):
        if not panel_identity(port, host):
            print(f"端口 {port} 被其他服务占用，未复用也不是 Bridge Studio；请换端口或关闭占用进程。")
            return 1
        print(f"面板已经在 :{port} 上跑着，直接复用。")
    else:
        log_path = start_server(port)
        print(f"正在启动面板…（日志 {log_path.name}）")
        if not wait_up(port, host=host):
            print("\n启动失败：40 秒内端口没起来，或端口被其他服务占用。")
            print(f"看日志：{log_path}")
            return 1
        started = True

    ip = lan_ip()
    local_url = f"http://127.0.0.1:{port}/"
    phone_url = f"http://{ip}:{port}/"

    line = "═" * 62
    print()
    print(line)
    print("  agent-bridge 面板已就绪" + ("（本次启动）" if started else "（复用已有进程）"))
    print(line)
    print(f"  本机：{local_url}")
    print(f"  手机：{phone_url}")
    print(line)
    login = "本机回环自动登录" if cfg.get("local_auto_login") else "本机请在 /login 输入本实例的令牌"
    print(f"  {login}；手机/LAN 仍需登录。")
    print("  手机扫码：登录面板后点右上角 📱，二维码一次性、2 分钟有效。")
    print()
    if not cfg.get("web_host") or str(cfg.get("web_host")) in ("127.0.0.1", "localhost", "::1"):
        print("  当前只监听本机。要让手机访问，把 config.json 的 web_host 改成 0.0.0.0 或本机局域网 IP。\n")
    else:
        print("  来源网段由 config.json 的 web_allowed_cidrs 限制（默认仅私网 + 回环）。\n")

    # ComfyUI 不在就提醒一句，别让人点半天没反应
    try:
        with urllib.request.urlopen("http://127.0.0.1:8188/system_stats", timeout=2):
            pass
    except Exception:
        print("  ⚠ ComfyUI(:8188) 没在跑，现在点「出图」会失败。")
        print("    用你的启动器（小暗x）或 `comfyctl up` 先把 ComfyUI 起起来。\n")

    print("  手机连不上？多半夜防火墙拦了 —— 双击 bin\\允许手机访问.cmd（会要管理员）。")
    if not firewall_rule_exists(port):
        print(f"  当前没有名为「agent-bridge panel {port}」的入站规则，手机很可能连不上。")
    if not args.no_open and (started or not args.if_needed):
        webbrowser.open(local_url)
        print("  已打开本机浏览器。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
