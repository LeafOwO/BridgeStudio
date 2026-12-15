"""缩略图：sha1 命名、webp 生成、取回 URL。

只用标准库；Pillow 在函数内延迟 import——缺失时 `make_thumb` 返回
`ok=False, reason="pillow_missing"` 而不是抛异常，因为 `/scan` 与 `/styles`
在没有 Pillow 的机器上必须继续工作（缩略图退化为空串）。

输出路径一律经 `_resolve_within` 收在 state 根内。这里保留一份本地实现而
不 import `agentbridge.pathsafe`，是为了让 `intake_core` 能被独立 import
（测试与插件加载都不把 `py/` 放进 sys.path）。
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote

__all__ = ["sha1_file", "thumb_path", "make_thumb", "thumb_url", "pillow_image"]

MAX_EDGE = 640
WEBP_QUALITY = 78
WEBP_METHOD = 4
HASH_CHUNK = 1 << 20

# 缩略图：<state>/thumbs/<前2>/<sha1>.webp
_THUMB_REL = "thumbs/{bucket}/{digest}.webp"
_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
_REPLACE_DELAYS = (0.0, 0.05, 0.2, 0.5)  # 首次 + 3 次重试
_PIL_LOCK = threading.Lock()  # 回退导入期间串行化 sys.path 修改，避免并发请求互相踩踏


def pillow_image():
    r"""Import PIL.Image, bypassing a foreign-Python Pillow on PYTHONPATH.

    A PYTHONPATH shared by multiple interpreters may contain a Pillow built for
    another CPython ABI; the first import then fails on `_imaging`. Retry with
    this interpreter's site-packages in front.
    """
    try:
        from PIL import Image
        return Image
    except Exception as first:  # noqa: BLE001
        with _PIL_LOCK:
            try:
                from PIL import Image
                return Image
            except Exception:
                pass
            original = list(sys.path)
            try:
                import site
                for path in reversed([p for p in site.getsitepackages() if p]):
                    if path in sys.path:
                        sys.path.remove(path)
                    sys.path.insert(0, path)
                for name in [m for m in sys.modules if m == "PIL" or m.startswith("PIL.")]:
                    sys.modules.pop(name, None)
                from PIL import Image
                return Image
            except Exception:
                for name in [m for m in sys.modules if m == "PIL" or m.startswith("PIL.")]:
                    sys.modules.pop(name, None)
                raise first
            finally:
                sys.path[:] = original


# --------------------------------------------------------------------------- #
# 路径
# --------------------------------------------------------------------------- #

def _resolve_within(root: Path | str, raw: str | Path) -> Path | None:
    """把 `raw` 解析成绝对路径；落点不在 `root` 内返回 None。

    与 `agentbridge.pathsafe.resolve_within` 同语义：先 realpath（解符号链接，
    不存在也能算），相对路径按 `root` 展开，最后用 `is_relative_to` 判断。
    """
    root_n = Path(os.path.realpath(str(root)))
    candidate = Path(str(raw))
    if not candidate.is_absolute():
        candidate = root_n / candidate
    target = Path(os.path.realpath(str(candidate)))
    try:
        if target == root_n or target.is_relative_to(root_n):
            return target
    except ValueError:  # 不同盘符
        return None
    return None


def _state_root(state: Path | str) -> Path:
    """state 根的绝对形态；不做 mkdir（由写缩略图时按需创建）。"""
    if state is None or not str(state).strip():
        raise ValueError("bad_param")
    return Path(os.path.realpath(str(state)))


def _check_sha1(sha1: str) -> str:
    digest = (sha1 or "").strip().lower()
    if not _SHA1_RE.fullmatch(digest):
        raise ValueError("bad_param")
    return digest


# --------------------------------------------------------------------------- #
# sha1
# --------------------------------------------------------------------------- #

def sha1_file(path: Path) -> str:
    """整个文件的 sha1（小写 hex）。读失败抛 ValueError。"""
    digest = hashlib.sha1()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(HASH_CHUNK), b""):
                digest.update(chunk)
    except (OSError, TypeError, ValueError) as error:
        raise ValueError("read_failed:%s" % type(error).__name__) from error
    return digest.hexdigest()


# --------------------------------------------------------------------------- #
# 路径映射
# --------------------------------------------------------------------------- #

def thumb_path(state: Path, sha1: str) -> Path:
    """`<state>/thumbs/<前2>/<sha1>.webp`；越界或非法 sha1 抛 ValueError。"""
    digest = _check_sha1(sha1)
    root = _state_root(state)
    relative = _THUMB_REL.format(bucket=digest[:2], digest=digest)
    target = _resolve_within(root, relative)
    if target is None:
        raise ValueError("bad_param")
    return target


# --------------------------------------------------------------------------- #
# 生成
# --------------------------------------------------------------------------- #

def _replace_with_retry(src: Path, dest: Path) -> None:
    """os.replace + PermissionError 重试 3 次（50/200/500 ms）。"""
    last_error = None
    for delay in _REPLACE_DELAYS:
        if delay:
            time.sleep(delay)
        try:
            os.replace(str(src), str(dest))
            return
        except PermissionError as error:  # Windows 上目标被查看器占用时会命中
            last_error = error
    raise last_error if last_error is not None else OSError("replace_failed")


def _write_webp(image, dest: Path) -> None:
    """写临时文件 → fsync → 原子替换；失败时清掉临时文件。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(dest.parent), prefix=".%s-" % dest.stem[:8], suffix=".part")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        image.save(str(tmp), format="WEBP", quality=WEBP_QUALITY, method=WEBP_METHOD)
        try:
            with open(tmp, "rb") as handle:
                os.fsync(handle.fileno())
        except OSError:
            pass
        _replace_with_retry(tmp, dest)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _fit_mode(image):
    """WebP 支持 RGB/RGBA；调色板与灰度先归一，避免带透明图丢 alpha。"""
    if image.mode in ("RGB", "RGBA"):
        return image
    if image.mode in ("P", "PA", "LA") or "A" in image.mode or "transparency" in image.info:
        return image.convert("RGBA")
    return image.convert("RGB")


def _result(ok: bool, sha1: str, path: Path | None, size: int, reason: str = "") -> dict:
    out = {
        "ok": ok,
        "sha1": sha1,
        "path": str(path) if path is not None else "",
        "bytes": int(size),
    }
    if reason:
        out["reason"] = reason
    return out


def make_thumb(src: Path, state: Path) -> dict:
    """`src` → `<state>/thumbs/<前2>/<sha1>.webp`（最长边 640 / q78 / method 4）。

    返回 {'ok','sha1','path','bytes','reason'?}；已存在直接复用，不重复编码。
    永不抛异常：Pillow 缺失是 `reason="pillow_missing"`，源文件读不了是
    `reason="read_failed"`，编码失败是 `reason="thumb_failed:<类型>"`。
    """
    try:
        digest = sha1_file(src)
    except ValueError:
        return _result(False, "", None, 0, "read_failed")

    try:
        dest = thumb_path(state, digest)
    except ValueError:
        return _result(False, digest, None, 0, "bad_param")

    if dest.is_file():
        size = dest.stat().st_size
        if size > 0:
            return _result(True, digest, dest, size)

    try:
        Image = pillow_image()
    except Exception:  # noqa: BLE001
        return _result(False, digest, None, 0, "pillow_missing")

    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
    try:
        with Image.open(str(src)) as opened:
            frame = _fit_mode(opened)
            frame.thumbnail((MAX_EDGE, MAX_EDGE), resample)
            _write_webp(frame, dest)
    except Exception as error:  # noqa: BLE001 - 缩略图失败不能拖垮 /scan
        return _result(False, digest, None, 0, "thumb_failed:%s" % type(error).__name__)

    if not dest.is_file():
        return _result(False, digest, None, 0, "thumb_missing")
    return _result(True, digest, dest, dest.stat().st_size)


# --------------------------------------------------------------------------- #
# URL
# --------------------------------------------------------------------------- #

def thumb_url(sha1: str, token: str) -> str:
    """`/api/intake/thumb?h=<sha1>&t=<token>`；sha1 非法（含空串）返回空串。"""
    digest = (sha1 or "").strip().lower()
    if not _SHA1_RE.fullmatch(digest):
        return ""
    return "/api/intake/thumb?h=%s&t=%s" % (quote(digest, safe=""), quote(token or "", safe=""))
