"""库适配器基础层：路径解析、锁、原子写、备份与通用设置绑定（由 libraries 门面重导出）。"""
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


RETRY_DELAYS = (0.05, 0.2, 0.5)

SKIP_MD = ("README.md", "_template.md")

_ACTIVE_VAULT: Path | None = None

_ACTIVE_SETTINGS: dict = {}

_LOCK_GUARD = threading.Lock()

_THREAD_LOCKS: dict[str, threading.Lock] = {}

_CROSS_LOCK = threading.RLock()

def _registry_mutation(fn):
    """注册表读-改-写串行化（进程内 RLock + 跨进程文件锁）。"""
    @functools.wraps(fn)
    def wrapper(reg_path, *args, **kwargs):
        with _CROSS_LOCK:
            with _lib_lock(Path(reg_path)):
                return fn(reg_path, *args, **kwargs)
    return wrapper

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

def _io_path(path: Path, reserve: int = 0) -> Path:
    """Use a verbatim drive path only after resolving the library boundary."""
    p = Path(path)
    if os.name == "nt" and p.is_absolute() and len(p.drive) == 2:
        if len(str(p).encode("utf-16-le", "surrogatepass")) // 2 + reserve >= 260:
            return Path("\\\\?\\" + os.path.normpath(str(p)))
    return p

def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target = _io_path(target, 24)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ab-", suffix=".tmp", dir=str(target.parent))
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
            else:
                import fcntl

                fd = os.open(str(lock_file), os.O_RDWR | os.O_CREAT, 0o600)
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            if fd is not None:
                if os.name == "nt":
                    import msvcrt

                    with contextlib.suppress(OSError):
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    with contextlib.suppress(OSError):
                        fcntl.flock(fd, fcntl.LOCK_UN)
                with contextlib.suppress(OSError):
                    os.close(fd)

def _backup(target: Path) -> Path | None:
    target = _io_path(target, 40)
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
    return _io_path(_resolve_lib(lib, vault if vault is not None else _active_vault()), 140)

def _write_style_image(lib_dir: Path, slug: str, src: Path) -> bool:
    try:
        from .thumbs import pillow_image  # 可选依赖；带 PYTHONPATH 错版本回退
        Image = pillow_image()
    except Exception:
        return False
    src = Path(src)
    if not src.is_file():
        return False
    dst = _io_path(Path(lib_dir) / "images" / f"{slug}.jpg", 24)
    tmp = None
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(src) as im:
            im.load()
            im.thumbnail((1280, 1280))
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            fd, tmp = tempfile.mkstemp(prefix=".ab-", suffix=".tmp", dir=str(dst.parent))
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

def _sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()
