"""QQ 群文件索引与下载（NapCat 扩展接口，迁移自本机 qq-group-files 项目）。

只调用群文件列举与取链接接口，写入状态目录的 group_files/；不修改群文件。
"""
from __future__ import annotations

import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import qce

MAX_DEPTH = 5
FILE_COUNT = 1000
MAX_GROUP_FOLDERS = 2000
MAX_GROUP_FILES = 20000
MAX_GROUP_FILE_BYTES = 2 * 1024 * 1024 * 1024
MAX_GROUP_DOWNLOAD_TOTAL = 8 * 1024 * 1024 * 1024
_QQ = re.compile(r"^[1-9][0-9]{0,19}$")
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | \
            {f"LPT{i}" for i in range(1, 10)}


class GroupFileError(Exception):
    """可读的群文件错误；不包含 token、URL 或完整响应正文。"""


class DownloadCancelled(Exception):
    pass


def _as_int(value, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _ms(value) -> int:
    stamp = _as_int(value)
    if 0 < stamp < 100_000_000_000:
        return stamp * 1000
    return stamp


def safe_segment(name: str, fallback: str = "_") -> str:
    text = _BAD_CHARS.sub("_", str(name or "")).strip().rstrip(".")
    text = re.sub(r"\s+", " ", text)
    if not text:
        text = fallback
    stem, ext = os.path.splitext(text)
    if len(stem) > 90:
        stem = stem[:90]
    if len(ext) > 20:
        ext = ext[:20]
    if stem.upper() in _RESERVED:
        stem = "_" + stem
    return stem + ext


def _api(cfg: dict, action: str, params: dict, *, timeout: float = 60) -> dict | list:
    try:
        result = qce.onebot_call(cfg, action, params, timeout=timeout)
    except qce.CollectError as exc:
        raise GroupFileError(str(exc)) from None
    if isinstance(result, dict) and "data" in result and isinstance(result["data"], (dict, list)):
        return result["data"]
    return result


def _file_record(group_code: str, group_name: str, folder_id: str, folder_path: str,
                 raw: dict) -> dict | None:
    name = str(raw.get("file_name") or raw.get("name") or "").strip()
    if not name:
        return None
    uploader = raw.get("uploader") if raw.get("uploader") is not None else raw.get("uploader_id")
    uploader_qq = str(uploader).strip() if isinstance(uploader, (int, str)) and not isinstance(uploader, bool) else ""
    if not _QQ.fullmatch(uploader_qq):
        uploader_qq = ""
    return {
        "group_code": str(group_code),
        "group_name": str(group_name or group_code),
        "folder_id": str(folder_id or ""),
        "folder_path": str(folder_path or "").strip("/"),
        "file_id": str(raw.get("file_id") or raw.get("id") or ""),
        "busid": _as_int(raw.get("busid")),
        "name": name[:500],
        "size": max(0, _as_int(raw.get("file_size") if raw.get("file_size") is not None else raw.get("size"))),
        "uploader_qq": uploader_qq,
        "uploader_name": str(raw.get("uploader_name") or raw.get("nick") or "")[:128],
        "upload_time": _ms(raw.get("upload_time")),
        "modify_time": _ms(raw.get("modify_time")),
    }


def _list_folder(cfg: dict, group_code: str, folder_id: str) -> dict:
    params = {"group_id": str(group_code), "file_count": FILE_COUNT}
    if folder_id:
        params["folder_id"] = str(folder_id)
        action = "get_group_files_by_folder"
    else:
        action = "get_group_root_files"
    data = _api(cfg, action, params, timeout=60)
    return data if isinstance(data, dict) else {}


def scan_group(cfg: dict, store, group_code: str, group_name: str, *, depth: int = MAX_DEPTH,
               cancel: threading.Event | None = None, on_progress=None) -> dict:
    """递归扫描一个群的群文件目录并 upsert 到本地索引。"""
    started_ms = int(time.time() * 1000)
    seen_folders: set[str] = set()
    files = 0
    new = 0
    truncated = False

    def walk(folder_id: str, folder_path: str, level: int) -> None:
        nonlocal files, new, truncated
        if level > depth or (cancel is not None and cancel.is_set()):
            return
        if len(seen_folders) >= MAX_GROUP_FOLDERS:
            raise GroupFileError(f"群文件目录数量超过上限（{MAX_GROUP_FOLDERS}）")
        data = _list_folder(cfg, group_code, folder_id)
        raw_files = data.get("files") or []
        if len(raw_files) >= FILE_COUNT:
            truncated = True
        for raw in raw_files:
            if cancel is not None and cancel.is_set():
                return
            if not isinstance(raw, dict):
                continue
            if files >= MAX_GROUP_FILES:
                raise GroupFileError(f"群文件数量超过上限（{MAX_GROUP_FILES}）")
            record = _file_record(group_code, group_name, folder_id, folder_path, raw)
            if record is None:
                continue
            if store.upsert_group_file(record):
                new += 1
            files += 1
        if callable(on_progress):
            on_progress(files, new)
        for sub in data.get("folders") or []:
            if cancel is not None and cancel.is_set():
                return
            if not isinstance(sub, dict):
                continue
            sid = str(sub.get("folder_id") or sub.get("id") or "")
            sname = str(sub.get("folder_name") or sub.get("name") or "")
            if not sid or sid in seen_folders:
                continue
            seen_folders.add(sid)
            sub_path = (folder_path + "/" + sname).strip("/") if folder_path else sname.strip("/")
            walk(sid, sub_path, level + 1)

    walk("", "", 1)
    if (cancel is None or not cancel.is_set()) and not truncated:
        store.mark_group_files_gone(group_code, started_ms)
    return {"files": files, "new": new}


def _file_url(cfg: dict, record: dict) -> str:
    data = _api(cfg, "get_group_file_url", {
        "group_id": str(record["group_code"]), "file_id": str(record.get("file_id") or ""),
        "busid": _as_int(record.get("busid")),
    }, timeout=30)
    url = ""
    if isinstance(data, dict):
        url = str(data.get("url") or data.get("file_url") or "")
    elif isinstance(data, str):
        url = data
    if not url.lower().startswith(("http://", "https://")):
        raise GroupFileError("群文件下载链接为空或无效")
    return url


def _refresh_ref(cfg: dict, store, record: dict) -> bool:
    """file_id 每次列举都会重新生成：只重列该文件所在目录并更新索引。"""
    try:
        data = _list_folder(cfg, str(record["group_code"]), str(record.get("folder_id") or ""))
    except GroupFileError:
        return False
    size = _as_int(record.get("size"))
    for cand in data.get("files") or []:
        if not isinstance(cand, dict):
            continue
        if str(cand.get("file_name") or cand.get("name") or "") != record.get("name"):
            continue
        csize = _as_int(cand.get("file_size") if cand.get("file_size") is not None else cand.get("size"))
        if size and csize and csize != size:
            continue
        fid = str(cand.get("file_id") or cand.get("id") or "")
        if not fid:
            continue
        busid = _as_int(cand.get("busid"))
        record["file_id"] = fid
        record["busid"] = busid
        store.update_group_file_ref(record["id"], fid, busid)
        return True
    return False


def _resolve_url(cfg: dict, store, record: dict) -> str:
    last = ""
    for _ in range(2):
        if record.get("file_id"):
            try:
                return _file_url(cfg, record)
            except GroupFileError as exc:
                last = str(exc)
        if not _refresh_ref(cfg, store, record):
            break
    if last:
        raise GroupFileError("无法获取群文件下载链接：" + last[:160])
    raise GroupFileError("无法获取群文件下载链接（文件可能已失效）")


def _target_path(dest_root: Path, record: dict) -> Path:
    base = dest_root / safe_segment(record.get("group_name") or record["group_code"], str(record["group_code"]))
    for part in str(record.get("folder_path") or "").split("/"):
        part = part.strip()
        if part:
            base = base / safe_segment(part)
    name = safe_segment(record.get("name"), "file")
    stem, ext = os.path.splitext(name)
    cand = base / name
    size = _as_int(record.get("size"))
    if size and cand.exists() and cand.stat().st_size == size:
        return cand
    i = 2
    while cand.exists():
        cand = base / f"{stem} ({i}){ext}"
        i += 1
        if i > 500:
            break
    return cand


def download_file(cfg: dict, store, record: dict, dest_root: Path, *,
                  cancel: threading.Event | None = None,
                  max_bytes: int = MAX_GROUP_FILE_BYTES) -> str:
    """下载一个群文件到状态目录（有大小上限、断点续传、链接过期换新、file_id 过期重列）。"""
    dest_root = Path(dest_root)
    expected = _as_int(record.get("size"))
    cap = max(1, min(MAX_GROUP_FILE_BYTES, int(max_bytes)))
    if expected > cap:
        raise GroupFileError(f"群文件超过下载上限（{cap} 字节）")
    target = _target_path(dest_root, record)
    if target.exists() and expected and target.stat().st_size == expected:
        store.set_group_file_downloaded(record["id"], str(target), int(time.time()))
        return str(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    last_err = "下载失败"
    for attempt in range(3):
        if cancel is not None and cancel.is_set():
            raise DownloadCancelled()
        try:
            url = _resolve_url(cfg, store, record)
        except GroupFileError as exc:
            last_err = str(exc)
            continue
        pos = part.stat().st_size if part.is_file() else 0
        if pos > cap or (expected and pos > expected):
            try:
                part.unlink()
            except OSError:
                pass
            pos = 0
        headers = {"User-Agent": "BridgeStudio-qqcollect/1.0", "Accept": "*/*"}
        if pos:
            headers["Range"] = f"bytes={pos}-"
        req = urllib.request.Request(url, headers=headers)
        try:
            with qce.open_direct(req, 60) as response:
                status = getattr(response, "status", None) or response.getcode()
                if status == 416:
                    if expected and part.is_file() and part.stat().st_size == expected:
                        part.replace(target)
                        store.set_group_file_downloaded(record["id"], str(target), int(time.time()))
                        return str(target)
                    last_err = "断点续传失败（HTTP 416）"
                    continue
                mode = "ab" if (pos and status == 206) else "wb"
                if mode == "wb":
                    pos = 0
                total = pos
                with part.open(mode) as fh:
                    while True:
                        if cancel is not None and cancel.is_set():
                            raise DownloadCancelled()
                        chunk = response.read(65536)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > cap or (expected and total > expected):
                            raise GroupFileError(f"群文件超过下载上限（{cap} 字节）")
                        fh.write(chunk)
            got = part.stat().st_size if part.is_file() else 0
            if expected and got != expected:
                last_err = f"下载大小不一致（{got}/{expected}）"
                if got > expected or got > cap:
                    try:
                        part.unlink()
                    except OSError:
                        pass
                continue
            if got > cap or (got <= 0 and expected):
                last_err = "下载内容为空或超过上限"
                try:
                    part.unlink()
                except OSError:
                    pass
                continue
            part.replace(target)
            store.set_group_file_downloaded(record["id"], str(target), int(time.time()))
            return str(target)
        except DownloadCancelled:
            raise
        except GroupFileError:
            try:
                if part.exists():
                    part.unlink()
            except OSError:
                pass
            raise
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except Exception:  # noqa: BLE001
                pass
            last_err = f"下载返回 HTTP {exc.code}"
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            last_err = "下载网络错误：" + type(exc).__name__
    raise GroupFileError(last_err)
