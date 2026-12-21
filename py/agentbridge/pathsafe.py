"""路径包含性校验：所有"用户可指定路径"的入口都走这里。

三个坑必须一起防：

1. `str.startswith` 前缀判断会把 `output_bak/` 当成 `output/` 的子目录；
2. Windows 默认不区分目录名大小写；
3. 相对路径里的 `..` 必须先 resolve 再比较，否则 `a/../../etc` 能越界。

`Path.is_relative_to` 在 3.9+ 才有，本项目的部署基线是 3.9，所以直接用。
"""
from __future__ import annotations

import os
import stat
from pathlib import Path


SENSITIVE_DIR_NAMES = frozenset({".state", ".ssh", ".git"})
SENSITIVE_FILE_NAMES = frozenset({
    "config.json", "config.local.json", "security.json", "credentials.json",
    ".env", "id_rsa", "id_ed25519",
})
SENSITIVE_SUFFIXES = (".pem", ".key", ".pfx", ".p12")


def is_reparse_info(info) -> bool:
    if stat.S_ISLNK(getattr(info, "st_mode", 0)):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & 0x400)  # reparse point / junction


def _norm(p: Path) -> Path | None:
    """绝对化 + 解掉符号链接；OSError/ValueError（含 NUL、环）返回 None。"""
    try:
        return Path(os.path.realpath(str(p)))
    except (OSError, ValueError):
        return None


def _reject_ads(text: str) -> bool:
    """NUL 或 Windows 冒号流名（盘符后的 ':') 一律拒绝。"""
    if "\x00" in text:
        return True
    if os.name == "nt":
        tail = text[2:] if len(text) >= 2 and text[1] == ":" else text
        if ":" in tail:
            return True
    return False


def is_sensitive_path(path: Path | str, *, allow_state: bool = False) -> bool:
    """敏感目录/凭据文件名黑名单（按真实路径大小写不敏感）。"""
    norm = _norm(Path(path))
    if norm is None:
        return True
    parts = {part.lower() for part in norm.parts}
    blocked = SENSITIVE_DIR_NAMES - ({".state"} if allow_state else set())
    if parts & blocked:
        return True
    name = norm.name.lower()
    return name in SENSITIVE_FILE_NAMES or name.endswith(SENSITIVE_SUFFIXES)


def resolve_within(root: Path | str, raw: str | Path) -> Path | None:
    """把 `raw` 解析成绝对路径；只要最终落点不在 `root` 内就返回 None。

    `raw` 是相对路径时按 `root` 解析 —— 这正是 Web 路由要的行为。
    解析失败、NUL、ADS 或符号链接异常一律返回 None（fail-closed）。
    """
    text = str(raw)
    if _reject_ads(text):
        return None
    root_n = _norm(Path(root))
    if root_n is None:
        return None
    try:
        cand = Path(text)
    except (TypeError, ValueError):
        return None
    if not cand.is_absolute():
        cand = root_n / cand
    target = _norm(cand)
    if target is None:
        return None
    try:
        if target == root_n or target.is_relative_to(root_n):
            return target
    except ValueError:  # pragma: no cover - 不同盘符
        return None
    return None


def is_within(root: Path | str, target: Path | str) -> bool:
    return resolve_within(root, target) is not None


def safe_local_file(raw: object, *, max_bytes: int | None = None, allow_state: bool = False) -> Path | None:
    """校验本机读取路径：常规文件、无 symlink/junction、非敏感配置/凭据。"""
    try:
        text = str(raw or "").strip()
    except Exception:  # noqa: BLE001
        return None
    if not text or _reject_ads(text) or len(text) > 4096:
        return None
    try:
        path = Path(text)
        if not path.is_absolute():
            path = Path.cwd() / path
        info = path.lstat()
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(info.st_mode) or is_reparse_info(info):
        return None
    if max_bytes is not None and (info.st_size <= 0 or info.st_size > max_bytes):
        return None
    norm = _norm(path)
    if norm is None or norm != _norm(path):
        return None
    if is_sensitive_path(norm, allow_state=allow_state):
        return None
    return norm
