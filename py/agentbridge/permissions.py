"""插件权限声明与宿主能力门面（K-09）。

这是「声明 + 门面校验 + 用户披露」，不是操作系统级沙箱：官方内置的 30 个旧插件
视为全权（不阻断），新插件/外装插件在清单里声明 permissions 后，通过
`ctx.facade.*` 调用受控能力；未声明就调用会被拒绝并记录到插件日志。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from . import config, pathsafe
from .output import CliError

# 旧版官方插件：视为全权，不做门面拦截（保持向后兼容）。
TRUSTED_BUILTINS = frozenset((
    "agent_gateway", "annotations", "batch", "civitai_hub", "creative_studio",
    "extractor", "gallery", "hello", "image", "intake", "lora", "lora_hub",
    "meta", "models", "preset", "previz", "prompt", "qqcollect", "qqinbox",
    "queue", "run", "setup", "status", "studio", "style", "tag_library",
    "toolflow", "viewer", "web", "workflow",
))

BOOL_KEYS = ("git", "python", "shell", "storage", "system", "metrics", "gallery")
ALLOWED_KEYS = frozenset(("fs", "http") + BOOL_KEYS)
_FS_MODES = frozenset(("read", "write"))
_REPAIR_HINT = "可用字段：fs（read/write 列表）、http（来源白名单）、git、python、shell、storage、system、metrics、gallery（布尔）。"

_PY_BASENAMES = frozenset(("python", "python.exe", "python3", "python3.exe", "uv", "uv.exe"))
_GIT_SUBCOMMANDS = frozenset((
    "clone", "fetch", "pull", "checkout", "rev-parse", "status", "remote", "log",
    "rev-list", "branch", "describe", "config", "show", "ls-files", "diff",
    "merge", "tag", "reset", "restore", "cat-file", "symbolic-ref", "rev-parse",
))
_FORBIDDEN_GIT_FLAGS = ("--upload-pack", "--receive-pack", "--exec", "--config-env")


class PluginPermissionDenied(CliError):
    def __init__(self, message: str, *, permission: str = "", target: str = ""):
        super().__init__("permission_denied", message,
                         hint="在插件 manifest.json 声明对应 permissions 后重试，或改用受控门面。")
        self.permission = permission
        self.target = target


class ManifestError(ValueError):
    """清单字段级校验错误（诊断台显示修复示例）。"""


def is_trusted(plugin_id: str) -> bool:
    return str(plugin_id or "") in TRUSTED_BUILTINS


def _origin(raw: str) -> str | None:
    if not isinstance(raw, str) or not raw or len(raw) > 200 or any(c.isspace() for c in raw):
        return None
    if "*" in raw:
        return None
    try:
        u = urllib.parse.urlsplit(raw)
        if u.scheme not in ("http", "https") or not u.hostname:
            return None
        if u.username is not None or u.password is not None:
            return None
        if u.path not in ("", "/") or u.query or u.fragment:
            return None
        host = u.hostname.lower()
        port = u.port
        if port is None or (u.scheme == "http" and port == 80) or (u.scheme == "https" and port == 443):
            return f"{u.scheme}://{host}"
        return f"{u.scheme}://{host}:{port}"
    except ValueError:
        return None


def _url_origin(url: str) -> str | None:
    """请求 URL 的来源（允许路径/查询串，拒绝凭据与非法字符）。"""
    if not isinstance(url, str) or not url or len(url) > 2048 or any(c.isspace() or ord(c) < 32 for c in url):
        return None
    try:
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            return None
        if u.username is not None or u.password is not None:
            return None
        host = u.hostname.lower()
        port = u.port
        if port is None or (u.scheme == "http" and port == 80) or (u.scheme == "https" and port == 443):
            return f"{u.scheme}://{host}"
        return f"{u.scheme}://{host}:{port}"
    except ValueError:
        return None


def validate_permissions(raw) -> dict | None:
    """校验 manifest.permissions；缺省返回 None（表示未声明）。"""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ManifestError("清单 permissions 必须是对象。" + _REPAIR_HINT)
    unknown = set(raw) - ALLOWED_KEYS
    if unknown:
        raise ManifestError(
            "清单 permissions 含未知字段：" + ", ".join(sorted(unknown)[:5]) + "。" + _REPAIR_HINT)
    out: dict = {}
    if "fs" in raw:
        value = raw["fs"]
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or any(x not in _FS_MODES for x in value):
            raise ManifestError('清单 permissions.fs 只能是 ["read"] 或 ["read","write"]')
        out["fs"] = sorted(set(value), key=_FS_MODES_order)
    if "http" in raw:
        value = raw["http"]
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or len(value) > 64:
            raise ManifestError("清单 permissions.http 必须是最多 64 项的来源白名单列表")
        origins = []
        for item in value:
            origin = _origin(item)
            if origin is None:
                raise ManifestError(
                    f"清单 permissions.http 来源不合法：{str(item)[:80]}；只接受 scheme://host[:port] 精确来源")
            origins.append(origin)
        out["http"] = sorted(set(origins))
    for key in BOOL_KEYS:
        if key in raw:
            if type(raw[key]) is not bool:
                raise ManifestError(f"清单 permissions.{key} 必须是布尔值 true/false")
            out[key] = raw[key]
    return out


def _FS_MODES_order(value: str) -> int:
    return 0 if value == "write" else 1


def summary(permissions: dict | None, trusted: bool) -> dict:
    return {
        "declared": permissions is not None,
        "trusted": bool(trusted),
        "permissions": permissions or {},
    }


def _is_link(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or pathsafe.is_reparse_info(info)


def _inside(path: Path, roots: list[Path]) -> bool:
    for root in roots:
        try:
            if pathsafe.is_within(root, path):
                return True
        except Exception:
            continue
    return False


class PluginFacade:
    """插件可调用的受控能力门面（ctx.facade）。"""

    def __init__(self, ctx):
        self._ctx = ctx
        self._lock = __import__("threading").RLock()

    # ---- 权限基础 ----
    @property
    def trusted(self) -> bool:
        return is_trusted(self._ctx.plugin_id)

    def declared(self) -> dict:
        perms = getattr(self._ctx, "permissions", None)
        return perms if isinstance(perms, dict) else {}

    def has(self, name: str, mode: str | None = None) -> bool:
        if self.trusted:
            return True
        perms = self.declared()
        if name == "fs":
            return mode in (perms.get("fs") or [])
        if name == "http":
            return bool(perms.get("http"))
        return bool(perms.get(name))

    def deny(self, permission: str, message: str, target: str = ""):
        from . import plugin_logs
        plugin_logs.log(self._ctx.plugin_id, "warning", message,
                        category="permission", detail=f"permission={permission} target={target}")
        raise PluginPermissionDenied(message, permission=permission, target=target)

    def _require_fs(self, mode: str, path: Path):
        if not self.has("fs", mode):
            self.deny("fs." + mode, f"插件 {self._ctx.plugin_id} 未声明 fs:{mode} 权限")
        roots = self.write_roots() if mode == "write" else self.read_roots()
        if not _inside(path, roots):
            self.deny("fs." + mode, f"路径不在插件允许范围内：{path.name}", str(path))

    def read_roots(self) -> list[Path]:
        roots = [Path(self._ctx.root).resolve(), config.state_dir()]
        cfg = config.load()
        for key in ("comfy_dir", "output_dir", "input_dir", "comfy_lora_dir"):
            p = config.path(key)
            if p is not None:
                roots.append(p)
        for extra in (cfg.get("shared_model_dirs") or []):
            if isinstance(extra, str) and extra.strip():
                try:
                    roots.append(Path(extra).expanduser().resolve())
                except (OSError, ValueError):
                    pass
        out = []
        seen = set()
        for root in roots:
            key = str(root).casefold()
            if key not in seen:
                seen.add(key)
                out.append(root)
        return out

    def write_roots(self) -> list[Path]:
        roots = [config.state_dir()]
        cfg = config.load()
        for key in ("comfy_dir", "output_dir", "comfy_lora_dir"):
            p = config.path(key)
            if p is not None:
                roots.append(p)
        for extra in (cfg.get("download_dirs") or []):
            if isinstance(extra, str) and extra.strip():
                try:
                    roots.append(Path(extra).expanduser().resolve())
                except (OSError, ValueError):
                    pass
        out = []
        seen = set()
        for root in roots:
            key = str(root).casefold()
            if key not in seen:
                seen.add(key)
                out.append(root)
        return out

    def _checked_path(self, raw, *, mode: str) -> Path:
        try:
            path = Path(os.path.expanduser(str(raw)))
        except (TypeError, ValueError):
            self.deny("fs." + mode, "路径不合法")
        if not path.is_absolute():
            path = Path(config.state_dir()) / path
        try:
            resolved = Path(os.path.realpath(str(path)))
        except (OSError, ValueError):
            self.deny("fs." + mode, "路径无法解析")
        if _is_link(path) or _is_link(resolved):
            self.deny("fs." + mode, f"不允许操作符号链接/联接点：{path.name}", str(path))
        self._require_fs(mode, resolved)
        return resolved

    # ---- 文件系统 ----
    def fs_read_bytes(self, raw, *, max_bytes: int = 4 * 1024 * 1024) -> bytes:
        path = self._checked_path(raw, mode="read")
        if not path.is_file():
            raise CliError("not_found", "文件不存在")
        if path.stat().st_size > max_bytes:
            raise CliError("too_large", f"文件超过 {max_bytes} 字节上限")
        return path.read_bytes()

    def fs_read_text(self, raw, *, max_bytes: int = 1024 * 1024, encoding: str = "utf-8") -> str:
        return self.fs_read_bytes(raw, max_bytes=max_bytes).decode(encoding, "replace")

    def fs_write(self, raw, data, *, max_bytes: int = 8 * 1024 * 1024) -> dict:
        path = self._checked_path(raw, mode="write")
        if isinstance(data, str):
            payload = data.encode("utf-8")
        elif isinstance(data, (bytes, bytearray)):
            payload = bytes(data)
        else:
            raise CliError("bad_param", "写入内容必须是文本或字节")
        if len(payload) > max_bytes:
            raise CliError("too_large", f"写入内容超过 {max_bytes} 字节上限")
        import tempfile
        path.parent.mkdir(parents=True, exist_ok=True)
        self._require_fs("write", Path(os.path.realpath(str(path.parent))))
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return {"path": str(path), "size": len(payload)}

    def fs_exists(self, raw) -> bool:
        try:
            path = self._checked_path(raw, mode="read")
        except CliError:
            return False
        return path.exists()

    # ---- HTTP ----
    def _require_http(self, url: str) -> str:
        if not self.has("http"):
            self.deny("http", f"插件 {self._ctx.plugin_id} 未声明 http 权限")
        origin = _url_origin(url)
        if origin is None or any(c.isspace() for c in url):
            self.deny("http", "HTTP 地址不合法（只允许无凭据的 http/https 地址）", url)
        allowed = self.declared().get("http") or []
        if origin not in allowed:
            self.deny("http", f"HTTP 来源不在白名单：{origin}", origin)
        return origin

    def http_request(self, url: str, *, method: str = "GET", headers: dict | None = None,
                     data: bytes | None = None, timeout: float = 10.0,
                     max_bytes: int = 2 * 1024 * 1024) -> dict:
        from . import plugin_logs
        origin = self._require_http(str(url))
        method = str(method or "GET").upper()
        if method not in ("GET", "HEAD", "POST"):
            raise CliError("bad_param", "门面只支持 GET/HEAD/POST")
        timeout = max(0.2, min(float(timeout), 30.0))
        max_bytes = max(1, min(int(max_bytes), 8 * 1024 * 1024))
        allow_origins = set(self.declared().get("http") or [])

        class Guarded(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, hdrs, newurl):
                new_origin = _url_origin(newurl)
                if new_origin not in allow_origins:
                    plugin_logs.log(self_ctx.plugin_id, "warning",
                                    f"HTTP 重定向超出白名单：{new_origin}", category="permission")
                    raise PluginPermissionDenied("HTTP 重定向来源不在白名单", permission="http.http",
                                                 target=str(new_origin))
                return super().redirect_request(req, fp, code, msg, hdrs, newurl)

        self_ctx = self._ctx
        safe_headers = {}
        for k, v in (headers or {}).items():
            if str(k).lower() not in ("accept", "authorization", "content-type", "user-agent", "range"):
                continue
            text = str(v)
            if "\n" in text or "\r" in text or len(text) > 4096:
                raise CliError("bad_param", "请求头不合法")
            safe_headers[str(k)] = text
        safe_headers.setdefault("User-Agent", "BridgeStudio-Plugin")
        req = urllib.request.Request(str(url), data=data, headers=safe_headers, method=method)
        opener = urllib.request.build_opener(Guarded)
        try:
            with opener.open(req, timeout=timeout) as resp:
                status = int(getattr(resp, "status", 200) or 200)
                final_url = resp.geturl()
                if _url_origin(final_url) not in allow_origins:
                    self.deny("http", "HTTP 最终地址不在白名单", str(final_url))
                raw = resp.read(max_bytes + 1)
                if len(raw) > max_bytes:
                    raise CliError("response_too_large", f"响应超过 {max_bytes} 字节上限")
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return {"status": status, "headers": hdrs, "body": raw, "url": final_url}
        except PluginPermissionDenied:
            raise
        except CliError:
            raise
        except Exception as exc:  # noqa: BLE001 - 网络错误统一成可读错误
            raise CliError("http_failed", f"HTTP 请求失败：{type(exc).__name__}") from None

    def http_get_json(self, url: str, *, headers: dict | None = None, timeout: float = 10.0,
                      max_bytes: int = 2 * 1024 * 1024):
        res = self.http_request(url, method="GET", headers=headers, timeout=timeout, max_bytes=max_bytes)
        try:
            return json.loads(res["body"].decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise CliError("bad_response", "HTTP 响应不是合法 JSON") from None

    # ---- Python / Git / Shell / Metrics ----
    def _allowed_executable(self, name: str) -> bool:
        if os.path.basename(name).lower() in _PY_BASENAMES:
            return True
        configured = str(config.load().get("comfy_python") or "").strip()
        try:
            if configured and Path(name).resolve() == Path(configured).expanduser().resolve():
                return True
        except (OSError, ValueError):
            pass
        return False

    def python_run(self, argv: list[str], *, cwd=None, timeout: float = 120.0,
                   env: dict | None = None, handle=None) -> dict:
        if not self.has("python"):
            self.deny("python", f"插件 {self._ctx.plugin_id} 未声明 python 权限")
        if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(x, str) and x for x in argv):
            raise CliError("bad_param", "python_run 需要非空参数列表")
        exe = argv[0]
        if not self._allowed_executable(exe):
            self.deny("python", f"不允许执行该程序：{Path(exe).name}", exe)
        cwd_path = None
        if cwd is not None:
            cwd_path = self._checked_path(cwd, mode="read")
            if not cwd_path.is_dir():
                raise CliError("not_found", "工作目录不存在")
        run_env = None
        if isinstance(env, dict):
            run_env = dict(os.environ)
            for k, v in env.items():
                if isinstance(k, str) and isinstance(v, str) and len(k) < 128 and len(v) < 4096:
                    run_env[k] = v
        kwargs = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "cwd": str(cwd_path) if cwd_path else None,
            "env": run_env,
        }
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.Popen(list(argv), **kwargs)
        if handle is not None and hasattr(handle, "bind_process"):
            try:
                handle.bind_process(proc)
            except Exception:
                if proc.poll() is None:
                    proc.kill()
                raise
        try:
            out, err = proc.communicate(timeout=max(0.5, min(float(timeout), 900.0)))
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            raise CliError("timeout", f"命令超时（{int(timeout)} 秒）") from None
        if handle is not None and hasattr(handle, "check_cancel"):
            handle.check_cancel()
        return {"rc": proc.returncode,
                "stdout": (out or b"").decode("utf-8", "replace")[:100000],
                "stderr": (err or b"").decode("utf-8", "replace")[:100000]}

    def git(self, args: list[str], *, cwd=None, timeout: float = 60.0, handle=None) -> dict:
        if not self.has("git"):
            self.deny("git", f"插件 {self._ctx.plugin_id} 未声明 git 权限")
        if not isinstance(args, (list, tuple)) or not args or not all(isinstance(x, str) for x in args):
            raise CliError("bad_param", "git 参数不合法")
        sub = args[0]
        if sub not in _GIT_SUBCOMMANDS:
            self.deny("git", f"不允许的 git 子命令：{sub}", sub)
        for arg in args[1:]:
            if any(arg.startswith(flag) for flag in _FORBIDDEN_GIT_FLAGS) or arg == "-c":
                self.deny("git", "git 参数包含不允许的选项", arg)
        cwd_path = None
        if cwd is not None:
            cwd_path = self._checked_path(cwd, mode="read")
            cwd = cwd_path
        from . import gitmirror
        result = gitmirror._run(["git", *args], cwd=cwd, timeout=timeout, handle=handle)
        result["stderr"] = gitmirror._scrub(result.get("stderr", ""))
        return result

    def metrics(self) -> dict:
        if not (self.has("system") or self.has("metrics")):
            self.deny("system", f"插件 {self._ctx.plugin_id} 未声明 system/metrics 权限")
        from . import hostinfo
        return hostinfo.system_metrics()

    def open_terminal(self, ref=None) -> dict:
        """打开系统终端到指定目录（不提供内嵌 PTY）。"""
        if not self.has("shell"):
            self.deny("shell", f"插件 {self._ctx.plugin_id} 未声明 shell 权限")
        if ref is None:
            target = config.state_dir()
        else:
            target = self._checked_path(ref, mode="read")
        if not target.is_dir():
            raise CliError("not_found", "目录不存在")
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
            proc = subprocess.Popen(["cmd.exe"], cwd=str(target), creationflags=flags)
            return {"opened": True, "pid": proc.pid}
        for term in ("x-terminal-emulator", "gnome-terminal", "konsole", "xterm"):
            exe = shutil.which(term)
            if exe:
                args = [exe]
                proc = subprocess.Popen(args, cwd=str(target))
                return {"opened": True, "pid": proc.pid, "terminal": term}
        raise CliError("not_supported", "未找到可用的系统终端")

    def open_folder(self, ref) -> dict:
        if not self.has("shell"):
            self.deny("shell", f"插件 {self._ctx.plugin_id} 未声明 shell 权限")
        target = self._checked_path(ref, mode="read")
        if not target.exists():
            raise CliError("not_found", "路径不存在")
        if os.name == "nt":
            os.startfile(str(target))  # type: ignore[attr-defined]
            return {"opened": True}
        exe = shutil.which("xdg-open")
        if not exe:
            raise CliError("not_supported", "未找到 xdg-open")
        subprocess.Popen([exe, str(target)])
        return {"opened": True}
