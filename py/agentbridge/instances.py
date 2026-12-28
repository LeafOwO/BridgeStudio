"""多 ComfyUI 实例（配置档）管理与共享模型目录（K-01 / K-22）。

所有写操作都通过 config.update 原子落盘；顶层旧字段保持为当前实例投影。
删除实例只归档该实例独立的 `.state/instances/<id>/` 目录，不删用户模型或输出。
"""

from __future__ import annotations

import copy
import re
import shutil
import time
from pathlib import Path

from . import config
from .output import CliError

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}\Z")
_NAME_PLAIN = re.compile(r"[\x00-\x1f\x7f<>]")
_URL = re.compile(r"^https?://[^\s/@]+(?::\d{1,5})?(?:/[^\s]*)?$", re.I)
_STR_FIELDS = ("comfy_dir", "output_dir", "input_dir", "comfy_lora_dir", "comfy_start_bat", "comfy_python")
_MAX_FIELD = 2048


def _bad(code: str, msg: str, hint: str = "") -> CliError:
    return CliError(code, msg, hint=hint)


def _text(value, field: str, limit: int = _MAX_FIELD, allow_empty: bool = True) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise _bad("bad_param", f"{field} 必须是字符串")
    if len(value) > limit or any(ord(c) < 32 for c in value):
        raise _bad("bad_param", f"{field} 过长或包含控制字符")
    text = value.strip()
    if not text and not allow_empty:
        raise _bad("bad_param", f"{field} 不能为空")
    return text


def _valid_url(url: str) -> bool:
    if not url or len(url) > 512 or any(c.isspace() or ord(c) < 32 for c in url):
        return False
    if "@" in url.split("://", 1)[-1].split("/", 1)[0]:
        return False
    return bool(_URL.match(url))


def _clean_tunnel(raw) -> dict:
    if raw in (None, {}):
        return {}
    if not isinstance(raw, dict):
        raise _bad("bad_param", "ssh 必须为对象")
    allowed = {"enabled", "host", "port", "user", "local_port", "remote_host", "remote_port", "identity_file"}
    unknown = set(raw) - allowed
    if unknown:
        raise _bad("bad_param", "ssh 包含未知字段：" + ", ".join(sorted(unknown)[:5]))
    if any(k in raw for k in ("password", "passphrase", "secret")):
        raise _bad("bad_param", "不需要也不接受密码字段；请使用 SSH 密钥或 ssh-agent")
    if raw.get("enabled") is False or not raw:
        return {}
    host = _text(raw.get("host"), "ssh.host", 255, allow_empty=False)
    if any(c in host for c in " @\\'\"`$;|&<>"):
        raise _bad("bad_param", "ssh.host 含非法字符")
    def port(name, default):
        val = raw.get(name, default)
        if type(val) is not int or not 1 <= val <= 65535:
            raise _bad("bad_param", f"ssh.{name} 必须是 1..65535 的整数")
        return val
    user = _text(raw.get("user") or "root", "ssh.user", 64, allow_empty=False)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", user):
        raise _bad("bad_param", "ssh.user 只允许字母、数字、点、下划线和连字符")
    remote_host = _text(raw.get("remote_host") or "127.0.0.1", "ssh.remote_host", 255, allow_empty=False)
    if any(c in remote_host for c in " @\\'\"`$;|&<>"):
        raise _bad("bad_param", "ssh.remote_host 含非法字符")
    ident = _text(raw.get("identity_file") or "", "ssh.identity_file")
    return {
        "enabled": True,
        "host": host,
        "port": port("port", 22),
        "user": user,
        "local_port": port("local_port", 18188),
        "remote_host": remote_host,
        "remote_port": port("remote_port", 8188),
        "identity_file": ident,
    }


def validate_instance(raw: dict, *, allow_existing_id: str | None = None) -> dict:
    if not isinstance(raw, dict):
        raise _bad("bad_param", "实例必须是对象")
    allowed = {"id", "name", "comfy_url", "ssh", "remote", "extra_model_dirs", "notes"} | set(_STR_FIELDS)
    unknown = set(raw) - allowed
    if unknown:
        raise _bad("bad_param", "实例包含未知字段：" + ", ".join(sorted(unknown)[:5]))
    iid = raw.get("id")
    if iid is not None:
        if not isinstance(iid, str) or not _ID_RE.match(iid):
            raise _bad("bad_param", "实例 id 只能用小写字母、数字、下划线和连字符，最长 32 位")
    elif allow_existing_id is None:
        raise _bad("bad_param", "缺少实例 id")
    else:
        iid = allow_existing_id
    name = _text(raw.get("name") or ("默认实例" if iid == "default" else iid), "name", 60, allow_empty=False)
    if _NAME_PLAIN.search(name):
        raise _bad("bad_param", "实例名称包含非法字符")
    url = _text(raw.get("comfy_url") or config.DEFAULTS["comfy_url"], "comfy_url")
    if not _valid_url(url):
        raise _bad("bad_param", "comfy_url 必须是 http(s) 地址，且不能内嵌用户名/密码")
    out = {"id": iid, "name": name, "comfy_url": url}
    for field in _STR_FIELDS:
        out[field] = _text(raw.get(field, ""), field)
    extra = raw.get("extra_model_dirs") or []
    if isinstance(extra, str):
        extra = [extra]
    if not isinstance(extra, (list, tuple)) or len(extra) > 32:
        raise _bad("bad_param", "extra_model_dirs 必须是不超过 32 项的字符串列表")
    cleaned = []
    for item in extra:
        text = _text(item, "extra_model_dirs", 1024)
        if not text:
            continue
        if any(c in text for c in "\x00"):
            raise _bad("bad_param", "extra_model_dirs 含非法路径")
        cleaned.append(text)
    out["extra_model_dirs"] = cleaned
    if "remote" in raw and type(raw.get("remote")) is not bool:
        raise _bad("bad_param", "remote 必须是布尔值 true/false")
    out["remote"] = raw.get("remote") is True
    out["ssh"] = _clean_tunnel(raw.get("ssh"))
    notes = _text(raw.get("notes", ""), "notes", 500)
    out["notes"] = notes
    return out


def list_instances() -> list[dict]:
    cfg = config.load()
    active = cfg.get("active_instance") or "default"
    out = []
    for item in cfg.get("instances") or []:
        if not isinstance(item, dict):
            continue
        row = copy.deepcopy(item)
        row["active"] = row.get("id") == active
        out.append(row)
    return out


def active() -> dict:
    cfg = config.load()
    for item in cfg.get("instances") or []:
        if isinstance(item, dict) and item.get("id") == cfg.get("active_instance"):
            return copy.deepcopy(item)
    return config.active_instance(cfg)


def get_instance(instance_id: str) -> dict:
    if not isinstance(instance_id, str) or not _ID_RE.match(instance_id):
        raise _bad("bad_param", "实例 id 不合法")
    for item in config.load().get("instances") or []:
        if isinstance(item, dict) and item.get("id") == instance_id:
            return copy.deepcopy(item)
    raise CliError("not_found", f"实例不存在：{instance_id}")


def add_instance(payload: dict) -> dict:
    """新增实例；不自动切换。payload 含 id/name/字段。"""
    if not isinstance(payload, dict):
        raise _bad("bad_param", "请求体必须是对象")
    iid = payload.get("id")
    if not iid:
        base = re.sub(r"[^a-z0-9_-]+", "-", str(payload.get("name") or "instance").lower()).strip("-") or "instance"
        iid = base[:24]
    payload = dict(payload, id=iid)
    # 未填字段按默认值补齐（新建实例不应继承当前实例的目录）
    inst = validate_instance(payload)
    def mutate(cfg):
        existing = cfg.get("instances") if isinstance(cfg.get("instances"), list) else []
        if any(isinstance(x, dict) and x.get("id") == inst["id"] for x in existing):
            raise _bad("already_exists", f"实例 id 已存在：{inst['id']}")
        if len(existing) >= 32:
            raise _bad("bad_param", "实例数量已达上限 32")
        existing.append(inst)
        cfg["instances"] = existing
    config.update(mutate)
    return {"instance": inst, "active": config.load().get("active_instance")}


def update_instance(instance_id: str, changes: dict) -> dict:
    if not isinstance(changes, dict):
        raise _bad("bad_param", "请求体必须是对象")
    if not isinstance(instance_id, str) or not _ID_RE.match(instance_id):
        raise _bad("bad_param", "实例 id 不合法")
    allowed = set(_STR_FIELDS) | {"name", "comfy_url", "ssh", "remote", "extra_model_dirs", "notes"}
    unknown = set(changes) - allowed
    if unknown:
        raise _bad("bad_param", "实例包含未知字段：" + ", ".join(sorted(unknown)[:5]))
    current = get_instance(instance_id)
    merged = dict(current)
    merged.update(changes)
    merged["id"] = instance_id
    inst = validate_instance(merged, allow_existing_id=instance_id)
    def mutate(cfg):
        insts = cfg.get("instances") if isinstance(cfg.get("instances"), list) else []
        for i, item in enumerate(insts):
            if isinstance(item, dict) and item.get("id") == instance_id:
                insts[i] = inst
                break
        else:
            raise CliError("not_found", f"实例不存在：{instance_id}")
        cfg["instances"] = insts
    config.update(mutate)
    return {"instance": inst, "active": config.load().get("active_instance")}


def switch_instance(instance_id: str) -> dict:
    if not isinstance(instance_id, str) or not _ID_RE.match(instance_id):
        raise _bad("bad_param", "实例 id 不合法")
    def mutate(cfg):
        insts = cfg.get("instances") if isinstance(cfg.get("instances"), list) else []
        if not any(isinstance(x, dict) and x.get("id") == instance_id for x in insts):
            raise CliError("not_found", f"实例不存在：{instance_id}")
        cfg["active_instance"] = instance_id
    config.update(mutate)
    return {"active": instance_id, "instance": get_instance(instance_id)}


def delete_instance(instance_id: str, *, confirm: bool = False) -> dict:
    if confirm is not True:
        raise _bad("bad_param", "删除实例需要 confirm: true")
    if not isinstance(instance_id, str) or not _ID_RE.match(instance_id):
        raise _bad("bad_param", "实例 id 不合法")
    from . import downloads
    with downloads.retiring_instance(instance_id):
        return _archive_instance(instance_id)


def _archive_instance(instance_id: str) -> dict:
    state_path = None
    def mutate(cfg):
        insts = cfg.get("instances") if isinstance(cfg.get("instances"), list) else []
        keep = [x for x in insts if not (isinstance(x, dict) and x.get("id") == instance_id)]
        if len(keep) == len(insts):
            raise CliError("not_found", f"实例不存在：{instance_id}")
        if not keep:
            raise _bad("bad_param", "至少保留一个实例")
        cfg["instances"] = keep
        if cfg.get("active_instance") == instance_id:
            cfg["active_instance"] = "default" if any(x.get("id") == "default" for x in keep) else keep[0]["id"]
    config.update(mutate)
    # 归档该实例独立分区（不触碰模型/输出；默认实例状态保留）
    if instance_id != "default":
        base = config.data_root()
        cfg = config.load()
        explicit = str(cfg.get("data_dir") or "").strip()
        if explicit:
            try:
                base = Path(explicit).expanduser().resolve()
            except OSError:
                pass
        src = base / ".state" / "instances" / instance_id
        if src.is_dir():
            dest_root = base / ".state" / "instances-removed"
            dest_root.mkdir(parents=True, exist_ok=True)
            dest = dest_root / f"{instance_id}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}"
            try:
                shutil.move(str(src), str(dest))
                state_path = str(dest)
            except OSError:
                state_path = None
    return {"id": instance_id, "removed": True, "archived_state": bool(state_path),
            "active": config.load().get("active_instance")}


def shared_model_dirs() -> list[dict]:
    """只读共享模型目录：全局 shared_model_dirs + 当前实例 extra_model_dirs。"""
    cfg = config.load()
    out = []
    seen = set()
    raw_global = cfg.get("shared_model_dirs")
    raw_inst = cfg.get("extra_model_dirs")
    entries = []
    if isinstance(raw_global, (list, tuple)):
        entries += [(str(x).strip(), "global") for x in raw_global if isinstance(x, str)]
    if isinstance(raw_inst, (list, tuple)):
        entries += [(str(x).strip(), "instance") for x in raw_inst if isinstance(x, str)]
    for text, scope in entries:
        if not text:
            continue
        try:
            p = Path(text).expanduser().resolve()
        except (OSError, ValueError):
            continue
        key = str(p).casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append({"path": text, "resolved": str(p), "scope": scope,
                    "exists": p.is_dir(), "read_only": True})
    return out


def set_shared_model_dirs(dirs: list[str], *, scope: str = "global") -> dict:
    if not isinstance(dirs, list) or len(dirs) > 32:
        raise _bad("bad_param", "shared_model_dirs 必须是不超过 32 项的列表")
    cleaned = []
    for item in dirs:
        text = _text(item, "dir", 1024)
        if text:
            cleaned.append(text)
    if scope == "instance":
        cfg = config.load()
        iid = cfg.get("active_instance")
        update_instance(iid, {"extra_model_dirs": cleaned})
    elif scope == "global":
        config.update(lambda cfg: cfg.__setitem__("shared_model_dirs", cleaned))
    else:
        raise _bad("bad_param", "scope 只能是 global 或 instance")
    return {"scope": scope, "dirs": shared_model_dirs()}
