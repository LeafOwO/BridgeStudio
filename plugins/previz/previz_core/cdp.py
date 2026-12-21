"""标准库 CDP：浏览器发现、最小 WebSocket 客户端、headless Chrome/Edge 启动。"""
from __future__ import annotations

import base64
import hashlib
import signal
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .errors import PrevizError

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 128 * 1024 * 1024


def _candidate_paths():
    out = []
    for name in ("chrome", "chrome.exe", "chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "msedge", "msedge.exe", "microsoft-edge"):
        found = shutil.which(name)
        if found:
            out.append((found, "edge" if "edge" in Path(found).name.lower() else "chromium"))
    env = os.environ
    if os.name == "nt":
        for base in (env.get("PROGRAMFILES"), env.get("PROGRAMFILES(X86)"), env.get("LOCALAPPDATA")):
            if not base:
                continue
            out.append((str(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"), "chromium"))
            out.append((str(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"), "edge"))
            out.append((str(Path(base) / "Chromium" / "Application" / "chrome.exe"), "chromium"))
    elif sys.platform == "darwin":
        out.append(("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "chromium"))
        out.append(("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge", "edge"))
        out.append(("/Applications/Chromium.app/Contents/MacOS/Chromium", "chromium"))
    return out


def find_browser(explicit=None):
    if explicit:
        p = Path(explicit)
        if p.is_file():
            fam = "edge" if "edge" in p.name.lower() else "chromium"
            return str(p), fam
        raise PrevizError("browser_unavailable", f"指定的浏览器不存在：{explicit}", "请检查 --browser 路径")
    env = os.environ.get("PREVIZ_BROWSER")
    if env:
        p = Path(env)
        if p.is_file():
            return str(p), "edge" if "edge" in p.name.lower() else "chromium"
        raise PrevizError("browser_unavailable", "PREVIZ_BROWSER 指向的浏览器不存在", "请修正环境变量或移除它")
    for path, fam in _candidate_paths():
        try:
            if Path(path).is_file():
                return path, fam
        except OSError:
            continue
    raise PrevizError("browser_unavailable", "未找到 Chrome/Chromium/Edge", "请安装 Chrome 或 Edge，或用 --browser 指定浏览器可执行文件")


class WSClient:
    def __init__(self, host: str, port: int, path: str, timeout: float = 30.0, max_message: int = MAX_MESSAGE):
        if (not isinstance(host, str) or not host
                or any(ord(c) <= 32 or ord(c) == 127 or c in "/\\@" for c in host)):
            raise IOError("WebSocket 主机名无效")
        if (not isinstance(path, str) or not path.startswith("/")
                or any(ord(c) <= 32 or ord(c) == 127 for c in path)):
            raise IOError("WebSocket 路径无效")
        self.sock = None
        self.buf = bytearray()
        self.max_message = max_message
        try:
            sock = socket.create_connection((host, port), timeout=timeout)
            self.sock = sock
            sock.settimeout(timeout)
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            req = (
                f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
                f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            )
            sock.sendall(req.encode("ascii"))
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = sock.recv(4096)
                if not chunk:
                    raise IOError("WebSocket 握手失败：连接关闭")
                head += chunk
                if len(head) > 65536:
                    raise IOError("WebSocket 握手响应过大")
            header, _, rest = head.partition(b"\r\n\r\n")
            self.buf.extend(rest)
            lines = header.decode("latin1").split("\r\n")
            if not lines or " 101 " not in lines[0] + " ":
                raise IOError(f"WebSocket 握手失败：{lines[0] if lines else 'empty'}")
            expected = base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")
            ok = False
            for line in lines[1:]:
                if line.lower().startswith("sec-websocket-accept:"):
                    ok = line.split(":", 1)[1].strip() == expected
            if not ok:
                raise IOError("WebSocket 握手校验失败")
        except BaseException:
            try:
                if self.sock is not None:
                    self.sock.close()
            finally:
                self.sock = None
            raise

    def _send_frame(self, opcode: int, payload: bytes):
        mask = os.urandom(4)
        n = len(payload)
        head = bytearray([0x80 | opcode])
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head.extend(struct.pack("!H", n))
        else:
            head.append(0x80 | 127)
            head.extend(struct.pack("!Q", n))
        head.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(head) + masked)

    def send_text(self, text: str):
        self._send_frame(0x1, text.encode("utf-8"))

    def _read_exact(self, n: int, deadline: float) -> bytes:
        while len(self.buf) < n:
            remain = deadline - time.monotonic()
            if remain <= 0:
                raise TimeoutError("WebSocket 读取超时")
            self.sock.settimeout(max(0.05, remain))
            chunk = self.sock.recv(65536)
            if not chunk:
                raise IOError("WebSocket 连接已关闭")
            self.buf.extend(chunk)
            if len(self.buf) > self.max_message + 1024 * 1024:
                raise IOError("WebSocket 缓冲超限")
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def recv_text(self, timeout: float = 30.0) -> str:
        deadline = time.monotonic() + timeout
        parts = []
        total = 0
        while True:
            b1, b2 = self._read_exact(2, deadline)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2, deadline))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8, deadline))[0]
            if length > self.max_message:
                raise IOError("WebSocket 消息超过上限")
            mask = self._read_exact(4, deadline) if masked else None
            payload = self._read_exact(length, deadline) if length else b""
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x8:
                raise IOError("WebSocket 已关闭")
            if opcode in (0x1, 0x2, 0x0):
                total += len(payload)
                if total > self.max_message:
                    raise IOError("WebSocket 消息超过上限")
                parts.append(payload)
                if fin:
                    return b"".join(parts).decode("utf-8")

    def close(self):
        try:
            self._send_frame(0x8, b"")
        except Exception:  # noqa: BLE001
            pass
        try:
            self.sock.close()
        except Exception:  # noqa: BLE001
            pass


class CDPError(IOError):
    pass


class CDPClient:
    def __init__(self, ws: WSClient):
        self.ws = ws
        self.next_id = 1

    def call(self, method: str, params: dict | None = None, *, session_id: str | None = None, timeout: float = 60.0):
        rid = self.next_id
        self.next_id += 1
        msg = {"id": rid, "method": method, "params": params or {}}
        if session_id:
            msg["sessionId"] = session_id
        self.ws.send_text(json.dumps(msg, ensure_ascii=False))
        deadline = time.monotonic() + timeout
        while True:
            remain = deadline - time.monotonic()
            if remain <= 0:
                raise TimeoutError(f"CDP {method} 超时")
            raw = self.ws.recv_text(remain)
            try:
                data = json.loads(raw)
            except Exception:  # noqa: BLE001
                continue
            if data.get("id") != rid:
                continue
            if "error" in data:
                err = data["error"]
                raise CDPError(f"CDP {method} 失败：{err.get('message', 'unknown')}")
            return data.get("result", {})


class BrowserSession:
    def __init__(self, ws_client: WSClient, proc, profile: Path, log_path: Path):
        self.ws = ws_client
        self.client = CDPClient(ws_client)
        self.proc = proc
        self.profile = profile
        self.log_path = log_path
        self.target_id = None
        self.session_id = None
        self._closed = False

    def evaluate(self, expression: str, *, timeout: float = 60.0, await_promise: bool = False):
        res = self.client.call("Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "awaitPromise": await_promise,
        }, session_id=self.session_id, timeout=timeout)
        if "exceptionDetails" in res:
            desc = (res["exceptionDetails"].get("exception") or {}).get("description") or res["exceptionDetails"].get("text") or "JS exception"
            raise CDPError(f"页面脚本异常：{str(desc)[:300]}")
        return (res.get("result") or {}).get("value")

    supports_timeout = True

    def open_harness(self, url: str, timeout: float = 15.0):
        deadline = time.monotonic() + timeout
        def left():
            return max(0.1, deadline - time.monotonic())
        res = self.client.call("Target.createTarget", {"url": url}, timeout=min(15.0, left()))
        self.target_id = res.get("targetId")
        if not self.target_id:
            raise CDPError("无法创建浏览器页面")
        att = self.client.call("Target.attachToTarget", {"targetId": self.target_id, "flatten": True}, timeout=min(10.0, left()))
        self.session_id = att.get("sessionId")
        if not self.session_id:
            raise CDPError("无法附加浏览器页面")
        self.client.call("Runtime.enable", {}, session_id=self.session_id, timeout=min(10.0, left()))
        last = None
        while time.monotonic() < deadline:
            try:
                ok = self.evaluate("Boolean(window.__PREVIZ_READY__ && window.FRUSTUM_API)", timeout=left())
                if ok:
                    return
            except Exception as exc:  # noqa: BLE001
                last = exc
                if time.monotonic() >= deadline:
                    break
            time.sleep(0.05)
        raise CDPError(f"页面未就绪：{last or 'timeout'}")

    def load_scene(self, spec: dict, timeout: float = 60.0):
        expr = "window.FRUSTUM_API.loadScene(" + json.dumps(spec, ensure_ascii=False) + ")"
        return self.evaluate(expr, timeout=timeout)

    def compile(self, width: int, height: int, timeout: float = 60.0):
        expr = "window.FRUSTUM_API.compile(" + str(int(width)) + "," + str(int(height)) + ")"
        return self.evaluate(expr, timeout=timeout)

    def render_data_url(self, opts: dict, timeout: float = 60.0):
        expr = "window.FRUSTUM_API.renderDataURL(" + json.dumps(opts, ensure_ascii=False) + ")"
        val = self.evaluate(expr, timeout=timeout)
        if not isinstance(val, str) or not val.startswith("data:image/png;base64,"):
            raise CDPError("渲染结果不是 PNG data URL")
        return val

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.client.call("Browser.close", {}, timeout=3.0)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.ws.close()
        except Exception:  # noqa: BLE001
            pass


def _kill_tree(proc, profile: Path, log_path: Path):
    # 等待浏览器自行退出
    if proc is not None and proc.poll() is None:
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass
    if proc is not None and proc.poll() is None:
        pid = proc.pid
        if os.name == "nt":
            try:
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=10)
            except Exception:  # noqa: BLE001
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:  # noqa: BLE001
                    try:
                        proc.kill()
                    except Exception:  # noqa: BLE001
                        pass
        else:
            try:
                os.killpg(os.getpgid(pid), signal.SIGTERM)
            except Exception:  # noqa: BLE001
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
            try:
                proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                try:
                    os.killpg(os.getpgid(pid), signal.SIGKILL)
                except Exception:  # noqa: BLE001
                    try:
                        proc.kill()
                    except Exception:  # noqa: BLE001
                        pass
    elif proc is not None and os.name != "nt":
        # 父进程已退出时仍尽量回收同进程组残留子进程
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except Exception:  # noqa: BLE001
            pass
    if profile is not None:
        for _ in range(5):
            try:
                shutil.rmtree(profile, ignore_errors=False)
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        shutil.rmtree(profile, ignore_errors=True)
    if log_path is not None:
        try:
            Path(log_path).unlink(missing_ok=True)
        except OSError:
            pass


class BrowserContext:
    """with BrowserContext(harness_url, browser=...) -> BrowserSession"""
    def __init__(self, harness_url: str, browser=None):
        self.harness_url = harness_url
        self.browser = browser
        self.proc = None
        self.ws = None
        self.profile = None
        self.log_path = None
        self.session = None

    def __enter__(self):
        path, family = find_browser(self.browser)
        self.profile = Path(tempfile.mkdtemp(prefix="previz-profile-"))
        log_fd, log_name = tempfile.mkstemp(prefix="previz-browser-", suffix=".log")
        os.close(log_fd)
        self.log_path = Path(log_name)
        args = [
            path, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--disable-background-networking", "--disable-component-update", "--disable-extensions",
            "--disable-sync", "--disable-default-apps",
            "--disable-features=Translate,MediaRouter,OptimizationHints", "--no-proxy-server",
            "--remote-debugging-port=0",
            f"--user-data-dir={self.profile}", "--window-size=1280,896", "about:blank",
        ]
        if os.name != "nt":
            args[1:1] = ["--disable-dev-shm-usage"]
            # 仅在缺少用户命名空间的容器/受限环境按需关闭沙箱，默认保留沙箱。
            try:
                userns = os.path.exists("/proc/self/ns/user")
            except OSError:
                userns = False
            if not userns:
                args[1:1] = ["--no-sandbox"]
        try:
            log_fh = open(self.log_path, "wb")
            popen_kwargs = {"stdout": log_fh, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
            if os.name != "nt":
                popen_kwargs["start_new_session"] = True
            self.proc = subprocess.Popen(args, **popen_kwargs)
            log_fh.close()
        except Exception as exc:  # noqa: BLE001
            _kill_tree(None, self.profile, self.log_path)
            raise PrevizError("browser_unavailable", "浏览器启动失败", "请检查浏览器路径是否可执行") from exc
        port_file = self.profile / "DevToolsActivePort"
        deadline = time.monotonic() + 10.0
        port = None
        ws_path = None
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                detail = ""
                try:
                    detail = self.log_path.read_bytes()[-400:].decode("utf-8", "replace")
                except OSError:
                    pass
                _kill_tree(self.proc, self.profile, self.log_path)
                raise PrevizError("browser_unavailable", "浏览器提前退出" + (f"：{detail.strip()[:200]}" if detail.strip() else ""), "可用 --browser 指定其他 Chrome/Edge")
            if port_file.is_file():
                try:
                    lines = port_file.read_text(encoding="utf-8", errors="replace").splitlines()
                    if len(lines) >= 2 and lines[0].strip().isdigit():
                        port = int(lines[0].strip())
                        ws_path = lines[1].strip()
                        break
                except OSError:
                    pass
            time.sleep(0.05)
        if not port or not ws_path:
            _kill_tree(self.proc, self.profile, self.log_path)
            raise PrevizError("browser_unavailable", "无法连接浏览器调试端口（DevToolsActivePort 超时）", "请尝试其他 Chrome/Edge 或检查安全软件拦截")
        try:
            self.ws = WSClient("127.0.0.1", port, ws_path, timeout=30.0)
            self.session = BrowserSession(self.ws, self.proc, self.profile, self.log_path)
            if self.harness_url:
                self.session.open_harness(self.harness_url)
            return self.session
        except Exception as exc:  # noqa: BLE001
            try:
                if self.session:
                    self.session.close()
                elif self.ws:
                    self.ws.close()
            except Exception:  # noqa: BLE001
                pass
            _kill_tree(self.proc, self.profile, self.log_path)
            if isinstance(exc, PrevizError):
                raise
            raise PrevizError("render_failed", f"浏览器页面初始化失败：{str(exc)[:200]}", "请检查本机 Chrome/Edge 是否可正常 headless 启动") from exc

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.session:
                self.session.close()
            elif self.ws:
                self.ws.close()
        finally:
            _kill_tree(self.proc, self.profile, self.log_path)
