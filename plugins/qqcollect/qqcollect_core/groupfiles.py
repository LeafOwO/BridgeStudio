"""QQ 群文件索引与下载（NapCat 扩展接口）。

只调用群文件列举与取链接接口，写入状态目录的 group_files/；不修改群文件。
"""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import os
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from . import qce, transfers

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
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        return default
    if isinstance(value, str):
        value = re.sub(r"\.0+$", "", value.strip())
        if not re.fullmatch(r"[+-]?[0-9]{1,20}", value):
            return default
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return result if -(1 << 63) <= result < (1 << 63) else default


def _ms(value) -> int:
    stamp = _as_int(value)
    if stamp <= 0:
        return 0
    if stamp < 100_000_000_000:
        return stamp * 1000
    return stamp


def safe_segment(name: str, fallback: str = "_") -> str:
    text = _BAD_CHARS.sub("_", str(name or "")).strip().rstrip(" .")
    text = re.sub(r"\s+", " ", text)
    if not text:
        text = fallback
    stem, ext = os.path.splitext(text)
    if len(stem) > 90:
        stem = stem[:90]
    if len(ext) > 20:
        ext = ext[:20]
    if stem.split(".", 1)[0].rstrip().upper() in _RESERVED:
        stem = "_" + stem
    return (stem + ext).rstrip(" .") or fallback


def _api(cfg: dict, action: str, params: dict, *, timeout: float = 60) -> dict | list | str:
    try:
        result = qce.onebot_call(cfg, action, params, timeout=timeout)
    except qce.CollectError:
        raise GroupFileError(f"OneBot {action} 请求失败，请检查服务和群访问权限") from None
    if action == "get_group_file_url" and isinstance(result, dict) and isinstance(result.get("data"), str):
        return result["data"]
    if isinstance(result, dict) and "data" in result and isinstance(result["data"], (dict, list)):
        return result["data"]
    return result


def _file_record(group_code: str, group_name: str, folder_id: str, folder_path: str,
                 raw: dict) -> dict | None:
    name = str(raw.get("file_name") or raw.get("name") or "").strip()
    size = raw.get("file_size") if raw.get("file_size") is not None else raw.get("size")
    if not name or len(name) > 500 or (size is not None and _as_int(size, -1) < 0):
        return None
    digest = str(raw.get("sha256") or raw.get("file_sha256") or "").lower()
    if digest and not re.fullmatch(r"[a-f0-9]{64}", digest):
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
        "size": _as_int(size),
        "size_known": size is not None,
        "sha256": digest,
        "uploader_qq": uploader_qq,
        "uploader_name": str(raw.get("uploader_name") or raw.get("nick") or "")[:128],
        "upload_time": _ms(raw.get("upload_time")),
        "modify_time": _ms(raw.get("modify_time")),
    }


def _list_folder(cfg: dict, group_code: str, folder_id: str, start: int = 0) -> dict:
    params = {"group_id": str(group_code), "file_count": FILE_COUNT}
    if start:
        params["start_index"] = start
    if folder_id:
        params["folder_id"] = str(folder_id)
        action = "get_group_files_by_folder"
    else:
        action = "get_group_root_files"
    data = _api(cfg, action, params, timeout=60)
    return data if isinstance(data, dict) else {}


def _directory(cfg, group_code, folder_id, cancel=None):
    """只使用上游明确给出的下一页起点。截断或游标异常不推断目录完整。"""
    files, folders = [], []
    start = total = pages = 0
    complete = True
    while True:
        if cancel is not None and cancel.is_set():
            complete = False
            break
        page = _list_folder(cfg, group_code, folder_id, start) if start else _list_folder(cfg, group_code, folder_id)
        pages += 1
        raw, subs = page.get("files"), page.get("folders")
        if not isinstance(raw, list) or not isinstance(subs, list):
            complete = False
            raw = raw if isinstance(raw, list) else []
            subs = subs if isinstance(subs, list) else []
        files.extend(raw)
        folders.extend(subs)
        if len(files) > MAX_GROUP_FILES or len(folders) > MAX_GROUP_FOLDERS:
            raise GroupFileError("群文件目录或文件数量超过上限")
        count = len(raw) + len(subs)
        if start and not count:
            complete = False
        declared = _as_int(page.get("total_count", 0), -1)
        if declared < 0 or (declared and total and declared != total):
            complete = False
        total = max(total, declared)
        end = str(page.get("is_end", "")).lower()
        more = str(page.get("has_more", "")).lower()
        next_index = _as_int(page.get("next_index"), -1)
        if (end not in ("", "true", "false", "1", "0") or more not in ("", "true", "false", "1", "0")
                or ("next_index" in page and next_index < 0)):
            complete = False
        explicit_end = end in ("true", "1") or more in ("false", "0")
        pending = (end in ("false", "0") or more in ("true", "1") or total > len(files) + len(folders)
                   or next_index > 0 or (count >= FILE_COUNT and not explicit_end))
        if not pending:
            break
        if (not complete or explicit_end or not count or next_index != start + count or pages >= 64):
            complete = False
            break
        start = next_index
    return files, folders, complete, pages


def scan_group(cfg: dict, store, group_code: str, group_name: str, *, depth: int = MAX_DEPTH,
               cancel: threading.Event | None = None, on_progress=None) -> dict:
    """网络读取期间不占用写锁，明确完整性后按群提交。"""
    batch = store.begin_group_scan(group_code)
    seen_folders = set()
    completed = set()
    entries = {}
    collisions = set()
    pages = 0
    partial = False

    def walk(folder_id, path, level):
        nonlocal partial, pages
        if level > depth or (cancel is not None and cancel.is_set()):
            partial = True
            return
        raw_files, folders, complete, count = _directory(cfg, group_code, folder_id, cancel)
        pages += count
        if complete:
            completed.add(folder_id)
        else:
            partial = True
        for raw in raw_files:
            if cancel is not None and cancel.is_set():
                return
            if len(entries) + len(collisions) >= MAX_GROUP_FILES:
                raise GroupFileError(f"群文件数量超过上限（{MAX_GROUP_FILES}）")
            record = _file_record(group_code, group_name, folder_id, path, raw) if isinstance(raw, dict) else None
            if not record:
                partial = True
                continue
            if not record["size_known"]:
                partial = True
            key = (path, record["name"], record["size"])
            if key in entries or key in collisions:
                partial = True
                entries.pop(key, None)
                collisions.add(key)
                continue
            entries[key] = record
        if callable(on_progress):
            on_progress(len(entries), 0)
        for sub in folders:
            if cancel is not None and cancel.is_set():
                return
            if not isinstance(sub, dict):
                partial = True
                continue
            sid = str(sub.get("folder_id") or sub.get("id") or "")
            name = str(sub.get("folder_name") or sub.get("name") or "")
            if not sid or not name or len(name) > 500 or "/" in name or sid in seen_folders:
                partial = True
                continue
            if len(seen_folders) >= MAX_GROUP_FOLDERS:
                raise GroupFileError(f"群文件目录数量超过上限（{MAX_GROUP_FOLDERS}）")
            seen_folders.add(sid)
            walk(sid, (path + "/" + name).strip("/"), level + 1)

    walk("", "", 1)
    complete = not partial and (cancel is None or not cancel.is_set())
    added = store.finish_group_scan(group_code, batch, entries.values(), complete=complete, cancel=cancel)
    return {"files": len(entries), "new": added or 0, "partial": not complete or added is None,
            "directories": len(completed), "pages": pages}


def _public_ip(ip) -> bool:
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global and not (ip.is_private or ip.is_loopback or ip.is_link_local
                                      or ip.is_multicast or ip.is_reserved or ip.is_unspecified))


def _download_parts(url: str):
    """严格校验上游给出的下载链接：HTTPS + 无凭据 + 默认端口 + 合法主机名。"""
    if (not isinstance(url, str) or not url or len(url) > 4096
            or any(ord(ch) < 33 or ord(ch) == 127 for ch in url)):
        raise GroupFileError("群文件下载链接为空或无效")
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        raise GroupFileError("群文件下载链接为空或无效") from None
    if parts.scheme.lower() != "https":
        raise GroupFileError("群文件下载链接必须使用 HTTPS")
    if parts.username is not None or parts.password is not None:
        raise GroupFileError("群文件下载链接不能包含凭据")
    if port not in (None, 443):
        raise GroupFileError("群文件下载端口不受支持")
    if parts.fragment:
        raise GroupFileError("群文件下载链接为空或无效")
    host = (parts.hostname or "").strip().lower()
    if not host or len(host) > 253:
        raise GroupFileError("群文件下载链接主机无效")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host) or ".." in host or "." not in host:
            raise GroupFileError("群文件下载链接主机无效") from None
    else:
        if not _public_ip(ip):
            raise GroupFileError("群文件下载地址指向内网或保留地址")
    return parts, host


def _resolve_download_ip(host: str) -> str:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        except OSError:
            raise GroupFileError("群文件下载域名无法解析") from None
        ips: list[str] = []
        for info in infos:
            try:
                addr_ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
            except ValueError:
                raise GroupFileError("群文件下载域名解析异常") from None
            if not _public_ip(addr_ip):
                raise GroupFileError("群文件下载地址解析到内网或保留地址")
            ips.append(str(addr_ip))
        if not ips:
            raise GroupFileError("群文件下载域名无法解析")
        return ips[0]
    if not _public_ip(ip):
        raise GroupFileError("群文件下载地址指向内网或保留地址")
    return str(ip)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """把连接固定到校验过的公网 IP，同时保留 SNI 与证书主机名校验。"""

    def __init__(self, host: str, ip: str, timeout: float):
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self._pinned_ip = ip

    def connect(self):
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise


@contextmanager
def _open_download(request: urllib.request.Request, timeout: float):
    url = getattr(request, "full_url", str(request))
    parts, host = _download_parts(url)
    ip = _resolve_download_ip(host)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    headers = {str(k): str(v) for k, v in (getattr(request, "header_items", lambda: [])() or [])}
    headers.pop("Host", None)
    headers.pop("host", None)
    conn = _PinnedHTTPSConnection(host, ip, timeout=timeout)
    try:
        sock_host = f"[{host}]" if ":" in host else host
        conn.request("GET", path, headers={"Host": sock_host, **headers})
        response = conn.getresponse()
        try:
            yield response
        finally:
            response.close()
    finally:
        conn.close()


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
    _download_parts(url)
    return url


def _refresh_ref(cfg: dict, store, record: dict) -> bool:
    """file_id 每次列举都会重新生成：只重列该文件所在目录并更新索引。"""
    try:
        files, _, complete, _ = _directory(cfg, str(record["group_code"]), str(record.get("folder_id") or ""))
        if not complete:
            return False
    except GroupFileError:
        return False
    matches = []
    for raw in files:
        if not isinstance(raw, dict):
            continue
        item = _file_record(record["group_code"], "", "", "", raw)
        if item and all(item[k] == record.get(k, default) for k, default in (
                ("name", ""), ("size", 0), ("sha256", ""), ("uploader_qq", ""), ("upload_time", 0), ("modify_time", 0))):
            matches.append(item)
    if len(matches) != 1 or not matches[0]["file_id"]:
        return False
    fid, busid = matches[0]["file_id"], matches[0]["busid"]
    if not store.update_group_file_ref(record, fid, busid):
        return False
    record.update(file_id=fid, busid=busid)
    return True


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


def _paths(dest_root: Path, record: dict) -> tuple[Path, Path]:
    root = dest_root.absolute()
    base = root / safe_segment(record.get("group_name") or record["group_code"])
    for part in str(record.get("folder_path") or "").split("/"):
        if part.strip():
            base /= safe_segment(part)
    if base.resolve() != base or not base.resolve().is_relative_to(root):
        raise GroupFileError("群文件目录不可用")
    base.mkdir(parents=True, exist_ok=True)
    target = base / safe_segment(record.get("name"), "file")
    # 引用变化时保留原断点并从头下载，避免把两个对象的内容接在一起。
    identity = tuple(record.get(k) for k in (
        "id", "group_code", "folder_path", "name", "size", "uploader_qq", "upload_time", "modify_time", "file_id", "sha256"))
    key = hashlib.sha256(repr(identity).encode()).hexdigest()
    part = base / (".bridge-" + key + ".part")
    if os.path.lexists(part) and (not part.is_file() or part.resolve() != part
                                 or part.is_symlink() or part.stat().st_nlink != 1):
        raise GroupFileError("临时文件不可用")
    return target, part


def _publish(part: Path, target: Path, store, record, root: Path, digest: str) -> Path:
    """仅创建新文件，目标被占用时换名。"""
    for index in range(1, 501):
        path = target if index == 1 else target.with_name(f"{target.stem} ({index}){target.suffix}")
        if os.path.lexists(path):
            continue
        relative = path.relative_to(root.absolute()).as_posix()
        if not store.prepare_publication(record, relative, digest, part.stat()):
            raise GroupFileError("索引已更新，请重新选择文件")
        try:
            if os.name == "nt":
                part.rename(path)  # Windows 的 rename 拒绝覆盖。
            else:
                os.link(part, path)
                part.unlink()
            return path
        except FileExistsError:
            store.forget_publication(record["id"], relative)
            continue
        except OSError:
            store.forget_publication(record["id"], relative)
            raise
    raise GroupFileError("同名文件过多，请整理下载目录")


def _response_bounds(response, pos: int, expected: int, cap: int) -> tuple[int, int | None]:
    status = getattr(response, "status", None) or response.getcode()
    length = response.headers.get("Content-Length")
    length = None if length is None else _as_int(length, -1)
    if status == 206:
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
        if not match or not pos:
            raise GroupFileError("续传响应无效")
        start, end, total = (_as_int(v, -1) for v in match.groups())
        if (start != pos or end < start or end + 1 != total or
                (length is not None and length != total - start)):
            raise GroupFileError("续传位置不匹配")
    elif status == 200:
        pos, total = 0, length
    else:
        raise GroupFileError(f"下载返回 HTTP {status}")
    if total is not None and (total < 0 or total > cap or (expected and total != expected)):
        raise GroupFileError("下载响应大小不匹配或超过上限")
    return pos, expected or total


def _receive(response, part: Path, pos: int, expected: int, cap: int, cancel, url, validator):
    pos, required = _response_bounds(response, pos, expected, cap)
    tag = transfers.strong_etag(response)
    if pos and (not validator or tag != validator):
        raise GroupFileError("文件标识变化，停止续传")
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise GroupFileError("下载编码不匹配")
    digest = hashlib.sha256()
    if pos:
        with part.open("rb") as previous:
            for block in iter(lambda: previous.read(1024 * 1024), b""):
                if cancel is not None and cancel.is_set():
                    raise DownloadCancelled()
                digest.update(block)
    part.with_suffix(".resume").unlink(missing_ok=True)
    try:
        with part.open("ab" if pos else "wb") as fh:
            while True:
                if cancel is not None and cancel.is_set():
                    raise DownloadCancelled()
                chunk = response.read(65536)
                if not chunk:
                    break
                if pos + len(chunk) > cap or (required is not None and pos + len(chunk) > required):
                    raise GroupFileError("群文件超过下载上限或声明大小")
                fh.write(chunk)
                digest.update(chunk)
                pos += len(chunk)
            fh.flush()
            os.fsync(fh.fileno())
        if cancel is not None and cancel.is_set():
            raise DownloadCancelled()
    except (DownloadCancelled, OSError, http.client.IncompleteRead):
        transfers.checkpoint(part, url, tag, digest.hexdigest(), pos)
        raise
    if required is None or pos != required:
        transfers.checkpoint(part, url, tag, digest.hexdigest(), pos)
        return None
    return digest.hexdigest()


def download_file(cfg: dict, store, record: dict, dest_root: Path, *,
                  cancel: threading.Event | None = None,
                  max_bytes: int = MAX_GROUP_FILE_BYTES) -> str:
    """下载到独立断点，验证完成后再发布。"""
    expected = _as_int(record.get("size"))
    cap = min(MAX_GROUP_FILE_BYTES, int(max_bytes))
    if cap <= 0 or expected > cap or expected < 0:
        raise GroupFileError(f"群文件超过下载上限（{cap} 字节）")
    recovered = transfers.recover(store, Path(dest_root), record["id"])
    if record["id"] in recovered:
        return str(recovered[record["id"]])
    last_err = "下载失败"
    for _ in range(3):
        if cancel is not None and cancel.is_set():
            raise DownloadCancelled()
        try:
            url = _resolve_url(cfg, store, record)
        except GroupFileError as exc:
            last_err = str(exc)
            continue
        target, part = _paths(Path(dest_root), record)
        pos, validator = transfers.resume(part, url, expected or cap, cancel)
        if cancel is not None and cancel.is_set():
            raise DownloadCancelled()
        headers = {"User-Agent": "BridgeStudio-qqcollect/1.0", "Accept": "*/*", "Accept-Encoding": "identity"}
        if pos:
            headers["If-Range"] = validator
            headers["Range"] = f"bytes={pos}-"
        req = urllib.request.Request(url, headers=headers)
        try:
            with _open_download(req, 60) as response:
                digest = _receive(response, part, pos, expected, cap, cancel, url, validator)
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code == 416 and pos:
                part.unlink(missing_ok=True)
            last_err = f"下载返回 HTTP {exc.code}"
            continue
        except (urllib.error.URLError, OSError, http.client.HTTPException, ssl.SSLError) as exc:
            last_err = "下载网络错误：" + type(exc).__name__
            continue
        except GroupFileError:
            part.unlink(missing_ok=True)
            raise
        if digest is None:
            last_err = "下载内容不完整"
            continue
        if cancel is not None and cancel.is_set():
            raise DownloadCancelled()
        if record.get("sha256") and digest != record["sha256"]:
            raise GroupFileError("文件 SHA-256 与索引不一致")
        path = _publish(part, target, store, record, Path(dest_root), digest)
        if not store.set_group_file_downloaded(record, str(path), int(time.time())):
            raise GroupFileError("文件已保存，但索引已变化，请重新扫描")
        return str(path)
    raise GroupFileError(last_err)
