"""断点校验和发布记录。状态文件不保存下载网址。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path


def file_digest(path: Path, cancel=None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            if cancel is not None and cancel.is_set():
                return ""
            digest.update(chunk)
    return digest.hexdigest()


def strong_etag(response) -> str:
    value = response.headers.get("ETag") or ""
    return value if re.fullmatch(r'"[!#-~]{1,240}"', value) else ""


def resume(part: Path, url: str, maximum: int, cancel) -> tuple[int, str]:
    meta = part.with_suffix(".resume")
    if not part.is_file() or not meta.is_file() or meta.resolve() != meta:
        return 0, ""
    size = part.stat().st_size
    if not 0 < size < maximum or meta.stat().st_size > 2048:
        return 0, ""
    try:
        fields = json.loads(meta.read_bytes())
        if (isinstance(fields, dict) and fields.get("size") == size
                and fields.get("source") == hashlib.sha256(url.encode()).hexdigest()
                and re.fullmatch(r'"[!#-~]{1,240}"', fields.get("tag", ""))
                and fields.get("digest") and file_digest(part, cancel) == fields["digest"]):
            return size, fields["tag"]
    except (OSError, ValueError, TypeError):
        pass
    return 0, ""


def checkpoint(part: Path, url: str, tag: str, digest: str, size: int):
    if not tag or not size:
        return
    fields = dict(tag=tag, source=hashlib.sha256(url.encode()).hexdigest(), size=size, digest=digest)
    with tempfile.NamedTemporaryFile(dir=part.parent, delete=False) as temp:
        temp.write(json.dumps(fields).encode())
    try:
        os.replace(temp.name, part.with_suffix(".resume"))
    finally:
        Path(temp.name).unlink(missing_ok=True)


def recover(store, root: Path, file_pk=None) -> dict[int, Path]:
    """仅登记路径、文件标识、长度、内容及索引版本全部相符的成品。"""
    recovered = {}
    root = root.absolute()
    for row in store.publications(file_pk):
        pk, name = row["file_pk"], row["relative_name"]
        target = root / name
        try:
            if (not target.is_relative_to(root) or target.resolve() != target
                    or not target.is_file() or target.is_symlink()):
                store.forget_publication(pk, name)
                continue
            info = target.stat()
            record = store.group_file(pk)
            if (not record or json.dumps(store._file_version(record)) != row["version"]
                    or info.st_size != row["bytes"] or str(info.st_dev) != row["device"]
                    or str(info.st_ino) != row["inode"] or file_digest(target) != row["digest"]):
                store.forget_publication(pk, name)
                continue
            if store.set_group_file_downloaded(record, str(target), int(time.time())):
                recovered[pk] = target
        except (OSError, ValueError, RuntimeError):
            # 暂时不可读的记录留待下次核对，绝不覆盖或删除成品。
            continue
    return recovered
