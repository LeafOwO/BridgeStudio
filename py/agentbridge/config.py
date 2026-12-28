"""配置加载与路径解析。

`config.json` 里只有 `comfy_dir` 是必填项，`output_dir` / `input_dir` /
`comfy_lora_dir` 留空就从它派生。写盘一律原子替换。

多实例（K-01）：`config.json` 保存 `instances`（每组含 comfy_url / comfy_dir /
output_dir / input_dir / comfy_lora_dir / comfy_start_bat / comfy_python /
extra_model_dirs / ssh / remote / name 等）与 `active_instance`。旧版本只有顶层
单组字段；读取时自动迁移成 `default` 实例并在顶层保留当前实例的兼容投影，
因此只认识旧字段的插件无需改动。非默认实例的 `.state` 数据自动隔离到
`.state/instances/<id>/`，默认实例保持原路径不变。

数据目录优先级（2026-11-03 起）：

1. 环境变量 `AGENT_BRIDGE_HOME`（显式指定，配置和 `.state/` 都放这里）；
2. 项目目录（可写时，保持旧行为）；
3. `%LOCALAPPDATA%\\agent-bridge`（装在只读目录 / Program Files 时的回退）。
"""

from __future__ import annotations

import json
import copy
import re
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
    # 多实例配置（K-01）：instances 为空时由顶层旧字段生成 default 实例。
    "instances": [],
    "active_instance": "default",
    # 共享只读模型目录（K-22）；只读扫描，不参与移动/删除。
    "shared_model_dirs": [],
    # 模型下载队列（K-05）
    "download_dirs": [],
    "download_max_concurrent": 2,
    # Git 镜像加速（K-04）
    "git_mirror": {
        "enabled": False,
        "github_prefix": "",
        "raw_prefix": "",
        "fallback_to_origin": True,
        "rules": [],
    },
    # 允许非回环 ComfyUI 地址（K-17，默认关闭；实例也可单独 remote: true）
    "allow_remote_comfy": False,
    # 顶栏硬件监控偏好（K-06）
    "health_badge": {"enabled": True, "pinned_gpu": 0, "warn_percent": 90},
    # 启动参数白名单（K-02；只保存用户确认过的参数，不改启动脚本）
    "comfy_extra_args": [],
    # 可选：跳过依赖准备（K-02；不自动装包，只是提示与体检不阻塞启动）
    "skip_dependency_prep": False,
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

# 旧版顶层字段（保持兼容投影）
LEGACY_KEYS = ("comfy_url", "comfy_dir", "output_dir", "input_dir",
               "comfy_lora_dir", "comfy_start_bat", "comfy_python")
# 实例字段（每实例独立）
INSTANCE_FIELDS = LEGACY_KEYS + ("extra_model_dirs", "ssh", "remote")
_INSTANCE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}\Z")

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


def _clean_instance(raw: dict, fallback_id: str) -> dict:
    iid = raw.get("id")
    if not isinstance(iid, str) or not _INSTANCE_ID.match(iid):
        iid = fallback_id
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        name = "默认实例" if iid == "default" else iid
    out = {
        "id": iid,
        "name": name.strip()[:60],
        "comfy_url": raw.get("comfy_url") if isinstance(raw.get("comfy_url"), str) and raw.get("comfy_url").strip()
        else DEFAULTS["comfy_url"],
    }
    for key in LEGACY_KEYS[1:]:
        value = raw.get(key)
        out[key] = value if isinstance(value, str) else ""
    extra = raw.get("extra_model_dirs")
    out["extra_model_dirs"] = [str(x) for x in extra if isinstance(x, str) and str(x).strip()] if isinstance(extra, (list, tuple)) else []
    ssh = raw.get("ssh")
    out["ssh"] = copy.deepcopy(ssh) if isinstance(ssh, dict) else {}
    out["remote"] = raw.get("remote") is True
    notes = raw.get("notes")
    if not isinstance(notes, str):
        notes = ""
    out["notes"] = "".join(ch for ch in notes if ord(ch) >= 32).strip()[:500]
    return out


def _normalize_instances(cfg: dict) -> None:
    """把 cfg 的 instances/active_instance 规范化，并把当前实例投影到顶层。"""
    raw_list = cfg.get("instances")
    insts: list[dict] = []
    seen: set[str] = set()
    if isinstance(raw_list, list):
        for idx, item in enumerate(raw_list):
            if not isinstance(item, dict):
                continue
            iid = item.get("id")
            if not isinstance(iid, str) or not _INSTANCE_ID.match(iid) or iid in seen:
                continue
            seen.add(iid)
            insts.append(_clean_instance(item, iid))
    if not insts:
        base = {k: cfg.get(k, DEFAULTS.get(k, "")) for k in LEGACY_KEYS}
        base.update({"id": "default", "name": "默认实例",
                     "extra_model_dirs": cfg.get("extra_model_dirs") if isinstance(cfg.get("extra_model_dirs"), list) else [],
                     "ssh": cfg.get("ssh") if isinstance(cfg.get("ssh"), dict) else {},
                     "remote": cfg.get("remote") is True})
        base["comfy_url"] = base.get("comfy_url") or DEFAULTS["comfy_url"]
        insts = [_clean_instance(base, "default")]
    active = cfg.get("active_instance")
    if not isinstance(active, str) or active not in {i["id"] for i in insts}:
        active = "default" if any(i["id"] == "default" for i in insts) else insts[0]["id"]
    cfg["instances"] = insts
    cfg["active_instance"] = active
    current = next(i for i in insts if i["id"] == active)
    for key in INSTANCE_FIELDS:
        cfg[key] = copy.deepcopy(current.get(key))
    cfg["_instance_id"] = active


def active_instance(cfg: dict | None = None) -> dict:
    data = load() if cfg is None else cfg
    insts = data.get("instances") if isinstance(data, dict) else None
    active = data.get("active_instance") if isinstance(data, dict) else None
    if isinstance(insts, list):
        for item in insts:
            if isinstance(item, dict) and item.get("id") == active:
                return copy.deepcopy(item)
    if isinstance(insts, list) and insts:
        return copy.deepcopy(insts[0])
    return _clean_instance({}, "default")


def _read_raw(p: Path) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    if p.exists():
        with p.open(encoding="utf-8-sig") as fh:
            user = json.load(fh)
        if isinstance(user, dict):
            cfg.update({k: v for k, v in user.items() if v is not None})
    return cfg


def load(path: str | Path | None = None) -> dict:
    """读取配置。`path` 非空时同时把它记为本次进程的配置源。

    返回深拷贝，调用方修改结果不会污染进程缓存；缓存读写受 `_LOCK` 保护。
    """
    global _cache, _active_path
    with _LOCK:
        if path is None and _cache is not None:
            return copy.deepcopy(_cache)

        p = Path(path) if path else (_active_path or CONFIG_PATH)
        cfg = _read_raw(p)
        _normalize_instances(cfg)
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


def global_state_root() -> Path:
    """全局状态根（不随当前实例变化；插件注册表/备份等跨实例共享）。"""
    cfg = load()
    raw = str(cfg.get("data_dir") or "").strip()
    base = _expand(raw) if raw else data_root()
    return base / ".state"


def global_state_dir(sub: str = "") -> Path:
    base = global_state_root()
    d = (base / sub) if sub else base
    d.mkdir(parents=True, exist_ok=True)
    return d


def state_root() -> Path:
    """当前实例的数据根（不自动创建子目录）；默认实例保持 `.state/`。"""
    base = global_state_root()
    cfg = load()
    iid = cfg.get("active_instance") or "default"
    if iid != "default" and _INSTANCE_ID.match(str(iid)):
        return base / "instances" / iid
    return base


def state_dir(sub: str = "") -> Path:
    """运行时数据目录（收藏 / 批次 / 预设 / 日志 / 回收站）。"""
    base = state_root()
    d = (base / sub) if sub else base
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


def _finalize(new_cfg: dict, before: dict | None) -> dict:
    """写入前同步顶层旧字段与当前实例，保证旧代码写顶层字段也能落到当前实例。"""
    cfg = copy.deepcopy(new_cfg)
    # 先把新 cfg 的 instances 清理出来（不能用 _normalize_instances，它会覆盖顶层）
    raw_list = cfg.get("instances")
    insts: list[dict] = []
    seen: set[str] = set()
    if isinstance(raw_list, list):
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            iid = item.get("id")
            if isinstance(iid, str) and _INSTANCE_ID.match(iid) and iid not in seen:
                seen.add(iid)
                insts.append(_clean_instance(item, iid))
    if not insts:
        base = {k: cfg.get(k, DEFAULTS.get(k, "")) for k in LEGACY_KEYS}
        base.update({"id": "default", "name": "默认实例",
                     "extra_model_dirs": cfg.get("extra_model_dirs") if isinstance(cfg.get("extra_model_dirs"), list) else [],
                     "ssh": cfg.get("ssh") if isinstance(cfg.get("ssh"), dict) else {},
                     "remote": cfg.get("remote") is True})
        base["comfy_url"] = base.get("comfy_url") or DEFAULTS["comfy_url"]
        insts = [_clean_instance(base, "default")]
    active = cfg.get("active_instance")
    if not isinstance(active, str) or active not in {i["id"] for i in insts}:
        active = "default" if any(i["id"] == "default" for i in insts) else insts[0]["id"]

    if before is not None:
        before_insts = before.get("instances") if isinstance(before.get("instances"), list) else []
        before_active = before.get("active_instance")
        top_changed = any(cfg.get(k) != before.get(k) for k in INSTANCE_FIELDS)
        inst_changed = raw_list != before_insts or active != before_active
        if top_changed:
            target = next((i for i in insts if i["id"] == active), None)
            if target is not None:
                for key in INSTANCE_FIELDS:
                    if key in cfg:
                        if key == "extra_model_dirs":
                            val = cfg.get(key)
                            target[key] = [str(x) for x in val if isinstance(x, str) and str(x).strip()] if isinstance(val, (list, tuple)) else []
                        elif key == "ssh":
                            target[key] = copy.deepcopy(cfg.get(key)) if isinstance(cfg.get(key), dict) else {}
                        elif key == "remote":
                            target[key] = cfg.get(key) is True
                        elif key == "comfy_url":
                            target[key] = cfg.get(key) if isinstance(cfg.get(key), str) and cfg.get(key).strip() else DEFAULTS["comfy_url"]
                        else:
                            target[key] = cfg.get(key) if isinstance(cfg.get(key), str) else ""
        else:
            # 顶层未改时（例如实例管理直接改了实例列表/当前实例），以当前实例投影为准。
            current = next(i for i in insts if i["id"] == active)
            for key in INSTANCE_FIELDS:
                cfg[key] = copy.deepcopy(current.get(key))
    else:
        # 首次写盘（无旧文件）：把调用方设置的顶层旧字段同步进当前实例，
        # 避免 data 含旧 instances 列表时顶层修改被静默丢弃。
        target = next((i for i in insts if i["id"] == active), None)
        if target is not None:
            for key in INSTANCE_FIELDS:
                if key not in cfg:
                    continue
                if key == "extra_model_dirs":
                    val = cfg.get(key)
                    if isinstance(val, (list, tuple)):
                        target[key] = [str(x) for x in val if isinstance(x, str) and str(x).strip()]
                elif key == "ssh":
                    if isinstance(cfg.get(key), dict):
                        target[key] = copy.deepcopy(cfg.get(key))
                elif key == "remote":
                    if type(cfg.get(key)) is bool:
                        target[key] = cfg.get(key)
                elif key == "comfy_url":
                    val = cfg.get(key)
                    if isinstance(val, str) and val.strip():
                        target[key] = val
                elif isinstance(cfg.get(key), str):
                    target[key] = cfg.get(key)
    cfg["instances"] = insts
    cfg["active_instance"] = active
    _normalize_instances(cfg)
    return cfg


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
        before = None
        if p.exists():
            try:
                before = _read_raw(p)
                _normalize_instances(before)
            except Exception:
                before = None
        final = _finalize(data, before)
        with _write_lock(p):
            _write_locked(p, final)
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
            before = _read_raw(p)
            _normalize_instances(before)
            cfg = copy.deepcopy(before)
            mutate(cfg)
            final = _finalize(cfg, before)
            _write_locked(p, final)
        _cache = None
        return p


def ensure_migrated(path: str | Path | None = None) -> bool:
    """把旧的顶层单实例配置迁移为带 instances 的新结构（幂等）。"""
    with _LOCK:
        p = Path(path) if path else (_active_path or CONFIG_PATH)
        if not p.exists():
            return False
        try:
            raw = _read_raw(p)
        except Exception:
            return False
        if isinstance(raw.get("instances"), list) and raw.get("instances"):
            return False
        update(lambda cfg: None, path=p)
        return True


def reset_cache() -> None:
    """测试/切换数据目录后清掉进程内缓存。"""
    global _cache, _data_root
    with _LOCK:
        _cache = None
        _data_root = None
