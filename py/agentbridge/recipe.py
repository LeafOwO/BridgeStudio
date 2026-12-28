"""可复现环境配方（K-18）：导出、严格校验与按步骤幂等应用。

配方只包含公开元信息：ComfyUI 核心提交、自定义节点与提交、Python 依赖、
白名单启动参数和模型清单；任何本机绝对路径、凭据与代理都会被拒绝。
导入时按步骤执行，缺失节点才会克隆，已存在节点只做 fetch/checkout，
依赖只安装缺失/版本不同的包，模型只报告缺失清单不自动下载。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import stat
import time
import urllib.parse
from pathlib import Path

from . import __version__, config, env_ops, env_snapshot, gitmirror, pathsafe, plugin_logs
from .output import CliError
from .tasks import CancelledError as TaskCancelled

RECIPE_SCHEMA = 1
RECIPE_KIND = "bridge-studio-env-recipe"

_DRIVE_PATH_RE = re.compile(r"(?i)(?<![\w])[a-z]:[\\/]")
_FILE_URI_RE = re.compile(r"(?i)^file:")
_SENSITIVE_KEYS = {
    "token", "password", "secret", "api_key", "apikey", "authorization",
    "proxy", "credential", "credentials", "access_token", "refresh_token",
}
_SENSITIVE_QUERY = {
    "token", "access_token", "api_key", "apikey", "key", "signature", "sig",
    "password", "secret", "auth", "authorization",
}
_TOP_KEYS = {"schema", "kind", "exported_at", "bridge_version", "comfy",
             "custom_nodes", "packages", "launch", "models"}
_COMFY_KEYS = {"remote", "commit", "branch"}
_NODE_KEYS = {"name", "remote", "commit"}
_PACKAGES_KEYS = {"python_version", "requirements"}
_LAUNCH_KEYS = {"comfy_extra_args", "skip_dependency_prep"}
_MODEL_KEYS = {"kind", "filename", "size", "source", "sha256"}
_MODEL_EXTS = {
    ".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf", ".onnx", ".sft",
}
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_KIND_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,48}$")
_NODE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$")
_PYVER_RE = re.compile(r"^\d+(?:\.\d+){1,3}$")
_COMMIT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,128}$")
_SCP_URL_RE = re.compile(r"^git@[A-Za-z0-9_.-]+:[A-Za-z0-9_./-]+$")


def _bad(msg: str) -> CliError:
    return CliError(
        "bad_param",
        f"配方不合法：{msg}",
        hint="配方必须是 Bridge Studio 导出的 JSON（schema:1、kind:bridge-studio-env-recipe）；可先导出样例再修改。",
    )


def _is_int(value) -> bool:
    return type(value) is int


def _valid_git_url(raw, *, allow_empty: bool = True) -> bool:
    if raw is None:
        return allow_empty
    if not isinstance(raw, str):
        return False
    text = raw.strip()
    if not text:
        return allow_empty
    if len(text) > 1024 or any(ch.isspace() or ord(ch) < 32 for ch in text):
        return False
    if _SCP_URL_RE.match(text):
        return True
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.query or parsed.fragment:
        return False
    return True


def _valid_http_url(raw, *, allow_empty: bool = False) -> bool:
    if raw is None:
        return allow_empty
    if not isinstance(raw, str):
        return False
    text = raw.strip()
    if not text:
        return allow_empty
    if len(text) > 1024 or any(ch.isspace() or ord(ch) < 32 for ch in text):
        return False
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.query:
        for pair in parsed.query.split("&"):
            key = pair.split("=", 1)[0].strip().lower()
            if key in _SENSITIVE_QUERY:
                return False
    return True


def _valid_branch(raw) -> bool:
    if raw is None:
        return True
    if not isinstance(raw, str):
        return False
    text = raw.strip()
    if not text:
        return True
    if not _BRANCH_RE.match(text) or ".." in text or text.startswith(("/", "-", ".")):
        return False
    if text.endswith(("/", ".")) or "//" in text:
        return False
    return True


def _valid_node_name(name) -> bool:
    if not isinstance(name, str) or not _NODE_RE.match(name) or name.endswith("."):
        return False
    return name.split(".", 1)[0].upper() not in _RESERVED_NAMES


def _valid_model_filename(name) -> bool:
    if not isinstance(name, str) or not name or len(name) > 512:
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        return False
    if "\\" in name or ":" in name or name.startswith("/"):
        return False
    parts = name.split("/")
    for part in parts:
        if not part or part in (".", ".."):
            return False
        if len(part) > 160 or part.endswith((" ", ".")):
            return False
        if any(ch in part for ch in '<>"|?*'):
            return False
    return True


def _valid_kind(kind) -> bool:
    if not isinstance(kind, str) or not _KIND_RE.match(kind):
        return False
    return kind not in (".", "..") and not kind.endswith(".")


def _validate_commit_field(raw, where: str) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise _bad(f"{where} 必须是字符串")
    text = raw.strip()
    if text and (".." in text or text.endswith(".") or not _COMMIT_RE.match(text)):
        raise _bad(f"{where} 必须是合法的提交哈希或 ref（禁止空白、.. 与路径分隔符）")
    return text


def _require_dict(data, key: str) -> dict:
    value = data.get(key)
    if not isinstance(value, dict):
        raise _bad(f"{key} 必须是对象")
    unknown = set(value) - {
        "comfy": _COMFY_KEYS, "packages": _PACKAGES_KEYS, "launch": _LAUNCH_KEYS,
    }[key]
    if unknown:
        raise _bad(f"{key} 包含未知字段：" + ", ".join(sorted(unknown)[:5]))
    return value


def validate_recipe(data) -> dict:
    """严格校验配方；不合法抛 CliError('bad_param', 具体原因)，返回规范化副本。"""
    if not isinstance(data, dict):
        raise _bad("顶层必须是 JSON 对象")
    unknown = set(data) - _TOP_KEYS
    if unknown:
        raise _bad("顶层包含未知字段：" + ", ".join(sorted(unknown)[:5]))
    for required in ("schema", "kind", "comfy", "custom_nodes", "packages", "launch", "models"):
        if required not in data:
            raise _bad(f"缺少必填字段：{required}")
    if not _is_int(data["schema"]) or data["schema"] != RECIPE_SCHEMA:
        raise _bad("schema 必须是整数 1")
    if data["kind"] != RECIPE_KIND:
        raise _bad(f"kind 必须是 {RECIPE_KIND}")
    exported_at = data.get("exported_at", "")
    if not isinstance(exported_at, str) or len(exported_at) > 64:
        raise _bad("exported_at 必须是不超过 64 字的字符串")
    bridge_version = data.get("bridge_version", "")
    if not isinstance(bridge_version, str) or len(bridge_version) > 32:
        raise _bad("bridge_version 必须是不超过 32 字的字符串")

    comfy_raw = _require_dict(data, "comfy")
    comfy = {
        "remote": comfy_raw.get("remote", ""),
        "commit": _validate_commit_field(comfy_raw.get("commit", ""), "comfy.commit"),
        "branch": comfy_raw.get("branch", ""),
    }
    for key in ("remote", "branch"):
        if not isinstance(comfy[key], str):
            raise _bad(f"comfy.{key} 必须是字符串")
    comfy["remote"] = comfy["remote"].strip()
    comfy["branch"] = comfy["branch"].strip()
    if not _valid_git_url(comfy["remote"], allow_empty=True):
        raise _bad("comfy.remote 必须是 http(s) 无凭据地址或 git@host:repo 形式")
    if not _valid_branch(comfy["branch"]):
        raise _bad("comfy.branch 不合法")

    nodes_raw = data["custom_nodes"]
    if not isinstance(nodes_raw, list) or len(nodes_raw) > 200:
        raise _bad("custom_nodes 必须是不超过 200 项的数组")
    nodes: list[dict] = []
    seen_nodes: set[str] = set()
    for index, item in enumerate(nodes_raw):
        if not isinstance(item, dict):
            raise _bad(f"custom_nodes[{index}] 必须是对象")
        unknown_item = set(item) - _NODE_KEYS
        if unknown_item:
            raise _bad(f"custom_nodes[{index}] 包含未知字段：" + ", ".join(sorted(unknown_item)[:5]))
        name = item.get("name")
        if not _valid_node_name(name):
            raise _bad(f"custom_nodes[{index}].name 不是合法的节点目录名（禁止路径分隔符与 ..）")
        if name in seen_nodes:
            raise _bad(f"custom_nodes 名称重复：{name}")
        seen_nodes.add(name)
        remote = item.get("remote", "")
        if not isinstance(remote, str):
            raise _bad(f"custom_nodes[{index}].remote 必须是字符串")
        remote = remote.strip()
        if not _valid_git_url(remote, allow_empty=True):
            raise _bad(f"custom_nodes[{index}].remote 必须是 http(s) 无凭据地址或 git@host:repo 形式")
        commit = _validate_commit_field(item.get("commit", ""), f"custom_nodes[{index}].commit")
        nodes.append({"name": name, "remote": remote, "commit": commit})

    packages_raw = _require_dict(data, "packages")
    python_version = packages_raw.get("python_version", "")
    if not isinstance(python_version, str):
        raise _bad("packages.python_version 必须是字符串")
    python_version = python_version.strip()
    if python_version and not _PYVER_RE.match(python_version):
        raise _bad("packages.python_version 格式不合法（例如 3.11.9）")
    requirements = packages_raw.get("requirements")
    if not isinstance(requirements, list) or len(requirements) > 500:
        raise _bad("packages.requirements 必须是不超过 500 项的字符串数组")
    clean_requirements: list[str] = []
    for index, line in enumerate(requirements):
        if not isinstance(line, str):
            raise _bad(f"packages.requirements[{index}] 必须是字符串")
        try:
            parsed = env_ops.parse_package_spec(line)
        except CliError as exc:
            raise _bad(f"packages.requirements[{index}] 不安全或不合法：{exc.message}") from None
        clean_requirements.append(parsed["raw"])

    launch_raw = _require_dict(data, "launch")
    args_raw = launch_raw.get("comfy_extra_args", [])
    if not isinstance(args_raw, list) or len(args_raw) > 32:
        raise _bad("launch.comfy_extra_args 必须是不超过 32 项的字符串数组")
    clean_args: list[str] = []
    for index, arg in enumerate(args_raw):
        if not isinstance(arg, str) or arg not in env_ops.ALLOWED_START_ARGS:
            raise _bad(f"launch.comfy_extra_args[{index}] 不在允许的启动参数白名单内")
        if arg not in clean_args:
            clean_args.append(arg)
    skip_prep = launch_raw.get("skip_dependency_prep", False)
    if type(skip_prep) is not bool:
        raise _bad("launch.skip_dependency_prep 必须是布尔值")

    models_raw = data["models"]
    if not isinstance(models_raw, list) or len(models_raw) > 10000:
        raise _bad("models 必须是不超过 10000 项的数组")
    models: list[dict] = []
    for index, item in enumerate(models_raw):
        if not isinstance(item, dict):
            raise _bad(f"models[{index}] 必须是对象")
        unknown_item = set(item) - _MODEL_KEYS
        if unknown_item:
            raise _bad(f"models[{index}] 包含未知字段：" + ", ".join(sorted(unknown_item)[:5]))
        kind = item.get("kind")
        filename = item.get("filename")
        size = item.get("size")
        if not _valid_kind(kind):
            raise _bad(f"models[{index}].kind 不合法")
        if not _valid_model_filename(filename):
            raise _bad(f"models[{index}].filename 必须是安全的相对路径（禁止绝对路径与 ..）")
        if not _is_int(size) or not 0 <= size <= 10 ** 15:
            raise _bad(f"models[{index}].size 必须是非负整数")
        entry = {"kind": kind, "filename": filename, "size": size}
        if "source" in item and item.get("source") is not None:
            source = item.get("source")
            if not isinstance(source, str) or not _valid_http_url(source, allow_empty=True):
                raise _bad(f"models[{index}].source 必须是 http(s) 无凭据地址")
            if source.strip():
                entry["source"] = source.strip()
        if "sha256" in item and item.get("sha256") is not None:
            digest = item.get("sha256")
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
                raise _bad(f"models[{index}].sha256 必须是 64 位十六进制")
            entry["sha256"] = digest.lower()
        models.append(entry)

    return {
        "schema": RECIPE_SCHEMA,
        "kind": RECIPE_KIND,
        "exported_at": exported_at,
        "bridge_version": bridge_version,
        "comfy": comfy,
        "custom_nodes": nodes,
        "packages": {
            "python_version": python_version,
            "requirements": clean_requirements,
        },
        "launch": {
            "comfy_extra_args": clean_args,
            "skip_dependency_prep": skip_prep,
        },
        "models": models,
    }


# ---------- 私有路径与凭据扫描 ----------

def _assert_no_private_paths(data, roots=()) -> None:
    root_strings: list[str] = []
    for root in roots or ():
        if not root:
            continue
        try:
            text = str(Path(root))
        except (TypeError, ValueError):
            continue
        if len(text) >= 4:
            root_strings.append(text)
            if "\\" in text:
                root_strings.append(text.replace("\\", "/"))

    def fail(field: str, what: str):
        raise CliError(
            "private_path",
            f"导出中止：字段 {field or 'value'} 包含{what}。",
            hint="配方不允许本机绝对路径、凭据或代理；请检查模型文件名与启动参数。",
        )

    def walk(value, field: str):
        if isinstance(value, dict):
            for key, child in value.items():
                key_text = str(key)
                if key_text.lower() in _SENSITIVE_KEYS:
                    fail(f"{field}.{key_text}" if field else key_text, "敏感字段")
                walk(child, f"{field}.{key_text}" if field else key_text)
        elif isinstance(value, (list, tuple)):
            for index, child in enumerate(value):
                walk(child, f"{field}[{index}]")
        elif isinstance(value, str):
            text = value
            if _DRIVE_PATH_RE.search(text):
                fail(field, "本机盘符绝对路径")
            if _FILE_URI_RE.match(text):
                fail(field, "file: 协议地址")
            if text.startswith("\\\\"):
                fail(field, "UNC 网络路径")
            if "\\" in text:
                fail(field, "反斜杠路径")
            if text.startswith("/"):
                fail(field, "POSIX 绝对路径")
            if "://" in text:
                try:
                    parsed = urllib.parse.urlsplit(text)
                except ValueError:
                    parsed = None
                if parsed is not None and parsed.scheme in ("http", "https"):
                    if parsed.username is not None or parsed.password is not None:
                        fail(field, "带凭据的 URL")
                    if parsed.query:
                        for pair in parsed.query.split("&"):
                            qkey = pair.split("=", 1)[0].strip().lower()
                            if qkey in _SENSITIVE_QUERY:
                                fail(field, "带令牌参数的 URL")
            lowered = text.lower()
            for root_text in root_strings:
                if root_text.lower() in lowered:
                    fail(field, "本机绝对路径")

    walk(data, "")


# ---------- 模型扫描 ----------

def _sha256_file(path: Path, handle=None) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            while True:
                if handle is not None:
                    handle.check_cancel()
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _read_model_source(path: Path) -> str:
    sidecars = [path.with_name(path.name + ".json"), path.with_name(path.stem + ".civitai.json")]
    for sidecar in sidecars:
        try:
            info = sidecar.lstat()
            if not stat.S_ISREG(info.st_mode) or pathsafe.is_reparse_info(info) or info.st_size > 65536:
                continue
            data = json.loads(sidecar.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for key in ("source", "url", "model_url", "modelUrl", "download_url"):
            value = data.get(key)
            if not isinstance(value, str) or not value.strip():
                continue
            try:
                parsed = urllib.parse.urlsplit(value.strip())
            except ValueError:
                continue
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                continue
            if parsed.username is not None or parsed.password is not None:
                continue
            try:
                port = parsed.port
            except ValueError:
                continue
            host = parsed.hostname.lower()
            netloc = host + (f":{port}" if port else "")
            return f"{parsed.scheme}://{netloc}{parsed.path or ''}"[:500]
    return ""


def _walk_models(folder: Path, kind: str, entries: list[dict], seen: set, *,
                 include_hashes: bool, handle=None, limit: int = 5000) -> None:
    stack = [(folder, 0)]
    while stack and len(entries) < limit:
        current, depth = stack.pop()
        try:
            items = sorted(os.scandir(current), key=lambda item: item.name)
        except OSError:
            continue
        for item in items:
            if len(entries) >= limit:
                break
            name = item.name
            if name.startswith("."):
                continue
            path = Path(item.path)
            try:
                if item.is_symlink():
                    continue
                info = item.stat(follow_symlinks=False)
                if pathsafe.is_reparse_info(info):
                    continue
            except OSError:
                continue
            if stat.S_ISDIR(info.st_mode):
                if depth < 4:
                    stack.append((path, depth + 1))
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            if path.suffix.lower() not in _MODEL_EXTS:
                continue
            try:
                relative = path.relative_to(folder).as_posix()
            except ValueError:
                continue
            if not _valid_model_filename(relative):
                continue
            key = (kind, relative)
            if key in seen:
                continue
            seen.add(key)
            entry = {"kind": kind, "filename": relative, "size": int(info.st_size)}
            if include_hashes:
                digest = _sha256_file(path, handle)
                if digest:
                    entry["sha256"] = digest
            source = _read_model_source(path)
            if source:
                entry["source"] = source
            entries.append(entry)


def _scan_models(cfg: dict, include_hashes: bool, handle=None) -> list[dict]:
    entries: list[dict] = []
    seen: set[tuple[str, str]] = set()
    comfy_raw = str(cfg.get("comfy_dir") or "").strip()
    comfy_path = None
    if comfy_raw:
        try:
            comfy_path = Path(os.path.expanduser(comfy_raw))
        except (OSError, ValueError):
            comfy_path = None
    models_root = None
    if comfy_path is not None:
        try:
            if (comfy_path / "models").is_dir():
                models_root = comfy_path / "models"
        except OSError:
            models_root = None
    if models_root is not None:
        try:
            children = sorted(os.scandir(models_root), key=lambda item: item.name)
        except OSError:
            children = []
        for child in children:
            if handle is not None:
                handle.check_cancel()
            if child.name.startswith("."):
                continue
            path = Path(child.path)
            try:
                if child.is_symlink():
                    continue
                info = child.stat(follow_symlinks=False)
                if pathsafe.is_reparse_info(info):
                    continue
            except OSError:
                continue
            if stat.S_ISDIR(info.st_mode):
                if _valid_kind(child.name):
                    _walk_models(path, child.name, entries, seen,
                                 include_hashes=include_hashes, handle=handle)
            elif stat.S_ISREG(info.st_mode) and path.suffix.lower() in _MODEL_EXTS:
                relative = path.name
                if _valid_model_filename(relative):
                    key = ("models", relative)
                    if key not in seen:
                        seen.add(key)
                        item = {"kind": "models", "filename": relative, "size": int(info.st_size)}
                        if include_hashes:
                            digest = _sha256_file(path, handle)
                            if digest:
                                item["sha256"] = digest
                        source = _read_model_source(path)
                        if source:
                            item["source"] = source
                        entries.append(item)
    lora_dir = None
    lora_raw = str(cfg.get("comfy_lora_dir") or "").strip()
    if lora_raw:
        try:
            lora_dir = Path(os.path.expanduser(lora_raw))
        except (OSError, ValueError):
            lora_dir = None
    elif comfy_path is not None:
        lora_dir = comfy_path / "models" / "loras"
    if lora_dir is not None:
        default_lora = models_root / "loras" if models_root is not None else None
        same = False
        try:
            same = bool(default_lora is not None and lora_dir.is_dir()
                        and lora_dir.resolve() == default_lora.resolve())
        except OSError:
            same = False
        if not same and lora_dir.is_dir():
            _walk_models(lora_dir, "loras", entries, seen,
                         include_hashes=include_hashes, handle=handle)
    entries.sort(key=lambda item: (str(item.get("kind") or "").casefold(),
                                   str(item.get("filename") or "").casefold()))
    return entries


def _recipe_roots(cfg: dict) -> list[str]:
    roots: list[str] = []
    for key in ("comfy_dir", "comfy_lora_dir"):
        p = config.path(key)
        if p is not None:
            roots.append(str(p))
    try:
        roots.append(str(config.state_root()))
    except Exception:  # noqa: BLE001
        pass
    return roots


def export_recipe(*, facade=None, include_models=True, include_hashes=False,
                  handle=None) -> dict:
    """导出当前实例的可复现环境配方；不写文件、不下载大模型。"""
    cfg = config.load()
    roots = _recipe_roots(cfg)
    if handle is not None:
        handle.check_cancel()
        handle.update(detail="读取 ComfyUI 核心版本…", progress=10)
    comfy_raw = str(cfg.get("comfy_dir") or "").strip()
    comfy_path = None
    if comfy_raw:
        try:
            comfy_path = Path(os.path.expanduser(comfy_raw))
        except (OSError, ValueError):
            comfy_path = None
    comfy_info = {"is_git": False, "commit": "", "remote": "", "branch": "", "error": ""}
    if comfy_path is not None:
        comfy_info = env_snapshot._git_info(facade, comfy_path, handle=handle)
    comfy = {
        "remote": env_snapshot._safe_remote(comfy_info.get("remote", "")),
        "commit": comfy_info.get("commit", "") if _COMMIT_RE.match(str(comfy_info.get("commit", ""))) else "",
        "branch": str(comfy_info.get("branch", "")) if _valid_branch(comfy_info.get("branch", "")) else "",
    }
    if handle is not None:
        handle.check_cancel()
        handle.update(detail="读取自定义节点版本…", progress=30)
    nodes_info, _nodes_error = env_snapshot._scan_custom_nodes(facade, comfy_path, handle=handle)
    custom_nodes: list[dict] = []
    for item in nodes_info:
        name = item.get("name")
        if not _valid_node_name(name):
            continue
        entry = {
            "name": name,
            "remote": env_snapshot._safe_remote(item.get("remote", "")),
            "commit": item.get("commit", "") if _COMMIT_RE.match(str(item.get("commit", ""))) else "",
        }
        if entry["remote"] and not _valid_git_url(entry["remote"], allow_empty=True):
            entry["remote"] = ""
        custom_nodes.append(entry)
    if handle is not None:
        handle.check_cancel()
        handle.update(detail="读取 Python 依赖列表…", progress=50)
    python_version = ""
    requirements: list[str] = []
    if facade is not None:
        py = env_ops.detect_python(facade, cfg)
        if py.get("ok"):
            python_version = str(py.get("version") or "")
            if not _PYVER_RE.match(python_version):
                python_version = ""
            pv = env_ops.package_versions(facade, py["path"], handle=handle)
            if pv.get("ok"):
                lines: list[str] = []
                for item in pv.get("items") or []:
                    name, version = str(item.get("name") or ""), str(item.get("version") or "")
                    try:
                        parsed = env_ops.parse_package_spec(f"{name}=={version}")
                    except CliError:
                        continue
                    lines.append(f"{parsed['name']}=={version}")
                requirements = sorted(set(lines), key=lambda line: line.lower())
            else:
                plugin_logs.log("env_manager", "warning",
                                f"导出配方时读取依赖失败：{pv.get('error') or '未知错误'}",
                                category="recipe")
    launch_args: list[str] = []
    raw_args = cfg.get("comfy_extra_args")
    if isinstance(raw_args, list):
        for arg in raw_args:
            if isinstance(arg, str) and arg in env_ops.ALLOWED_START_ARGS and arg not in launch_args:
                launch_args.append(arg)
    launch = {
        "comfy_extra_args": launch_args,
        "skip_dependency_prep": bool(cfg.get("skip_dependency_prep")),
    }
    models: list[dict] = []
    if include_models:
        if handle is not None:
            handle.check_cancel()
            handle.update(detail="扫描模型文件清单…", progress=70)
        models = _scan_models(cfg, bool(include_hashes), handle=handle)
    recipe_data = {
        "schema": RECIPE_SCHEMA,
        "kind": RECIPE_KIND,
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "bridge_version": __version__,
        "comfy": comfy,
        "custom_nodes": custom_nodes,
        "packages": {
            "python_version": python_version,
            "requirements": requirements,
        },
        "launch": launch,
        "models": models,
    }
    _assert_no_private_paths(recipe_data, roots)
    validated = validate_recipe(recipe_data)
    if handle is not None:
        handle.update(detail="配方导出完成", progress=100)
    return validated


# ---------- 应用配方 ----------

def _require_git_permission(facade) -> None:
    if facade is None:
        return
    checker = getattr(facade, "has", None)
    if not callable(checker):
        return
    try:
        allowed = checker("git")
    except Exception:  # noqa: BLE001
        return
    if not allowed:
        deny = getattr(facade, "deny", None)
        if callable(deny):
            deny("git", "插件未声明 git 权限")
        raise CliError("permission_denied", "插件未声明 git 权限")


def _require_fs_write_permission(facade) -> None:
    if facade is None:
        return
    checker = getattr(facade, "has", None)
    if not callable(checker):
        return
    try:
        allowed = checker("fs", "write")
    except Exception:  # noqa: BLE001
        return
    if not allowed:
        deny = getattr(facade, "deny", None)
        if callable(deny):
            deny("fs.write", "插件未声明 fs:write 权限")
        raise CliError("permission_denied", "插件未声明 fs:write 权限")


def _same_commit(left, right) -> bool:
    return env_snapshot._same_commit(left, right)


def _node_dir_exists(path: Path) -> bool:
    try:
        return path.exists() or path.is_symlink()
    except OSError:
        return False


def _apply_comfy(validated: dict, facade, handle=None) -> tuple[dict, list[str]]:
    warnings: list[str] = []
    comfy = validated["comfy"]
    step = {"id": "comfy", "label": "ComfyUI 核心", "status": "skipped", "message": ""}
    comfy_path = config.path("comfy_dir")
    if comfy_path is None or not comfy_path.is_dir():
        step["message"] = "未配置或找不到 ComfyUI 目录，跳过核心版本同步"
        warnings.append(step["message"])
        return step, warnings
    target_commit = comfy["commit"]
    if not target_commit:
        step["message"] = "配方未固定 ComfyUI 提交"
        return step, warnings
    current = env_snapshot._git_info(facade, comfy_path, handle=handle)
    if not current.get("is_git"):
        step["message"] = "ComfyUI 目录不是 git 仓库，跳过核心版本同步"
        warnings.append(step["message"])
        return step, warnings
    current_commit = str(current.get("commit") or "")
    if _same_commit(current_commit, target_commit):
        step["message"] = "ComfyUI 核心已在目标提交"
        return step, warnings
    current_remote = str(current.get("remote") or "")
    recipe_remote = comfy["remote"]
    if recipe_remote and current_remote and (
            gitmirror._canonical_key(recipe_remote) != gitmirror._canonical_key(current_remote)):
        warning = (
            "ComfyUI 仓库远端与配方不一致（当前 "
            f"{current_remote}，配方 {recipe_remote}），已跳过核心版本切换"
        )
        warnings.append(warning)
        step.update({"status": "warning", "message": warning})
        return step, warnings
    if current.get("dirty"):
        warning = "ComfyUI 工作区有本地改动，已跳过核心版本切换"
        warnings.append(warning)
        step.update({"status": "warning", "message": warning})
        return step, warnings
    if handle is not None:
        handle.check_cancel()
        handle.update(detail="切换 ComfyUI 核心版本…", progress=15)
    ok, err = env_snapshot._checkout_commit(facade, comfy_path, target_commit, handle=handle)
    if ok:
        step.update({"status": "done", "message": f"ComfyUI 核心已切换到 {target_commit[:12]}"})
    else:
        step.update({"status": "failed", "message": f"ComfyUI 核心切换失败：{err}"})
        warnings.append(step["message"])
    return step, warnings


def _apply_nodes(validated: dict, facade, handle=None) -> tuple[dict, list[str], dict]:
    warnings: list[str] = []
    summary = {"created": [], "updated": [], "skipped": [], "failed": []}
    step = {"id": "custom_nodes", "label": "自定义节点", "status": "skipped", "message": ""}
    nodes = validated["custom_nodes"]
    if not nodes:
        step["message"] = "配方没有自定义节点"
        return step, warnings, summary
    comfy_path = config.path("comfy_dir")
    if comfy_path is None or not comfy_path.is_dir():
        step["message"] = "未配置或找不到 ComfyUI 目录，跳过自定义节点同步"
        warnings.append(step["message"])
        return step, warnings, summary
    custom_root = comfy_path / "custom_nodes"
    if custom_root.exists():
        try:
            if custom_root.is_symlink():
                warning = "custom_nodes 是符号链接，已跳过节点同步"
                warnings.append(warning)
                step.update({"status": "warning", "message": warning})
                return step, warnings, summary
            info = custom_root.lstat()
            if pathsafe.is_reparse_info(info) or not stat.S_ISDIR(info.st_mode):
                warning = "custom_nodes 不是普通目录，已跳过节点同步"
                warnings.append(warning)
                step.update({"status": "warning", "message": warning})
                return step, warnings, summary
        except OSError:
            warning = "无法读取 custom_nodes 目录，已跳过节点同步"
            warnings.append(warning)
            step.update({"status": "warning", "message": warning})
            return step, warnings, summary
    for node in nodes:
        if handle is not None:
            handle.check_cancel()
        name = node["name"]
        remote = node["remote"]
        commit = node["commit"]
        target = env_snapshot._safe_child(custom_root, name)
        if target is None:
            summary["skipped"].append({"name": name, "reason": "目录名不合法或为链接"})
            continue
        if _node_dir_exists(target):
            if target.is_symlink() or not env_snapshot._is_real_dir(target):
                summary["skipped"].append({"name": name, "reason": "已存在但不是普通目录"})
                continue
            info = env_snapshot._git_info(facade, target, handle=handle)
            if not info.get("is_git"):
                summary["skipped"].append({"name": name, "reason": "已存在但不是 git 仓库"})
                warnings.append(f"节点 {name} 已存在但不是 git 仓库，已跳过")
                continue
            if not commit:
                summary["skipped"].append({"name": name, "reason": "已存在且配方未固定提交"})
                continue
            if _same_commit(info.get("commit", ""), commit):
                summary["skipped"].append({"name": name, "reason": "已在目标提交"})
                continue
            if handle is not None:
                handle.update(detail=f"拉取节点 {name}…", progress=35)
            _require_git_permission(facade)
            fetch_warning = ""
            try:
                gitmirror.git_fetch(target, handle=handle)
            except TaskCancelled:
                raise
            except CliError as exc:
                fetch_warning = f"节点 {name} 拉取失败：{gitmirror._scrub(exc.message)[:300]}"
                warnings.append(fetch_warning)
            except Exception as exc:  # noqa: BLE001
                fetch_warning = f"节点 {name} 拉取失败：{type(exc).__name__}"
                warnings.append(fetch_warning)
            info_after = env_snapshot._git_info(facade, target, handle=handle)
            if info_after.get("dirty"):
                warning = f"节点 {name} 有本地改动，未强制切换提交"
                warnings.append(warning)
                summary["skipped"].append({"name": name, "reason": "工作区有本地改动"})
                continue
            ok, err = env_snapshot._checkout_commit(facade, target, commit, handle=handle)
            if ok:
                summary["updated"].append({"name": name, "to": commit})
                if fetch_warning:
                    warnings.append(f"节点 {name} 已使用本地提交完成切换")
            else:
                summary["failed"].append({"name": name, "message": err})
                warnings.append(f"节点 {name} 切换失败：{err}")
            continue
        if not remote:
            summary["skipped"].append({"name": name, "reason": "节点缺失且配方未提供远端地址"})
            warnings.append(f"节点 {name} 缺失且配方未提供远端地址，已跳过")
            continue
        _require_git_permission(facade)
        _require_fs_write_permission(facade)
        try:
            if not custom_root.exists():
                custom_root.mkdir(parents=True, exist_ok=True)
            if custom_root.is_symlink() or not env_snapshot._is_real_dir(custom_root):
                raise CliError("bad_param", "custom_nodes 不是普通目录")
        except OSError as exc:
            summary["failed"].append({"name": name, "message": f"无法创建 custom_nodes：{type(exc).__name__}"})
            warnings.append(f"无法创建 custom_nodes，节点 {name} 未安装")
            continue
        except CliError as exc:
            summary["failed"].append({"name": name, "message": exc.message})
            warnings.append(exc.message)
            continue
        if handle is not None:
            handle.update(detail=f"克隆节点 {name}…", progress=45)
        try:
            gitmirror.git_clone(remote, target, handle=handle)
        except TaskCancelled:
            raise
        except CliError as exc:
            message = gitmirror._scrub(exc.message)[:300]
            summary["failed"].append({"name": name, "message": message})
            warnings.append(f"节点 {name} 克隆失败：{message}")
            continue
        except Exception as exc:  # noqa: BLE001
            summary["failed"].append({"name": name, "message": type(exc).__name__})
            warnings.append(f"节点 {name} 克隆失败：{type(exc).__name__}")
            continue
        if commit:
            ok, err = env_snapshot._checkout_commit(facade, target, commit, handle=handle)
            if not ok:
                summary["failed"].append({"name": name, "message": err})
                warnings.append(f"节点 {name} 已克隆但切换提交失败：{err}")
                continue
        summary["created"].append({"name": name, "commit": commit})
    if summary["failed"]:
        step["status"] = "failed"
    elif summary["created"] or summary["updated"]:
        step["status"] = "done"
    elif warnings or summary["skipped"]:
        step["status"] = "warning" if warnings else "skipped"
    parts = []
    if summary["created"]:
        parts.append(f"新增 {len(summary['created'])} 个")
    if summary["updated"]:
        parts.append(f"切换 {len(summary['updated'])} 个")
    if summary["skipped"]:
        parts.append(f"跳过 {len(summary['skipped'])} 个")
    if summary["failed"]:
        parts.append(f"失败 {len(summary['failed'])} 个")
    step["message"] = "自定义节点：" + ("、".join(parts) if parts else "无变化")
    return step, warnings, summary


def _apply_packages(validated: dict, facade, handle=None, allow_downgrade=False
                    ) -> tuple[dict, list[str], dict]:
    warnings: list[str] = []
    summary = {"installed": [], "skipped": [], "downgraded": [], "failed": []}
    step = {"id": "packages", "label": "Python 依赖", "status": "skipped", "message": ""}
    requirements = validated["packages"]["requirements"]
    if not requirements:
        step["message"] = "配方没有 Python 依赖条目"
        return step, warnings, summary
    if facade is None:
        warning = "缺少执行门面，跳过 Python 依赖同步"
        warnings.append(warning)
        steps = {"status": "warning", "message": warning}
        step.update(steps)
        return step, warnings, summary
    if handle is not None:
        handle.check_cancel()
        handle.update(detail="检查 Python 依赖…", progress=60)
    cfg = config.load()
    py = env_ops.detect_python(facade, cfg)
    if not py.get("ok"):
        message = f"未找到可用的 Python，跳过依赖同步：{py.get('error') or '探测失败'}"
        warnings.append(message)
        step.update({"status": "warning", "message": message})
        return step, warnings, summary
    current = env_ops.package_versions(facade, py["path"], handle=handle)
    if not current.get("ok"):
        message = f"读取当前依赖失败，跳过依赖同步：{current.get('error') or 'pip list 失败'}"
        warnings.append(message)
        step.update({"status": "warning", "message": message})
        return step, warnings, summary
    installed_versions = current.get("versions") or {}
    to_install: list[str] = []
    for requirement in requirements:
        parsed = env_ops.parse_package_spec(requirement)
        name = parsed["name"]
        installed_version = installed_versions.get(parsed["normalized"], "")
        if parsed["pinned"]:
            target_version = parsed["constraints"][0]["version"]
            if installed_version and env_ops.compare_versions(installed_version, target_version) == 0:
                summary["skipped"].append({
                    "name": name, "spec": requirement, "version": installed_version,
                    "reason": "已安装相同版本",
                })
                continue
            if installed_version and env_ops.compare_versions(installed_version, target_version) > 0:
                if allow_downgrade is not True:
                    reason = (f"需要降级 {name}：{installed_version} -> {target_version}，"
                              "未允许降级（allow_downgrade=false）")
                    summary["skipped"].append({
                        "name": name, "spec": requirement,
                        "from": installed_version, "to": target_version, "reason": reason,
                    })
                    warnings.append(reason)
                    continue
                to_install.append(requirement)
                continue
            to_install.append(requirement)
        else:
            if installed_version and env_ops.satisfies_spec(installed_version, parsed):
                summary["skipped"].append({
                    "name": name, "spec": requirement, "version": installed_version,
                    "reason": "已满足版本约束",
                })
                continue
            to_install.append(requirement)
    if to_install:
        if handle is not None:
            handle.update(detail=f"安装 {len(to_install)} 个依赖…", progress=70)
        try:
            result = env_ops.install_packages(
                facade, py["path"], to_install,
                allow_downgrade=allow_downgrade is True, handle=handle,
            )
        except TaskCancelled:
            raise
        except CliError as exc:
            summary["failed"].append({"reason": exc.message[:300]})
            warnings.append(f"依赖安装失败：{exc.message[:300]}")
            step.update({"status": "failed", "message": f"依赖安装失败：{exc.message[:300]}"})
            return step, warnings, summary
        except Exception as exc:  # noqa: BLE001
            summary["failed"].append({"reason": type(exc).__name__})
            warnings.append(f"依赖安装失败：{type(exc).__name__}")
            step.update({"status": "failed", "message": f"依赖安装失败：{type(exc).__name__}"})
            return step, warnings, summary
        for change in result.get("changes") or []:
            if not isinstance(change, dict):
                continue
            if change.get("action") in ("install", "upgrade", "downgrade", "reinstall", "change"):
                summary["installed"].append(change)
        summary["downgraded"] = result.get("downgraded") or []
    step["status"] = "done" if summary["installed"] else ("warning" if warnings else "skipped")
    if summary["installed"]:
        step["message"] = f"已同步 {len(summary['installed'])} 个依赖"
        if summary["downgraded"]:
            names = "、".join(str(item.get("name") or "") for item in summary["downgraded"])
            step["message"] += f"（含降级：{names}）"
    elif warnings:
        step["message"] = "部分依赖未安装：" + warnings[-1]
    else:
        step["message"] = "依赖均已满足"
    return step, warnings, summary


def _model_exists(kind: str, filename: str) -> bool:
    comfy_path = config.path("comfy_dir")
    candidates: list[Path] = []
    if comfy_path is not None:
        models_root = comfy_path / "models"
        candidates.append(models_root if kind == "models" else models_root / kind)
    lora_dir = config.lora_dir()
    if kind == "loras" and lora_dir is not None:
        candidates.append(lora_dir)
    parts = filename.split("/")
    for base in candidates:
        target = base.joinpath(*parts)
        try:
            resolved = pathsafe.resolve_within(base, target)
        except Exception:  # noqa: BLE001
            resolved = None
        try:
            if resolved is not None and resolved.is_file():
                return True
        except OSError:
            continue
    return False


def _apply_models(validated: dict) -> tuple[dict, list[dict]]:
    step = {"id": "models", "label": "模型清单", "status": "done", "message": ""}
    missing: list[dict] = []
    for model in validated["models"]:
        if not _model_exists(model["kind"], model["filename"]):
            item = {
                "kind": model["kind"],
                "filename": model["filename"],
                "size": model["size"],
            }
            if model.get("source"):
                item["source"] = model["source"]
            if model.get("sha256"):
                item["sha256"] = model["sha256"]
            missing.append(item)
    if missing:
        step["status"] = "warning"
        step["message"] = f"缺少 {len(missing)} 个模型文件（仅列出清单与来源，不自动下载）"
    else:
        step["message"] = "模型文件已齐全"
    return step, missing


def _apply_launch(validated: dict) -> tuple[dict, list[str]]:
    """把配方 launch 白名单字段写回配置（已由 validate_recipe 校验过白名单）。"""
    launch = validated.get("launch") or {}
    args = list(launch.get("comfy_extra_args") or [])
    skip_prep = launch.get("skip_dependency_prep") is True
    cfg = config.load()
    changed: list[str] = []
    if cfg.get("comfy_extra_args") != args:
        changed.append("comfy_extra_args")
    if bool(cfg.get("skip_dependency_prep")) != skip_prep:
        changed.append("skip_dependency_prep")
    if changed:
        def mutate(target: dict) -> None:
            if "comfy_extra_args" in changed:
                target["comfy_extra_args"] = args
            if "skip_dependency_prep" in changed:
                target["skip_dependency_prep"] = skip_prep
        config.update(mutate)
    step = {
        "id": "launch", "label": "启动配置",
        "status": "done" if changed else "skipped",
        "message": ("已写入配置：" + "、".join(changed)) if changed else "启动配置已与配方一致",
    }
    return step, []


def apply_recipe(data, *, confirm=False, facade=None, handle=None,
                 allow_downgrade=False) -> dict:
    """按配方幂等应用（confirm 必填）：只处理已声明步骤，不删除多余节点。"""
    if confirm is not True:
        raise CliError(
            "bad_param",
            "应用配方需要 confirm: true",
            hint="确认了解配方会切换 ComfyUI 提交、安装缺失节点与依赖后，再带 confirm: true 调用。",
        )
    validated = validate_recipe(data)
    steps: list[dict] = []
    warnings: list[str] = []
    if handle is not None:
        handle.check_cancel()
        handle.update(detail="校验配方完成", progress=5)
    comfy_step, comfy_warnings = _apply_comfy(validated, facade, handle=handle)
    steps.append(comfy_step)
    warnings.extend(comfy_warnings)
    launch_step, launch_warnings = _apply_launch(validated)
    steps.append(launch_step)
    warnings.extend(launch_warnings)
    if handle is not None:
        handle.check_cancel()
        handle.update(detail="同步自定义节点…", progress=25)
    nodes_step, nodes_warnings, nodes_summary = _apply_nodes(validated, facade, handle=handle)
    steps.append(nodes_step)
    warnings.extend(nodes_warnings)
    if handle is not None:
        handle.check_cancel()
        handle.update(detail="同步 Python 依赖…", progress=55)
    packages_step, packages_warnings, packages_summary = _apply_packages(
        validated, facade, handle=handle, allow_downgrade=allow_downgrade is True,
    )
    steps.append(packages_step)
    warnings.extend(packages_warnings)
    if handle is not None:
        handle.check_cancel()
        handle.update(detail="检查模型清单…", progress=88)
    models_step, missing_models = _apply_models(validated)
    steps.append(models_step)
    if missing_models:
        warnings.append(f"缺少 {len(missing_models)} 个模型文件，已列出来源，未自动下载")
    ok = not any(step.get("status") == "failed" for step in steps)
    summary = {
        "ok": ok,
        "created_nodes": len(nodes_summary["created"]),
        "updated_nodes": len(nodes_summary["updated"]),
        "skipped_nodes": len(nodes_summary["skipped"]),
        "failed_nodes": len(nodes_summary["failed"]),
        "installed_packages": len(packages_summary["installed"]),
        "skipped_packages": len(packages_summary["skipped"]),
        "failed_packages": len(packages_summary["failed"]),
        "downgraded_packages": len(packages_summary["downgraded"]),
        "missing_models": len(missing_models),
        "warnings": len(warnings),
    }
    if handle is not None:
        handle.update(detail="配方应用完成", progress=100)
    return {
        "ok": ok,
        "schema": validated["schema"],
        "kind": validated["kind"],
        "steps": steps,
        "warnings": warnings,
        "summary": summary,
        "comfy": {"step": comfy_step},
        "launch": launch_step,
        "custom_nodes": nodes_summary,
        "packages": packages_summary,
        "missing_models": missing_models,
    }
