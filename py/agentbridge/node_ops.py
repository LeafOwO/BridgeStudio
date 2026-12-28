"""自定义节点（custom_nodes）管理核心（K-03 / K-04 落地）。

提供：
- 扫描 `<comfy_dir>/custom_nodes`（只读，Git 字段容错，不抛裸异常）
- 解析 ComfyUI 启动日志里的导入失败/缺模块（只认明确模式）
- 本地节点目录（catalog）导入与「缺失节点类名 → 仓库」精确映射（不猜）
- 经 Git 镜像克隆安装节点、依赖安装（env_ops，延迟导入并降级）
- 启停（目录 `.disabled` 后缀）、更新、回滚、卸载归档（可逆）
- 依赖声明静态扫描与版本区间冲突诊断
- 启动日志诊断与节点列表关联

所有写操作都要求管理员在上层路由里完成确认（confirm 参数）；本模块自身再校验
`confirm is True`。Git 权限通过传入的插件门面检查（K-09），没有声明 `git`
权限时抛 `PluginPermissionDenied`。
"""

from __future__ import annotations

import http.client
import importlib
import json
import ntpath
import os
import re
import shutil
import stat
import tempfile
import time
import urllib.parse
from pathlib import Path, PureWindowsPath

from . import config, gitmirror, pathsafe
from .output import CliError
from .tasks import CancelledError as TaskCancelled
from .permissions import PluginPermissionDenied, is_trusted  # noqa: F401 - 兼容门面判断

STATE_SUB = "node_ops"
ARCHIVE_SUB = "node_ops_archive"
CATALOG_FILE = "catalog.json"
INSTALLED_FILE = "installed.json"

MAX_LOG_BYTES = 1024 * 1024
MAX_LOG_ITEMS = 100
MAX_CATALOG_ENTRIES = 5000
MAX_REQUIREMENTS_BYTES = 512 * 1024
MAX_CATALOG_BYTES = 4 * 1024 * 1024
MAX_NAME_LEN = 120
_CLASS_RE = re.compile(r"^(?! )(?!.* $)[\w. :()\[\]-]{1,200}\Z")
_REF_RE = re.compile(r"^[A-Za-z0-9._/-]{1,128}\Z")
_COMMIT_RE = re.compile(r"^[A-Za-z0-9._/@+-]{1,200}\Z")
_BAD_NAME_CHARS = set('/\\:*?"<>|')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}


def _bad(msg: str, hint: str = "", code: str = "bad_param") -> CliError:
    return CliError(code, msg, hint=hint)


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _progress(handle, detail: str | None = None, progress: float | None = None) -> None:
    if handle is None:
        return
    updater = getattr(handle, "update", None)
    if callable(updater):
        try:
            updater(detail=detail, progress=progress)
        except TypeError:
            try:
                updater(detail=detail)
            except Exception:
                pass
        except Exception:
            pass


def _check_cancel(handle) -> None:
    if handle is None:
        return
    checker = getattr(handle, "check_cancel", None)
    if callable(checker):
        checker()


def _is_link(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or pathsafe.is_reparse_info(st)


def _is_plain_dir(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or pathsafe.is_reparse_info(st):
        return False
    return stat.S_ISDIR(st.st_mode)


def _is_plain_file(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or pathsafe.is_reparse_info(st):
        return False
    return stat.S_ISREG(st.st_mode)


def _reserved_name(name: str) -> bool:
    if hasattr(ntpath, "isreserved"):
        try:
            return bool(ntpath.isreserved(name))
        except Exception:
            pass
    try:
        return bool(PureWindowsPath(name).is_reserved())
    except Exception:
        pass
    stem = name.split(".", 1)[0].upper()
    return stem in _RESERVED


def _validate_node_name(name) -> str:
    if not isinstance(name, str):
        raise _bad("节点目录名必须是字符串")
    if not name:
        raise _bad("节点目录名不能为空")
    if len(name) > MAX_NAME_LEN:
        raise _bad(f"节点目录名过长（最多 {MAX_NAME_LEN} 字符）")
    if name != name.strip():
        raise _bad("节点目录名不能以空白开头或结尾")
    if name in (".", "..") or name.startswith("."):
        raise _bad("节点目录名不能是隐藏名或 . / ..")
    if name.endswith("."):
        raise _bad("节点目录名不能以点结尾")
    if name.lower().endswith(".disabled"):
        raise _bad("节点目录名不能以 .disabled 结尾")
    for ch in name:
        if ch in _BAD_NAME_CHARS or ord(ch) < 32 or ord(ch) == 127:
            raise _bad(f"节点目录名包含非法字符：{ch!r}")
    if _reserved_name(name):
        raise _bad(f"节点目录名不能使用系统保留名：{name}")
    return name


def _validate_repo_url(url) -> str:
    if not isinstance(url, str) or not url.strip():
        raise _bad("仓库地址不能为空")
    text = url.strip()
    if len(text) > 1024:
        raise _bad("仓库地址过长")
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in text):
        raise _bad("仓库地址包含空白或控制字符")
    try:
        u = urllib.parse.urlsplit(text)
    except ValueError:
        raise _bad("仓库地址不合法") from None
    if u.scheme not in ("http", "https"):
        raise _bad("只接受 http(s) 仓库地址（不支持 SSH、file://、本地路径）")
    if not u.netloc or not u.hostname:
        raise _bad("仓库地址缺少主机名")
    if u.username is not None or u.password is not None:
        raise _bad("仓库地址不能内嵌用户名/密码或令牌")
    if u.query or u.fragment:
        raise _bad("仓库地址不能带查询串或片段")
    try:
        resolved = gitmirror.resolve_git_url(text)
    except CliError as exc:
        raise _bad(exc.message or "仓库地址不合法") from None
    canonical = resolved.get("canonical_url") or text
    if not isinstance(canonical, str) or not canonical:
        raise _bad("仓库地址不合法")
    return canonical


def _derive_name(url: str) -> str:
    try:
        path = urllib.parse.urlsplit(url).path.rstrip("/")
    except ValueError:
        path = ""
    segment = path.rsplit("/", 1)[-1] if path else ""
    if segment.lower().endswith(".git"):
        segment = segment[:-4]
    if segment:
        segment = urllib.parse.unquote(segment)
    if not segment:
        raise _bad("无法从仓库地址推导目录名，请显式填写 name")
    return _validate_node_name(segment)


def _valid_ref(value, label: str):
    if value is None:
        return None
    if not isinstance(value, str):
        raise _bad(f"{label} 必须是字符串")
    text = value.strip()
    if not text:
        return None
    if not _REF_RE.match(text) or ".." in text:
        raise _bad(f"{label} 不合法（只允许字母、数字、._/-，且不能包含 ..）")
    return text


def _normalize_depth(depth):
    if depth is None:
        return None
    if type(depth) is bool or not isinstance(depth, int):
        raise _bad("depth 必须是整数（0 表示完整历史，1..10000 为浅克隆深度）")
    if depth == 0:
        return None
    if not 1 <= depth <= 10000:
        raise _bad("depth 必须在 0..10000 之间")
    return depth


def _require_git(facade) -> None:
    if facade is None:
        return
    has = getattr(facade, "has", None)
    allowed = None
    if callable(has):
        try:
            allowed = bool(has("git"))
        except Exception:
            allowed = False
    if allowed is False:
        deny = getattr(facade, "deny", None)
        message = "插件未声明 git 权限，无法执行节点 Git 操作"
        if callable(deny):
            try:
                deny("git", message)
            except PluginPermissionDenied:
                raise
            except Exception:
                pass
        raise PluginPermissionDenied(message, permission="git")


def _require_python(facade) -> None:
    if facade is None:
        return
    has = getattr(facade, "has", None)
    allowed = None
    if callable(has):
        try:
            allowed = bool(has("python"))
        except Exception:
            allowed = False
    if allowed is False:
        deny = getattr(facade, "deny", None)
        message = "插件未声明 python 权限，无法安装节点依赖"
        if callable(deny):
            try:
                deny("python", message)
            except PluginPermissionDenied:
                raise
            except Exception:
                pass
        raise PluginPermissionDenied(message, permission="python")


def _require_write_context(facade, comfy_dir) -> None:
    if facade is None and not comfy_dir and config.path("comfy_dir") is None:
        raise _bad("缺少执行上下文：需要插件门面或已配置 comfy_dir", code="not_found")


def _git(repo_dir, args, *, facade=None, timeout: float = 60.0, handle=None) -> dict:
    """本地/只读 git 命令；facade 优先（走权限门面），否则走 gitmirror.git_run。

    单独抽成模块级函数便于测试 mock。
    """
    argv = [str(a) for a in args]
    if facade is not None:
        git_fn = getattr(facade, "git", None)
        if callable(git_fn):
            return git_fn(argv, cwd=str(repo_dir), timeout=timeout, handle=handle)
    return gitmirror.git_run(repo_dir, argv, timeout=timeout, handle=handle)


def _git_text(repo_dir, args, *, facade=None, handle=None):
    """返回 (rc, stdout.strip(), stderr.strip())，异常转为 rc=-1 与错误文本。"""
    try:
        res = _git(repo_dir, args, facade=facade, handle=handle)
    except Exception as exc:  # noqa: BLE001 - Kano #19 不抛裸异常
        return -1, "", f"{type(exc).__name__}: {str(exc)[:300]}"
    if not isinstance(res, dict):
        return -1, "", "git 返回格式异常"
    rc = res.get("rc")
    try:
        rc = int(rc)
    except (TypeError, ValueError):
        rc = -1
    out = str(res.get("stdout") or "")
    err = str(res.get("stderr") or "")
    return rc, out.strip(), err.strip()


def _scrub_cli(exc) -> str:
    if isinstance(exc, CliError):
        text = exc.message or str(exc)
    else:
        text = f"{type(exc).__name__}: {exc}"
    return str(text).strip()[:500]


# ---------------------------------------------------------------------------
# 状态文件（installed.json / catalog.json）
# ---------------------------------------------------------------------------

def _state_file(name: str) -> Path:
    return config.state_dir(STATE_SUB) / name


def _read_json_file(path: Path):
    """读 JSON 对象：不存在/损坏返回 ({}, error)。"""
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}, ""
    except OSError as exc:
        return {}, f"无法读取 {path.name}：{type(exc).__name__}"
    except Exception as exc:  # noqa: BLE001
        return {}, f"无法读取 {path.name}：{type(exc).__name__}"
    if len(raw) > MAX_CATALOG_BYTES:
        return {}, f"{path.name} 超过大小上限"
    try:
        data = json.loads(raw)
    except ValueError:
        return {}, f"{path.name} 不是合法 JSON"
    if not isinstance(data, dict):
        return {}, f"{path.name} 格式不正确"
    return data, ""


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _load_installed() -> dict:
    data, _err = _read_json_file(_state_file(INSTALLED_FILE))
    out = {}
    for key, val in data.items():
        if isinstance(key, str) and isinstance(val, dict):
            out[key] = dict(val)
    return out


def _save_installed(data: dict) -> None:
    _atomic_write_json(_state_file(INSTALLED_FILE), data)


def _state_key(installed: dict, name: str):
    if name in installed:
        return name
    low = name.casefold()
    for key in installed:
        if key.casefold() == low:
            return key
    return None


# ---------------------------------------------------------------------------
# custom_nodes 路径与节点目录解析
# ---------------------------------------------------------------------------

def _resolve_comfy_base(comfy_dir):
    """返回解析后的 comfy_dir Path；未配置返回 None。"""
    if comfy_dir is None:
        p = config.path("comfy_dir")
        return p
    if not isinstance(comfy_dir, (str, os.PathLike)):
        raise _bad("comfy_dir 必须是路径字符串")
    text = str(comfy_dir).strip()
    if not text:
        return None
    try:
        raw = Path(os.path.expanduser(text))
        return Path(os.path.realpath(str(raw)))
    except (OSError, ValueError) as exc:
        raise _bad(f"comfy_dir 无法解析：{type(exc).__name__}") from None


def _custom_nodes(comfy_dir=None):
    """解析 comfy_dir 与 custom_nodes；失败抛带原因的 CliError。"""
    base = _resolve_comfy_base(comfy_dir)
    if base is None:
        raise CliError("not_found", "未配置 comfy_dir（ComfyUI 代码目录）",
                       hint="先在设置或 config.json 中填写 ComfyUI 代码目录（main.py 所在目录）。")
    if not base.exists():
        raise CliError("not_found", f"ComfyUI 目录不存在：{base}",
                       hint="请检查 comfy_dir 配置与目录读取权限。")
    if not _is_plain_dir(base):
        raise _bad(f"ComfyUI 目录不是安全的普通目录：{base.name}")
    custom = base / "custom_nodes"
    if not os.path.lexists(custom):
        raise CliError("not_found", f"custom_nodes 目录不存在：{custom}",
                       hint="请先启动一次 ComfyUI 或确认 comfy_dir 指向 main.py 所在目录；本工具不会自动创建 custom_nodes。")
    if not _is_plain_dir(custom):
        raise _bad("custom_nodes 不是安全的普通目录（可能是符号链接或重解析点）")
    return base, custom


def _entry_base(name: str):
    """目录名 → (base_name, enabled)。"""
    if name.lower().endswith(".disabled") and len(name) > len(".disabled"):
        return name[: -len(".disabled")], False
    return name, True


def _find_node_entry(custom: Path, name: str):
    """在 custom_nodes 直接子项里按 base 名找节点；返回 (path, base_name, enabled)。"""
    _validate_node_name(name)
    try:
        entries = list(os.scandir(custom))
    except PermissionError:
        raise CliError("permission_denied", f"无法读取 custom_nodes：{custom}",
                       hint="请检查目录读取权限。") from None
    except OSError as exc:
        raise CliError("not_found", f"无法读取 custom_nodes：{type(exc).__name__}") from None
    want = name.casefold()
    matches = []
    for entry in entries:
        base, enabled = _entry_base(entry.name)
        if base.casefold() != want:
            continue
        try:
            st = os.lstat(entry.path)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or pathsafe.is_reparse_info(st):
            raise _bad(f"节点目录是符号链接/重解析点，已拒绝：{entry.name}")
        if not stat.S_ISDIR(st.st_mode):
            raise _bad(f"节点路径不是目录：{entry.name}")
        matches.append((Path(entry.path), base, enabled))
    if len(matches) > 1:
        raise CliError("conflict", f"节点 {name} 同时存在启用和禁用两份目录",
                       hint="请先手动处理其中一个目录（.disabled 后缀）。")
    if not matches:
        raise CliError("not_found", f"节点不存在：{name}")
    path, base, enabled = matches[0]
    real_custom = Path(os.path.realpath(str(custom)))
    real_target = Path(os.path.realpath(str(path)))
    if real_target.parent != real_custom or not pathsafe.is_within(real_custom, real_target):
        raise _bad("节点目录越过 custom_nodes 边界，已拒绝")
    return path, base, enabled


# ---------------------------------------------------------------------------
# 扫描
# ---------------------------------------------------------------------------

def _inspect_node(path: Path, name: str, enabled: bool, facade=None, handle=None) -> dict:
    req_path = path / "requirements.txt"
    has_req = _is_plain_file(req_path)
    node = {
        "name": name,
        "path": str(path),
        "is_git": False,
        "commit": None,
        "remote": None,
        "branch": None,
        "dirty": False,
        "dirty_count": 0,
        "shallow": False,
        "enabled": bool(enabled),
        "has_requirements": has_req,
    }
    git_marker = path / ".git"
    if not os.path.lexists(git_marker):
        return node
    node["is_git"] = True
    errors = []

    rc, out, err = _git_text(path, ["rev-parse", "HEAD"], facade=facade, handle=handle)
    if rc == 0 and out:
        node["commit"] = out.splitlines()[0].strip()
    elif rc != 0:
        errors.append(err or "无法读取 HEAD 提交")

    rc, out, err = _git_text(path, ["rev-parse", "--abbrev-ref", "HEAD"], facade=facade, handle=handle)
    if rc == 0 and out:
        node["branch"] = out.splitlines()[0].strip()
    elif rc != 0 and err:
        errors.append(err)

    rc, out, err = _git_text(path, ["rev-parse", "--is-shallow-repository"], facade=facade, handle=handle)
    if rc == 0 and out:
        node["shallow"] = out.strip().lower() == "true"

    rc, out, _err = _git_text(path, ["remote", "get-url", "origin"], facade=facade, handle=handle)
    if rc == 0 and out:
        node["remote"] = out.splitlines()[0].strip()
    elif rc != 0:
        node["remote"] = None

    rc, out, err = _git_text(path, ["status", "--porcelain"], facade=facade, handle=handle)
    if rc == 0:
        lines = [ln for ln in out.splitlines() if ln.strip()]
        node["dirty_count"] = len(lines)
        node["dirty"] = bool(lines)
    else:
        errors.append(err or "无法读取工作区状态")

    if errors:
        node["error"] = "; ".join(dict.fromkeys(e for e in errors if e))[:400]
    return node


def scan_nodes(comfy_dir=None, *, facade=None) -> dict:
    """扫描 custom_nodes 直接子目录；对非 git / 无 remote / 浅克隆 / 权限错误不抛异常。"""
    base = None
    try:
        base = _resolve_comfy_base(comfy_dir)
    except CliError as exc:
        return {"comfy_dir": None, "custom_nodes_dir": None, "exists": False,
                "reason": exc.message, "nodes": []}
    if base is None:
        return {"comfy_dir": None, "custom_nodes_dir": None, "exists": False,
                "reason": "未配置 comfy_dir（ComfyUI 代码目录）", "nodes": []}
    custom = base / "custom_nodes"
    out = {"comfy_dir": str(base), "custom_nodes_dir": str(custom),
           "exists": False, "reason": "", "nodes": []}
    if not base.exists():
        out["reason"] = f"ComfyUI 目录不存在：{base}"
        return out
    if not _is_plain_dir(base):
        out["reason"] = "comfy_dir 不是安全的普通目录"
        return out
    if not os.path.lexists(custom):
        out["reason"] = f"custom_nodes 目录不存在：{custom}"
        return out
    if not _is_plain_dir(custom):
        out["reason"] = "custom_nodes 不是安全的普通目录（可能为符号链接/重解析点）"
        return out
    try:
        entries = sorted(os.scandir(custom), key=lambda e: e.name.casefold())
    except PermissionError:
        out["exists"] = True
        out["reason"] = f"无法读取 custom_nodes（权限拒绝）：{custom}"
        return out
    except OSError as exc:
        out["exists"] = True
        out["reason"] = f"无法读取 custom_nodes：{type(exc).__name__}：{exc}"
        return out
    out["exists"] = True
    real_custom = Path(os.path.realpath(str(custom)))
    nodes = []
    for entry in entries:
        entry_name = entry.name
        if not entry_name or entry_name.startswith("."):
            continue
        try:
            st = os.lstat(entry.path)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or pathsafe.is_reparse_info(st):
            continue
        if not stat.S_ISDIR(st.st_mode):
            continue
        base_name, enabled = _entry_base(entry_name)
        if not base_name:
            continue
        path = Path(entry.path)
        try:
            real_path = Path(os.path.realpath(str(path)))
            if real_path.parent != real_custom or not pathsafe.is_within(real_custom, real_path):
                continue
        except (OSError, ValueError):
            continue
        try:
            if not pathsafe.is_within(real_custom, path):
                continue
        except Exception:
            continue
        nodes.append(_inspect_node(path, base_name, enabled, facade=facade))
    nodes.sort(key=lambda n: n.get("name", "").casefold())
    out["nodes"] = nodes
    return out


# ---------------------------------------------------------------------------
# 启动日志解析
# ---------------------------------------------------------------------------

_IMPORT_FAILED_RE = re.compile(r"IMPORT FAILED\s*:\s*(?P<name>[^\r\n]+?)\s*$", re.I)
_CANNOT_IMPORT_RE = re.compile(
    r"Cannot import\s+(?P<what>[^\r\n]+?)\s+module for custom nodes(?:\s*:\s*(?P<reason>[^\r\n]*))?",
    re.I)
_MODULE_MISSING_RE = re.compile(r"ModuleNotFoundError:\s*No module named\s*['\"](?P<mod>[^'\"]+)['\"]")
_NO_MODULE_RE = re.compile(r"No module named\s*['\"](?P<mod>[^'\"]+)['\"]")


def _pathish(value: str) -> bool:
    text = value.strip()
    if not text:
        return False
    if "/" in text or "\\" in text:
        return True
    if re.match(r"^[A-Za-z]:", text):
        return True
    return text.lower().endswith((".py", ".pyc"))


def _basename_any(value: str) -> str:
    text = value.strip().rstrip("/\\")
    if not text:
        return ""
    parts = [p for p in re.split(r"[\\/]", text) if p]
    if not parts:
        return ""
    part = parts[-1]
    if part.lower().endswith(".py"):
        part = part[:-3]
    if part == "__init__" and len(parts) >= 2:
        part = parts[-2]
    return part


def parse_startup_log(text: str) -> dict:
    """容错解析 ComfyUI 启动日志；只认明确失败模式，不用任意 URL/宽泛猜测。"""
    if not isinstance(text, str):
        text = ""
    if len(text.encode("utf-8", "ignore")) > MAX_LOG_BYTES:
        # 按字符近似截断，再确保不超过字节上限
        text = text[: MAX_LOG_BYTES]
        while len(text.encode("utf-8", "ignore")) > MAX_LOG_BYTES:
            text = text[: len(text) // 2]
    lines = text.splitlines()
    failed = []
    failed_seen = set()
    missing = []
    missing_seen = set()

    def add_failed(name, reason, path=None):
        if len(failed) >= MAX_LOG_ITEMS:
            return
        key = (name, path or "")
        if key in failed_seen:
            return
        failed_seen.add(key)
        item = {"name": name or path or "未知节点", "reason": str(reason or "")[:500]}
        if path:
            item["path"] = path[:500]
        failed.append(item)

    def add_missing(module, raw):
        if len(missing) >= MAX_LOG_ITEMS:
            return
        if module in missing_seen:
            return
        missing_seen.add(module)
        missing.append({"module": module[:200], "raw": raw.strip()[:500]})

    for line in lines:
        raw = line.strip()
        if not raw:
            continue
        # 1) IMPORT FAILED: <name>
        m = _IMPORT_FAILED_RE.search(raw)
        if m:
            value = m.group("name").strip()
            if _pathish(value):
                base = _basename_any(value)
                add_failed(base or "未知节点", "IMPORT FAILED", path=value)
            elif value:
                add_failed(value[:200], "IMPORT FAILED")
        # 2) Cannot import <path> module for custom nodes: <reason>
        m2 = _CANNOT_IMPORT_RE.search(raw)
        if m2:
            what = (m2.group("what") or "").strip()
            reason = (m2.group("reason") or "").strip() or "节点模块导入失败"
            if what:
                path = what if _pathish(what) else None
                name = _basename_any(what) if _pathish(what) else what
                add_failed(name or "未知节点", reason, path=path)
        # 3) ModuleNotFoundError: No module named 'x'
        m3 = _MODULE_MISSING_RE.search(raw)
        mod = None
        if m3:
            mod = m3.group("mod").strip()
        else:
            m4 = _NO_MODULE_RE.search(raw)
            if m4 and re.search(r"(?:import|module|cannot import)", raw, re.I):
                mod = m4.group("mod").strip()
        if mod:
            add_missing(mod, raw)
    return {"failed": failed, "missing_modules": missing, "line_count": len(lines)}


# ---------------------------------------------------------------------------
# 节点目录（catalog）
# ---------------------------------------------------------------------------

def _catalog_path() -> Path:
    return _state_file(CATALOG_FILE)


def _normalize_class_entry(value):
    """把目录条目规范成 {repo, package}；不合法返回 None。"""
    repo = None
    package = None
    if isinstance(value, str):
        repo = value
    elif isinstance(value, dict):
        repo = value.get("repo") or value.get("repository") or value.get("url")
        pkg = value.get("package")
        if isinstance(pkg, str) and 0 < len(pkg.strip()) <= 120 and not re.search(r"[\x00-\x1f<>]", pkg):
            package = pkg.strip()
    if not isinstance(repo, str) or not repo:
        return None
    try:
        canonical = _validate_repo_url(repo)
    except CliError:
        return None
    out = {"repo": canonical}
    if package:
        out["package"] = package
    return out


def load_node_catalog() -> dict:
    """读取本地目录 `.state/node_ops/catalog.json`；缺省返回空目录（内置保守为空）。"""
    data, err = _read_json_file(_catalog_path())
    if err and not data:
        return {"node_classes": {}, "source": "empty", "updated_at": None,
                "count": 0, "error": err}
    raw_classes = data.get("node_classes")
    if raw_classes is None and isinstance(data.get("classes"), dict):
        raw_classes = data.get("classes")
    classes = {}
    if isinstance(raw_classes, dict):
        for name, value in raw_classes.items():
            if not isinstance(name, str) or not _CLASS_RE.match(name):
                continue
            entry = _normalize_class_entry(value)
            if entry is not None:
                classes[name] = entry
    return {
        "node_classes": classes,
        "source": data.get("source") if isinstance(data.get("source"), str) else ("local" if classes else "empty"),
        "updated_at": data.get("updated_at") if isinstance(data.get("updated_at"), str) else None,
        "count": len(classes),
    }


def _catalog_entries_from_text(raw_text: str) -> dict:
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise _bad("目录内容不能为空")
    if len(raw_text.encode("utf-8", "ignore")) > MAX_CATALOG_BYTES:
        raise _bad("目录内容过大（上限 4MB）")
    try:
        data = json.loads(raw_text)
    except ValueError as exc:
        raise _bad("目录内容不是合法 JSON") from None
    if not isinstance(data, dict):
        raise _bad("目录 JSON 顶层必须是对象")

    entries: dict = {}

    def put(cls_name, value, *, repo_hint=None):
        if not isinstance(cls_name, str) or not _CLASS_RE.match(cls_name):
            raise _bad(f"节点类名不合法：{str(cls_name)[:60]}")
        if repo_hint is not None:
            value = {"repo": repo_hint, "package": value.get("package") if isinstance(value, dict) else None}
        entry = _normalize_class_entry(value)
        if entry is None:
            raise _bad(f"节点 {cls_name} 的仓库地址不合法：{str(value)[:120]}")
        entries[cls_name] = entry

    # 显式规范化格式：{"node_classes": {Class: {repo, package}}}
    if "node_classes" in data and isinstance(data.get("node_classes"), dict):
        for cls_name, value in data["node_classes"].items():
            put(cls_name, value)
    else:
        for key, value in data.items():
            if not isinstance(key, str):
                raise _bad("目录条目的键必须是字符串")
            key_is_repo = key.startswith(("http://", "https://"))
            if key_is_repo:
                repo = _validate_repo_url(key)
                package = None
                classes = None
                if isinstance(value, dict):
                    pkg = value.get("package")
                    if isinstance(pkg, str) and pkg.strip() and len(pkg.strip()) <= 120:
                        package = pkg.strip()
                    nodes = value.get("nodes")
                    if nodes is None and isinstance(value.get("node_classes"), list):
                        nodes = value.get("node_classes")
                    if nodes is None:
                        raise _bad(f"仓库 {key[:100]} 缺少 nodes 列表")
                    if isinstance(nodes, list) and nodes and isinstance(nodes[0], list):
                        # extension-node-map 变体：[ [节点列表], {元数据} ] 的嵌套列表
                        flat = []
                        for part in nodes:
                            if isinstance(part, list):
                                flat.extend(part)
                            elif isinstance(part, str):
                                flat.append(part)
                        nodes = flat
                    if not isinstance(nodes, list):
                        raise _bad(f"仓库 {key[:100]} 的 nodes 必须是列表")
                    classes = nodes
                elif isinstance(value, list):
                    flat = []
                    for part in value:
                        if isinstance(part, str):
                            flat.append(part)
                        elif isinstance(part, list):
                            flat.extend(x for x in part if isinstance(x, str))
                        elif isinstance(part, dict):
                            continue
                        else:
                            raise _bad(f"仓库 {key[:100]} 的节点列表包含不支持的类型")
                    classes = flat
                else:
                    raise _bad(f"仓库 {key[:100]} 的目录条目必须是对象（含 nodes）或列表")
                for cls_name in classes:
                    if not isinstance(cls_name, str) or not _CLASS_RE.match(cls_name):
                        raise _bad(f"节点类名不合法：{str(cls_name)[:60]}")
                    item = {"repo": repo}
                    if package:
                        item["package"] = package
                    entries[cls_name] = item
            elif isinstance(value, str):
                # {node_class: repo_url}
                put(key, {"repo": value})
            elif isinstance(value, dict) and ("repo" in value or "repository" in value or "url" in value):
                put(key, value)
            else:
                raise _bad(f"无法识别的目录条目：{key[:60]}")
    if not entries:
        raise _bad("目录为空：没有可用的节点类名映射")
    if len(entries) > MAX_CATALOG_ENTRIES:
        raise _bad(f"目录条数超过上限 {MAX_CATALOG_ENTRIES}（收到 {len(entries)}）")
    return entries


def import_node_catalog(raw_text: str) -> dict:
    """解析并保存节点目录；严格校验，失败不写损坏文件。"""
    entries = _catalog_entries_from_text(raw_text)
    updated_at = _now_iso()
    payload = {"node_classes": entries, "source": "imported", "updated_at": updated_at}
    path = _catalog_path()
    _atomic_write_json(path, payload)
    return {"ok": True, "count": len(entries), "updated_at": updated_at, "path": str(path)}


def check_node_classes(class_names) -> dict:
    """只查当前实例的实时注册表；离线、超时或异常响应不能当成缺失。"""
    from .comfy import ComfyClient

    if not isinstance(class_names, list) or not 1 <= len(class_names) <= 128:
        raise _bad("请提供 1 至 128 个节点类名")
    for name in class_names:
        if (not isinstance(name, str) or not name.strip() or len(name) > 200
                or name.strip() in (".", "..") or any(ord(c) < 32 for c in name)):
            raise _bad("工作流包含无效的节点类名")
    names = list(dict.fromkeys(class_names))
    missing = []
    deadline = time.monotonic() + 15
    with ComfyClient(timeout=4.0) as client:
        for name in names:
            if time.monotonic() >= deadline:
                raise CliError("comfy_timeout", "节点复检超时，请减少类名后重试。")
            # object_info_for 会缓存未命中且吞掉连接错误，不适用于重启后复检。
            info = client.get("/object_info/" + urllib.parse.quote(name, safe=""))
            if info == {}:
                missing.append(name)
            elif not isinstance(info, dict) or not isinstance(info.get(name), dict):
                raise CliError("bad_response", "ComfyUI 未返回有效的节点定义，无法判定缺失。")
    return {"checked": len(names), "items": map_missing_nodes(missing), "count": len(missing)}


def map_missing_nodes(class_names, *, catalog=None) -> list:
    """类名精确匹配目录仓库；未命中明确 unknown，不猜相似名。"""
    if isinstance(class_names, str):
        class_names = [class_names]
    if not isinstance(class_names, (list, tuple)):
        raise _bad("class_names 必须是字符串列表")
    if catalog is None:
        catalog = load_node_catalog()
    if isinstance(catalog, dict) and isinstance(catalog.get("node_classes"), dict):
        entries = catalog["node_classes"]
    elif isinstance(catalog, dict):
        entries = catalog
    else:
        entries = {}
    out = []
    seen = set()
    for raw in class_names:
        if not isinstance(raw, str) or not raw.strip():
            raise _bad("class_names 只能包含非空字符串")
        name = raw.strip()
        if len(name) > 200:
            raise _bad("节点类名过长")
        if name in seen:
            continue
        seen.add(name)
        entry = entries.get(name)
        if isinstance(entry, str):
            entry = {"repo": entry}
        if isinstance(entry, dict):
            repo = entry.get("repo")
            package = entry.get("package")
            valid_repo = None
            if isinstance(repo, str):
                try:
                    valid_repo = _validate_repo_url(repo)
                except CliError:
                    valid_repo = None
            if valid_repo:
                item = {"class_name": name, "repo": valid_repo,
                        "confidence": "catalog_exact", "suggested": package if isinstance(package, str) else None}
                out.append(item)
                continue
        out.append({"class_name": name, "repo": None, "confidence": "unknown", "suggested": None})
    return out


# ---------------------------------------------------------------------------
# 外部环境模块（并行实现）的延迟导入与降级
# ---------------------------------------------------------------------------

def _import_env_ops():
    name = f"{__package__}.env_ops"
    try:
        mod = importlib.import_module(name)
    except Exception as exc:  # noqa: BLE001 - 文件可能尚未合入
        return None, f"依赖模块 env_ops 不可用：{type(exc).__name__}: {str(exc)[:160]}"
    return mod, ""


def _import_env_snapshot():
    name = f"{__package__}.env_snapshot"
    try:
        mod = importlib.import_module(name)
    except Exception as exc:  # noqa: BLE001
        return None, f"快照模块 env_snapshot 不可用：{type(exc).__name__}: {str(exc)[:160]}"
    return mod, ""


def _env_ops_module():
    return _import_env_ops()


def _snapshot_for_auto(facade, note: str, handle=None) -> dict:
    mod, err = _import_env_snapshot()
    if mod is None:
        return {"ok": False, "skipped": True, "error": err}
    fn = getattr(mod, "snapshot_for_auto", None)
    if not callable(fn):
        return {"ok": False, "skipped": True, "error": "env_snapshot 缺少 snapshot_for_auto"}
    try:
        res = fn(facade, note, handle=handle)
    except TaskCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - 快照失败不拖垮安装，记录原因
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
    if not isinstance(res, dict) or not res.get("id") or res.get("custom_nodes_error"):
        return {"ok": False, "error": "未创建有效的节点快照，请检查节点目录和数据目录权限。"}
    return {"ok": True, "result": res}


def _install_deps(facade, python_req: Path, *, handle=None):
    """调用 env_ops 安装 requirements；返回 (status, error)。失败不抛普通错误。"""
    _require_python(facade)
    mod, err = _env_ops_module()
    if mod is None:
        return "failed", err or "依赖模块 env_ops 不可用"
    try:
        _check_cancel(handle)
        detect = getattr(mod, "detect_python", None)
        if not callable(detect):
            return "failed", "env_ops 缺少 detect_python"
        info = detect(facade, cfg=config.load())
        if not isinstance(info, dict) or not info.get("ok") or not info.get("path"):
            reason = ""
            if isinstance(info, dict):
                reason = info.get("error") or info.get("message") or ""
            return "failed", "未找到可用的 Python：" + (str(reason)[:300] or "detect_python 返回不可用")
        install = getattr(mod, "install_requirements", None)
        if not callable(install):
            return "failed", "env_ops 缺少 install_requirements"
        _check_cancel(handle)
        res = install(facade, info.get("path"), str(python_req), handle=handle, allow_downgrade=False)
        if isinstance(res, dict) and res.get("ok") is True:
            return "ok", ""
        if isinstance(res, dict):
            msg = res.get("error") or res.get("message") or res.get("detail") or "依赖安装失败"
            return "failed", str(msg)[:500]
        return "failed", "依赖安装返回了无法识别的结果"
    except PluginPermissionDenied:
        raise
    except Exception as exc:  # noqa: BLE001 - 依赖失败由调用方标记状态
        if type(exc).__name__ == "CancelledError":
            raise
        return "failed", f"{type(exc).__name__}: {str(exc)[:400]}"


# ---------------------------------------------------------------------------
# 安装 / 依赖重试
# ---------------------------------------------------------------------------

def install_node(repo_url, *, name=None, ref=None, branch=None, tag=None, depth=None,
                 facade=None, comfy_dir=None, handle=None, auto_snapshot: bool = True) -> dict:
    """经镜像克隆节点到 custom_nodes/<name>，再尝试安装 requirements.txt。"""
    _require_write_context(facade, comfy_dir)
    _require_git(facade)
    canonical = _validate_repo_url(repo_url)
    if branch is not None and tag is not None:
        raise _bad("branch 与 tag 不能同时指定")
    if ref is not None and (branch is not None or tag is not None):
        raise _bad("ref 不能与 branch/tag 同时指定")
    branch_v = _valid_ref(branch, "branch")
    tag_v = _valid_ref(tag, "tag")
    ref_v = _valid_ref(ref, "ref")
    depth_v = _normalize_depth(depth)
    if name is None:
        name = _derive_name(canonical)
    else:
        name = _validate_node_name(str(name).strip())
    base, custom = _custom_nodes(comfy_dir)
    target = custom / name
    real_custom = Path(os.path.realpath(str(custom)))
    try:
        entries = list(os.scandir(custom))
    except PermissionError:
        raise CliError("permission_denied", f"无法读取 custom_nodes：{custom}") from None
    except OSError as exc:
        raise CliError("not_found", f"无法读取 custom_nodes：{type(exc).__name__}") from None
    for entry in entries:
        low = entry.name.casefold()
        if low in (name.casefold(), (name + ".disabled").casefold()):
            raise CliError("already_exists", f"目标目录已存在：{name}（实际：{entry.name}）",
                           hint="不覆盖已有目录；如需重装请先卸载或手动处理。")
    if os.path.lexists(target) or _is_link(target):
        raise CliError("already_exists", f"目标目录已存在：{name}",
                       hint="不覆盖已有目录；如需重装请先卸载或手动处理。")
    if not pathsafe.is_within(real_custom, target):
        raise _bad("目标目录越过 custom_nodes 边界")

    _progress(handle, detail=f"准备安装 {name}", progress=5)
    _check_cancel(handle)

    snapshot = {"ok": True, "skipped": True}
    if auto_snapshot:
        _progress(handle, detail=f"安装前自动快照：{name}", progress=10)
        snapshot = _snapshot_for_auto(facade, f"安装节点 {name} 前自动快照", handle=handle)
    _check_cancel(handle)

    _progress(handle, detail=f"克隆源码：{canonical}", progress=20)
    clone_branch = branch_v
    clone_tag = tag_v
    branch_field = branch_v
    ref_field = tag_v or branch_v
    if ref_v is not None:
        clone_branch = ref_v
        branch_field = ref_v
        ref_field = ref_v
    try:
        gitmirror.git_clone(canonical, target, branch=clone_branch, tag=clone_tag,
                            depth=depth_v, handle=handle)
    except BaseException:
        # 只清理本次新建的半成品目录
        try:
            if os.path.lexists(target):
                real_target = Path(os.path.realpath(str(target)))
                if real_target == target or real_target.parent == real_custom:
                    if _is_plain_dir(target) and not _is_link(target):
                        shutil.rmtree(target, ignore_errors=True)
        except Exception:
            pass
        raise
    if not _is_plain_dir(target):
        try:
            if os.path.lexists(target) and _is_plain_dir(target):
                shutil.rmtree(target, ignore_errors=True)
        except Exception:
            pass
        raise CliError("git_failed", "克隆未生成有效的目标目录",
                       hint="请检查磁盘权限与 Git 镜像设置后重试。")

    _progress(handle, detail="读取提交信息", progress=55)
    rc, out, _err = _git_text(target, ["rev-parse", "HEAD"], facade=facade, handle=handle)
    commit = out.splitlines()[0].strip() if rc == 0 and out else None
    req_path = target / "requirements.txt"
    has_req = _is_plain_file(req_path)
    installed_at = _now_iso()
    entry = {
        "repo_url": canonical,
        "installed_at": installed_at,
        "commit": commit,
        "branch": branch_field,
        "ref": ref_field,
        "deps_status": "pending" if has_req else "absent",
        "deps_error": "",
        "updated_at": installed_at,
    }
    installed = _load_installed()
    installed[name] = dict(entry)
    _save_installed(installed)

    deps_status = entry["deps_status"]
    deps_error = ""
    if has_req:
        _progress(handle, detail=f"源码已下载，安装依赖：{name}", progress=60)
        deps_status, deps_error = _install_deps(facade, req_path, handle=handle)
        if deps_status == "failed":
            deps_error = "源码已下载、依赖未安装，可重试" + (("：" + deps_error) if deps_error else "")
        entry["deps_status"] = deps_status
        entry["deps_error"] = deps_error
        entry["updated_at"] = _now_iso()
        installed = _load_installed()
        installed[name] = dict(entry)
        _save_installed(installed)
        if deps_status == "failed":
            _progress(handle, detail=f"源码已下载，依赖未安装：{name}", progress=100)
        else:
            _progress(handle, detail=f"依赖安装完成：{name}", progress=100)
    else:
        _progress(handle, detail=f"安装完成（无 requirements.txt）：{name}", progress=100)
    return {
        "ok": True,
        "name": name,
        "source": "cloned",
        "path": str(target),
        "commit": commit,
        "deps_status": deps_status,
        "deps_error": deps_error,
        "state": dict(entry),
        "snapshot": snapshot,
        "has_requirements": has_req,
    }


def retry_node_deps(name, *, facade=None, comfy_dir=None, handle=None) -> dict:
    """重试节点的 requirements.txt 安装并更新 installed.json 状态。"""
    _require_write_context(facade, comfy_dir)
    if not isinstance(name, str) or not name.strip():
        raise _bad("name 必须是节点目录名")
    base, custom = _custom_nodes(comfy_dir)
    path, base_name, enabled = _find_node_entry(custom, name.strip())
    req_path = path / "requirements.txt"
    has_req = _is_plain_file(req_path)
    installed = _load_installed()
    key = _state_key(installed, base_name)
    entry = dict(installed[key]) if key else {}
    if not entry:
        rc, out, _err = _git_text(path, ["remote", "get-url", "origin"], facade=facade, handle=handle)
        remote = out.splitlines()[0].strip() if rc == 0 and out else None
        rc, out, _err = _git_text(path, ["rev-parse", "HEAD"], facade=facade, handle=handle)
        commit = out.splitlines()[0].strip() if rc == 0 and out else None
        entry = {"repo_url": remote, "installed_at": _now_iso(), "commit": commit,
                 "branch": None, "ref": None, "deps_status": "pending", "deps_error": ""}
    snapshot = {"ok": True, "skipped": True}
    _progress(handle, detail=f"重试依赖：{base_name}", progress=10)
    _check_cancel(handle)
    if not has_req:
        deps_status, deps_error = "absent", ""
    else:
        snapshot = _snapshot_for_auto(facade, f"重试节点依赖 {base_name} 前自动快照", handle=handle)
        _progress(handle, detail=f"安装依赖：{base_name}", progress=40)
        deps_status, deps_error = _install_deps(facade, req_path, handle=handle)
    entry["deps_status"] = deps_status
    entry["deps_error"] = deps_error
    entry["updated_at"] = _now_iso()
    installed = _load_installed()
    installed[base_name] = dict(entry)
    _save_installed(installed)
    _progress(handle, detail=f"依赖重试结果：{deps_status}", progress=100)
    return {"ok": True, "name": base_name, "has_requirements": has_req,
            "deps_status": deps_status, "deps_error": deps_error,
            "state": dict(entry), "snapshot": snapshot}


# ---------------------------------------------------------------------------
# 启停 / 卸载（归档）
# ---------------------------------------------------------------------------

def set_node_enabled(name, enabled: bool, *, confirm: bool = False, facade=None,
                     comfy_dir=None) -> dict:
    """通过目录 .disabled 后缀启停，不改目录内文件。"""
    if confirm is not True:
        raise _bad("启用/停用节点需要 confirm: true")
    if type(enabled) is not bool:
        raise _bad("enabled 必须是布尔值")
    _require_write_context(facade, comfy_dir)
    if not isinstance(name, str) or not name.strip():
        raise _bad("name 必须是节点目录名")
    base, custom = _custom_nodes(comfy_dir)
    path, base_name, current_enabled = _find_node_entry(custom, name.strip())
    if current_enabled == enabled:
        return {"ok": True, "name": base_name, "enabled": enabled,
                "path": str(path), "name_on_disk": path.name, "changed": False}
    if enabled:
        target_name = base_name
    else:
        target_name = base_name + ".disabled"
    target = custom / target_name
    if os.path.lexists(target):
        raise CliError("conflict", f"目标目录名已存在：{target_name}",
                       hint="请先手动处理同名目录，再重试启停。")
    if target_name.casefold() == path.name.casefold():
        raise CliError("conflict", "节点目标目录名冲突")
    if not pathsafe.is_within(Path(os.path.realpath(str(custom))), target):
        raise _bad("目标目录越过 custom_nodes 边界")
    try:
        os.rename(path, target)
    except OSError as exc:
        raise CliError("rename_failed", f"启停节点失败：{type(exc).__name__}: {exc}",
                       hint="请确认节点目录未被占用、当前账户有写入权限。") from None
    if not os.path.lexists(target) or os.path.lexists(path):
        raise CliError("rename_failed", "启停节点后校验目标目录失败")
    return {"ok": True, "name": base_name, "enabled": enabled,
            "path": str(target), "name_on_disk": target.name, "changed": True}


def remove_node(name, *, confirm: bool = False, facade=None, comfy_dir=None) -> dict:
    """卸载节点：移动到 `.state/node_ops_archive/<name>-<ts>/`（可逆，不永久删除）。"""
    if confirm is not True:
        raise _bad("卸载节点需要 confirm: true")
    _require_write_context(facade, comfy_dir)
    if not isinstance(name, str) or not name.strip():
        raise _bad("name 必须是节点目录名")
    base, custom = _custom_nodes(comfy_dir)
    path, base_name, enabled = _find_node_entry(custom, name.strip())
    archive_root = config.state_dir(ARCHIVE_SUB)
    ts = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    candidate = archive_root / f"{base_name}-{ts}"
    index = 1
    while os.path.lexists(candidate):
        candidate = archive_root / f"{base_name}-{ts}-{index}"
        index += 1
        if index > 1000:
            raise CliError("archive_failed", "无法生成唯一归档目录名")
    try:
        shutil.move(str(path), str(candidate))
    except Exception as exc:  # noqa: BLE001
        raise CliError("remove_failed", f"移动节点到归档失败：{type(exc).__name__}: {exc}",
                       hint="请确认节点目录未被占用、当前账户有写入权限。") from None
    if os.path.lexists(path) or not candidate.exists():
        raise CliError("remove_failed", "移动节点后校验失败，原目录可能仍存在",
                       hint="请检查节点目录与归档目录权限。")
    installed = _load_installed()
    key = _state_key(installed, base_name)
    if key is not None:
        installed.pop(key, None)
        _save_installed(installed)
    return {"ok": True, "name": base_name, "enabled_was": enabled,
            "archive": str(candidate), "archived_to": str(candidate),
            "from": path.name}


# ---------------------------------------------------------------------------
# 检查更新 / 更新 / 回滚
# ---------------------------------------------------------------------------

def _find_scan_node(scan: dict, name: str):
    low = name.casefold()
    for node in scan.get("nodes") or []:
        if isinstance(node, dict) and str(node.get("name") or "").casefold() == low:
            return node
    return None


def check_updates(names=None, *, facade=None, comfy_dir=None, handle=None) -> dict:
    """fetch 后比较 HEAD..@{u}；单节点失败记录 error 不影响其他节点。"""
    _require_git(facade)
    scan = scan_nodes(comfy_dir, facade=facade)
    items = []
    if not scan.get("exists"):
        reason = scan.get("reason") or "custom_nodes 不存在"
        if names:
            if not isinstance(names, (list, tuple)):
                raise _bad("names 必须是字符串列表")
            for raw in names:
                items.append({"name": str(raw)[:120], "behind": None, "commits": [],
                              "error": reason})
        return {"items": items, "error": reason, "count": 0}
    if names is None:
        targets = []
        for node in scan.get("nodes") or []:
            if not node.get("is_git"):
                continue
            if not node.get("remote"):
                continue
            targets.append((node["name"], node))
    else:
        if isinstance(names, str):
            names = [names]
        if not isinstance(names, (list, tuple)):
            raise _bad("names 必须是字符串列表")
        targets = []
        seen = set()
        for raw in names:
            if not isinstance(raw, str) or not raw.strip():
                raise _bad("names 只能包含非空字符串")
            name = raw.strip()
            if name in seen:
                continue
            seen.add(name)
            try:
                _validate_node_name(name)
            except CliError as exc:
                items.append({"name": name[:120], "behind": None, "commits": [],
                              "error": exc.message})
                continue
            node = _find_scan_node(scan, name)
            if node is None:
                items.append({"name": name, "behind": None, "commits": [],
                              "error": "节点不存在或不在 custom_nodes"})
                continue
            targets.append((node["name"], node))

    total = max(1, len(targets))
    for idx, (name, node) in enumerate(targets, start=1):
        _check_cancel(handle)
        _progress(handle, detail=f"检查更新：{name}（{idx}/{len(targets)}）",
                  progress=round(idx / total * 100, 1))
        path = node.get("path")
        if not node.get("is_git"):
            items.append({"name": name, "behind": None, "commits": [],
                          "error": "不是 git 仓库"})
            continue
        if not node.get("remote"):
            items.append({"name": name, "behind": None, "commits": [],
                          "error": "未配置远程仓库 remote"})
            continue
        item = {"name": name, "behind": None, "commits": [], "dirty": bool(node.get("dirty"))}
        try:
            if not path:
                raise CliError("not_found", "节点目录未知")
            gitmirror.git_fetch(path, cfg=config.load(), handle=handle)
            rc, out, err = _git_text(
                path, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
                facade=facade, handle=handle)
            if rc == 0 and out:
                item["upstream"] = out.splitlines()[0].strip()
            rc, out, err = _git_text(path, ["rev-list", "--count", "HEAD..@{u}"],
                                     facade=facade, handle=handle)
            if rc != 0:
                item["error"] = "未设置上游分支" + (f"：{err[:160]}" if err else "")
                items.append(item)
                continue
            try:
                item["behind"] = int(out.splitlines()[0].strip())
            except (ValueError, IndexError):
                item["error"] = "无法解析落后提交数"
                items.append(item)
                continue
            rc, out, err = _git_text(path, ["log", "--oneline", "HEAD..@{u}", "-n", "20"],
                                     facade=facade, handle=handle)
            if rc == 0:
                item["commits"] = [ln.strip()[:300] for ln in out.splitlines() if ln.strip()][:20]
            else:
                item["error"] = f"读取变更列表失败：{err[:160] or 'git 错误'}"
            rc, out, _err = _git_text(path, ["status", "--porcelain"], facade=facade, handle=handle)
            if rc == 0:
                item["dirty"] = bool([ln for ln in out.splitlines() if ln.strip()])
            items.append(item)
        except CliError as exc:
            item["error"] = _scrub_cli(exc)
            items.append(item)
        except Exception as exc:  # noqa: BLE001 - 单节点失败不影响其他节点
            item["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
            items.append(item)
    return {"items": items, "count": len(items)}


def _check_comfy_stopped(facade=None) -> None:
    if check_comfy_running(facade=facade):
        raise CliError("comfy_running", "请先停止 ComfyUI 再进行节点更新或回滚",
                       hint="ComfyUI 运行中可能占用节点目录文件；停止后重试。")


def _dirty_files(repo: Path, facade=None) -> list:
    rc, out, err = _git_text(repo, ["status", "--porcelain"], facade=facade)
    if rc != 0:
        raise CliError("git_failed", f"读取工作区状态失败：{err[:200] or 'git 错误'}")
    return [ln.rstrip()[:300] for ln in out.splitlines() if ln.strip()][:100]


def update_node(name, *, confirm: bool = False, facade=None, comfy_dir=None, handle=None) -> dict:
    """fast-forward 更新节点；脏工作区拒绝，更新前记录 previous_commit。"""
    if confirm is not True:
        raise _bad("更新节点需要 confirm: true")
    _require_write_context(facade, comfy_dir)
    _require_git(facade)
    if not isinstance(name, str) or not name.strip():
        raise _bad("name 必须是节点目录名")
    base, custom = _custom_nodes(comfy_dir)
    path, base_name, enabled = _find_node_entry(custom, name.strip())
    if not os.path.lexists(path / ".git"):
        raise CliError("not_git", f"节点不是 git 仓库：{base_name}")
    _check_comfy_stopped(facade)
    _progress(handle, detail=f"检查工作区：{base_name}", progress=10)
    _check_cancel(handle)
    dirty = _dirty_files(path, facade)
    if dirty:
        raise CliError("dirty_worktree",
                       f"节点 {base_name} 有本地修改，已拒绝更新",
                       hint="请先提交或还原本地修改后重试。修改文件：" + ", ".join(dirty[:5]),
                       data={"files": dirty})
    _progress(handle, detail=f"更新前自动快照：{base_name}", progress=20)
    snapshot = _snapshot_for_auto(facade, f"更新节点 {base_name} 前自动快照", handle=handle)
    if not snapshot.get("ok"):
        raise CliError("safety_snapshot_failed", "更新前快照失败，已中止更新。",
                       hint="检查数据目录和节点目录权限后重试。")
    rc, out, err = _git_text(path, ["rev-parse", "HEAD"], facade=facade, handle=handle)
    if rc != 0 or not out:
        raise CliError("git_failed", f"读取当前提交失败：{err[:200] or 'git 错误'}")
    previous = out.splitlines()[0].strip()
    installed = _load_installed()
    key = _state_key(installed, base_name)
    entry = dict(installed[key]) if key else {}
    state_name = key or base_name
    if not entry.get("repo_url"):
        rc2, out2, _err2 = _git_text(path, ["remote", "get-url", "origin"], facade=facade, handle=handle)
        if rc2 == 0 and out2:
            entry["repo_url"] = out2.splitlines()[0].strip()
    entry["previous_commit"] = previous
    entry["updated_at"] = _now_iso()
    installed[state_name] = dict(entry)
    _save_installed(installed)

    _progress(handle, detail=f"拉取远程更新：{base_name}", progress=40)
    _check_cancel(handle)
    try:
        gitmirror.git_fetch(path, cfg=config.load(), handle=handle)
    except CliError as exc:
        raise CliError("git_failed", f"拉取更新失败：{_scrub_cli(exc)}",
                       hint="工作区保持原状；检查网络或 Git 镜像设置后重试。") from None
    rc, out, err = _git_text(path, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
                             facade=facade, handle=handle)
    upstream = out.splitlines()[0].strip() if rc == 0 and out else None
    _progress(handle, detail=f"合并上游更新：{upstream or '@{u}'}", progress=70)
    _check_cancel(handle)
    rc, out, err = _git_text(path, ["merge", "--ff-only", "@{u}"], facade=facade, handle=handle)
    if rc != 0:
        low_err = (err or "").lower()
        if not upstream and ("upstream" in low_err or "unknown revision" in low_err
                             or "not a valid object name" in low_err or "no tracking" in low_err):
            raise CliError("no_upstream", f"节点 {base_name} 未设置上游分支，无法更新",
                           hint="请先手动设置分支追踪关系。")
        raise CliError("update_failed",
                       f"更新失败（保留原提交 {previous[:12]}）：{err[:300] or '快进合并失败'}",
                       hint="本地可能有分叉提交或新改动；请先手动处理或回滚。")
    rc, out, err = _git_text(path, ["rev-parse", "HEAD"], facade=facade, handle=handle)
    new_commit = out.splitlines()[0].strip() if rc == 0 and out else previous
    entry["commit"] = new_commit
    entry["previous_commit"] = previous
    entry["updated_at"] = _now_iso()
    installed = _load_installed()
    installed[state_name] = dict(entry)
    _save_installed(installed)
    _progress(handle, detail=f"更新完成：{base_name}", progress=100)
    return {"ok": True, "name": base_name, "from": previous, "to": new_commit,
            "previous_commit": previous, "commit": new_commit, "upstream": upstream,
            "enabled": enabled, "state": dict(entry), "snapshot": snapshot,
            "changed": new_commit != previous}


def rollback_node(name, *, commit=None, confirm: bool = False,
                  allow_overwrite_local: bool = False, facade=None, comfy_dir=None,
                  handle=None) -> dict:
    """回滚到 installed.json 的 previous_commit 或指定 commit/tag（detached）。"""
    if confirm is not True:
        raise _bad("回滚节点需要 confirm: true")
    _require_write_context(facade, comfy_dir)
    _require_git(facade)
    if not isinstance(name, str) or not name.strip():
        raise _bad("name 必须是节点目录名")
    base, custom = _custom_nodes(comfy_dir)
    path, base_name, enabled = _find_node_entry(custom, name.strip())
    if not os.path.lexists(path / ".git"):
        raise CliError("not_git", f"节点不是 git 仓库：{base_name}")
    _check_comfy_stopped(facade)
    installed = _load_installed()
    key = _state_key(installed, base_name)
    entry = dict(installed[key]) if key else {}
    state_name = key or base_name
    if commit is None:
        target = entry.get("previous_commit")
        if not target:
            raise CliError("bad_param", f"没有可回滚的目标提交：{base_name} 未记录 previous_commit",
                           hint="请显式传入 commit 或 tag。")
    else:
        target = str(commit).strip()
    if not target or len(target) > 200 or target.startswith("-") or ".." in target \
            or not _COMMIT_RE.match(target):
        raise _bad("commit/tag 不合法（只接受提交哈希或标签名）")
    _progress(handle, detail=f"检查工作区：{base_name}", progress=10)
    _check_cancel(handle)
    dirty = _dirty_files(path, facade)
    if dirty and allow_overwrite_local is not True:
        raise CliError("dirty_worktree",
                       f"节点 {base_name} 有本地修改，已拒绝回滚",
                       hint="确认覆盖请设置 allow_overwrite_local=true。修改文件：" + ", ".join(dirty[:5]),
                       data={"files": dirty})
    rc, out, err = _git_text(path, ["rev-parse", "HEAD"], facade=facade, handle=handle)
    from_commit = out.splitlines()[0].strip() if rc == 0 and out else None
    _progress(handle, detail=f"回滚前自动快照：{base_name}", progress=25)
    snapshot = _snapshot_for_auto(facade, f"回滚节点 {base_name} 前自动快照", handle=handle)
    _progress(handle, detail=f"检出目标版本：{target}", progress=55)
    _check_cancel(handle)
    rc, out, err = _git_text(path, ["checkout", "--force", target], facade=facade, handle=handle)
    if rc != 0:
        raise CliError("rollback_failed", f"回滚失败：{err[:300] or 'git checkout 失败'}",
                       hint="当前提交保持不变；请确认目标提交/标签存在。")
    rc, out, _err = _git_text(path, ["rev-parse", "HEAD"], facade=facade, handle=handle)
    to_commit = out.splitlines()[0].strip() if rc == 0 and out else target
    entry["commit"] = to_commit
    entry["previous_commit"] = from_commit
    entry["updated_at"] = _now_iso()
    installed = _load_installed()
    installed[state_name] = dict(entry)
    _save_installed(installed)
    _progress(handle, detail=f"回滚完成：{base_name}", progress=100)
    return {"ok": True, "name": base_name, "from": from_commit, "to": to_commit,
            "target": target, "enabled": enabled, "state": dict(entry),
            "snapshot": snapshot}


# ---------------------------------------------------------------------------
# ComfyUI 在线探测
# ---------------------------------------------------------------------------

def check_comfy_running(facade=None) -> bool:
    """对配置的 comfy_url/system_stats 做短超时只读探测。"""
    try:
        cfg = config.load()
        url = str(cfg.get("comfy_url") or "").strip()
        if not url:
            return False
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return False
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "https" else 80)
        base_path = parts.path.rstrip("/")
        path = f"{base_path}/system_stats" if base_path else "/system_stats"
        timeout = 1.0
        if parts.scheme == "https":
            conn = http.client.HTTPSConnection(host, port, timeout=timeout)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            conn.request("GET", path, headers={"User-Agent": "BridgeStudio-node-manager"})
            resp = conn.getresponse()
            try:
                resp.read(256)
            except Exception:
                pass
            return 200 <= int(getattr(resp, "status", 0) or 0) < 300
        finally:
            try:
                conn.close()
            except Exception:
                pass
    except Exception:  # noqa: BLE001 - 探测失败视为未运行
        return False


# ---------------------------------------------------------------------------
# 依赖静态扫描
# ---------------------------------------------------------------------------

def _normalize_pkg(name: str) -> str:
    return re.sub(r"[-_.]+", "-", str(name).strip().lower())


def _version_tuple(version: str):
    """把版本粗略转成可比较的整数元组（去尾零）。"""
    parts = re.split(r"[._-]", str(version).strip())
    nums = []
    for part in parts:
        m = re.match(r"^(\d+)", part)
        nums.append(int(m.group(1)) if m else 0)
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    return tuple(nums)


def _cmp_versions(a: str, b: str) -> int:
    ta, tb = _version_tuple(a), _version_tuple(b)
    if ta < tb:
        return -1
    if ta > tb:
        return 1
    return 0


def _parse_spec(spec: str):
    """解析简单版本区间；空串返回 []；无法识别返回 None。"""
    text = str(spec or "").strip()
    if not text:
        return []
    constraints = []
    for part in text.split(","):
        item = part.strip()
        if not item:
            continue
        if item.startswith("(") and item.endswith(")"):
            item = item[1:-1].strip()
        m = re.match(r"^(===|==|!=|>=|<=|~=|>|<)\s*([0-9A-Za-z*._+!-]+)\Z", item)
        if not m:
            return None
        op, ver = m.group(1), m.group(2)
        if op == "===":
            op = "=="
        constraints.append((op, ver))
    return constraints


def _wildcard_match(version: str, pattern: str) -> bool:
    prefix = pattern[:-2] if pattern.endswith(".*") else pattern.rstrip("*")
    parts = [p for p in re.split(r"[._-]", prefix) if p != ""]
    vparts = re.split(r"[._-]", str(version).strip())
    if len(vparts) < len(parts):
        return False
    return all(re.match(r"^\d+", vp) and int(re.match(r"^\d+", vp).group(1)) == int(pp)
               if pp.isdigit() else vp == pp
               for vp, pp in zip(vparts, parts))


def _spec_satisfied(version: str, spec: str):
    """True/False；规格无法解析或版本未知时返回 None。"""
    constraints = _parse_spec(spec)
    if constraints is None:
        return None
    if not str(version or "").strip():
        return None
    for op, want in constraints:
        if want.endswith(".*") or want.endswith("*"):
            match = _wildcard_match(version, want)
            if op in ("==", "!="):
                if (op == "==" and not match) or (op == "!=" and match):
                    return False
            else:
                return None
            continue
        cmp_val = _cmp_versions(version, want)
        if op == "==" and cmp_val != 0:
            return False
        if op == "!=" and cmp_val == 0:
            return False
        if op == ">=" and cmp_val < 0:
            return False
        if op == "<=" and cmp_val > 0:
            return False
        if op == ">" and cmp_val <= 0:
            return False
        if op == "<" and cmp_val >= 0:
            return False
        if op == "~=":
            base_parts = re.split(r"[._-]", want)
            if cmp_val < 0:
                return False
            if len(base_parts) >= 2:
                prefix = ".".join(base_parts[:-1]) + ".*"
                if not _wildcard_match(version, prefix):
                    return False
    return True


def _read_requirements(path: Path):
    """返回 (parsed list, error)。解析简单 name + specifier 行。"""
    if not _is_plain_file(path):
        return [], ""
    try:
        size = os.path.getsize(path)
        if size > MAX_REQUIREMENTS_BYTES:
            return [], f"requirements.txt 超过 {MAX_REQUIREMENTS_BYTES // 1024}KB 上限"
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        return [], f"无法读取 requirements.txt：{type(exc).__name__}"
    items = []
    for raw_line in text.splitlines():
        raw = raw_line.strip()
        if not raw or raw.startswith("#"):
            continue
        line = raw
        if " #" in line:
            line = line.split(" #", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        if line.startswith(("http://", "https://", "git+", "file:")):
            continue
        base = line.split(";", 1)[0].strip()
        spec = ""
        if " @ " in base:
            name_part, _, _url = base.partition(" @ ")
            name_part = name_part.strip()
        else:
            m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*(.*)$", base)
            if not m:
                continue
            name_part = m.group(1)
            spec = m.group(2).strip()
        if not name_part:
            continue
        items.append({
            "raw": raw[:300],
            "name": name_part[:120],
            "package": _normalize_pkg(name_part)[:120],
            "spec": spec[:200],
        })
    return items, ""


def _constraints_conflict(constraints):
    """constraints: list[(op, ver)]（跨节点同一包）；返回冲突说明或空串。"""
    if len(constraints) < 2:
        return ""
    exacts = []
    for op, ver in constraints:
        if op == "==" and not ver.endswith("*"):
            if ver not in exacts:
                exacts.append(ver)
    if len(exacts) > 1:
        return "存在多个不同精确版本：" + ", ".join(f"=={v}" for v in exacts)
    if len(exacts) == 1:
        exact = exacts[0]
        for op, ver in constraints:
            if ver.endswith("*"):
                if op == "!=":
                    continue
                continue
            cmp_val = _cmp_versions(exact, ver)
            ok = True
            if op == "==" and cmp_val != 0:
                ok = False
            elif op == "!=" and cmp_val == 0:
                ok = False
            elif op == ">=" and cmp_val < 0:
                ok = False
            elif op == "<=" and cmp_val > 0:
                ok = False
            elif op == ">" and cmp_val <= 0:
                ok = False
            elif op == "<" and cmp_val >= 0:
                ok = False
            elif op == "~=":
                parts = re.split(r"[._-]", ver)
                ok = cmp_val >= 0 and (len(parts) < 2 or _wildcard_match(
                    exact, ".".join(parts[:-1]) + ".*"))
            if not ok:
                return f"精确版本 =={exact} 与约束 {op}{ver} 不兼容"
        return ""
    lowers = []
    uppers = []
    for op, ver in constraints:
        if op in (">=", ">", "~="):
            lowers.append((op if op != "~=" else ">=", ver))
            if op == "~=":
                parts = re.split(r"[._-]", ver)
                if len(parts) >= 2:
                    bumped = list(parts[:-1])
                    m = re.match(r"^(\d+)", bumped[-1])
                    if m:
                        bumped[-1] = str(int(m.group(1)) + 1)
                        uppers.append(("<", ".".join(bumped)))
        elif op in ("<=", "<"):
            uppers.append((op, ver))
    lowers = [c for c in lowers if c[1]]
    uppers = [c for c in uppers if c[1]]
    if lowers and uppers:
        # 找最大下界与最小上界
        max_low = lowers[0]
        for cand in lowers[1:]:
            cmp_val = _cmp_versions(cand[1], max_low[1])
            if cmp_val > 0 or (cmp_val == 0 and cand[0] == ">" and max_low[0] != ">"):
                max_low = cand
        min_high = uppers[0]
        for cand in uppers[1:]:
            cmp_val = _cmp_versions(cand[1], min_high[1])
            if cmp_val < 0 or (cmp_val == 0 and cand[0] == "<" and min_high[0] != "<"):
                min_high = cand
        cmp_val = _cmp_versions(max_low[1], min_high[1])
        if cmp_val > 0:
            return f"下界 {max_low[0]}{max_low[1]} 高于上界 {min_high[0]}{min_high[1]}"
        if cmp_val == 0 and (max_low[0] == ">" or min_high[0] == "<"):
            return f"下界 {max_low[0]}{max_low[1]} 与上界 {min_high[0]}{min_high[1]} 没有可行版本"
    return ""


def dependency_scan(*, facade=None, comfy_dir=None) -> dict:
    """只读静态扫描已启用节点的 requirements.txt，统计缺失与版本冲突。"""
    scan = scan_nodes(comfy_dir, facade=facade)
    if not scan.get("exists"):
        reason = scan.get("reason") or "custom_nodes 不存在"
        return {"nodes": [], "conflicts": [], "installed": False,
                "error": reason, "environment_error": ""}
    nodes_out = []
    per_pkg = {}
    for node in scan.get("nodes") or []:
        if not node.get("enabled") or not node.get("has_requirements"):
            continue
        path = Path(node.get("path") or "") / "requirements.txt"
        reqs, read_err = _read_requirements(path)
        node_out = {"name": node["name"], "requirements": reqs, "missing": []}
        if read_err:
            node_out["error"] = read_err
        for req in reqs:
            pkg = req["package"]
            per_pkg.setdefault(pkg, []).append({
                "node": node["name"], "spec": req["spec"], "constraints": _parse_spec(req["spec"]) or []})
        nodes_out.append(node_out)

    conflicts = []
    for pkg in sorted(per_pkg):
        entries = per_pkg[pkg]
        constrained = [e for e in entries if e["spec"]]
        if len(constrained) < 2:
            continue
        constraints = []
        for e in constrained:
            constraints.extend(e["constraints"])
        reason = _constraints_conflict(constraints)
        if reason:
            versions = [{"node": e["node"], "spec": e["spec"]} for e in constrained]
            desc = "；".join(f"{v['node']} 要求 {pkg}{v['spec']}" for v in versions)
            conflicts.append({"package": pkg, "versions": versions,
                              "message": f"依赖冲突（{pkg}）：{reason}。{desc}"})

    # 环境包版本（env_ops 可用时用于标记 missing / ok）
    installed = False
    env_error = ""
    packages_norm = {}
    env_mod, imp_err = _env_ops_module()
    if env_mod is None:
        env_error = imp_err
    else:
        try:
            detect = getattr(env_mod, "detect_python", None)
            pkg_fn = getattr(env_mod, "package_versions", None)
            if callable(detect) and callable(pkg_fn):
                info = detect(facade, cfg=config.load())
                if isinstance(info, dict) and info.get("ok") and info.get("path"):
                    pv = pkg_fn(facade, info.get("path"), handle=None)
                    if isinstance(pv, dict) and pv.get("ok") and isinstance(pv.get("packages"), dict):
                        packages_norm = {_normalize_pkg(k): str(v) for k, v in pv["packages"].items()}
                        installed = True
                    elif isinstance(pv, dict):
                        env_error = str(pv.get("error") or "package_versions 失败")[:300]
                    else:
                        env_error = "package_versions 返回格式异常"
                else:
                    env_error = str((info or {}).get("error") if isinstance(info, dict) else "")[:300] \
                        or "未找到可用的 Python"
            else:
                env_error = "env_ops 缺少 detect_python / package_versions"
        except Exception as exc:  # noqa: BLE001 - 只读诊断降级
            env_error = f"{type(exc).__name__}: {str(exc)[:240]}"

    if installed:
        for node_out in nodes_out:
            missing = []
            for req in node_out["requirements"]:
                pkg = req["package"]
                if pkg not in packages_norm:
                    req["ok"] = False
                    if pkg not in missing:
                        missing.append(pkg)
                else:
                    ok = _spec_satisfied(packages_norm[pkg], req["spec"])
                    if ok is not None:
                        req["ok"] = bool(ok)
            node_out["missing"] = missing
    return {"nodes": nodes_out, "conflicts": conflicts, "installed": installed,
            "environment_error": env_error}


# ---------------------------------------------------------------------------
# 启动诊断
# ---------------------------------------------------------------------------

def startup_diagnostics(comfy_dir=None, text: str | None = None, facade=None) -> dict:
    """读取最近 ComfyUI 启动日志并解析，关联节点列表。"""
    log_name = ""
    log_error = ""
    if text is None:
        try:
            from .services import comfy_log
            data = comfy_log.read(config.state_dir("logs"), {})
            if isinstance(data, dict):
                raw_text = data.get("text") or ""
                log_name = str(data.get("name") or "")
            else:
                raw_text = ""
        except Exception as exc:  # noqa: BLE001 - 日志不可读不崩溃
            raw_text = ""
            log_error = f"{type(exc).__name__}: {str(exc)[:200]}"
    else:
        raw_text = text if isinstance(text, str) else str(text)
    parsed = parse_startup_log(raw_text)
    scan = scan_nodes(comfy_dir, facade=facade)
    nodes = [n for n in (scan.get("nodes") or []) if isinstance(n, dict)]
    matched_items = []
    for failure in parsed["failed"]:
        target = str(failure.get("path") or failure.get("name") or "")
        norm_target = target.replace("\\", "/").rstrip("/")
        base_target = norm_target.rsplit("/", 1)[-1]
        matched = None
        for node in nodes:
            npath = str(node.get("path") or "").replace("\\", "/").rstrip("/")
            nbase = npath.rsplit("/", 1)[-1]
            node_base = nbase[:-9] if nbase.lower().endswith(".disabled") else nbase
            if not target:
                continue
            if norm_target == npath or norm_target == nbase or base_target in (nbase, node_base) \
                    or str(failure.get("name") or "").casefold() in (
                        node.get("name", "").casefold(), nbase.casefold(), node_base.casefold()):
                matched = node
                break
        item = dict(failure)
        item["node"] = matched.get("name") if matched else None
        item["enabled"] = matched.get("enabled") if matched else None
        matched_items.append(item)
    return {
        "failed": parsed["failed"],
        "missing_modules": parsed["missing_modules"],
        "nodes_with_errors": matched_items,
        "line_count": parsed["line_count"],
        "log_name": log_name,
        "log_error": log_error,
        "scan_error": scan.get("reason") if not scan.get("exists") else "",
    }
