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
import tempfile
import threading
import weakref
import time
import traceback
from pathlib import Path
from typing import Any, Callable

from . import __version__, config

API_VERSION = 2

_PLUGIN_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
_PLAIN = re.compile(r"[\x00-\x1f\x7f<>]")

# 能力总线：名字 <domain>.<verb>，kind/scope 受控；handler 必须是同步函数。
CAP_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,3}$")
CAP_KINDS = {"source", "sink", "inventory", "action"}
CAP_SCOPES = {"any", "local"}
_PATH_KEYS = {"path", "file_path", "installed_to", "config_path", "output_dir",
              "_file", "file", "source_file", "spec_path", "api_path", "backup_dir", "data_root"}
_URL_PREFIXES = ("http://", "https://")

_loaded: list["PluginContext"] | None = None
_errors: list[dict] = []
_discover_lock = threading.RLock()
_plugin_limits = weakref.WeakValueDictionary()
_loading = False
_in_worker = False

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
    if not addr:
        return True  # CLI / 本地脚本
    return addr in ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1")


def safe_public(value):
    """能力结果的默认安全投影：去路径键与本机绝对路径值。

    盘符/UNC、file: URI、POSIX 绝对路径（`/...`）一律隐藏；`http/https`
    与相对串保留。不能按 `/` 泛匹配，否则相对路径 `sub/a.png` 会被误伤。
    """

    def scrub(v):
        if isinstance(v, dict):
            out = {}
            for k, val in v.items():
                if str(k) in _PATH_KEYS:
                    continue
                if k == "source" and isinstance(val, dict):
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


class PluginStore:
    """插件私有 KV 存储（`.state/plugins/<id>.json`，随机 tmp + 锁 + 原子替换）。"""

    def __init__(self, plugin_id: str):
        self.dir = config.state_dir("plugins")
        self.path = self.dir / f"{plugin_id}.json"
        self.lock_path = self.dir / f"{plugin_id}.json.lock"

    # ---- 跨进程锁 ----
    @contextlib.contextmanager
    def _locked(self, timeout: float = 5.0):
        self.dir.mkdir(parents=True, exist_ok=True)
        fh = open(self.lock_path, "a+b")
        deadline = time.time() + timeout
        locked = False
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.time() >= deadline:
                    break
                time.sleep(0.05)
        try:
            yield locked
        finally:
            if locked:
                try:
                    if os.name == "nt":
                        import msvcrt

                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            fh.close()

    def _read(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    def get(self, key: str, default=None):
        return self._read().get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.update({key: value})

    def update(self, values: dict) -> dict:
        if not isinstance(values, dict):
            raise TypeError("PluginStore.update 需要 dict")
        with self._locked() as locked:
            if not locked:
                raise RuntimeError(f"插件存储锁超时：{self.path.name}")
            data = self._read()
            data.update(values)
            fd, tmp = tempfile.mkstemp(
                prefix=f".{self.path.stem}-", suffix=".tmp", dir=str(self.dir)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(json.dumps(data, ensure_ascii=False, indent=2))
                    fh.flush()
                    try:
                        os.fsync(fh.fileno())
                    except OSError:
                        pass
                os.replace(tmp, self.path)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
            return data

    def all(self) -> dict:
        return self._read()


class PluginContext:
    def __init__(self, plugin_id: str, root: Path, manifest: dict):
        self.plugin_id = plugin_id
        self.root = root
        self.manifest = manifest
        self.store = PluginStore(plugin_id)
        self._worker = None
        self._retire_callbacks = []
        self._commands: list[Callable] = []
        self._routes: list[tuple[str, str, Callable]] = []
        self._statics: list[tuple[str, Path]] = []
        self._hooks: dict[str, list[Callable]] = {}
        self._panels: list[dict] = []
        self._capabilities: list[dict] = []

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
        prefix = str(prefix or "").rstrip("/")
        own = f"/plugin/{self.plugin_id}"
        if prefix != own and not prefix.startswith(own + "/"):
            raise ValueError(f"插件静态目录只能挂在 {own}/ 下：{prefix}")
        self._statics.append((prefix, self.root / subdir))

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
        print(f"[plugin:{self.plugin_id}] {msg}", file=sys.stderr)

    def __repr__(self) -> str:
        return f"<Plugin {self.plugin_id} v{self.manifest.get('version')}>"


def plugins_root() -> Path:
    return Path(config.load()["_root"]) / "plugins"


def _prepare(directory: Path) -> tuple[PluginContext, Path]:
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if not isinstance(manifest, dict):
        raise ValueError("manifest.json 必须是对象")

    pid = str(manifest.get("id") or directory.name).strip()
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
    return PluginContext(pid, directory, manifest), entry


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
        _drop_package(mod_name)
        raise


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
    if ctx._worker is not None:
        ctx._worker.close()
        return
    callbacks, ctx._retire_callbacks = ctx._retire_callbacks, []
    for fn in reversed(callbacks):
        try:
            fn()
        except Exception:
            print(f"[plugin:{ctx.plugin_id}] 退役回调失败", file=sys.stderr)
    public = f"agentbridge_plugin_{ctx.plugin_id}"
    if not replaced and sys.modules.get(public) is sys.modules.get(ctx._package):
        _drop_package(public)
    if ctx._package != public:
        _drop_package(ctx._package)


def discover(refresh: bool = False) -> list[PluginContext]:
    global _loaded, _errors, _loading
    if _in_worker:
        raise RuntimeError("进程插件不支持重新发现或跨插件调用")
    # 刷新期间已有请求继续用上一版注册表，不等待新插件的 setup。
    if _loaded is not None and not refresh:
        return _loaded
    with _discover_lock:
        if _loading:
            return list(_loaded or [])
        if _loaded is not None and not refresh:
            return _loaded

        previous = {ctx.plugin_id: ctx for ctx in _loaded or ()}
        _loading = True
        loaded: list[PluginContext] = []
        errors: list[dict] = []
        try:
            base = plugins_root()
            if base.exists():
                for d in sorted(base.iterdir()):
                    if not d.is_dir() or d.name.startswith(("_", ".")):
                        continue
                    if not (d / "manifest.json").exists():
                        continue
                    fallback = None
                    try:
                        ctx, entry = _prepare(d)
                        if ctx.manifest.get("execution") == "process":
                            from .worker import attach
                            attach(ctx, entry)
                        else:
                            old = previous.get(d.name)
                            if old and old.root == d and old._worker is None:
                                fallback = old
                            _setup_local(ctx, entry)
                        loaded.append(ctx)
                    except (Exception, SystemExit) as exc:
                        # 仅同目录普通插件的导入/setup 失败保留上版。删除、切换执行方式、
                        # 清单校验失败都不能让旧代码继续提供服务。
                        if fallback is not None:
                            loaded.append(fallback)
                        errors.append(
                            {
                                "dir": d.name,
                                "error": f"{type(exc).__name__}: {exc}",
                                "trace": traceback.format_exc()[-800:],
                            }
                        )
                        action = "刷新失败，保留旧版" if fallback else "跳过"
                        print(f"[plugins] {action} {d.name}: {exc}", file=sys.stderr)
        except BaseException:
            for ctx in loaded:
                if previous.get(ctx.plugin_id) is not ctx:
                    _retire(ctx)
            raise
        finally:
            _loading = False
        current = {ctx.plugin_id: ctx for ctx in loaded}
        for ctx in loaded:
            if ctx._worker is None and previous.get(ctx.plugin_id) is not ctx:
                _publish_package(ctx)
        _errors = errors
        _loaded = loaded
        for pid, old in previous.items():
            new = current.get(pid)
            if old is not new:
                _retire(old, replaced=new is not None and new._worker is None)
        return _loaded


def restart_worker(plugin_id: str) -> None:
    """清除单插件熔断并回收空闲进程；下次调用重新初始化，不影响其他插件。"""
    for ctx in discover():
        if ctx.plugin_id == plugin_id and ctx._worker is not None:
            ctx._worker.restart()
            return
    from .output import CliError
    raise CliError("not_found", f"未加载进程插件 {plugin_id}")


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
    out = []
    for ctx in discover():
        for panel in ctx._panels:
            out.append({"plugin_id": ctx.plugin_id, **panel})
    out.sort(key=lambda p: (int(p.get("order", 100)), p.get("plugin_id", ""), p.get("id", "")))
    return out


@lru_cache(maxsize=512)
def _arity(handler: Callable) -> int:
    try:
        params = inspect.signature(handler).parameters.values()
    except (TypeError, ValueError):
        return 2
    return sum(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD) for p in params)


def _invoke(handler: Callable, *args) -> Any:
    result = handler(*args[:_arity(handler)])
    return asyncio.run(result) if inspect.isawaitable(result) else result


def call_route(handler: Callable, query: dict, body: dict | None = None) -> Any:
    """核心与插件共享 0/1/2 参数路由调用约定。"""
    return _invoke(handler, query, {} if body is None else body)


def _entries(name=None, plugin=None):
    for ctx in discover():
        if plugin and ctx.plugin_id != plugin:
            continue
        for cap in ctx._capabilities:
            if name is None or cap['name'] == name:
                yield ctx, cap


def _describe(ctx, cap):
    return dict(plugin=ctx.plugin_id, plugin_name=ctx.manifest.get('name', ctx.plugin_id),
                path_keys=list(cap['path_keys']), **{key: cap[key] for key in (
                    'name', 'title', 'kind', 'scope', 'admin_only', 'description', 'payload', 'result')})


def capabilities(kind: str | None = None) -> list[dict]:
    """列出所有插件注册的能力（不含 handler）。kind 非法时报 bad_param。"""
    from .output import CliError

    if kind is not None and kind not in CAP_KINDS:
        raise CliError("bad_param", f"能力 kind 不支持：{kind!r}")
    out = [_describe(ctx, cap) for ctx, cap in _entries() if not kind or cap['kind'] == kind]
    return sorted(out, key=lambda item: (item['plugin'], item['name']))


def capability_providers(name: str) -> list[dict]:
    providers = [_describe(ctx, cap) for ctx, cap in _entries(str(name or ''))]
    return sorted(providers, key=lambda item: item['plugin'])


def call_capability(name: str, payload: dict | None = None, plugin: str | None = None) -> dict:
    """调用插件能力：校验权限/作用域，返回 `{plugin, name, result}`。"""
    from .output import CliError

    payload = {} if payload is None else payload
    if not isinstance(payload, dict):
        raise CliError("bad_param", "能力 payload 必须是 JSON 对象")
    name = str(name or "")
    matches = list(_entries(name, plugin))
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
    if cap["admin_only"] and current_role() == "viewer":
        raise CliError("forbidden", f"只读会话不能调用写能力 {name}")
    local = cap["scope"] == "local" or any(
        payload.get(k) not in (None, "") for k in cap["path_keys"]
    )
    if local and not is_loopback(current_remote()):
        raise CliError("forbidden", f"能力 {name} 只允许本机调用")
    try:
        result = _invoke(cap["handler"], payload)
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


def summary() -> list[dict]:
    out = []
    for ctx in discover():
        out.append(
            {
                "id": ctx.plugin_id,
                "name": ctx.manifest.get("name", ctx.plugin_id),
                "version": ctx.manifest.get("version", ""),
                "api": int(ctx.manifest.get("api") or 1),
                "description": ctx.manifest.get("description", ""),
                **({"execution": "process", "worker": ctx._worker.status()} if ctx._worker else {}),
                "commands": len(ctx._commands),
                "routes": len(ctx._routes),
                "panels": [dict(p) for p in ctx._panels],
                "hooks": {k: len(v) for k, v in ctx._hooks.items()},
            }
        )
    return out
