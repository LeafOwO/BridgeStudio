"""Windows 当前用户 DPAPI 加解密（供 civitai_hub / annotations 共用）。

调用方提供绑定标签（例如 `civitai_hub:com` / `annotations:<base_url>`），
本文模块对标签取 SHA-256 作为附加熵，密文不能跨标签/跨用户移植。
非 Windows 平台统一抛 `OSError("DPAPI unavailable")`，不悄悄降级成明文。
"""
from __future__ import annotations

import ctypes
import hashlib
import os


class _Blob(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("data", ctypes.c_void_p)]


def _make(raw: bytes):
    buf = ctypes.create_string_buffer(raw)
    return _Blob(len(raw), ctypes.cast(buf, ctypes.c_void_p)), buf


def dpapi(value: bytes, label: str, decrypt: bool = False) -> bytes:
    """用当前 Windows 用户的 DPAPI 加/解密；`label` 绑定为附加熵。"""
    if os.name != "nt":
        raise OSError("DPAPI unavailable")
    source, source_buf = _make(bytes(value))
    entropy, entropy_buf = _make(hashlib.sha256(str(label).encode("utf-8")).digest())
    result = _Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    call = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    call.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                     ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_Blob)]
    call.restype = ctypes.c_int
    if not call(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 1,
                ctypes.byref(result)):
        raise OSError("DPAPI unavailable")
    try:
        return ctypes.string_at(result.data, result.length)
    finally:
        if result.data:
            ctypes.memset(result.data, 0, result.length)
            ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(result.data))
