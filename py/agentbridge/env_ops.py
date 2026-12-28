"""Python 环境体检、依赖安装与加速组件候选（K-02 / K-12 底座）。

这里只做只读探测和经门面执行的包操作：Python 探测、pip list/freeze/install
都通过 `facade.python_run` 走受控执行通道；安装前会先对比当前环境，默认
拒绝降级（避免把可用版本意外替换成旧版），失败时给出可读的权限/路径提示。
"""
from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import time
import urllib.parse
from pathlib import Path

from . import config, hostinfo, plugin_logs
from .output import CliError
from .tasks import CancelledError as TaskCancelled

MAX_PACKAGE_COUNT = 100
_VERSION_CODE = "import sys;print(sys.version.split()[0])"
_TORCH_CODE = (
    "import json,torch;print(json.dumps({'version':getattr(torch,'__version__',''),"
    "'cuda':bool(torch.cuda.is_available()),"
    "'cuda_version':getattr(getattr(torch,'version',None),'cuda',None)}))"
)

ALLOWED_START_ARGS = {
    "--use-sage-attention": "启用 SageAttention",
    "--use-flash-attention": "启用 FlashAttention",
    "--use-triton-backend": "启用 Triton 推理后端",
    "--use-pytorch-cross-attention": "使用 PyTorch 交叉注意力实现",
    "--disable-xformers": "禁用 xFormers",
    "--lowvram": "低显存模式",
    "--normalvram": "标准显存模式",
    "--highvram": "高显存模式",
    "--novram": "极低显存模式",
    "--cpu": "强制使用 CPU",
    "--fp16-unet": "UNet 使用 FP16",
    "--bf16-unet": "UNet 使用 BF16",
}

# 包名规格：只允许安全字符；禁止空白、分号、@ 直链、-r/-e 等选项。
_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")
_ALLOWED_SPEC_CHARS = re.compile(r"^[A-Za-z0-9._+*,\[\]<>=!~-]+$")
_OP_RE = re.compile(r"^(===|==|~=|!=|>=|<=|>|<)([A-Za-z0-9][A-Za-z0-9._+*-]*)$")
_DRIVE_LINE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_SENSITIVE_QUERY = {
    "token", "access_token", "api_key", "apikey", "key", "signature", "sig",
    "password", "secret", "auth", "authorization",
}


def normalize_name(name: str) -> str:
    """PEP 503 风格包名归一：大小写与 -_. 折叠。"""
    return re.sub(r"[-_.]+", "-", str(name or "").strip().lower())


def _bad(msg: str, hint: str = "") -> CliError:
    return CliError("bad_param", msg, hint=hint)


def _clean_tail(text, limit: int = 400) -> str:
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return ""
    return raw[-limit:]


def _scrub(text, secrets=()) -> str:
    out = str(text or "")
    for item in secrets:
        if isinstance(item, str) and len(item) >= 4:
            out = out.replace(item, "<已隐藏>")
    out = re.sub(r"(?i)(https?://)[^/\s@]+@", r"\1<已隐藏>@", out)
    out = re.sub(r"(?i)\b(password|token|secret|api[_-]?key|access_token|x-amz-signature|x-amz-credential|x-amz-security-token)(\s*[=:]\s*)[^\s&\"']+",
                 r"\1\2<已隐藏>", out)
    return _clean_tail_url_query(out)


def _clean_tail_url_query(text: str) -> str:
    """隐藏 URL 查询串中的敏感参数值（保留参数名便于诊断）。"""
    def repl(match):
        prefix, query = match.group(1), match.group(2)
        pairs = query.split("&")
        cleaned = []
        for pair in pairs:
            if "=" in pair:
                key, value = pair.split("=", 1)
                low = key.lower()
                if (low in _SENSITIVE_QUERY or "token" in low or "secret" in low
                        or "signature" in low or "credential" in low or "password" in low):
                    value = "<已隐藏>"
                cleaned.append(key + "=" + value)
            else:
                cleaned.append(pair)
        return prefix + "&".join(cleaned)
    return re.sub(r"(?i)(https?://[^\s?#\"']+\?)([^\s#\"']+)", repl, text)


def _looks_permission_error(text: str) -> bool:
    low = str(text or "").lower()
    return any(token in low for token in (
        "permission denied", "access is denied", "access denied", "winerror 5", "errno 13",
        "read-only file system", "permissionerror", "拒绝访问", "权限不足",
        "could not install packages due to an oserror", "not writable",
    ))


def _extract_version(text: str) -> str:
    raw = str(text or "").strip()
    for token in raw.replace(",", " ").split():
        found = re.search(r"\d+\.\d+(?:\.\d+)*", token)
        if found:
            return found.group(0)
    return ""


def _is_venv(path) -> bool:
    try:
        p = Path(path)
        parent = p.parent
        if (parent / "pyvenv.cfg").is_file():
            return True
        if parent.name.lower() in ("scripts", "bin") and (parent.parent / "pyvenv.cfg").is_file():
            return True
    except (OSError, ValueError):
        pass
    return False


def python_candidates(cfg: dict | None = None) -> list[dict]:
    """按优先级列出候选解释器（存在与否都列出，只读）。"""
    cfg = config.load() if cfg is None else cfg
    out: list[dict] = []
    seen: set[str] = set()

    def add(raw, source: str):
        text = str(raw or "").strip()
        if not text:
            return
        try:
            path = Path(os.path.expanduser(text))
        except (OSError, ValueError):
            return
        try:
            key = str(path.resolve(strict=False)).casefold()
        except (OSError, ValueError):
            key = str(path).casefold()
        if key in seen:
            return
        seen.add(key)
        try:
            exists = path.is_file()
        except OSError:
            exists = False
        out.append({
            "path": str(path),
            "source": source,
            "exists": bool(exists),
            "is_venv": _is_venv(path),
        })

    configured = str(cfg.get("comfy_python") or "").strip()
    if configured:
        add(configured, "config:comfy_python")

    comfy_raw = str(cfg.get("comfy_dir") or "").strip()
    if comfy_raw:
        try:
            comfy = Path(os.path.expanduser(comfy_raw))
        except (OSError, ValueError):
            comfy = None
        if comfy is not None:
            venv_names = ("venv", ".venv")
            for vname in venv_names:
                add(comfy / vname / "Scripts" / "python.exe", f"comfy_dir:{vname}")
                add(comfy / vname / "bin" / "python", f"comfy_dir:{vname}")
            add(comfy / "python_embeded" / "python.exe", "comfy_dir:python_embeded")
            add(comfy / "python_embedded" / "python.exe", "comfy_dir:python_embedded")

    for name in ("python", "python3"):
        found = shutil.which(name)
        if found:
            add(found, f"which:{name}")
    return out


def _probe_python(facade, path: str, source: str, is_venv: bool) -> dict:
    result = {
        "path": str(path or ""),
        "source": source,
        "version": "",
        "exists": False,
        "is_venv": bool(is_venv),
        "ok": False,
        "error": "",
    }
    if not result["path"]:
        result["error"] = "未提供 Python 解释器路径"
        return result
    try:
        result["exists"] = Path(result["path"]).is_file()
    except OSError:
        result["exists"] = False
    if not result["exists"]:
        result["error"] = "Python 解释器文件不存在"
        return result
    if facade is None:
        result["error"] = "缺少受控执行门面，无法读取 Python 版本"
        return result
    try:
        res = facade.python_run([result["path"], "-c", _VERSION_CODE], timeout=10.0)
    except CliError as exc:
        if exc.code == "permission_denied":
            raise
        result["error"] = exc.message or "探测 Python 超时或失败"
        return result
    except PermissionError as exc:
        raise CliError(
            "permission_denied",
            f"权限不足：无法运行 Python 解释器（{Path(result['path']).name}）：{type(exc).__name__}",
            hint="检查该解释器与所在目录的读取/执行权限。",
        ) from None
    except TaskCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - 探测失败降级成可读错误
        result["error"] = f"探测 Python 失败：{type(exc).__name__}"
        return result
    if not isinstance(res, dict):
        result["error"] = "Python 探测返回格式不正确"
        return result
    if res.get("rc") != 0:
        detail = _clean_tail(res.get("stderr") or res.get("stdout") or "", 160)
        result["error"] = f"Python 无法运行：{detail or '非零退出码'}"
        return result
    version = _extract_version(res.get("stdout"))
    if not version:
        result["error"] = "无法解析 Python 版本输出"
        return result
    result["version"] = version
    result["ok"] = True
    return result


def detect_python(facade, cfg=None) -> dict:
    """按配置 -> comfy_dir 虚拟环境 -> PATH 顺序探测解释器（只读）。"""
    candidates = python_candidates(cfg)
    existing = [item for item in candidates if item.get("exists")]
    if not existing:
        return {
            "path": "", "source": "", "version": "", "exists": False,
            "is_venv": False, "ok": False,
            "error": "未找到可用的 Python 解释器：请在设置页填写 comfy_python，或在 ComfyUI 目录下创建 venv，或把 Python 加入 PATH。",
        }
    last = None
    for item in existing:
        last = _probe_python(facade, item["path"], item["source"], item["is_venv"])
        if last.get("ok"):
            return last
    return last or {
        "path": "", "source": "", "version": "", "exists": False,
        "is_venv": False, "ok": False, "error": "未找到可用的 Python 解释器",
    }


# ---------- 版本与包名规格 ----------

def _version_split(raw) -> tuple[list[int] | None, str]:
    text = str(raw or "").strip().lower()
    if text.startswith("v"):
        text = text[1:]
    text = text.split("+", 1)[0]
    match = re.match(r"^(\d+(?:\.\d+)*)(.*)$", text)
    if not match:
        return None, text
    nums = [int(part) for part in match.group(1).split(".")]
    return nums, match.group(2)


def _suffix_key(suffix: str) -> tuple[int, int, int]:
    text = str(suffix or "").strip()
    if not text:
        return (1, 0, 0)
    match = re.match(r"^[._-]?(dev|alpha|a|beta|b|rc|c|pre|preview|post|rev|r)?[._-]?(\d*)", text)
    label = (match.group(1) or "") if match else ""
    num = int(match.group(2)) if match and match.group(2) else 0
    if label == "dev":
        return (0, 0, num)
    if label in ("alpha", "a"):
        return (0, 1, num)
    if label in ("beta", "b"):
        return (0, 2, num)
    if label in ("rc", "c", "pre", "preview"):
        return (0, 3, num)
    if label in ("post", "rev", "r"):
        return (2, 0, num)
    return (0, 4, num)


def _loose_tokens(raw) -> list[tuple[int, object]]:
    tokens = re.findall(r"\d+|[a-z]+", str(raw or "").lower())
    return [(0, int(tok)) if tok.isdigit() else (1, tok) for tok in tokens]


def compare_versions(a, b) -> int:
    """比较两个版本号：a<b 返回 -1，相等 0，a>b 返回 1。"""
    na, sa = _version_split(a)
    nb, sb = _version_split(b)
    if na is None or nb is None:
        ta, tb = _loose_tokens(a), _loose_tokens(b)
        return -1 if ta < tb else (1 if ta > tb else 0)
    width = max(len(na), len(nb))
    pa = na + [0] * (width - len(na))
    pb = nb + [0] * (width - len(nb))
    if pa != pb:
        return -1 if pa < pb else 1
    ka, kb = _suffix_key(sa), _suffix_key(sb)
    if ka != kb:
        return -1 if ka < kb else 1
    return 0


def parse_package_spec(raw) -> dict:
    """校验并解析包名规格，例如 `requests>=2.0`、`numpy==1.26.4`。"""
    if not isinstance(raw, str):
        raise _bad("包名规格必须是字符串", hint='示例："requests==2.31.0" 或 "torch>=2.1"。')
    text = raw.strip()
    if not text:
        raise _bad("包名规格不能为空", hint='示例："requests==2.31.0"。')
    if len(text) > 240:
        raise _bad("包名规格过长（上限 240 字符）", hint="只填写单个包名与版本约束。")
    if text.startswith("-"):
        raise _bad(f"包名规格不能以 - 开头：{text[:60]}", hint="不要填写 pip 选项（-r/-e/--index-url 等）。")
    if any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise _bad("包名规格不能包含空白或控制字符", hint='示例："requests==2.31.0"（不要留空格）。')
    if not _ALLOWED_SPEC_CHARS.match(text):
        raise _bad(
            f"包名规格包含不允许的字符：{text[:80]}",
            hint="只允许包名、版本号与 ==/>=/<=/~/= /!=/>/< 约束；不接受 URL、分号或命令。",
        )
    match = re.match(
        r"^([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)(\[[A-Za-z0-9._-]+(?:,[A-Za-z0-9._-]+)*\])?(.*)$",
        text,
    )
    if not match:
        raise _bad(f"包名规格不合法：{text[:80]}", hint='示例："requests==2.31.0"。')
    name, extras, rest = match.group(1), match.group(2), match.group(3)
    if not _NAME_RE.match(name):
        raise _bad(f"包名不合法：{name[:80]}", hint="包名只允许字母、数字、点、下划线和连字符。")
    if rest.startswith("@") or "://" in rest or ";" in rest:
        raise _bad("不支持 URL 直链或环境标记写法", hint="请改用 name==version 或安全版本约束。")
    constraints = _parse_constraints(rest)
    if rest and not constraints:
        raise _bad(f"版本约束格式不合法：{text[:80]}")
    pinned = bool(
        len(constraints) == 1
        and constraints[0]["op"] in ("==", "===")
        and "*" not in constraints[0]["version"]
    )
    return {
        "raw": text,
        "name": name,
        "normalized": normalize_name(name),
        "extras": (extras or "").strip("[]"),
        "constraints": constraints,
        "pinned": pinned,
    }


def _parse_constraints(rest: str) -> list[dict]:
    constraints: list[dict] = []
    if not rest:
        return constraints
    for part in rest.split(","):
        if not part:
            raise _bad(f"版本约束格式不合法：{rest[:80]}", hint='示例："numpy==1.26.4" 或 "torch>=2.1,<3"。')
        op_match = _OP_RE.match(part)
        if not op_match:
            raise _bad(
                f"版本约束格式不合法：{part[:60]}",
                hint='版本约束只支持 ==/===/!=/>=/<=/>/</~=，例如 "torch>=2.1,<3"。',
            )
        op, version = op_match.group(1), op_match.group(2)
        if "*" in version and not (op in ("==", "!=") and version.count("*") == 1 and version.endswith("*")):
            raise _bad(f"通配符只允许出现在 ==/!= 末尾：{part[:60]}", hint="例如 ==1.2.*。")
        constraints.append({"op": op, "version": version})
    return constraints


def _equal_version(version: str, target: str) -> bool:
    # 无本地标记的公开版本可匹配带标记的构建；显式指定 +cuXXX 时必须一致。
    if "+" in target:
        def local(value):
            return re.sub(r"[-_]", ".", value.partition("+")[2].lower())
        if local(version) != local(target):
            return False
    return compare_versions(version, target) == 0


def satisfies_spec(installed, spec) -> bool:
    """判断已安装版本是否满足规格（传入规格字符串、约束串或 parse_package_spec 结果）。"""
    if not installed:
        return False
    if isinstance(spec, dict):
        parsed = spec
    else:
        text = str(spec or "").strip()
        if text.startswith(("==", "===", "~=", "!=", ">=", "<=", ">", "<")):
            parsed = {"constraints": _parse_constraints(text)}
        else:
            parsed = parse_package_spec(text)
    version = str(installed).strip()
    for item in parsed.get("constraints") or []:
        op = item["op"]
        target = item["version"]
        if op == "===":
            if version.lower() != target.lower():
                return False
        elif op == "==":
            if "*" in target:
                prefix = target.rstrip("*").rstrip(".")
                if not (version == prefix or version.startswith(prefix + ".")):
                    return False
            elif not _equal_version(version, target):
                return False
        elif op == "!=":
            if "*" in target:
                prefix = target.rstrip("*").rstrip(".")
                if version == prefix or version.startswith(prefix + "."):
                    return False
            elif _equal_version(version, target):
                return False
        elif op == ">=":
            if compare_versions(version, target) < 0:
                return False
        elif op == "<=":
            if compare_versions(version, target) > 0:
                return False
        elif op == ">":
            if compare_versions(version, target) <= 0:
                return False
        elif op == "<":
            if compare_versions(version, target) >= 0:
                return False
        elif op == "~=":
            if compare_versions(version, target) < 0:
                return False
            nums, _suffix = _version_split(target)
            if nums and len(nums) >= 2:
                upper = list(nums[:-1])
                upper[-1] += 1
                if compare_versions(version, ".".join(str(x) for x in upper)) >= 0:
                    return False
        else:
            return False
    return True


def parse_requirements_text(text: str) -> tuple[list[dict], int]:
    """解析 requirements 文本，返回（可比对条目, 跳过行数）。"""
    entries: list[dict] = []
    skipped = 0
    if not isinstance(text, str):
        return entries, skipped
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        low = line.lower()
        if (line.startswith("-") or "://" in line or low.startswith("git+")
                or " @ " in line or ";" in line or line.startswith((".", "/", "\\"))
                or _DRIVE_LINE_RE.match(line)):
            skipped += 1
            continue
        normalized = re.sub(r"\s*(===|==|~=|!=|>=|<=|>|<)\s*", r"\1", line)
        if any(ch.isspace() for ch in normalized) or ";" in normalized:
            skipped += 1
            continue
        try:
            parsed = parse_package_spec(normalized)
        except CliError:
            skipped += 1
            continue
        entries.append({
            "raw": normalized,
            "name": parsed["name"],
            "normalized": parsed["normalized"],
            "extras": parsed["extras"],
            "constraints": parsed["constraints"],
            "pinned": parsed["pinned"],
        })
    return entries, skipped


# ---------- 包列表 / 安装 / 卸载 / 导出 ----------

def package_versions(facade, python, handle=None) -> dict:
    """读取解释器已安装包：`{ok, python, versions, items, count, error}`。"""
    path = str(python or "").strip()
    result = {"python": path, "ok": False, "versions": {}, "packages": {},
              "items": [], "count": 0, "error": ""}
    if not path:
        result["error"] = "未提供 Python 解释器路径"
        return result
    if facade is None:
        result["error"] = "缺少受控执行门面，无法读取已安装包"
        return result
    if handle is not None:
        handle.check_cancel()
    argv = [path, "-m", "pip", "list", "--format=json", "--disable-pip-version-check"]
    try:
        res = facade.python_run(argv, timeout=60.0, handle=handle)
    except CliError as exc:
        if exc.code == "permission_denied":
            raise
        result["error"] = exc.message or "读取已安装包失败"
        return result
    except PermissionError as exc:
        raise CliError(
            "permission_denied",
            f"权限不足：无法运行 Python 的 pip（{Path(path).name}）：{type(exc).__name__}",
            hint="检查 Python 环境目录与解释器的读取/执行权限。",
        ) from None
    except TaskCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - 返回可读错误而不是崩溃
        result["error"] = f"读取已安装包失败：{type(exc).__name__}"
        return result
    if not isinstance(res, dict):
        result["error"] = "pip list 返回格式不正确"
        return result
    if res.get("rc") != 0:
        detail = _clean_tail(res.get("stderr") or res.get("stdout") or "", 300)
        result["error"] = f"pip list 失败（退出码 {res.get('rc')}）：{_scrub(detail) or '未知错误'}"
        return result
    raw = str(res.get("stdout") or "").strip()
    data = None
    try:
        data = json.loads(raw)
    except ValueError:
        start, end = raw.find("["), raw.rfind("]")
        if start >= 0 and end > start:
            try:
                data = json.loads(raw[start:end + 1])
            except ValueError:
                data = None
    if not isinstance(data, list):
        result["error"] = "pip list 输出不是合法 JSON"
        return result
    versions: dict[str, str] = {}
    items: list[dict] = []
    for row in data:
        if not isinstance(row, dict):
            continue
        name = row.get("name")
        version = row.get("version")
        if not isinstance(name, str) or not name.strip() or not isinstance(version, str):
            continue
        name = name.strip()
        version = version.strip()
        if not version:
            continue
        versions[normalize_name(name)] = version
        items.append({"name": name, "version": version})
    items.sort(key=lambda item: item["name"].casefold())
    package_map: dict[str, str] = {}
    for item in items:
        package_map[item["name"]] = item["version"]
        package_map.setdefault(normalize_name(item["name"]), item["version"])
    result.update({
        "ok": True, "versions": versions, "items": items,
        "packages": package_map, "count": len(items),
    })
    return result


def _clean_index_url(raw) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise _bad("index_url 必须是字符串")
    text = raw.strip()
    if not text:
        return None
    if len(text) > 512 or any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise _bad("index_url 不合法（过长或包含空白/控制字符）")
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        raise _bad("index_url 不是有效 URL") from None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise _bad("index_url 只接受 http(s) 地址")
    if parsed.username is not None or parsed.password is not None:
        raise _bad("index_url 不能包含用户名或密码", hint="索引地址不要内嵌凭据。")
    if parsed.query:
        raise _bad("index_url 不能包含查询参数", hint="索引地址不要带 token 等查询参数；可使用无凭据的镜像地址。")
    if parsed.fragment:
        raise _bad("index_url 不能包含片段")
    return text


def _clean_proxy(raw) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise _bad("proxy 必须是字符串")
    text = raw.strip()
    if not text:
        return None
    if len(text) > 512 or any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise _bad("proxy 不合法（过长或包含空白/控制字符）")
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        raise _bad("proxy 不是有效地址") from None
    if parsed.scheme not in ("http", "https", "socks5", "socks5h") or not parsed.hostname:
        raise _bad("proxy 只支持 http/https/socks5/socks5h 且必须包含主机")
    return text


def _clean_extra_args(raw) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise _bad("extra_args 必须是字符串列表")
    if len(raw) > 32:
        raise _bad("extra_args 最多 32 项")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise _bad("extra_args 只能包含字符串")
        text = item.strip()
        if not text or len(text) > 200 or any(ch.isspace() or ord(ch) < 32 for ch in text):
            raise _bad(f"extra_args 项不合法：{text[:60]}")
        if not re.match(r"^-{1,2}[A-Za-z0-9][A-Za-z0-9._-]*(?:=[A-Za-z0-9._:/@+~-]+)?$", text):
            raise _bad(f"extra_args 项不合法：{text[:60]}", hint="只填写 pip 选项（如 --no-build-isolation）。")
        out.append(text)
    return out


def _display_argv(argv: list[str], proxy: str | None) -> list[str]:
    out: list[str] = []
    secrets = (proxy,) if proxy else ()
    for item in argv:
        if proxy and item == proxy:
            out.append("<代理已隐藏>")
        else:
            out.append(_scrub(item, secrets))
    return out


def _validate_python_path(python) -> str:
    path = str(python or "").strip()
    if not path:
        raise _bad("缺少 Python 解释器路径")
    return path


def _verify_installed(facade, path, parsed_specs, handle):
    if handle is not None:
        handle.update(detail="复检已安装的包版本…", progress=95)
    current = package_versions(facade, path, handle=handle)
    if not current.get("ok"):
        raise CliError("pip_verify_failed", "安装后无法读取包列表，尚未确认安装结果。",
                       hint="检查该解释器的 pip 后重新体检。")
    mismatches = []
    for spec in parsed_specs:
        actual = current["versions"].get(spec["normalized"], "")
        if not satisfies_spec(actual, spec):
            mismatches.append(f"{spec['raw']}（实际：{actual or '未安装'}）")
    if mismatches:
        raise CliError("pip_verify_failed", f"安装后复检有 {len(mismatches)} 项不符：" + "、".join(mismatches[:5]),
                       hint="检查解释器、可用构建和版本冲突，重新体检后再试。")
    return len(parsed_specs)


def install_packages(facade, python, packages, *, index_url=None, proxy=None, force=False,
                     pre=False, no_deps=False, upgrade=False, allow_downgrade=False,
                     extra_args=None, handle=None) -> dict:
    """安装指定包。默认在检测到降级时拒绝，且不回显代理凭据。"""
    path = _validate_python_path(python)
    if not isinstance(packages, (list, tuple)):
        raise _bad("packages 必须是字符串列表")
    if not packages:
        raise _bad("packages 不能为空")
    if len(packages) > MAX_PACKAGE_COUNT:
        raise _bad(f"一次最多安装 {MAX_PACKAGE_COUNT} 个包")
    specs: list[str] = []
    parsed_specs: list[dict] = []
    for item in packages:
        parsed = parse_package_spec(item)
        specs.append(parsed["raw"])
        parsed_specs.append(parsed)
    url = _clean_index_url(index_url)
    proxy_value = _clean_proxy(proxy)
    extras = _clean_extra_args(extra_args)
    if handle is not None:
        handle.check_cancel()
        handle.update(detail="正在读取当前已安装包…", progress=5)

    current = package_versions(facade, path, handle=handle)
    if not current.get("ok"):
        raise CliError(
            "pip_list_failed",
            f"无法读取当前环境已安装包，已中止安装：{current.get('error') or 'pip list 失败'}",
            hint="先确认该 Python 的 pip 可正常工作（可手动运行 python -m pip list），再重试安装。",
        )
    installed = current["versions"]
    changes: list[dict] = []
    downgrades: list[dict] = []
    for parsed in parsed_specs:
        name = parsed["name"]
        norm = parsed["normalized"]
        installed_version = installed.get(norm, "")
        action = "install"
        target_version = ""
        if parsed["pinned"]:
            target_version = parsed["constraints"][0]["version"]
            if not installed_version:
                action = "install"
            else:
                cmp = compare_versions(installed_version, target_version)
                if cmp == 0:
                    action = "reinstall" if force else ("unchanged" if satisfies_spec(installed_version, parsed) else "change")
                elif cmp > 0:
                    action = "downgrade"
                    downgrades.append({"name": name, "from": installed_version, "to": target_version})
                else:
                    action = "upgrade"
        else:
            if not installed_version:
                action = "install"
            elif parsed["constraints"] and not satisfies_spec(installed_version, parsed):
                action = "change"
            else:
                action = "reinstall" if (force or upgrade) else "unchanged"
        changes.append({
            "name": name, "spec": parsed["raw"], "action": action,
            "from": installed_version, "to": target_version,
        })
    if downgrades and allow_downgrade is not True:
        listed = "；".join(f"{item['name']} {item['from']} -> {item['to']}" for item in downgrades[:10])
        raise CliError(
            "downgrade_refused",
            f"安装被拒绝：目标版本会导致以下包降级（默认不主动降级）：{listed}",
            hint="确认确实需要降级时，显式传入 allow_downgrade=true 后重试；否则请改用不低于当前版本的版本约束。",
            data={"downgrades": downgrades},
        )

    argv = [path, "-m", "pip", "install", "--disable-pip-version-check", "--no-input"]
    if url:
        argv += ["--index-url", url]
    if proxy_value:
        argv += ["--proxy", proxy_value]
    if pre:
        argv.append("--pre")
    if no_deps:
        argv.append("--no-deps")
    if upgrade:
        argv.append("--upgrade")
    if force:
        argv.append("--force-reinstall")
    argv += extras
    argv += specs
    if handle is not None:
        handle.update(detail=f"正在安装 {len(specs)} 个包…", progress=15)
    cwd = None
    comfy_raw = str(config.load().get("comfy_dir") or "").strip()
    if comfy_raw:
        try:
            candidate = Path(os.path.expanduser(comfy_raw))
            if candidate.is_dir():
                cwd = str(candidate)
        except (OSError, ValueError):
            cwd = None
    secrets = [proxy_value] if proxy_value else []
    try:
        res = facade.python_run(argv, cwd=cwd, timeout=600.0, handle=handle)
    except CliError as exc:
        if exc.code == "permission_denied":
            raise
        detail = _scrub(exc.message, secrets)
        if _looks_permission_error(detail):
            raise CliError(
                "pip_failed",
                f"pip 安装失败（权限不足/环境目录不可写）：{detail}",
                hint=("环境目录不可写或权限不足：请确认当前账户对该 Python 环境目录有写权限，"
                      "并关闭占用该环境的进程后重试。"),
            ) from None
        raise CliError(
            "pip_failed",
            f"pip 安装失败：{detail}",
            hint=exc.hint or "检查网络与 Python 环境后重试。",
        ) from None
    except PermissionError as exc:
        raise CliError(
            "permission_denied",
            f"权限不足：无法在该 Python 环境安装包（{Path(path).name}）：{type(exc).__name__}",
            hint="环境目录不可写或权限不足：请确认当前账户对该 Python 环境目录有写权限，并关闭占用该环境的进程后重试。",
        ) from None
    except OSError as exc:
        raise CliError(
            "exec_failed",
            f"无法启动 Python 执行 pip：{type(exc).__name__}",
            hint="确认解释器路径存在且可执行。",
        ) from None
    except TaskCancelled:
        raise
    if not isinstance(res, dict):
        raise CliError("pip_failed", "pip 返回格式不正确")
    stdout = _clean_tail(res.get("stdout"), 2000)
    stderr = _clean_tail(res.get("stderr"), 2000)
    if res.get("rc") != 0:
        detail_raw = _clean_tail((res.get("stderr") or res.get("stdout") or "").strip(), 500)
        detail = _scrub(detail_raw, secrets)
        permission = _looks_permission_error(detail)
        hint = "检查网络、索引地址与版本约束后重试；默认不主动降级已有包。"
        if permission:
            hint = ("环境目录不可写或权限不足：请确认当前账户对该 Python 环境目录有写权限，"
                    "并关闭占用该环境的进程后重试。")
            message = f"pip 安装失败（权限不足/环境目录不可写）：{detail or '权限不足'}"
        else:
            message = f"pip 安装失败（退出码 {res.get('rc')}）：{detail or '未知错误'}"
        raise CliError("pip_failed", message, hint=hint, data={
            "rc": res.get("rc"),
            "command": _display_argv(argv, proxy_value),
            "stdout": _scrub(stdout, secrets),
            "stderr": _scrub(stderr, secrets),
            "changes": changes,
        })
    verified = _verify_installed(facade, path, parsed_specs, handle)
    return {
        "ok": True, "verified_count": verified,
        "python": path,
        "packages": specs,
        "changes": changes,
        "downgraded": [
            {"name": item["name"], "from": item["from"], "to": item["to"]}
            for item in changes if item.get("action") == "downgrade"
        ],
        "index_url": url or "",
        "proxy_set": bool(proxy_value),
        "rc": res.get("rc", 0),
        "stdout": _scrub(stdout, secrets),
        "stderr": _scrub(stderr, secrets),
        "command": _display_argv(argv, proxy_value),
        "allow_downgrade": allow_downgrade is True,
    }


def sync_packages(facade, python, specs, *, allow_downgrade=False, handle=None) -> dict:
    """快照与配方按安装上限分批；末批的依赖解析也可能改动前批结果。"""
    changes, downgraded = [], []
    for start in range(0, len(specs), MAX_PACKAGE_COUNT):
        result = install_packages(facade, python, specs[start:start + MAX_PACKAGE_COUNT],
                                  allow_downgrade=allow_downgrade, handle=handle)
        changes.extend(result["changes"])
        downgraded.extend(result["downgraded"])
    if len(specs) > MAX_PACKAGE_COUNT:
        _verify_installed(facade, python, [parse_package_spec(s) for s in specs], handle)
    return {"changes": changes, "downgraded": downgraded}


def uninstall_packages(facade, python, names, handle=None) -> dict:
    """卸载指定包（名称必须是纯包名，不接受选项/规格）。"""
    path = _validate_python_path(python)
    if not isinstance(names, (list, tuple)):
        raise _bad("names 必须是包名字符串列表")
    if not names:
        raise _bad("names 不能为空")
    if len(names) > 64:
        raise _bad("一次最多卸载 64 个包")
    cleaned: list[str] = []
    for item in names:
        if not isinstance(item, str):
            raise _bad("包名必须是字符串")
        text = item.strip()
        if not _NAME_RE.match(text):
            raise _bad(f"包名不合法：{text[:80]}", hint="卸载只接受纯包名，不接受版本约束或选项。")
        cleaned.append(text)
    if handle is not None:
        handle.check_cancel()
        handle.update(detail=f"正在卸载 {len(cleaned)} 个包…", progress=10)
    argv = [path, "-m", "pip", "uninstall", "-y", "--disable-pip-version-check", *cleaned]
    try:
        res = facade.python_run(argv, timeout=300.0, handle=handle)
    except CliError as exc:
        if exc.code == "permission_denied":
            raise
        detail = _scrub(exc.message)
        if _looks_permission_error(detail):
            raise CliError(
                "pip_failed",
                f"pip 卸载失败（权限不足/环境目录不可写）：{detail}",
                hint=("环境目录不可写或权限不足：请确认当前账户对该 Python 环境目录有写权限，"
                      "并关闭占用该环境的进程后重试。"),
            ) from None
        raise CliError(
            "pip_failed",
            f"pip 卸载失败：{detail}",
            hint=exc.hint or "检查 Python 环境后重试。",
        ) from None
    except PermissionError as exc:
        raise CliError(
            "permission_denied",
            f"权限不足：无法卸载该 Python 环境的包（{Path(path).name}）：{type(exc).__name__}",
            hint="环境目录不可写或权限不足：请确认当前账户对该 Python 环境目录有写权限后重试。",
        ) from None
    except TaskCancelled:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CliError("pip_failed", f"pip 卸载失败：{type(exc).__name__}") from None
    if not isinstance(res, dict):
        raise CliError("pip_failed", "pip 返回格式不正确")
    stdout = _clean_tail(res.get("stdout"), 2000)
    stderr = _clean_tail(res.get("stderr"), 2000)
    if res.get("rc") != 0:
        detail = _scrub(_clean_tail((res.get("stderr") or res.get("stdout") or "").strip(), 500))
        hint = "检查包名后重试；部分包可能被其他依赖锁定。"
        message = f"pip 卸载失败（退出码 {res.get('rc')}）：{detail or '未知错误'}"
        if _looks_permission_error(detail):
            message = f"pip 卸载失败（权限不足/环境目录不可写）：{detail or '权限不足'}"
            hint = ("环境目录不可写或权限不足：请确认当前账户对该 Python 环境目录有写权限，"
                    "并关闭占用该环境的进程后重试。")
        raise CliError("pip_failed", message, hint=hint, data={
            "rc": res.get("rc"), "stdout": _scrub(stdout), "stderr": _scrub(stderr),
        })
    return {
        "ok": True, "python": path, "removed": cleaned,
        "rc": res.get("rc", 0), "stdout": _scrub(stdout), "stderr": _scrub(stderr),
    }


def _read_text_file(facade, raw_path) -> str:
    text_path = str(raw_path or "").strip()
    if not text_path:
        raise _bad("缺少 requirements 文件路径")
    if facade is not None and hasattr(facade, "fs_read_text"):
        try:
            return facade.fs_read_text(text_path, max_bytes=2 * 1024 * 1024)
        except CliError as exc:
            if exc.code == "not_found":
                raise CliError(
                    "not_found",
                    f"找不到依赖文件：{Path(text_path).name}",
                    hint="确认文件存在且在允许读取的目录内（例如 ComfyUI 安装目录）。",
                ) from None
            raise
    path = Path(text_path)
    if not path.is_file():
        raise CliError(
            "not_found",
            f"找不到依赖文件：{path.name}",
            hint="确认 ComfyUI 目录下的 requirements.txt 是否存在，以及该路径是否有读取权限。",
        )
    try:
        if path.stat().st_size > 2 * 1024 * 1024:
            raise CliError("too_large", "依赖文件超过 2 MiB 上限")
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except CliError:
        raise
    except OSError as exc:
        raise CliError(
            "read_failed",
            f"无法读取依赖文件：{path.name}（{type(exc).__name__}）",
            hint="检查文件读取权限后再试。",
        ) from None


def install_requirements(facade, python, req_path, *, index_url=None, proxy=None,
                         handle=None, allow_downgrade=False) -> dict:
    """读取 requirements 文件并安装其中可解析的条目，跳过 -r/URL/环境标记行。"""
    path = _validate_python_path(python)
    text = _read_text_file(facade, req_path)
    entries, skipped = parse_requirements_text(text)
    specs = [item["raw"] for item in entries]
    if not specs:
        return {
            "ok": True, "python": path, "requirements_path": str(req_path),
            "packages": [], "skipped": skipped, "result": None,
            "message": f"没有可安装的依赖条目（跳过 {skipped} 行）",
        }
    if handle is not None:
        handle.update(detail=f"解析到 {len(specs)} 个依赖，准备安装…", progress=5)
    result = install_packages(
        facade, path, specs, index_url=index_url, proxy=proxy,
        allow_downgrade=allow_downgrade, handle=handle,
    )
    return {
        "ok": True, "python": path, "requirements_path": str(req_path),
        "packages": specs, "skipped": skipped, "result": result,
    }


def export_requirements(facade, python, handle=None) -> dict:
    """导出已安装包为 requirements 文本（pip freeze，失败回退 pip list）。"""
    path = _validate_python_path(python)
    if facade is None:
        raise CliError("bad_param", "缺少受控执行门面，无法导出依赖")
    if handle is not None:
        handle.check_cancel()
        handle.update(detail="正在导出已安装包…", progress=15)
    freeze_error = ""
    freeze_res = None
    try:
        freeze_res = facade.python_run(
            [path, "-m", "pip", "freeze", "--disable-pip-version-check"],
            timeout=60.0, handle=handle,
        )
    except CliError as exc:
        if exc.code == "permission_denied":
            raise
        freeze_error = exc.message or "pip freeze 失败"
    except TaskCancelled:
        raise
    except Exception as exc:  # noqa: BLE001
        freeze_error = f"{type(exc).__name__}"
    lines: list[str] = []
    if isinstance(freeze_res, dict) and freeze_res.get("rc") == 0:
        for raw_line in str(freeze_res.get("stdout") or "").splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("#", "-")) or " @ " in line:
                continue
            if "==" not in line:
                continue
            name, _sep, version = line.partition("==")
            name = name.strip()
            version = version.strip().split(";", 1)[0].strip()
            if (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name)
                    and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+*-]*", version)):
                lines.append(f"{name}=={version}")
    if not lines:
        listed = package_versions(facade, path, handle=handle)
        if listed.get("ok"):
            for item in listed.get("items") or []:
                name, version = str(item.get("name") or ""), str(item.get("version") or "")
                if (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name)
                        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+*-]*", version)):
                    lines.append(f"{name}=={version}")
        else:
            detail = freeze_error
            if isinstance(freeze_res, dict) and freeze_res.get("rc") not in (None, 0):
                detail = _scrub(_clean_tail(freeze_res.get("stderr") or freeze_res.get("stdout") or "", 300))
                detail = f"pip freeze 退出码 {freeze_res.get('rc')}：{detail}"
            raise CliError(
                "pip_failed",
                f"导出 requirements 失败：{detail or listed.get('error') or '无法读取已安装包'}",
                hint="确认该 Python 的 pip 可用后重试。",
            )
    lines = sorted(set(lines), key=lambda item: item.lower())
    if handle is not None:
        handle.update(detail=f"已导出 {len(lines)} 个包", progress=95)
    return {"requirements": ("\n".join(lines) + "\n") if lines else "", "count": len(lines)}


# ---------- 体检 ----------

def _python_dev_info(python_path) -> dict:
    result = {"checked": False, "python_h": False, "libs": False, "ok": False}
    if not python_path:
        return result
    try:
        exe = Path(python_path)
        if not exe.is_file():
            return result
    except (OSError, ValueError):
        return result
    roots: list[Path] = []
    for candidate in (exe.parent, exe.parent.parent):
        if candidate not in roots:
            roots.append(candidate)
    for root in list(roots):
        try:
            cfg_file = root / "pyvenv.cfg"
            if cfg_file.is_file():
                for line in cfg_file.read_text(encoding="utf-8", errors="replace").splitlines():
                    if line.strip().lower().startswith("home") and "=" in line:
                        raw = line.split("=", 1)[1].strip()
                        if raw:
                            home = Path(raw)
                            if home.is_dir() and home not in roots:
                                roots.append(home)
        except (OSError, ValueError):
            continue
    result["checked"] = True
    for root in roots:
        try:
            include = root / "include"
            if include.is_dir():
                if (include / "Python.h").is_file():
                    result["python_h"] = True
                if not result["python_h"]:
                    for child in include.iterdir():
                        try:
                            if child.is_dir() and (child / "Python.h").is_file():
                                result["python_h"] = True
                                break
                        except OSError:
                            continue
            if (root / "Include" / "Python.h").is_file():
                result["python_h"] = True
            libs = root / "libs"
            if libs.is_dir():
                for child in libs.iterdir():
                    try:
                        name = child.name.lower()
                        if child.is_file() and name.startswith("python") and (
                                name.endswith(".lib") or name.endswith(".dll") or name.endswith(".a")):
                            result["libs"] = True
                            break
                    except OSError:
                        continue
            lib = root / "lib"
            if not result["libs"] and lib.is_dir():
                for child in lib.iterdir():
                    try:
                        name = child.name.lower()
                        if child.is_file() and "python" in name and (
                                name.endswith(".so") or ".so." in name
                                or name.endswith(".a") or name.endswith(".dll") or name.endswith(".lib")):
                            result["libs"] = True
                            break
                    except OSError:
                        continue
        except OSError:
            continue
    result["ok"] = bool(result["python_h"] and result["libs"])
    return result


def _probe_torch(facade, python_path, installed_version, enabled: bool) -> dict:
    info = {
        "installed": bool(installed_version),
        "version": str(installed_version or ""),
        "cuda": None,
        "cuda_version": "",
        "error": "",
    }
    if not info["installed"]:
        info["cuda"] = False
        return info
    if not enabled:
        return info
    if facade is None:
        info["error"] = "缺少受控执行门面，未探测 CUDA"
        return info
    try:
        res = facade.python_run([python_path, "-c", _TORCH_CODE], timeout=20.0)
    except CliError as exc:
        if exc.code == "permission_denied":
            raise
        info["error"] = exc.message or "PyTorch 探测失败"
        info["cuda"] = None
        return info
    except TaskCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - 探测失败降级为 warning
        info["error"] = f"{type(exc).__name__}"
        info["cuda"] = None
        return info
    if not isinstance(res, dict) or res.get("rc") != 0:
        detail = ""
        if isinstance(res, dict):
            detail = _clean_tail(res.get("stderr") or res.get("stdout") or "", 160)
        info["error"] = detail or "PyTorch 探测返回非零退出码"
        info["cuda"] = None
        return info
    raw = str(res.get("stdout") or "").strip()
    line = next((part for part in reversed(raw.splitlines()) if part.strip()), "")
    try:
        payload = json.loads(line)
    except ValueError:
        info["error"] = "PyTorch 探测输出不是合法 JSON"
        info["cuda"] = None
        return info
    if not isinstance(payload, dict):
        info["error"] = "PyTorch 探测输出格式不正确"
        info["cuda"] = None
        return info
    reported = payload.get("version")
    if isinstance(reported, str) and reported.strip():
        info["version"] = reported.strip()
    cuda = payload.get("cuda")
    info["cuda"] = bool(cuda) if isinstance(cuda, bool) else None
    cuda_version = payload.get("cuda_version")
    if isinstance(cuda_version, str):
        info["cuda_version"] = cuda_version
    return info


def inspect_environment(facade, *, python=None, probe_torch=True) -> dict:
    """只读体检：Python、requirements、已装包、torch/CUDA、开发文件、GPU 与问题列表。"""
    cfg = config.load()
    issues: list[dict] = []

    def add_issue(severity: str, code: str, message: str, suggestion: str):
        issues.append({
            "severity": severity, "code": code,
            "message": message, "suggestion": suggestion,
        })

    comfy_raw = str(cfg.get("comfy_dir") or "").strip()
    comfy_path: Path | None = None
    comfy_configured = bool(comfy_raw)
    comfy_exists = False
    if comfy_configured:
        try:
            comfy_path = Path(os.path.expanduser(comfy_raw))
            comfy_exists = comfy_path.is_dir()
        except (OSError, ValueError):
            comfy_path = None
            comfy_exists = False
        if not comfy_exists:
            add_issue(
                "error", "comfy_dir_missing",
                f"ComfyUI 目录不存在或不是文件夹：{comfy_raw}。",
                "检查设置页的 comfy_dir 是否指向正确的 ComfyUI 安装目录。",
            )
    else:
        add_issue(
            "warning", "comfy_dir_unset",
            "尚未配置 ComfyUI 目录（comfy_dir 为空），无法解析 requirements.txt 与自定义节点。",
            "打开设置页填写 ComfyUI 安装目录，或使用首次设置向导扫描已有安装。",
        )

    if python:
        try:
            py_path = Path(os.path.expanduser(str(python)))
        except (OSError, ValueError):
            py_path = Path(str(python))
        py = _probe_python(facade, str(py_path), "requested", _is_venv(py_path))
    else:
        py = detect_python(facade, cfg)
    if not py.get("ok"):
        if py.get("exists"):
            add_issue(
                "error", "python_probe_failed",
                f"Python 解释器无法运行：{py.get('path') or '未知路径'}（{py.get('error') or '探测失败'}）。",
                "确认该解释器完整可用，或在设置页改填其他 Python 路径。",
            )
        else:
            add_issue(
                "error", "python_not_found",
                f"未找到可用的 Python 解释器：{py.get('error') or '没有候选路径'}。",
                "在设置页填写 comfy_python，或安装 Python / 创建 venv 后重试。",
            )

    req_info = {
        "path": "", "exists": False, "count": 0, "skipped": 0,
        "entries": [], "error": "",
    }
    req_entries: list[dict] = []
    if comfy_exists and comfy_path is not None:
        req_path = comfy_path / "requirements.txt"
        req_info["path"] = str(req_path)
        try:
            req_exists = req_path.is_file()
        except OSError:
            req_exists = False
        req_info["exists"] = req_exists
        if req_exists:
            try:
                req_text = req_path.read_text(encoding="utf-8-sig", errors="replace")
            except OSError as exc:
                req_info["error"] = f"无法读取（{type(exc).__name__}）"
                add_issue(
                    "warning", "requirements_unreadable",
                    f"无法读取依赖文件：{req_path}（{type(exc).__name__}）。",
                    "检查该文件的读取权限，或确认 ComfyUI 目录是否选错。",
                )
            else:
                req_entries, skipped = parse_requirements_text(req_text)
                req_info["count"] = len(req_entries)
                req_info["skipped"] = skipped
                if skipped:
                    add_issue(
                        "info", "requirements_skipped",
                        f"requirements.txt 跳过了 {skipped} 行无法比对的内容（-r/URL/环境标记/路径等）。",
                        "这些条目不会自动安装；如需要请手工确认来源并单独安装。",
                    )
        elif not req_info["error"]:
            add_issue(
                "info", "requirements_missing",
                f"ComfyUI 目录下未找到 requirements.txt：{req_path}。",
                "如果这是精简版或自定义安装可忽略；否则确认 comfy_dir 是否选错。",
            )

    packages = {"count": 0, "items": [], "error": ""}
    installed: dict[str, str] = {}
    installed_display: dict[str, str] = {}
    if py.get("ok"):
        pv = package_versions(facade, py["path"])
        if pv.get("ok"):
            packages = {"count": pv["count"], "items": pv["items"], "error": ""}
            installed = pv["versions"]
            installed_display = {normalize_name(item["name"]): item["name"] for item in pv["items"]}
        else:
            packages["error"] = pv.get("error") or "读取已安装包失败"
            add_issue(
                "warning", "pip_list_failed",
                f"读取已安装包失败：{packages['error']}。",
                "确认该 Python 的 pip 可用（可运行 python -m pip list），或在设置页切换解释器后重新体检。",
            )
    else:
        packages["error"] = "未找到可用的 Python，跳过已安装包读取"

    missing: list[dict] = []
    mismatched: list[dict] = []
    for entry in req_entries:
        installed_version = installed.get(entry["normalized"], "")
        status = "ok"
        if not py.get("ok") or packages.get("error"):
            status = "unknown"
        elif not installed_version:
            status = "missing"
            missing.append({"name": entry["name"], "spec": entry["raw"], "installed": ""})
            add_issue(
                "error", "package_missing",
                f"缺少依赖包：{entry['raw']}（未安装 {entry['name']}）。",
                f"在「安装依赖」中安装缺失包，或运行 pip install {entry['raw']}。",
            )
        elif entry["constraints"] and not satisfies_spec(installed_version, entry):
            status = "mismatch"
            mismatched.append({
                "name": entry["name"], "spec": entry["raw"], "installed": installed_version,
            })
            add_issue(
                "warning", "package_version_mismatch",
                f"依赖版本不符：{entry['name']} 已安装 {installed_version}，requirements.txt 要求 {entry['raw']}。",
                "确认版本约束；如需调整请显式安装目标版本（默认不主动降级）。",
            )
        req_info["entries"].append({
            "name": entry["name"], "spec": entry["raw"],
            "installed": installed_version, "status": status,
        })

    torch_info = _probe_torch(facade, py.get("path") if py.get("ok") else "",
                              installed.get("torch", ""), bool(probe_torch))
    if torch_info.get("error"):
        add_issue(
            "warning", "torch_probe_failed",
            f"PyTorch 探测失败（{torch_info['error']}）；已按已安装版本 {torch_info['version'] or '未知'} 继续体检。",
            "可忽略；需要确认 CUDA 时，手动运行 python -c \"import torch; print(torch.cuda.is_available())\"。",
        )
    elif py.get("ok") and not packages.get("error") and not torch_info.get("installed"):
        add_issue(
            "warning", "torch_missing",
            "未检测到 PyTorch：ComfyUI 需要与显卡匹配的 PyTorch。",
            "无 GPU 时可安装 CPU 版；有 NVIDIA 显卡时请安装对应 CUDA 版本的 PyTorch。",
        )

    python_dev = _python_dev_info(py.get("path") if py.get("ok") else "")
    if py.get("ok") and python_dev.get("checked") and not python_dev.get("ok"):
        missing_parts = []
        if not python_dev.get("python_h"):
            missing_parts.append("Python.h")
        if not python_dev.get("libs"):
            missing_parts.append("libs")
        add_issue(
            "warning", "python_dev_missing",
            f"Python 开发文件不完整（缺少：{'、'.join(missing_parts) or 'Python.h/libs'}），需要编译的加速扩展可能装不上。",
            "改用预编译轮子，或安装带开发文件的完整版 Python；仅运行 ComfyUI 时可先忽略。",
        )

    metrics: dict = {}
    try:
        metrics = hostinfo.system_metrics() or {}
    except TaskCancelled:
        raise
    except Exception:  # noqa: BLE001 - 指标缺失不影响体检
        metrics = {}
    raw_gpus = metrics.get("gpus") if isinstance(metrics, dict) else []
    gpus: list[dict] = []
    if isinstance(raw_gpus, list):
        for item in raw_gpus[:16]:
            if not isinstance(item, dict):
                continue
            gpus.append({
                "name": str(item.get("name") or "")[:128],
                "usage": item.get("usage"),
                "memory_used": item.get("used"),
                "memory_total": item.get("total"),
                "temperature": item.get("temp"),
            })
    gpu = {"available": bool(gpus), "count": len(gpus), "gpus": gpus}
    if not gpu["available"]:
        add_issue(
            "info", "gpu_unavailable",
            "未检测到 NVIDIA GPU（当前为 CPU 环境），加速组件不适用。",
            "无需处理；如需 GPU 加速，请检查显卡驱动与 nvidia-smi 是否可用。",
        )
    elif torch_info.get("installed") and torch_info.get("cuda") is False:
        add_issue(
            "info", "torch_cpu",
            f"当前 PyTorch 未启用 CUDA（版本 {torch_info.get('version') or '未知'}），加速组件不适用。",
            "需要 GPU 加速时请安装与 CUDA 匹配的 PyTorch CUDA 版本，再重新体检。",
        )

    try:
        import platform as _platform
        plat = {
            "system": _platform.system(),
            "os": os.name,
            "machine": _platform.machine(),
        }
    except Exception:  # noqa: BLE001
        plat = {"system": "", "os": os.name, "machine": ""}

    result = {
        "ok": not any(item.get("severity") == "error" for item in issues),
        "generated_at": time.time(),
        "comfy_dir": {
            "configured": comfy_configured,
            "path": comfy_raw,
            "exists": bool(comfy_exists),
        },
        "python": py,
        "requirements": req_info,
        "packages": packages,
        "torch": torch_info,
        "python_dev": python_dev,
        "gpu": gpu,
        "platform": plat,
        "missing_packages": missing,
        "mismatched_packages": mismatched,
        "issues": issues,
    }
    return result


# ---------- 加速组件 ----------

_ACCEL_PYTHONS = ("3.10", "3.11", "3.12")


def _builtin_accelerator_components() -> list[dict]:
    return [
        {
            "id": "triton",
            "label": "Triton 推理后端",
            "package_windows": "triton-windows",
            "package_linux": "triton",
            "aliases": ["triton-windows", "triton"],
            "install_args": [],
            "suggested_args": ["--use-triton-backend"],
            "platforms": ["windows", "linux"],
            "python": list(_ACCEL_PYTHONS),
            "requires_cuda": True,
        },
        {
            "id": "sageattention",
            "label": "SageAttention",
            "package": "sageattention",
            "aliases": ["sageattention"],
            "install_args": [],
            "suggested_args": ["--use-sage-attention"],
            "platforms": ["windows", "linux"],
            "python": list(_ACCEL_PYTHONS),
            "requires_cuda": True,
        },
        {
            "id": "flash_attn",
            "label": "FlashAttention",
            "package": "flash-attn",
            "aliases": ["flash-attn", "flash_attn"],
            "install_args": [],
            "suggested_args": ["--use-flash-attention"],
            "platforms": ["windows", "linux"],
            "python": list(_ACCEL_PYTHONS),
            "requires_cuda": True,
        },
        {
            "id": "xformers",
            "label": "xFormers",
            "package": "xformers",
            "aliases": ["xformers"],
            "install_args": [],
            "suggested_args": [],
            "platforms": ["windows", "linux"],
            "python": list(_ACCEL_PYTHONS),
            "requires_cuda": True,
        },
        {
            "id": "insightface",
            "label": "InsightFace",
            "package": "insightface",
            "aliases": ["insightface"],
            "install_args": [],
            "suggested_args": [],
            "platforms": ["windows", "linux"],
            "python": list(_ACCEL_PYTHONS),
            "requires_cuda": True,
        },
        {
            "id": "onnxruntime_gpu",
            "label": "ONNX Runtime GPU",
            "package": "onnxruntime-gpu",
            "aliases": ["onnxruntime-gpu"],
            "install_args": [],
            "suggested_args": [],
            "platforms": ["windows", "linux"],
            "python": list(_ACCEL_PYTHONS),
            "requires_cuda": True,
        },
    ]


def _accel_platform(env_info: dict) -> str:
    raw = env_info.get("platform") if isinstance(env_info, dict) else None
    if isinstance(raw, dict):
        name = str(raw.get("system") or raw.get("os") or "")
        if not name and str(raw.get("os") or "").lower() == "nt":
            name = "Windows"
    elif isinstance(raw, str):
        name = raw
    else:
        name = ""
    low = name.strip().lower()
    if low.startswith("win") or low == "nt":
        return "windows"
    if low.startswith("linux"):
        return "linux"
    try:
        import platform as _platform
        live = _platform.system().lower()
    except Exception:  # noqa: BLE001
        live = ""
    if live.startswith("win"):
        return "windows"
    if live.startswith("linux"):
        return "linux"
    return ""


def _env_python_version(env_info: dict) -> str:
    py = env_info.get("python") if isinstance(env_info, dict) else None
    if isinstance(py, dict):
        version = py.get("version")
        if isinstance(version, str) and version.strip():
            return version.strip()
    elif isinstance(py, str) and py.strip():
        return py.strip()
    raw = env_info.get("python_version") if isinstance(env_info, dict) else None
    return raw.strip() if isinstance(raw, str) and raw.strip() else ""


def _env_minor(version: str) -> str:
    match = re.match(r"^(\d+)\.(\d+)", str(version or "").strip())
    return f"{match.group(1)}.{match.group(2)}" if match else ""


def _env_gpu_available(env_info: dict) -> bool:
    if not isinstance(env_info, dict):
        return False
    if "gpu_available" in env_info and isinstance(env_info.get("gpu_available"), bool):
        return bool(env_info["gpu_available"])
    gpu = env_info.get("gpu")
    if isinstance(gpu, bool):
        return gpu
    if isinstance(gpu, dict):
        if "available" in gpu:
            return bool(gpu.get("available"))
        gpus = gpu.get("gpus")
        if isinstance(gpus, list):
            return bool(gpus)
    if isinstance(gpu, list):
        return bool(gpu)
    gpus = env_info.get("gpus")
    return bool(gpus) if isinstance(gpus, list) else False


def _env_packages(env_info: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(env_info, dict):
        return out
    packages = env_info.get("packages")
    items = None
    if isinstance(packages, list):
        items = packages
    if isinstance(packages, dict):
        items = packages.get("items")
        for key in ("versions", "packages"):
            versions = packages.get(key)
            if isinstance(versions, dict):
                for name, version in versions.items():
                    if isinstance(name, str):
                        out.setdefault(normalize_name(name), str(version or ""))
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                name, version = item.get("name"), item.get("version")
                if isinstance(name, str) and name.strip():
                    out[normalize_name(name)] = str(version or "")
    installed = env_info.get("installed")
    if isinstance(installed, dict):
        for name, version in installed.items():
            if isinstance(name, str):
                out.setdefault(normalize_name(name), str(version or ""))
    elif isinstance(installed, list):
        for item in installed:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                out.setdefault(normalize_name(item["name"]), str(item.get("version") or ""))
    return out


def _valid_http_url(raw) -> bool:
    if not isinstance(raw, str) or not raw or len(raw) > 1024:
        return False
    if any(ch.isspace() or ord(ch) < 32 for ch in raw):
        return False
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    return True


def _url_origin(url: str) -> str | None:
    if not _valid_http_url(url):
        return None
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    host = parsed.hostname.lower() if parsed.hostname else ""
    if not host:
        return None
    port = parsed.port
    if port is None or (parsed.scheme == "http" and port == 80) or (parsed.scheme == "https" and port == 443):
        return f"{parsed.scheme}://{host}"
    return f"{parsed.scheme}://{host}:{port}"


def _warn_accel(message: str):
    try:
        plugin_logs.log("env_manager", "warning", message, category="accelerator")
    except Exception:  # noqa: BLE001
        pass


def _normalize_manifest_components(payload) -> list[dict] | None:
    if isinstance(payload, list):
        raw = payload
    elif isinstance(payload, dict):
        if payload.get("schema") not in (1, None):
            return None
        raw = payload.get("components")
        if raw is None:
            raw = payload.get("accelerators")
        if raw is None:
            raw = payload.get("items")
    else:
        return None
    if not isinstance(raw, list) or not raw or len(raw) > 64:
        return None
    out: list[dict] = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            return None
        cid = item.get("id")
        label = item.get("label", item.get("name"))
        if not isinstance(cid, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,40}", cid) or cid in seen:
            return None
        if not isinstance(label, str) or not label.strip() or len(label) > 80:
            return None
        seen.add(cid)
        package = item.get("package")
        package_windows = item.get("package_windows")
        package_linux = item.get("package_linux")
        if not isinstance(package, str) and not (isinstance(package_windows, str) or isinstance(package_linux, str)):
            return None
        for value in (package, package_windows, package_linux):
            if value is None:
                continue
            if not isinstance(value, str):
                return None
            parse_package_spec(value)
        install_args = item.get("install_args")
        if install_args is not None:
            if not isinstance(install_args, list) or len(install_args) > 16:
                return None
            for spec in install_args:
                if not isinstance(spec, str):
                    return None
                parse_package_spec(spec)
        suggested = item.get("suggested_args")
        if suggested is not None:
            if not isinstance(suggested, list) or len(suggested) > 16:
                return None
            if any(not isinstance(arg, str) or arg not in ALLOWED_START_ARGS for arg in suggested):
                return None
        platforms = item.get("platforms")
        if platforms is not None:
            if not isinstance(platforms, list) or any(p not in ("windows", "linux") for p in platforms):
                return None
        pythons = item.get("python")
        if pythons is not None:
            if not isinstance(pythons, list) or any(
                    not isinstance(p, str) or not re.fullmatch(r"\d+\.\d+", p) for p in pythons):
                return None
        requires_cuda = item.get("requires_cuda", True)
        if type(requires_cuda) is not bool:
            return None
        aliases = item.get("aliases")
        if aliases is not None:
            if not isinstance(aliases, list) or any(not isinstance(a, str) for a in aliases):
                return None
        out.append({
            "id": cid,
            "label": label.strip(),
            "package": package if isinstance(package, str) else "",
            "package_windows": package_windows if isinstance(package_windows, str) else "",
            "package_linux": package_linux if isinstance(package_linux, str) else "",
            "aliases": [normalize_name(a) for a in (aliases or []) if isinstance(a, str)],
            "install_args": list(install_args or []),
            "suggested_args": list(suggested or []),
            "platforms": list(platforms or ["windows", "linux"]),
            "python": list(pythons or _ACCEL_PYTHONS),
            "requires_cuda": requires_cuda,
        })
    return out


def _fetch_accelerator_manifest(manifest_url: str, facade) -> list[dict] | None:
    if not _valid_http_url(manifest_url):
        _warn_accel("加速组件清单地址不合法（只接受无凭据 http(s)），已回退内置候选。")
        return None
    origin = _url_origin(manifest_url)
    declared = []
    if facade is not None:
        try:
            if hasattr(facade, "declared"):
                declared = list(facade.declared().get("http") or [])
            elif hasattr(facade, "has") and not facade.has("http"):
                declared = []
            else:
                declared = []
        except Exception:  # noqa: BLE001
            declared = []
    if facade is None or not hasattr(facade, "http_get_json"):
        _warn_accel("缺少可用的 HTTP 门面，已回退内置加速组件候选。")
        return None
    if origin not in declared:
        _warn_accel(f"加速组件清单来源不在插件 http 白名单内（{origin or '无效来源'}），已回退内置候选。")
        return None
    try:
        payload = facade.http_get_json(manifest_url, timeout=8.0, max_bytes=512 * 1024)
    except CliError as exc:
        if exc.code == "permission_denied":
            _warn_accel("HTTP 权限被拒绝，已回退内置加速组件候选。")
            return None
        _warn_accel(f"拉取加速组件清单失败（{exc.message}），已回退内置候选。")
        return None
    except Exception as exc:  # noqa: BLE001
        _warn_accel(f"拉取加速组件清单失败（{type(exc).__name__}），已回退内置候选。")
        return None
    try:
        components = _normalize_manifest_components(payload)
    except CliError as exc:
        components = None
        _warn_accel(f"加速组件清单结构不合法（{exc.message}），已回退内置候选。")
    if not components:
        if components is None:
            _warn_accel("加速组件清单结构不合法，已回退内置候选。")
        return None
    return components


def _eval_accelerator(component: dict, env_info: dict) -> dict:
    platform = _accel_platform(env_info)
    python_version = _env_python_version(env_info)
    py_minor = _env_minor(python_version)
    torch = env_info.get("torch") if isinstance(env_info, dict) else None
    if not isinstance(torch, dict):
        torch = {}
    torch_installed = bool(torch.get("installed"))
    torch_cuda = torch.get("cuda", torch.get("cuda_available"))
    torch_version = str(torch.get("version") or "")
    torch_cuda_version = str(torch.get("cuda_version") or "")
    gpu_available = _env_gpu_available(env_info)
    installed_map = _env_packages(env_info)

    package = component.get("package") or ""
    if platform == "windows" and component.get("package_windows"):
        package = component["package_windows"]
    elif platform == "linux" and component.get("package_linux"):
        package = component["package_linux"]
    aliases = [normalize_name(a) for a in (component.get("aliases") or []) if isinstance(a, str)]
    if package:
        aliases.append(normalize_name(package))
    if component.get("package_windows"):
        aliases.append(normalize_name(component["package_windows"]))
    if component.get("package_linux"):
        aliases.append(normalize_name(component["package_linux"]))
    aliases.append(normalize_name(component.get("id") or ""))
    aliases = [a for a in dict.fromkeys(aliases) if a]
    installed_version = ""
    installed = False
    for alias in aliases:
        if alias in installed_map:
            installed = True
            installed_version = installed_map[alias]
            break

    compatible = True
    reason = ""
    if not platform:
        compatible = False
        reason = "仅支持 Windows / Linux 平台，当前平台无法判断。"
    elif platform not in (component.get("platforms") or ["windows", "linux"]):
        compatible = False
        reason = f"仅支持 {'、'.join(component.get('platforms') or [])}，当前平台为 {platform}。"
    elif not py_minor:
        compatible = False
        reason = "无法确定 Python 版本（需要 Python 3.10–3.12）；请先确认解释器可正常运行。"
    elif py_minor not in (component.get("python") or _ACCEL_PYTHONS):
        supported = "、".join(component.get("python") or _ACCEL_PYTHONS)
        compatible = False
        reason = f"仅支持 Python {supported}，当前为 {python_version or py_minor}。"
    elif component.get("requires_cuda", True) and not gpu_available:
        compatible = False
        reason = "未检测到可用的 NVIDIA GPU，加速组件不适用（CPU 环境无需安装）。"
    elif component.get("requires_cuda", True) and not torch_installed:
        compatible = False
        reason = "尚未安装 PyTorch，无法安装依赖 CUDA 的加速组件；请先安装匹配的 PyTorch。"
    elif component.get("requires_cuda", True) and torch_cuda is None:
        compatible = False
        reason = "无法确认 PyTorch CUDA 状态（体检未完成 CUDA 探测）；请重新体检后再试。"
    elif component.get("requires_cuda", True) and torch_cuda is not True:
        compatible = False
        reason = "当前 PyTorch 为 CPU 版或未启用 CUDA，加速组件不适用。"
    notes: list[str] = []
    if compatible:
        detail = f"当前环境匹配（{platform}、Python {python_version or py_minor}"
        if component.get("requires_cuda", True):
            detail += f"、PyTorch {torch_version or '未知'}"
            if torch_cuda_version:
                detail += f" / CUDA {torch_cuda_version}"
        detail += "）"
        if installed:
            detail += f"，已安装{f' {installed_version}' if installed_version else ''}"
        reason = detail + "。"
    else:
        if installed:
            reason += " 检测到该包已安装，但当前环境不满足运行条件。"
    if component.get("id") == "onnxruntime_gpu" and "onnxruntime" in installed_map and not installed:
        note = "检测到 CPU 版 onnxruntime 已安装，安装 onnxruntime-gpu 前建议先卸载以免冲突。"
        notes.append(note)
        if compatible:
            reason += note
    install_args = list(component.get("install_args") or [])
    if not install_args:
        install_args = [p for p in [package or component.get("package") or ""] if p]
    return {
        "id": component.get("id") or "",
        "label": component.get("label") or component.get("id") or "",
        "package": package or component.get("package") or "",
        "installed": bool(installed),
        "compatible": bool(compatible),
        "reason": reason,
        "install_args": install_args,
        "suggested_args": list(component.get("suggested_args") or []),
    }


def accelerator_candidates(env_info, *, manifest_url=None, facade=None) -> list[dict]:
    """按平台/Python/torch/CUDA 评估加速组件兼容性；无 GPU/CPU 环境不误报。"""
    env_info = env_info if isinstance(env_info, dict) else {}
    components = None
    if manifest_url:
        active_facade = facade if facade is not None else (
            env_info.get("_facade") or env_info.get("facade")
        )
        components = _fetch_accelerator_manifest(manifest_url, active_facade)
    if not components:
        components = _builtin_accelerator_components()
    return [_eval_accelerator(component, env_info) for component in components]


# ---------- ComfyUI 连通探测 / 健康卡片 / 启动参数 ----------

def probe_comfy(cfg: dict | None = None, *, timeout: float = 1.5) -> dict:
    """只读探测 ComfyUI `/system_stats`；失败不抛出。"""
    cfg = config.load() if cfg is None else cfg
    raw_url = str(cfg.get("comfy_url") or "").strip()
    result = {"online": False, "status": None, "error": "", "url": raw_url}
    if not _valid_http_url(raw_url):
        result["error"] = "ComfyUI 地址不合法"
        return result
    try:
        parsed = urllib.parse.urlsplit(raw_url)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        host = parsed.hostname or ""
        path = parsed.path or ""
        base_path = path.rstrip("/")
        conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(host, port, timeout=max(0.2, min(float(timeout), 5.0)))
        try:
            conn.request("GET", base_path + "/system_stats", headers={"User-Agent": "BridgeStudio-env-health"})
            resp = conn.getresponse()
            status = int(getattr(resp, "status", 0) or 0)
            result["status"] = status
            body = resp.read(65536)
            if status == 200:
                try:
                    data = json.loads(body.decode("utf-8", "replace"))
                except ValueError:
                    data = None
                if isinstance(data, dict):
                    result["online"] = True
                else:
                    result["error"] = "响应不是合法 JSON"
            else:
                result["error"] = f"HTTP {status}"
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
    except TaskCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - 离线/超时都按不可达
        result["error"] = type(exc).__name__
    return result


def _existing_dir_for_disk(path: Path) -> Path:
    current = path
    for _ in range(16):
        try:
            if current.exists():
                return current
        except OSError:
            break
        parent = current.parent
        if parent == current:
            break
        current = parent
    return Path.cwd()


def _count_model_files(directory: Path | None, limit: int = 20000) -> int:
    if directory is None:
        return 0
    exts = {".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf"}
    count = 0
    try:
        for root, dirs, files in os.walk(directory, followlinks=False):
            dirs[:] = [name for name in dirs if not name.startswith(".")]
            for name in files:
                if name.startswith("."):
                    continue
                if Path(name).suffix.lower() in exts:
                    count += 1
                    if count >= limit:
                        return count
    except OSError:
        return count
    return count


def health_check(facade, *, include_network=False) -> dict:
    """K-12 首次体检卡片汇总：只读，不写任何文件。"""
    cfg = config.load()
    items: list[dict] = []

    def add_item(item_id: str, label: str, status: str, message: str,
                 action: str = "", action_type: str = ""):
        row = {
            "id": item_id, "label": label, "status": status,
            "message": message, "action": action,
        }
        if action_type:
            row["action_type"] = action_type
        items.append(row)

    comfy_raw = str(cfg.get("comfy_dir") or "").strip()
    comfy_configured = bool(comfy_raw)
    comfy_dir_exists = False
    if comfy_configured:
        try:
            comfy_dir_exists = Path(os.path.expanduser(comfy_raw)).is_dir()
        except (OSError, ValueError):
            comfy_dir_exists = False
    if comfy_configured:
        add_item(
            "config", "基础配置", "ok" if comfy_dir_exists else "warning",
            f"已配置 ComfyUI 目录：{comfy_raw}；comfy_url：{cfg.get('comfy_url') or '未设置'}。",
            "" if comfy_dir_exists else "确认设置页的 comfy_dir 是否填写正确。",
            "" if comfy_dir_exists else "open_settings",
        )
    else:
        add_item(
            "config", "基础配置", "warning",
            "尚未配置 ComfyUI 目录（comfy_dir 为空），环境体检与启动功能无法完整工作。",
            "到设置页填写 ComfyUI 安装目录，或使用首次设置向导扫描。",
            "open_settings",
        )
    if comfy_configured and comfy_dir_exists:
        add_item("comfy_dir", "ComfyUI 目录", "ok", f"目录存在：{comfy_raw}。")
    elif comfy_configured:
        add_item(
            "comfy_dir", "ComfyUI 目录", "error",
            f"配置的 ComfyUI 目录不存在或不是文件夹：{comfy_raw}。",
            "检查路径拼写与磁盘挂载后，在设置页重新填写。",
            "open_settings",
        )
    else:
        add_item(
            "comfy_dir", "ComfyUI 目录", "warning",
            "未配置 ComfyUI 目录，无法检查 requirements.txt 与自定义节点。",
            "填写 ComfyUI 安装目录后重新体检。",
            "open_settings",
        )

    env: dict
    try:
        inspected = inspect_environment(facade, probe_torch=True)
        python_info = inspected.get("python") or {}
        issues = inspected.get("issues") or []
        severity_counts = {"error": 0, "warning": 0, "info": 0}
        for issue in issues:
            sev = issue.get("severity")
            if sev in severity_counts:
                severity_counts[sev] += 1
        env = {
            "ok": bool(inspected.get("ok")),
            "python": {
                "path": python_info.get("path", ""),
                "source": python_info.get("source", ""),
                "version": python_info.get("version", ""),
                "ok": bool(python_info.get("ok")),
                "error": python_info.get("error", ""),
            },
            "torch": inspected.get("torch") or {},
            "gpu": inspected.get("gpu") or {},
            "missing_packages": inspected.get("missing_packages") or [],
            "mismatched_packages": inspected.get("mismatched_packages") or [],
            "issue_counts": severity_counts,
            "issues": issues,
        }
    except TaskCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - 体检失败转成卡片错误
        message = exc.message if isinstance(exc, CliError) else f"{type(exc).__name__}: {exc}"
        env = {
            "ok": False,
            "python": {"path": "", "source": "", "version": "", "ok": False, "error": message},
            "torch": {}, "gpu": {}, "missing_packages": [], "mismatched_packages": [],
            "issue_counts": {"error": 1, "warning": 0, "info": 0},
            "issues": [{
                "severity": "error", "code": "inspect_failed",
                "message": f"环境体检失败：{message}",
                "suggestion": "检查插件权限与 Python 解释器设置后重试。",
            }],
        }

    py_env = env["python"]
    if py_env.get("ok"):
        add_item(
            "python", "Python 解释器", "ok",
            f"使用 {py_env.get('version') or '未知版本'}（{py_env.get('path') or py_env.get('source')}）。",
        )
    else:
        add_item(
            "python", "Python 解释器", "error" if py_env.get("path") else "warning",
            f"未找到可用的 Python：{py_env.get('error') or '请配置 comfy_python'}。",
            "在设置页填写 comfy_python，或在 ComfyUI 目录创建 venv。",
            "open_settings",
        )

    try:
        config_path = Path(str(cfg.get("_config_path") or config.CONFIG_PATH))
        disk_target = _existing_dir_for_disk(config_path.parent)
        usage = shutil.disk_usage(disk_target)
        free_gb = usage.free / (1024 ** 3)
        total_gb = usage.total / (1024 ** 3) if usage.total else 0
        low = usage.free < 5 * 1024 ** 3 or (usage.total and usage.free / usage.total < 0.1)
        add_item(
            "disk", "磁盘空间", "warning" if low else "ok",
            f"数据目录所在磁盘剩余 {free_gb:.1f} GB（共 {total_gb:.1f} GB）。",
            "清理输出目录或把数据目录迁移到空间更大的磁盘。" if low else "",
            "open_settings" if low else "",
        )
    except OSError as exc:
        add_item(
            "disk", "磁盘空间", "warning",
            f"无法读取磁盘剩余空间：{type(exc).__name__}。",
            "确认数据目录存在且当前账户有读取权限。",
            "open_settings",
        )

    gpu = env.get("gpu") or {}
    gpus = gpu.get("gpus") if isinstance(gpu, dict) else None
    if isinstance(gpus, list) and gpus:
        names = "、".join(str(g.get("name") or "未知显卡") for g in gpus[:3] if isinstance(g, dict))
        add_item("gpu", "显卡", "ok", f"检测到 {len(gpus)} 张 NVIDIA GPU：{names}。")
    else:
        add_item(
            "gpu", "显卡", "info",
            "未检测到 NVIDIA GPU（CPU 环境）。",
            "如使用 NVIDIA 显卡，请检查驱动与 nvidia-smi 是否可用。",
            "status",
        )

    try:
        from . import registry
        wf_root = Path(str(cfg.get("_root") or config.ROOT)) / "workflows"
        if wf_root.is_dir() and (wf_root / "custom").is_dir():
            workflows = registry.load_all()
            wf_count = len(workflows) if isinstance(workflows, dict) else 0
        else:
            # registry.load_all() 会顺手创建缺失的 workflows/custom；
            # 体检要求只读，目录不完整时改用纯读取统计。
            seen_ids: set[str] = set()
            for folder in (wf_root / "_builtin", wf_root, wf_root / "custom"):
                try:
                    if not folder.is_dir():
                        continue
                    candidates = list(folder.glob("*.json"))
                except OSError:
                    continue
                for file_path in candidates:
                    if (file_path.name.startswith("_")
                            or ".api." in file_path.name.lower()
                            or ".raw." in file_path.name.lower()):
                        continue
                    try:
                        spec = json.loads(file_path.read_text(encoding="utf-8-sig"))
                    except Exception:  # noqa: BLE001
                        continue
                    if not isinstance(spec, dict):
                        continue
                    if any(key not in spec for key in ("id", "api_file", "fields")):
                        continue
                    spec_id = str(spec.get("id") or "")
                    if registry.valid_id(spec_id) and spec_id == file_path.stem:
                        seen_ids.add(spec_id)
            wf_count = len(seen_ids)
    except Exception as exc:  # noqa: BLE001
        wf_count = 0
        add_item(
            "workflows", "工作流", "warning",
            f"读取工作流列表失败：{type(exc).__name__}。",
            "检查 workflows 目录格式与权限后重试。",
            "open_setup",
        )
    else:
        if wf_count:
            add_item("workflows", "工作流", "ok", f"已登记 {wf_count} 个工作流。")
        else:
            add_item(
                "workflows", "工作流", "warning",
                "尚未登记任何工作流。",
                "在首次设置页导入工作流 JSON/PNG，或把描述文件放进 workflows 目录。",
                "open_setup",
            )

    lora_dir = config.lora_dir()
    if lora_dir is None:
        add_item(
            "loras", "LoRA 目录", "info",
            "尚未配置 LoRA 目录（comfy_lora_dir 为空，comfy_dir 也未设置）。",
            "在设置页填写 comfy_lora_dir，或先配置 comfy_dir。",
            "open_settings",
        )
    elif not lora_dir.is_dir():
        add_item(
            "loras", "LoRA 目录", "warning",
            f"LoRA 目录不存在：{lora_dir}。",
            "在设置页确认 comfy_lora_dir，或检查该目录是否在另一块磁盘。",
            "open_settings",
        )
    else:
        lora_count = _count_model_files(lora_dir)
        add_item(
            "loras", "LoRA 目录", "ok" if lora_count else "info",
            f"目录可用，检测到 {lora_count} 个模型文件。",
            "" if lora_count else "把 LoRA 文件放入该目录，或到 LoRA 中心导入。",
        )

    try:
        from .services import update as update_svc
        update_state = update_svc.status()
    except Exception:  # noqa: BLE001
        update_state = {}
    current = str(update_state.get("current_version") or "")
    latest = str(update_state.get("latest_version") or "")
    if update_state.get("has_update"):
        add_item(
            "update", "版本更新", "warning",
            f"发现新版本 {latest}（当前 {current}）。",
            "打开设置页查看更新说明与下载指引。",
            "open_update",
        )
    elif update_state.get("status") == "unreachable":
        add_item(
            "update", "版本更新", "info",
            f"无法链接至 GitHub（当前 {current}；离线环境可忽略）。",
        )
    else:
        message = f"当前版本 {current}。"
        if latest:
            message += f" 最新版本 {latest}。"
        add_item("update", "版本更新", "ok", message)

    counts = env.get("issue_counts") or {}
    err_n = int(counts.get("error") or 0)
    warn_n = int(counts.get("warning") or 0)
    env_status = "error" if err_n else ("warning" if warn_n else "ok")
    missing_n = len(env.get("missing_packages") or [])
    mismatch_n = len(env.get("mismatched_packages") or [])
    env_action = ""
    env_action_type = "inspect"
    if err_n or warn_n or missing_n or mismatch_n:
        first_issue = next((i for i in env.get("issues") or [] if i.get("severity") in ("error", "warning")), None)
        if first_issue:
            env_action = first_issue.get("suggestion") or "运行环境体检查看详情。"
        else:
            env_action = "运行环境体检查看缺失依赖。"
    add_item(
        "environment", "环境体检", env_status,
        f"缺失 {missing_n} 个包，版本不符 {mismatch_n} 个；问题：{err_n} 个错误 / {warn_n} 个警告。",
        env_action, env_action_type if env_action else "",
    )

    if include_network:
        probe = probe_comfy(cfg, timeout=1.5)
        if probe.get("online"):
            add_item(
                "comfy", "ComfyUI 服务", "ok",
                f"ComfyUI 正在运行：{probe.get('url') or cfg.get('comfy_url')}。",
            )
        else:
            add_item(
                "comfy", "ComfyUI 服务", "warning",
                f"ComfyUI 未运行或无法连接：{probe.get('url') or cfg.get('comfy_url')}（{probe.get('error') or '连接失败'}）。",
                "启动 ComfyUI 后重新体检。",
                "status",
            )

    return {
        "ok": not any(item.get("status") == "error" for item in items),
        "generated_at": time.time(),
        "items": items,
        "env": env,
    }


def record_start_args(args) -> dict:
    """校验启动参数白名单并保存到 config.comfy_extra_args（不改启动脚本）。"""
    if args is None:
        args = []
    if not isinstance(args, (list, tuple)):
        raise _bad("args 必须是字符串列表")
    if len(args) > 32:
        raise _bad("启动参数最多 32 项")
    cleaned: list[str] = []
    for item in args:
        if not isinstance(item, str):
            raise _bad("启动参数必须是字符串")
        text = item.strip()
        if text not in ALLOWED_START_ARGS:
            raise _bad(
                f"启动参数不在允许列表中：{text[:60] or '(空)'}",
                hint="只允许建议参数：" + "、".join(sorted(ALLOWED_START_ARGS)),
            )
        if text not in cleaned:
            cleaned.append(text)
    try:
        config.update(lambda cfg: cfg.__setitem__("comfy_extra_args", cleaned))
    except OSError as exc:
        raise CliError(
            "write_failed",
            f"保存启动参数失败：配置文件不可写（{type(exc).__name__}）。",
            hint="检查配置目录的写入权限后重试。",
        ) from None
    bat_example = "main.py" + ((" " + " ".join(cleaned)) if cleaned else "")
    return {"args": cleaned, "bat_example": bat_example}
