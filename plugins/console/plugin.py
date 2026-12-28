"""本机管理员文件浏览器与纯文本编辑器（K-20）＋系统终端入口。

只允许在 ComfyUI 目录与状态数据目录内浏览；写操作要求 confirm + 本机管理员，
保存带乐观锁（sha256）和轮转备份；二进制/超大文件拒绝编辑；不提供内嵌 PTY。
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import time
from pathlib import Path

from agentbridge import config, pathsafe
from agentbridge.output import CliError

_MAX_ENTRIES = 500
_BACKUP_KEEP = 20


def _authorize(ctx):
    if ctx.current_role() != "admin" or not ctx.current_remote() or not ctx.is_loopback():
        raise CliError("forbidden", "仅本机管理员可使用文件与终端。")


def _roots():
    roots = []
    comfy = config.path("comfy_dir")
    if comfy is not None and comfy.is_dir():
        roots.append({"id": "comfy", "label": "ComfyUI 目录", "path": str(comfy)})
    state = config.state_root()
    if state.is_dir() or state.parent.is_dir():
        roots.append({"id": "state", "label": "状态数据目录", "path": str(state)})
    return roots


def _max_bytes(ctx) -> int:
    try:
        kb = int(ctx.settings.get("max_kb", 512))
    except (TypeError, ValueError):
        kb = 512
    return max(64, min(4096, kb)) * 1024


def _root_path(root_id: str) -> Path:
    for item in _roots():
        if item["id"] == root_id:
            return Path(item["path"])
    raise CliError("not_found", "目录根不存在或未配置")


def _safe_path(root: Path, rel: str, *, allow_missing: bool = False) -> Path:
    if not isinstance(rel, str) or len(rel) > 2048:
        raise CliError("bad_param", "路径不合法")
    text = rel.replace("\\", "/").strip()
    if text.startswith("/") or "\x00" in text:
        raise CliError("path_denied", "路径越界")
    target = pathsafe.resolve_within(root, text) if text else Path(os.path.realpath(str(root)))
    if target is None:
        raise CliError("path_denied", "路径不在允许的根目录内")
    if not allow_missing and not target.exists():
        raise CliError("not_found", "路径不存在")
    # 拒绝最终目标的符号链接/联接点
    probe = target if target.exists() else target.parent
    try:
        info = probe.lstat()
    except OSError:
        raise CliError("not_found", "路径不存在") from None
    if pathsafe.is_reparse_info(info) and target == probe:
        raise CliError("path_denied", "不允许操作符号链接或联接点")
    return target


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _decode_text(data: bytes) -> str | None:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("gbk")
    except UnicodeDecodeError:
        return None


def _is_text(data: bytes) -> bool:
    if b"\x00" in data[:8192]:
        return False
    return _decode_text(data) is not None


def _list_dir(root: Path, rel: str) -> dict:
    target = _safe_path(root, rel)
    if not target.is_dir():
        raise CliError("bad_param", "不是目录")
    entries = []
    try:
        with os.scandir(target) as it:
            items = sorted(it, key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
    except OSError as exc:
        raise CliError("gallery_io", f"无法读取目录：{type(exc).__name__}") from None
    for entry in items[:_MAX_ENTRIES]:
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if pathsafe.is_reparse_info(st) or stat.S_ISLNK(st.st_mode):
            continue
        is_dir = stat.S_ISDIR(st.st_mode)
        if not is_dir and not stat.S_ISREG(st.st_mode):
            continue
        rel_path = (Path(rel.replace("\\", "/")) / entry.name).as_posix() if rel else entry.name
        entries.append({
            "name": entry.name,
            "path": rel_path,
            "kind": "dir" if is_dir else "file",
            "size": None if is_dir else st.st_size,
            "mtime": int(st.st_mtime),
        })
    current = Path(rel.replace("\\", "/")).as_posix() if rel else ""
    if current == ".":
        current = ""
    return {"path": current, "entries": entries, "truncated": len(items) > _MAX_ENTRIES}


def _read_file(ctx, root: Path, rel: str) -> dict:
    target = _safe_path(root, rel)
    try:
        st = target.lstat()
    except OSError:
        raise CliError("not_found", "文件不存在") from None
    if not stat.S_ISREG(st.st_mode) or pathsafe.is_reparse_info(st):
        raise CliError("bad_param", "只能打开普通文件")
    limit = _max_bytes(ctx)
    if st.st_size > limit:
        raise CliError("too_large", f"文件超过 {limit // 1024} KB 编辑上限：{target.name}",
                       hint="可在插件设置中调整上限，或改用系统编辑器打开。")
    data = ctx.facade.fs_read_bytes(str(target), max_bytes=limit)
    text = None if b"\x00" in data[:8192] else _decode_text(data)
    if text is None:
        raise CliError("bad_param", "二进制文件不支持在线编辑")
    return {
        "path": rel.replace("\\", "/").lstrip("/"),
        "root_id": "",
        "size": len(data),
        "mtime": int(st.st_mtime),
        "sha256": _sha256_bytes(data),
        "content": text,
        "editable": True,
    }


def _backup(ctx, root_id: str, rel: str, data: bytes) -> str:
    folder = config.state_dir("console_backups") / time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    folder.mkdir(parents=True, exist_ok=True)
    safe_name = (root_id + "-" + rel).replace("/", "__").replace("\\", "__")
    safe_name = "".join(ch for ch in safe_name if ch.isalnum() or ch in "._-")[:160] or "file"
    dest = folder / (safe_name + "-" + hashlib.sha256(data).hexdigest()[:8] + ".bak")
    ctx.facade.fs_write(str(dest), data)
    # 只保留最近若干备份
    base = config.state_dir("console_backups")
    dirs = sorted((p for p in base.iterdir() if p.is_dir()), key=lambda p: p.name)
    for old in dirs[:-_BACKUP_KEEP]:
        shutil.rmtree(old, ignore_errors=True)
    return str(dest.relative_to(config.state_root()))


def _save_file(ctx, root_id: str, root: Path, body: dict) -> dict:
    rel = body.get("path")
    content = body.get("content")
    expected = body.get("expected_sha256")
    if not isinstance(content, str):
        raise CliError("bad_param", "content 必须是字符串")
    raw = content.encode("utf-8")
    if len(raw) > _max_bytes(ctx):
        raise CliError("too_large", "内容超过编辑上限")
    if b"\x00" in raw:
        raise CliError("bad_param", "内容包含二进制字符")
    target = _safe_path(root, rel, allow_missing=True)
    exists = target.exists()
    if exists:
        if not target.is_file() or pathsafe.is_reparse_info(target.lstat()):
            raise CliError("bad_param", "只能保存普通文本文件")
        if not isinstance(expected, str) or len(expected) != 64:
            raise CliError("bad_param", "保存已有文件需要 expected_sha256 乐观锁")
        old = ctx.facade.fs_read_bytes(str(target), max_bytes=_max_bytes(ctx))
        if _sha256_bytes(old) != expected.lower():
            raise CliError("stale_file", "文件已被其他程序修改，请重新打开后再保存")
        backup = _backup(ctx, root_id, rel, old)
    else:
        if not target.parent.is_dir():
            raise CliError("not_found", "父目录不存在，不会自动创建目录")
        backup = ""
    ctx.facade.fs_write(str(target), raw)
    return {
        "saved": True,
        "path": rel.replace("\\", "/").lstrip("/"),
        "size": len(raw),
        "sha256": _sha256_bytes(raw),
        "mtime": int(target.stat().st_mtime),
        "backup": backup,
    }


def _open_terminal(ctx, root: Path, rel: str) -> dict:
    target = _safe_path(root, rel)
    if not target.is_dir():
        raise CliError("bad_param", "只能在目录上打开终端")
    return ctx.facade.open_terminal(str(target))


def setup(ctx):
    def authorize():
        _authorize(ctx)

    def roots(query=None, body=None):
        authorize()
        return {"roots": _roots()}

    def list_dir(query, body):
        authorize()
        if not isinstance(body, dict) or set(body) - {"root_id", "path"}:
            raise CliError("bad_param", "list 只接受 root_id/path")
        root = _root_path(str(body.get("root_id") or ""))
        rel = body.get("path") or ""
        if not isinstance(rel, str):
            raise CliError("bad_param", "path 必须是字符串")
        return _list_dir(root, rel)

    def read_file(query, body):
        authorize()
        if not isinstance(body, dict) or set(body) != {"root_id", "path"}:
            raise CliError("bad_param", "read 需要 root_id 与 path")
        root_id = str(body.get("root_id") or "")
        root = _root_path(root_id)
        rel = body.get("path")
        if not isinstance(rel, str) or not rel:
            raise CliError("bad_param", "缺少 path")
        out = _read_file(ctx, root, rel)
        out["root_id"] = root_id
        return out

    def save_file(query, body):
        authorize()
        if not isinstance(body, dict) or set(body) - {"root_id", "path", "content", "expected_sha256", "confirm"}:
            raise CliError("bad_param", "save 请求包含未知字段")
        if body.get("confirm") is not True:
            raise CliError("bad_param", "保存文件需要 confirm: true")
        root_id = str(body.get("root_id") or "")
        root = _root_path(root_id)
        return _save_file(ctx, root_id, root, body)

    def terminal(query, body):
        authorize()
        if not isinstance(body, dict) or set(body) - {"root_id", "path", "confirm"}:
            raise CliError("bad_param", "terminal 请求包含未知字段")
        if body.get("confirm") is not True:
            raise CliError("bad_param", "打开终端需要 confirm: true")
        root = _root_path(str(body.get("root_id") or ""))
        rel = body.get("path") or ""
        if not isinstance(rel, str):
            raise CliError("bad_param", "path 必须是字符串")
        return _open_terminal(ctx, root, rel)

    for path, fn in (("/api/console/roots", roots), ("/api/console/list", list_dir),
                     ("/api/console/read", read_file), ("/api/console/save", save_file),
                     ("/api/console/terminal", terminal)):
        fn.local_browser_only = True
    ctx.register_route("GET", "/api/console/roots", roots)
    for route_path, fn in (("/api/console/list", list_dir), ("/api/console/read", read_file),
                           ("/api/console/save", save_file), ("/api/console/terminal", terminal)):
        ctx.register_route("POST", route_path, fn)
    ctx.register_panel({"id": "console", "title": "文件与终端", "icon": "🛠", "order": 80})
    ctx.register_static("/plugin/console", "static")
