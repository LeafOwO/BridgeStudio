"""插件加载器（API v2）。

一个插件 = `plugins/<id>/` 目录（包形态加载，支持相对导入）：

    manifest.json
    plugin.py        def setup(ctx): ...
    helper.py        from .helper import ...
    terminal_core/   插件自带子包（构建时由共享核心复制）
    static/          可选，Web 静态资源
    README.md        可选

manifest.json：

    {
      "id": "extractor", "name": "抽取器", "version": "2.0.0",
      "api": 2, "min_framework_version": "0.4.0", "entry": "plugin.py"
    }

API 2 可声明 `execution: "process"`，只在子进程执行插件代码，见 docs/workers.md。
`api` 是插件 API 版本；`api > API_VERSION` 的插件明确拒绝加载。
`min_framework_version` 高于当前框架版本时同样拒绝，并给出可读原因。

plugin.py 里可用的扩展点：

    def setup(ctx):
        ctx.register_command(register)          # register(subparsers, root_parser)
        ctx.register_route("GET", "/api/x", h)  # 必须 /api/ 开头
        ctx.register_static("/plugin/<id>", "static")
        ctx.register_panel({...})               # 导航面板
        ctx.register_hook("before_run", fn)     # fn(payload) 可就地改或返回新 payload

Web 调插件路由时框架会设置 thread-local/contextvar 角色；插件用
`ctx.can_write()` / `ctx.current_role()` 拿只读会话能力，不自己解析 cookie。

加载失败的插件只跳过并记进 `errors()`，不影响其它插件。
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import importlib.machinery
import importlib.util
import inspect
from functools import lru_cache
import json
import os
import re
import sys
import threading
import weakref
import time
import traceback
from pathlib import Path
from typing import Any, Callable

from . import __version__, config, pathsafe
from . import permissions, plugin_logs, plugin_settings
from .filelock import FileLock, atomic_write_json

API_VERSION = 2

_PLUGIN_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}\Z")
_PLAIN = re.compile(r"[\x00-\x1f\x7f<>]")

# 能力总线：名字 <domain>.<verb>，kind/scope 受控；handler 必须是同步函数。
CAP_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,3}$")
CAP_KINDS = {"source", "sink", "inventory", "action"}
CAP_SCOPES = {"any", "local"}
_PATH_KEYS = {"path", "file_path", "installed_to", "config_path", "output_dir",
              "_file", "file", "source_file", "spec_path", "api_path", "backup_dir", "data_root"}
_URL_PREFIXES = ("http://", "https://")

_loaded: list["PluginContext"] | None = None
_capability_index = (None, {})
_errors: list[dict] = []
_discover_lock = threading.RLock()
_plugin_limits = weakref.WeakValueDictionary()
_loading = False
_in_worker = False

# 跨插件服务与事件（K-11）；插件退役时自动清理其提供/订阅。
_services: dict[tuple[str, "PluginContext"], object] = {}
_event_subs: dict[str, list[tuple["PluginContext", Callable]]] = {}
_EVENT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*:[A-Za-z0-9_.-]{1,80}\Z")
_UI_KINDS = ("titlebar", "status")
_DROP_ACCEPT_RE = re.compile(r"^(?:\.[a-z0-9]{1,10}|[a-z0-9][a-z0-9.+-]*/[a-z0-9.+*-]{1,30})$")

# Web 请求角色（admin / viewer / None）。contextvar 在 asyncio / 线程里都安全。
_role_var: contextvars.ContextVar = contextvars.ContextVar("agentbridge_plugin_role", default=None)
_browser_var: contextvars.ContextVar = contextvars.ContextVar("agentbridge_browser_check", default=None)
_remote_var: contextvars.ContextVar = contextvars.ContextVar("agentbridge_plugin_remote", default=None)


def _version_tuple(raw: str) -> tuple:
    parts = []
    for chunk in str(raw or "0").split("."):
        m = re.match(r"^(\d+)", chunk.strip())
        parts.append(int(m.group(1)) if m else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


@contextlib.contextmanager
def request_context(role: str | None, remote_addr: str | None = None, *, browser_check=None):
    """Web 分发插件路由时用：设置本次请求的角色与来源地址。"""
    token = _role_var.set(str(role) if role else None)
    token2 = _remote_var.set(str(remote_addr) if remote_addr else None)
    check = _browser_var.set(browser_check)
    try:
        yield
    finally:
        _browser_var.reset(check)
        _remote_var.reset(token2)
        _role_var.reset(token)


def current_role() -> str | None:
    return _role_var.get()


def browser_session_tag() -> str | None:
    """Only opted-in browser routes get an opaque, revocation-aware session binding."""
    check = _browser_var.get()
    return check() if check else None


def current_remote() -> str | None:
    return _remote_var.get()


def can_write() -> bool:
    """没有 Web 会话（CLI / 本地脚本）视为受信；viewer 只读。"""
    role = current_role()
    return role is None or role == "admin"


def is_loopback(addr: str | None) -> bool:
    import ipaddress

    if addr is None or str(addr).strip() == "":
        return True  # CLI / 本地脚本（无 Web 来源地址）
    text = str(addr).strip().lower()
    if text == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_loopback)


def safe_public(value):
    """能力结果的默认安全投影：去路径键与本机绝对路径值。

    盘符/UNC、file: URI、POSIX 绝对路径（`/...`）一律隐藏；`http/https`
    与相对串保留。不能按 `/` 泛匹配，否则相对路径 `sub/a.png` 会被误伤。
    """

    def scrub(v):
        if isinstance(v, dict):
            out = {}
            for k, val in v.items():
                if str(k).lower() in {str(x).lower() for x in _PATH_KEYS}:
                    continue
                if str(k).lower() == "source" and isinstance(val, dict):
                    val = {kk: vv for kk, vv in val.items() if kk != "file"}
                out[k] = scrub(val)
            return out
        if isinstance(v, list):
            return [scrub(x) for x in v]
        if isinstance(v, tuple):
            return tuple(scrub(x) for x in v)
        if isinstance(v, (set, frozenset)):
            # set/frozenset 不是 JSON 类型；统一成 list，避免投影结果 json.dumps 失败。
            return [scrub(x) for x in v]
        if isinstance(v, os.PathLike):
            try:
                v = os.fspath(v)
            except TypeError:
                return "<hidden>"
            if isinstance(v, bytes):
                v = v.decode("utf-8", "replace")
        if isinstance(v, bytes):
            v = v.decode("utf-8", "replace")
        if isinstance(v, str):
            s = v.strip()
            if re.match(r"^[A-Za-z]:[\\/]", s) or s.startswith("\\\\"):
                return "<hidden>"
            # file URI 也可能表示本地或共享路径。
            # os.path.isabs 认不出来，必须显式隐藏；http/https 仍放行。
            if s.lower().startswith("file:"):
                return "<hidden>"
            if s.startswith(_URL_PREFIXES):
                return v
            # os.path.isabs 在 Windows 上不认 `/abs/path`（会当成盘符相对路径），
            # 这里按 POSIX 语义单独判一次；`//server/share` 已被上面的 UNC 规则挡住。
            if s.startswith("/"):
                return "<hidden>"
            try:
                if os.path.isabs(s):
                    return "<hidden>"
            except (OSError, ValueError):
                pass
            return v
        return v

    return scrub(value)


from .output import CliError
import hashlib
import shutil
import stat
import urllib.parse
import uuid

_MANIFEST_LIMIT = 64 * 1024
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_retiring_failed: set = set()


from .plugin_catalog import (
    _build_panels,
    _build_summary,
    _clean_text,
    _public_error,
    _safe_homepage,
    _scrub_paths,
    build_catalog,
)


def _disabled_ids():
    raw = config.load().get("disabled_plugins")
    if not isinstance(raw, (list, tuple, set)):
        return []
    return sorted({item for item in raw if isinstance(item, str) and _PLUGIN_ID.match(item)})


def _write_disabled(ids):
    clean = sorted({x for x in ids if isinstance(x, str) and _PLUGIN_ID.match(x)})
    config.update(lambda cfg: cfg.__setitem__("disabled_plugins", clean))


def _is_reparse(st):
    return bool(getattr(st, "st_file_attributes", 0) & _REPARSE_ATTR)


def _path_safe_dir(path):
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode) or _is_reparse(st) or not stat.S_ISDIR(st.st_mode):
        return None
    return st


def _plugins_root_state():
    base = plugins_root()
    try:
        st = os.lstat(base)
    except FileNotFoundError:
        return "absent", base
    if stat.S_ISLNK(st.st_mode) or _is_reparse(st):
        return "unsafe", base
    if not stat.S_ISDIR(st.st_mode):
        return "absent", base
    return "ok", base


def _dir_entry_safe(entry):
    st = entry.stat(follow_symlinks=False)
    return not _is_reparse(st) and stat.S_ISDIR(st.st_mode)


def _plugin_dir_path(plugin_id):
    if not isinstance(plugin_id, str) or not _PLUGIN_ID.match(plugin_id):
        raise CliError("bad_param", "插件 ID 不合法")
    try:
        state, root = _plugins_root_state()
        if state == "absent":
            raise CliError("not_found", "插件目录不存在")
        if state != "ok":
            raise CliError("plugin_error", "插件目录不可信")
        with os.scandir(root) as it:
            entry = next((item for item in it if item.name == plugin_id), None)
            if entry is not None and not _dir_entry_safe(entry):
                raise CliError("bad_param", "插件目录不安全")
    except FileNotFoundError:
        raise CliError("not_found", "插件目录不存在") from None
    except OSError:
        raise CliError("plugin_error", "无法读取插件目录") from None
    if entry is None:
        raise CliError("not_found", "插件未找到：%s" % plugin_id)
    candidate = Path(entry.path)
    root_real = Path(os.path.realpath(root))
    real = Path(os.path.realpath(candidate))
    if real.parent != root_real or real.name != plugin_id:
        raise CliError("bad_param", "插件目录不在插件根内")
    resolved = pathsafe.resolve_within(root, plugin_id)
    if resolved is None or resolved != real:
        raise CliError("bad_param", "插件目录越界")
    return candidate


def _manifest_info(directory, *, scanning=False):
    try:
        st = os.lstat(directory)
        if not stat.S_ISDIR(st.st_mode) or _is_reparse(st):
            raise ValueError()
        path = Path(directory) / "manifest.json"
        try:
            mst = os.lstat(path)
        except FileNotFoundError:
            if scanning:
                return None
            raise
        if _is_reparse(mst) or not stat.S_ISREG(mst.st_mode) or mst.st_size > _MANIFEST_LIMIT:
            raise ValueError()
        with open(path, "rb") as fh:
            raw = fh.read(_MANIFEST_LIMIT + 1)
        if len(raw) > _MANIFEST_LIMIT:
            raise ValueError()
        data = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except (OSError, ValueError, RecursionError) as exc:
        if scanning and isinstance(exc, OSError):
            raise
        raise ValueError("manifest.json 无法读取") from None


def _manifest_regular(directory):
    manifest_path = Path(directory) / "manifest.json"
    try:
        mst = os.lstat(manifest_path)
    except FileNotFoundError:
        return "absent"
    except OSError:
        raise CliError("bad_param", "manifest.json 不可用") from None
    if stat.S_ISLNK(mst.st_mode) or _is_reparse(mst) or not stat.S_ISREG(mst.st_mode):
        raise CliError("bad_param", "manifest.json 不可用")
    return "present"


def _plugin_dir(plugin_id, *, require_manifest_id=True):
    directory = _plugin_dir_path(plugin_id)
    if require_manifest_id:
        try:
            manifest = _manifest_info(directory)
        except ValueError:
            raise CliError("bad_param", "manifest.json 无法读取") from None
        mid = manifest.get("id")
        if not isinstance(mid, str) or mid != plugin_id:
            raise CliError("bad_param", "插件 id 与目录名不一致")
        return directory, manifest
    _manifest_regular(directory)
    return directory, None


def _unique_name(parent, base):
    for index in range(1, 101):
        name = base if index == 1 else "%s-%d" % (base, index)
        if not os.path.lexists(Path(parent) / name):
            return name
    raise CliError("plugin_error", "无法生成唯一归档名")


def _same_volume(src, dst):
    try:
        return os.stat(src).st_dev == os.stat(dst).st_dev
    except OSError:
        return False


def _remove_tree(path):
    path = Path(path)
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)
        return True
    except OSError as exc:
        print(f"[plugins] 清理临时目录失败：{type(exc).__name__}", file=sys.stderr)
        return False


def _check_tree_no_links(directory):
    directory = Path(directory)

    def unreadable(exc):
        raise CliError("bad_param", "插件目录无法读取") from exc

    for root, dirs, files in os.walk(directory, onerror=unreadable):
        rootp = Path(root)
        for name in list(dirs) + list(files):
            child = rootp / name
            try:
                st = os.lstat(child)
            except OSError:
                raise CliError("bad_param", "插件目录无法读取") from None
            if stat.S_ISLNK(st.st_mode) or _is_reparse(st):
                raise CliError("bad_param", "插件目录包含链接或重解析点")


def _tree_digest(root):
    root = Path(root)
    entries = []
    for base, dirs, files in os.walk(root, topdown=True, followlinks=False):
        dirs.sort()
        files.sort()
        basep = Path(base)
        for name in dirs:
            child = basep / name
            st = os.lstat(child)
            if stat.S_ISLNK(st.st_mode) or _is_reparse(st) or not stat.S_ISDIR(st.st_mode):
                raise ValueError("link")
            entries.append(("d", child.relative_to(root).as_posix(), 0, ""))
        for name in files:
            child = basep / name
            st = os.lstat(child)
            if stat.S_ISLNK(st.st_mode) or _is_reparse(st) or not stat.S_ISREG(st.st_mode):
                raise ValueError("link")
            digest = hashlib.sha256()
            with open(child, "rb") as fh:
                while True:
                    chunk = fh.read(1 << 20)
                    if not chunk:
                        break
                    digest.update(chunk)
            entries.append(("f", child.relative_to(root).as_posix(), st.st_size, digest.hexdigest()))
    return tuple(sorted(entries))


class _MoveFailure(Exception):
    def __init__(self, message, *, archive="", keep_disabled=False):
        super().__init__(message)
        self.archive = archive
        self.keep_disabled = keep_disabled


def _validate_moved(src, dest, had_manifest, *, src_may_exist=False):
    src = Path(src)
    dest = Path(dest)
    if not src_may_exist and os.path.lexists(src):
        return False
    if _path_safe_dir(dest) is None:
        return False
    if had_manifest:
        manifest_path = dest / "manifest.json"
        try:
            mst = os.lstat(manifest_path)
        except OSError:
            return False
        if stat.S_ISLNK(mst.st_mode) or _is_reparse(mst) or not stat.S_ISREG(mst.st_mode):
            return False
    return True


def _move_plugin_directory(src, archive_root, base_name, had_manifest):
    src = Path(src)
    archive_root = Path(archive_root)
    archive_root.mkdir(parents=True, exist_ok=True)
    name = _unique_name(archive_root, base_name)
    dest = archive_root / name
    if _same_volume(src, archive_root):
        try:
            os.replace(src, dest)
        except OSError as exc:
            raise _MoveFailure("同卷移动失败") from exc
        if not _validate_moved(src, dest, had_manifest):
            restored = False
            if os.path.lexists(dest) and not os.path.lexists(src):
                try:
                    os.replace(dest, src)
                    restored = True
                except OSError:
                    restored = False
            if restored:
                raise _MoveFailure("移动校验失败", archive=name)
            raise _MoveFailure("移动校验失败且无法还原", archive=name, keep_disabled=True)
        return name, []
    partial = archive_root / (".%s.partial-%s" % (name, uuid.uuid4().hex[:8]))
    dest_ready = False
    try:
        try:
            shutil.copytree(src, partial, symlinks=True)
        except Exception as exc:
            _remove_tree(partial)
            raise _MoveFailure("复制插件目录失败") from exc
        try:
            if _tree_digest(src) != _tree_digest(partial):
                raise ValueError("digest")
        except Exception:
            _remove_tree(partial)
            raise _MoveFailure("插件目录复制校验失败")
        try:
            os.replace(partial, dest)
        except OSError as exc:
            _remove_tree(partial)
            raise _MoveFailure("归档改名失败") from exc
        dest_ready = True
        if not _validate_moved(src, dest, had_manifest, src_may_exist=True):
            _remove_tree(dest)
            raise _MoveFailure("归档校验失败")
        staging_name = _unique_name(src.parent, ".%s.removed-%s" % (src.name, time.strftime("%Y%m%d-%H%M%S", time.gmtime())))
        staging = src.parent / staging_name
        try:
            os.replace(src, staging)
        except OSError as exc:
            _remove_tree(dest)
            raise _MoveFailure("源目录移入暂存失败") from exc
        if not _validate_moved(src, dest, had_manifest, src_may_exist=True):
            restored = False
            try:
                os.replace(staging, src)
                restored = True
            except OSError:
                restored = False
            if restored:
                _remove_tree(dest)
                raise _MoveFailure("移动后校验失败", archive=name)
            raise _MoveFailure("移动后校验失败且暂存还原失败", archive=name, keep_disabled=True)
        try:
            shutil.rmtree(staging)
        except Exception:
            return name, ["leftover_staging"]
        return name, []
    except _MoveFailure:
        if not dest_ready:
            _remove_tree(partial)
        raise


def _error_category(exc: BaseException, message: str) -> str:
    if isinstance(exc, permissions.PluginPermissionDenied) or (
            "permission" in message.lower() and "denied" in message.lower()):
        return "permission"
    if isinstance(exc, (permissions.ManifestError, plugin_settings.SettingsSchemaError)) or "清单" in message or "manifest" in message.lower():
        return "manifest"
    if isinstance(exc, (ImportError, ModuleNotFoundError, FileNotFoundError)):
        return "module_load"
    return "runtime"


def _entry_error(plugin_id, text, kind, trace=""):
    return {"dir": plugin_id, "error": _public_error(text), "trace": _scrub_paths(trace)[:800], "kind": kind}


def _set_close_failed(plugin_id, trace, old_entry=None):
    old_trace = old_entry.get("trace") if isinstance(old_entry, dict) else ""
    old_s = _scrub_paths(old_trace if isinstance(old_trace, str) else "")[-295:]
    new_s = _scrub_paths(trace if isinstance(trace, str) else "")[-500:]
    combined = (old_s + "\n---\n" + new_s) if old_s else new_s
    return {"dir": plugin_id, "error": "停止插件失败，请重试关闭或重启服务", "trace": combined, "kind": "close_failed"}


def _error_for(plugin_id):
    for item in reversed(_errors):
        if item.get("dir") == plugin_id:
            return item
    return None


def _replace_error(entry):
    out = [item for item in _errors if item.get("dir") != entry.get("dir")]
    out.append(entry)
    return out


class PluginStore:
    """插件私有 KV 存储（`.state/plugins/<id>.json`，随机 tmp + 锁 + 原子替换）。"""

    def __init__(self, plugin_id: str):
        self.dir = config.state_dir("plugins")
        self.path = self.dir / f"{plugin_id}.json"
        self.lock_path = self.dir / f"{plugin_id}.json.lock"

    @contextlib.contextmanager
    def _locked(self, timeout: float = 5.0):
        lock = FileLock(self.lock_path, timeout, required=True)
        try:
            lock.acquire()
        except TimeoutError:
            raise RuntimeError(f"插件存储锁超时：{self.path.name}") from None
        try:
            yield
        finally:
            lock.release()

    def _read_state(self) -> tuple[dict, bool]:
        if not self.path.exists():
            return {}, False
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception:
            return {}, True
        if not isinstance(data, dict):
            return {}, True
        return data, False

    def _read(self) -> dict:
        return self._read_state()[0]

    def get(self, key: str, default=None):
        return self._read().get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.update({key: value})

    def update(self, values: dict) -> dict:
        if not isinstance(values, dict):
            raise TypeError("PluginStore.update 需要 dict")
        with self._locked():
            data, corrupt = self._read_state()
            if corrupt:
                raise RuntimeError(f"插件存储损坏，拒绝覆盖：{self.path.name}")
            data.update(values)
            atomic_write_json(self.path, data, sync=True)
            return data

    def all(self) -> dict:
        return self._read()


def _active_services():
    # 刷新时同一提供者可能有两代服务，后续插件只应拿到最新注册的一代。
    active = {ctx.plugin_id: ctx for ctx in _loaded or ()}
    return {(svc, owner.plugin_id): provider for (svc, owner), provider in _services.items()
            if owner.plugin_id in active and (_loading or active[owner.plugin_id] is owner)}


class PluginContext:
    def __init__(self, plugin_id: str, root: Path, manifest: dict, *,
                 permissions_decl: dict | None = None, settings_schema: list[dict] | None = None,
                 manifest_ui: dict | None = None):
        self.plugin_id = plugin_id
        self.root = root
        self.manifest = manifest
        self.store = PluginStore(plugin_id)
        self.permissions = permissions_decl
        self.settings_schema = settings_schema
        self.facade = permissions.PluginFacade(self)
        self.settings = plugin_settings.PluginSettings(self, settings_schema)
        self._worker = None
        self._retire_callbacks = []
        self._commands: list[Callable] = []
        self._routes: list[tuple[str, str, Callable]] = []
        self._statics: list[tuple[str, Path]] = []
        self._hooks: dict[str, list[Callable]] = {}
        self._panels: list[dict] = []
        self._capabilities: list[dict] = []
        self._capability_arities: dict[str, tuple[Callable, int]] = {}
        self._ui_slots: list[dict] = []
        self._drops: list[dict] = []
        for kind in ("titlebar", "status"):
            for item in (manifest_ui or {}).get(kind, []):
                self._ui_slots.append({**item, "kind": kind})

    # ---- 扩展点 ----
    def shared_limiter(self, limit: int) -> threading.BoundedSemaphore:
        """同一插件各代共用并发名额，最后一个使用者释放引用后自动回收。"""
        if self.manifest.get('execution') == 'process' or type(limit) is not int or limit < 1:
            raise ValueError('仅同进程插件支持正整数并发上限')
        with _discover_lock:
            return _plugin_limits.setdefault((self.plugin_id, limit), threading.BoundedSemaphore(limit))

    def register_retire(self, fn: Callable) -> None:
        """同进程插件被替换或移除时调用一次。回调须快速返回，不等待后台任务。"""
        if self.manifest.get('execution') == 'process' or not callable(fn) or inspect.iscoroutinefunction(fn):
            raise ValueError('退役回调仅支持同进程同步函数')
        self._retire_callbacks.append(fn)

    def register_command(self, fn: Callable) -> None:
        """注册 CLI 命令：`fn(subparsers, root_parser)`。"""
        self._commands.append(fn)

    def register_route(self, method: str, path: str, handler: Callable) -> None:
        """注册 Web 路由。插件数据路由必须 `/api/` 开头，沿用框架 token/admin 守卫。"""
        method = str(method or "").upper()
        path = str(path or "")
        if method not in ("GET", "POST"):
            raise ValueError(f"插件路由只支持 GET/POST，收到 {method}")
        if not path.startswith("/api/"):
            raise ValueError(f"插件数据路由必须以 /api/ 开头：{path}")
        namespace = f"/api/{self.plugin_id}"
        if path != namespace and not path.startswith(namespace + "/"):
            raise ValueError(f"路由必须属于 {namespace}/：{path}")
        if not callable(handler) or any((m, p) == (method, path) for m, p, _ in self._routes):
            raise ValueError(f"路由重复或处理器无效：{method} {path}")
        self._routes.append((method, path, handler))

    def register_static(self, prefix: str, subdir: str = "static") -> None:
        """把一个目录挂到 Web 上（会做越界校验）。只允许 /plugin/ 前缀。"""
        from . import pathsafe

        prefix = str(prefix or "").rstrip("/")
        own = f"/plugin/{self.plugin_id}"
        if prefix != own and not prefix.startswith(own + "/"):
            raise ValueError(f"插件静态目录只能挂在 {own}/ 下：{prefix}")
        if not isinstance(subdir, str) or not subdir.strip() or "\x00" in subdir:
            raise ValueError("插件静态子目录不合法")
        raw = Path(subdir)
        if raw.is_absolute() or any(part in ("..", "") for part in raw.parts) or ":" in subdir:
            raise ValueError(f"插件静态子目录越界：{subdir}")
        base = (self.root / raw).resolve()
        if not pathsafe.is_within(Path(self.root).resolve(), base):
            raise ValueError(f"插件静态子目录越界：{subdir}")
        self._statics.append((prefix, base))

    def register_panel(self, panel: dict) -> None:
        """注册导航面板。id 必须属于本插件，URL 仅允许 `/plugin/<id>/`。"""
        if not isinstance(panel, dict):
            raise ValueError("panel 必须是对象")
        pid = str(panel.get("id") or "").strip()
        if not _PLUGIN_ID.match(pid):
            raise ValueError(f"panel id 不合法：{pid!r}")
        if pid != self.plugin_id and not pid.startswith(self.plugin_id + "."):
            raise ValueError(f"panel id {pid!r} 不属于插件 {self.plugin_id!r}")
        url = str(panel.get("url") or f"/plugin/{pid}/").strip()
        if url != f"/plugin/{pid}/":
            raise ValueError(f"panel URL 只允许 /plugin/{pid}/，收到 {url!r}")
        title = str(panel.get("title") or "").strip()
        if not title or len(title) > 40 or _PLAIN.search(title):
            raise ValueError("panel title 必须是 1..40 字的纯文本")
        icon = str(panel.get("icon") or "").strip()
        if len(icon) > 40 or _PLAIN.search(icon):
            raise ValueError("panel icon 最长 40 字且不能含控制字符")
        try:
            order = int(panel.get("order", 100))
        except (TypeError, ValueError):
            raise ValueError("panel order 必须是整数")
        if not 0 <= order <= 10000:
            raise ValueError("panel order 超出范围 0..10000")
        if any(p["id"] == pid for p in self._panels):
            raise ValueError(f"panel id 重复：{pid}")
        self._panels.append(
            {"id": pid, "title": title, "icon": icon, "url": url, "order": order}
        )

    def register_hook(self, name: str, fn: Callable) -> None:
        """注册钩子（before_run / after_run）。"""
        self._hooks.setdefault(name, []).append(fn)

    # ---- 任务 / 下载（K-06 / K-05）----
    def run_task(self, title: str, fn: Callable, *, subtitle: str = "", cancellable: bool = True,
                 meta: dict | None = None) -> dict:
        """在宿主任务中心后台执行 fn(handle)。"""
        from . import tasks
        return tasks.start(title, fn, subtitle=subtitle, plugin=self.plugin_id,
                           cancellable=cancellable, meta=meta, owner=self)

    def enqueue_download(self, url: str, target_dir, filename: str, **kwargs) -> dict:
        from . import downloads
        return downloads.enqueue(url, target_dir, filename, **kwargs)

    # ---- 服务 / 事件（K-11）----
    def provide_service(self, name: str, provider: object) -> None:
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,80}", name):
            raise ValueError(f"服务名不合法：{name!r}")
        with _discover_lock:
            _services[(name, self)] = provider

    def consume_service(self, name: str, *, provider_plugin: str | None = None):
        with _discover_lock:
            if provider_plugin:
                # setup 期间可显式选择先注册的服务。候选失败后旧提供者仍在。
                for (svc, owner), provider in reversed(_services.items()):
                    if svc == name and owner.plugin_id == provider_plugin:
                        return provider
                raise KeyError(f"没有插件 {provider_plugin} 提供服务 {name}")
            if _loading:
                matches = [provider for (svc, _), provider in _active_services().items() if svc == name]
            else:
                matches = [provider for (svc, owner), provider in _services.items()
                           if svc == name and owner in (_loaded or ())]
            if not matches:
                raise KeyError(f"没有插件提供服务 {name}")
            if len(matches) > 1:
                raise ValueError(f"服务 {name} 有多个提供者，请指定 provider_plugin")
            return matches[0]

    def list_services(self) -> list[dict]:
        with _discover_lock:
            return [{"name": svc, "plugin": pid} for svc, pid in sorted(_active_services())]

    def emit(self, event: str, payload: dict | None = None) -> int:
        event = str(event or "")
        if not _EVENT_RE.match(event):
            raise ValueError("事件名必须形如 pluginId:event")
        if not event.startswith(self.plugin_id + ":"):
            raise ValueError("事件名必须以本插件 id 为前缀")
        with _discover_lock:
            subs = list(_event_subs.get(event) or [])
        delivered = 0
        for ctx, fn in subs:
            try:
                fn(dict(payload) if isinstance(payload, dict) else payload)
                delivered += 1
            except Exception as exc:  # noqa: BLE001 - 订阅者失败不影响发布者
                plugin_logs.log(ctx.plugin_id, "error", f"事件 {event} 处理失败：{type(exc).__name__}: {exc}",
                                category="event")
        return delivered

    def on(self, event: str, fn: Callable):
        event = str(event or "")
        if not _EVENT_RE.match(event):
            raise ValueError("事件名必须形如 pluginId:event")
        if not callable(fn):
            raise ValueError("事件处理程序不可调用")
        with _discover_lock:
            _event_subs.setdefault(event, []).append((self, fn))
        return fn

    # ---- 插件 UI 贡献点（K-23）----
    def register_ui_slot(self, kind: str, item: dict) -> None:
        if kind not in _UI_KINDS:
            raise ValueError("UI 槽位 kind 只能是 titlebar 或 status")
        clean = _validate_ui_item(self.plugin_id, kind, item)
        if any(s["id"] == clean["id"] for s in self._ui_slots):
            raise ValueError(f"UI 槽位 id 重复：{clean['id']}")
        self._ui_slots.append(clean)

    def register_drop(self, item: dict) -> None:
        if not isinstance(item, dict):
            raise ValueError("drop 规则必须是对象")
        allowed = {"id", "label", "accept", "url"}
        unknown = set(item) - allowed
        if unknown:
            raise ValueError("drop 规则含未知字段：" + ", ".join(sorted(unknown)[:5]))
        did = str(item.get("id") or "").strip()
        if not _PLUGIN_ID.match(did) or len(did) > 32:
            raise ValueError("drop id 不合法")
        if any(d["id"] == did for d in self._drops):
            raise ValueError(f"drop id 重复：{did}")
        label = str(item.get("label") or "").strip()
        if not label or len(label) > 60 or _PLAIN.search(label):
            raise ValueError("drop label 必须是 1..60 字纯文本")
        accept = item.get("accept")
        if isinstance(accept, str):
            accept = [accept]
        if not isinstance(accept, list) or not 1 <= len(accept) <= 20:
            raise ValueError("drop accept 必须是 1..20 项列表")
        clean_accept = []
        for ext in accept:
            if not isinstance(ext, str) or not _DROP_ACCEPT_RE.match(ext.lower()):
                raise ValueError(f"drop accept 不支持：{str(ext)[:30]}")
            clean_accept.append(ext.lower())
        url = str(item.get("url") or "").strip()
        own = f"/api/{self.plugin_id}/"
        if not url.startswith(own) or ".." in url or len(url) > 200:
            raise ValueError(f"drop url 必须以 {own} 开头")
        self._drops.append({"id": did, "label": label, "accept": sorted(set(clean_accept)),
                            "url": url, "method": "POST", "plugin_id": self.plugin_id})

    def register_capability(self, name: str, handler: Callable, *, title: str = "",
                            kind: str = "action", scope: str = "any",
                            admin_only: bool = False, path_keys=(),
                            public: Callable | None = None, description: str = "",
                            payload: dict | None = None, result: dict | None = None) -> None:
        """注册能力（同步 handler；跨插件可发现、可调用）。

        `scope="local"` 或 `path_keys` 非空时，非 loopback 调用会被拒绝；
        `admin_only` 拒绝 viewer。`public` 投影默认走 `safe_public`。
        """
        name = str(name or "")
        if not CAP_NAME_RE.match(name):
            raise ValueError(f"能力名不合法：{name!r}（<domain>.<verb>，小写）")
        kind = str(kind or "action")
        if kind not in CAP_KINDS:
            raise ValueError(f"能力 kind 不支持：{kind!r}")
        scope = str(scope or "any")
        if scope not in CAP_SCOPES:
            raise ValueError(f"能力 scope 不支持：{scope!r}")
        if not callable(handler):
            raise ValueError(f"能力 {name} 的 handler 不可调用")
        if inspect.iscoroutinefunction(handler):
            raise ValueError(f"能力 {name} 的 handler 必须是同步函数（v1 不支持 async）")
        if public is not None and not callable(public):
            raise ValueError(f"能力 {name} 的 public 必须可调用")
        if any(c["name"] == name for c in self._capabilities):
            raise ValueError(f"能力重复注册：{self.plugin_id}.{name}")
        title = str(title or name).strip()
        if not title or len(title) > 60 or _PLAIN.search(title):
            raise ValueError(f"能力 {name} 的 title 不合法")
        desc = str(description or "").strip()[:500]
        self._capabilities.append({
            "name": name,
            "title": title,
            "kind": kind,
            "scope": scope,
            "admin_only": bool(admin_only),
            "path_keys": tuple(str(x) for x in (path_keys or ())),
            "public": public,
            "description": desc,
            "payload": payload if isinstance(payload, dict) else None,
            "result": result if isinstance(result, dict) else None,
            "handler": handler,
        })

        # setup 完成后追加能力时也必须更新索引，尚未发布的候选不参与解析。
        if self in (_loaded or ()):
            with _discover_lock:
                if self in (_loaded or ()):
                    _publish_loaded(_loaded)

    # ---- 运行环境 ----
    def config(self) -> dict:
        return config.load()

    def state_dir(self, sub: str = "") -> Path:
        """框架数据目录（`.state/<sub>`），插件自己决定是否用。"""
        return config.state_dir(sub)

    def current_role(self) -> str | None:
        return current_role()

    def current_remote(self) -> str | None:
        return current_remote()

    def can_write(self) -> bool:
        return can_write()

    def is_loopback(self) -> bool:
        return is_loopback(current_remote())

    def log(self, msg: str) -> None:
        entry = plugin_logs.log(self.plugin_id, "info", msg)
        print(f"[plugin:{self.plugin_id}] {entry.get('message', '')}", file=sys.stderr)

    def __repr__(self) -> str:
        return f"<Plugin {self.plugin_id} v{self.manifest.get('version')}>"


def _validate_ui_item(plugin_id: str, kind: str, item: dict) -> dict:
    if not isinstance(item, dict):
        raise ValueError("UI 槽位必须是对象")
    allowed = {"id", "label", "url", "title", "order"}
    unknown = set(item) - allowed
    if unknown:
        raise ValueError("UI 槽位含未知字段：" + ", ".join(sorted(unknown)[:5]))
    iid = str(item.get("id") or "").strip()
    if not _PLUGIN_ID.match(iid) or len(iid) > 32:
        raise ValueError("UI 槽位 id 不合法")
    label = str(item.get("label") or "").strip()
    if not label or len(label) > 40 or _PLAIN.search(label):
        raise ValueError("UI 槽位 label 必须是 1..40 字纯文本")
    url = str(item.get("url") or "").strip()
    own = f"/plugin/{plugin_id}"
    if not (url == own or url.startswith(own + "/")) or ".." in url or len(url) > 300:
        raise ValueError(f"UI 槽位 url 只能指向自身静态资源 {own}/")
    title = str(item.get("title") or "").strip()
    if len(title) > 80 or _PLAIN.search(title):
        raise ValueError("UI 槽位 title 过长或含控制字符")
    order = item.get("order", 100)
    if type(order) is not int or not 0 <= order <= 10000:
        raise ValueError("UI 槽位 order 必须是 0..10000 的整数")
    out = {"id": iid, "label": label, "url": url, "order": order, "kind": kind,
           "plugin_id": plugin_id}
    if title:
        out["title"] = title
    return out


def _validate_manifest_ui(manifest: dict, plugin_id: str) -> dict:
    raw = manifest.get("ui")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise permissions.ManifestError("清单 ui 必须是对象（titlebar/status 数组）")
    unknown = set(raw) - set(_UI_KINDS)
    if unknown:
        raise permissions.ManifestError("清单 ui 含未知字段：" + ", ".join(sorted(unknown)[:5]))
    out: dict = {}
    for kind in _UI_KINDS:
        items = raw.get(kind)
        if items is None:
            continue
        if not isinstance(items, list) or len(items) > 16:
            raise permissions.ManifestError(f"清单 ui.{kind} 必须是最多 16 项的数组")
        seen = set()
        clean = []
        for item in items:
            try:
                entry = _validate_ui_item(plugin_id, kind, item)
            except ValueError as exc:
                raise permissions.ManifestError(f"清单 ui.{kind} 不合法：{exc}") from None
            if entry["id"] in seen:
                raise permissions.ManifestError(f"清单 ui.{kind} 的 id 重复：{entry['id']}")
            seen.add(entry["id"])
            clean.append(entry)
        out[kind] = clean
    return out


def plugins_root() -> Path:
    return Path(config.load()["_root"]) / "plugins"


def _prepare(directory: Path, manifest: dict | None = None) -> tuple[PluginContext, Path]:
    if manifest is None:
        manifest = _manifest_info(directory)
    raw_pid = manifest.get("id")
    if not isinstance(raw_pid, str) or not raw_pid.strip():
        raise ValueError("manifest.json 缺少合法 id")
    pid = raw_pid.strip()
    if not _PLUGIN_ID.match(pid):
        raise ValueError(f"插件 id 只能用安全字符（a-z0-9_-）：{pid!r}")
    if pid != directory.name:
        raise ValueError(f"插件目录名 {directory.name!r} 与 manifest id {pid!r} 不一致")

    api = int(manifest.get("api") or 1)
    if api > API_VERSION:
        raise ValueError(
            f"插件 API 版本 {api} 高于框架支持的 {API_VERSION}；"
            "请升级 agent-bridge 或使用旧版插件"
        )

    required = str(manifest.get("min_framework_version") or "").strip()
    if required and _version_tuple(__version__) < _version_tuple(required):
        raise ValueError(
            f"插件要求框架 >= {required}，当前 {__version__}；请先升级 agent-bridge"
        )

    entry = directory / str(manifest.get("entry") or "plugin.py")
    if not entry.is_file():
        raise FileNotFoundError(f"入口文件不存在：{entry}")

    mode = manifest.get("execution", "inprocess")
    if mode not in ("inprocess", "process"):
        raise ValueError(f"未知的 execution：{mode!r}")
    if not entry.resolve().is_relative_to(directory.resolve()):
        raise ValueError("插件入口必须在自己的插件目录内")
    if mode == "process" and manifest.get("api") != API_VERSION:
        raise ValueError("execution=process 要求 api: 2")
    try:
        perms = permissions.validate_permissions(manifest.get("permissions"))
        schema = plugin_settings.validate_schema(manifest.get("settings"))
        ui = _validate_manifest_ui(manifest, pid)
    except (permissions.ManifestError, plugin_settings.SettingsSchemaError) as exc:
        raise ValueError(str(exc)) from None
    ctx = PluginContext(pid, directory, manifest, permissions_decl=perms,
                        settings_schema=schema, manifest_ui=ui)
    if perms is None and not permissions.is_trusted(pid):
        plugin_logs.log(pid, "warning", "未声明 permissions：按最严格权限处理，高风险门面将被拒绝",
                        category="permission")
    return ctx, entry


def _package_keys(name: str) -> list[str]:
    prefix = name + "."
    return [k for k in sys.modules.copy() if k == name or k.startswith(prefix)]


def _drop_package(name: str) -> None:
    for key in _package_keys(name):
        sys.modules.pop(key, None)


def _setup_local(ctx: PluginContext, entry: Path) -> None:
    mod_name = f"agentbridge_plugin_{ctx.plugin_id}"
    # 不能临时覆盖线上包再回滚：旧请求仍可能相对导入，候选也不能复用旧子模块。
    if mod_name in sys.modules:
        mod_name = f"_ab_candidate_{id(ctx):x}_{ctx.plugin_id}"
    ctx._package = mod_name
    # 包方式加载：插件内可用 `from .terminal_core import ...`
    spec = importlib.util.spec_from_file_location(
        mod_name, entry, submodule_search_locations=[str(ctx.root)]
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载 {entry}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    try:
        spec.loader.exec_module(module)
        setup = getattr(module, "setup", None)
        if not callable(setup):
            raise AttributeError("plugin.py 必须定义 setup(ctx)")
        setup(ctx)
    except BaseException:
        # setup 可能已注册服务、事件或启动任务，失败时只退役本次候选。
        _retire(ctx)
        raise


def _relocate_package(ctx, root):
    """目录切换时，旧路由的延迟导入仍须跟随原文件，包括已加载的子包。"""
    if ctx is None or ctx._worker is not None:
        return
    previous, ctx.root = ctx.root, root
    for key in _package_keys(f"agentbridge_plugin_{ctx.plugin_id}"):
        module = sys.modules.get(key)
        if module is None:
            continue
        spec = vars(module).get("__spec__")
        if not isinstance(spec, importlib.machinery.ModuleSpec):
            continue
        if spec.submodule_search_locations is not None:
            paths = [str(root / Path(p).relative_to(previous)) if Path(p).is_relative_to(previous) else p
                     for p in module.__path__]
            module.__path__ = spec.submodule_search_locations = paths
        if isinstance(spec.loader, importlib.machinery.SourceFileLoader):
            path = Path(spec.loader.path)
            if path.is_relative_to(previous):
                module.__file__ = spec.origin = spec.loader.path = str(root / path.relative_to(previous))


def _publish_package(ctx: PluginContext) -> None:
    public = f"agentbridge_plugin_{ctx.plugin_id}"
    name = ctx._package
    if name == public:
        return
    # 发布时连同相对导入的基准一起切换，避免 .late 与公开名各加载一份。
    # 保留本代私有别名至卸载，以便 setup 时定义的类仍能按 __module__ 找回。
    aliases = {}
    for key in _package_keys(name):
        module = sys.modules[key]
        alias = public + key[len(name):]
        aliases[alias] = module
        if getattr(module, "__name__", None) == key:
            module.__name__ = alias
            spec = module.__spec__
            if isinstance(spec, importlib.machinery.ModuleSpec):
                spec.name = alias
                module.__package__ = spec.parent
                if isinstance(spec.loader, importlib.machinery.SourceFileLoader):
                    spec.loader.name = alias
    stale = set(_package_keys(public)) - aliases.keys()
    sys.modules.update(aliases)
    for key in stale:
        sys.modules.pop(key, None)


def _retire(ctx: PluginContext, *, replaced: bool = False) -> None:
    with _discover_lock:
        # 同一 id 的新旧插件可能同时存在，移除旧版时保留候选的注册和任务。
        for key in [key for key in _services if key[1] is ctx]:
            del _services[key]
        for event, subscribers in list(_event_subs.items()):
            kept = [(owner, fn) for owner, fn in subscribers if owner is not ctx]
            if kept:
                _event_subs[event] = kept
            else:
                del _event_subs[event]
        same_id = any(c is not ctx and c.plugin_id == ctx.plugin_id for c in _loaded or ())
        owner = ctx if replaced or same_id else None
    plugin_settings.remove_listeners(ctx.plugin_id, owner=owner)
    tasks = sys.modules.get(f"{__package__}.tasks")
    if tasks is not None:
        try:
            tasks.cancel_for_plugin(ctx.plugin_id, owner=owner)
        except Exception as exc:
            print(f"[plugin:{ctx.plugin_id}] 取消后台任务失败：{type(exc).__name__}", file=sys.stderr)
    worker_obj = getattr(ctx, "_worker", None)
    if worker_obj is not None:
        worker_obj.close()
        return
    callbacks, ctx._retire_callbacks = getattr(ctx, "_retire_callbacks", []), []
    for fn in reversed(callbacks):
        try:
            fn()
        except (Exception, SystemExit) as exc:
            print(f"[plugin:{ctx.plugin_id}] 退役回调失败：{type(exc).__name__}", file=sys.stderr)
    public = f"agentbridge_plugin_{ctx.plugin_id}"
    package = getattr(ctx, "_package", None)
    if package is None:
        return
    if not replaced and sys.modules.get(public) is sys.modules.get(package):
        _drop_package(public)
    if package != public:
        _drop_package(package)


def _publish_loaded(loaded):
    """在发现锁内发布。每一代索引仅对应同一份上下文列表，不缓存结果或权限。"""
    global _loaded, _capability_index
    by_name = {}
    for ctx in loaded:
        for cap in ctx._capabilities:
            by_name.setdefault(cap["name"], []).append((ctx, cap))
    _capability_index = (loaded, by_name)
    _loaded = loaded


def _scan(previous, errors):
    """先读齐清单，再执行任何入口。读取中断不能作为插件已删除的依据。"""
    state, base = _plugins_root_state()
    if state != "ok":
        if state == "unsafe":
            print("[plugins] 插件目录不可信，跳过扫描", file=sys.stderr)
        return [], []
    errors.extend(e for e in _errors if e.get("kind") == "close_failed" and e["dir"] in previous)
    kept = [previous[e["dir"]] for e in errors]
    skip = set(_disabled_ids()) | {ctx.plugin_id for ctx in kept}
    candidates = []
    with os.scandir(base) as it:
        for entry in sorted(it, key=lambda e: e.name):
            if entry.name.startswith(("_", ".")) or entry.name in skip or not _dir_entry_safe(entry):
                continue
            directory = Path(entry.path)
            try:
                manifest = _manifest_info(directory, scanning=True)
            except ValueError as exc:
                errors.append(dict(_entry_error(entry.name, str(exc), "activate"), category="manifest"))
                continue
            if manifest is not None:
                candidates.append((directory, manifest))
    return kept, candidates


def discover(refresh: bool = False) -> list[PluginContext]:
    global _errors, _loading
    if _in_worker:
        raise RuntimeError("进程插件不支持重新发现或跨插件调用")
    if _loaded is not None and not refresh:
        return _loaded
    with _discover_lock:
        if _loading:
            return list(_loaded or [])
        if _loaded is not None and not refresh:
            return _loaded

        previous = {ctx.plugin_id: ctx for ctx in _loaded or ()}
        _loading = True
        errors = []
        loaded = []
        try:
            try:
                loaded, candidates = _scan(previous, errors)
            except OSError as exc:
                _errors = _replace_error(_entry_error("", f"插件扫描失败：{type(exc).__name__}", "scan_failed"))
                return _loaded or []
            for directory, manifest in candidates:
                ctx, error = _activate_context(directory, manifest=manifest, publish=False,
                                               previous=previous.get(directory.name))
                if ctx is not None:
                    loaded.append(ctx)
                if error is not None:
                    error["trace"] = error["trace"][-800:]
                    errors.append(error)
                    action = "刷新失败，保留旧版" if ctx is not None else "跳过"
                    print(f"[plugins] {action} {directory.name}: {error['error']}", file=sys.stderr)
        except BaseException:
            for ctx in loaded:
                if previous.get(ctx.plugin_id) is not ctx and _retire_context(ctx):
                    print(f"[plugins] 清理失败 {ctx.plugin_id}", file=sys.stderr)
            raise
        finally:
            _loading = False
        loaded.sort(key=lambda ctx: ctx.plugin_id)
        current = {ctx.plugin_id: ctx for ctx in loaded}
        for ctx in loaded:
            if ctx._worker is None and previous.get(ctx.plugin_id) is not ctx:
                _publish_package(ctx)
        _errors = errors
        _publish_loaded(loaded)
        for pid, old in previous.items():
            new = current.get(pid)
            if old is new:
                continue
            replaced = new is not None and new._worker is None
            if _retire_context(old, replaced=replaced):
                print(f"[plugins] 退役失败 {pid}", file=sys.stderr)
        if refresh:
            _retry_retiring_failed()
        return _loaded


def _activate_context(directory: Path, *, manifest=None, publish: bool = True, previous=None):
    global _loading
    previous_loading = _loading
    _loading = True
    ctx = fallback = None
    try:
        ctx, entry = _prepare(directory, manifest)
        if ctx.manifest.get("execution") == "process":
            from .worker import attach
            attach(ctx, entry)
        else:
            # 扫描刷新只在本地入口执行失败时回退，仍严格处理清单错误和进程插件。
            if previous is not None and previous.root == directory and previous._worker is None:
                fallback = previous
            _setup_local(ctx, entry)
            if publish:
                _publish_package(ctx)
        return ctx, None
    except (Exception, SystemExit) as exc:
        worker = getattr(ctx, "_worker", None)
        if getattr(worker, "_children", None):
            _retiring_failed.add(ctx)
        try:
            error_text = f"{type(exc).__name__}: {exc}"
            trace = traceback.format_exc()[-1500:]
        except BaseException as formatting:
            error_text = f"{type(exc).__name__}，异常描述不可用：{type(formatting).__name__}"
            trace = ""
        category = _error_category(exc, error_text)
        try:
            plugin_logs.log(directory.name, "error", error_text, category=category, detail=trace)
        except (OSError, RuntimeError, OverflowError) as failure:
            error_text += f"，写入日志失败：{type(failure).__name__}"
        return fallback, {
            "dir": directory.name,
            "error": error_text,
            "trace": trace,
            "kind": "reload_fallback" if fallback is not None else "activate",
            "category": category,
        }
    finally:
        _loading = previous_loading


def _retire_context(ctx, *, replaced: bool = False) -> str:
    global _loading
    previous_loading = _loading
    _loading = True
    try:
        _retire(ctx, replaced=replaced)
        with _discover_lock:
            _retiring_failed.discard(ctx)
        return ""
    except Exception:
        with _discover_lock:
            _retiring_failed.add(ctx)
        return traceback.format_exc()[-1500:]
    finally:
        _loading = previous_loading


def _retry_retiring_failed():
    worker = sys.modules.get(f"{__package__}.worker")
    if worker is not None:
        try:
            worker.retry_pending()
        except Exception as exc:
            print(f"[plugins] 重试关闭进程插件失败：{type(exc).__name__}", file=sys.stderr)
    with _discover_lock:
        for ctx in _retiring_failed.difference(_loaded or ()):
            _retire_context(ctx)


def _publish_change(plugin_id, candidate=None):
    """调用方持有管理锁和发现锁，同步替换上下文、能力索引及诊断。"""
    global _errors
    current = [ctx for ctx in _loaded or () if ctx.plugin_id != plugin_id]
    if candidate is not None:
        current.append(candidate)
        current.sort(key=lambda ctx: ctx.plugin_id)
    _publish_loaded(current)
    _errors = [e for e in _errors if e.get("dir") != plugin_id]


def _retire_before_change(old, candidate=None):
    global _errors
    replaced = candidate is not None and candidate._worker is None
    trace = _retire_context(old, replaced=replaced)
    if trace:
        if candidate is not None:
            _retire_context(candidate)
        pid = old.plugin_id
        entry = _set_close_failed(pid, trace, _error_for(pid))
        _errors = _replace_error(entry)
        raise CliError("plugin_error", entry["error"])
    if replaced:
        _publish_package(candidate)


def _restore_after_failure(plugin_id, directory, old_errors, old_disabled=None):
    global _errors
    if old_disabled is not None:
        try:
            _write_disabled(old_disabled)
        except Exception as exc:
            print(f"[plugin:{plugin_id}] 还原启用状态失败：{type(exc).__name__}", file=sys.stderr)
    _errors = list(old_errors)
    if directory is None:
        return
    restored = err = None
    if _path_safe_dir(directory) is not None:
        restored, err = _activate_context(directory)
    _publish_change(plugin_id, restored)
    if restored is None:
        message = "重新加载失败" if old_disabled is not None else "插件加载失败"
        entry = dict(err) if isinstance(err, dict) else _entry_error(plugin_id, message, "activate")
        entry.update(dir=plugin_id, kind="activate")
        entry.setdefault("error", message)
        entry.setdefault("trace", "")
        _errors = _replace_error(entry)


def _disable_plugin(plugin_id, target, *, uninstall_dir=None):
    old_disabled = _disabled_ids()
    old_errors = list(_errors)
    restore_dir = None
    if target is not None:
        restore_dir = uninstall_dir or target.root
        _retire_before_change(target)
    try:
        _write_disabled(sorted(set(old_disabled) | {plugin_id}))
    except Exception:
        _restore_after_failure(plugin_id, restore_dir, old_errors,
                               old_disabled if uninstall_dir is not None else None)
        raise CliError("plugin_error", "保存插件状态失败") from None
    _publish_change(plugin_id)
    return restore_dir, old_errors, old_disabled


@contextlib.contextmanager
def _management(*, scan=True):
    # 与发现共用一把锁。setup 和退役回调可读取快照，不能嵌套修改活动实例。
    with _discover_lock:
        if _loading:
            raise CliError("plugin_error", "插件加载或退役期间不能修改插件状态")
        if scan and _loaded is None:
            discover()
            if _loaded is None:
                raise CliError("plugin_error", "首次扫描未完成，请重试")
        yield


@contextlib.contextmanager
def _manage_plugin(plugin_id):
    if not isinstance(plugin_id, str) or not _PLUGIN_ID.match(plugin_id):
        raise CliError("bad_param", "插件 ID 不合法")
    with _management():
        _retry_retiring_failed()
        yield next((ctx for ctx in _loaded if ctx.plugin_id == plugin_id), None)


def set_enabled(plugin_id: str, enabled: bool) -> dict:
    global _errors
    with _manage_plugin(plugin_id) as target:
        if not enabled:
            if target is None:
                _plugin_dir(plugin_id, require_manifest_id=False)
            _disable_plugin(plugin_id, target)
            return {"id": plugin_id, "enabled": False, "loaded": False}

        directory, manifest = _plugin_dir(plugin_id)
        disabled = _disabled_ids()
        if plugin_id in disabled:
            _write_disabled([pid for pid in disabled if pid != plugin_id])
        old_err = _error_for(plugin_id) or {}
        if target is not None:
            if old_err.get("kind") == "close_failed":
                raise CliError("plugin_error", "停止插件失败，请重试关闭或重启服务")
            if old_err.get("kind") != "reload_fallback":
                return {"id": plugin_id, "enabled": True, "loaded": True, "fallback": False}
        candidate, err = _activate_context(directory, manifest=manifest, publish=target is None)
        if candidate is None:
            if target is None:
                _errors = _replace_error(err or _entry_error(plugin_id, "插件加载失败", "activate"))
                return {"id": plugin_id, "enabled": True, "loaded": False, "fallback": False}
            error = _entry_error(plugin_id, (err or {}).get("error") or old_err.get("error", ""),
                                 "reload_fallback", (err or {}).get("trace") or old_err.get("trace", ""))
            _errors = _replace_error({**old_err, **error})
            return {"id": plugin_id, "enabled": True, "loaded": True, "fallback": True}
        if target is not None:
            _retire_before_change(target, candidate)
        _publish_change(plugin_id, candidate)
        return {"id": plugin_id, "enabled": True, "loaded": True, "fallback": False}


def uninstall(plugin_id: str) -> dict:
    global _errors
    from . import plugin_packages
    with _manage_plugin(plugin_id) as target, plugin_packages._registry_change() as registry:
        directory, _ = _plugin_dir(plugin_id, require_manifest_id=False)
        _check_tree_no_links(directory)
        had_manifest = _manifest_regular(directory) == "present"
        restore_dir, old_errors, old_disabled = _disable_plugin(plugin_id, target, uninstall_dir=directory)
        try:
            directory2, _ = _plugin_dir(plugin_id, require_manifest_id=False)
            _check_tree_no_links(directory2)
            if directory2 != directory:
                raise CliError("bad_param", "插件目录已变化")
        except Exception:
            _errors = _replace_error(_entry_error(plugin_id, "插件目录已变化或不安全，插件保持关闭", "close_failed"))
            raise CliError("plugin_error", "插件目录已变化或不安全，插件保持关闭") from None
        try:
            archive_name, warnings = _move_plugin_directory(
                directory,
                config.state_dir("plugins-removed"),
                "%s-%s" % (plugin_id, time.strftime("%Y%m%d-%H%M%S", time.gmtime())),
                had_manifest,
            )
        except Exception as exc:
            if isinstance(exc, _MoveFailure) and exc.keep_disabled:
                _errors = _replace_error(_entry_error(plugin_id, "移动校验失败且无法还原，插件已保留关闭状态", "close_failed"))
                raise CliError("plugin_error", "无法移出插件目录，插件已保留关闭状态", hint="归档：%s" % (exc.archive or "plugins-removed")) from None
            _restore_after_failure(plugin_id, restore_dir, old_errors, old_disabled)
            raise CliError("plugin_error", "无法移出插件目录，插件可能仍被占用", hint="可先关闭插件或重启服务后重试。") from None
        if registry["packages"].pop(plugin_id, None) is not None:
            try:
                plugin_packages._registry_save(registry)
            except OSError as exc:
                warnings.append(f"卸载已归档，旧登记清理失败：{type(exc).__name__}")
        return {"id": plugin_id, "removed": True, "archive": archive_name, "warnings": warnings}


def _catalog_locked(loaded, errors):
    try:
        state, base = _plugins_root_state()
        if state != "ok":
            if state == "unsafe":
                print("[plugins] 插件目录不可信，快照为空", file=sys.stderr)
            return None
        with os.scandir(base) as it:
            directories = {e.name: e.path for e in it if _PLUGIN_ID.match(e.name) and _dir_entry_safe(e)}
    except OSError as exc:
        directories = {ctx.plugin_id: ctx.root for ctx in loaded}
        if not any(e.get("kind") == "scan_failed" for e in errors):
            errors.append(_entry_error("", f"插件目录读取失败：{type(exc).__name__}", "scan_failed"))
    return build_catalog(directories, loaded, errors, set(_disabled_ids()), valid_id=_PLUGIN_ID.match,
                         valid_capability=CAP_NAME_RE.fullmatch, read_manifest=_manifest_info)


def snapshot() -> dict:
    discover()
    with _discover_lock:
        loaded = _loaded or ()
        errors = list(_errors)
        catalog = _catalog_locked(loaded, errors)
        if catalog is None:
            return {"plugins": [], "panels": [], "errors": [], "catalog": []}
        errors_out = []
        for item in errors:
            if not isinstance(item, dict):
                continue
            err_text = _public_error(item.get("error"))
            cat = _clean_text(item.get("category"), 32, "", scrub=True)
            if not cat:
                cat = "permission" if "权限" in err_text else ("manifest" if "清单" in err_text else "runtime")
            entry = {
                "dir": _clean_text(item.get("dir"), 64, "", scrub=True),
                "error": err_text,
                "trace": _clean_text(item.get("trace"), 800, "", scrub=True),
                "kind": _clean_text(item.get("kind"), 32, "", scrub=True),
                "category": cat,
            }
            if cat == "manifest":
                entry["repair"] = "检查 manifest.json 的 settings/permissions/ui 字段格式与示例。"
            elif cat == "permission":
                entry["repair"] = "在 manifest.json 声明对应 permissions（fs/http/git/python/shell 等）。"
            errors_out.append(entry)
        return {
            "plugins": _build_summary(loaded, catalog),
            "panels": _build_panels(loaded),
            "errors": errors_out,
            "catalog": catalog,
        }


def catalog() -> list[dict]:
    discover()
    with _discover_lock:
        return _catalog_locked(_loaded or (), list(_errors)) or []


def is_local_admin_context() -> bool:
    remote = current_remote()
    return current_role() == "admin" and isinstance(remote, str) and bool(remote) and is_loopback(remote)


def restart_worker(plugin_id: str) -> None:
    """清除单插件熔断并回收空闲进程；下次调用重新初始化，不影响其他插件。"""
    with _manage_plugin(plugin_id) as ctx:
        if ctx is None or ctx._worker is None:
            raise CliError("not_found", f"未加载进程插件 {plugin_id}")
        ctx._worker.restart()


def errors() -> list[dict]:
    discover()
    return _errors


def all_routes() -> list[tuple[str, str, Callable]]:
    out = []
    seen: dict[tuple[str, str], str] = {}
    for ctx in discover():
        for method, path, fn in ctx._routes:
            key = (method, path)
            if key in seen:
                print(
                    f"[plugins] 路由冲突 {method} {path}：保留 {seen[key]}，跳过 {ctx.plugin_id}",
                    file=sys.stderr,
                )
                continue
            seen[key] = ctx.plugin_id
            out.append((method, path, fn))
    return out


def all_statics() -> list[tuple[str, Path]]:
    out = []
    for ctx in discover():
        out.extend(ctx._statics)
    return out


def panels() -> list[dict]:
    return _build_panels(discover())


def _arity(handler: Callable) -> int:
    try:
        params = inspect.signature(handler).parameters.values()
    except (TypeError, ValueError):
        return 2
    return sum(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD) for p in params)


def _invoke(handler: Callable, *args, arity: int | None = None) -> Any:
    if arity is None:
        arity = _arity(handler)
    result = handler(*args[:arity])
    return asyncio.run(result) if inspect.isawaitable(result) else result


def call_route(handler: Callable, query: dict, body: dict | None = None) -> Any:
    """核心与插件共享 0/1/2 参数路由调用约定。"""
    return _invoke(handler, query, {} if body is None else body)


def _entries(name=None, plugin=None):
    loaded = discover()
    indexed, by_name = _capability_index
    if name is not None and loaded is indexed:
        entries = by_name.get(name, ())
        if not plugin:
            return entries
        return [(ctx, cap) for ctx, cap in entries if ctx.plugin_id == plugin]
    # 完整枚举、并发换代或外部替换的列表以 discover 返回的快照为准。
    return [(ctx, cap) for ctx in loaded if not plugin or ctx.plugin_id == plugin
            for cap in ctx._capabilities if name is None or cap["name"] == name]


def _describe(ctx, cap):
    return {
        "plugin": ctx.plugin_id,
        "plugin_name": ctx.manifest.get("name", ctx.plugin_id),
        "path_keys": list(cap["path_keys"]),
        "name": cap["name"],
        "title": cap["title"],
        "kind": cap["kind"],
        "scope": cap["scope"],
        "admin_only": cap["admin_only"],
        "description": cap["description"],
        "payload": cap["payload"],
        "result": cap["result"],
    }


def capabilities(kind: str | None = None) -> list[dict]:
    """列出所有插件注册的能力（不含 handler）。kind 非法时报 bad_param。"""
    if kind is not None and kind not in CAP_KINDS:
        raise CliError("bad_param", f"能力 kind 不支持：{kind!r}")
    out = [_describe(ctx, cap) for ctx, cap in _entries() if not kind or cap['kind'] == kind]
    return sorted(out, key=lambda item: (item['plugin'], item['name']))


def capability_providers(name: str) -> list[dict]:
    providers = [_describe(ctx, cap) for ctx, cap in _entries(str(name or ''))]
    if len(providers) > 1:
        providers.sort(key=lambda item: item['plugin'])
    return providers


def call_capability(name: str, payload: dict | None = None, plugin: str | None = None) -> dict:
    """调用插件能力：校验权限/作用域，返回 `{plugin, name, result}`。"""
    payload = {} if payload is None else payload
    if not isinstance(payload, dict):
        raise CliError("bad_param", "能力 payload 必须是 JSON 对象")
    name = str(name or "")
    matches = _entries(name, plugin)
    if not matches:
        suffix = f"（插件 {plugin}）" if plugin else ""
        raise CliError("capability_not_found", f"没有能力 {name}{suffix}")
    if len(matches) > 1:
        raise CliError(
            "capability_ambiguous",
            f"能力 {name} 有多个提供者，请指定 plugin",
            data={"providers": [m[0].plugin_id for m in matches]},
        )
    ctx, cap = matches[0]
    role, remote = current_role(), current_remote()
    if role is None and remote is not None:
        raise CliError("forbidden", f"请求上下文缺少角色，拒绝调用能力 {name}")
    if cap["admin_only"] and role not in ("admin", None):
        raise CliError("forbidden", f"只读会话不能调用管理员能力 {name}")
    local = cap["scope"] == "local" or any(
        payload.get(k) not in (None, "") for k in cap["path_keys"]
    )
    if local and not is_loopback(remote):
        raise CliError("forbidden", f"能力 {name} 只允许本机调用")
    try:
        # 缓存与插件上下文同寿命。首次授权调用才解析签名，避免改动 worker 元数据。
        handler = cap["handler"]
        arities = getattr(ctx, "_capability_arities", {})
        cached = arities.get(name)
        if cached is None or cached[0] is not handler:
            arities[name] = cached = (handler, _arity(handler))
        result = _invoke(handler, payload, arity=cached[1])
    except CliError:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"[plugins] 能力 {ctx.plugin_id}.{name} 失败: {exc}", file=sys.stderr)
        raise CliError(
            "capability_failed",
            f"{ctx.plugin_id}.{name}: 调用失败" if current_role() else str(exc),
        )
    projector = cap.get("public") or safe_public
    try:
        result = projector(result)
    except Exception as exc:  # noqa: BLE001
        print(f"[plugins] 能力 {ctx.plugin_id}.{name} 投影失败: {exc}", file=sys.stderr)
        raise CliError("capability_failed", f"{ctx.plugin_id}.{name}: 投影失败")
    return {"plugin": ctx.plugin_id, "name": name, "result": result}


def run_hooks(name: str, payload: Any) -> Any:
    """依次跑钩子；返回值不为 None 就替换 payload（支持链式）。"""
    for ctx in discover():
        for fn in ctx._hooks.get(name, []):
            try:
                result = fn(payload)
                if result is not None:
                    payload = result
            except Exception as exc:  # noqa: BLE001
                print(f"[plugin:{ctx.plugin_id}] 钩子 {name} 失败: {exc}", file=sys.stderr)
    return payload


def settings_schema(plugin_id: str) -> list[dict]:
    """读取插件声明的 settings schema（已加载用内存对象，未加载读清单校验）。"""
    if not isinstance(plugin_id, str) or not _PLUGIN_ID.match(plugin_id):
        raise CliError("bad_param", "插件 ID 不合法")
    for ctx in discover():
        if ctx.plugin_id == plugin_id:
            return list(ctx.settings_schema or [])
    directory = _plugin_dir_path(plugin_id)
    try:
        manifest = _manifest_info(directory)
        raw = manifest.get("settings") if isinstance(manifest, dict) else None
        if raw is None:
            return []
        return plugin_settings.validate_schema(raw) or []
    except (ValueError, plugin_settings.SettingsSchemaError) as exc:
        raise CliError("bad_param", f"插件设置声明不合法：{exc}") from None


def settings_overview() -> list[dict]:
    """设置页用：列出所有声明了 settings 的插件及当前有效值。"""
    loaded = {ctx.plugin_id: ctx for ctx in discover()}
    out = []
    for item in catalog():
        pid = item.get("id")
        if not isinstance(pid, str):
            continue
        schema = None
        ctx = loaded.get(pid)
        if ctx is not None:
            schema = list(ctx.settings_schema or [])
        elif item.get("settings_count"):
            try:
                directory = _plugin_dir_path(pid)
                manifest = _manifest_info(directory)
                schema = plugin_settings.validate_schema(manifest.get("settings")) or []
            except Exception:
                schema = None
        if not schema:
            continue
        info = plugin_settings.get_all(pid, schema)
        out.append({
            "id": pid,
            "name": item.get("name") or pid,
            "status": item.get("status", ""),
            "schema": schema,
            "values": info["values"],
            "saved": info["saved"],
            "error": info["error"],
        })
    out.sort(key=lambda x: x["id"])
    return out


def summary() -> list[dict]:
    return _build_summary(discover())


def reload_plugin(plugin_id: str) -> dict:
    """重新加载单个已启用插件：先激活新候选，成功后再退役旧上下文；失败保留旧版。"""
    global _errors
    with _manage_plugin(plugin_id) as old:
        if plugin_id in _disabled_ids():
            raise CliError("bad_param", "插件已关闭，请先启用再重新加载")
        directory, manifest = _plugin_dir(plugin_id)
        # 旧上下文在候选成功前保持可用（与 discover(refresh=True) 的 reload_fallback 一致）。
        candidate, err = _activate_context(directory, manifest=manifest, publish=old is None)
        if candidate is None:
            entry = dict(err or _entry_error(plugin_id, "插件重新加载失败", "activate"))
            entry["dir"] = plugin_id
            if old is not None:
                entry["kind"] = "reload_fallback"
                _errors = _replace_error(entry)
                return {"id": plugin_id, "loaded": True, "fallback": True,
                        "version": old.manifest.get("version", ""),
                        "error": _public_error(entry.get("error"))}
            _errors = _replace_error(entry)
            return {"id": plugin_id, "loaded": False, "error": _public_error(entry.get("error"))}
        if old is not None:
            _retire_before_change(old, candidate)
        _publish_change(plugin_id, candidate)
        return {"id": plugin_id, "loaded": True, "version": candidate.manifest.get("version", "")}


def ui_slots() -> list[dict]:
    """当前已加载插件贡献的顶栏/状态槽位（插件禁用/卸载后自动消失）。"""
    out = []
    for ctx in discover():
        for item in ctx._ui_slots:
            row = dict(item)
            row["plugin_id"] = ctx.plugin_id
            out.append(row)
    out.sort(key=lambda x: (int(x.get("order", 100)), x["plugin_id"], x["id"]))
    return out


def ui_drops() -> list[dict]:
    out = []
    for ctx in discover():
        for item in ctx._drops:
            out.append(dict(item))
    out.sort(key=lambda x: (x["plugin_id"], x["id"]))
    return out


def route_owner(method: str, path: str) -> str | None:
    for ctx in discover():
        for m, p, _fn in ctx._routes:
            if m == method and p == path:
                return ctx.plugin_id
    return None


def diagnose_plugins() -> dict:
    """插件中心诊断摘要：加载错误 + 日志统计 + 本地包注册表。"""
    from . import plugin_logs, plugin_packages
    snap = snapshot()
    return {
        "errors": snap.get("errors", []),
        "logs": plugin_logs.stats(),
        "packages": plugin_packages.registry_snapshot().get("packages", {}),
        "slots": len(ui_slots()),
        "drops": len(ui_drops()),
    }
