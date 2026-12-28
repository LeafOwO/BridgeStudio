"""Git 镜像加速（K-04）：URL 规则解析、连通测试与克隆/拉取封装。

语义参考「传输层 insteadOf」：本地仓库的 `origin` 始终保持上游地址，只在
实际请求时通过 `git -c url.<镜像>.insteadOf=<上游>` 改写。镜像失败且允许回退
时自动走上游重试；不会把带凭据的 URL 写入配置或日志。
"""

from __future__ import annotations

import copy
import re
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import config
from .output import CliError

_RULE_KINDS = ("exact", "prefix")
_MAX_RULES = 64


def _bad(msg: str, hint: str = "") -> CliError:
    return CliError("bad_param", msg, hint=hint)


def _valid_repo_url(url: str, *, allow_git_ssh: bool = True) -> bool:
    if not isinstance(url, str) or not url or len(url) > 1024:
        return False
    if any(c.isspace() or ord(c) < 32 for c in url):
        return False
    if allow_git_ssh and re.match(r"^git@[A-Za-z0-9_.-]+:[A-Za-z0-9_./-]+$", url):
        return True
    try:
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https") or not u.netloc or not u.hostname:
            return False
        if u.username is not None or u.password is not None:
            return False
        if u.query or u.fragment:
            return False
        return True
    except ValueError:
        return False


def _valid_prefix_url(url: str) -> bool:
    if not isinstance(url, str) or not url or len(url) > 512:
        return False
    if any(c.isspace() or ord(c) < 32 for c in url):
        return False
    try:
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https") or not u.netloc or not u.hostname:
            return False
        if u.username is not None or u.password is not None or u.query or u.fragment:
            return False
        return True
    except ValueError:
        return False


def default_config() -> dict:
    raw = config.DEFAULTS.get("git_mirror")
    return copy.deepcopy(raw) if isinstance(raw, dict) else {
        "enabled": False, "github_prefix": "", "raw_prefix": "",
        "fallback_to_origin": True, "rules": []}


def normalize_config(raw) -> dict:
    """校验并规范化镜像设置；非法字段抛 CliError，不静默吞掉。"""
    if raw is None:
        return default_config()
    if not isinstance(raw, dict):
        raise _bad("git_mirror 必须是对象")
    allowed = {"enabled", "github_prefix", "raw_prefix", "fallback_to_origin", "rules"}
    unknown = set(raw) - allowed
    if unknown:
        raise _bad("git_mirror 包含未知字段：" + ", ".join(sorted(unknown)[:5]))
    out = default_config()
    out["enabled"] = raw.get("enabled") is True
    out["fallback_to_origin"] = raw.get("fallback_to_origin", True) is not False
    for key in ("github_prefix", "raw_prefix"):
        val = raw.get(key, "")
        if val is None:
            val = ""
        if not isinstance(val, str):
            raise _bad(f"git_mirror.{key} 必须是字符串")
        val = val.strip().rstrip("/")
        if val:
            if not _valid_prefix_url(val):
                raise _bad(f"git_mirror.{key} 必须是 http(s) 地址，且不能带凭据/查询串")
        out[key] = val
    rules_raw = raw.get("rules", [])
    if not isinstance(rules_raw, list) or len(rules_raw) > _MAX_RULES:
        raise _bad(f"git_mirror.rules 必须是不超过 {_MAX_RULES} 项的列表")
    rules = []
    labels = set()
    for index, item in enumerate(rules_raw):
        if not isinstance(item, dict):
            raise _bad(f"rules[{index}] 必须是对象")
        unknown_r = set(item) - {"label", "kind", "match", "target", "enabled"}
        if unknown_r:
            raise _bad(f"rules[{index}] 包含未知字段：" + ", ".join(sorted(unknown_r)[:5]))
        kind = item.get("kind")
        if kind not in _RULE_KINDS:
            raise _bad(f"rules[{index}].kind 只能是 exact 或 prefix")
        match = item.get("match")
        target = item.get("target")
        if not isinstance(match, str) or not _valid_prefix_url(match.rstrip("/")):
            raise _bad(f"rules[{index}].match 必须是 http(s) 地址")
        if not isinstance(target, str) or not _valid_prefix_url(target if kind == "exact" else target.rstrip("/")):
            raise _bad(f"rules[{index}].target 必须是 http(s) 地址")
        label = item.get("label") or ""
        if not isinstance(label, str) or len(label) > 60 or re.search(r"[\x00-\x1f<>]", label):
            raise _bad(f"rules[{index}].label 不合法")
        label = label.strip()
        if label and label.casefold() in labels:
            raise _bad(f"rules[{index}].label 重复")
        if label:
            labels.add(label.casefold())
        rules.append({
            "label": label,
            "kind": kind,
            "match": match.strip().rstrip("/") if kind == "prefix" else match.strip(),
            "target": target.strip().rstrip("/") if kind == "prefix" else target.strip(),
            "enabled": item.get("enabled", True) is not False,
        })
    out["rules"] = rules
    return out


def get_config(cfg: dict | None = None) -> dict:
    cfg = config.load() if cfg is None else cfg
    raw = cfg.get("git_mirror")
    try:
        return normalize_config(raw)
    except CliError:
        # 手工改坏的配置不能让所有 git 操作用不了：退回关闭状态，界面重存即可修复。
        return default_config()


def set_config(raw: dict) -> dict:
    clean = normalize_config(raw)
    config.update(lambda cfg: cfg.__setitem__("git_mirror", clean))
    return get_config()


def _canonical_key(url: str) -> str:
    text = url.strip().rstrip("/")
    if text.lower().endswith(".git"):
        text = text[:-4]
    try:
        u = urllib.parse.urlsplit(text)
        if u.scheme in ("http", "https"):
            host = u.hostname.lower() if u.hostname else ""
            netloc = host + (f":{u.port}" if u.port else "")
            path = u.path.rstrip("/")
            return f"{u.scheme.lower()}://{netloc}{path}"
    except ValueError:
        pass
    return text


def _has_git_suffix(url: str) -> bool:
    return url.strip().rstrip("/").lower().endswith(".git")


def resolve_git_url(url: str, cfg: dict | None = None) -> dict:
    """返回 `{url, canonical_url, mirror, source, label, fallback_to_origin}`。

    `url` 字段是实际请求使用的地址；镜像不适用时等于 `canonical_url`。
    本地特殊 remote（如 `git@...`）原样返回。
    """
    if not isinstance(url, str) or not url.strip():
        raise _bad("git 地址不能为空")
    canonical = url.strip()
    if re.match(r"^git@[A-Za-z0-9_.-]+:[A-Za-z0-9_./-]+$", canonical):
        return {"url": canonical, "canonical_url": canonical, "mirror": False,
                "source": "upstream", "label": "", "fallback_to_origin": False}
    if not _valid_repo_url(canonical, allow_git_ssh=False):
        raise _bad("git 地址必须是 http(s) 且不能内嵌凭据")
    mirror_cfg = get_config(cfg)
    fallback = mirror_cfg.get("fallback_to_origin", True)
    out = {"url": canonical, "canonical_url": canonical, "mirror": False,
           "source": "upstream", "label": "", "fallback_to_origin": fallback}
    if not mirror_cfg.get("enabled"):
        return out
    key = _canonical_key(canonical)
    for rule in mirror_cfg.get("rules") or []:
        if not rule.get("enabled", True):
            continue
        if rule["kind"] == "exact":
            if _canonical_key(rule["match"]) == key:
                target = rule["target"]
                if _has_git_suffix(canonical) and not _has_git_suffix(target):
                    target += ".git"
                out.update({"url": target, "mirror": True,
                            "source": "exact", "label": rule.get("label", "")})
                return out
        else:
            prefix = rule["match"].rstrip("/")
            if canonical.startswith(prefix + "/") or canonical == prefix:
                suffix = canonical[len(prefix):].lstrip("/")
                target = rule["target"].rstrip("/")
                out.update({"url": f"{target}/{suffix}" if suffix else target,
                            "mirror": True, "source": "prefix",
                            "label": rule.get("label", "")})
                return out
    prefix = mirror_cfg.get("github_prefix") or ""
    if prefix and key.startswith("https://github.com/"):
        out.update({"url": f"{prefix}/{canonical}", "mirror": True,
                    "source": "github", "label": prefix})
    return out


def resolve_raw_url(url: str, cfg: dict | None = None) -> dict:
    """Raw 文件前缀：`raw.githubusercontent.com` 链接按前缀拼接。"""
    if not isinstance(url, str) or not _valid_prefix_url(url):
        raise _bad("raw 地址必须是 http(s) 且不能内嵌凭据")
    mirror_cfg = get_config(cfg)
    out = {"url": url, "canonical_url": url, "mirror": False,
           "source": "upstream", "prefix": ""}
    if not mirror_cfg.get("enabled"):
        return out
    prefix = mirror_cfg.get("raw_prefix") or ""
    if prefix and _canonical_key(url).startswith("https://raw.githubusercontent.com/"):
        out.update({"url": f"{prefix}/{url}", "mirror": True,
                    "source": "raw", "prefix": prefix})
    return out


def test_connectivity(url: str, *, timeout: float = 5.0) -> dict:
    target = str(url or "").strip()
    if not _valid_prefix_url(target):
        raise _bad("测试地址必须是 http(s) 且不能内嵌凭据")
    start = time.monotonic()
    try:
        req = urllib.request.Request(target, method="HEAD",
                                     headers={"User-Agent": "BridgeStudio-gitmirror-test"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            resp.read(0)
        return {"url": target, "ok": status < 500, "status": status,
                "latency_ms": round((time.monotonic() - start) * 1000, 1)}
    except Exception as exc:  # noqa: BLE001 - 测试结果只回状态
        return {"url": target, "ok": False, "status": None,
                "latency_ms": round((time.monotonic() - start) * 1000, 1),
                "error": type(exc).__name__}


def _run(argv: list[str], cwd: str | Path | None = None, *, timeout: float = 120.0,
         handle=None, env=None) -> dict:
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "cwd": str(cwd) if cwd else None,
        "env": env,
    }
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc = subprocess.Popen([str(x) for x in argv], **kwargs)
    if handle is not None and hasattr(handle, "bind_process"):
        handle.bind_process(proc)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return {"rc": -1, "stdout": (out or b"").decode("utf-8", "replace")[-20000:],
                "stderr": "timeout", "timeout": True}
    finally:
        if handle is not None and hasattr(handle, "check_cancel"):
            try:
                handle.check_cancel()
            except Exception:
                if proc.poll() is None:
                    proc.kill()
                raise
    return {"rc": proc.returncode,
            "stdout": (out or b"").decode("utf-8", "replace")[-20000:],
            "stderr": (err or b"").decode("utf-8", "replace")[-20000:]}


def _rewrite_prefix(effective: str, canonical: str) -> list[str]:
    if effective == canonical:
        return []
    return ["-c", f"url.{effective}.insteadOf={canonical}"]


def _scrub(text: str) -> str:
    return re.sub(r"(?i)(https?://)[^/\s@]+@", r"\1<凭据已隐藏>@", str(text or ""))


def _attempt_git(git_args: list[str], *, effective: str, canonical: str, cwd=None,
                 timeout: float = 120.0, handle=None) -> dict:
    argv = ["git", *_rewrite_prefix(effective, canonical), *git_args]
    result = _run(argv, cwd=cwd, timeout=timeout, handle=handle)
    result["effective_url"] = effective
    return result


def git_clone(url: str, dest: str | Path, *, branch: str | None = None,
              tag: str | None = None, depth: int | None = None,
              cfg: dict | None = None, timeout: float = 300.0, handle=None) -> dict:
    """克隆仓库到全新目录；镜像失败按配置回退上游，origin 始终保留上游地址。"""
    resolved = resolve_git_url(url, cfg)
    canonical = resolved["canonical_url"]
    target = Path(dest)
    if target.exists():
        raise _bad(f"目标目录已存在：{target.name}")
    if not target.parent.is_dir():
        raise _bad("目标父目录不存在")
    if depth is not None and (type(depth) is not int or not 1 <= depth <= 10000):
        raise _bad("depth 必须是 1..10000 的整数")
    for ref in (branch, tag):
        if ref is not None and (not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9._/-]{1,128}", ref) or ".." in ref):
            raise _bad("分支/标签名不合法")

    def build() -> list[str]:
        args = ["clone"]
        if depth:
            args += ["--depth", str(depth)]
        if branch:
            args += ["--branch", branch]
        if tag:
            args += ["--branch", tag]
        args += ["--", canonical, str(target)]
        return args

    attempts = []
    candidates = []
    if resolved["mirror"]:
        candidates.append(resolved["url"])
    if (not resolved["mirror"]) or resolved.get("fallback_to_origin", True):
        candidates.append(canonical)
    for index, effective in enumerate(candidates):
        if index > 0 and target.exists():
            # 只清理本次克隆失败留下的目录。
            import shutil
            shutil.rmtree(target, ignore_errors=True)
        result = _attempt_git(build(), effective=effective, canonical=canonical,
                              timeout=timeout, handle=handle)
        attempts.append({"url": effective, "rc": result["rc"],
                         "error": _scrub(result.get("stderr", ""))[-500:],
                         "timeout": bool(result.get("timeout"))})
        if result["rc"] == 0:
            if effective != canonical:
                # insteadOf 已让 origin 保持上游；这里再核对一次防止旧版 git 行为差异。
                _run(["git", "-C", str(target), "remote", "set-url", "origin", canonical],
                     timeout=30, handle=handle)
            return {"ok": True, "dest": str(target), "url": canonical,
                    "used_mirror": effective != canonical, "attempts": attempts}
    error = _scrub(attempts[-1]["error"]) if attempts else "git 克隆失败"
    raise CliError("git_failed", f"克隆失败：{error.strip()[-300:] or '未知错误'}",
                   hint="检查网络或 Git 镜像设置后重试。")


def git_fetch(repo_dir: str | Path, *, remote: str = "origin", ref: str | None = None,
              cfg: dict | None = None, timeout: float = 180.0, handle=None) -> dict:
    """在已有仓库里拉取；镜像失败按配置回退上游。"""
    repo = Path(repo_dir)
    if not repo.is_dir():
        raise CliError("not_found", "仓库目录不存在")
    if not isinstance(remote, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", remote):
        raise _bad("remote 名称不合法")
    info = _run(["git", "-C", str(repo), "remote", "get-url", remote], timeout=30, handle=handle)
    if info["rc"] != 0:
        raise CliError("git_failed", "读取远程地址失败（可能是非 git 仓库或没有 remote）",
                       hint=_scrub(info.get("stderr", ""))[-200:])
    canonical = info["stdout"].strip()
    resolved = resolve_git_url(canonical, cfg)
    attempts = []
    candidates = []
    if resolved["mirror"]:
        candidates.append(resolved["url"])
    if (not resolved["mirror"]) or resolved.get("fallback_to_origin", True):
        candidates.append(canonical)
    fetch_args = ["git", "-C", str(repo)]
    if ref:
        fetch_args += ["fetch", remote, ref]
    else:
        fetch_args += ["fetch", remote]
    for effective in candidates:
        argv = ["git", "-C", str(repo), *_rewrite_prefix(effective, resolved["canonical_url"]),
                *fetch_args[2:]]
        result = _run(argv, timeout=timeout, handle=handle)
        attempts.append({"url": effective, "rc": result["rc"],
                         "error": _scrub(result.get("stderr", ""))[-500:],
                         "timeout": bool(result.get("timeout"))})
        if result["rc"] == 0:
            return {"ok": True, "url": resolved["canonical_url"],
                    "used_mirror": effective != resolved["canonical_url"], "attempts": attempts}
    raise CliError("git_failed", "拉取失败：" + (_scrub(attempts[-1]["error"])[-300:] if attempts else "未知错误"),
                   hint="检查网络或 Git 镜像设置后重试。")


def git_run(repo_dir: str | Path, args: list[str], *, timeout: float = 60.0, handle=None) -> dict:
    """运行只读/本地 git 子命令（不含 clone/fetch 的网络改写），不抛网络错误。"""
    if not isinstance(args, (list, tuple)) or not args or not all(isinstance(x, str) for x in args):
        raise _bad("git 参数不合法")
    repo = Path(repo_dir)
    result = _run(["git", "-C", str(repo), *args], timeout=timeout, handle=handle)
    result["stderr"] = _scrub(result.get("stderr", ""))
    return result
