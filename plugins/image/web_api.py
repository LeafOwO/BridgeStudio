"""HTTP adapters for image; the host owns access checks and legacy URLs."""
from __future__ import annotations

import base64
import binascii
import os
import re
from pathlib import Path
import tempfile

from agentbridge import config
from agentbridge.comfy import ComfyClient


def api_upload(web, q, body):
    """手机端把图片塞给 ComfyUI 的 input 目录（base64 进来，落临时文件再走上传）。

    浏览器里选的文件没有「本地路径」这个概念，所以只能走字节流。返回的 `ref`
    就是能填进 LoadImage.image 的字符串，前端直接写回字段值。
    """
    raw_name = str(body.get("filename") or "upload.png").replace("\\", "/")
    name = raw_name.rsplit("/", 1)[-1].strip()
    if not name or name in (".", "..") or len(name) > 120 or name.endswith((".", " ")):
        return web.err("bad_param", "文件名不合法（或过长）")
    if any(ord(ch) < 32 for ch in name) or any(ch in '<>:"|?*' for ch in name):
        return web.err("bad_param", "文件名里有非法字符")
    if re.fullmatch(r"(?i)(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", name):
        return web.err("bad_param", "文件名使用了 Windows 保留名")
    data = body.get("data") or ""
    if not data or not isinstance(data, str):
        return web.err("bad_param", "缺少 data（base64 编码的文件内容）")
    if data.startswith("data:"):
        data = data.split(",", 1)[-1]
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return web.err("bad_param", "data 不是合法的 base64")
    if not raw:
        return web.err("bad_param", "文件是空的")
    if len(raw) > web.max_body:
        return web.err("bad_param", f"文件太大（上限 {web.max_body // 1024 // 1024} MB）", status=413)
    suffix = Path(name).suffix.lower()
    if suffix not in web.image_ext | {".tif", ".tiff"}:
        return web.err("bad_param", f"不支持的图片格式：{suffix or '（无后缀）'}")
    if not _looks_like_image(raw):
        return web.err("bad_param", "内容不像图片（文件头对不上）")

    tmpdir = config.state_dir("tmp")
    fd, tmp_name = tempfile.mkstemp(prefix="ab-upload-", suffix=suffix, dir=str(tmpdir))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        # 临时文件名随机、目标文件名保留用户原意，避免并发同名互相覆盖
        res = web.upstream(
            lambda: ComfyClient(timeout=web.timeout).upload_image(
                tmp, filename=name, overwrite=False
            )
        )
    except OSError:
        return web.err("bad_param", "写临时文件失败")
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    res["original_name"] = name
    return web.ok(res)


def _looks_like_image(data: bytes) -> bool:
    """按文件头判断是不是图片，挡住「改成 .png 的任意字节」。"""
    return (
        data.startswith(b"\x89PNG\r\n\x1a\n")
        or data.startswith(b"\xff\xd8\xff")
        or data.startswith((b"GIF87a", b"GIF89a"))
        or data.startswith(b"BM")
        or data.startswith((b"II*\x00", b"MM\x00*"))
        or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
    )


HANDLERS = {
    'api_upload': api_upload,
}
