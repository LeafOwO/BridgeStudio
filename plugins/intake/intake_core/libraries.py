"""库适配器：prompt-json 追加、style-md 生成、置顶、样式扫描、注册表。

只用标准库（Pillow 仅在 `import_style` 里按需 try/except 延迟导入）。
所有写入：唯一 tmp + fsync + os.replace（PermissionError 重试 3 次 50/200/500 ms）。
"""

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

__all__ = [
    "state_root",
    "vault_root",
    "bind_settings",
    "load_registry",
    "save_registry",
    "seed_registry",
    "seed_state_libraries",
    "add_library",
    "update_library",
    "remove_library",
    "set_default_library",
    "materialize_settings_libraries",
    "library_view",
    "find_cross_duplicate",
    "import_prompt",
    "import_style",
    "pin",
    "list_styles",
    "read_md",
    "style_signature",
    "load_style_index",
    "save_style_index",
]

RETRY_DELAYS = (0.05, 0.2, 0.5)
SKIP_MD = ("README.md", "_template.md")
STAGE_LABEL = {"moss": "MOSS 段", "krea": "Krea 段", "main": "主体段"}

# 相对库路径需要一个 vault 上下文：seed_registry / load_registry / vault_root 会绑定它。
_ACTIVE_VAULT: Path | None = None
_ACTIVE_SETTINGS: dict = {}
_LOCK_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.Lock] = {}
# 跨库判重 + 写入必须原子：否则两个并发导入会各自通过检查，各写一份
_CROSS_LOCK = threading.RLock()


def _registry_mutation(fn):
    """注册表读-改-写串行化（进程内 RLock + 跨进程文件锁）。"""
    @functools.wraps(fn)
    def wrapper(reg_path, *args, **kwargs):
        with _CROSS_LOCK:
            with _lib_lock(Path(reg_path)):
                return fn(reg_path, *args, **kwargs)
    return wrapper



# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #

def _real(path: Path | str) -> Path:
    try:
        return Path(os.path.realpath(str(path)))
    except OSError:  # pragma: no cover - 极端路径
        return Path(os.path.abspath(str(path)))


def _bind_vault(vault: Path | None) -> None:
    global _ACTIVE_VAULT
    if vault is not None:
        _ACTIVE_VAULT = _real(vault)


def bind_settings(settings: dict | None) -> None:
    """Bind the current settings dict (prompt/style directory overrides)."""
    global _ACTIVE_SETTINGS
    _ACTIVE_SETTINGS = dict(settings or {})


def _settings_path(value, vault: Path | None) -> Path | None:
    text = str(value or "").strip()
    if not text:
        return None
    path = Path(os.path.expandvars(os.path.expanduser(text)))
    if not path.is_absolute() and vault is not None:
        path = Path(vault) / path
    return _real(path)


def _prompt_file(path: Path) -> Path:
    """提示词库路径 → 实际 JSON 文件。

    - `.json` 直接当文件；
    - 已有目录：优先 prompts.json / prompts719.json；
    - 还不存在的目录：落到 `<dir>/prompts.json`（与建库逻辑一致）。
    """
    if path.suffix.lower() == ".json":
        return path
    if path.is_dir():
        for name in ("prompts.json", "prompts719.json"):
            candidate = path / name
            if candidate.is_file():
                return candidate
    return path / "prompts.json"


def _first_free_lib_id(base: str, existing: set[str]) -> str:
    """给伪库/迁移库找唯一 id：`prompt-default` → `prompt-default-2` …"""
    candidate = str(base or "").strip() or "lib"
    index = 2
    while candidate in existing:
        candidate = f"{base}-{index}"
        index += 1
    return candidate


def _same_library_path(lib_type: str, left: Path, right: Path) -> bool:
    """同一库的判定：提示词库按「所在目录」，画风库按目录本身。

    提示词目录里可能同时有 `prompts.json` 和 `prompts719.json`；只要目录相同就
    视为同一库，避免旧 settings 指向目录时再生成一个覆盖库。
    """
    try:
        if str(lib_type or "") == "prompt-json":
            return _real(Path(left).parent) == _real(Path(right).parent)
        return _real(left) == _real(right)
    except (OSError, ValueError):
        return False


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
        lib = _settings_library(libraries, vault, spec, _ACTIVE_SETTINGS.get(key))
        if not lib:
            continue
        if lib.get('settings_override'):
            overrides.append(lib)
        # 兼容旧安装：种子库不能抢占已配置目录；用户另设的注册库仍优先。
        if defaults.get(kind) in (None, 'default-prompts', 'default-styles') and lib.get('enabled') is not False:
            defaults[kind] = lib['id']
    return overrides + libraries


def _active_vault() -> Path | None:
    """显式绑定（vault_root / load_registry / list_styles）优先，env 只作兜底。

    `INTAKE_VAULT` 是进程级默认；CLI 的 `--vault` 会先经 `vault_root()` 绑定，写库
    时必须认这个绑定——否则 `--vault A` + `INTAKE_VAULT=B` 会拿 A 的绝对库路径去
    B 里做越界校验，导入直接 `bad_param: 库路径越出 vault`。
    """
    if _ACTIVE_VAULT is not None:
        return _ACTIVE_VAULT
    env = os.environ.get("INTAKE_VAULT", "").strip()
    return _real(env) if env else None


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def _read_text(path: Path) -> str:
    # newline="" 保留原换行，避免只改一行却把整份 CRLF 档案重写成 LF
    with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        return fh.read()


def _newline_of(path: Path) -> str:
    try:
        with open(path, "rb") as fh:
            head = fh.read(4096)
    except OSError:
        return "\n"
    return "\r\n" if b"\r\n" in head else "\n"


def _json_text(data, newline: str = "\n") -> str:
    text = json.dumps(data, ensure_ascii=False, indent=1)
    if newline == "\r\n":
        text = text.replace("\n", "\r\n")
    return text + newline


def _replace_with_retry(src: Path, dst: Path) -> None:
    last: PermissionError | None = None
    for delay in (None, *RETRY_DELAYS):
        if delay is not None:
            time.sleep(delay)
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:  # Windows 上被杀软/编辑器短暂占用
            last = exc
    raise CliError("write_failed", f"写入被占用：{dst}", hint="关掉占用该文件的程序后重试。") from last


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        _replace_with_retry(tmp_path, target)
    finally:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()


def _atomic_write_text(target: Path, text: str) -> None:
    _atomic_write_bytes(target, text.encode("utf-8"))


@contextlib.contextmanager
def _lib_lock(target: Path):
    """库锁：进程内 threading.Lock + 跨进程同目录 .lock（Windows 用 msvcrt）。"""
    target = Path(target)
    lock_file = (target / ".intake.lock") if target.is_dir() else target.with_name(target.name + ".lock")
    key = str(lock_file).lower()
    with _LOCK_GUARD:
        thread_lock = _THREAD_LOCKS.setdefault(key, threading.Lock())
    with thread_lock:
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        fd = None
        try:
            if os.name == "nt":
                import msvcrt

                fd = os.open(str(lock_file), os.O_RDWR | os.O_CREAT)
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            yield
        finally:
            if fd is not None:
                import msvcrt

                with contextlib.suppress(OSError):
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                with contextlib.suppress(OSError):
                    os.close(fd)


def _backup(target: Path) -> Path | None:
    target = Path(target)
    if not target.is_file():
        return None
    backups = target.parent / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    dst = backups / f"{target.name}.bak-{_stamp()}"
    shutil.copy2(target, dst)
    return dst


def _as_float(value, default=None):
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def _as_bool(value, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() not in ("", "0", "false", "no", "off", "否", "关")


def _fmt_w(value) -> str:
    return f"{_as_float(value, 0.0):.2f}"


_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _sanitize(name: str, default: str = "untitled") -> str:
    text = _BAD_NAME.sub("-", str(name or ""))
    text = re.sub(r"\s+", "-", text.strip())
    text = re.sub(r"-{2,}", "-", text).strip(" .-")
    text = text[:80].strip(" .-")
    if not text:
        return default
    return text.lower() if text.isascii() else text


# --------------------------------------------------------------------------- #
# 路径与注册表
# --------------------------------------------------------------------------- #

def _framework_config():
    """框架配置模块；独立运行时返回 None（不硬 import，避免拖死 intake_core）。"""
    try:
        from agentbridge import config as framework_config
    except Exception:  # noqa: BLE001 - 没装框架是正常态
        return None
    return framework_config


def _framework_py_root() -> Path | None:
    """<agent-bridge>/py：插件目录上三级是 <agent-bridge>；路径层数不够时返回 None。"""
    try:
        return Path(__file__).resolve().parents[3]
    except (IndexError, OSError):  # pragma: no cover - 插件被拆散复制时
        return None


def _fallback_state_root() -> Path:
    """无框架时的 state 兜底：插件旁 `.state/intake` → `%TEMP%/intake-state`。

    目录只读 / 建不出来就换下一个，绝不抛异常（standalone 起不来不该死在配置上）。
    """
    candidates: list[Path] = []
    try:
        candidates.append(Path(__file__).resolve().parents[1] / ".state" / "intake")
    except (IndexError, OSError):  # pragma: no cover
        pass
    candidates.append(Path(tempfile.gettempdir()) / "intake-state")
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
        return candidate
    return candidates[-1]  # 全都不可写：返回最后一个，后续写入会给出明确错误


def state_root(state: Path | None) -> Path:
    """插件 state 根：显式参数 > INTAKE_STATE > 框架 config.state_dir > 本地兜底。"""
    if state is not None:
        return Path(state)
    env = os.environ.get("INTAKE_STATE", "").strip()
    if env:
        return Path(env)
    framework_config = _framework_config()
    if framework_config is not None:
        try:
            # config.state_dir 调用即 mkdir；只有真的落到默认值时才碰它
            return Path(framework_config.state_dir("intake"))
        except Exception:  # noqa: BLE001 - 配置坏了还有本地兜底
            pass
    return _fallback_state_root()


def _default_vault_root() -> Path:
    """空安装只使用自身状态目录，不自动探测同级旧库。"""
    return state_root(None)


def vault_root(vault: Path | None, settings: dict) -> Path:
    if vault is not None:
        root = Path(vault)
    else:
        env = os.environ.get("INTAKE_VAULT", "").strip()
        if env:
            root = Path(env)
        else:
            configured = str((settings or {}).get("vault_root") or "").strip()
            root = Path(configured) if configured else _default_vault_root()
    bind_settings(settings)
    if not root.is_dir():
        raise CliError(
            "vault_not_found",
            f"vault 不存在：{root}",
            hint="用 --vault 指定，或设置 INTAKE_VAULT。",
        )
    _bind_vault(root)
    return _real(root)


def _resolve_lib(lib: dict, vault: Path | None) -> Path:
    raw = str((lib or {}).get("path") or "").strip()
    if not raw:
        raise CliError("bad_param", "库缺少 path。")
    path = Path(raw)
    if lib.get("external") and path.is_absolute():
        return path
    if path.is_absolute():
        if vault is None:
            return path
        resolved = resolve_within(vault, path)
        if resolved is None:
            raise CliError("bad_param", f"库路径越出 vault：{path}")
        return resolved
    if vault is None:
        raise CliError("vault_not_found", "相对库路径需要一个 vault 上下文。")
    resolved = resolve_within(vault, path)
    if resolved is None:
        raise CliError("bad_param", f"库路径越出 vault：{path}")
    return resolved


def _library_path(lib: dict, vault: Path | None = None) -> Path:
    """库绝对路径：调用方给的 vault 优先，其次显式绑定/环境兜底。"""
    return _resolve_lib(lib, vault if vault is not None else _active_vault())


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
    vault = _ACTIVE_VAULT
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


# --------------------------------------------------------------------------- #
# 多库 CRUD（设置页用；只登记，不删用户文件）
# --------------------------------------------------------------------------- #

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


# --------------------------------------------------------------------------- #
# prompt-json
# --------------------------------------------------------------------------- #

def _normalize_prompt(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _prompt_key(text) -> str:
    return hashlib.sha1(_normalize_prompt(text).lower().encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# 完全一致去重：源图 hash + 画风正文指纹
# --------------------------------------------------------------------------- #

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
_SRC_SHA1_RE = re.compile(r"<!--\s*intake-src-sha1:\s*([0-9a-f]{40})\s*-->", re.I)
_IMAGE_SHA1_RE = re.compile(r"<!--\s*intake-image-sha1:\s*([0-9a-f]{40})\s*-->", re.I)
_IMAGE_LINE_RE = re.compile(r"(?m)^-\s*(?:\*\*)?示例图(?:\*\*)?\s*[：:].*$")


def _structure_text(text: str, *, header_only: bool = False) -> str:
    """结构元数据扫描用文本：围栏（``` / ~~~）内的行清空；`header_only` 只留 header 块。

    提示词正文写在围栏里，正文里完全可能出现 `<!-- intake-clip-map: ... -->`、
    `<!-- intake-src-sha1: ... -->`、`- 示例图：x.png` 这类同形状文本。原先这些
    结构行都是全文件 `re.search`，正文一旦撞形状就会被当元数据读，把判重指纹与
    样图路径带偏。行数保持不变，行号仍与原文对齐。
    """
    lines = str(text or "").splitlines()
    fences = _fence_flags(lines)
    end = _header_end(lines, fences) if header_only else len(lines)
    return "\n".join("" if fences[index] else lines[index] for index in range(end))


def _style_hash_pair(text: str) -> tuple[str, str]:
    """md 里的 `(intake-src-sha1, intake-image-sha1)`；只认 header 块、围栏外。"""
    scan = _structure_text(text, header_only=True)
    src = _SRC_SHA1_RE.search(scan)
    img = _IMAGE_SHA1_RE.search(scan)
    return (src.group(1).lower() if src else "",
            img.group(1).lower() if img else "")


def _source_index_path(lib_dir: Path, kind: str) -> Path:
    return Path(lib_dir) / f".intake-sources-{kind}.json"


def _load_source_index(lib_dir: Path, kind: str) -> dict:
    path = _source_index_path(lib_dir, kind)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_source_index(lib_dir: Path, kind: str, data: dict) -> None:
    """Best-effort sidecar: a failed index write must not block the import."""
    with contextlib.suppress(OSError, ValueError, TypeError):
        _atomic_write_text(_source_index_path(lib_dir, kind), _json_text(data))


def _image_digest(image_src) -> tuple[str, int]:
    src = Path(image_src) if image_src else None
    if src is None or not src.is_file():
        return "", 0
    try:
        return _sha1_file(src), int(src.stat().st_size)
    except OSError:
        return "", 0


def _find_image_duplicate(lib_dir: Path, kind: str, digest: str, size: int) -> dict | None:
    """同一库内是否已经有这张源图（先查 sidecar，再按大小过滤后比 sha1）。"""
    if not digest:
        return None
    lib_dir = Path(lib_dir)
    index = _load_source_index(lib_dir, kind)
    hit = index.get(digest)
    if isinstance(hit, dict):
        raw_path = str(hit.get("path") or "")
        image_rel = str(hit.get("image") or "")
        candidates = []
        if raw_path:
            p = Path(raw_path)
            candidates.append(p if p.is_absolute() else lib_dir / p)
        if image_rel:
            candidates.append(lib_dir / image_rel)
        image_sha1 = str(hit.get("image_sha1") or "")
        valid_path = None
        for path in candidates:
            try:
                if path.is_file() and (not image_sha1 or _sha1_file(path) == image_sha1):
                    valid_path = path
                    break
            except OSError:
                continue
        if valid_path is not None:
            return {
                "path": str(valid_path),
                "image": image_rel or f"images/{valid_path.name}",
                "sha1": digest,
                "source": "index",
            }
        index.pop(digest, None)
        _save_source_index(lib_dir, kind, index)

    images = lib_dir / "images"
    if images.is_dir():
        try:
            candidates = sorted(images.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            candidates = []
        for candidate in candidates:
            if not candidate.is_file() or candidate.suffix.lower() not in _IMAGE_EXTS:
                continue
            try:
                if int(candidate.stat().st_size) != size:
                    continue
                if _sha1_file(candidate) != digest:
                    continue
            except OSError:
                continue
            rel = f"images/{candidate.name}"
            return {"path": str(candidate), "image": rel, "sha1": digest,
                    "source": "image"}
    return None


def _free_image_stem(lib_dir: Path, slug: str) -> str:
    """不同档案共用 slug 时不覆盖已有样图：slug → slug-2 → slug-3…"""
    base = _sanitize(str(slug or "")) or "imported"
    images = Path(lib_dir) / "images"
    candidate = base
    index = 2
    while (images / f"{candidate}.jpg").exists():
        candidate = f"{base}-{index}"
        index += 1
    return candidate


def _record_source_image(lib_dir: Path, kind: str, digest: str, image_rel: str) -> None:
    # 没有成功落盘的样图时不要登记：否则下一次同图导入会误判为“库里已有”。
    if not digest or not image_rel:
        return
    lib_dir = Path(lib_dir)
    target = lib_dir / image_rel
    if not target.is_file():
        return
    index = _load_source_index(lib_dir, kind)
    try:
        image_sha1 = _sha1_file(target)
    except OSError:
        image_sha1 = ""
    index[digest] = {
        # 相对路径跟着库走；旧 sidecar 的绝对路径仍由 _find_image_duplicate 兼容
        "path": image_rel,
        "image": image_rel,
        "image_sha1": image_sha1,
        "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    _save_source_index(lib_dir, kind, index)


def _round_weight(value) -> float:
    # 落盘 md 用 `_fmt_w` 保留 2 位小数；指纹也必须按同一精度归一，
    # 否则 0.6966 这类真实 rgthree 权重永远匹配不上 md 回读的 0.70。
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return 0.0


def _canonical_lora_list(loras) -> list[dict]:
    """同名 LoRA 统一规范化：active 优先；同 active 取权重 max；最后按名字排序。"""
    by_name = {}
    for lora in loras or []:
        if not isinstance(lora, dict):
            continue
        name = _lora_key(lora.get("name"))
        if not name:
            continue
        row = dict(lora)
        old = by_name.get(name)
        if old is None:
            by_name[name] = row
            continue
        row_active = bool(row.get("active", True))
        old_active = bool(old.get("active", True))
        if row_active and not old_active:
            by_name[name] = row
        elif row_active == old_active:
            row_key = (_as_float(row.get("model_weight"), 0.0),
                       _as_float(row.get("clip_weight"), 0.0))
            old_key = (_as_float(old.get("model_weight"), 0.0),
                       _as_float(old.get("clip_weight"), 0.0))
            if row_key > old_key:
                by_name[name] = row
    return sorted(
        by_name.values(),
        key=lambda row: (
            _lora_key(row.get("name")),
            bool(row.get("active", True)),
            _as_float(row.get("model_weight"), 0.0),
            _as_float(row.get("clip_weight"), 0.0),
        ),
    )


def _canonical_weight_rows(rows) -> list[dict]:
    """同组同名 active 行收敛为一行（取 (model, clip) max），避免重复行顺序影响。"""
    by_name = {}
    for row in rows or []:
        name = str(row.get("name") or "")
        if not name:
            continue
        old = by_name.get(name)
        if old is None or (row.get("model", 0.0), row.get("clip", 0.0)) > (
            old.get("model", 0.0), old.get("clip", 0.0)
        ):
            by_name[name] = row
    return sorted(by_name.values(), key=lambda row: (
        row.get("name", ""), row.get("model", 0.0), row.get("clip", 0.0)
    ))


def _style_core_key(model, positive, negative, groups, all_loras, sampler_text,
                    trigger_text: str = "", note_text: str = "") -> str:
    """画风正文指纹：底模 + 正负词 + LoRA 分组/权重 + 采样/触发词/备注。"""
    group_rows = []
    for group in groups or []:
        rows = []
        for lora in group.get("loras") or []:
            if not bool(lora.get("active", True)):
                continue
            rows.append({
                "name": _lora_key(lora.get("name")),
                "model": _round_weight(lora.get("model_weight")),
                "clip": _round_weight(lora.get("clip_weight")),
            })
        if rows:
            group_rows.append({
                "stage": str(group.get("stage") or "main"),
                "loras": _canonical_weight_rows(rows),
            })
    group_rows.sort(key=lambda group: (
        group["stage"],
        json.dumps(group["loras"], sort_keys=True, ensure_ascii=False),
    ))
    # md 回读的 all_loras 是“active 先、未启用后”，payload 可能交错；
    # 用同一套规范化（active 优先、同 active 取 max、排序）保证指纹一致。
    all_rows = [
        {
            "name": _lora_key(lora.get("name")),
            "model": _round_weight(lora.get("model_weight")),
            "clip": _round_weight(lora.get("clip_weight")),
            "active": bool(lora.get("active", True)),
        }
        for lora in _canonical_lora_list(all_loras)
        if _lora_key(lora.get("name"))
    ]
    payload = {
        "model": _normalize_prompt(model),
        "positive": _normalize_prompt(positive),
        "negative": _normalize_prompt(negative),
        "groups": group_rows,
        "all_loras": all_rows,
        "sampler": _normalize_prompt(sampler_text),
        "trigger": _normalize_prompt(trigger_text),
        "note": _normalize_prompt(note_text),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _md_sampler_line(text: str) -> str:
    for line in str(text or "").splitlines():
        match = re.match(r"^\s*-\s*\*\*采样\*\*\s*[：:]\s*(.*)$", line)
        if match:
            return match.group(1)
    return ""


def _find_style_duplicate(lib_dir: Path, model, positive, negative, groups,
                          sampler_text: str, trigger_text: str = "",
                          note_text: str = "") -> dict | None:
    """Scan every md in the library for the same body; ignore filename/date/title."""
    lib_dir = Path(lib_dir)
    try:
        files = sorted(lib_dir.glob("*.md"), key=lambda p: p.name.lower())
    except OSError:
        return None
    all_loras = [lora for group in (groups or []) for lora in (group.get("loras") or [])]
    wanted = _style_core_key(model, positive, negative, groups, all_loras, sampler_text,
                             trigger_text, note_text)
    for path in files:
        if path.name in SKIP_MD or not path.is_file():
            continue
        try:
            text = _read_text(path)
            groups_md, all_md = _md_groups(text)
            got = _style_core_key(
                _md_model(text), _md_block(text, "正向提示词"),
                _md_block(text, "负向提示词"), groups_md, all_md,
                _md_sampler_line(text), _md_trigger(text), _md_note(text),
            )
        except Exception:  # noqa: BLE001 - one broken md must not block import
            continue
        if got == wanted:
            return {"path": str(path), "sha1": wanted, "source": "md"}
    return None


def _stored_image_sha1(lib_dir: Path, image_rel: str) -> str:
    if not image_rel:
        return ""
    path = Path(lib_dir) / str(image_rel)
    try:
        return _sha1_file(path) if path.is_file() else ""
    except OSError:
        return ""


def _find_prompt_source(data: list, lib_dir: Path, digest: str) -> dict | None:
    """sidecar 丢失时，用 prompt 行里的 src_sha1 + image_sha1 兜底判重。

    只有样图仍在且 hash 未变才算命中；样图被删除/覆盖时必须允许重新录入，
    否则会返回一个已失效的 image 路径并误判 duplicate。
    """
    if not digest:
        return None
    for item in data or []:
        if not isinstance(item, dict) or str(item.get("src_sha1") or "") != digest:
            continue
        image = str(item.get("image") or "")
        image_sha1 = str(item.get("image_sha1") or "")
        if image and image_sha1 and _stored_image_sha1(lib_dir, image) == image_sha1:
            return item
    return None


def _find_style_source_duplicate(lib_dir: Path, digest: str) -> dict | None:
    """sidecar 丢失时，用 md 里的 source/image hash 注释兜底判重。

    注释必须同时记录源图 hash 和落盘样图 hash；样图缺失/被覆盖时不算命中。
    """
    if not digest:
        return None
    lib_dir = Path(lib_dir)
    try:
        files = sorted(lib_dir.glob("*.md"), key=lambda p: p.name.lower())
    except OSError:
        return None
    for path in files:
        if path.name in SKIP_MD or not path.is_file():
            continue
        try:
            text = _read_text(path)
        except OSError:
            continue
        src_hash, img_hash = _style_hash_pair(text)
        if not src_hash or not img_hash or src_hash != digest:
            continue
        image = _md_image(text)
        if image and _stored_image_sha1(lib_dir, image) == img_hash:
            return {"path": str(path), "image": image, "source": "md-source"}
    return None


def _read_prompt_list(path: Path) -> list:
    if not path.is_file():
        return []
    text = _read_text(path)
    if not text.strip():
        return []
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise CliError("bad_json", f"库不是合法 JSON：{path}") from exc
    if isinstance(data, dict):
        for key in ("prompts", "items", "data", "list"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, list):
        raise CliError("bad_json", f"库结构不是数组：{path}")
    return data


# --------------------------------------------------------------------------- #
# 跨库去重：同一内容不允许悄悄重复进另一个库
# --------------------------------------------------------------------------- #

_INDEX_CACHE: dict[str, tuple] = {}
_INDEX_CACHE_LIMIT = 48
_INDEX_LOCK = threading.Lock()

# 画风列表缓存：按 (path, mtime_ns, size) 复用 md 解析与样图 SHA-1，避免每次请求重读/重算。
_STYLE_INFO_CACHE: dict[tuple, dict] = {}
_STYLE_SHA1_CACHE: dict[tuple, str] = {}
_STYLE_IMAGE_BY_SHA1: dict[str, str] = {}
_STYLE_CACHE_LIMIT = 2048
_STYLE_CACHE_LOCK = threading.Lock()


def _file_cache_key(path: Path) -> tuple | None:
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return (str(Path(path)), int(st.st_mtime_ns), int(st.st_size))


def _cached_md_info(md_path: Path) -> dict:
    key = _file_cache_key(md_path)
    if key is None:
        raise OSError(f"无法读取画风档案：{md_path}")
    with _STYLE_CACHE_LOCK:
        hit = _STYLE_INFO_CACHE.get(key)
    if hit is not None:
        return hit
    info = read_md(md_path)
    with _STYLE_CACHE_LOCK:
        if len(_STYLE_INFO_CACHE) >= _STYLE_CACHE_LIMIT:
            _STYLE_INFO_CACHE.clear()
        _STYLE_INFO_CACHE[key] = info
    return info


def _cached_sha1(image_path: Path) -> str:
    key = _file_cache_key(image_path)
    if key is None:
        return ""
    with _STYLE_CACHE_LOCK:
        hit = _STYLE_SHA1_CACHE.get(key)
    if hit is not None:
        return hit
    try:
        value = _sha1_file(image_path)
    except OSError:
        return ""
    with _STYLE_CACHE_LOCK:
        if len(_STYLE_SHA1_CACHE) >= _STYLE_CACHE_LIMIT:
            _STYLE_SHA1_CACHE.clear()
        _STYLE_SHA1_CACHE[key] = value
    return value


def style_image_for_sha1(sha1: str) -> str:
    """缩略图懒生成用：最近一次 styles 扫描登记的 sha1 → 样图路径。"""
    with _STYLE_CACHE_LOCK:
        return _STYLE_IMAGE_BY_SHA1.get(str(sha1 or "").lower(), "")


def _file_signature(path: Path) -> tuple:
    try:
        stat = Path(path).stat()
    except OSError:
        return ("", 0, 0)
    return (str(Path(path)).lower(), int(stat.st_mtime_ns), int(stat.st_size))


def _prompt_signature(path: Path) -> tuple:
    return (_file_signature(path),
            _file_signature(Path(path).parent / ".intake-sources-prompt.json"),
            _file_signature(Path(path).parent / "images"))


def _style_signature(lib_dir: Path) -> tuple:
    rows = []
    try:
        children = sorted(Path(lib_dir).iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return ()
    for child in children:
        if not child.is_file() or child.suffix.lower() not in (".md", ".json"):
            continue
        try:
            stat = child.stat()
        except OSError:
            continue
        rows.append((child.name, int(stat.st_mtime_ns), int(stat.st_size)))
    # images/ 的目录 mtime 在样图增删时会变：缓存必须跟着失效
    try:
        stat = (Path(lib_dir) / "images").stat()
        rows.append((".__images__", int(stat.st_mtime_ns), 0))
    except OSError:
        pass
    return tuple(rows)


def _cache_fetch(cache_key: str, signature: tuple):
    with _INDEX_LOCK:
        hit = _INDEX_CACHE.get(cache_key)
        if hit and hit[0] == signature:
            return hit[1]
    return None


def _cache_store(cache_key: str, signature: tuple, value) -> None:
    with _INDEX_LOCK:
        if len(_INDEX_CACHE) >= _INDEX_CACHE_LIMIT:
            _INDEX_CACHE.clear()
        _INDEX_CACHE[cache_key] = (signature, value)


def _valid_source_hit(lib_dir: Path, image_rel: str, image_sha1: str) -> bool:
    if not image_rel:
        return False
    path = Path(lib_dir) / str(image_rel)
    if not path.is_file():
        return False
    if not image_sha1:
        return True
    try:
        return _sha1_file(path) == str(image_sha1).lower()
    except OSError:
        return False


def _index_prompt_library(path: Path) -> dict:
    """提示词库判重索引：正文 key → 条目；源图 sha1 → 条目。"""
    path = Path(path)
    lib_dir = path.parent
    signature = _prompt_signature(path)
    cache_key = "prompt:" + str(path).lower()
    cached = _cache_fetch(cache_key, signature)
    if cached is not None:
        return cached
    index = {"text": {}, "source": {}}
    try:
        data = _read_prompt_list(path)
    except CliError:
        data = []
    for item in data:
        if not isinstance(item, dict):
            continue
        key = _prompt_key(item.get("p"))
        if key and key not in index["text"]:
            index["text"][key] = {
                "path": str(path),
                "name": str(item.get("n") or ""),
                "index": str(item.get("i") or ""),
                "image": str(item.get("image") or ""),
            }
        digest = str(item.get("src_sha1") or "").strip().lower()
        image = str(item.get("image") or "")
        stored_hash = str(item.get("image_sha1") or "")
        if digest and _valid_source_hit(lib_dir, image, stored_hash):
            index["source"].setdefault(digest, {
                "path": str(path),
                "image": image,
                "name": str(item.get("n") or ""),
            })
    for digest, hit in _load_source_index(lib_dir, "prompt").items():
        if not isinstance(hit, dict):
            continue
        image = str(hit.get("image") or "")
        image_sha1 = str(hit.get("image_sha1") or "")
        if _valid_source_hit(lib_dir, image, image_sha1):
            index["source"].setdefault(str(digest).lower(), {
                "path": str(path),
                "image": image,
                "name": "",
            })
    _cache_store(cache_key, signature, index)
    return index


def _style_key_of_md(path: Path) -> str:
    text = _read_text(path)
    groups, all_loras = _md_groups(text)
    return _style_core_key(
        _md_model(text), _md_block(text, "正向提示词"), _md_block(text, "负向提示词"),
        groups, all_loras, _md_sampler_line(text), _md_trigger(text), _md_note(text),
    )


def _style_key_of_payload(payload: dict) -> str:
    groups = _normalize_groups((payload or {}).get("groups"))
    all_loras = [lora for group in groups for lora in group.get("loras") or []]
    sampler = (payload or {}).get("sampler")
    sampler_text = _sampler_text(sampler if isinstance(sampler, dict) else {})
    payload = payload if isinstance(payload, dict) else {}
    return _style_core_key(
        payload.get("model"), payload.get("positive"),
        payload.get("negative"), groups, all_loras, sampler_text,
        payload.get("trigger"), payload.get("note"),
    )


def _index_style_library(lib_dir: Path) -> dict:
    """画风库判重索引：正文指纹 → 档案；源图 sha1 → 档案。"""
    lib_dir = Path(lib_dir)
    signature = _style_signature(lib_dir)
    cache_key = "style:" + str(lib_dir).lower()
    cached = _cache_fetch(cache_key, signature)
    if cached is not None:
        return cached
    index = {"body": {}, "source": {}}
    try:
        files = sorted(lib_dir.glob("*.md"), key=lambda p: p.name.lower())
    except OSError:
        files = []
    for path in files:
        if path.name in SKIP_MD or not path.is_file():
            continue
        try:
            key = _style_key_of_md(path)
        except Exception:  # noqa: BLE001 - 单个坏档案不拖死索引
            continue
        if key and key not in index["body"]:
            index["body"][key] = {"path": str(path), "image": _md_image(_read_text(path))}
        try:
            text = _read_text(path)
        except OSError:
            continue
        src_hash, img_hash = _style_hash_pair(text)
        if src_hash and img_hash:
            image = _md_image(text)
            if _valid_source_hit(lib_dir, image, img_hash):
                index["source"].setdefault(src_hash, {
                    "path": str(path), "image": image,
                })
    for digest, hit in _load_source_index(lib_dir, "style").items():
        if not isinstance(hit, dict):
            continue
        image = str(hit.get("image") or "")
        image_sha1 = str(hit.get("image_sha1") or "")
        if _valid_source_hit(lib_dir, image, image_sha1):
            index["source"].setdefault(str(digest).lower(), {
                "path": str(hit.get("path") or ""),
                "image": image,
            })
    _cache_store(cache_key, signature, index)
    return index


def find_cross_duplicate(kind: str, payload: dict, libraries: list[dict],
                         exclude_path: Path | None = None) -> dict | None:
    """在所有已启用库中找完全一致条目；`exclude_path` 排除目标库自己。

    kind="prompt"：payload 需有 `text`（可选 `digest`）；
    kind="style"：payload 需有 `key`（可选 `digest`）。
    返回 `{library_id, library_name, path, image, match, sha1}` 或 None。
    """
    exclude = _real(exclude_path) if exclude_path is not None else None
    wanted_type = "prompt-json" if kind == "prompt" else "style-md"
    wanted_key = (_prompt_key(payload.get("text")) if kind == "prompt"
                  else str(payload.get("key") or ""))
    digest = str(payload.get("digest") or "").strip().lower()
    for lib in libraries or []:
        if not isinstance(lib, dict):
            continue
        if str(lib.get("type") or "") != wanted_type or lib.get("enabled") is False:
            continue
        try:
            lib_path = _library_path(lib)
        except CliError:
            continue
        if exclude is not None and _real(lib_path) == exclude:
            continue
        if kind == "prompt":
            index = _index_prompt_library(lib_path)
            hit = index["text"].get(wanted_key) if wanted_key else None
            match = "text"
            if hit is None and digest:
                hit = index["source"].get(digest)
                match = "source"
        else:
            index = _index_style_library(lib_path)
            hit = index["body"].get(wanted_key) if wanted_key else None
            match = "text"
            if hit is None and digest:
                hit = index["source"].get(digest)
                match = "source"
        if hit is None:
            continue
        return {
            "library_id": str(lib.get("id") or ""),
            "library_name": str(lib.get("name") or lib.get("id") or ""),
            "library_type": wanted_type,
            "path": str(hit.get("path") or ""),
            "image": str(hit.get("image") or ""),
            "match": match,
            "sha1": digest,
        }
    return None


def _cross_duplicate_message(dup: dict, kind: str) -> str:
    label = "提示词库" if kind == "prompt" else "画风库"
    library = dup.get("library_name") or dup.get("library_id") or "其它库"
    if dup.get("match") == "source":
        return f"{label}「{library}」已有完全相同的源图，已跳过录入。"
    return f"{label}「{library}」已有完全一致的{'提示词' if kind == 'prompt' else '档案'}，已跳过录入。"


def _import_prompt_impl(lib: dict, entry: dict, vault: Path | None = None, *,
                        image_src: str | Path | None = None, slug: str = "",
                        cross_libs: list[dict] | None = None, allow_cross: bool = False) -> dict:
    lib_type = str((lib or {}).get("type") or "prompt-json")
    if lib_type != "prompt-json":
        raise CliError("bad_param", f"库类型不是 prompt-json：{lib_type}")
    text = _normalize_prompt((entry or {}).get("text"))
    if not text:
        raise CliError("bad_param", "提示词正文为空。")
    name = str((entry or {}).get("name") or "").strip() or "imported"
    path = _library_path(lib, vault)
    lib_dir = path.parent
    src = Path(image_src) if image_src else None
    base_tail = _sanitize(str(slug or (src.stem if src else "") or "imported")) or "imported"
    image_digest, image_size = _image_digest(src)
    if cross_libs and not allow_cross:
        payload = {"text": text, "digest": image_digest}
        # 目标库自己先查：已有同正文时走下面的原逻辑（补样图/报同库重复），
        # 不能被「另一个库也有同正文」的跨库检查提前拦掉。
        target_dup = find_cross_duplicate("prompt", payload, [lib])
        cross_dup = None
        if target_dup is None:
            cross_dup = find_cross_duplicate(
                "prompt", payload, cross_libs, exclude_path=path)
        if cross_dup is not None:
            return {
                "ok": True,
                "path": str(cross_dup.get("path") or ""),
                "skipped": True,
                "updated": False,
                "image": str(cross_dup.get("image") or ""),
                "duplicate": True,
                "duplicate_of": str(cross_dup.get("path") or ""),
                "duplicate_library": {
                    "id": cross_dup.get("library_id") or "",
                    "name": cross_dup.get("library_name") or "",
                    "type": "prompt-json",
                },
                "matched": {"library": cross_dup.get("library_name") or "",
                            "match": cross_dup.get("match") or ""},
                "message": _cross_duplicate_message(cross_dup, "prompt"),
            }
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lib_lock(path):
        data = _read_prompt_list(path)
        digest = _prompt_key(text)
        for item in data:
            if isinstance(item, dict) and _prompt_key(item.get("p")) == digest:
                changed = False
                image_rel = str(item.get("image") or "")
                recorded_hash = str(item.get("image_sha1") or "")
                current_hash = _stored_image_sha1(lib_dir, image_rel) if image_rel else ""
                image_bad = bool(image_rel) and (
                    not current_hash or (bool(recorded_hash) and current_hash != recorded_hash)
                )
                # 正文已经存在时不重复录入；缺样图/文件丢失/被覆盖时补一张
                if src is not None and (not image_rel or image_bad):
                    tail = _free_image_stem(lib_dir, base_tail)
                    if _write_style_image(lib_dir, tail, src):
                        image_rel = f"images/{tail}.jpg"
                        item["image"] = image_rel
                        if image_digest:
                            item["src_sha1"] = image_digest
                        stored_hash = _stored_image_sha1(lib_dir, image_rel)
                        if stored_hash:
                            item["image_sha1"] = stored_hash
                        changed = True
                        _record_source_image(lib_dir, "prompt", image_digest, image_rel)
                if changed:
                    newline = _newline_of(path) if path.is_file() else "\n"
                    _backup(path)
                    _atomic_write_text(path, _json_text(data, newline))
                return {
                    "ok": True,
                    "path": str(path),
                    "skipped": not changed,
                    "updated": changed,
                    "image": image_rel,
                    "duplicate": not changed,
                    "duplicate_of": f"{path}#{item.get('i') or ''}",
                    "matched": {"name": str(item.get("n") or ""),
                                "index": str(item.get("i") or "")},
                    "message": ("提示词正文与库中已有条目完全一致，已跳过录入。"
                                if not changed else
                                "提示词正文已存在，仅补上缺失的样图。"),
                }

        # 正文是新的，但这张源图已经在这个库里：不重复录入。
        # 先查 sidecar；sidecar 丢失时再用 prompt 行里持久化的 src_sha1。
        image_dup = _find_image_duplicate(lib_dir, "prompt", image_digest, image_size)
        source_item = None
        if image_dup is None:
            source_item = _find_prompt_source(data, lib_dir, image_digest)
            if source_item is not None:
                image_dup = {
                    "path": str(path),
                    "image": str(source_item.get("image") or ""),
                    "source": "prompt-row",
                }
        if image_dup is not None:
            return {
                "ok": True,
                "path": str(path),
                "skipped": True,
                "updated": False,
                "image": str(image_dup.get("image") or ""),
                "duplicate": True,
                "duplicate_of": str(image_dup.get("path") or ""),
                "message": "提示词库中已有完全相同的图片，已跳过录入。",
            }

        image_rel = ""
        if src is not None:
            tail = _free_image_stem(lib_dir, base_tail)
            if _write_style_image(lib_dir, tail, src):
                image_rel = f"images/{tail}.jpg"
        seq = max(
            (int(str(x.get("i"))) for x in data
             if isinstance(x, dict) and str(x.get("i", "")).isdigit()),
            default=0,
        ) + 1
        row = {"i": str(seq), "n": name, "p": text}
        if image_rel:
            row["image"] = image_rel
            if image_digest:
                row["src_sha1"] = image_digest
            stored_hash = _stored_image_sha1(lib_dir, image_rel)
            if stored_hash:
                row["image_sha1"] = stored_hash
        data.append(row)
        newline = _newline_of(path) if path.is_file() else "\n"
        _backup(path)
        _atomic_write_text(path, _json_text(data, newline))
        _record_source_image(lib_dir, "prompt", image_digest, image_rel)
    return {"ok": True, "path": str(path), "skipped": False, "updated": False,
            "image": image_rel, "duplicate": False, "message": ""}


def import_prompt(lib: dict, entry: dict, vault: Path | None = None, *,
                  image_src: str | Path | None = None, slug: str = "",
                  cross_libs: list[dict] | None = None, allow_cross: bool = False) -> dict:
    """跨库判重 + 写入串行化：避免两个并发导入各写一份。"""
    with _CROSS_LOCK:
        return _import_prompt_impl(
            lib, entry, vault,
            image_src=image_src, slug=slug,
            cross_libs=cross_libs, allow_cross=allow_cross,
        )


# --------------------------------------------------------------------------- #
# style-md
# --------------------------------------------------------------------------- #

def _one_line(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _normalize_groups(raw) -> list[dict]:
    groups = []
    for group in raw or []:
        if not isinstance(group, dict):
            continue
        stage = str(group.get("stage") or "main").strip().lower() or "main"
        loras = []
        for item in group.get("loras") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            model_w = _as_float(item.get("model_weight"), 1.0)
            clip_w = _as_float(item.get("clip_weight"))
            loras.append({
                "name": name,
                "model_weight": model_w,
                "clip_weight": model_w if clip_w is None else clip_w,
                "active": _as_bool(item.get("active"), True),
                "local": item.get("local") if isinstance(item.get("local"), bool) else None,
            })
        groups.append({"stage": stage, "loras": loras})
    return groups


def _stage_label(stage: str) -> str:
    key = str(stage or "").strip().lower()
    if key in STAGE_LABEL:
        return STAGE_LABEL[key]
    if "moss" in key:
        return STAGE_LABEL["moss"]
    if "krea" in key or "k2" in key:
        return STAGE_LABEL["krea"]
    return f"{key} 段" if key else STAGE_LABEL["main"]


def _sampler_text(sampler: dict) -> str:
    parts = []
    steps = sampler.get("steps")
    if steps is not None:
        parts.append(f"steps {steps}")
    cfg = _as_float(sampler.get("cfg"))
    if cfg is not None and math.isfinite(cfg):
        parts.append(f"cfg {cfg:.1f}" if cfg == int(cfg) else f"cfg {cfg:g}")
    if sampler.get("sampler"):
        parts.append(str(sampler["sampler"]))
    if sampler.get("scheduler"):
        parts.append(str(sampler["scheduler"]))
    if sampler.get("seed") is not None:
        parts.append(f"seed {sampler['seed']}")
    return " / ".join(parts)


def _render_style_md(model: str, source: str, slug: str, date: str, positive: str,
                     negative: str, groups: list[dict], sampler: dict, image_rel: str,
                     title: str = "", trigger: str = "", note: str = "",
                     src_sha1: str = "", image_sha1: str = "") -> str:
    title_model = model or "未标注底模"
    head = _one_line(title) or f"{title_model} · {source or '未标注来源'} · {slug}（{date}）"
    lines = [f"# {head}", ""]
    if src_sha1:
        # 隐藏注释：sidecar 丢失/库目录移动后，仍能按源图精确判重；
        # image_sha1 用来确认样图没有被删除/覆盖。
        lines.append(f"<!-- intake-src-sha1: {src_sha1} -->")
    if image_sha1:
        lines.append(f"<!-- intake-image-sha1: {image_sha1} -->")
    lines.append(f"- **来源**：{_one_line(source)}")
    lines.append(f"- **底模**：{f'**{model}**' if model else ''}")
    lines.append(f"- **触发词**：{_one_line(trigger)}")
    lines.append("- **置顶**：否")
    lines.append("- **本地对照**：未检测")
    if image_rel:  # N9：没有样图（缺 Pillow / 写图失败）时整行省略，不写空值
        lines.append(f"- 示例图：{image_rel}")
    lines.append("")

    active_groups = [g for g in groups if any(l["active"] for l in g["loras"])]
    if active_groups:
        lines.append("## 启用清单（分组）")
        lines.append("")
        last = len(active_groups) - 1
        for index, group in enumerate(active_groups):
            active = [l for l in group["loras"] if l["active"]]
            lines.append(f"### {_stage_label(group['stage'])}")
            lines.append("")
            if index == last:
                # 末段用 4 列表格（旧脚本 parse() 只认这种），权重单值
                lines.append("| # | LoRA | 权重 | 本地 |")
                lines.append("|---|---|---:|---|")
                for row, lora in enumerate(active, 1):
                    local = lora.get("local")
                    mark = "✅" if local is True else "❌" if local is False else "未检测"
                    lines.append(f"| {row} | `{lora['name']}` | {_fmt_w(lora['model_weight'])} | {mark} |")
            else:
                for lora in active:
                    lines.append(f"- `{lora['name']}` {_fmt_w(lora['model_weight'])}")
            lines.append("")

    inactive = [lora for g in groups for lora in g["loras"] if not lora["active"]]
    if inactive:
        lines.append("## 未启用（不计入复制串）")
        lines.append("")
        for lora in inactive:
            lines.append(f"- `{lora['name']}` {_fmt_w(lora['model_weight'])}")
        lines.append("")

    lines.append("## 正向提示词")
    lines.append("")
    lines.append("```")
    lines.append(positive)
    lines.append("```")
    lines.append("")
    lines.append("## 负向提示词")
    lines.append("")
    lines.append("```")
    lines.append(negative)
    lines.append("```")
    lines.append("")
    lines.append("## 备注")
    lines.append("")
    note_line = _one_line(note)
    if note_line:
        lines.append(f"- **备注**：{note_line}")
    # diff 行顺序必须与 md 目标行一致：先 active 表格，再未启用小节；
    # 否则同名同 model 的 active/inactive diff 会互相错配。
    ordered_loras = [lora for g in groups for lora in g["loras"] if lora["active"]]
    ordered_loras += [lora for g in groups for lora in g["loras"] if not lora["active"]]
    diffs = [
        f"`{lora['name']}` 模型 {_fmt_w(lora['model_weight'])} / CLIP {_fmt_w(lora['clip_weight'])}"
        for lora in ordered_loras
        if abs(lora["model_weight"] - lora["clip_weight"]) > 1e-9
    ]
    # 隐藏的逐行 CLIP 映射：同名同 model 的重复行/active-inactive 混排时，
    # 只靠可见 diff 无法知道哪一行对应哪个 CLIP；解析时按 md 行序一一对应。
    if ordered_loras:
        clip_map = ",".join(_fmt_w(lora["clip_weight"]) for lora in ordered_loras)
        lines.append(f"<!-- intake-clip-map: {clip_map} -->")
    lines.append("- CLIP 权重差异：" + ("；".join(diffs) if diffs else "无"))
    lines.append(f"- **采样**：{_sampler_text(sampler)}")
    lines.append("")
    return "\n".join(lines)


def _write_style_image(lib_dir: Path, slug: str, src: Path) -> bool:
    try:
        from .thumbs import pillow_image  # 可选依赖；带 PYTHONPATH 错版本回退
        Image = pillow_image()
    except Exception:
        return False
    src = Path(src)
    if not src.is_file():
        return False
    dst = Path(lib_dir) / "images" / f"{slug}.jpg"
    tmp = None
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(src) as im:
            im.load()
            im.thumbnail((1280, 1280))
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            fd, tmp = tempfile.mkstemp(prefix=dst.name + ".", suffix=".tmp", dir=str(dst.parent))
            os.close(fd)
            im.save(tmp, "JPEG", quality=92)
            with open(tmp, "rb+") as fh:
                os.fsync(fh.fileno())
            _replace_with_retry(Path(tmp), dst)
            tmp = None
    except Exception:
        return False
    finally:
        if tmp is not None:
            with contextlib.suppress(OSError):
                Path(tmp).unlink()
    return True


def _free_md_path(lib_dir: Path, stem: str) -> Path:
    candidate = Path(lib_dir) / f"{stem}.md"
    index = 2
    while candidate.exists():
        candidate = Path(lib_dir) / f"{stem}-{index}.md"
        index += 1
    return candidate


def _update_style_image_refs(text: str, image_rel: str, src_sha1: str,
                             image_sha1: str, *, newline: str | None = None) -> str:
    """只改 md 的样图行与两个隐藏 hash 注释，保留正文/表格/备注。

    `newline` 缺省按原文件推断（CRLF 档案写回仍是 CRLF，不整份换成 LF）；
    围栏里的同形状行是提示词正文，删除/替换一律不碰。
    """
    raw = str(text or "")
    nl = newline or ("\r\n" if "\r\n" in raw else "\n")
    lines = raw.splitlines()
    fences = _fence_flags(lines)
    kept = [
        line for index, line in enumerate(lines)
        if fences[index]
        or (not _SRC_SHA1_RE.fullmatch(line.strip())
            and not _IMAGE_SHA1_RE.fullmatch(line.strip()))
    ]
    comments = []
    if src_sha1:
        comments.append(f"<!-- intake-src-sha1: {src_sha1} -->")
    if image_sha1:
        comments.append(f"<!-- intake-image-sha1: {image_sha1} -->")
    header = 1 if kept and kept[0].startswith("# ") else 0
    kept[header:header] = comments
    fences = _fence_flags(kept)
    image_line = f"- 示例图：{image_rel}"
    replaced = False
    for index, line in enumerate(kept):
        if fences[index]:
            continue
        if _IMAGE_LINE_RE.match(line):
            kept[index] = image_line
            replaced = True
            break
    if not replaced:
        insert_at = None
        for index, line in enumerate(kept):
            if fences[index]:
                continue
            if line.startswith("- **本地对照**") or line.startswith("- **置顶**"):
                insert_at = index + 1
        if insert_at is None:
            # 兜底插到标题/注释之后；若 header 本身落在围栏里（畸形档案），
            # 插到围栏之前，绝不把结构行写进提示词正文。
            base = min(header + len(comments) + 1, len(kept))
            first_fence = next((i for i, flag in enumerate(fences) if flag), None)
            insert_at = first_fence if first_fence is not None and first_fence < base else base
        kept.insert(insert_at, image_line)
    body = nl.join(kept).rstrip("\r\n")
    # 保留原文件末尾空行数（旧实现统一压成一个，畸形/手写档案会被改写形状）
    tail = raw[len(raw.rstrip("\r\n")):]
    return body + nl * tail.count("\n")


def _read_md_raw(path: Path) -> tuple[str, bool]:
    """读 md 并保留 BOM 信息：写回时 `_write_md_raw` 原样补回。"""
    raw = Path(path).read_bytes()
    has_bom = raw.startswith(_BOM)
    body = raw[len(_BOM):] if has_bom else raw
    return body.decode("utf-8", errors="replace"), has_bom


def _write_md_raw(path: Path, text: str, has_bom: bool) -> None:
    data = text.encode("utf-8")
    if has_bom:
        data = _BOM + data
    _backup(Path(path))
    _atomic_write_bytes(Path(path), data)


# --------------------------------------------------------------------------- #
# CLIP 逐行映射回填：旧档案没有 `intake-clip-map` 时的受控重建
# --------------------------------------------------------------------------- #

_DIFF_ANCHOR = "- CLIP 权重差异"


def _fmt_map(value) -> str:
    """`intake-clip-map` 的数值格式：定点小数、去尾零，保留原精度。

    `_fmt_w` 是给渲染用的两位小数格式；回填映射要跟旧档案的 diff 原值一致，
    量化会改变画风指纹。不能用 `%g`：`1e-05` / `1e+06` 这类科学计数法不在
    `_CLIP_MAP_RE` 的字符集里，写进去解析不到，二次回填会重复插行。
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "0"
    text = f"{number:.10f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0", "-") else text


def clip_map_candidate(text: str) -> tuple[str, str]:
    """推断可写回的 `intake-clip-map`：(映射串, 状态)。

    状态：
    - `has_map`：档案已有映射，什么都不做；
    - `no_diff`：没有 CLIP 差异行（或差异行为空），无需映射；
    - `ok`：每一条差异都能无歧义落到某一行 → 可以写回；
    - `ambiguous`：同名同 model 有多行、但只有部分行带 diff（无法知道是哪一行），
      或差异行指向 md 里解析不到的行 → 不猜、不改。

    无歧义的判据：按 `(名字, model 权重)` 分组后，差异条数必须为 0 或恰好等于
    该组行数——写档案时 diff 就是按行序生成的，条数对齐才能按行序一一对应。
    差异只可能来自含 `- CLIP 权重差异` 的行：没有该行即 `no_diff`。
    """
    raw = str(text or "")
    if _CLIP_MAP_RE.search(_structure_text(raw)):
        return "", "has_map"
    rows = _style_rows(raw)
    if not rows:
        return "", "no_diff"
    lines = raw.splitlines()
    fences = _fence_flags(lines)
    entries: list[tuple[str, str, str]] = []
    for index, line in enumerate(lines):
        if fences[index] or _DIFF_ANCHOR not in line:
            continue
        entries = _CLIP_DIFF_RE.findall(line)
        break
    if not entries:
        return "", "no_diff"
    buckets: dict[tuple, list[int]] = {}
    for pos, lora in enumerate(rows):
        key = (_lora_key(lora["name"]), round(float(lora["model_weight"]), 3))
        buckets.setdefault(key, []).append(pos)
    counts: dict[tuple, int] = {}
    for name, model_w, _clip in entries:
        key = (_lora_key(name), round(float(model_w), 3))
        counts[key] = counts.get(key, 0) + 1
    if set(counts) - set(buckets):
        return "", "ambiguous"
    for key, positions in buckets.items():
        found = counts.get(key, 0)
        if found not in (0, len(positions)):
            return "", "ambiguous"
    return ",".join(_fmt_map(lora["clip_weight"]) for lora in rows), "ok"


def backfill_clip_maps(lib_dirs: list[Path] | None, *, dry_run: bool = True) -> dict:
    """给旧画风档案补写 `<!-- intake-clip-map: ... -->`（受控重建）。

    默认 `dry_run=True` 只出报告；`False` 才落盘（写前 `backups/` 备份，保留
    BOM 与 CRLF）。有歧义的档案跳过并列进报告，不做猜测性写入。
    """
    report: dict = {"dry_run": bool(dry_run), "files": [], "written": 0, "skipped": {}}
    for lib_dir in lib_dirs or []:
        lib_dir = Path(lib_dir)
        try:
            files = sorted(lib_dir.glob("*.md"), key=lambda p: p.name.lower())
        except OSError:
            continue
        for path in files:
            if path.name in SKIP_MD or not path.is_file():
                continue
            try:
                text, has_bom = _read_md_raw(path)
            except OSError:
                continue
            clip_map, status = clip_map_candidate(text)
            row = {"file": str(path), "status": status, "clip_map": clip_map}
            if status == "ok" and not dry_run:
                nl = "\r\n" if "\r\n" in text else "\n"
                lines = text.splitlines()
                fences = _fence_flags(lines)
                anchor = None
                for index, line in enumerate(lines):
                    if not fences[index] and _DIFF_ANCHOR in line:
                        anchor = index
                        break
                if anchor is None:  # `clip_map_candidate` 已要求有 diff 行，理论不可达
                    row["status"] = status = "ambiguous"
                else:
                    lines.insert(anchor, f"<!-- intake-clip-map: {clip_map} -->")
                    new_text = nl.join(lines)
                    if text.endswith(("\n", "\r")):  # 保留原文件末尾换行
                        new_text += nl
                    _write_md_raw(path, new_text, has_bom)
                    report["written"] += 1
            report["files"].append(row)
            if status != "ok":
                report["skipped"][status] = report["skipped"].get(status, 0) + 1
    return report


def _import_style_impl(lib: dict, payload: dict, vault: Path | None = None, *,
                       cross_libs: list[dict] | None = None, allow_cross: bool = False) -> dict:
    lib_type = str((lib or {}).get("type") or "style-md")
    if lib_type != "style-md":
        raise CliError("bad_param", f"库类型不是 style-md：{lib_type}")
    payload = dict(payload or {})
    lib_dir = _library_path(lib, vault)

    slug = _sanitize(str(payload.get("slug") or "").strip() or "untitled")
    model = str(payload.get("model") or "").strip()
    source = str(payload.get("source") or "").strip()
    positive = str(payload.get("positive") or "").strip()
    negative = str(payload.get("negative") or "").strip()
    groups = _normalize_groups(payload.get("groups"))
    sampler = payload.get("sampler") if isinstance(payload.get("sampler"), dict) else {}
    title = _one_line(payload.get("title"))
    trigger = _one_line(payload.get("trigger"))
    note = _one_line(payload.get("note"))
    today = datetime.now().strftime("%Y-%m-%d")
    stem = f"{today}-{_sanitize(model or 'model')}-{slug}"
    thumb_src = str(payload.get("thumb_src") or "").strip()
    image_digest, image_size = _image_digest(thumb_src) if thumb_src else ("", 0)
    if cross_libs and not allow_cross:
        payload_key = _style_key_of_payload({
            "model": model,
            "positive": positive,
            "negative": negative,
            "groups": groups,
            "sampler": sampler,
            "trigger": trigger,
            "note": note,
        })
        match_keys = {"key": payload_key, "digest": image_digest}
        target_dup = find_cross_duplicate("style", match_keys, [lib])
        cross_dup = None
        if target_dup is None:
            cross_dup = find_cross_duplicate(
                "style", match_keys, cross_libs, exclude_path=lib_dir)
        if cross_dup is not None:
            return {
                "ok": True,
                "path": str(cross_dup.get("path") or ""),
                "title": title,
                "skipped": True,
                "updated": False,
                "image": str(cross_dup.get("image") or ""),
                "duplicate": True,
                "duplicate_of": str(cross_dup.get("path") or ""),
                "duplicate_library": {
                    "id": cross_dup.get("library_id") or "",
                    "name": cross_dup.get("library_name") or "",
                    "type": "style-md",
                },
                "matched": {"library": cross_dup.get("library_name") or "",
                            "match": cross_dup.get("match") or ""},
                "message": _cross_duplicate_message(cross_dup, "style"),
            }

    lib_dir.mkdir(parents=True, exist_ok=True)
    with _lib_lock(lib_dir):
        sampler_text = _sampler_text(sampler)
        # 先查正文：同一条画风换 slug/日期再导入也不该生成第二份档案
        body_dup = _find_style_duplicate(lib_dir, model, positive, negative, groups,
                                         sampler_text, trigger, note)
        if body_dup is not None:
            old_path = Path(body_dup["path"])
            old_text, old_bom = _read_md_raw(old_path)
            old_image = _md_image(old_text)
            _, old_img_hash = _style_hash_pair(old_text)
            current_hash = _stored_image_sha1(lib_dir, old_image)
            image_valid = bool(old_image) and (
                (current_hash == old_img_hash) if old_img_hash else bool(current_hash)
            )
            if not image_valid and thumb_src and Path(thumb_src).is_file():
                stem = _free_image_stem(lib_dir, slug)
                if _write_style_image(lib_dir, stem, Path(thumb_src)):
                    image_rel = f"images/{stem}.jpg"
                    stored_hash = _stored_image_sha1(lib_dir, image_rel)
                    updated_text = _update_style_image_refs(
                        old_text, image_rel, image_digest, stored_hash)
                    if updated_text != old_text:
                        _write_md_raw(old_path, updated_text, old_bom)
                    _record_source_image(lib_dir, "style", image_digest, image_rel)
                    return {
                        "ok": True,
                        "path": str(old_path),
                        "title": title,
                        "skipped": True,
                        "updated": True,
                        "image": image_rel,
                        "duplicate": True,
                        "duplicate_of": str(old_path),
                        "message": "画风正文已存在，已补上缺失/被覆盖的样图。",
                    }
            return {
                "ok": True,
                "path": str(old_path),
                "title": title,
                "skipped": True,
                "image": "" if not image_valid else old_image,
                "duplicate": True,
                "duplicate_of": str(old_path),
                "message": ("画风正文与库中已有档案完全一致，已跳过录入。"
                            if image_valid else
                            "画风正文已存在，但旧样图缺失/被覆盖；本次未带有效样图，未修复。"),
            }
        image_dup = _find_image_duplicate(lib_dir, "style", image_digest, image_size)
        if image_dup is None:
            image_dup = _find_style_source_duplicate(lib_dir, image_digest)
        if image_dup is not None:
            return {
                "ok": True,
                "path": str(image_dup.get("path") or ""),
                "title": title,
                "skipped": True,
                "image": str(image_dup.get("image") or ""),
                "duplicate": True,
                "duplicate_of": str(image_dup.get("path") or ""),
                "message": "画风库中已有完全相同的图片，已跳过录入。",
            }

        image_rel = ""
        image_stem = _free_image_stem(lib_dir, slug)
        if thumb_src and _write_style_image(lib_dir, image_stem, Path(thumb_src)):
            image_rel = f"images/{image_stem}.jpg"
        stored_image_hash = _stored_image_sha1(lib_dir, image_rel) if image_rel else ""
        text = _render_style_md(model, source, slug, today, positive, negative,
                                groups, sampler, image_rel, title=title,
                                trigger=trigger, note=note,
                                src_sha1=image_digest if image_rel else "",
                                image_sha1=stored_image_hash)
        # 内容摘要跨库稳定，切换索引后不会误用相同 ID 的另一张图。
        asset = str(payload.get('asset_sha256') or '')
        if re.fullmatch('[0-9a-f]{64}', asset):
            lines = text.splitlines(keepends=True)
            lines.insert(1, f'<!-- intake-asset-sha256: {asset} -->' + chr(10))
            text = ''.join(lines)
        md_path = lib_dir / f"{stem}.md"
        if md_path.is_file():
            if _read_text(md_path) == text:
                # 命中已有档案时也要把样图报回去，否则调用方/面板会误显示“无样图”
                existing_image = image_rel or _md_image(_read_text(md_path))
                return {"ok": True, "path": str(md_path), "title": title,
                        "skipped": True, "image": existing_image,
                        "duplicate": True, "duplicate_of": str(md_path),
                        "message": "画风正文与库中已有档案完全一致，已跳过录入。"}
            md_path = _free_md_path(lib_dir, stem)  # 不覆盖既有档案
        _atomic_write_text(md_path, text)
        _record_source_image(lib_dir, "style", image_digest, image_rel)
    return {"ok": True, "path": str(md_path), "title": title, "skipped": False,
            "image": image_rel, "duplicate": False, "message": ""}


def import_style(lib: dict, payload: dict, vault: Path | None = None, *,
                 cross_libs: list[dict] | None = None, allow_cross: bool = False) -> dict:
    """跨库判重 + 写入串行化：避免两个并发导入各写一份。"""
    with _CROSS_LOCK:
        return _import_style_impl(
            lib, payload, vault,
            cross_libs=cross_libs, allow_cross=allow_cross,
        )


# --------------------------------------------------------------------------- #
# 置顶 / 读 md
# --------------------------------------------------------------------------- #
#
# 结构行判定（header 块 / 围栏 / `## 备注` 节）只在这里实现一份：api.edit 的
# 单行编辑与本模块的 pin / read_md 共用，避免「写入碰围栏、读取认错来源」两套逻辑。

_BOM = b"\xef\xbb\xbf"
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_H2_RE = re.compile(r"^ {0,3}##(?!#)\s")
_TITLE_LINE_RE = re.compile(r"^#\s+")
_PIN_LINE_RE = re.compile(r"^-\s*\*\*置顶\*\*\s*[：:]")
_NOTE_LINE_RE = re.compile(r"^-\s*\*\*备注\*\*\s*[：:][ \t]*([^\r\n]*)")
_NOTE_HEAD_RE = re.compile(r"^ {0,3}##(?!#)\s*备注")


def _fence_flags(lines: list[str]) -> list[bool]:
    """每行是否属于 fenced code block（``` / ~~~ 的开关行与块内行都算）。

    代码块里可能出现 `# xxx` / `- **备注**：xxx` / `- **触发词**：xxx`，那是
    提示词正文；单行编辑只许碰正文之外的结构行，凡是 flags 为 True 的行一律跳过。
    """
    flags = [False] * len(lines)
    fence_char = ""
    fence_len = 0
    for index, current in enumerate(lines):
        match = _FENCE_RE.match(current)
        if fence_char:
            flags[index] = True
            if (
                match
                and match.group(1)[0] == fence_char
                and len(match.group(1)) >= fence_len
                and not match.group(2).strip()
            ):
                fence_char = ""
                fence_len = 0
            continue
        if match is None:
            continue
        marker, info = match.group(1), match.group(2)
        if marker[0] == "`" and "`" in info:
            continue  # CommonMark：反引号围栏的 info string 不允许再出现反引号
        fence_char = marker[0]
        fence_len = len(marker)
        flags[index] = True
    return flags


def _header_end(lines: list[str], fences: list[bool]) -> int:
    """头部块终点：第一个一级以下的 `## ` 标题行（围栏内不算）。"""
    for index, current in enumerate(lines):
        if not fences[index] and _H2_RE.match(current):
            return index
    return len(lines)


def _note_section(lines: list[str], fences: list[bool]) -> tuple[int | None, int]:
    """`## 备注` 节的 `(标题行号, 节尾行号)`；没有该节返回 `(None, len(lines))`。"""
    heading = None
    for index, current in enumerate(lines):
        if not fences[index] and _NOTE_HEAD_RE.match(current):
            heading = index
            break
    if heading is None:
        return None, len(lines)
    end = len(lines)
    for index in range(heading + 1, len(lines)):
        if not fences[index] and _H2_RE.match(lines[index]):
            end = index
            break
    return heading, end


def _replace_or_insert_pin(lines: list[str], line: str) -> None:
    """只在 header 块内替换「置顶」行；没有就在 header 块末尾插入，围栏内一律不动。"""
    fences = _fence_flags(lines)
    end = _header_end(lines, fences)
    for index in range(end):
        if not fences[index] and _PIN_LINE_RE.match(lines[index]):
            lines[index] = line
            return
    insert_at = end
    while insert_at > 0 and lines[insert_at - 1].strip() == "":
        insert_at -= 1
    lines.insert(insert_at, line)


def pin(md_path: Path, pinned: bool) -> dict:
    md_path = Path(md_path)
    vault = _active_vault()
    if vault is not None:
        resolved = resolve_within(vault, md_path)
        if resolved is None:
            raise CliError("bad_param", f"档案路径越出 vault：{md_path}")
        md_path = resolved
    if not md_path.is_file():
        # 允许只传文件名：在 vault 的库目录里找同名档案
        found = _find_md_by_name(md_path.name) if vault is not None else None
        if found is None:
            raise CliError("not_found", f"档案不存在：{md_path}")
        md_path = found
    flag = _as_bool(pinned, False)
    line = "- **置顶**：" + ("是" if flag else "否")
    with _lib_lock(md_path.parent):
        # 与 api.edit 同口径：BOM 只在读时剥离，写回时原样补上（pin 不许吞原文件 BOM）
        raw = md_path.read_bytes()
        has_bom = raw.startswith(_BOM)
        text = raw[len(_BOM):].decode("utf-8", errors="replace") if has_bom else raw.decode("utf-8", errors="replace")
        newline = "\r\n" if "\r\n" in text else "\n"
        lines = text.split(newline)
        _replace_or_insert_pin(lines, line)
        new_text = newline.join(lines)
        if new_text != text:
            data = new_text.encode("utf-8")
            if has_bom:
                data = _BOM + data
            _backup(md_path)
            _atomic_write_bytes(md_path, data)
    return {"file": str(md_path), "pinned": flag}


def _find_md_by_name(name: str) -> Path | None:
    vault = _ACTIVE_VAULT
    if vault is None:
        return None
    hits = sorted(p for p in vault.glob(f"libraries/*/{name}") if p.is_file())
    return hits[0] if len(hits) == 1 else None


def _md_sections(text: str, level: int) -> list[tuple[str, str]]:
    """`level` 级标题 → 正文；围栏内的同形状标题是提示词正文，不算小节。"""
    lines = str(text or "").splitlines()
    fences = _fence_flags(lines)
    text = "\n".join("" if fences[index] else line for index, line in enumerate(lines))
    head = re.compile(rf"(?m)^#{{{level}}}\s+(.+?)\s*$")
    higher = re.compile(rf"(?m)^#{{1,{level - 1}}}\s")
    marks = list(head.finditer(text))
    sections = []
    for index, mark in enumerate(marks):
        start = mark.end()
        end = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        cut = higher.search(text, start, end)
        if cut:
            end = cut.start()
        sections.append((mark.group(1), text[start:end]))
    return sections


def _parse_weight_cell(cell: str):
    cell = str(cell or "").strip()
    match = re.match(r"([+-]?\d+(?:\.\d+)?)\s*/\s*([+-]?\d+(?:\.\d+)?)", cell)
    if match:
        return float(match.group(1)), float(match.group(2))
    match = re.match(r"([+-]?\d+(?:\.\d+)?)", cell)
    if match:
        weight = float(match.group(1))
        return weight, weight
    return None


def _md_loras(text: str, active: bool = True) -> list[dict]:
    """LoRA 表格/列表行；围栏里的同形状行是提示词正文，跳过。"""
    loras = []
    lines = str(text or "").splitlines()
    fences = _fence_flags(lines)
    for index, line in enumerate(lines):
        if fences[index]:
            continue
        line = line.strip()
        match = re.match(r"\|\s*\d+\s*\|\s*`([^`]+)`[^|]*\|([^|]*)\|(.*)$", line)
        if match:
            name = match.group(1).strip()
            weights = _parse_weight_cell(match.group(2))
            rest = match.group(3)
            local = True if "✅" in rest else False if "❌" in rest else None
            if name and weights:
                loras.append({
                    "name": name,
                    "model_weight": weights[0],
                    "clip_weight": weights[1],
                    "active": active,
                    "local": local,
                })
            continue
        match = re.match(r"^-\s*`([^`]+)`\s*([+-]?\d+(?:\.\d+)?)\b", line)
        if match:
            name = match.group(1).strip()
            weight = float(match.group(2))
            if name:
                loras.append({
                    "name": name,
                    "model_weight": weight,
                    "clip_weight": weight,
                    "active": active,
                    "local": None,
                })
    return loras


def _lora_key(name) -> str:
    """画风签名的名字归一：basename、去 `.safetensors`、casefold。"""
    text = str(name or "").strip().replace("/", "\\").rsplit("\\", 1)[-1]
    return re.sub(r"\.safetensors$", "", text, flags=re.I).casefold()


def _drop_inactive_section(text: str) -> str:
    """剥掉 `## 未启用` 节（含标题行、到下一个 `## ` 为止），围栏内的行不动。

    只有老档案回退全文扫 LoRA 时才会用到；不剥的话未启用条目会被当成 active。
    """
    lines = text.splitlines()
    fences = _fence_flags(lines)
    kept = []
    skipping = False
    for index, line in enumerate(lines):
        if not fences[index] and _H2_RE.match(line):
            skipping = "未启用" in line
            if skipping:
                continue
        if not skipping:
            kept.append(line)
    return "\n".join(kept)


def _md_inactive_loras(text: str) -> list[dict]:
    """`## 未启用（不计入复制串）` 节里的 LoRA（active=False）。"""
    for title, body in _md_sections(text, 2):
        if "未启用" in title:
            return _md_loras(body, active=False)
    return []


def _stage_of_title(title: str) -> str:
    text = str(title or "").lower()
    if "moss" in text:
        return "moss"
    if "krea" in text or "k2" in text:
        return "krea"
    if "main" in text or "主体" in text:
        return "main"
    return _sanitize(str(title).replace("段", ""), "main")


def _guess_stage(model: str) -> str:
    text = str(model or "").upper()
    if "MOSS" in text:
        return "moss"
    if "KREA" in text or "K2" in text:
        return "krea"
    if "ANIMA" in text:
        return "anima"
    return "main"


_CLIP_DIFF_RE = re.compile(r"`([^`]+)`\s*模型\s*([+-]?\d+(?:\.\d+)?)\s*/\s*CLIP\s*([+-]?\d+(?:\.\d+)?)")
_CLIP_MAP_RE = re.compile(r"<!--\s*intake-clip-map:\s*([0-9.,+\- ]*)\s*-->", re.I)


def _apply_clip_diff(text: str, groups: list[dict],
                     extra_loras: list[dict] | None = None) -> None:
    """md 存单值权重，CLIP 差异在备注里；读回时补上，复制串才不丢件。

    `extra_loras` 用于未启用节：inactive 行也要恢复 CLIP 权重，否则正文指纹
    会把 clip=0.6 和 clip=0.8 当成同一条。

    隐藏注释与 `- CLIP 权重差异` 行都只认围栏外的行：提示词正文里出现同形状
    文本时（兼容格式）不能当结构数据用。
    """
    targets = [lora for group in groups for lora in group["loras"]]
    targets.extend(extra_loras or [])
    lines = str(text or "").splitlines()
    fences = _fence_flags(lines)
    map_match = _CLIP_MAP_RE.search(_structure_text(text))
    if map_match and targets:
        try:
            values = [float(part) for part in re.split(r"[, ]+", map_match.group(1).strip()) if part]
        except ValueError:
            values = []
        if len(values) == len(targets):
            for lora, value in zip(targets, values):
                lora["clip_weight"] = value
            return

    for index, line in enumerate(lines):
        if fences[index]:
            continue
        if "CLIP 权重差异" not in line:
            continue
        used = set()
        for name, model_w, clip_w in _CLIP_DIFF_RE.findall(line):
            # 旧 md 没有 clip map：保守地一行一 diff，避免覆盖全部同名行
            for pos, lora in enumerate(targets):
                if pos in used:
                    continue
                if lora["name"] == name and abs(lora["model_weight"] - float(model_w)) < 5e-3:
                    lora["clip_weight"] = float(clip_w)
                    used.add(pos)
                    break


def _md_groups(text: str) -> tuple[list[dict], list[dict]]:
    """读 md 的 LoRA 分组，同时返回完整 LoRA 列表（含未启用）。

    - `groups[].loras` 只含 active（显示 / 复制串用）；
    - `all_loras` 含 `## 未启用（不计入复制串）` 节里的条目（active=False），
      供 `style_signature` 计算「同一套 LoRA」——只改权重或启用状态不算换风格。

    老档案没有 `### xxx 段` 时回退全文扫；回退前先剥掉 `## 未启用` 节，
    否则未启用条目会被当成 active（N7）。
    """
    groups, _inactive, all_loras = _md_groups_detailed(text)
    return groups, all_loras


def _md_groups_detailed(text: str) -> tuple[list[dict], list[dict], list[dict]]:
    """`(groups, inactive, all_loras)`：inactive 已经过 `_apply_clip_diff`。

    `clipmap` 回填要按 md 行序写映射，必须拿到「补过 CLIP 的 inactive 行」；
    再调 `_md_inactive_loras` 重新解析会得到未补的 `clip_weight`（P1）。
    """
    groups = []
    for title, body in _md_sections(text, 3):
        if "段" not in title and not re.search(r"moss|krea|k2|main", title, re.I):
            continue
        loras = _md_loras(body)
        if loras:
            groups.append({"stage": _stage_of_title(title), "loras": loras})
    if not groups:
        loras = _md_loras(_drop_inactive_section(text))
        if loras:
            groups.append({"stage": _guess_stage(_md_model(text)), "loras": loras})
    inactive = _md_inactive_loras(text)
    _apply_clip_diff(text, groups, inactive)
    all_loras = []
    for group in groups:
        all_loras.extend(group["loras"])
    all_loras.extend(inactive)
    return groups, inactive, _canonical_lora_list(all_loras)


def _style_rows(text: str) -> list[dict]:
    """md 的 LoRA 行，按书写顺序：分段 active（md 序）→ 未启用（md 序）。

    `_render_style_md` 的 diff 行与 `intake-clip-map` 都按这个顺序生成；
    回填/解析必须用同一个顺序才能逐行对齐。inactive 行取自 `_md_groups_detailed`
    的同一份列表——已经补过 CLIP，不能重新解析（否则回填会写错未启用行的值）。
    """
    groups, inactive, _all_loras = _md_groups_detailed(text)
    return [lora for group in groups for lora in group["loras"]] + inactive


def _md_model(text: str) -> str:
    match = re.search(r"\*\*(?:底模|模型)\*\*\s*[：:]\s*\*\*(.+?)\*\*", text)
    if match:
        return match.group(1).strip()
    match = re.search(r"(?m)^-\s*\*\*(?:底模|模型)\*\*\s*[：:]\s*(.+)$", text)
    return match.group(1).strip() if match else ""


_PIN_VALUE_RE = re.compile(r"\*\*置顶\*\*\s*[：:]\s*(是|true|yes|1|否|false|no|0)", re.I)


def _md_pinned(text: str) -> bool:
    """置顶只看 header 块（首个 `## ` 之前、围栏外）。

    提示词正文里可能出现同形状的 `- **置顶**：是`，那是正文不是元数据；全文件
    `re.search` 会被它带偏（header 没置顶行时误判成已置顶），所以这里按行扫描
    header 块，命中第一条即返回。
    """
    lines = text.splitlines()
    fences = _fence_flags(lines)
    end = _header_end(lines, fences)
    for index in range(end):
        if fences[index]:
            continue
        match = _PIN_VALUE_RE.search(lines[index])
        if match:
            return match.group(1).lower() in ("是", "true", "yes", "1")
    return False


def _md_block(text: str, heading: str) -> str:
    pattern = rf"(?m)^##[^\n]*{re.escape(heading)}[^\n]*(?:\r?\n)+\s*```[^\n]*\r?\n(.*?)```"
    match = re.search(pattern, text, re.S)
    if not match:
        return ""
    return match.group(1).strip().replace("\r\n", "\n")


def _clean_path_value(value: str) -> str:
    text = str(value or "").strip().strip("`'\"“”")
    return text.rstrip("。，,；;、 ").strip("`'\"“”")


def _md_image(text: str) -> str:
    """`- 示例图：<相对路径>`；围栏内的同形状行是正文，不算。"""
    match = re.search(r"(?m)^-\s*(?:\*\*)?示例图(?:\*\*)?\s*[：:]\s*(.*)$",
                      _structure_text(text))
    return _clean_path_value(match.group(1)) if match else ""


def _md_title(text: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return ""


def _md_trigger(text: str) -> str:
    """`- **触发词**：<文本>` 的值；编辑表单回填用。

    行尾不用 `$`：CRLF 文本里 `[^\\r\\n]*` 停在 `\\r` 前，`$` 只认 `\\n`。
    """
    match = re.search(r"(?m)^-\s*\*\*触发词\*\*\s*[：:][ \t]*([^\r\n]*)", text)
    return match.group(1).strip() if match else ""


def _md_note(text: str) -> str:
    """备注值：按优先级遍历所有候选，返回第一个非空值（G4'-FIX-4）。

    候选顺序（每一级都在围栏外取，每条规则取最后一条非空值）：

    1. `## 备注` 节内（标题行之后、下一个 `## ` 之前）的 `- **备注**：` 行；
    2. 没有该节、或节内没有非空值 → 回退 header 块（首个 `## ` 之前、围栏外）
       的 `- **备注**：` 旧行；
    3. 两处都没有非空值 → `""`。

    第 1 级为空必须继续往第 2 级走：节存在但节内只有 `- CLIP 权重差异` /
    `- **采样**` 这类行时，老档案的备注仍留在 header 里。曾经的实现在「找到节」
    时就 `return`，于是 `read_md().note == ""`；UI 的 saveEdit 每次提交
    title / trigger / pinned / note 四个字段，用户只改标题保存时就用空串覆盖
    header 旧值——旧值被抹掉（`api._apply_note` 删 header 行 + 节内写空）。

    读侧有这两级回退，写侧 `api._apply_note` 的迁移才不会丢值：UI 会把 header
    旧值回填进表单、随四字段一起提交；`_apply_note` 删除 header 旧行、把同一个
    值写进 `## 备注` 节，之后再读走第 1 级。有节且节内有值时 header 旧行只是
    残留，读侧优先返回节内值。
    """
    lines = text.splitlines()
    fences = _fence_flags(lines)

    # 1) `## 备注` 节内、围栏外的 `- **备注**：` 行：取最后一条非空值。
    heading, end = _note_section(lines, fences)
    if heading is not None:
        value = ""
        for index in range(heading + 1, end):
            if fences[index]:
                continue
            match = _NOTE_LINE_RE.match(lines[index])
            if match:
                current = match.group(1).strip()
                if current:
                    value = current
        if value:
            return value

    # 2) header 块（首个 `## ` 之前、围栏外）的旧行：同样取最后一条非空值。
    header_end = _header_end(lines, fences)
    if heading is not None:  # `##备注` 这类无空格标题：节首也算 header 的终点
        header_end = min(header_end, heading)
    value = ""
    for index in range(header_end):
        if fences[index]:
            continue
        match = _NOTE_LINE_RE.match(lines[index])
        if match:
            current = match.group(1).strip()
            if current:
                value = current

    # 3) 两处都没有非空值。
    return value


def read_md(md_path: Path) -> dict:
    md_path = Path(md_path)
    text = _read_text(md_path)
    # `_md_groups` 已把 CLIP diff（含 hidden clip map）应用到 groups/all_loras；
    # 这里不能再调用一次，否则只有 active groups 作为 targets 会与全量 map 错位。
    groups, all_loras = _md_groups(text)
    linked = re.search(r'^<!-- intake-asset-sha256: ([0-9a-f]{64}) -->$',
                       _structure_text(text, header_only=True), re.M)
    return {
        'asset_sha256': linked[1] if linked else '',
        "title": _md_title(text) or md_path.stem,
        "model": _md_model(text),
        "pinned": _md_pinned(text),
        "trigger": _md_trigger(text),
        "note": _md_note(text),
        "groups": groups,
        "all_loras": all_loras,
        "positive": _md_block(text, "正向提示词"),
        "negative": _md_block(text, "负向提示词"),
        "image": _md_image(text),
    }


def style_signature(item) -> str:
    """画风签名：LoRA 名字集合（basename、去 .safetensors、casefold）。

    用 `all_loras`（**含未启用**）算：同一套 LoRA 只改权重、顺序或启用状态仍算
    同一风格；调用方没带 `all_loras` 时退回 groups 的 active 列表。
    没有任何 LoRA 的档案返回 `""`，不参与去重。
    """
    loras = item.get("all_loras")
    if not isinstance(loras, list) or not loras:
        loras = [l for g in item.get("groups", []) for l in g.get("loras", [])]
    names = {_lora_key(l.get("name")) for l in loras}
    names.discard("")
    return hashlib.sha1("|".join(sorted(names)).encode()).hexdigest() if names else ""


# --------------------------------------------------------------------------- #
# 扫描 / 索引
# --------------------------------------------------------------------------- #

def _sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _rel_posix(path: Path, root: Path) -> str:
    try:
        return Path(path).relative_to(root).as_posix()
    except ValueError:
        return Path(path).name


def _resolve_style_image(vault: Path, lib_dir: Path, relative: str) -> Path | None:
    """`image` 字段 → 真实文件：先所属库目录，再退到 vault/libraries/* 的其它库。"""
    if not relative:
        return None
    candidate = resolve_within(lib_dir, relative)
    if candidate is not None and candidate.is_file():
        return candidate
    try:
        children = sorted((Path(vault) / "libraries").iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return None
    for child in children:
        if not child.is_dir() or child == Path(lib_dir):
            continue
        candidate = resolve_within(child, relative)
        if candidate is not None and candidate.is_file():
            return candidate
    return None


def _thumb_encoder(thumbs, state):
    if thumbs is None or state is None:
        return False
    try:
        thumbs.pillow_image()
        return True
    except Exception:  # noqa: BLE001 - 缺 Pillow 时列表仍可用
        return False


def _style_item(md_path: Path, lib: dict, lib_dir: Path, vault: Path, *,
                state: Path | None, token: str, thumbs, style_index: dict,
                can_encode: bool, with_thumbs: bool) -> dict | None:
    try:
        info = _cached_md_info(md_path)
    except OSError:
        return None
    groups = []
    for group in info["groups"]:
        active = [l for l in group["loras"] if l.get("active", True)]
        if not active:
            continue
        groups.append({
            "stage": group["stage"],
            "loras": [
                {
                    "name": l["name"],
                    "model_weight": l["model_weight"],
                    "clip_weight": l["clip_weight"],
                }
                for l in active
            ],
            "loras_text": " ".join(
                f"<lora:{l['name']}:{_fmt_w(l['model_weight'])}:{_fmt_w(l['clip_weight'])}>"
                for l in active
            ),
            "loras_rows": "\n".join(
                f"{l['name']}:{_fmt_w(l['model_weight'])}:{_fmt_w(l['clip_weight'])}"
                for l in active
            ),
        })
    image = info.get("image") or ""
    sha1 = ""
    image_path = _resolve_style_image(vault, lib_dir, image)
    if image_path is not None:
        sha1 = _cached_sha1(image_path)
    if not image and not info.get("asset_sha256"):
        # md 没写「示例图」：用 style-index.json 按 md 文件名回填（F2）
        entry = style_index.get(md_path.name)
        if isinstance(entry, dict):
            image = str(entry.get("image") or "")
            sha1 = str(entry.get("sha1") or "").strip().lower()
        image_path = _resolve_style_image(vault, lib_dir, image)
        if image_path is not None:
            sha1 = _cached_sha1(image_path) or sha1
    if image_path is not None and sha1:
        with _STYLE_CACHE_LOCK:
            if len(_STYLE_IMAGE_BY_SHA1) >= _STYLE_CACHE_LIMIT:
                _STYLE_IMAGE_BY_SHA1.clear()
            _STYLE_IMAGE_BY_SHA1[sha1] = str(image_path)
    item = {
        "file": md_path.name,
        "path": _rel_posix(md_path, vault),
        "library_id": str(lib.get("id") or ""),
        "library_name": str(lib.get("name") or lib.get("id") or ""),
        "library_type": "style-md",
        "external": bool(lib.get("external")),
        "title": info["title"],
        "model": info["model"],
        "trigger": info.get("trigger") or "",
        "note": info.get("note") or "",
        "groups": groups,
        "all_loras": [
            {
                "name": l["name"],
                "model_weight": l["model_weight"],
                "clip_weight": l["clip_weight"],
                "active": bool(l.get("active", True)),
                "local": l.get("local") if isinstance(l.get("local"), bool) else None,
            }
            for l in info.get("all_loras") or []
        ],
        "positive": info["positive"],
        "negative": info["negative"],
        "pinned": bool(info["pinned"]),
        "image": image,
        "sha1": sha1,
        "thumb_url": "",
    }
    try:
        item["mtime"] = float(md_path.stat().st_mtime)
    except OSError:
        item["mtime"] = 0.0
    if with_thumbs and thumbs is not None and state is not None:
        try:
            if image_path is not None and sha1:
                # 懒缩略图：有缓存直接指向；没有缓存也返回 URL，由 /thumb 按需编码。
                cached_thumb = thumbs.thumb_path(Path(state), sha1).is_file()
                if cached_thumb or can_encode:
                    item["thumb_url"] = thumbs.thumb_url(sha1, token)
            elif info.get('asset_sha256'):
                item['thumb_url'] = '/api/intake/thumb?h=' + info['asset_sha256']
            elif sha1 and thumbs.thumb_path(Path(state), sha1).is_file():
                # 图不在盘上但索引里的缩略图已生成：仍给可取回的 URL
                item["thumb_url"] = thumbs.thumb_url(sha1, token)
        except Exception:
            pass
    return item


def style_item_for_path(vault: Path, lib: dict, md_path: Path, *, state: Path | None = None,
                        token: str = "", with_thumbs: bool = False) -> dict | None:
    """单条画风投影（style-check 等单文件场景用，不扫全库）。"""
    vault = Path(vault)
    _bind_vault(vault)
    if not isinstance(lib, dict) or md_path.name in SKIP_MD:
        return None
    try:
        lib_dir = _resolve_lib(lib, vault)
    except CliError:
        return None
    thumbs = None
    if with_thumbs and state is not None:
        try:
            from . import thumbs as thumbs_mod
            thumbs = thumbs_mod
        except Exception:
            thumbs = None
    can_encode = _thumb_encoder(thumbs, state) if thumbs is not None else False
    style_index = load_style_index(state) if state is not None else {}
    return _style_item(md_path, lib, lib_dir, vault, state=state, token=token,
                       thumbs=thumbs, style_index=style_index,
                       can_encode=can_encode, with_thumbs=with_thumbs)


def list_styles(vault: Path, registry: list[dict], *, state: Path | None = None,
                token: str = "") -> list[dict]:
    vault = Path(vault)
    _bind_vault(vault)
    thumbs = None
    if state is not None:
        try:
            from . import thumbs as thumbs_mod  # 缩略图是可选项，缺失也不影响列表
            thumbs = thumbs_mod
        except Exception:
            thumbs = None
    can_encode = _thumb_encoder(thumbs, state)
    # backfill 的产物：md 名 → {image, sha1}；只在 md 自己没写「示例图」时兜底
    style_index = load_style_index(state) if state is not None else {}

    items: list[dict] = []
    for lib in registry or []:
        if not isinstance(lib, dict) or str(lib.get("type") or "") != "style-md":
            continue
        if lib.get("enabled") is False:
            continue
        try:
            lib_dir = _resolve_lib(lib, vault)
        except CliError:
            continue
        if not lib_dir.is_dir():
            continue
        for md_path in sorted(lib_dir.glob("*.md"), key=lambda p: p.name):
            if md_path.name in SKIP_MD:
                continue
            item = _style_item(md_path, lib, lib_dir, vault, state=state, token=token,
                               thumbs=thumbs, style_index=style_index,
                               can_encode=can_encode, with_thumbs=True)
            if item is not None:
                items.append(item)
    items.sort(key=lambda it: it["file"], reverse=True)
    items.sort(key=lambda it: 0 if it["pinned"] else 1)
    return items


def load_style_index(state: Path) -> dict:
    path = Path(state_root(state)) / "style-index.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(_read_text(path))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def save_style_index(state: Path, index: dict) -> None:
    path = Path(state_root(state)) / "style-index.json"
    _atomic_write_text(path, _json_text(index if isinstance(index, dict) else {}))
