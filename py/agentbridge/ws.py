"""最小 WebSocket 客户端（RFC 6455），只为读 ComfyUI 的 `/ws` 进度。

不引入第三方库：只实现客户端需要的部分 ——
握手、文本帧、分片、ping/pong、close。服务端 → 客户端的帧不带掩码，
客户端 → 服务端的帧必须带掩码，这里都按规范处理。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import ssl
import struct
import time
import urllib.parse

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class WSError(Exception):
    pass


class WSClient:
    def __init__(self, url: str, timeout: float = 5.0):
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("ws", "wss"):
            raise WSError(f"只支持 ws:// 或 wss://，收到 {parsed.scheme}")
        self.secure = parsed.scheme == "wss"
        self.host = parsed.hostname or "127.0.0.1"
        self.port = int(parsed.port or (443 if self.secure else 80))
        self.path = parsed.path or "/"
        if parsed.query:
            self.path += "?" + parsed.query
        self.timeout = timeout
        self.sock: socket.socket | None = None
        self._buf = bytearray()

    # ---------- 握手 ----------

    def connect(self) -> None:
        raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        if self.secure:
            context = ssl.create_default_context()
            try:
                raw = context.wrap_socket(raw, server_hostname=self.host)
            except Exception:
                raw.close()
                raise
        self.sock = raw
        self.sock.settimeout(self.timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        host_header = f"[{self.host}]" if ":" in self.host else self.host
        default_port = 443 if self.secure else 80
        host_value = host_header if self.port == default_port else f"{host_header}:{self.port}"
        req = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {host_value}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        self.sock.sendall(req.encode())

        head = bytearray()
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise WSError("握手时连接被关闭")
            head.extend(chunk)
            if len(head) > 65536:
                raise WSError("握手响应过大")
        header, _, rest = bytes(head).partition(b"\r\n\r\n")
        self._buf = bytearray(rest)
        lines = header.decode("latin-1").split("\r\n")
        status = lines[0].split() if lines else []
        if len(status) < 2 or status[1] != "101":
            raise WSError(f"握手失败：{lines[0] if lines else '空响应'}")
        accept = ""
        for line in lines[1:]:
            k, _, v = line.partition(":")
            if k.strip().lower() == "sec-websocket-accept":
                accept = v.strip()
        expect = base64.b64encode(hashlib.sha1((key + _GUID).encode()).digest()).decode()
        if accept != expect:
            raise WSError("Sec-WebSocket-Accept 校验失败")

    # ---------- 帧 ----------

    def _send_frame(self, opcode: int, payload: bytes = b"") -> None:
        if self.sock is None:
            raise WSError("未连接")
        mask = os.urandom(4)
        header = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header += bytes([0x80 | n])
        elif n < 65536:
            header += bytes([0x80 | 126]) + struct.pack("!H", n)
        else:
            header += bytes([0x80 | 127]) + struct.pack("!Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def _read_exact(self, n: int, deadline: float) -> bytes:
        while len(self._buf) < n:
            remain = deadline - time.time()
            if remain <= 0:
                raise socket.timeout("recv timeout")
            if self.sock is None:
                raise WSError("未连接")
            self.sock.settimeout(max(0.05, remain))
            chunk = self.sock.recv(65536)
            if not chunk:
                raise WSError("连接被关闭")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def recv(self, timeout: float = 1.0):
        """读一条完整消息（自动拼分片、回 pong）。超时返回 None，关闭返回 None。"""
        deadline = time.time() + timeout
        chunks: list[bytes] = []
        opcode_first: int | None = None
        while True:
            try:
                b1, b2 = self._read_exact(2, deadline)
            except socket.timeout:
                return None
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = b2 & 0x80
            length = b2 & 0x7F
            if length == 126:
                (length,) = struct.unpack("!H", self._read_exact(2, deadline))
            elif length == 127:
                (length,) = struct.unpack("!Q", self._read_exact(8, deadline))
            if length > 64 * 1024 * 1024:
                raise WSError(f"帧过大：{length}")
            mask = self._read_exact(4, deadline) if masked else b""
            payload = self._read_exact(length, deadline) if length else b""
            if masked:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

            if opcode == 0x8:  # close
                try:
                    self._send_frame(0x8, payload[:2])
                except OSError:
                    pass
                self.close()
                return None
            if opcode == 0x9:  # ping
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # pong
                continue

            if opcode != 0x0:
                opcode_first = opcode
            chunks.append(payload)
            if fin:
                data = b"".join(chunks)
                if opcode_first == 0x1:
                    return data.decode("utf-8", errors="replace")
                if opcode_first == 0x2:
                    return data
                return None

    def recv_json(self, timeout: float = 1.0):
        msg = self.recv(timeout)
        if msg is None or isinstance(msg, bytes):
            return None
        try:
            return json.loads(msg)
        except json.JSONDecodeError:
            return None

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None


def connect(url: str, timeout: float = 5.0) -> WSClient:
    c = WSClient(url, timeout=timeout)
    c.connect()
    return c
