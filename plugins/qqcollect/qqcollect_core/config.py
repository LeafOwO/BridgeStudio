"""配置校验与原子保存。只保存 QCE token 文件路径，不保存 token 内容。"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit

from agentbridge.output import CliError

DEFAULTS = {
    "qce_url": "http://127.0.0.1:40653",
    "onebot_url": "http://127.0.0.1:3000",
    "qce_token_file": "~/.qq-chat-exporter/security.json",
    "local_cache_dirs": [],
    "groups": [],
    "blacklist": [],
    "starred": [],
    "auto_enabled": False,
    "auto_interval_minutes": 30,
    "collect_workflows": True,
    "collect_prompts": False,
    "prompt_keywords": ["提示词", "prompt"],
    "run_workflow": "",
}

_GROUP_CODE = re.compile(r"[1-9][0-9]{0,19}")
_QQ_CODE = re.compile(r"[1-9][0-9]{0,19}")
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_KEYS = set(DEFAULTS)
_LOCK = threading.Lock()


def _bad(message: str) -> CliError:
    return CliError("bad_param", message)


def clean_url(raw, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 300 or "\x00" in raw:
        raise _bad(f"{label} 必须是本机 HTTP 地址。")
    text = raw.strip().rstrip("/")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise _bad(f"{label} 端口无效。") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise _bad(f"{label} 只支持 http/https。")
    if parts.username is not None or parts.password is not None:
        raise _bad(f"{label} 不能包含用户名或密码。")
    host = parts.hostname.lower()
    if host not in _LOOPBACK_HOSTS:
        raise _bad(f"{label} 只允许本机回环地址（127.0.0.1 / localhost / ::1）。")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise _bad(f"{label} 不能带路径、查询参数或片段。")
    if port is not None and not 1 <= port <= 65535:
        raise _bad(f"{label} 端口超出范围。")
    host_text = "[::1]" if ":" in host else host
    netloc = host_text + (f":{port}" if port is not None else "")
    return f"{parts.scheme}://{netloc}"


def clean_token_file(raw) -> str:
    if not isinstance(raw, str) or "\x00" in raw or "\n" in raw or "\r" in raw:
        raise _bad("QCE token 文件路径无效。")
    text = raw.strip()
    if not text or len(text) > 500:
        raise _bad("QCE token 文件路径不能为空且不超过 500 字符。")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise _bad("QCE token 文件路径含控制字符。")
    if text.startswith(("\\\\", "//")):
        raise _bad("QCE token 文件不能使用 UNC/网络路径。")
    parts = text.replace("\\", "/").split("/")
    if ".." in parts:
        raise _bad("QCE token 文件路径不能包含 ..。")
    tail = text[2:] if len(text) >= 2 and text[1] == ":" else text
    if ":" in tail:
        raise _bad("QCE token 文件路径不能包含冒号/ADS。")
    return text


def clean_cache_dirs(raw) -> list[str]:
    """本地图片缓存目录白名单：默认空（不使用 sourcePath 快路径）。"""
    if not isinstance(raw, list) or len(raw) > 16:
        raise _bad("本地缓存目录最多 16 个。")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise _bad("本地缓存目录必须是字符串路径。")
        text = item.strip()
        if (not text or len(text) > 500
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in text)):
            raise _bad("本地缓存目录路径无效。")
        if text.startswith(("\\\\", "//")):
            raise _bad("本地缓存目录不能是 UNC/网络路径。")
        path = Path(text)
        if not path.is_absolute() or not path.drive:
            raise _bad("本地缓存目录必须是带盘符的绝对路径。")
        if ":" in text[2:]:
            raise _bad("本地缓存目录不能包含冒号/ADS。")
        if text not in out:
            out.append(text)
    return out


def token_path(cfg: dict) -> Path:
    return Path(os.path.expanduser(str(cfg.get("qce_token_file") or DEFAULTS["qce_token_file"])))


def clean_groups(raw) -> list[dict]:
    if not isinstance(raw, list) or len(raw) > 64:
        raise _bad("群列表最多 64 个群。")
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict) or set(item) - {"code", "name", "nsfw"}:
            raise _bad("每个群只接受 code / name / nsfw 字段。")
        code = item.get("code")
        if isinstance(code, int) and not isinstance(code, bool):
            code = str(code)
        if not isinstance(code, str) or not _GROUP_CODE.fullmatch(code.strip()):
            raise _bad("群号必须是 1–20 位数字且首位不为 0。")
        code = code.strip()
        if code in seen:
            raise _bad(f"群号重复：{code}")
        seen.add(code)
        name = item.get("name", code)
        if name is None or name == "":
            name = code
        if (not isinstance(name, str) or len(name.strip()) > 64 or not name.strip()
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)):
            raise _bad("群名必须是 1–64 个可打印字符。")
        nsfw = item.get("nsfw", False)
        if type(nsfw) is not bool:
            raise _bad("nsfw 必须是布尔值。")
        out.append({"code": code, "name": name.strip(), "nsfw": nsfw})
    return out


def clean_qq_list(raw, label: str) -> list[str]:
    if not isinstance(raw, list) or len(raw) > 64:
        raise _bad(f"{label}最多 64 个 QQ 号。")
    out = []
    for item in raw:
        if isinstance(item, int) and not isinstance(item, bool):
            item = str(item)
        if not isinstance(item, str) or not _QQ_CODE.fullmatch(item.strip()):
            raise _bad(f"{label}必须是 1–20 位数字 QQ 号且首位不为 0。")
        text = item.strip()
        if text not in out:
            out.append(text)
    return out


def clean_keywords(raw) -> list[str]:
    if not isinstance(raw, list) or len(raw) > 20:
        raise _bad("提示词关键词最多 20 个。")
    out = []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or len(item.strip()) > 20:
            raise _bad("提示词关键词必须是 1–20 字符。")
        text = item.strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
            raise _bad("提示词关键词不能包含控制字符。")
        if text not in out:
            out.append(text)
    return out


def clean_run_workflow(raw) -> str:
    if not isinstance(raw, str) or len(raw) > 120 or "\x00" in raw:
        raise _bad("默认跑图工作流无效。")
    text = raw.strip()
    if not text:
        return ""
    from agentbridge import registry

    if not registry.valid_id(text):
        raise _bad("默认跑图工作流 id 不合法。")
    return text


def validate(values: dict, current: dict | None = None) -> dict:
    """合并 patch（只允许 DEFAULTS 中的键）并返回完整规范配置。"""
    if not isinstance(values, dict):
        raise _bad("配置必须是 JSON 对象。")
    unknown = set(values) - _KEYS
    if unknown:
        raise _bad("配置包含未知字段：" + ", ".join(sorted(unknown)))
    base = dict(DEFAULTS)
    if current:
        base.update({k: current[k] for k in _KEYS if k in current})
    merged = {**base, **values}
    blacklist = clean_qq_list(merged.get("blacklist"), "黑名单")
    starred = clean_qq_list(merged.get("starred"), "特别关心")
    if set(blacklist) & set(starred):
        raise _bad("同一个 QQ 号不能同时在黑名单与特别关心中。")
    out = {
        "qce_url": clean_url(merged.get("qce_url"), "QCE 地址"),
        "onebot_url": clean_url(merged.get("onebot_url"), "OneBot 地址"),
        "qce_token_file": clean_token_file(merged.get("qce_token_file")),
        "local_cache_dirs": clean_cache_dirs(merged.get("local_cache_dirs")),
        "groups": clean_groups(merged.get("groups")),
        "blacklist": blacklist,
        "starred": starred,
        "auto_enabled": _clean_bool(merged.get("auto_enabled"), "自动增量"),
        "auto_interval_minutes": _clean_interval(merged.get("auto_interval_minutes")),
        "collect_workflows": _clean_bool(merged.get("collect_workflows"), "收集工作流"),
        "collect_prompts": _clean_bool(merged.get("collect_prompts"), "收集提示词"),
        "prompt_keywords": clean_keywords(merged.get("prompt_keywords")),
        "run_workflow": clean_run_workflow(merged.get("run_workflow")),
    }
    try:
        from agentbridge import config as _fw_config

        web_port = int(_fw_config.load().get("web_port") or 8196)
    except Exception:  # noqa: BLE001 - 框架外单独测试时用默认端口
        web_port = 8196
    for label, key in (("QCE 地址", "qce_url"), ("OneBot 地址", "onebot_url")):
        parsed = urlsplit(out[key])
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if port == web_port:
            raise _bad(f"{label}不能指向本框架面板端口 {web_port}。")
    return out


def _clean_bool(value, label: str) -> bool:
    if type(value) is not bool:
        raise _bad(f"{label} 必须是布尔值。")
    return value


def _clean_interval(value) -> int:
    if type(value) is not int or not 5 <= value <= 1440:
        raise _bad("自动增量间隔必须是 5–1440 的整数分钟。")
    return value


def defaults() -> dict:
    return json.loads(json.dumps(DEFAULTS, ensure_ascii=False))


def path(root: Path) -> Path:
    return Path(root) / "config.json"


def load(root: Path) -> tuple[dict, str]:
    """读取配置；文件缺失/损坏时返回默认配置和可读错误（插件加载不失败）。"""
    fp = path(root)
    if not fp.is_file():
        return defaults(), ""
    try:
        raw = json.loads(fp.read_text(encoding="utf-8-sig"))
        return validate(raw), ""
    except (OSError, ValueError, CliError) as exc:
        message = exc.message if isinstance(exc, CliError) else "配置文件不是合法 JSON"
        return defaults(), f"配置读取失败，已使用默认值：{message}"


def save(root: Path, cfg: dict) -> dict:
    clean = validate(cfg)
    fp = path(root)
    fp.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(clean, ensure_ascii=False, indent=2) + "\n"
    tmp = fp.with_name(f".config.{os.getpid()}.{threading.get_ident()}.tmp")
    with _LOCK:
        try:
            tmp.write_text(data, encoding="utf-8")
            os.replace(tmp, fp)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
    return clean
