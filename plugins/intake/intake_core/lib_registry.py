"""库注册表层：多库注册表读写、种子库、设置库物化与默认库管理。"""
from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from .errors import CliError, resolve_within

from . import lib_io as _io

from .lib_io import _atomic_write_bytes, _atomic_write_text, _bind_vault, _first_free_lib_id, _json_text, _prompt_file, _read_text, _real, _registry_mutation, _resolve_lib, _same_library_path, _settings_path

_STORAGE_LIBS = (
    ("prompt_library_dir", "prompt-json", "prompt-default", "提示词库"),
    ("style_library_dir", "style-md", "style-default", "画风库"),
)

def _settings_library(libraries, vault, spec, value):
    """返回已有登记或可直接登记的设置库，不触碰原库文件。"""
    key, kind, base_id, label = spec
    path = _settings_path(value, vault)
    if path is None:
        return None
    target = _prompt_file(path) if kind == 'prompt-json' else path
    for lib in libraries:
        if lib.get('type') != kind:
            continue
        try:
            # 指定具体 JSON 时，同目录另一个文件也不能抢占。
            resolved = _resolve_lib(lib, vault)
            if _real(resolved) == _real(target):
                return lib
            if kind == 'prompt-json' and path.suffix.lower() != '.json' and _same_library_path(kind, resolved, target):
                return lib
        except CliError:
            continue
    lib_id = _first_free_lib_id(base_id, {lib.get('id') for lib in libraries})
    title = target.parent.name if kind == 'prompt-json' else target.name
    return dict(id=lib_id, type=kind, name=f'{label} · {title}', path=str(target),
                external=True, enabled=True, settings_override=True)

@_registry_mutation
def select_storage_libraries(reg_path, vault, previous, updated, defaults):
    """只切换改过的类型。不同目录使用不同 ID，历史资源的集合名不漂移。"""
    payload = _read_registry_payload(reg_path)
    libraries = payload['libraries']
    for spec in _STORAGE_LIBS:
        key, kind, _, label = spec
        if (previous.get(key) or '') == updated[key]:
            continue
        # 老版本仅动态注入的库也可能已有历史集合；先固定原 ID。
        for old, value in ((True, previous.get(key)), (False, updated[key] or defaults[key])):
            lib = _settings_library(libraries, vault, spec, value)
            if not lib:
                continue
            if lib.pop('settings_override', False):
                libraries.append(lib)
            if not old:
                if lib.get('enabled') is False:
                    raise CliError('bad_param', f'{label}已停用，请先在库管理中启用：{lib["id"]}')
                payload['defaults'][kind] = lib['id']
    save_registry(reg_path, libraries, defaults=payload['defaults'])

def _with_settings_libraries(libraries, vault, defaults):
    overrides = []
    for spec in _STORAGE_LIBS:
        key, kind, _, _ = spec
        lib = _settings_library(libraries, vault, spec, _io._ACTIVE_SETTINGS.get(key))
        if not lib:
            continue
        if lib.get('settings_override'):
            overrides.append(lib)
        # 兼容旧安装：种子库不能抢占已配置目录；用户另设的注册库仍优先。
        if defaults.get(kind) in (None, 'default-prompts', 'default-styles') and lib.get('enabled') is not False:
            defaults[kind] = lib['id']
    return overrides + libraries

REGISTRY_VERSION = 2

LIB_TYPES = ("prompt-json", "style-md")

_RESERVED_LIB_IDS = frozenset({"prompt", "style"})

_TYPE_NAMES = {"prompt-json": "提示词库", "style-md": "画风库"}

def _read_registry_payload(reg_path: Path) -> dict:
    """读注册表原始结构（不做路径解析、不注入设置库）。

    兼容三种历史形态：`{"libraries": [...]}` / 纯数组 / 空文件。
    """
    reg_path = Path(reg_path)
    payload = {"version": REGISTRY_VERSION, "libraries": [], "defaults": {}}
    if not reg_path.is_file():
        return payload
    text = _read_text(reg_path)
    if not text.strip():
        return payload
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise CliError("bad_json", f"注册表不是合法 JSON：{reg_path}") from exc
    if isinstance(data, dict):
        raw = data.get("libraries")
        defaults = data.get("defaults")
        try:
            payload["version"] = int(data.get("version") or REGISTRY_VERSION)
        except (TypeError, ValueError):
            payload["version"] = REGISTRY_VERSION
        if isinstance(defaults, dict):
            payload["defaults"] = {
                str(key): str(value)
                for key, value in defaults.items()
                if str(key) in LIB_TYPES and str(value or "").strip()
            }
    else:
        raw = data
    if not isinstance(raw, list):
        raise CliError("bad_json", f"注册表结构不对：{reg_path}")
    payload["libraries"] = [dict(item) for item in raw if isinstance(item, dict)]
    return payload

def _type_defaults(libraries: list[dict], wanted: dict | None = None) -> dict:
    """每种类型一个默认库：显式默认 > 第一个启用库。"""
    wanted = wanted or {}
    out: dict[str, str] = {}
    for lib_type in LIB_TYPES:
        enabled = [
            lib for lib in libraries or []
            if str(lib.get("type") or "") == lib_type and lib.get("enabled") is not False
            and str(lib.get("id") or "").strip()
        ]
        candidate = str(wanted.get(lib_type) or "").strip()
        hit = next((lib for lib in enabled if str(lib.get("id")) == candidate), None)
        out[lib_type] = str((hit or (enabled[0] if enabled else {})).get("id") or "")
    return out

def _attach_default_flags(libraries: list[dict], defaults: dict) -> list[dict]:
    for lib in libraries or []:
        if isinstance(lib, dict):
            lib["default"] = str(defaults.get(str(lib.get("type") or "")) or "") == str(lib.get("id") or "")
    return libraries

def load_registry(reg_path: Path, vault: Path) -> list[dict]:
    reg_path = Path(reg_path)
    vault = Path(vault)
    _bind_vault(vault)
    payload = _read_registry_payload(reg_path)
    libraries = []
    for item in payload["libraries"]:
        lib = dict(item)
        lib.setdefault("enabled", True)
        try:
            lib["path"] = str(_resolve_lib(lib, vault))
        except CliError as error:
            # 单条坏登记不拖死整个注册表：标 broken + 停用，设置页仍能看到并修
            lib["broken"] = str(error.message or error)
            lib["enabled"] = False
            lib["path"] = str(lib.get("path") or "")
        libraries.append(lib)
    libraries = _with_settings_libraries(libraries, vault, payload["defaults"])
    defaults = _type_defaults(libraries, payload["defaults"])
    return _attach_default_flags(libraries, defaults)

def load_registry_lenient(reg_path: Path, vault: Path | None) -> list[dict]:
    """无 vault 时也能列出「绝对路径 + external」的库；相对路径行跳过。"""
    payload = _read_registry_payload(reg_path)
    libraries = []
    for item in payload["libraries"]:
        lib = dict(item)
        lib.setdefault("enabled", True)
        raw = Path(str(lib.get("path") or ""))
        if not raw.is_absolute():
            if vault is None:
                continue
            raw = Path(vault) / raw
        try:
            lib["path"] = str(_real(raw))
        except (OSError, ValueError):
            continue
        libraries.append(lib)
    if vault is not None:
        libraries = _with_settings_libraries(libraries, vault, payload["defaults"])
    defaults = _type_defaults(libraries, payload["defaults"])
    return _attach_default_flags(libraries, defaults)

def _registry_defaults_from_flags(libraries: list[dict], fallback: dict | None = None) -> dict:
    out = dict(fallback or {})
    for lib in libraries or []:
        if not isinstance(lib, dict) or not lib.get("default"):
            continue
        lib_type = str(lib.get("type") or "")
        if lib_type in LIB_TYPES:
            out[lib_type] = str(lib.get("id") or "")
    return out

def save_registry(reg_path: Path, libraries: list[dict], defaults: dict | None = None) -> None:
    reg_path = Path(reg_path)
    vault = _io._ACTIVE_VAULT
    extra: dict = {}
    try:
        if reg_path.is_file():
            existing = json.loads(_read_text(reg_path))
            if isinstance(existing, dict):
                extra = {
                    key: value for key, value in existing.items()
                    if key not in ("version", "libraries", "defaults")
                }
    except (OSError, ValueError):
        extra = {}
    out = []
    for lib in libraries or []:
        if not isinstance(lib, dict) or lib.get("settings_override"):
            # 设置了 override 的库来自 settings 旧字段，不写进注册表（避免同名双份）
            continue
        item = dict(lib)
        item.pop("default", None)
        raw = str(item.get("path") or "")
        if raw and vault is not None and not item.get("external") and Path(raw).is_absolute():
            resolved = resolve_within(vault, raw)
            if resolved is not None:
                with contextlib.suppress(ValueError):
                    item["path"] = resolved.relative_to(vault).as_posix()
        out.append(item)
    if defaults is None:
        try:
            defaults = _read_registry_payload(reg_path).get("defaults") or {}
        except CliError:
            defaults = {}
        defaults = _registry_defaults_from_flags(out, defaults)
    else:
        defaults = dict(defaults)
    _atomic_write_text(reg_path, _json_text({
        **extra,
        "version": REGISTRY_VERSION,
        "libraries": out,
        "defaults": defaults,
    }))

def seed_registry(reg_path: Path, vault: Path) -> list[dict]:
    """种两库。vault 不存在时按 `intake init` 语义建出目录树；是文件则报错。"""
    reg_path = Path(reg_path)
    vault = Path(vault)
    if vault.exists() and not vault.is_dir():
        raise CliError("bad_param", f"vault 不是目录：{vault}")
    libraries: list[dict] = []
    vault.mkdir(parents=True, exist_ok=True)
    defaults: dict = {}
    if vault.is_dir():
        _bind_vault(vault)
        moss = vault / "libraries" / "moss-719"
        (moss / "backups").mkdir(parents=True, exist_ok=True)
        prompts = moss / "prompts719.json"
        if not prompts.is_file():
            _atomic_write_text(prompts, _json_text([]))
        styles = vault / "libraries" / "styles"
        (styles / "images").mkdir(parents=True, exist_ok=True)
        (styles / "backups").mkdir(parents=True, exist_ok=True)
        _seed_template(styles)
        libraries = [
            {
                "id": "moss-719",
                "name": "MOSS-719",
                "type": "prompt-json",
                "path": "libraries/moss-719/prompts719.json",
                "enabled": True,
            },
            {
                "id": "styles",
                "name": "画风档案",
                "type": "style-md",
                "path": "libraries/styles",
                "enabled": True,
            },
        ]
        defaults = {"prompt-json": "moss-719", "style-md": "styles"}
    save_registry(reg_path, libraries, defaults=defaults)
    return load_registry(reg_path, vault)

def seed_state_libraries(reg_path: Path, state: Path) -> list[dict]:
    """首启默认库：插件用户数据目录下的 `prompts` / `styles`（不依赖 vault）。

    开源分发的默认落点：`<state>/libraries/prompts/prompts.json` 与
    `<state>/libraries/styles/`。路径写**绝对路径**并标 `external:true`——
    state 通常不在 vault 内，相对路径会被按 vault 展开成错误位置。
    已有 registry 的机器不会走到这里（ensure_state 只在 registry 缺失时种库）。
    """
    reg_path = Path(reg_path)
    state = Path(state)
    libs_root = state / "libraries"
    prompts_dir = libs_root / "prompts"
    styles_dir = libs_root / "styles"
    prompts_dir.mkdir(parents=True, exist_ok=True)
    (styles_dir / "images").mkdir(parents=True, exist_ok=True)
    (styles_dir / "backups").mkdir(parents=True, exist_ok=True)
    _seed_template(styles_dir)
    prompts_file = prompts_dir / "prompts.json"
    if not prompts_file.is_file():
        _atomic_write_text(prompts_file, _json_text([]))
    libraries = [
        {
            "id": "default-prompts",
            "name": "Prompts",
            "type": "prompt-json",
            "path": str(prompts_file),
            "enabled": True,
            "external": True,
        },
        {
            "id": "default-styles",
            "name": "Styles",
            "type": "style-md",
            "path": str(styles_dir),
            "enabled": True,
            "external": True,
        },
    ]
    defaults = {"prompt-json": "default-prompts", "style-md": "default-styles"}
    save_registry(reg_path, libraries, defaults=defaults)
    return libraries

def _norm_lib_type(value) -> str:
    lib_type = str(value or "").strip().lower()
    if lib_type not in LIB_TYPES:
        raise CliError("bad_param", f"库类型只支持 {', '.join(LIB_TYPES)}，收到：{value}")
    return lib_type

def _new_lib_id(name: str, lib_type: str, existing: set[str]) -> str:
    ascii_slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")[:28]
    base = ascii_slug or ("prompt-lib" if lib_type == "prompt-json" else "style-lib")
    # `prompt` / `style` 是入库目标的保留别名；库 id 撞上会让该库永远无法按 id 选中
    if base in _RESERVED_LIB_IDS:
        base = f"{base}-lib"
    candidate = base
    index = 2
    while candidate in existing or candidate in _RESERVED_LIB_IDS:
        candidate = f"{base}-{index}"
        index += 1
    return candidate

def _prepare_library_path(lib_type: str, raw_path, vault: Path | None, *, create: bool) -> tuple[Path, bool]:
    """校验/创建库路径，返回 `(绝对路径, 是否 vault 外)`。"""
    text = str(raw_path or "").strip()
    if not text:
        raise CliError("bad_param", "库路径不能为空。")
    path = Path(os.path.expandvars(os.path.expanduser(text)))
    if not path.is_absolute():
        if vault is None:
            raise CliError("bad_param", "相对路径需要 vault 上下文；请填绝对路径。")
        path = Path(vault) / path
        external = False
    else:
        external = vault is None or resolve_within(Path(vault), path) is None
    path = _real(path)

    if lib_type == "prompt-json":
        if path.suffix.lower() == ".json":
            target = path
        elif path.is_dir():
            target = _prompt_file(path)  # 已有目录：优先复用 prompts.json / prompts719.json
        else:
            target = Path(path) / "prompts.json"
        if target.exists() and target.is_dir():
            raise CliError(
                "bad_param",
                f"提示词库路径是目录：{target}",
                hint="填库目录，或填具体的 .json 文件。",
            )
        if create:
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise CliError("bad_param", f"库目录建不出来：{exc}") from exc
            if not target.is_file():
                _atomic_write_text(target, _json_text([]))
        elif target.exists() and not target.is_file():
            raise CliError("bad_param", f"提示词库不是文件：{target}")
    else:
        target = path
        if target.exists() and not target.is_dir():
            raise CliError("bad_param", f"画风库不是目录：{target}")
        if create:
            try:
                (target / "images").mkdir(parents=True, exist_ok=True)
                (target / "backups").mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise CliError("bad_param", f"画风库目录建不出来：{exc}") from exc
            _seed_template(target)
    return target, external

def _same_lib_path(item: dict, target: Path, vault: Path | None = None,
                   lib_type: str | None = None) -> bool:
    try:
        raw = Path(str(item.get("path") or ""))
        if not raw.is_absolute() and vault is not None:
            raw = Path(vault) / raw
        return _same_library_path(lib_type or str(item.get("type") or ""), raw, target)
    except (OSError, ValueError):
        return False

def _lib_public(lib: dict) -> dict:
    """面板用库行：带路径、默认/外部/来源标记。"""
    item = dict(lib)
    item["enabled"] = item.get("enabled") is not False
    item["external"] = bool(item.get("external"))
    item["settings_override"] = bool(item.get("settings_override"))
    item["default"] = bool(item.get("default"))
    if item.get("broken"):
        item["broken"] = str(item.get("broken"))
    item["type_name"] = _TYPE_NAMES.get(str(item.get("type") or ""), str(item.get("type") or ""))
    return item

def library_view(lib: dict) -> dict:
    return _lib_public(lib)

def _reload_public(reg_path: Path, vault: Path | None) -> list[dict]:
    if vault is None:
        return []
    return [_lib_public(lib) for lib in load_registry(reg_path, vault)]

@_registry_mutation
def add_library(reg_path: Path, vault: Path | None, *, name, lib_type, path,
                enabled: bool = True, create: bool = True) -> dict:
    payload = _read_registry_payload(reg_path)
    name = str(name or "").strip()
    if not name:
        raise CliError("bad_param", "库名称不能为空。")
    if len(name) > 80:
        raise CliError("bad_param", "库名称最多 80 字。")
    lib_type = _norm_lib_type(lib_type)
    target, external = _prepare_library_path(lib_type, path, vault, create=create)
    libraries = payload["libraries"]
    for item in libraries:
        if str(item.get("type") or "") != lib_type:
            continue
        if _same_lib_path(item, target, vault, lib_type):
            raise CliError("bad_param", f"同一路径的{_TYPE_NAMES[lib_type]}已存在：{item.get('id')}")
    existing = {str(item.get("id") or "") for item in libraries}
    lib_id = _new_lib_id(name, lib_type, existing)
    lib = {
        "id": lib_id,
        "name": name,
        "type": lib_type,
        "path": str(target),
        "enabled": bool(enabled),
    }
    if external:
        lib["external"] = True
    libraries.append(lib)
    defaults = _type_defaults(
        [dict(x, enabled=x.get("enabled") is not False) for x in libraries],
        payload["defaults"],
    )
    save_registry(reg_path, libraries, defaults=defaults)
    found = next((x for x in _reload_public(reg_path, vault) if x.get("id") == lib_id), None)
    return found or _lib_public(lib)

@_registry_mutation
def update_library(reg_path: Path, vault: Path | None, *, lib_id, name=None, path=None,
                   enabled=None, create: bool = True) -> dict:
    payload = _read_registry_payload(reg_path)
    key = str(lib_id or "").strip()
    lib = next((x for x in payload["libraries"] if str(x.get("id") or "") == key), None)
    if lib is None:
        raise CliError("not_found", f"没有这个库：{lib_id}")
    lib_type = _norm_lib_type(lib.get("type"))
    if name is not None:
        text = str(name or "").strip()
        if not text:
            raise CliError("bad_param", "库名称不能为空。")
        if len(text) > 80:
            raise CliError("bad_param", "库名称最多 80 字。")
        lib["name"] = text
    if enabled is not None:
        lib["enabled"] = bool(enabled)
    if path is not None:
        target, external = _prepare_library_path(lib_type, path, vault, create=create)
        for item in payload["libraries"]:
            if item is lib or str(item.get("type") or "") != lib_type:
                continue
            if _same_lib_path(item, target, vault, lib_type):
                raise CliError("bad_param", f"同一路径的{_TYPE_NAMES[lib_type]}已存在：{item.get('id')}")
        lib["path"] = str(target)
        lib["external"] = bool(external)
    defaults = _type_defaults(payload["libraries"], payload["defaults"])
    save_registry(reg_path, payload["libraries"], defaults=defaults)
    found = next((x for x in _reload_public(reg_path, vault) if x.get("id") == key), None)
    return found or _lib_public(lib)

@_registry_mutation
def remove_library(reg_path: Path, vault: Path | None, *, lib_id) -> dict:
    payload = _read_registry_payload(reg_path)
    key = str(lib_id or "").strip()
    kept = []
    removed = None
    for item in payload["libraries"]:
        if str(item.get("id") or "") == key:
            removed = dict(item)
            continue
        kept.append(item)
    if removed is None:
        raise CliError("not_found", f"没有这个库：{lib_id}")
    defaults = _type_defaults(kept, payload["defaults"])
    save_registry(reg_path, kept, defaults=defaults)
    return {
        "removed": key,
        "name": removed.get("name") or key,
        "type": removed.get("type") or "",
        "path": removed.get("path") or "",
        "files_kept": True,
        "libraries": _reload_public(reg_path, vault),
        "defaults": defaults,
    }

@_registry_mutation
def set_default_library(reg_path: Path, vault: Path | None, *, lib_id) -> dict:
    payload = _read_registry_payload(reg_path)
    key = str(lib_id or "").strip()
    lib = next((x for x in payload["libraries"] if str(x.get("id") or "") == key), None)
    if lib is None:
        raise CliError("not_found", f"没有这个库：{lib_id}")
    if lib.get("enabled") is False:
        raise CliError("bad_param", "停用的库不能设为默认库。")
    lib_type = _norm_lib_type(lib.get("type"))
    defaults = dict(payload["defaults"])
    defaults[lib_type] = key
    save_registry(reg_path, payload["libraries"], defaults=defaults)
    return {
        "type": lib_type,
        "id": key,
        "libraries": _reload_public(reg_path, vault),
        "defaults": _type_defaults(payload["libraries"], defaults),
    }

def materialize_settings_libraries(reg_path: Path, vault: Path | None, settings: dict,
                                   settings_file: Path | None = None) -> int:
    """把旧 settings 里的单目录库迁成注册表库，并清空旧字段（只成功才清）。"""
    if vault is None or not isinstance(settings, dict):
        return 0
    mapping = (
        ("prompt_library_dir", "prompt-json", "prompt-default", "提示词库（原设置）"),
        ("style_library_dir", "style-md", "style-default", "画风库（原设置）"),
    )
    payload = _read_registry_payload(reg_path)
    libraries = payload["libraries"]
    defaults = dict(payload["defaults"])
    changed = 0
    for key, lib_type, lib_id, name in mapping:
        raw = str(settings.get(key) or "").strip()
        if not raw:
            continue
        try:
            target, external = _prepare_library_path(lib_type, raw, vault, create=True)
        except CliError:
            continue
        existing_ids = {str(item.get("id") or "") for item in libraries}
        pseudo_id = _first_free_lib_id(lib_id, existing_ids)
        match = _settings_library(libraries, vault, (key, lib_type, lib_id, name), raw)
        matched = None if match.get('settings_override') else match
        if defaults.get(lib_type) in ('default-prompts', 'default-styles'):
            defaults[lib_type] = match['id']
        if matched is not None:
            # 旧设置指向已有库：只清字段；若原默认指向 settings 覆盖库，改指这个真库
            current = str(defaults.get(lib_type) or "")
            if not current or current == pseudo_id:
                defaults[lib_type] = str(matched.get("id") or "")
            settings[key] = ""
            changed += 1
            continue
        real_id = pseudo_id
        lib = {
            "id": real_id,
            "name": name,
            "type": lib_type,
            "path": str(target),
            "enabled": True,
        }
        if external:
            lib["external"] = True
        libraries.append(lib)
        # 迁移前 effective 默认若就是这个 settings 覆盖库（无显式默认时首个库就是它），
        # 迁移后必须继续指向迁移库，不能让 `prompt`/`style` 静默改投种子库
        current = str(defaults.get(lib_type) or "")
        if not current or current == pseudo_id:
            defaults[lib_type] = real_id
        settings[key] = ""
        changed += 1
    if not changed:
        return 0
    defaults = _type_defaults(libraries, defaults)
    save_registry(reg_path, libraries, defaults=defaults)
    if settings_file is not None:
        try:
            _atomic_write_text(Path(settings_file), _json_text(settings))
        except OSError:
            pass
    return changed

def _seed_template(styles_dir: Path) -> None:
    dst = Path(styles_dir) / "_template.md"
    if dst.exists():
        return
    src = Path(__file__).resolve().parents[1] / "templates" / "_template.md"
    if not src.is_file():
        return
    _atomic_write_bytes(dst, src.read_bytes())
