"""配置加载与路径解析。

`config.json` 里只有 `comfy_dir` 是必填项，`output_dir` / `input_dir` /
`comfy_lora_dir` 留空就从它派生。写盘一律原子替换。

数据目录优先级（2026-11-03 起）：

1. 环境变量 `AGENT_BRIDGE_HOME`（显式指定，配置和 `.state/` 都放这里）；
2. 项目目录（可写时，保持旧行为）；
3. `%LOCALAPPDATA%\\agent-bridge`（装在只读目录 / Program Files 时的回退）。

这样解压到只读位置也能跑，多实例也能靠 `AGENT_BRIDGE_HOME` 分开。
"""

from __future__ import annotations

import json
import copy
from .filelock import FileLock
import os
import tempfile
import threading
from pathlib import Path

# py/agentbridge/config.py -> py/agentbridge -> py -> <project>
# 普通 pip 安装时源码在 site-packages 里，用 AGENT_BRIDGE_ROOT 指回项目目录
ROOT = Path(os.environ.get("AGENT_BRIDGE_ROOT") or Path(__file__).resolve().parents[2]).resolve()

DEFAULTS: dict = {
    "comfy_url": "http://127.0.0.1:8188",
    "comfy_dir": "",
    "output_dir": "",
    "input_dir": "",
    "comfy_lora_dir": "",
    "comfy_start_bat": "",
    "comfy_python": "",
    "skill_dirs": [],
    "client_id": "agent-bridge",
    "timeout_sec": 900,
    "poll_interval_sec": 2.0,
    # 生成时实时预览方法（写入 ComfyUI extra_data.preview_method）
    "preview_method": "latent2rgb",
    # Web UI
    # 默认只监听本机；手机访问要显式改成 0.0.0.0 或本机局域网 IP。
    "web_host": "127.0.0.1",
    "web_port": 8196,
    # 允许访问面板的来源网段（客户端 IP 必须命中；回环永远放行）
    "web_allowed_cidrs": [
        "127.0.0.0/8",
        "::1/128",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "fc00::/7",
        "fe80::/10",
    ],
    # 把 web_host 绑到公网 IP 字面量时必须显式写成 true
    "web_allow_public": False,
    # 本机回环 + Host 回环时自动登录为 admin；LAN/反代仍需 token
    "local_auto_login": True,
    "token": "",
    # 出图完成但暂时没图时的宽限秒数（慢机器 / 大图）
    "image_grace_sec": 10,
    # 任务记忆：记录最近入队任务参数，ComfyUI 关闭后可一键重跑未完成任务
    "queue_memory_enabled": True,
    # 运行时数据目录（留空 = 自动选）
    "data_dir": "",
    "disabled_plugins": [],
}

_DERIVED = {
    "output_dir": ("output",),
    "input_dir": ("input",),
    "comfy_lora_dir": ("models", "loras"),
}

_cache: dict | None = None
# `--config <file>` 生效后，后续 save() 也写到这个文件
_active_path: Path | None = None
_data_root: Path | None = None
_LOCK = threading.RLock()


def _expand(raw: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(str(raw)))).resolve()


def _writable(d: Path) -> bool:
    try:
        d.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".agent-bridge-write-probe-", dir=str(d))
        os.close(fd)
        os.unlink(name)
        return True
    except OSError:
        return False


def data_root() -> Path:
    """运行时数据根目录：env 指定 > 项目目录 > LOCALAPPDATA 回退。"""
    global _data_root
    if _data_root is not None:
        return _data_root

    env = str(os.environ.get("AGENT_BRIDGE_HOME") or "").strip()
    if env:
        d = _expand(env)
        d.mkdir(parents=True, exist_ok=True)
        _data_root = d
        return d

    if _writable(ROOT):
        _data_root = ROOT
        return ROOT

    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    d = Path(base) / "agent-bridge"
    d.mkdir(parents=True, exist_ok=True)
    _data_root = d
    return d


def _default_config_path() -> Path:
    # 配置跟着数据根走；显式 config.json 存在时优先用项目里那份（兼容旧部署）
    root = data_root()
    return root / "config.json"


CONFIG_PATH = _default_config_path()


def load(path: str | Path | None = None) -> dict:
    """读取配置。`path` 非空时同时把它记为本次进程的配置源。

    返回深拷贝，调用方修改结果不会污染进程缓存；缓存读写受 `_LOCK` 保护。
    """
    global _cache, _active_path
    with _LOCK:
        if path is None and _cache is not None:
            return copy.deepcopy(_cache)

        cfg = copy.deepcopy(DEFAULTS)
        p = Path(path) if path else (_active_path or CONFIG_PATH)
        if p.exists():
            with p.open(encoding="utf-8-sig") as fh:
                user = json.load(fh)
            if isinstance(user, dict):
                cfg.update({k: v for k, v in user.items() if v is not None})
        cfg["_config_path"] = str(p)
        cfg["_root"] = str(ROOT)

        if path is not None:
            _active_path = p
        _cache = cfg
        return copy.deepcopy(cfg)


def get(key: str, fallback=None):
    return load().get(key, fallback)


def path(key: str) -> Path | None:
    """解析某一项路径；空值且能派生时用 comfy_dir 拼出来。"""
    raw = str(load().get(key) or "").strip()
    if raw:
        return _expand(raw)

    base = str(load().get("comfy_dir") or "").strip()
    if base and key in _DERIVED:
        return _expand(base).joinpath(*_DERIVED[key])
    return None


def output_dir() -> Path:
    p = path("output_dir")
    return p if p else Path.cwd() / "output"


def input_dir() -> Path:
    p = path("input_dir")
    return p if p else Path.cwd() / "input"


def lora_dir() -> Path | None:
    return path("comfy_lora_dir")


def skill_dirs() -> list[Path]:
    raw = load().get("skill_dirs") or []
    if isinstance(raw, str):
        raw = [raw]
    return [_expand(x) for x in raw if str(x).strip()]


def state_dir(sub: str = "") -> Path:
    """运行时数据目录（收藏 / 批次 / 预设 / 日志 / 回收站）。"""
    explicit = str(load().get("data_dir") or "").strip()
    base = _expand(explicit) if explicit else data_root()
    d = (base / ".state" / sub) if sub else (base / ".state")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write_lock(path: Path) -> FileLock:
    # Always take _LOCK before the file lock. Keep the lock file across writes.
    return FileLock(path.with_name(path.name + ".lock"), required=True)


def _write_locked(p: Path, data: dict) -> None:
    clean = {k: v for k, v in data.items() if not k.startswith("_")}
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(clean, ensure_ascii=False, indent=2))
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def save(data: dict, path: str | Path | None = None) -> Path:
    """原子写配置（先写同目录 .tmp 再 os.replace）。"""
    global _cache
    with _LOCK:
        p = Path(path) if path else (_active_path or CONFIG_PATH)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            # 项目目录不可写 → 落到数据目录
            p = data_root() / "config.json"
            p.parent.mkdir(parents=True, exist_ok=True)
        with _write_lock(p):
            _write_locked(p, data)
        _cache = None
        return p


def update(mutate, path: str | Path | None = None) -> Path:
    """在配置锁内读取最新文件 → mutate(cfg) → 原子写回，避免并发保存互相覆盖。"""
    global _cache
    with _LOCK:
        p = Path(path) if path else (_active_path or CONFIG_PATH)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            p = data_root() / "config.json"
            p.parent.mkdir(parents=True, exist_ok=True)
        with _write_lock(p):
            cfg = copy.deepcopy(DEFAULTS)
            if p.exists():
                with p.open(encoding="utf-8-sig") as fh:
                    user = json.load(fh)
                if isinstance(user, dict):
                    cfg.update({k: v for k, v in user.items() if v is not None})
            mutate(cfg)
            _write_locked(p, cfg)
        _cache = None
        return p
