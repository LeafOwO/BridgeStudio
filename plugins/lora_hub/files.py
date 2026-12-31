"""Safe, offline LoRA safetensors inspection and staged installation.

This module deliberately owns no index and does not contact ComfyUI or any
external service.  It only validates local files, stages bounded uploads, and
publishes a completed file without replacing an existing path.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import shutil
from pathlib import Path, PurePosixPath
import re
import secrets
import stat
import struct
import tempfile
import threading
import time
from typing import Callable

from agentbridge.output import CliError
from . import metadata


MAX_STAGING = 8 * 1024 ** 3
MAX_ITEM = 4 * 1024 ** 3
MAX_CHUNK = 3 * 1024 ** 2
MAX_SESSIONS = 2
UPLOAD_TTL = 30 * 60
MAX_HEADER = 16 * 1024 * 1024
READ_CHUNK = 1024 * 1024
MAX_TENSORS = 1_000_000

_CHECK = Callable[[], object]

# Safetensors dtypes accepted by current files.  The byte width is used to
# verify every tensor range against its declared shape, not to decode tensors.
_DTYPE_BYTES = {
    "BOOL": 1,
    "U8": 1,
    "I8": 1,
    "F8_E4M3": 1,
    "F8_E5M2": 1,
    "I16": 2,
    "U16": 2,
    "F16": 2,
    "BF16": 2,
    "I32": 4,
    "U32": 4,
    "F32": 4,
    "I64": 8,
    "U64": 8,
    "F64": 8,
}

_ADAPTER_SUFFIXES = (
    ".lora_down.weight",
    ".lora_up.weight",
    ".lokr_w1",
    ".lokr_w2",
    ".lokr_w1_a",
    ".lokr_w1_b",
    ".lokr_w2_a",
    ".lokr_w2_b",
    ".hada_w1_a",
    ".hada_w1_b",
    ".hada_w2_a",
    ".hada_w2_b",
    ".dora_scale",
    ".alpha",
    ".weight",
)
_ADAPTER_PREFIXES = (
    "lora_",
    "loha_",
    "lycoris_",
    "lokr_",
    "hada_",
    "ia3_",
    "dora_",
)
_RESERVED = {"con", "prn", "aux", "nul", "conin$", "conout$"}
_RESERVED.update(prefix + n for prefix in ("com", "lpt") for n in "0123456789¹²³")


def _fail(code: str, message: str, data=None) -> None:
    raise CliError(code, message, data=data) from None


def _call_check(check: _CHECK | None) -> None:
    if check is None:
        return
    if not callable(check):
        _fail("bad_param", "check 必须是无参可调用对象")
    try:
        result = check()
    except CliError as exc:
        code = exc.code if exc.code in ("forbidden", "busy", "stale", "missing") else "stale"
        raise CliError(code, "校验状态失效") from None
    except Exception:  # The caller's lifecycle guard may include private paths.
        raise CliError("stale", "校验状态失效") from None
    if result is False:
        _fail("stale", "校验状态已失效")


def _check_text(value, label: str) -> str:
    if not isinstance(value, str) or not value:
        _fail("bad_param", f"{label} 不能为空")
    if re.search(r'[\x00-\x1f\x7f-\x9f\ud800-\udfff<>:"|?*\\]', value):
        _fail("bad_param", f"{label} 不是安全相对名")
    parts = value.split("/")
    if len(parts) > 128 or any(not part or part in (".", "..") for part in parts):
        _fail("bad_param", f"{label} 含空段、点段或层级过深")
    for part in parts:
        if len(part) > 255 or part[-1] in " .":
            _fail("bad_param", f"{label} 过长或含尾空格、点")
        if part.split(".", 1)[0].rstrip().lower() in _RESERVED:
            _fail("bad_param", f"{label} 含 Windows 保留名")
    return value


def _safe_rel(value, label: str, *, allow_empty: bool = False) -> str:
    if allow_empty and value == "":
        return ""
    return _check_text(value, label)


def _reparse(info: os.stat_result) -> bool:
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & flag)


def _is_reparse(path: Path) -> bool:
    try:
        return _reparse(path.lstat())
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        _fail("forbidden", "无法核验路径")


def _check_existing_components(path: Path) -> None:
    """Reject symlink/junction/reparse components without resolving them."""
    path = Path(path)
    if path.anchor:
        current = Path(path.anchor)
        parts = path.parts[1:]
    else:
        current = Path()
        parts = path.parts
    for part in parts:
        current = current / part
        if _is_reparse(current):
            _fail("bad_param", "路径含 symlink/junction/reparse")


def _plain_file(path: Path) -> os.stat_result:
    path = Path(path)
    _check_existing_components(path.parent)
    try:
        info = path.lstat()
    except FileNotFoundError:
        _fail("missing", "文件不存在")
    except OSError:
        _fail("forbidden", "无法读取文件")
    if _reparse(info) or not stat.S_ISREG(info.st_mode):
        _fail("bad_param", "只允许普通文件")
    return info


def _same_file(before, after, *, staged=False, same_source=True):
    # On Windows lstat and fstat can report different timestamp precision.
    changed = same_source and (before.st_mtime_ns != after.st_mtime_ns
                               or before.st_ctime_ns != after.st_ctime_ns)
    if (_reparse(after) or not stat.S_ISREG(after.st_mode) or not os.path.samestat(before, after)
            or before.st_size != after.st_size or changed or (staged and after.st_nlink != 1)):
        _fail("stale", "文件在校验期间发生变化")


def _part(item):
    info = _plain_file(item["path"])
    if (not os.path.samestat(item["identity"], info) or info.st_nlink != 1
            or info.st_size != item["offset"]):
        _fail("stale", "暂存文件已更换或大小不符")
    return info


def _pairs_hook(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            _fail("bad_param", "safetensors header 含重复键")
        obj[key] = value
    return obj


def _adapter_key(key: str) -> bool:
    lower = key.lower()
    if lower.startswith(_ADAPTER_PREFIXES) and lower.endswith(_ADAPTER_SUFFIXES):
        return True
    # Match complete adapter components instead of fragments of unrelated names.
    return bool(re.search(r"(?:^|\.)(?:lora_(?:a|b|down|up)(?:\.[^.]+)?\.weight|"
                          r"lokr_w[12](?:_[ab])?|hada_w[12]_[ab]|dora_scale|ia3(?:\.weight)?)\Z", lower))


def _shape_bytes(shape, dtype: str) -> int:
    if not isinstance(shape, list) or any(type(dim) is not int or dim < 0 for dim in shape):
        _fail("bad_param", "tensor shape 不合法")
    count = 1
    for dim in shape:
        count *= dim
        if count > MAX_ITEM:
            _fail("bad_param", "tensor shape 过大")
    return count * _DTYPE_BYTES[dtype]


def _validate_header(raw: bytes, total_size: int, name: str) -> dict:
    if len(raw) < 8:
        _fail("bad_param", "safetensors 文件缺少 header 长度")
    header_size = struct.unpack("<Q", raw[:8])[0]
    if header_size <= 0 or header_size > MAX_HEADER or header_size > total_size - 8:
        _fail("bad_param", "safetensors header 超出限制")
    header_raw = raw[8:8 + header_size]
    try:
        header = json.loads(header_raw.decode("utf-8"), object_pairs_hook=_pairs_hook)
    except CliError:
        raise
    except (ValueError, RecursionError):
        _fail("bad_param", "safetensors header 无效")
    if not isinstance(header, dict):
        _fail("bad_param", "safetensors header 必须是对象")

    payload_size = total_size - 8 - header_size
    ranges = []
    adapter_keys = []
    for key, tensor in header.items():
        if key == "__metadata__":
            if not isinstance(tensor, dict) or not all(isinstance(v, str) for v in tensor.values()):
                _fail("bad_param", "__metadata__ 必须是字符串映射")
            continue
        if not isinstance(key, str) or not isinstance(tensor, dict):
            _fail("bad_param", "tensor header 不合法")
        if len(ranges) >= MAX_TENSORS:
            _fail("bad_param", "tensor 数量超出限制")
        dtype = tensor.get("dtype")
        if not isinstance(dtype, str) or dtype not in _DTYPE_BYTES:
            _fail("bad_param", "不支持的 tensor dtype")
        offsets = tensor.get("data_offsets")
        if (not isinstance(offsets, list) or len(offsets) != 2
                or any(type(x) is not int for x in offsets)):
            _fail("bad_param", "tensor data_offsets 不合法")
        start, end = offsets
        if start < 0 or end < start or end > payload_size:
            _fail("bad_param", "tensor data_offsets 越界")
        expected = _shape_bytes(tensor.get("shape"), dtype)
        if end - start != expected:
            _fail("bad_param", "tensor 大小与 shape/dtype 不一致")
        ranges.append((start, end, key))
        # Short fp8 names require an A/B pair for the same module. Scale and
        # diff tensors alone do not establish that a file contains a LoRA.
        prefix, _, suffix = key.rpartition(".")
        if _adapter_key(key) or (prefix and suffix in ("a", "b", "a_scale", "b_scale")
                                 and prefix + ".a" in header and prefix + ".b" in header):
            adapter_keys.append(key)

    if not adapter_keys:
        _fail("bad_param", "未发现合法 LoRA/LoHa/Lycoris tensor")
    cursor = 0
    for start, end, _ in sorted(ranges):
        if start != cursor:
            _fail("bad_param", "tensor data_offsets 重叠或不连续")
        cursor = end
    if cursor != payload_size or not cursor:
        _fail("bad_param", "tensor 数据区为空或存在未声明数据")
    return {"header_size": header_size, "tensors": len(ranges), "adapter_tensors": len(adapter_keys),
            "fields": metadata.header_fields(header.get("__metadata__", {}), name)}


def _read_header(stream, size, name):
    prefix = stream.read(8)
    length = int.from_bytes(prefix, "little")
    if len(prefix) != 8 or not 0 < length <= min(MAX_HEADER, size - 8):
        _fail("bad_param", "safetensors header 超出限制")
    raw = prefix + stream.read(length)
    if len(raw) != length + 8:
        _fail("stale", "文件在校验期间发生变化")
    return raw, _validate_header(raw, size, name)


def cached_fields(path: Path):
    """Update old catalog entries without rehashing gigabytes of unchanged weights."""
    info = _plain_file(path)
    with path.open("rb") as stream:
        _, details = _read_header(stream, info.st_size, path.name)
    _same_file(info, _plain_file(path))
    return details["fields"]


def _inspect_path(path: Path, check: _CHECK | None, *, part=None) -> dict:
    """Use the same bounded parser for an installed model or a tracked part."""
    _call_check(check)
    info = _plain_file(path) if part is None else _part(part)
    if not 8 < info.st_size <= MAX_ITEM:
        _fail("bad_param", "文件大小超出限制")
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            _same_file(info, opened, staged=part is not None, same_source=False)
            raw, details = _read_header(stream, info.st_size, part["name"] if part else path.name)
            digest.update(raw)
            remaining = info.st_size - len(raw)
            while remaining:
                _call_check(check)
                block = stream.read(min(remaining, READ_CHUNK))
                if not block:
                    _fail("stale", "文件在校验期间发生变化")
                digest.update(block)
                remaining -= len(block)
            _call_check(check)
            _same_file(opened, os.fstat(stream.fileno()), staged=part is not None)
    except PermissionError:
        _fail("forbidden", "无法读取文件")
    except OSError:
        _fail("missing", "读取文件失败")
    _same_file(info, _plain_file(path), staged=part is not None)
    return {"id": digest.hexdigest(), "size": info.st_size, **details}


def inspect_file(path: Path, check: _CHECK | None) -> dict:
    """Public validator for an installed .safetensors file."""
    path = Path(path)
    _safe_rel(path.name, "name")
    if path.suffix.lower() != ".safetensors":
        _fail("bad_param", "只允许 .safetensors 文件")
    return _inspect_path(path, check)


def scan(root: Path, check: _CHECK | None) -> list[dict]:
    """Scan safetensors files and validate every result through inspect_file."""
    _call_check(check)
    root = Path(root)
    _check_existing_components(root)
    try:
        if not root.exists():
            _fail("missing", "LoRA 根目录不存在")
        if _is_reparse(root) or not root.is_dir():
            _fail("bad_param", "LoRA 根目录不是普通目录")
    except OSError:
        _fail("forbidden", "无法读取 LoRA 根目录")

    def failed(_error):
        _fail("forbidden", "无法遍历 LoRA 目录")

    result = []
    for current, dirs, names in os.walk(root, topdown=True, onerror=failed, followlinks=False):
        _call_check(check)
        current_path = Path(current)
        _check_existing_components(current_path)
        for name in list(dirs):
            child = current_path / name
            if _is_reparse(child):
                _fail("bad_param", "扫描拒绝 symlink/junction/reparse 目录")
        dirs[:] = sorted(dirs)
        for name in sorted(names):
            path = current_path / name
            if _is_reparse(path):
                _fail("bad_param", "扫描拒绝 symlink/junction/reparse 文件")
            if path.suffix.lower() != ".safetensors":
                continue
            rel = _safe_rel(path.relative_to(root).as_posix(), "rel")
            result.append({"rel": rel, **inspect_file(path, check)})
    return sorted(result, key=lambda row: row["rel"])


def save_companions(model, info, match, details, check):
    """Publish LoRA Manager sidecars independently, preserving existing files."""
    outputs = {}
    base = details.get('base_model', '')
    words = details.get('words', [])
    if source := match.get('source'):
        # Manager imports a version only when it can locate its primary file.
        primary = dict(name=model.name, primary=True, sizeKB=info['size'] / 1024,
                       hashes={'SHA256': info['id'].upper()})
        data = dict(modelId=source['model_id'], id=source['version_id'], baseModel=base,
                    model=dict(name=source['title'], tags=source['tags']), trainedWords=words, files=[primary])
        outputs['.civitai.info'] = json.dumps(data, ensure_ascii=False, indent=2).encode()
    elif words:
        # A partial .metadata.json makes Manager skip the model during discovery.
        data = dict(file_name=model.stem, model_name=details.get('model_name') or model.stem,
                    file_path=model.as_posix(), size=info['size'], modified=time.time(), sha256=info['id'],
                    base_model=base, preview_url='', from_civitai=False, civitai={'trainedWords': words})
        outputs['.metadata.json'] = json.dumps(data, ensure_ascii=False, indent=2).encode()
    if match.get('image'):
        outputs['.preview.webp'] = base64.b64decode(match['image'].split(',', 1)[1], validate=True)
    warnings = []
    for suffix, content in outputs.items():
        check()
        target = model.with_suffix(suffix)
        temp = None
        try:
            _check_existing_components(target.parent)
            with tempfile.NamedTemporaryFile(dir=target.parent, suffix='.part', delete=False) as stream:
                temp = Path(stream.name)
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            check()
            _check_existing_components(target.parent)
            if os.name == 'nt':
                os.rename(temp, target)  # Windows rename refuses an existing destination.
            else:
                os.link(temp, target)
        except FileExistsError:
            warnings.append(f'{suffix} 已存在，已保留原文件')
        except OSError:
            warnings.append(f'{suffix} 写入失败，请检查目录权限和磁盘空间')
        finally:
            try:
                if temp is not None:
                    temp.unlink(missing_ok=True)
            except OSError:
                warnings.append(f'{suffix} 临时文件清理失败')
    return warnings


class Uploads:
    """Bounded upload sessions with non-overwriting publication."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self._lock = threading.RLock()
        self._uploads = {}
        self._reserved = 0
        self._retired = False

    def _alive(self) -> None:
        if self._retired:
            _fail("stale", "上传管理器已退役")

    def _guard(self, item, check=None):
        self._alive()
        _call_check(check)
        self._alive()
        if time.monotonic() >= item["expires"] or self._uploads.get(item["upload"]) is not item:
            _fail("stale", "上传已取消或过期")

    def _discard(self, upload):
        item = self._uploads.pop(upload)
        self._reserved -= item["size"]
        try:
            # Never remove an unrelated replacement, even during expiry cleanup.
            if os.path.samestat(item["identity"], _plain_file(item["path"])):
                item["path"].unlink()
        except (OSError, CliError):
            pass

    def _prune(self) -> None:
        now = time.monotonic()
        for key, item in list(self._uploads.items()):
            if self._retired or item["expires"] <= now:
                self._discard(key)

    def _get(self, upload: str) -> dict:
        if not isinstance(upload, str) or not upload:
            _fail("bad_param", "upload 不合法")
        with self._lock:
            self._prune()
            item = self._uploads.get(upload)
            if item is None:
                _fail("stale", "upload 不存在或已过期")
            return item

    def begin(self, name: str, size: int) -> dict:
        self._alive()
        name = _safe_rel(name, "name")
        if PurePosixPath(name).suffix.lower() != ".safetensors":
            _fail("bad_param", "name 必须以 .safetensors 结尾")
        if type(size) is not int or size <= 8 or size > MAX_ITEM:
            _fail("bad_param", "单个上传大小超出限制")
        with self._lock:
            self._alive()
            self._prune()
            if len(self._uploads) >= MAX_SESSIONS or self._reserved + size > MAX_STAGING:
                _fail("busy", "暂存会话或总量已达上限")
            _check_existing_components(self.root)
            try:
                self.root.mkdir(parents=True, exist_ok=True)
                _check_existing_components(self.root)
                upload = secrets.token_urlsafe(18)
                path = self.root / f".upload-{upload}.part"
                self._alive()
                with path.open("xb") as stream:
                    identity = os.fstat(stream.fileno())
            except FileExistsError:
                _fail("busy", "上传标识冲突")
            except PermissionError:
                _fail("forbidden", "无法创建暂存文件")
            except OSError:
                _fail("bad_param", "无法创建暂存目录")
            self._uploads[upload] = {
                "identity": identity,
                "upload": upload,
                "name": name,
                "size": size,
                "offset": 0,
                "path": path,
                "expires": time.monotonic() + UPLOAD_TTL,
                "sha": None,
                "finished": False,
            }
            self._reserved += size
            return {"upload": upload}

    def chunk(self, upload: str, offset: int, data: str) -> dict:
        self._alive()
        if type(offset) is not int or offset < 0:
            _fail("bad_param", "offset 不合法")
        if not isinstance(data, str) or not data or len(data) > 4 * ((MAX_CHUNK + 2) // 3):
            _fail("bad_param", "每块须为非空纯 base64，解码后最多 3 MiB")
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            _fail("bad_param", "data 不是纯 base64")
        if not 0 < len(raw) <= MAX_CHUNK:
            _fail("bad_param", "分块大小超出限制")
        with self._lock:
            self._alive()
            item = self._get(upload)
            if item["finished"]:
                _fail("stale", "upload 已完成")
            if offset != item["offset"]:
                _fail("bad_param", "offset 不匹配")
            if offset + len(raw) > item["size"]:
                _fail("bad_param", "chunk 超出声明大小")
            before = _part(item)
            try:
                # r+b never creates a missing part. Check the open handle before writing.
                with item["path"].open("r+b") as stream:
                    _same_file(before, os.fstat(stream.fileno()), staged=True, same_source=False)
                    _same_file(before, _part(item), staged=True)
                    stream.seek(offset)
                    self._guard(item)
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
            except PermissionError:
                _fail("forbidden", "无法写入暂存文件")
            except OSError:
                _fail("busy", "写入暂存文件失败")
            item["offset"] += len(raw)
            self._guard(item)
            return {"offset": item["offset"]}

    def finish(self, upload: str, check: _CHECK | None) -> dict:
        self._alive()
        with self._lock:
            self._alive()
            item = self._get(upload)
            if item["offset"] != item["size"]:
                _fail("bad_param", "上传尚未完成")
            result = _inspect_path(item["path"], lambda: self._guard(item, check), part=item)
            if result["size"] != item["size"] or (item["finished"] and result["id"] != item["sha"]):
                _fail("stale", "暂存文件发生变化")
            self._guard(item)
            item["sha"] = result["id"]
            item["finished"] = True
            item["fields"] = result["fields"]
            return {"id": result["id"], "sha": result["id"], "size": result["size"], **result["fields"]}

    def details(self, upload, sha, *, match=None, ticket=''):
        """Attach only server-verified source data to the exact staged content."""
        with self._lock:
            self._alive()
            item = self._get(upload)
            if not item["finished"] or sha != item["sha"]:
                _fail("stale", "暂存校验信息已变化")
            if match is not None:
                item["match"] = match
            if ticket and item.get('match', {}).get('ticket') != ticket:
                _fail('stale', '匹配结果已变化，请重新匹配后确认。')
            return item['fields'], item['match'] if ticket else {}

    def install(self, upload: str, sha: str, folder: str, check: _CHECK | None) -> dict:
        self._alive()
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", sha):
            _fail("bad_param", "sha 必须是 64 位十六进制")
        folder = _safe_rel(folder, "folder", allow_empty=True)
        with self._lock:
            self._alive()
            item = self._get(upload)
            if not item["finished"] or not item["sha"]:
                _fail("bad_param", "必须先 finish upload")
            if item["sha"] != sha.lower():
                _fail("stale", "sha 与已校验文件不一致")
            rel = _safe_rel(PurePosixPath(folder, item["name"]).as_posix(), "rel")
            destination = self.root / rel
            _check_existing_components(destination)
            # Windows can report the same timestamps after a same-size rewrite.
            # Check the actual staged bytes again before publishing the verified model.
            before = _part(item)
            verified = _inspect_path(item["path"], lambda: self._guard(item, check), part=item)
            if verified["id"] != item["sha"] or verified["size"] != item["size"]:
                _fail("stale", "暂存内容已变更，请重新上传")
            try:
                self._guard(item, check)
                _check_existing_components(destination.parent)
                destination.parent.mkdir(parents=True, exist_ok=True)
                self._guard(item, check)
                _check_existing_components(destination)
                _same_file(before, _part(item), staged=True)
                self._guard(item)
                # Atomic create-if-absent, even if another process wins the race.
                try:
                    os.link(item["path"], destination)
                except FileExistsError:
                    raise
                except PermissionError:
                    raise
                except OSError:
                    # FAT/exFAT/部分网络盘不支持硬链接：用独占创建 + 同目录流式复制兜底。
                    self._guard(item, check)
                    _check_existing_components(destination)
                    try:
                        fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    except FileExistsError:
                        raise
                    try:
                        with os.fdopen(fd, "wb") as out, item["path"].open("rb") as source:
                            shutil.copyfileobj(source, out, 1 << 20)
                            out.flush()
                            os.fsync(out.fileno())
                    except OSError:
                        try:
                            destination.unlink()
                        except OSError:
                            pass
                        raise
                self._guard(item, check)
            except FileExistsError:
                _fail("busy", "目标文件已存在")
            except PermissionError:
                _fail("forbidden", "无法安装文件")
            except OSError:
                _fail("busy", "无法原子安装文件")
            # The link is the commit point. Cleanup failure must not invite a retry.
            self._discard(upload)
            if os.name != "nt":
                try:
                    directory_fd = os.open(destination.parent, os.O_RDONLY)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
                except OSError:
                    pass
            return {"id": item["sha"], "sha": item["sha"], "size": item["size"], "rel": rel}

    def cancel(self, upload: str) -> dict:
        self._alive()
        with self._lock:
            self._alive()
            self._get(upload)
            self._discard(upload)
            return {"upload": upload, "cancelled": True}

    def _drain(self):
        with self._lock:
            self._prune()

    def retire(self) -> dict:
        """Invalidate immediately; never wait on the upload lock or on disk I/O."""
        if not self._retired:
            self._retired = True
            threading.Thread(target=self._drain, daemon=True).start()
        return {"retired": True}


__all__ = ["Uploads", "inspect_file", "scan"]
