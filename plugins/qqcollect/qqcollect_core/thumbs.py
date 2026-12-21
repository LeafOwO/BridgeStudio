"""缩略图生成：Pillow 惰性导入，失败不影响原图入库。"""
from __future__ import annotations

import os
import threading
from pathlib import Path

MAX_PIXELS = 16_000_000
MAX_SIDE = 480
_LOCK = threading.Lock()


def make_thumb(src: Path, dst: Path) -> bool:
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    try:
        from PIL import Image
    except ImportError:
        return False
    _LOCK.acquire()
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        previous = Image.MAX_IMAGE_PIXELS
        if previous is None or previous > MAX_PIXELS:
            Image.MAX_IMAGE_PIXELS = MAX_PIXELS
        try:
            with Image.open(src) as image:
                width, height = image.size
                if width <= 0 or height <= 0 or width * height > MAX_PIXELS:
                    return False
                if getattr(image, "n_frames", 1) != 1:
                    return False
                image.load()
                image.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
                if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
                    rgba = image.convert("RGBA")
                    canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                    canvas.paste(rgba, mask=rgba.split()[-1])
                    out = canvas
                else:
                    out = image.convert("RGB")
                out.save(tmp, "JPEG", quality=80, optimize=True)
            os.replace(tmp, dst)
            return True
        finally:
            Image.MAX_IMAGE_PIXELS = previous
    except Exception:
        return False
    finally:
        _LOCK.release()
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
