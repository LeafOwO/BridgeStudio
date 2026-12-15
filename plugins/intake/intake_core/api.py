"""intake 业务层：路由与 CLI 共用的纯函数实现（**不 import 框架**）。

职责边界：

- 入参是普通 Python 值 / dict，出参是 dict 或 `(status, headers, bytes)` 三元组；
- 路径解析、业务错误统一走 `.errors`（框架模式下 `CliError` 就是框架类）；
- 框架相关的默认值（output 目录）由调用方在启动时用 `configure()` 注入，
  其余 state / vault 仍按 配置的 `CLI 参数 > env > 默认` 链解析；
- `plugin.py` 的 14 个 route 只是「解析 query/body → 调这里 → 原样返回」的薄包装；
  `standalone.py`（P6-c）走同一套函数，因此两边行为不会漂移。

`import` 是 Python 关键字，业务函数命名为 `import_images`；`HANDLERS` 用路由名
（`"import"`）索引，standalone 可以按路径后缀直接查表。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import socket
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote
from . import availability
from . import importer
from . import libraries as libs
from . import metadata, thumbs
from .errors import CliError, resolve_within
from . import resources

__all__ = [
    "configure",
    "HANDLERS",
    "state_dir",
    "settings_path",
    "registry_path",
    "load_settings",
    "settings_data",
    "update_settings",
    "settings_effective",
    "default_storage_paths",
    "vault_of",
    "vault_or_none",
    "allowed_roots",
    "resolve_allowed_path",
    "ensure_state",
    "scan_source",
    "import_from",
    "collect_styles",
    "libraries_data",
    "libraries",
    "scan",
    "import_images",
    "styles",
    "style_check",
    "dedupe",
    "prompts",
    "thumb",
    "pin",
    "viewer",
    "edit",
    "export",
    "gallery",
    "file",
]

VIEWER_PORT = 8777

VIEWER_URL = "http://127.0.0.1:8777/"

VIEWER_WAIT_SECONDS = 15.0

VIEWER_POLL_SECONDS = 0.2

VIEWER_CREATE_NO_WINDOW = 0x08000000  # subprocess.CREATE_NO_WINDOW，常量在非 NT 上也安全

UPLOAD_EXTS = frozenset({"png", "jpg", "jpeg", "webp"})

MAX_UPLOAD_BYTES = 11 * 1024 * 1024

MAX_READ_BYTES = 64 * 1024 * 1024

IMPORT_TARGETS = ("prompt", "style")

IMAGE_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
    "bmp": "image/bmp",
}

TEXT_TYPES = {
    "md": "text/markdown; charset=utf-8",
    "json": "application/json; charset=utf-8",
}

DEFAULT_SETTINGS = {
    "vault_root": "",
    "viewer_exe": "",
    "register_legacy": False,
    "asset_root": "", "asset_index": "", "preview_dir": "", "legacy_write": True,
    "original_image_dir": "",
    "prompt_library_dir": "",
    "style_library_dir": "",
    "cross_library_dedupe": True,
}

SETTINGS_PATH_KEYS = ("asset_root", "asset_index", "preview_dir", "vault_root", "viewer_exe", "original_image_dir",
                      "prompt_library_dir", "style_library_dir")

SETTINGS_CONFIG_ONLY = frozenset({"viewer_exe", "register_legacy"})

_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")

_REPLACE_DELAYS = (0.0, 0.05, 0.2, 0.5)  # 首次 + 3 次重试（50/200/500 ms）

_TITLE_LINE_RE = libs._TITLE_LINE_RE

_TRIGGER_LINE_RE = re.compile(r"^-\s*\*\*触发词\*\*\s*[：:]")

_PIN_LINE_RE = libs._PIN_LINE_RE

_NOTE_LINE_RE = libs._NOTE_LINE_RE

_BOM = b"\xef\xbb\xbf"

_STATE_DIR: Path | None = None

_VAULT_ROOT: Path | None = None

_OUTPUT_DIR: Path | None = None

_DEFAULT_TOKEN = ""

_STANDALONE = False

_BUILTIN_VIEWER = ""

def configure(state_dir=None, vault_root=None, output_dir=None, token=None,
              standalone: bool = False, builtin_viewer=None) -> None:
    """注入进程级默认值；`None` 表示「保持原值」，空串视为未配置。

    只接受进程启动时确定的路径——HTTP 请求参数**不得**传进这里（
    已认证会话不能改库路径）。standalone 的 `--registry` / `--settings` 按
    配置的优先级映射到 `INTAKE_REGISTRY` / `INTAKE_SETTINGS` env 后再调用
    本函数（`--state` / `--vault` 直接走这里）。
    """
    global _STATE_DIR, _VAULT_ROOT, _OUTPUT_DIR, _DEFAULT_TOKEN, _STANDALONE, _BUILTIN_VIEWER
    if state_dir is not None and str(state_dir).strip():
        _STATE_DIR = Path(state_dir)
    if vault_root is not None and str(vault_root).strip():
        _VAULT_ROOT = Path(vault_root)
    if output_dir is not None and str(output_dir).strip():
        _OUTPUT_DIR = Path(output_dir)
    if token is not None:
        _DEFAULT_TOKEN = str(token)
    if builtin_viewer is not None:
        _BUILTIN_VIEWER = str(builtin_viewer).strip()
    _STANDALONE = bool(standalone)

def standalone_mode() -> bool:
    return _STANDALONE

def _as_path(value) -> Path | None:
    text = str(value or "").strip()
    return Path(text) if text else None

def int_value(raw, default: int) -> int:
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default

def truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() not in ("", "0", "false", "no", "off", "否")

def _replace_with_retry(src: Path, dst: Path) -> None:
    last: Exception | None = None
    for delay in _REPLACE_DELAYS:
        if delay:
            time.sleep(delay)
        try:
            os.replace(str(src), str(dst))
            return
        except PermissionError as error:  # Windows 上文件被读时常见
            last = error
    if last is not None:
        raise last

def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        _replace_with_retry(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))

def _write_json(path: Path, data) -> None:
    _atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

def state_dir(explicit=None) -> Path:
    if explicit is not None:
        return Path(explicit)
    if _STATE_DIR is not None:
        return Path(_STATE_DIR)
    return Path(libs.state_root(None))

def settings_path(state: Path, explicit=None) -> Path:
    if explicit is not None and str(explicit).strip():
        return Path(explicit)
    env = os.environ.get("INTAKE_SETTINGS", "").strip()
    return Path(env) if env else Path(state) / "settings.json"

def registry_path(state: Path, explicit=None) -> Path:
    if explicit is not None and str(explicit).strip():
        return Path(explicit)
    env = os.environ.get("INTAKE_REGISTRY", "").strip()
    return Path(env) if env else Path(state) / "library-registry.json"

def load_settings(state: Path, explicit=None) -> tuple[dict, Path]:
    path = settings_path(state, explicit)
    if not path.is_file():
        return {}, path
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}, path
    return (data if isinstance(data, dict) else {}), path

def default_storage_paths(state: Path | None = None) -> dict:
    state = Path(os.path.realpath(str(state_dir(state))))
    from .resources import paths
    return {
        **{k: str(v) for k, v in paths(state, {}).items()},
        "prompt_library_dir": str(state / "libraries" / "prompts"),
        "style_library_dir": str(state / "libraries" / "styles"),
    }

def settings_effective(state: Path | None = None, settings: dict | None = None) -> dict:
    state = Path(os.path.realpath(str(state_dir(state))))
    raw = dict(DEFAULT_SETTINGS)
    raw.update(settings or {})
    defaults = default_storage_paths(state)
    out = {}
    for key in ("original_image_dir", "prompt_library_dir", "style_library_dir"):
        text = str(raw.get(key) or "").strip()
        if not text:
            out[key] = defaults[key]
            continue
        path = Path(os.path.expandvars(os.path.expanduser(text)))
        if not path.is_absolute():
            path = state / path
        out[key] = str(Path(os.path.realpath(str(path))))
    from .resources import paths
    out.update({k: str(v) for k, v in paths(state, raw).items()})
    return out

def _expand_setting_path(value, state: Path) -> Path:
    text = str(value or "").strip()
    if not text:
        raise CliError("bad_param", "路径不能为空")
    path = Path(os.path.expandvars(os.path.expanduser(text)))
    if not path.is_absolute():
        path = Path(state) / path
    return Path(os.path.realpath(str(path)))

def settings_data(state: Path | None = None) -> dict:
    state = Path(state_dir(state))
    raw, settings_file = load_settings(state)
    merged = dict(DEFAULT_SETTINGS)
    merged.update(raw or {})
    effective = settings_effective(state, merged)
    compatibility = {}
    vault = vault_or_none(None, merged)
    reg = registry_path(state)
    items = libs.load_registry(reg, vault) if vault else libs.load_registry_lenient(reg, None)
    for lib in items:
        if not lib.get('default') or lib.get('enabled') is False:
            continue
        kind = lib['type']
        key = 'prompt_library_dir' if kind == 'prompt-json' else 'style_library_dir'
        compatibility[kind] = {k: lib[k] for k in ('id', 'path')}
        path = Path(lib['path'])
        if kind == 'prompt-json' and not str(merged[key]).lower().endswith('.json'):
            path = path.parent
        effective[key] = str(path)
    return {
        "settings": merged,
        "effective": effective,
        "compatibility": compatibility,
        "defaults": default_storage_paths(state),
        "state": str(state),
        "settings_file": str(settings_file),
    }

def update_settings(patch: dict, state: Path | None = None) -> dict:
    if not isinstance(patch, dict):
        raise CliError("bad_param", "settings 必须是对象")
    state = Path(state_dir(state))
    raw, settings_file = load_settings(state)
    merged = dict(DEFAULT_SETTINGS)
    merged.update(raw or {})
    forbidden = sorted(set(patch) & SETTINGS_CONFIG_ONLY)
    if forbidden:
        raise CliError(
            "forbidden",
            f"{', '.join(forbidden)} 不能通过 HTTP 修改；请编辑 settings.json。",
        )
    unknown = sorted(set(patch) - set(DEFAULT_SETTINGS))
    if unknown:
        raise CliError("bad_param", f"未知设置项：{', '.join(unknown)}")
    for key in SETTINGS_PATH_KEYS:
        if key not in patch:
            continue
        value = str(patch.get(key) or "").strip()
        if not value:
            merged[key] = ""
            continue
        path = _expand_setting_path(value, state)
        if key in ("original_image_dir", "prompt_library_dir", "style_library_dir", "asset_root", "preview_dir"):
            if key == "prompt_library_dir" and path.suffix.lower() == '.json':
                if path.is_dir():
                    raise CliError('bad_param', '提示词 JSON 文件不能是目录。')
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise CliError('bad_param', f'提示词库目录创建失败：{exc}') from exc
            elif path.exists() and not path.is_dir():
                raise CliError("bad_param", f"{key} 不是目录：{path}")
            else:
                try:
                    path.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise CliError("bad_param", f"{key} 建目录失败：{exc}") from exc
        elif key == "vault_root" and not path.is_dir():
            raise CliError("bad_param", f"vault_root 不是目录：{path}")
        elif key == "viewer_exe" and not path.is_file():
            raise CliError("bad_param", f"viewer_exe 不存在：{path}")
        merged[key] = str(path)
    if "register_legacy" in patch:
        merged["register_legacy"] = bool(patch.get("register_legacy"))
    if "cross_library_dedupe" in patch:
        merged["cross_library_dedupe"] = bool(patch.get("cross_library_dedupe"))
    if 'legacy_write' in patch:
        merged['legacy_write'] = truthy(patch['legacy_write'])
    from .resources import check_move
    check_move(state, raw, merged)
    if any((raw.get(k) or '') != merged[k] for k in ('prompt_library_dir', 'style_library_dir')):
        vault = vault_or_none(None, merged)
        reg = registry_path(state)
        before = reg.read_bytes() if reg.is_file() else None
        libs.select_storage_libraries(reg, vault, raw, merged, default_storage_paths(state))
        try:
            _write_json(settings_file, merged)
        except OSError:
            if before is not None:
                _atomic_write_bytes(reg, before)
            raise
    else:
        _write_json(settings_file, merged)
    libs.bind_settings(merged)
    return settings_data(state)

def vault_of(explicit=None, settings: dict | None = None) -> Path:
    """目标 vault：CLI --vault > 注入的 --vault > INTAKE_VAULT > settings > 默认。"""
    if explicit is not None and str(explicit).strip():
        return Path(libs.vault_root(Path(explicit), settings or {}))
    if _VAULT_ROOT is not None:
        return Path(libs.vault_root(_VAULT_ROOT, settings or {}))
    if not os.environ.get("INTAKE_VAULT", "").strip() and not (settings or {}).get("vault_root"):
        return Path(libs.vault_root(state_dir(), settings or {}))
    return Path(libs.vault_root(None, settings or {}))

def vault_or_none(explicit=None, settings: dict | None = None) -> Path | None:
    """只读命令的目标 vault：同 `vault_of` 的优先级，但不存在时返回 None。"""
    try:
        return vault_of(explicit, settings)
    except CliError as error:
        if error.code != "vault_not_found":
            raise
        return None

def allowed_roots(state: Path, vault: Path | None = None) -> list[Path]:
    """允许读图的根：uploads → 目标 vault → 已登记库目录 → ComfyUI output。

    默认库落在 `<state>/libraries/` 时样图不在 vault 内；不把库目录加进来，
    画风/提示词样图会被 `path_denied`。坏注册表不挡住其余根。
    """
    state = Path(state)
    roots = [state / "uploads"]
    if vault is not None:
        roots.append(Path(vault))
    try:
        # 无 vault 时 libs.load_registry 会在解析相对库路径时抛 TypeError；
        # load_registry_lenient 支持「绝对路径 + external」且 vault=None。
        loader = libs.load_registry_lenient if vault is None else libs.load_registry
        for lib in loader(registry_path(state), vault):
            raw = Path(str(lib.get("path") or ""))
            lib_type = str(lib.get("type") or "")
            if lib_type == "style-md" and raw.is_dir():
                roots.append(raw)
            elif lib_type == "prompt-json":
                roots.append(raw.parent)
    except Exception:  # noqa: BLE001 - 注册表坏了只少库根，不影响读图主路径
        pass
    if _OUTPUT_DIR is not None:
        roots.append(Path(_OUTPUT_DIR))
    seen: set[str] = set()
    unique: list[Path] = []
    for root in roots:
        key = str(root).lower()
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique

def resolve_allowed_path(raw: str, state: Path, vault: Path | None = None) -> Path:
    """vault / output / uploads 内的路径（相对按各自根展开）。

    F1：命中某个 root 但文件不存在时**继续**试下一个 root（根顺序是 uploads →
    vault → output，相对路径必须先跳过 uploads 才轮到 vault）；全部 root 都没有
    这个文件才抛 `image_missing`，一次都没落在 root 内才是 `path_denied`。
    """
    if raw.startswith(_STYLE_IMAGE):
        # A retired external library must never fall through to a same-named upload.
        scope, _, name = raw[len(_STYLE_IMAGE):].partition('/')
        if (re.fullmatch(r'[0-9a-f]{24}', scope) and name and Path(name).name == name
                and not any(c in name for c in '/\\:') and Path(name).suffix.lower()[1:] in IMAGE_TYPES):
            for folder in _external_style_dirs(vault, state):
                if resources.index_scope(folder) != scope:
                    continue
                candidate = resolve_within(folder, name)
                if candidate and candidate == folder / name and candidate.is_file():
                    return candidate
        raise CliError('image_missing', '外置库或图片已更换，请刷新图库。')
    first: Path | None = None
    for root in allowed_roots(state, vault):
        candidate = resolve_within(root, raw)
        if candidate is None:
            continue
        if first is None:
            first = candidate
        if candidate.is_file():
            return candidate
    if first is not None:
        raise CliError(
            "image_missing",
            f"图片不存在：{first}",
            hint="确认图片还在 vault / output / uploads 里。",
        )
    raise CliError(
        "path_denied",
        f"路径不在 vault / output / uploads 内：{raw}",
        hint="把图片放进 vault、ComfyUI 输出目录或先走上传。",
    )

def ensure_state() -> Path:
    """建 `<state>/{thumbs,uploads}`、空 imports.jsonl、默认 settings、registry。

    首启默认库落在**插件用户数据目录**：`<state>/libraries/prompts/prompts.json`
    与 `<state>/libraries/styles/`（id `default-prompts` / `default-styles`）。
    不依赖相邻目录；已有 registry 的
    机器保持原样（只在 registry 缺失时种库）。vault 仍可作为外部库根使用。
    """
    state = state_dir()
    Path(state).mkdir(parents=True, exist_ok=True)
    (Path(state) / "thumbs").mkdir(parents=True, exist_ok=True)
    (Path(state) / "uploads").mkdir(parents=True, exist_ok=True)
    for key, rel in (
        ("original_image_dir", ("originals",)),
        ("prompt_library_dir", ("libraries", "prompts")),
        ("style_library_dir", ("libraries", "styles")),
    ):
        (Path(state) / Path(*rel)).mkdir(parents=True, exist_ok=True)

    imports = Path(state) / "imports.jsonl"
    if not imports.exists():
        _atomic_write_bytes(imports, b"")

    settings_file = settings_path(state)
    if not settings_file.is_file():
        _write_json(settings_file, dict(DEFAULT_SETTINGS))
    settings, _settings_file = load_settings(state)

    registry = registry_path(state)
    if not registry.is_file():
        libs.seed_state_libraries(registry, state)
    return Path(state)

_STYLE_IMAGE = '@style-image/'

from .api_export import (
    _attachment_header,
    _first_existing,
    _read_limited,
    export,
)

from .api_ingest import (
    _VIEWER_LOCK,
    _VIEWER_PROC,
    _port_open,
    _scan_meta,
    _spawn_viewer,
    _upload_ext,
    _viewer_exe,
    collect_styles,
    decode_b64,
    import_from,
    import_images,
    parse_targets,
    scan,
    scan_source,
    store_upload,
    viewer,
    viewer_open,
    viewer_status,
)

from .api_catalog import (
    _apply_note,
    _apply_title,
    _external_style_dirs,
    _fence_flags,
    _file_url,
    _gallery_dirs,
    _header_end,
    _libraries_defaults,
    _library_items,
    _one_line,
    _prompt_image_url,
    _query_value,
    _replace_or_insert_header,
    _style_name,
    _target_style_md,
    dedupe,
    edit,
    file,
    find_style_md,
    gallery,
    libraries,
    libraries_data,
    library_action,
    library_options,
    make_thumb_payload,
    pick_prompt_lib,
    pin,
    prompt_key,
    prompts,
    read_prompt_entries,
    style_check,
    styles,
    thumb,
)

from . import resources

HANDLERS = {
    'settings': settings_data,
    'assets': resources.get,
    'assets/preview': resources.preview,
    'assets/original': resources.original,
    'assets/facets': resources.open_index,
    'assets/lookup': resources.lookup,
    "libraries": libraries,
    "scan": scan,
    "import": import_images,
    "styles": styles,
    "style-check": style_check,
    "dedupe": dedupe,
    "prompts": prompts,
    "thumb": thumb,
    "pin": pin,
    "viewer": viewer,
    "edit": edit,
    "export": export,
    "gallery": gallery,
    "file": file,
}


# 门面属性赋值（含测试 patch.object）同步到实际持有该符号的子模块，
# 让对 api.<name> 的替换对内部调用同样生效。
from . import api_catalog as _api_catalog_module, api_export as _api_export_module, api_ingest as _api_ingest_module
import sys as _sys
import types as _types


class _ApiModule(_types.ModuleType):
    def __setattr__(self, name, value):
        super().__setattr__(name, value)
        for _mod in (_api_ingest_module, _api_catalog_module, _api_export_module):
            if name in _mod.__dict__:
                setattr(_mod, name, value)


_sys.modules[__name__].__class__ = _ApiModule
