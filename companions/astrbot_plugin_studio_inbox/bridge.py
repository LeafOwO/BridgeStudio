"""Studio Inbox v1. Only the public event interface is needed; no AstrBot import here."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import socket
import stat
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from urllib.parse import unquote, urlsplit


PERMIT = "/v1/permit"
EVENT = "/v1/event"
MAX_IMAGE = 8 * 1024 * 1024
MAX_B64 = 4 * ((MAX_IMAGE + 2) // 3)
MAX_JSON = 12 * 1024 * 1024
MAX_TEXT = 16 * 1024
HEX32 = re.compile(r"[0-9a-f]{32}")
DATA_IMAGE = re.compile(r"data:image/(?:png|jpe?g|webp);base64,", re.I)


def _signature(key, direction, path, timestamp, nonce, raw):
    prefix = f"{direction}\n{path}\n{timestamp}\n{nonce}\n".encode("ascii")
    mac = hmac.new(key, prefix, hashlib.sha256)
    mac.update(raw)
    return mac.hexdigest()


def _verify_permit(response, key, request):
    if response.headers.get_content_type() != "application/json":
        raise ValueError
    size = response.getheader("Content-Length", "")
    if not re.fullmatch(r"[0-9]{1,4}", size) or not 1 <= int(size) <= 4096:
        raise ValueError
    stamp = response.getheader("X-Studio-Time", "")
    nonce = response.getheader("X-Studio-Nonce", "")
    signature = response.getheader("X-Studio-Signature", "")
    if not (re.fullmatch(r"[0-9]{1,12}", stamp) and HEX32.fullmatch(nonce)
            and re.fullmatch(r"[0-9a-f]{64}", signature)):
        raise ValueError
    raw = response.read(int(size))
    if len(raw) != int(size) or abs(int(time.time()) - int(stamp)) > 60:
        raise ValueError
    expected = _signature(key, "response", PERMIT, stamp, nonce, raw)
    if not hmac.compare_digest(expected, signature):
        raise ValueError
    data = json.loads(raw.decode("utf-8"))
    if (not isinstance(data, dict) or data.keys() != {"group", "challenge", "run"}
            or data["group"] != request["group"] or data["challenge"] != request["challenge"]
            or not isinstance(data["run"], str) or not HEX32.fullmatch(data["run"])):
        raise ValueError
    return nonce, data["run"]


class _Post:
    """One connection per POST. The loop can interrupt a slow/dribbling response."""

    def __init__(self, port, timeout):
        self.connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        self.socket = None
        self.aborted = False

    def abort(self):
        self.aborted = True
        sock = self.socket
        if sock is not None:
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

    def send(self, key, path, payload):
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > MAX_JSON or self.aborted:
            raise ValueError
        stamp = str(int(time.time()))
        nonce = secrets.token_hex(16)
        headers = {
            "Content-Type": "application/json", "Connection": "close",
            "X-Studio-Time": stamp, "X-Studio-Nonce": nonce,
            "X-Studio-Signature": _signature(key, "request", path, stamp, nonce, raw),
        }
        conn = self.connection
        try:
            conn.connect()
            self.socket = conn.sock  # getresponse() may detach the socket on Connection: close.
            if self.aborted:
                raise TimeoutError
            conn.request("POST", path, body=raw, headers=headers)
            with conn.getresponse() as response:
                if response.getheader("Transfer-Encoding") is not None:
                    raise ValueError
                if response.status != 200:
                    return None
                return _verify_permit(response, key, payload) if path == PERMIT else True
        finally:
            self.socket = None
            conn.close()


def _absolute(value):
    """Lexical checks only. Never resolve a link, probe a remote path or search the cwd."""
    if not isinstance(value, str) or not 0 < len(value) <= 4096 or "\0" in value:
        return None
    if value.startswith(("//", "\\\\")) or any(ord(c) < 32 for c in value):
        return None
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or len(path.parts) > 128:
        return None
    if os.name == "nt":
        if not re.fullmatch("[A-Za-z]:", path.drive):
            return None
        for part in path.parts[1:]:
            if (":" in part or part.endswith((".", " ")) or
                    re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³])(?:\..*)?", part, re.I)):
                return None
    return path


def _cache_path(value, root):
    if not root or not isinstance(value, str) or not 0 < len(value) <= 4096:
        return None
    if value[:5].lower() == "file:":
        uri = urlsplit(value)
        if uri.netloc or uri.query or uri.fragment or not uri.path.startswith("/"):
            return None
        value = unquote(uri.path, errors="strict")
        if os.name == "nt" and re.match(r"^/[A-Za-z]:/", value):
            value = value[1:]
    candidate = _absolute(value)
    if candidate is None or candidate == root or not candidate.is_relative_to(root):
        return None
    return root / candidate.relative_to(root)


def _regular(info):
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= MAX_IMAGE
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _win_open_no_reparse(path):
    """Windows: 用 FILE_FLAG_OPEN_REPARSE_POINT 打开末级，拒绝重解析点/管道/设备后再转 fd。"""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    CreateFileW = kernel32.CreateFileW
    CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    CreateFileW.restype = wintypes.HANDLE
    GetFileType = kernel32.GetFileType
    GetFileType.argtypes = [wintypes.HANDLE]
    GetFileType.restype = wintypes.DWORD
    CloseHandle = kernel32.CloseHandle
    CloseHandle.argtypes = [wintypes.HANDLE]
    CloseHandle.restype = wintypes.BOOL

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", _FILETIME), ("ftLastAccessTime", _FILETIME),
            ("ftLastWriteTime", _FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD), ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD), ("nFileIndexLow", wintypes.DWORD),
        ]

    GetFileInformationByHandle = kernel32.GetFileInformationByHandle
    GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION)]
    GetFileInformationByHandle.restype = wintypes.BOOL

    GENERIC_READ = 0x80000000
    SHARE = 0x00000001 | 0x00000002  # FILE_SHARE_READ | FILE_SHARE_WRITE
    OPEN_EXISTING = 3
    FLAGS = 0x80 | 0x00200000  # FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT
    invalid = wintypes.HANDLE(-1).value
    handle = CreateFileW(str(path), GENERIC_READ, SHARE, None, OPEN_EXISTING, FLAGS, None)
    if handle is None or handle == invalid:
        raise OSError("CreateFileW failed")
    try:
        info = _BY_HANDLE_FILE_INFORMATION()
        if not GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise OSError("GetFileInformationByHandle failed")
        attr = int(info.dwFileAttributes)
        if attr & (0x10 | 0x40 | 0x400):  # directory / device / reparse point
            raise ValueError("non-regular handle rejected")
        if info.nNumberOfLinks != 1:
            raise ValueError("hard link rejected")
        size = (int(info.nFileSizeHigh) << 32) | int(info.nFileSizeLow)
        if size <= 0 or size > MAX_IMAGE:
            raise ValueError("invalid size")
        fd = msvcrt.open_osfhandle(int(handle), os.O_RDONLY | os.O_BINARY)
        handle = None  # ownership transferred to fd
        return fd, size
    finally:
        if handle is not None:
            CloseHandle(handle)


def _open_single(path):
    # Walk only the named ancestors (including the configured root), never their contents.
    if os.name == "nt":
        for parent in reversed(path.parents):
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError
        before = path.lstat()
        if not _regular(before):
            raise ValueError
        fd, size = _win_open_no_reparse(path)
        for parent in reversed(path.parents):
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                os.close(fd)
                raise ValueError
        if size != before.st_size:
            os.close(fd)
            raise ValueError
    else:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        directory = os.open(path.anchor, flags)
        try:
            for part in path.parts[1:-1]:
                child = os.open(part, flags, dir_fd=directory)
                os.close(directory)
                directory = child
            before = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
            if not _regular(before):
                raise ValueError
            fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
        finally:
            os.close(directory)
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not _regular(opened):
            raise ValueError
        if os.name != "nt" and not os.path.samestat(before, opened):
            raise ValueError
        data = stream.read(MAX_IMAGE + 1)
        if len(data) != opened.st_size:
            raise ValueError
        return data


def _image_bytes(image, root):
    # AstrBot's convert_to_* may download URLs. Only inspect the three existing fields.
    paths = []
    for attr in ("file", "url", "path"):
        value = getattr(image, attr, None)
        if isinstance(value, (bytes, bytearray)) and 0 < len(value) <= MAX_IMAGE:
            return bytes(value)
        if not isinstance(value, str) or not value or len(value) > MAX_B64 + 32:
            continue
        try:
            match = DATA_IMAGE.match(value)
            if match or value.startswith("base64://"):
                start = match.end() if match else len("base64://")
                if len(value) - start <= MAX_B64:
                    data = base64.b64decode(value[start:], validate=True)
                    if 0 < len(data) <= MAX_IMAGE:
                        return data
            else:
                path = _cache_path(value, root)
                if path is not None and path not in paths:
                    paths.append(path)
        except ValueError:
            continue
    for path in paths:
        try:
            return _open_single(path)
        except (OSError, ValueError):
            continue
    return None


def _image_packet(image, root):
    data = _image_bytes(image, root)
    if not data or not (data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"))
                        or (data.startswith(b"RIFF") and data[8:12] == b"WEBP")):
        return {"unavailable": True}
    return {"image_b64": base64.b64encode(data).decode("ascii")}


def _parts(event):
    # get_message_str() may also contain expanded @ names/IDs. Never traverse a reply.
    chain = event.get_messages()
    if not isinstance(chain, (list, tuple)) or len(chain) > 512:
        raise ValueError
    texts, images = [], []
    length = 0
    for item in chain:
        kind = getattr(item, "type", None)
        if kind == "Plain" and isinstance(item.text, str):
            length += len(item.text)
            if length <= MAX_TEXT:
                texts.append(item.text)
        elif kind == "Image" and len(images) < 2:
            images.append(item)
    return ("".join(texts) if length <= MAX_TEXT else None), images


class StudioBridge:
    """Loop-owned admission slots, counters and replay window; blocking work stays off-loop."""

    def __init__(self, config):
        self.stats = Counter()
        self._tasks = set()
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="studio-inbox")
        self._closed = False
        self._retry_at = 0.0
        self._nonces = deque(maxlen=2048)
        self._groups = frozenset()
        self._key = b""
        self.port = config.get("port", 18796)
        self._root = _absolute(config.get("cache_root", ""))
        if self._root and self._root.parent == self._root:
            self._root = None
        groups = config.get("allowed_groups", [])
        secret = config.get("secret", "")
        if (not isinstance(groups, list) or not 1 <= len(groups) <= 64
                or not all(type(g) in (str, int) and re.fullmatch(r"[1-9][0-9]{0,19}", str(g)) for g in groups)
                or not isinstance(secret, str) or not re.fullmatch(r"[0-9a-f]{64}", secret)
                or type(self.port) is not int or not 1024 <= self.port <= 65535):
            self.stats["invalid_config"] += 1
            return
        self._groups = frozenset(map(str, groups))
        self._key = bytes.fromhex(secret)

    @property
    def pending(self):
        return len(self._tasks)

    def submit(self, event):
        if self._closed or not self._key:
            return False
        try:
            if (event.get_platform_name() != "aiocqhttp"
                    or event.get_message_type().name != "GROUP_MESSAGE"):
                return False
            group = str(event.get_group_id())
            if group not in self._groups:
                return False
            sender, own = event.get_sender_id(), event.get_self_id()
            if (not sender or not own or str(sender) == str(own)
                    or not re.fullmatch(r"[1-9][0-9]{0,19}", str(sender))):
                return False
            number = event.message_obj.message_id
            if type(number) not in (int, str) or not re.fullmatch(r"[!-~]{1,126}", str(number)):
                return False
        except (AttributeError, TypeError, ValueError):
            return False
        if time.monotonic() < self._retry_at:
            self.stats["backoff"] += 1
            return False
        if self.pending >= 2:
            self.stats["dropped"] += 1
            return False
        task = asyncio.get_running_loop().create_task(
            self._deliver(event, group, str(number), str(sender)))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def _post(self, path, payload):
        loop = asyncio.get_running_loop()
        timeout = 1 if path == PERMIT else 6
        post = _Post(self.port, timeout)
        timer = loop.call_later(timeout, post.abort)
        try:
            result = await loop.run_in_executor(self._pool, post.send, self._key, path, payload)
            if post.aborted:
                raise TimeoutError
            return result
        finally:
            timer.cancel()
            post.abort()

    async def _deliver(self, event, group, number, sender):
        try:
            reply = await self._post(PERMIT, {"group": group, "challenge": secrets.token_hex(16)})
            if not reply or reply[0] in self._nonces:
                self.stats["denied"] += 1
                return
            nonce, run = reply
            self._nonces.append(nonce)
            text, images = _parts(event)
            if text is None:
                self.stats["oversize_text"] += 1
            if text and text.strip():
                await self._event(group, run, number + ":0", {"text": text}, sender)
            for index, image in enumerate(images, 1):
                packet = await asyncio.get_running_loop().run_in_executor(
                    self._pool, _image_packet, image, self._root)
                if "unavailable" in packet:
                    self.stats["unavailable"] += 1
                await self._event(group, run, f"{number}:{index}", packet, sender)
                del packet
        except (OSError, http.client.HTTPException):
            self._retry_at = time.monotonic() + 3
            self.stats["offline"] += 1
        except Exception:
            # Never send exceptions containing paths, event data or peer responses to the logger.
            self.stats["invalid"] += 1

    async def _event(self, group, run, segment, packet, sender):
        ok = await self._post(EVENT, {"group": group, "run": run, "id": segment,
                                      "sender": sender, **packet})
        self.stats["sent" if ok else "rejected"] += 1

    async def close(self):
        self._closed = True
        self._key = b""
        self._nonces.clear()
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.to_thread(self._pool.shutdown, wait=True, cancel_futures=True)
