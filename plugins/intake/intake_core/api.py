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

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #

VIEWER_PORT = 8777
VIEWER_URL = "http://127.0.0.1:8777/"
VIEWER_WAIT_SECONDS = 15.0
VIEWER_POLL_SECONDS = 0.2
VIEWER_CREATE_NO_WINDOW = 0x08000000  # subprocess.CREATE_NO_WINDOW，常量在非 NT 上也安全

UPLOAD_EXTS = frozenset({"png", "jpg", "jpeg", "webp"})
MAX_UPLOAD_BYTES = 11 * 1024 * 1024
MAX_READ_BYTES = 64 * 1024 * 1024
_VIEWER_LOCK = threading.Lock()
_VIEWER_PROC = None
IMPORT_TARGETS = ("prompt", "style")

# 可直出 / 可下载的图片类型（gallery/file/export 共用）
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
# 会触达子进程 / 旧总览脚本的设置：只能改 settings.json 配置文件，HTTP 写入白名单不含它们。
SETTINGS_CONFIG_ONLY = frozenset({"viewer_exe", "register_legacy"})

_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
_REPLACE_DELAYS = (0.0, 0.05, 0.2, 0.5)  # 首次 + 3 次重试（50/200/500 ms）

# md 单行编辑
# 结构行判定与 libraries.pin / read_md 共用同一份实现，避免两边判定漂移。
_TITLE_LINE_RE = libs._TITLE_LINE_RE
_TRIGGER_LINE_RE = re.compile(r"^-\s*\*\*触发词\*\*\s*[：:]")
_PIN_LINE_RE = libs._PIN_LINE_RE
_NOTE_LINE_RE = libs._NOTE_LINE_RE
_BOM = b"\xef\xbb\xbf"

# --------------------------------------------------------------------------- #
# 进程级注入（plugin.setup / standalone 启动时各调一次）
# --------------------------------------------------------------------------- #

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


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #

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


# --------------------------------------------------------------------------- #
# 路径解析：CLI 参数 > 注入值 > env > 默认
# --------------------------------------------------------------------------- #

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


# --------------------------------------------------------------------------- #
# 首启（setup 内）：state 四件套 + settings + registry
# --------------------------------------------------------------------------- #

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


# --------------------------------------------------------------------------- #
# 目标解析 / 上传
# --------------------------------------------------------------------------- #

def parse_targets(raw, lib_ids=None) -> list[str]:
    """`prompt` / `style` / 注册表里的库 id（F3：未来新库按 id 直接导入）。"""
    if isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        items = str(raw or "").replace("，", ",").split(",")
    wanted: list[str] = []
    for item in items:
        name = str(item or "").strip().lower()
        if name and name not in wanted:
            wanted.append(name)
    allowed = set(IMPORT_TARGETS)
    allowed.update(str(item or "").strip().lower() for item in (lib_ids or []) if str(item or "").strip())
    invalid = [name for name in wanted if name not in allowed]
    if invalid:
        raise CliError(
            "bad_param",
            f"未知入库目标：{', '.join(invalid)}",
            hint="只支持 prompt / style，或注册表里的库 id（如 moss-719）。",
        )
    return wanted


def decode_b64(value) -> bytes:
    if not isinstance(value, str) or not value.strip():
        raise CliError("bad_param", "data_b64 为空。", hint="给 name + data_b64，或改用 path。")
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError, TypeError) as error:
        raise CliError("bad_param", f"data_b64 不是合法 base64：{error}", hint="base64 里不要带换行或空格。") from error
    if not raw:
        raise CliError("bad_param", "data_b64 解码结果为空。", hint="重新读取文件再编码。")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise CliError("bad_param", "图片超过 11 MiB：请复制到图库目录后用路径方式。", hint="大图先放进 vault，再用 path 导入。")
    return raw


def _upload_ext(raw: bytes) -> str:
    kind = metadata.sniff_ext(raw)
    if kind not in UPLOAD_EXTS:
        raise CliError("bad_param", "图片格式不支持：只收 png / jpg / webp。", hint="按魔数判断：PNG / JPEG / WebP。")
    return kind


def store_upload(state: Path, raw: bytes) -> tuple[Path, str]:
    ext = _upload_ext(raw)
    digest = hashlib.sha1(raw).hexdigest()
    uploads = Path(state) / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    dest = uploads / f"{digest}.{ext}"
    if not dest.is_file() or dest.stat().st_size != len(raw):
        _atomic_write_bytes(dest, raw)
    return dest, dest.name


# --------------------------------------------------------------------------- #
# 查看器（顺序固定：已监听 → exe 存在则 spawn → viewer_not_found）
# --------------------------------------------------------------------------- #

def _port_open(port: int = VIEWER_PORT, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _viewer_exe(exe) -> Path | None:
    path = _as_path(exe)
    if path is not None and path.is_file():
        return path
    return None


def viewer_status(exe, builtin_viewer=None) -> dict:
    if _port_open():
        return {"running": True, "url": VIEWER_URL}
    path = _viewer_exe(exe)
    if path is None:
        builtin = str(builtin_viewer or _BUILTIN_VIEWER or "").strip()
        if builtin:
            return {"running": True, "url": builtin, "builtin": True}
        return {"running": False, "error": "viewer_not_found"}
    return {"running": False, "url": VIEWER_URL}


def _spawn_viewer(exe: Path) -> dict:
    global _VIEWER_PROC
    creationflags = VIEWER_CREATE_NO_WINDOW if os.name == "nt" else 0
    with _VIEWER_LOCK:
        if _port_open():
            return {"running": True, "url": VIEWER_URL}
        if _VIEWER_PROC is not None and _VIEWER_PROC.poll() is None:
            return {
                "running": False,
                "error": "viewer_starting",
                "spawned_pid": int(_VIEWER_PROC.pid),
                "message": "查看器正在启动，请稍候。",
            }
        try:
            proc = subprocess.Popen(
                [str(exe)],
                cwd=str(Path(exe).parent),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except OSError as error:
            return {"running": False, "error": "viewer_failed", "message": str(error)}
        _VIEWER_PROC = proc
    deadline = time.time() + VIEWER_WAIT_SECONDS
    while time.time() < deadline:
        if _port_open():
            return {"running": True, "url": VIEWER_URL, "spawned_pid": int(proc.pid)}
        if proc.poll() is not None and not _port_open():
            break
        time.sleep(VIEWER_POLL_SECONDS)
    with _VIEWER_LOCK:
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if _VIEWER_PROC is proc:
            _VIEWER_PROC = None
    return {
        "running": False,
        "error": "viewer_failed",
        "spawned_pid": int(proc.pid),
        "message": f"{int(VIEWER_WAIT_SECONDS)} 秒内没有监听 {VIEWER_PORT}",
    }


def viewer_open(exe, builtin_viewer=None) -> dict:
    if _port_open():
        return {"running": True, "url": VIEWER_URL}
    path = _viewer_exe(exe)
    if path is None:
        builtin = str(builtin_viewer or _BUILTIN_VIEWER or "").strip()
        if builtin:
            return {"running": True, "url": builtin, "builtin": True}
        return {"running": False, "error": "viewer_not_found"}
    return _spawn_viewer(path)


# --------------------------------------------------------------------------- #
# 元数据 / 导入 / 画风 / 提示词
# --------------------------------------------------------------------------- #

def _scan_meta(meta):
    sampler = meta.get("sampler") or {}
    if isinstance(sampler.get("seed"), int):
        # JSON 数字在浏览器中仅保留 53 位有效整数，保留原类型并另带文本。
        meta["sampler"] = dict(sampler, seed_text=str(sampler["seed"]))
    meta["thumb_url"] = ""
    return meta


def scan_source(src: Path, state: Path, token: str = "", upload: str = "") -> dict:
    meta = _scan_meta(metadata.parse_image(src))
    made = thumbs.make_thumb(src, Path(state))
    meta["thumb_url"] = thumbs.thumb_url(made.get("sha1", ""), token) if made.get("ok") else ""
    if upload:
        meta["upload"] = upload
    return meta


def scan(body: dict, token: str = "") -> dict:
    """HTTP /scan：`{path}` 或 `{name,data_b64}`；data_b64 优先。"""
    body = body if isinstance(body, dict) else {}
    state = state_dir()
    settings, _settings_file = load_settings(state)
    keyword = token or _DEFAULT_TOKEN

    upload_name = ""
    data_b64 = body.get("data_b64")
    raw_path = str(body.get("path") or "").strip()
    if data_b64 not in (None, ""):
        raw = decode_b64(data_b64)
        if body.get('temporary') is True:
            _upload_ext(raw)
            meta = _scan_meta(metadata.parse_bytes(raw))
            meta['content_id'] = hashlib.sha256(raw).hexdigest()
            return meta
        src, upload_name = store_upload(state, raw)
    elif raw_path:
        src = resolve_allowed_path(raw_path, state, vault_or_none(None, settings))
    else:
        raise CliError("bad_param", "缺少 path / data_b64。", hint="路径方式给 path，拖拽上传给 name + data_b64。")
    return scan_source(src, state, token=keyword, upload=upload_name)


def import_from(src: Path, targets: list[str], *, state: Path, vault: Path, registry: Path,
                settings: dict, slug: str = "", register_legacy: bool = False,
                cross_libs: list[dict] | None = None, allow_cross: bool = False, tags=None) -> dict:
    opts = {
        "vault": str(vault),
        "registry": str(registry),
        "state": str(state),
        "settings": settings,
        "slug": str(slug or ""),
        "register_legacy": bool(register_legacy),
        "cross_libs": list(cross_libs or []),
        "allow_cross": bool(allow_cross), "tags": tags or [],
    }
    return importer.import_image(Path(src), list(targets or []), opts)


def import_images(body: dict) -> dict:
    """HTTP /import：`{path?, upload?, targets:[], slug?, register_legacy?}`。"""
    body = body if isinstance(body, dict) else {}
    state = state_dir()
    settings, _settings_file = load_settings(state)
    vault = vault_of(None, settings)
    registry = registry_path(state)
    libraries_list = libs.load_registry(registry, vault)
    targets = parse_targets(body.get("targets"), [lib.get("id") for lib in libraries_list])
    if not targets:
        raise CliError(
            "bad_param",
            "targets 至少要给一个：prompt / style / 库 id。",
            hint="示例：[\"prompt\",\"style\"] 或 [\"moss-719\"]。",
        )

    # HTTP 导入只认本机设置，不能由请求体临时打开 legacy 脚本执行。
    register_legacy = truthy(settings.get("register_legacy"))
    allow_duplicate = truthy(body.get("allow_duplicate"))
    allow_cross = allow_duplicate or not truthy(settings.get("cross_library_dedupe", True))
    def save(src):
        return import_from(
            src, targets, state=state, vault=vault, registry=registry,
            settings=settings, slug=str(body.get("slug") or ""), register_legacy=register_legacy,
            cross_libs=libraries_list, allow_cross=allow_cross, tags=body.get("tags"),
        )

    if body.get('data_b64') is not None:
        raw = decode_b64(body['data_b64'])
        ext = _upload_ext(raw)
        # 请求各用独立目录，避免同图并发导入时互相清理。
        with tempfile.TemporaryDirectory(dir=state, prefix='ingest-') as folder:
            src = Path(folder) / (hashlib.sha256(raw).hexdigest() + '.' + ext)
            src.write_bytes(raw)
            return save(src)
    upload = str(body.get("upload") or "").strip()
    raw_path = str(body.get("path") or "").strip()
    if upload:
        return save(importer.resolve_source(None, upload, state))
    if raw_path:
        return save(resolve_allowed_path(raw_path, state, vault))
    raise CliError("bad_param", "缺少 path / upload / data_b64。")


def collect_styles(vault: Path, state: Path, token: str = "", registry=None,
                   *, with_thumbs: bool = True) -> list[dict]:
    state = Path(state)
    libraries_list = libs.load_registry(registry_path(state, registry), Path(vault))
    return libs.list_styles(Path(vault), libraries_list,
                            state=state if with_thumbs else None, token=token)


def _libraries_defaults(items: list[dict]) -> dict:
    return {
        str(lib.get("type") or ""): str(lib.get("id") or "")
        for lib in items or []
        if lib.get("default") and str(lib.get("type") or "")
    }


def _library_items(state, *, vault=None, registry=None, settings=None, brief: bool):
    """解析当前注册表和展示字段，不查询导入记录。"""
    if settings is None:
        settings, _settings_file = load_settings(state)
    hint = ""
    try:
        vault = vault_of(vault, settings)
    except CliError as error:
        if error.code != "vault_not_found":
            raise
        vault = None
        hint = "vault_not_found"
    reg_path = registry_path(state, registry)
    items = (libs.load_registry(reg_path, vault) if vault is not None
             else libs.load_registry_lenient(reg_path, None))
    if brief:
        items = [
            {
                "id": str(lib.get("id") or ""),
                "name": str(lib.get("name") or ""),
                "type": str(lib.get("type") or ""),
                "enabled": lib.get("enabled") is not False,
                "default": bool(lib.get("default")),
            }
            for lib in items
            if isinstance(lib, dict)
        ]
    else:
        items = [libs.library_view(lib) for lib in items if isinstance(lib, dict)]
    return items, hint


def library_options(*, state=None, settings=None) -> list[dict]:
    """统一索引只需库选项，不依赖最近一次导入或旧库文件。"""
    items, _ = _library_items(state_dir(state), settings=settings, brief=True)
    return items


def libraries_data(*, state=None, vault=None, registry=None, settings: dict | None = None,
                   brief: bool = False) -> dict:
    """`{libraries:[...], defaults:{type:id}, last_targets:[...]}`；vault 缺失时仍列绝对路径库 + hint。

    `brief=True` 给节点/查看器：不含绝对路径；`brief=False` 给设置页：带 path 与标记。
    `last_targets` 是最近一次真正写成功的入库目标（节点默认勾选「上一次入的库」）。
    """
    state = state_dir(state)
    items, hint = _library_items(state, vault=vault, registry=registry, settings=settings, brief=brief)
    valid_ids = {
        str(lib.get("id") or "")
        for lib in items
        if isinstance(lib, dict) and lib.get("enabled") is not False and str(lib.get("id") or "")
    }
    last_targets, last_import_at = importer.last_import_targets(state, valid_ids)
    out = {
        "libraries": items,
        "defaults": _libraries_defaults(items),
        "last_targets": last_targets,
        "last_import_at": last_import_at,
    }
    if hint:
        out["hint"] = hint
    return out


def _query_value(query, key: str, default: str = "") -> str:
    values = (query or {}).get(key) if isinstance(query, dict) else None
    if isinstance(values, (list, tuple)):
        return str(values[0]) if values else default
    return str(values) if values is not None else default


def libraries(query=None, body=None) -> dict:
    """`GET /libraries` 列表；`POST /libraries {action:...}` 库管理。

    standalone 与框架共用这一条路由（HANDLERS 名字不变），action 分发到
    add / update / remove / set_default 四个写操作。
    """
    body = body if isinstance(body, dict) else {}
    action = str(body.get("action") or "").strip().lower()
    if action:
        return library_action(action, body)
    full = truthy(_query_value(query, "full"))
    return libraries_data(brief=not full)


def library_action(action: str, body: dict) -> dict:
    """库管理写操作：`add / update / remove / set_default`。

    只改注册表，不删除磁盘上的库文件。旧 settings 里的单目录库会在首次
    修改/删除前落成正式注册库（并清空旧字段），避免「设置注入库改不动」。
    """
    state = state_dir()
    raw_settings, settings_file = load_settings(state)
    try:
        vault = vault_of(None, raw_settings)
    except CliError as error:
        if error.code != "vault_not_found":
            raise
        vault = None
    reg_path = registry_path(state)
    if action in ("update", "remove", "set_default"):
        moved = libs.materialize_settings_libraries(
            reg_path, vault, raw_settings, settings_file)
        if moved:
            raw_settings, _settings_file = load_settings(state)
    if action == "add":
        lib = libs.add_library(
            reg_path, vault,
            name=body.get("name"),
            lib_type=body.get("type") or body.get("library_type"),
            path=body.get("path"),
            enabled=body.get("enabled") is not False,
            create=truthy(body.get("create", True)),
        )
    elif action == "update":
        lib = libs.update_library(
            reg_path, vault,
            lib_id=body.get("id") or body.get("library_id"),
            name=body.get("name") if "name" in body else None,
            path=body.get("path") if "path" in body else None,
            enabled=(body.get("enabled") is not False) if "enabled" in body else None,
            create=truthy(body.get("create", True)),
        )
    elif action == "remove":
        lib = libs.remove_library(
            reg_path, vault, lib_id=body.get("id") or body.get("library_id"))
    elif action == "set_default":
        lib = libs.set_default_library(
            reg_path, vault, lib_id=body.get("id") or body.get("library_id"))
    else:
        raise CliError(
            "bad_param",
            f"未知库操作：{action}",
            hint="只支持 add / update / remove / set_default。",
        )
    data = libraries_data(state=state, vault=vault, settings=raw_settings, brief=False)
    return {"ok": True, "action": action, "library": lib, **data}


def styles(q="", limit=100, token="", *, cap=500, state=None, vault=None, registry=None,
           settings: dict | None = None, with_thumbs: bool = True) -> dict:
    """`{items}`；vault 缺失返回空列表 + hint（CLI 与 HTTP 同形）。"""
    state = state_dir(state)
    if settings is None:
        settings, _settings_file = load_settings(state)
    try:
        vault = vault_of(vault, settings)
    except CliError as error:
        if error.code != "vault_not_found":
            raise
        return {"items": [], "hint": "vault_not_found"}

    items = collect_styles(vault, state, token=token or _DEFAULT_TOKEN, registry=registry,
                           with_thumbs=with_thumbs)
    keyword = str(q or "").strip().casefold()
    if keyword:
        items = [
            item for item in items
            if keyword in " ".join(
                str(item.get(key) or "") for key in ("file", "title", "model", "positive")
            ).casefold()
        ]
    count = max(1, int_value(limit, 100))
    if cap is not None:
        count = min(int(cap), count)
    return {"items": items[:count]}


def style_check(file="", path="", *, state=None, vault=None, registry=None, settings=None,
                local_loras=None, local_models=None) -> dict:
    """单条画风的本地资源检查。

    `local_loras` / `local_models` 为 `None` 时退回 md 的 `local` 标记；
    `available` 清单由框架层（plugin.py）或独立版（无清单）注入。
    `path`（vault 相对路径）优先于 `file`，避免两个库同名 md 选错档案。
    """
    wanted = str(file or "").strip()
    wanted_path = str(path or "").strip()
    if not wanted and not wanted_path:
        raise CliError("bad_param", "缺少画风文件名。", hint="传 ?file=<md 文件名> 或 ?path=<相对路径>")
    state_p = state_dir(state)
    if settings is None:
        settings, _settings_file = load_settings(state_p)
    try:
        vault_p = vault_of(vault, settings)
    except CliError as error:
        if error.code != "vault_not_found":
            raise
        raise CliError("not_found", f"没有这个画风档案：{wanted_path or wanted}") from None
    libraries_list = libs.load_registry(registry_path(state_p, registry), vault_p)
    lib, md_path = None, None
    if wanted_path:
        candidate = resolve_within(Path(vault_p), wanted_path)
        if candidate is not None and candidate.is_file() and candidate.suffix.lower() == '.md':
            for entry in libraries_list:
                if not isinstance(entry, dict) or str(entry.get('type') or '') != 'style-md' or entry.get('enabled') is False:
                    continue
                try:
                    lib_dir = libs._resolve_lib(entry, Path(vault_p))
                except CliError:
                    continue
                if candidate.parent.resolve() == Path(lib_dir).resolve():
                    lib, md_path = entry, candidate
                    break
        if md_path is None:
            raise CliError("not_found", f"没有这个画风档案：{wanted_path}")
    else:
        found = find_style_md(libraries_list, wanted)
        if found is not None:
            for entry in libraries_list:
                if not isinstance(entry, dict) or str(entry.get('type') or '') != 'style-md' or entry.get('enabled') is False:
                    continue
                try:
                    lib_dir = libs._resolve_lib(entry, Path(vault_p))
                except CliError:
                    continue
                if found.parent.resolve() == Path(lib_dir).resolve():
                    lib, md_path = entry, found
                    break
        if md_path is None:
            # 兼容旧行为：wanted 也可能是 vault 相对路径
            candidate = resolve_within(Path(vault_p), wanted)
            if candidate is not None and candidate.is_file() and candidate.suffix.lower() == '.md':
                for entry in libraries_list:
                    if not isinstance(entry, dict) or str(entry.get('type') or '') != 'style-md' or entry.get('enabled') is False:
                        continue
                    try:
                        lib_dir = libs._resolve_lib(entry, Path(vault_p))
                    except CliError:
                        continue
                    if candidate.parent.resolve() == Path(lib_dir).resolve():
                        lib, md_path = entry, candidate
                        break
        if md_path is None:
            raise CliError("not_found", f"没有这个画风档案：{wanted}")
    item = libs.style_item_for_path(Path(vault_p), lib, md_path, state=None, with_thumbs=False)
    if item is None:
        raise CliError("not_found", f"没有这个画风档案：{wanted_path or wanted}")
    return availability.check_style(item, local_loras=local_loras, local_models=local_models)


def dedupe(*, state=None, vault=None, registry=None, settings: dict | None = None) -> dict:
    """画风去重：按 `libraries.style_signature` 分组，只返回 count >= 2 的组。

    签名只认 LoRA 名字集合（忽略权重 / 顺序 / 启用状态；「未启用」条目也计入），
    无 LoRA 的档案计入 `skipped`，不参与分组。组内按 mtime 升序；组按 count 降序、
    同 count 按首条 mtime 降序。
    """
    state = state_dir(state)
    if settings is None:
        settings, _settings_file = load_settings(state)
    try:
        vault = vault_of(vault, settings)
    except CliError as error:
        if error.code != "vault_not_found":
            raise
        return {
            "groups": [], "total": 0, "dup_groups": 0, "dup_items": 0,
            "skipped": 0, "hint": "vault_not_found",
        }

    items = collect_styles(vault, state, token=_DEFAULT_TOKEN, registry=registry)
    buckets: dict[str, list[dict]] = {}
    skipped = 0
    for item in items:
        signature = libs.style_signature(item)
        if not signature:
            skipped += 1
            continue
        buckets.setdefault(signature, []).append(item)

    groups = []
    for signature, members in buckets.items():
        if len(members) < 2:
            continue
        members.sort(key=lambda it: (float(it.get("mtime") or 0.0), str(it.get("file") or "")))
        rows = []
        for item in members:
            item_groups = item.get("groups") or []
            loras_text = "\n".join(
                str(group.get("loras_text") or "").strip()
                for group in item_groups if str(group.get("loras_text") or "").strip()
            )
            loras_rows = "\n".join(
                str(group.get("loras_rows") or "").strip()
                for group in item_groups if str(group.get("loras_rows") or "").strip()
            )
            rows.append({
                "file": str(item.get("file") or ""),
                "title": str(item.get("title") or ""),
                "model": str(item.get("model") or ""),
                "library_id": str(item.get("library_id") or ""),
                "library_name": str(item.get("library_name") or ""),
                "pinned": bool(item.get("pinned")),
                "mtime": float(item.get("mtime") or 0.0),
                "loras_text": loras_text,
                "loras_rows": loras_rows,
                "positive": str(item.get("positive") or ""),
                "negative": str(item.get("negative") or ""),
                "thumb_url": str(item.get("thumb_url") or ""),
            })
        libraries = sorted({row["library_id"] for row in rows if row["library_id"]})
        groups.append({
            "signature": signature,
            "count": len(rows),
            "libraries": libraries,
            "cross_library": len(libraries) > 1,
            "items": rows,
        })

    groups.sort(key=lambda g: (-g["count"], -g["items"][0]["mtime"], g["signature"]))
    return {
        "groups": groups,
        "total": len(items),
        "dup_groups": len(groups),
        "dup_items": sum(group["count"] for group in groups),
        "skipped": skipped,
    }


def pick_prompt_lib(libraries_list: list[dict], wanted: str = "") -> dict | None:
    wanted = str(wanted or "").strip()
    if not wanted:
        wanted = _libraries_defaults(libraries_list).get('prompt-json', '')
    for lib in libraries_list or []:
        if not isinstance(lib, dict):
            continue
        if str(lib.get("type") or "") != "prompt-json":
            continue
        if lib.get("enabled") is False:
            continue
        if wanted and str(lib.get("id") or "") != wanted:
            continue
        return lib
    return None


def _prompt_image_url(lib: dict, image_rel: str) -> str:
    """把 prompt-json 条目的 `image`（相对库目录）变成可访问 URL；越界/缺失返回空。"""
    image_rel = str(image_rel or "").strip()
    if not image_rel:
        return ""
    lib_path = Path(str(lib.get("path") or ""))
    lib_dir = lib_path.parent
    try:
        image_path = (lib_dir / image_rel).resolve()
        if not image_path.is_relative_to(lib_dir.resolve()) or not image_path.is_file():
            return ""
    except (OSError, ValueError):
        return ""
    vault = None
    for parent in (lib_dir, *lib_dir.parents):
        if parent.name == "libraries":
            vault = parent.parent
            break
    if vault is None:
        return ""
    try:
        rel = image_path.relative_to(vault.resolve()).as_posix()
    except ValueError:
        return ""
    return "/api/intake/file?path=" + quote(rel)


def read_prompt_entries(lib: dict, *, with_image_url: bool = True) -> list[dict]:
    path = Path(str(lib.get("path") or ""))
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise CliError("bad_json", f"提示词库不是合法 JSON：{path}", hint=str(error)) from error
    if not isinstance(data, list):
        raise CliError("bad_json", f"提示词库结构不是数组：{path}", hint="顶层必须是 [{i,n,p}, ...]。")
    entries = []
    for index, entry in enumerate(data):
        if not isinstance(entry, dict):
            continue
        image = str(entry.get("image") or "").strip()
        item = {
            "i": str(entry.get("i", index + 1)),
            "n": str(entry.get("n") or ""),
            "p": str(entry.get("p") or ""),
        }
        if image:
            item["image"] = image
            if with_image_url:
                item["image_url"] = _prompt_image_url(lib, image)
        entries.append(item)
    return entries


def prompt_key(entry):
    text = json.dumps([entry['p'], entry['n']], ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def prompts(lib="", q="", limit=50, offset=0, *, cap=500, state=None, vault=None, registry=None,
            settings: dict | None = None) -> dict:
    """`{items, total}`；指定 lib 不存在时 `not_found`，未指定时返回空页。"""
    state = state_dir(state)
    if settings is None:
        settings, _settings_file = load_settings(state)
    vault = vault_of(vault, settings)
    libraries_list = libs.load_registry(registry_path(state, registry), vault)

    wanted = str(lib or "").strip()
    picked = pick_prompt_lib(libraries_list, wanted)
    if picked is None:
        if wanted:
            raise CliError("not_found", f"没有这个提示词库：{wanted}", hint="先 `intake libs` 看库 id。")
        return {"items": [], "total": 0}

    entries = read_prompt_entries(picked, with_image_url=False)
    keyword = str(q or "").strip().casefold()
    if keyword:
        entries = [
            entry for entry in entries
            if keyword in entry["p"].casefold() or keyword in entry["n"].casefold()
        ]
    total = len(entries)
    start = max(0, int_value(offset, 0))
    count = max(1, int_value(limit, 50))
    if cap is not None:
        count = min(int(cap), count)
    page = entries[start:start + count]
    for entry in page:
        if entry.get("image") and "image_url" not in entry:
            entry["image_url"] = _prompt_image_url(picked, entry["image"])
        entry.update(library_id=picked['id'], annotation_key=prompt_key(entry))
    return {"items": page, "total": total}


def make_thumb_payload(src: Path, state: Path) -> dict:
    """CLI thumb：失败抛 `thumb_failed`。"""
    made = thumbs.make_thumb(Path(src), Path(state))
    if not made.get("ok"):
        raise CliError(
            "thumb_failed",
            f"缩略图生成失败：{made.get('reason') or 'unknown'}",
            hint="缺 Pillow 时先 `pip install Pillow`，或确认源图可读。",
        )
    return {"sha1": made["sha1"], "path": made["path"], "bytes": int(made["bytes"])}


def thumb(h) -> tuple:
    """旧缓存用 SHA-1；新画风档案用原图 SHA-256 查当前库的微型预览。"""
    digest = str(h or "").strip().lower()
    if re.fullmatch(r'[0-9a-f]{64}', digest):
        return resources.style_preview(digest)
    if not _SHA1_RE.fullmatch(digest):
        raise CliError("bad_param", "h 必须是 40 或 64 位十六进制摘要。", hint="h 来自 styles 返回的 thumb_url。")
    state = state_dir()
    try:
        candidate = thumbs.thumb_path(state, digest)
    except ValueError as error:
        raise CliError("bad_param", str(error), hint="h 必须是 40 位十六进制 sha1。") from error
    resolved = resolve_within(state, candidate)
    if resolved is None or not resolved.is_file():
        # 懒缩略图：styles 列表明已被访问过时，按登记路径补编码一次。
        source = libs.style_image_for_sha1(digest)
        if source:
            made = thumbs.make_thumb(Path(source), state)
            if made.get("ok"):
                try:
                    candidate = thumbs.thumb_path(state, digest)
                    resolved = resolve_within(state, candidate)
                except ValueError:
                    resolved = None
        if resolved is None or not resolved.is_file():
            raise CliError("not_found", f"缩略图不存在：{digest}", hint="先 /scan 或 /styles 生成缩略图。")
    return 200, {"Content-Type": "image/webp", "Cache-Control": "max-age=86400"}, _read_limited(resolved)


# --------------------------------------------------------------------------- #
# 画风 md：置顶 / 编辑
# --------------------------------------------------------------------------- #

def find_style_md(libraries_list: list[dict], name: str) -> Path | None:
    for lib in libraries_list or []:
        if not isinstance(lib, dict):
            continue
        if str(lib.get("type") or "") != "style-md" or lib.get("enabled") is False:
            continue
        lib_dir = Path(str(lib.get("path") or ""))
        candidate = resolve_within(lib_dir, name)
        if candidate is not None and candidate.is_file():
            return candidate
    return None


def _target_style_md(name: str, state: Path, settings: dict) -> Path:
    vault = vault_of(None, settings)
    libraries_list = libs.load_registry(registry_path(state), vault)
    md_path = find_style_md(libraries_list, name)
    if md_path is None:
        raise CliError("not_found", f"没有这个画风档案：{name}", hint="先 `intake styles` 看现有档案。")
    return md_path


def _style_name(body: dict) -> str:
    name = str((body or {}).get("file") or "").strip()
    if not name or Path(name).name != name or not name.lower().endswith(".md"):
        raise CliError("bad_param", "file 必须是画风 md 的文件名（不含目录）。", hint="只接受画风库里的 .md 文件名。")
    return name


def pin(body: dict) -> dict:
    """HTTP /pin：`{file, pinned}`；只改「置顶」那一行。"""
    body = body if isinstance(body, dict) else {}
    name = _style_name(body)
    pinned = truthy(body.get("pinned"))
    state = state_dir()
    settings, _settings_file = load_settings(state)
    md_path = _target_style_md(name, state, settings)
    made = libs.pin(md_path, pinned)
    return {"file": name, "pinned": bool(made.get("pinned"))}


def _one_line(value) -> str:
    return re.sub(r"[\r\n]+", " ", str(value if value is not None else "")).strip()


def _fence_flags(lines: list[str]) -> list[bool]:
    """每行是否属于 fenced code block；实现与 libraries 共用一份。"""
    return libs._fence_flags(lines)


def _header_end(lines: list[str], fences: list[bool]) -> int:
    """头部块终点：第一个一级以下的 `## ` 标题行（围栏内不算）。"""
    return libs._header_end(lines, fences)


def _apply_title(lines: list[str], line: str) -> bool:
    """标题只在头部块（首个 `## ` 之前）的首个 `# ` 行替换；没有就插到文件头。"""
    fences = _fence_flags(lines)
    end = _header_end(lines, fences)
    for index in range(end):
        if not fences[index] and _TITLE_LINE_RE.match(lines[index]):
            lines[index] = line
            return True
    lines.insert(0, line)
    return True


def _replace_or_insert_header(lines: list[str], pattern: re.Pattern, line: str) -> bool:
    """头部的 `- **xx**：` 行：只在头部块内替换/插入，围栏内不匹配。"""
    fences = _fence_flags(lines)
    end = _header_end(lines, fences)
    for index in range(end):
        if not fences[index] and pattern.match(lines[index]):
            lines[index] = line
            return True
    insert_at = 1 if lines and not fences[0] and _TITLE_LINE_RE.match(lines[0]) else 0
    for index in range(insert_at, end):
        if not fences[index] and lines[index].startswith("- "):
            insert_at = index + 1
    lines.insert(insert_at, line)
    return True


def _apply_note(lines: list[str], line: str) -> bool:
    """备注写在 `## 备注` 节内；header 里已有的旧行迁移进节里，全文只留一条。

    顺序：
    1. header 块（首个 `## ` 之前、围栏外）里的旧 `- **备注**：` 行删除——值迁移；
    2. `## 备注` 节内命中则替换，没有备注行则插到节首；
    3. 都没有该节才在文件末尾追加 `## 备注` + 行。
    """
    fences = _fence_flags(lines)
    heading, _section_end = libs._note_section(lines, fences)
    header_stop = _header_end(lines, fences)
    if heading is not None:  # `##备注` 这类无空格标题：节首也算 header 的终点
        header_stop = min(header_stop, heading)
    stale = [
        index for index in range(header_stop)
        if not fences[index] and _NOTE_LINE_RE.match(lines[index])
    ]
    for index in reversed(stale):  # 从后往前删，前面的行号不会失效
        del lines[index]

    fences = _fence_flags(lines)
    heading, section_end = libs._note_section(lines, fences)
    if heading is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("## 备注")
        lines.append(line)
        return True
    for index in range(heading + 1, section_end):
        if not fences[index] and _NOTE_LINE_RE.match(lines[index]):
            lines[index] = line
            return True
    lines.insert(heading + 1, line)
    return True


def edit(body: dict) -> dict:
    """HTTP /edit：`{file, patch:{title?,trigger?,pinned?,note?}}`。

    只改目标行：其余字节、换行风格、BOM 一律保持；写前备份
    `<md>.bak-*`，唯一 tmp + fsync + os.replace。LoRA 权重 / 提示词正文 / 图像
    像素编辑不在范围内。
    """
    body = body if isinstance(body, dict) else {}
    name = _style_name(body)
    patch = body.get("patch")
    if not isinstance(patch, dict):
        raise CliError("bad_param", "patch 必须是对象。", hint="{title?,trigger?,pinned?,note?}")
    unknown = [key for key in patch if key not in ("title", "trigger", "pinned", "note")]
    if unknown:
        raise CliError(
            "bad_param",
            f"patch 里有未知字段：{', '.join(unknown)}",
            hint="只支持 title / trigger / pinned / note。",
        )

    state = state_dir()
    settings, _settings_file = load_settings(state)
    md_path = _target_style_md(name, state, settings)

    changed: list[str] = []
    with libs._lib_lock(md_path.parent):
        raw = md_path.read_bytes()
        has_bom = raw.startswith(_BOM)
        text = raw[len(_BOM):].decode("utf-8", errors="replace") if has_bom else raw.decode("utf-8", errors="replace")
        newline = "\r\n" if "\r\n" in text else "\n"
        lines = text.split(newline)

        if "title" in patch:
            title = _one_line(patch.get("title"))
            if title:
                _apply_title(lines, f"# {title}")
                changed.append("title")

        if "trigger" in patch:
            trigger = _one_line(patch.get("trigger"))
            _replace_or_insert_header(lines, _TRIGGER_LINE_RE, f"- **触发词**：{trigger}")
            changed.append("trigger")

        if "pinned" in patch:
            flag = truthy(patch.get("pinned"))
            _replace_or_insert_header(lines, _PIN_LINE_RE, "- **置顶**：" + ("是" if flag else "否"))
            changed.append("pinned")

        if "note" in patch:
            _apply_note(lines, f"- **备注**：{_one_line(patch.get('note'))}")
            changed.append("note")

        new_text = newline.join(lines)
        if new_text != text:
            data = new_text.encode("utf-8")
            if has_bom:
                data = _BOM + data
            libs._backup(md_path)
            libs._atomic_write_bytes(md_path, data)

    return {"file": name, "changed": changed}


# --------------------------------------------------------------------------- #
# 导出 / 图库 / 文件
# --------------------------------------------------------------------------- #

def _attachment_header(filename: str) -> str:
    """`Content-Disposition`：ASCII 回退 + RFC 5987 UTF-8 文件名（http.server 用 latin-1 编码头）。"""
    ascii_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename) or "download"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


def _first_existing(roots: list[Path], raw: str) -> Path | None:
    for root in roots:
        candidate = resolve_within(root, raw)
        if candidate is not None and candidate.is_file():
            return candidate
    return None


def _read_limited(path: Path, limit: int = MAX_READ_BYTES) -> bytes:
    # 打开后按句柄复核同文件/普通文件/未在检查后被替换为链接，再按上限读取。
    try:
        with path.open("rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or not os.path.samestat(info, path.lstat()):
                raise CliError("not_found", "文件已更换，请刷新后重试")
            if path.resolve(strict=True) != path:
                raise CliError("not_found", "文件路径已变化，请刷新后重试")
            if info.st_size > limit:
                raise CliError("bad_param", f"文件过大（上限 {limit // (1024 * 1024)} MiB）")
            data = handle.read(limit + 1)
    except CliError:
        raise
    except OSError as error:
        raise CliError("not_found", f"读取文件失败：{error}") from None
    if len(data) > limit:
        raise CliError("bad_param", f"文件过大（上限 {limit // (1024 * 1024)} MiB）")
    return data


def export(kind, path) -> tuple:
    """HTTP GET /export：`kind=md|json|image` → `(200, headers, bytes)`（附件下载）。"""
    kind = str(kind or "").strip().lower()
    raw = str(path or "").strip()
    if not raw:
        raise CliError("bad_param", "缺少 path。", hint="给 md / json / 图片的路径。")

    state = state_dir()
    settings, _settings_file = load_settings(state)

    if kind in ("md", "json"):
        vault = vault_of(None, settings)
        resolved = _first_existing([Path(vault)], raw)
        if resolved is not None:
            # 默认 vault 就是 state：settings/registry 等内部配置不属于可导出资料。
            try:
                internal = {(Path(state) / name).resolve() for name in ("settings.json", "library-registry.json")}
                if resolved.resolve() in internal:
                    resolved = None
            except OSError:
                resolved = None
        if resolved is None:
            raise CliError("not_found", f"导出目标不存在：{raw}", hint="确认文件在 vault 内。")
        ext = resolved.suffix.lower().lstrip(".")
        if ext != kind:
            raise CliError("bad_param", f"kind={kind} 与文件扩展名 .{ext} 不匹配。", hint="md 只导 .md，json 只导 .json。")
        data = _read_limited(resolved)
        headers = {
            "Content-Type": TEXT_TYPES[kind],
            "Content-Disposition": _attachment_header(resolved.name),
            "Cache-Control": "no-store",
        }
        return 200, headers, data

    if kind == "image":
        vault = vault_or_none(None, settings)
        resolved = resolve_allowed_path(raw, state, vault)
        ext = resolved.suffix.lower().lstrip(".")
        ctype = IMAGE_TYPES.get(ext)
        if ctype is None:
            raise CliError("bad_param", f"不是可导出的图片：.{ext}", hint="支持 png / jpg / jpeg / webp / gif / bmp。")
        headers = {
            "Content-Type": ctype,
            "Content-Disposition": _attachment_header(resolved.name),
            "Cache-Control": "no-store",
        }
        return 200, headers, _read_limited(resolved)

    raise CliError("bad_param", f"未知 kind：{kind or '(空)'}", hint="只支持 md / json / image。")


_STYLE_IMAGE = '@style-image/'


def _external_style_dirs(vault: Path | None, state: Path):
    if vault is None:
        return
    for lib in libs.load_registry(registry_path(state), vault):
        if (not isinstance(lib, dict) or lib.get('enabled') is False or
                lib.get('type') != 'style-md' or not lib.get('path')):
            continue
        root = Path(lib['path']).resolve()
        images = root / 'images'
        if (not root.is_relative_to(vault.resolve()) and images.is_dir()
                and images.resolve() == images):
            yield images


def _gallery_dirs(vault: Path | None, state: Path) -> list[Path]:
    dirs: list[Path] = []
    if vault is not None:
        registered = set()
        for lib in libs.load_registry(registry_path(state), vault):
            if not isinstance(lib, dict) or not lib.get('path'):
                continue
            root = Path(lib['path']).resolve()
            images = root / 'images'
            registered.add(images)
            if lib.get('enabled') is False or lib.get('type') != 'style-md':
                continue
            if images.is_dir() and images.resolve() == images:
                dirs.append(images)
        # 注册表没覆盖到的旧库目录也扫（vault/libraries/*/images）
        for images in sorted((Path(vault) / "libraries").glob("*/images")):
            if images.is_dir() and images.resolve() == images and images not in registered:
                dirs.append(images)
    uploads = Path(state) / "uploads"
    if uploads.is_dir():
        dirs.append(uploads)
    return dirs


def _file_url(raw: str, token: str) -> str:
    url = "/api/intake/file?path=" + quote(raw, safe="")
    if token:
        url += "&t=" + quote(token, safe="")
    return url


def gallery(limit=100, offset=0, token="", *, locate=None) -> dict:
    """`{items:[{path,url,...}], total}`：vault 各库 images/ + `<state>/uploads`。"""
    state = state_dir()
    settings, _settings_file = load_settings(state)
    vault = vault_or_none(None, settings)
    token = token or _DEFAULT_TOKEN

    entries: list[dict] = []
    seen: set[str] = set()
    uploads_dir = Path(state) / "uploads"
    for directory in _gallery_dirs(vault, state):
        is_upload = directory == uploads_dir
        external = not is_upload and vault is not None and not directory.is_relative_to(vault.resolve())
        root = directory if is_upload or external else Path(vault)
        try:
            files = [
                p for p in directory.iterdir()
                if p.is_file() and p.suffix.lower().lstrip(".") in IMAGE_TYPES
            ]
        except OSError:
            continue
        scope = resources.index_scope(root)
        for path in files:
            if path.resolve() != path:
                continue
            relative = path.relative_to(root).as_posix()
            if external:
                relative = _STYLE_IMAGE + scope + '/' + relative
            key = os.path.normcase(str(path))
            if key in seen:
                continue
            seen.add(key)
            try:
                stat = path.stat()
                size, mtime = int(stat.st_size), float(stat.st_mtime)
            except OSError:
                size, mtime = 0, 0.0
            try:
                rel_from_vault = path.relative_to(Path(vault)).as_posix() if vault is not None else None
            except ValueError:
                rel_from_vault = None
            entries.append({
                "path": relative,
                "name": path.name,
                "url": _file_url(relative, token),
                "kind": "upload" if is_upload else "vault",
                "size": size,
                "mtime": mtime,
                "vault_path": rel_from_vault,
                "scope": scope,
            })

    if locate:
        entries = [r for r in entries if (r['kind'], r['scope'], r['path']) == locate]
    entries.sort(key=lambda item: (item["mtime"], item["name"]), reverse=True)
    total = len(entries)
    start = max(0, int_value(offset, 0))
    count = max(1, int_value(limit, 100))
    return {"items": entries[start:start + count], "total": total}


def file(path) -> tuple:
    """HTTP GET /file：白名单根内的图片 → `(200, headers, bytes)`。"""
    raw = str(path or "").strip()
    if not raw:
        raise CliError("bad_param", "缺少 path。", hint="path 来自 /api/intake/gallery 的 items[].path。")
    state = state_dir()
    settings, _settings_file = load_settings(state)
    vault = vault_or_none(None, settings)
    resolved = resolve_allowed_path(raw, state, vault)
    ext = resolved.suffix.lower().lstrip(".")
    ctype = IMAGE_TYPES.get(ext)
    if ctype is None:
        raise CliError("bad_param", f"不是可预览的图片：.{ext}", hint="支持 png / jpg / jpeg / webp / gif / bmp。")
    return 200, {"Content-Type": ctype, "Cache-Control": "max-age=86400"}, _read_limited(resolved)


def viewer(body: dict, builtin_viewer=None) -> dict:
    """HTTP /viewer：`{action:"open"|"status"}`；builtin_viewer 仅框架 HTTP 传入。"""
    body = body if isinstance(body, dict) else {}
    action = str(body.get("action") or "status").strip().lower()
    state = state_dir()
    settings, _settings_file = load_settings(state)
    exe = _as_path(settings.get("viewer_exe"))
    if action == "open":
        return viewer_open(exe, builtin_viewer=builtin_viewer)
    if action in ("status", ""):
        return viewer_status(exe, builtin_viewer=builtin_viewer)
    raise CliError("bad_param", f"未知 action：{action}", hint="只支持 open / status。")


# --------------------------------------------------------------------------- #
# 路由表（standalone 可按路径后缀取；plugin 直接调函数）
# --------------------------------------------------------------------------- #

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
