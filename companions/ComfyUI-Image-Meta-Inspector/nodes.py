"""ComfyUI 节点：导入图片 → 解析元数据 → 分类 + 逐项输出提示词 / LoRA 串。

本地解析不依赖 Bridge Studio。仅框架操作使用 intake 的内存扫描和字节入库接口。
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict

import folder_paths  # pyright: ignore[reportMissingImports]

from . import parsers as P

CATEGORY = "Image Meta"
LOGGER = logging.getLogger(__name__)

_INDEX_CACHE: dict[tuple[str, ...], tuple[float, dict[str, str]]] = {}
_INDEX_TTL = 10.0


class InvalidImagePath(ValueError):
    """图片不在 input 目录 / 路径非法（与解析线程内的其它 ValueError 区分）。"""


def _is_within(path: str, parent: str) -> bool:
    try:
        child = os.path.normcase(os.path.realpath(path))
        root = os.path.normcase(os.path.realpath(parent))
        return os.path.commonpath([child, root]) == root
    except ValueError:
        return False


def _index_from(keys: tuple[str, ...]) -> dict[str, str]:
    """把若干模型目录扫成「小写名 / 小写相对路径 → 相对路径」索引（带 10s 缓存）。"""
    now = time.monotonic()
    cached = _INDEX_CACHE.get(keys)
    if cached and now - cached[0] < _INDEX_TTL:
        return cached[1]

    index: dict[str, str] = {}
    complete = True
    for key in keys:
        try:
            names = folder_paths.get_filename_list(key)
        except Exception:
            complete = False
            continue
        for rel in names:
            rel_norm = rel.replace("\\", "/")
            base = os.path.basename(rel_norm)
            index.setdefault(rel_norm.lower(), rel)
            index.setdefault(P.strip_model_ext(base).lower(), rel)
            index.setdefault(os.path.splitext(base)[0].lower(), rel)
    if complete:  # 扫描失败时不缓存不完整索引
        _INDEX_CACHE[keys] = (time.monotonic(), index)
    return index


def _resolve_input_image(image: str) -> str:
    """只接受 input 目录下的图片；其余一律抛 InvalidImagePath。"""
    try:
        path = folder_paths.get_annotated_filepath(image)
    except Exception as exc:
        raise InvalidImagePath(image) from exc
    input_dir = folder_paths.get_input_directory()
    if not _is_within(path, input_dir):
        raise InvalidImagePath(image)
    if not os.path.isfile(path):
        raise FileNotFoundError(image)
    return path


def request_signature(image: str, extra_metadata: str = "", prompt_chars: int = 600) -> str:
    """执行输入签名：前端拿当前控件算同一个值，只有一致才采用 executed 报告。"""
    raw = f"{image}\u241f{extra_metadata}\u241f{int(prompt_chars)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


RAW_SETTING_KEYS = (
    "VAE", "VAE hash", "Clip skip", "Model hash", "Version",
    "Hires upscale", "Hires upscaler", "Hires steps",
)


def _merge_raw_settings(settings: dict, raw: dict) -> None:
    """只补标准化参数里没有的信息键，避免 A1111 原始键整块重复。"""
    for key in RAW_SETTING_KEYS:
        value = raw.get(key)
        if value in (None, "") or key in settings:
            continue
        if isinstance(value, (str, int, float, bool)):
            settings[key] = value


def _clip_detail(lora_rows: str) -> str:
    """只有 model/clip 权重不同（name:model:clip）的 LoRA 才需要单独提示。"""
    rows = [line.strip() for line in (lora_rows or "").splitlines() if line.strip()]
    return "; ".join(line for line in rows if line.count(":") >= 2)


def _settings_text(settings: dict) -> str:
    """把参数整理成「键: 值」多行文本，方便直接照着手动复刻。"""
    order = (
        "source", "base_model", "family", "width", "height",
        "seed", "steps", "cfg", "sampler", "scheduler", "denoise",
        "start_at_step", "end_at_step",
    )
    lines, seen = [], set()

    def _fmt(value):
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, default=str)
        return str(value)

    for key in order:
        value = settings.get(key)
        if value is None or value == "" or value == [] or value == {}:
            continue
        lines.append(f"{key}: {_fmt(value)}")
        seen.add(key)
    for key, value in settings.items():
        if key in seen or value is None or value == "" or value == [] or value == {}:
            continue
        lines.append(f"{key}: {_fmt(value)}")
    return "\n".join(lines)


def build_report(
    image: str,
    extra_metadata: str = "",
    prompt_chars: int = 600,
    full: bool = True,
) -> dict:
    """解析一张图并返回面板要显示的文本；full=False 时跳过 report_json 重字段。"""
    path = _resolve_input_image(image)
    report = P.analyze(
        path,
        lora_index=_index_from(("loras",)),
        model_index=_index_from(("diffusion_models", "unet", "checkpoints")),
        extra_metadata=extra_metadata,
    )

    settings = dict(report.get("settings") or {})
    settings.pop("width", None)
    settings.pop("height", None)
    settings.update({
        "width": report.get("width"),
        "height": report.get("height"),
        "base_model": report.get("base_model"),
        "family": report.get("family"),
        "source": report.get("source"),
    })
    # A1111 / Civitai 的附加信息（VAE、Clip skip、Model hash 等）只补白名单键
    raw = report.get("raw_settings") or {}
    if isinstance(raw, dict):
        _merge_raw_settings(settings, raw)

    lora_tags = P.lora_tags(report, with_path=False)
    lora_rows = P.lora_rows(report)
    lora_text = lora_tags or lora_rows  # 保持单行可粘贴；clip 明细不混进该框

    category = P.category_line(report)
    missing = "\n".join(report.get("missing") or [])
    overview = category + (("\n缺失模型:\n" + missing) if missing else "")
    detail = _clip_detail(lora_rows)
    if detail:
        overview += "\nclip 权重明细: " + detail

    built = {
        "positive": report.get("positive") or "",
        "negative": report.get("negative") or "",
        "category": category,
        "summary": P.summary(report, prompt_chars=int(prompt_chars)),
        "missing": missing,
        "lora_tags": lora_tags,
        "lora_tags_path": P.lora_tags(report, with_path=True),
        "lora_rows": lora_rows,
        "lora_text": lora_text,
        "settings_json": json.dumps(settings, ensure_ascii=False, indent=2),
        "settings_text": _settings_text(settings),
        "overview": overview,
    }
    if full:
        built["report_json"] = json.dumps(report, ensure_ascii=False, indent=2)
    return built


# --------------------------------------------------------------------------- #
# 框架桥接（agent-bridge / intake 插件）
# --------------------------------------------------------------------------- #

FRAMEWORK_DEFAULT_URL = "http://127.0.0.1:8196"
FRAMEWORK_URL_ENV = "IMAGE_META_INSPECTOR_STUDIO_URL"
FRAMEWORK_TIMEOUT = 60.0
FRAMEWORK_PROBE_TIMEOUT = 6.0
FRAMEWORK_UPLOAD_LIMIT = 11 * 1024 * 1024
FRAMEWORK_RESPONSE_LIMIT = 4 * 1024 * 1024
ALLOW_REMOTE_ENV = "IMAGE_META_INSPECTOR_ALLOW_REMOTE"
REMOTE_TOKEN_ENV = "IMAGE_META_INSPECTOR_REMOTE_TOKEN"


class FrameworkError(RuntimeError):
    """桥接失败：code 与框架 error.code 同名字段，便于前端分支出提示。"""

    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


def _loopback_ip(host: str) -> bool:
    """仅接受字面量回环 IP（不做 DNS / localhost 名称解析）。"""
    text = str(host or "").strip().strip("[]").lower()
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return bool(ip.is_loopback)


def _loopback_host(host: str) -> bool:
    """浏览器 Host 头：允许 localhost 名称与字面量回环 IP。"""
    text = str(host or "").strip().lower()
    if text == "localhost":
        return True
    return _loopback_ip(text)


def framework_base(payload: dict | None = None) -> str:
    """仅面板显式地址、节点专用地址变量和 Studio 默认值，不发现其他安装。"""
    raw = str((payload or {}).get("base") or "").strip()
    raw = raw or os.environ.get(FRAMEWORK_URL_ENV, "").strip() or FRAMEWORK_DEFAULT_URL
    try:
        url = urllib.parse.urlsplit(raw if "://" in raw else "http://" + raw)
        host, port = url.hostname, url.port
        if (url.scheme not in ("http", "https") or not host or url.username is not None
                or url.path.strip("/") or url.query or url.fragment or port == 0
                or any(c in raw for c in r"\?#%") or any(ord(c) <= 32 or ord(c) == 127 for c in raw)):
            raise ValueError
    except ValueError:
        raise FrameworkError("bad_param", "框架地址只接受 HTTP(S) 主机及端口，不含凭据、路径或查询参数。") from None
    if not _loopback_ip(host):
        raise FrameworkError("not_local", "框架地址只允许本机回环 IP 字面量（127.0.0.1 / ::1）。")
    if port == 8190:
        raise FrameworkError("legacy_address", "旧框架地址已停用。", "清空旧地址使用 8196，或填写新版 Studio 地址。")
    host = f"[{host}]" if ":" in host else host
    return f"{url.scheme}://{host}" + (f":{port}" if port else "")


def framework_token(payload: dict | None = None) -> tuple[str, str]:
    """旧面板显式授权只用于本次请求；不查找、缓存或返回给浏览器。"""
    given = (payload or {}).get("token") or ""
    if not isinstance(given, str) or not given.isascii() or not given.isprintable():
        raise FrameworkError("bad_param", "本次授权格式无效。")
    return (given.strip(), "panel") if given.strip() else ("", "none")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_ERRORS = {
    "unauthorized": "框架需要授权，请使用面板现有的授权入口。",
    "forbidden": "框架拒绝访问，请检查当前账号的操作权限。",
    "bad_param": "框架未接受参数，请检查图片格式、目标库或标签。",
    "not_found": "未找到资源或接口。",
    "asset_deleted": "资源已在回收站，请先恢复。",
    "asset_conflict": "资源内容与索引不一致。",
    "thumb_failed": "框架无法生成预览，未保存资源。",
    "vault_not_found": "框架未配置可用的资源库。",
    "too_many_requests": "框架暂时限制了请求，请稍后再试。",
}


def _api_error(reply, status=0) -> FrameworkError:
    # 上游错误正文、hint 和 URL 可能带私有信息，不原样透传。
    error = reply.get("error") if isinstance(reply, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    code = {401: "unauthorized", 403: "forbidden", 429: "too_many_requests"}.get(status, code)
    if isinstance(code, str) and code in _ERRORS:
        return FrameworkError(code, _ERRORS[code])
    if status:
        return FrameworkError(f"http_{status}", f"框架请求失败（HTTP {status}）。")
    return FrameworkError("framework_error", "框架返回失败。")


def _framework_http(method: str, url: str, token: str = "", payload: dict | None = None,
                    timeout: float = FRAMEWORK_TIMEOUT) -> dict:
    headers = {"Accept": "application/json"}
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    if token:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    # 不经系统代理或重定向转发图片及授权。
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            length = response.headers.get("Content-Length") if getattr(response, "headers", None) is not None else None
            if length is not None:
                if not str(length).isdigit() or int(length) > FRAMEWORK_RESPONSE_LIMIT:
                    raise FrameworkError("bad_response", "框架响应过大。")
            raw = response.read(FRAMEWORK_RESPONSE_LIMIT + 1)
            if len(raw) > FRAMEWORK_RESPONSE_LIMIT:
                raise FrameworkError("bad_response", "框架响应过大。")
    except urllib.error.HTTPError as exc:
        try:
            with exc:
                detail = json.loads(exc.read(65536))
        except (ValueError, OSError):
            detail = None
        raise _api_error(detail, exc.code) from None
    except TimeoutError:
        raise FrameworkError("timeout", "框架响应超时。") from None
    except OSError:
        raise FrameworkError("offline", "连不上 Bridge Studio。", "检查框架地址或继续使用本地解析。") from None
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise FrameworkError("bad_response", "框架返回的不是 JSON。") from None
    if isinstance(parsed, dict) and parsed.get("ok") is False:
        raise _api_error(parsed)
    if isinstance(parsed, dict) and isinstance(parsed.get("data", parsed), dict):
        return parsed.get("data", parsed)
    raise FrameworkError("bad_response", "框架响应格式不正确。")


def _fields(data, *keys):
    return {k: data[k] for k in keys if k in data} if isinstance(data, dict) else {}


def framework_probe(payload: dict | None = None) -> dict:
    """离线只改变面板状态，不影响节点执行。"""
    base = framework_base(payload)
    token, source = framework_token(payload)
    result = {"ok": True, "online": False, "base": base, "auth": source, "libraries": []}
    try:
        status = _framework_http("GET", f"{base}/api/status", token, timeout=FRAMEWORK_PROBE_TIMEOUT)
        result.update(online=True, version=str(status.get("version") or ""),
                      comfy_up=bool(status.get("comfy_up")), queue=_fields(status.get("queue"), "running", "pending"))
        libs = _framework_http("GET", f"{base}/api/intake/libraries", token, timeout=FRAMEWORK_PROBE_TIMEOUT)
    except FrameworkError as error:
        if result["online"]:
            result["libraries_error"] = error.message
        if error.code in ("unauthorized", "forbidden"):
            result.update(online=True, needs_token=True)
        result.update(code=error.code, error=error.message, hint=error.hint or error.message)
        return result
    result["libraries"] = [
        {"id": str(item["id"]), "name": str(item.get("name") or item["id"]),
         "type": str(item.get("type") or ""), "enabled": item.get("enabled") is not False,
         "default": bool(item.get("default"))}
        for item in libs.get("libraries") or [] if isinstance(item, dict) and item.get("id")
    ]
    known = {item["id"] for item in result["libraries"] if item["enabled"]}
    result["last_targets"] = [str(t) for t in libs.get("last_targets") or [] if str(t) in known]
    result["last_import_at"] = str(libs.get("last_import_at") or "")
    if libs.get("hint") == "vault_not_found":
        result["vault_missing"] = True
    return result


# 仅记住成功扫描的地址、input 名和摘要；不保留图片、请求体或授权。
_SCAN_TTL = 30 * 60
_SCANS: OrderedDict[tuple[str, str, str], float] = OrderedDict()
_SCAN_LOCK = threading.Lock()


def _remember_scan(base: str, image: str, digest: str) -> None:
    key = (base, image, digest)
    with _SCAN_LOCK:
        _SCANS[key] = time.monotonic()
        _SCANS.move_to_end(key)
        if len(_SCANS) > 256:
            _SCANS.popitem(last=False)


def _confirmed_scan(base: str, payload: dict) -> tuple[str, str]:
    # 旧面板回传 upload；它是同一个内容摘要，不是框架上传文件名。
    image = str(payload.get("image") or "").strip()
    digest = str(payload.get("content_id") or payload.get("upload") or "").strip()
    if payload.get("upload") and digest != payload["upload"]:
        raise FrameworkError("scan_mismatch", "扫描标识不一致，请重新扫描。")
    if not digest and not image:
        raise FrameworkError("bad_param", "请先扫描图片。")
    with _SCAN_LOCK:
        cutoff = time.monotonic() - _SCAN_TTL
        matches = [(name, sha) for (origin, name, sha), when in _SCANS.items()
                   if when >= cutoff and origin == base and (not image or name == image)
                   and (not digest or sha == digest)]
    if len(matches) != 1:
        raise FrameworkError("scan_required", "扫描记录缺失、已过期或不唯一，请重新扫描。")
    return matches[0]


def _image_payload(image: str) -> tuple[dict, str, int]:
    path = _resolve_input_image(image)
    with open(path, "rb") as fh:
        raw = fh.read(FRAMEWORK_UPLOAD_LIMIT + 1)
    if len(raw) > FRAMEWORK_UPLOAD_LIMIT:
        raise FrameworkError("too_large", "图片超过框架的 11 MiB 限制，不会改用文件路径。")
    if not (raw.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or
            (raw.startswith(b"RIFF") and raw[8:12] == b"WEBP")):
        raise FrameworkError("bad_param", "仅支持 PNG、JPEG 或 WebP 图片。")
    # 摘要和实际发送内容取自同一次读取，避免校验后文件被替换。
    body = {"name": os.path.basename(path), "data_b64": base64.b64encode(raw).decode("ascii")}
    return body, hashlib.sha256(raw).hexdigest(), len(raw)


def _slim_scan(data: dict) -> dict:
    groups = data.get("groups") or []
    return {
        "source": str(data.get("source") or ""),
        "model": _fields(data.get("model"), "unet", "clip", "vae"),
        "sampler": _fields(data.get("sampler"), "steps", "cfg", "sampler", "scheduler", "seed", "seed_text"),
        "size": data.get("size") or [],
        "positive": str(data.get("positive") or ""), "negative": str(data.get("negative") or ""),
        "warnings": [str(w) for w in data.get("warnings") or []],
        "groups": len(groups),
        "loras": sum(len(g.get("loras") or []) for g in groups if isinstance(g, dict)),
        "thumb_url": "",
    }


def pick_default_targets(libraries: list[dict], last_targets: list[str] | None) -> list[str]:
    """入库面板默认勾选：上一次真的入成功的库 > 每类型默认库 > 第一个库。

    `last_targets` 里已删除 / 停用的库会被过滤；全被过滤时退回默认库，
    保证默认值永远落在当前真实可用的库上。
    """
    known = [
        lib for lib in (libraries or [])
        if isinstance(lib, dict) and lib.get("id") and lib.get("enabled") is not False
    ]
    ids = {str(lib["id"]) for lib in known}
    last: list[str] = []
    for item in last_targets or []:
        target = str(item or "")
        if target and target in ids and target not in last:
            last.append(target)
    if last:
        return last
    defaults = [str(lib["id"]) for lib in known if lib.get("default")]
    if defaults:
        return defaults
    return [str(known[0]["id"])] if known else []


def framework_scan(payload: dict | None = None) -> dict:
    payload = payload or {}
    image = str(payload.get("image") or "").strip()
    if not image:
        raise FrameworkError("bad_param", "缺少 image（输入目录下的文件名）")
    base = framework_base(payload)
    token, source = framework_token(payload)
    body, digest, size = _image_payload(image)
    body["temporary"] = True
    scanned = _framework_http("POST", f"{base}/api/intake/scan", token, body)
    if scanned.get("content_id") != digest or scanned.get("upload"):
        raise FrameworkError("scan_mismatch", "未收到匹配的临时扫描摘要，请检查 Studio 版本并重新扫描。")
    probe = framework_probe({**payload, "base": base})
    libraries, last = probe.get("libraries") or [], probe.get("last_targets") or []
    result = {
        "ok": True, "base": base, "auth": source, "image": image, "bytes": size,
        "temporary": True, "embed": False, "content_id": digest, "upload": digest,
        "libraries": libraries, "last_targets": last, "last_import_at": probe.get("last_import_at") or "",
        "default_targets": pick_default_targets(libraries, last), "online": bool(probe.get("online")),
        **_fields(probe, "vault_missing", "needs_token", "libraries_error"), **_slim_scan(scanned),
    }
    _remember_scan(base, image, digest)
    return result


def _tags(value) -> list[str]:
    if (not isinstance(value, list) or len(value) > 64
            or any(not isinstance(t, str) or not t.strip() or len(t) > 80 for t in value)):
        raise FrameworkError("bad_param", "tags 应为最多 64 个非空标签的数组，单项不超过 80 字。")
    return list(dict.fromkeys(t.strip() for t in value))


def _import_result(data: dict, targets: list[str], digest: str, tags: list[str]) -> dict:
    asset = _fields(data.get("asset"), "id", "sha256", "duplicate", "preview_ready", "tags", "collections")
    if asset.get("sha256") and asset["sha256"] != digest:
        raise FrameworkError("asset_conflict", "入库回执与扫描图不一致，请检查资源库，勿重复提交。")
    asset_id = asset.get("id") or data.get("asset_id")
    preview = bool(asset.get("preview_ready", data.get("preview_ready")))
    results = []
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        indexed = bool(item.get("indexed", item.get("asset_id") is not None))
        row_id = item.get("asset_id") or (asset_id if indexed else None)
        if indexed and not asset_id:
            asset_id = row_id
        results.append({
            "target": str(item.get("target") or ""), "ok": bool(item.get("ok")),
            "path": str(item.get("path") or ""), "skipped": bool(item.get("skipped")),
            "duplicate": bool(item.get("duplicate")), "message": str(item.get("message") or ""),
            "duplicate_library": _fields(item.get("duplicate_library"), "id", "name", "type"),
            "error": str(item.get("error") or ""), "indexed": indexed, "asset_id": row_id,
            "library_id": str(item.get("library_id") or ""),
            "preview_ready": bool(item.get("preview_ready", preview)) if indexed else False,
            "legacy_status": str(item.get("legacy_status") or ""),
        })
    statuses = {r["legacy_status"] for r in results if r["legacy_status"]}
    # 重复图片会合并原有标签，不能把本次增量冒充全部可编辑标签。
    return {
        "ok": bool(results) and all(item["ok"] for item in results),
        "targets": targets, "results": results, "content_id": digest, "asset": asset,
        "asset_id": asset_id, "indexed": bool(asset_id), "preview_ready": preview,
        "duplicate": bool(asset.get("duplicate")), "can_edit_tags": bool(asset_id),
        "tags": asset.get("tags", tags), "tags_ready": "tags" in asset,
        "legacy_status": "mixed" if len(statuses) > 1 else next(iter(statuses), ""),
    }


def framework_import(payload: dict | None = None) -> dict:
    payload = payload or {}
    raw = payload.get("targets")
    if isinstance(raw, str):
        raw = raw.replace("，", ",").split(",")
    if not isinstance(raw, (list, tuple)) or not all(isinstance(t, str) for t in raw):
        raise FrameworkError("bad_param", "请选择目标库。")
    targets = list(dict.fromkeys(t.strip() for t in raw if t.strip()))
    if not targets:
        raise FrameworkError("bad_param", "至少勾选一个目标库。")
    tags = _tags(payload.get("tags", []))
    base = framework_base(payload)
    token, _ = framework_token(payload)
    image, expected = _confirmed_scan(base, payload)
    body, digest, _ = _image_payload(image)
    if digest != expected:
        raise FrameworkError("image_changed", "图片内容已变更，未入库。请重新扫描。")
    body.update(targets=targets, tags=tags, register_legacy=False)
    if payload.get("slug"):
        body["slug"] = str(payload["slug"])
    data = _framework_http("POST", f"{base}/api/intake/import", token, body)
    return _import_result(data, targets, digest, tags)


def _asset_action(payload: dict, *, edit: bool) -> dict:
    raw = payload.get("asset_id", payload.get("id"))
    if (not isinstance(raw, (str, int)) or not str(raw).isascii() or not str(raw).isdigit()
            or len(str(raw)) > 19 or not 0 < int(raw) < 2**63):
        raise FrameworkError("bad_param", "asset_id 必须是正整数。")
    key = int(raw)
    url = f"{framework_base(payload)}/api/intake/assets"
    token, _ = framework_token(payload)
    if edit:
        body = {"action": "tags", "id": key, "tags": _tags(payload.get("tags"))}
        data = _framework_http("POST", url, token, body)
    else:
        data = _framework_http("GET", f"{url}?id={key}", token)
    if data.get("id") != key or not isinstance(data.get("tags"), list):
        raise FrameworkError("bad_response", "资源或标签回执不匹配。")
    return {"ok": True, "asset_id": key, "tags_ready": True, "can_edit_tags": True,
            **_fields(data, "id", "tags", "changed", "collections", "preview_ready")}


def framework_action(payload: dict | None = None) -> dict:
    payload = payload or {}
    action = str(payload.get("action") or "probe").strip().lower()
    if action == "probe":
        return framework_probe(payload)
    if action == "scan":
        return framework_scan(payload)
    if action == "import":
        return framework_import(payload)
    if action in ("asset", "tags"):
        return _asset_action(payload, edit=action == "tags")
    raise FrameworkError("bad_param", "只支持 probe / scan / import / asset / tags。")


# --------------------------------------------------------------------------- #
# 反向推送（框架 → 节点）：LoraManager 那种「面板里点一下，工作流里的节点就变」
# --------------------------------------------------------------------------- #

NODE_VERSION = "3.6"
WS_PUSH_EVENT = "image_meta_inspector.push"

# 别名 → 面板字段。框架（intake）和自己的 CLI 都能直接丢过来。
PUSH_FIELD_ALIASES = {
    "image": "image",
    "extra_metadata": "extra_metadata",
    "metadata": "extra_metadata",
    "positive": "positive",
    "prompt": "positive",
    "text": "positive",
    "negative": "negative",
    "negative_prompt": "negative",
    "lora": "lora_rows",
    "loras": "lora_rows",
    "lora_text": "lora_rows",
    "lora_tags": "lora_rows",
    "lora_rows": "lora_rows",
    "settings": "settings",
    "settings_text": "settings",
    "overview": "overview",
    "category": "overview",
}


def normalize_push_fields(raw) -> dict:
    """把外来字段收敛成面板认识的 7 个键；空串保留（用来清空某个框）。"""
    if not isinstance(raw, dict):
        raise FrameworkError("bad_param", "fields 必须是对象", "示例：{\"positive\": \"...\", \"loras\": \"...\"}")
    fields: dict[str, str] = {}
    for key, value in raw.items():
        target = PUSH_FIELD_ALIASES.get(str(key or "").strip().lower())
        if not target or value is None:
            continue
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        fields[target] = text
    if not fields:
        raise FrameworkError(
            "bad_param",
            "没有可推送的字段",
            "支持 image / extra_metadata / positive / negative / loras / settings / overview。",
        )
    return fields


def build_push_event(payload: dict | None = None) -> dict:
    """校验并组装 websocket 事件；node_id 交给前端做定向。"""
    payload = payload or {}
    fields = normalize_push_fields(payload.get("fields") if "fields" in payload else payload)
    event = {
        "fields": fields,
        "source": str(payload.get("source") or "api")[:40],
        "title": str(payload.get("title") or "")[:200],
        "ts": time.time(),
    }
    node_id = payload.get("node_id")
    if node_id not in (None, ""):
        event["node_id"] = node_id
    return event


def module_info() -> dict:
    """给框架/AI 自描述：节点名、版本、推送事件、可用路由。"""
    return {
        "name": "ImageMetaInspector",
        "node_type": "ImageMetaInspector",
        "version": NODE_VERSION,
        "ws_event": WS_PUSH_EVENT,
        "framework_actions": ["probe", "scan", "import", "asset", "tags"],
        "push_fields": sorted(set(PUSH_FIELD_ALIASES.values())),
        "routes": [
            "GET  /image_meta_inspector/hello",
            "POST /image_meta_inspector/report",
            "POST /image_meta_inspector/framework",
            "POST /image_meta_inspector/push",
            "POST /image_meta_inspector/reload",
        ],
        "outputs": list(ImageMetaInspector.RETURN_NAMES) if "ImageMetaInspector" in globals() else [],
    }


def _source_mtime(module) -> str:
    path = getattr(module, "__file__", "") or ""
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(os.path.getmtime(path)))
    except OSError:
        return ""


def _reload_guard_lock():
    """跨 importlib.reload 保持同一把锁：锁对象存进不参与重载的独立模块。"""
    import sys as _sys
    import threading as _threading
    import types as _types

    name = "_image_meta_inspector_reload_guard"
    mod = _sys.modules.get(name)
    if mod is None:
        mod = _types.ModuleType(name)
        mod.lock = _threading.Lock()
        _sys.modules[name] = mod
    return mod.lock


_RELOAD_LOCK = _reload_guard_lock()


def reload_self() -> dict:
    """热重载：重读 parsers.py / nodes.py，并把新类换进 ComfyUI 的节点表。

    ComfyUI 执行时每次都用 `nodes.NODE_CLASS_MAPPINGS[class_type]` 取类
    （execution.py 里是查表不是缓存），所以换掉表项＝下一次执行就走新代码；
    已注册的 aiohttp 路由闭包引用的是本模块的 globals 字典，重载后同一字典
    里就是新函数，因此**不需要**重新注册路由（重复注册反而会 409）。
    重载期间串行化，并保留扫描缓存/锁与路由注册标记，避免在途扫描状态丢失。
    """
    import importlib
    import sys

    with _RELOAD_LOCK:
        package = sys.modules.get(__package__ or "")
        if package is None:
            raise FrameworkError("reload_failed", "找不到自身包模块", "确认插件目录名没被改过。")
        keep = {name: globals().get(name) for name in (
            "_RELOAD_LOCK", "_SCAN_LOCK", "_SCANS", "_ROUTES_REGISTERED")}
        try:
            parsers_mod = importlib.reload(P)
            nodes_mod = importlib.reload(sys.modules[__name__])
        except Exception as exc:  # noqa: BLE001 - 语法错误等要让前端看到原文
            raise FrameworkError("reload_failed", f"重载失败：{type(exc).__name__}: {exc}") from exc
        finally:
            for name, value in keep.items():
                if value is not None:
                    globals()[name] = value

        try:
            import nodes as comfy_nodes  # pyright: ignore[reportMissingImports]

            comfy_nodes.NODE_CLASS_MAPPINGS.update(nodes_mod.NODE_CLASS_MAPPINGS)
            comfy_nodes.NODE_DISPLAY_NAME_MAPPINGS.update(nodes_mod.NODE_DISPLAY_NAME_MAPPINGS)
            package.NODE_CLASS_MAPPINGS = nodes_mod.NODE_CLASS_MAPPINGS
            package.NODE_DISPLAY_NAME_MAPPINGS = nodes_mod.NODE_DISPLAY_NAME_MAPPINGS
        except Exception as exc:  # noqa: BLE001
            raise FrameworkError("reload_failed", f"更新 ComfyUI 节点表失败：{exc}") from exc

        return {
            "version": getattr(nodes_mod, "NODE_VERSION", ""),
            "node_types": sorted(nodes_mod.NODE_CLASS_MAPPINGS),
            "files": {
                "parsers.py": _source_mtime(parsers_mod),
                "nodes.py": _source_mtime(nodes_mod),
            },
            "note": "Python 已热重载；前端需要在页面上刷新一次（或点面板的 ↻）",
        }


_ROUTES_REGISTERED = False


def _request_hostname(host_header: str) -> str:
    value = str(host_header or "").strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end > 0 else ""
    if value.count(":") == 1:
        return value.rsplit(":", 1)[0]
    return value


_PROXY_HEADERS = ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host",
                  "X-Forwarded-Proto", "X-Forwarded-Port", "X-Real-IP")


def _request_peer(request) -> str:
    """取真实 TCP 对端 IP（aiohttp request.remote 或 transport peername）。"""
    remote = getattr(request, "remote", None)
    if remote:
        return str(remote).strip()
    transport = getattr(request, "transport", None)
    if transport is not None:
        try:
            peer = transport.get_extra_info("peername")
            if peer:
                return str(peer[0]).strip()
        except Exception:  # noqa: BLE001 - 传输已关闭时保守拒绝
            return ""
    return ""


def request_allowed(request) -> bool:
    """只允许真实回环 TCP 对端、非反代请求；写接口还要求同源 Origin/Referer。"""
    headers = getattr(request, "headers", None)
    if headers is None:
        return False
    # 反代头一律拒绝：外部请求经本机反代转发时，TCP 对端会变成 127.0.0.1。
    if any(key in headers for key in _PROXY_HEADERS):
        return False
    host = str(headers.get("Host") or getattr(request, "host", "") or "").strip().lower()
    hostname = _request_hostname(host)
    if not hostname:
        return False
    allow_remote = str(os.environ.get(ALLOW_REMOTE_ENV, "")).strip().lower() in ("1", "true", "yes", "on")
    if allow_remote:
        import hmac as _hmac

        expected_token = str(os.environ.get(REMOTE_TOKEN_ENV, "") or "").strip()
        given = str(headers.get("X-Meta-Inspector-Token") or "").strip()
        auth = str(headers.get("Authorization") or "").strip()
        if not given and auth.lower().startswith("bearer "):
            given = auth[7:].strip()
        if (not expected_token or not given
                or not _hmac.compare_digest(given.encode("utf-8"), expected_token.encode("utf-8"))):
            return False
    peer = _request_peer(request)
    if not _loopback_ip(peer) and not allow_remote:
        return False
    if not _loopback_host(hostname) and not allow_remote:
        return False
    origin = str(headers.get("Origin") or "").strip().lower()
    if origin:
        try:
            parsed = urllib.parse.urlsplit(origin)
        except ValueError:
            return False
        if parsed.scheme not in ("http", "https") or parsed.netloc.lower() != host:
            return False
    referer = str(headers.get("Referer") or "").strip().lower()
    if not origin and referer:
        try:
            parsed = urllib.parse.urlsplit(referer)
        except ValueError:
            return False
        if parsed.scheme not in ("http", "https") or parsed.netloc.lower() != host:
            return False
    site = str(headers.get("Sec-Fetch-Site") or "").strip().lower()
    if site and site not in ("same-origin", "none"):
        return False
    method = str(getattr(request, "method", "POST") or "POST").upper()
    if method == "POST":
        ctype = str(headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            return False
        if not origin and not referer:
            return False
    return True


def register_routes() -> None:
    """注册面板路由，不需要执行工作流：

    - POST /image_meta_inspector/report     选图后立刻取解析报告
    - POST /image_meta_inspector/framework  框架探活 / 临时扫描 / 入库 / 标签
    """
    global _ROUTES_REGISTERED
    if _ROUTES_REGISTERED:
        return
    try:
        import asyncio

        from aiohttp import web  # pyright: ignore[reportMissingImports]
        from server import PromptServer  # pyright: ignore[reportMissingImports]
    except Exception as exc:
        LOGGER.warning("[ImageMetaInspector] 路由未注册：server/aiohttp 不可用（%s）", exc)
        return

    instance = getattr(PromptServer, "instance", None)
    if instance is None:
        LOGGER.warning("[ImageMetaInspector] 路由未注册：PromptServer.instance 尚未创建")
        return
    try:
        existing = {getattr(r, "path", "") for r in instance.routes}
        wanted = {
            "/image_meta_inspector/report",
            "/image_meta_inspector/framework",
            "/image_meta_inspector/push",
            "/image_meta_inspector/reload",
            "/image_meta_inspector/hello",
        }
        if wanted <= existing:
            _ROUTES_REGISTERED = True
            return
    except Exception:
        pass

    @instance.routes.post("/image_meta_inspector/report")
    async def _report(request):
        if not request_allowed(request):
            return web.json_response({"ok": False, "error": "仅允许本机同源界面访问。"}, status=403)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        image = str(payload.get("image") or "")
        if not image:
            return web.json_response({"ok": False, "error": "缺少 image（输入目录下的文件名）"}, status=400)

        raw_chars = payload.get("prompt_chars", 600)
        if raw_chars in (None, ""):
            chars = 600
        else:
            try:
                chars = int(raw_chars)
            except Exception:
                chars = 600
        chars = max(0, min(20000, chars))  # 0 = 全文，与控件语义一致

        try:
            built = await asyncio.to_thread(
                build_report, image, str(payload.get("extra_metadata") or ""), chars, False
            )
        except InvalidImagePath:
            return web.json_response({"ok": False, "error": "图片路径非法（只读 input 目录下的图片）"}, status=400)
        except FileNotFoundError:
            return web.json_response({"ok": False, "error": "图片不存在（只看 input 目录）"}, status=404)
        except Exception as exc:
            LOGGER.exception("[ImageMetaInspector] 解析失败：%s", exc)
            return web.json_response({"ok": False, "error": "元数据解析失败，详见 ComfyUI 控制台日志"}, status=500)
        return web.json_response({
            "ok": True,
            "summary": built["summary"],
            "category": built["category"],
            "positive": built["positive"],
            "negative": built["negative"],
            "missing": built["missing"],
            "lora_tags": built["lora_tags"],
            "lora_tags_path": built["lora_tags_path"],
            "lora_rows": built["lora_rows"],
            "lora_text": built["lora_text"],
            "settings_text": built["settings_text"],
            "settings": json.loads(built["settings_json"]),
            "overview": built["overview"],
        })

    @instance.routes.post("/image_meta_inspector/framework")
    async def _framework(request):
        if not request_allowed(request):
            return web.json_response({"ok": False, "error": "仅允许本机同源界面访问。"}, status=403)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        try:
            data = await asyncio.to_thread(framework_action, payload)
        except FrameworkError as error:
            status = 400
            if error.code == "unauthorized":
                status = 401
            elif error.code == "forbidden":
                status = 403
            elif error.code == "offline":
                status = 502
            return web.json_response(
                {"ok": False, "error": error.message, "code": error.code, "hint": error.hint},
                status=status,
            )
        except InvalidImagePath:
            return web.json_response(
                {"ok": False, "error": "图片路径非法（只读 input 目录下的图片）", "code": "bad_param"},
                status=400,
            )
        except FileNotFoundError:
            return web.json_response(
                {"ok": False, "error": "图片不存在（只看 input 目录）", "code": "not_found"},
                status=404,
            )
        except Exception as exc:
            LOGGER.error("[ImageMetaInspector] 框架桥接失败：%s", type(exc).__name__)
            return web.json_response(
                {"ok": False, "error": f"框架桥接异常：{type(exc).__name__}", "code": "internal"},
                status=500,
            )
        return web.json_response({"ok": True, "data": data})

    @instance.routes.get("/image_meta_inspector/hello")
    async def _hello(request):
        if not request_allowed(request):
            return web.json_response({"ok": False, "error": "仅允许本机同源界面访问。"}, status=403)
        return web.json_response({"ok": True, "data": module_info()})

    @instance.routes.post("/image_meta_inspector/push")
    async def _push(request):
        if not request_allowed(request):
            return web.json_response({"ok": False, "error": "仅允许本机同源界面访问。"}, status=403)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        try:
            event = build_push_event(payload)
        except FrameworkError as error:
            return web.json_response(
                {"ok": False, "error": error.message, "code": error.code, "hint": error.hint},
                status=400,
            )
        try:
            instance.send_sync(WS_PUSH_EVENT, event)
        except Exception as exc:  # noqa: BLE001 - 没有客户端/事件循环异常不该 500 到框架
            LOGGER.warning("[ImageMetaInspector] 推送广播失败：%s", exc)
            return web.json_response(
                {"ok": False, "error": f"广播失败：{type(exc).__name__}", "code": "broadcast_failed"},
                status=500,
            )
        return web.json_response({
            "ok": True,
            "broadcast": True,
            "event": WS_PUSH_EVENT,
            "fields": sorted(event["fields"]),
            "node_id": event.get("node_id"),
        })

    @instance.routes.post("/image_meta_inspector/reload")
    async def _reload(request):
        if not request_allowed(request):
            return web.json_response({"ok": False, "error": "仅允许本机同源界面访问。"}, status=403)
        try:
            data = await asyncio.to_thread(reload_self)
        except FrameworkError as error:
            return web.json_response(
                {"ok": False, "error": error.message, "code": error.code, "hint": error.hint},
                status=500,
            )
        return web.json_response({"ok": True, "data": data})

    _ROUTES_REGISTERED = True


class ImageMetaInspector:
    NAME = "ImageMetaInspector"
    CATEGORY = CATEGORY
    FUNCTION = "inspect"
    DESCRIPTION = (
        "读取图片元数据（A1111 parameters / ComfyUI prompt / workflow），自动分类，"
        "把提示词与 <lora:名:权重> 串分开输出；面板直接显示解析报告。"
        "独立解析无需框架；可选连接 Bridge Studio 扫描和入库。"
    )

    RETURN_TYPES = (
        "IMAGE", "MASK",
        "STRING", "STRING", "STRING", "STRING",
        "STRING", "STRING", "STRING", "STRING", "STRING", "STRING",
    )
    RETURN_NAMES = (
        "图像", "遮罩",
        "正向提示词", "负向提示词",
        "LoRA 串", "LoRA 串(路径)",
        "LoRA 权重表", "采样参数", "分类", "报告", "缺失模型", "完整报告",
    )
    OUTPUT_NODE = True  # 不接下游也要执行，否则面板永远不填

    @classmethod
    def INPUT_TYPES(cls) -> dict:
        from nodes import LoadImage  # pyright: ignore[reportMissingImports]

        return {
            "required": {
                "image": LoadImage.INPUT_TYPES()["required"]["image"],
            },
            "optional": {
                "extra_metadata": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "dynamicPrompts": False,
                    "tooltip": "可选：图片没有元数据时，把 A1111 参数串 / ComfyUI workflow JSON 粘进来，优先按它解析。",
                }),
                "prompt_chars": ("INT", {
                    "default": 600, "min": 0, "max": 20000, "step": 100,
                    "tooltip": "summary 里正向/负向提示词最多显示多少字符；0 = 全文。",
                }),
                "report_view": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "dynamicPrompts": False,
                    "tooltip": "概览（分类 / 缺失模型），由前端 JS 自动写入。",
                }),
                "positive_view": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "dynamicPrompts": False,
                    "tooltip": "正向提示词，由前端 JS 自动写入；可直接复制。",
                }),
                "negative_view": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "dynamicPrompts": False,
                    "tooltip": "负向提示词，由前端 JS 自动写入；可直接复制。",
                }),
                "lora_view": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "dynamicPrompts": False,
                    "tooltip": "LoRA 串，由前端 JS 自动写入；可直接复制。",
                }),
                "settings_view": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "dynamicPrompts": False,
                    "tooltip": "采样参数，由前端 JS 自动写入；可直接复制。",
                }),
            },
        }

    @classmethod
    def IS_CHANGED(cls, image: str = "", extra_metadata: str = "", prompt_chars: int = 600, **kwargs):
        try:
            path = folder_paths.get_annotated_filepath(image)
            stat = os.stat(path)
            catalog = "|".join(
                str(len(folder_paths.get_filename_list(key)))
                for key in ("loras", "diffusion_models", "checkpoints")
            )
            digest = hashlib.sha256(
                f"{path}|{stat.st_size}|{stat.st_mtime_ns}|{extra_metadata}|{prompt_chars}|{catalog}".encode("utf-8")
            )
            return digest.hexdigest()
        except Exception:
            return f"{image}|{extra_metadata}|{prompt_chars}"

    def inspect(
        self,
        image: str,
        extra_metadata: str = "",
        prompt_chars: int = 600,
        report_view: str = "",
        positive_view: str = "",
        negative_view: str = "",
        lora_view: str = "",
        settings_view: str = "",
    ):
        from nodes import LoadImage  # pyright: ignore[reportMissingImports]

        pixels, mask = LoadImage().load_image(image)
        built = build_report(image, extra_metadata, prompt_chars)

        sections = json.dumps({
            "overview": built["overview"],
            "positive": built["positive"],
            "negative": built["negative"],
            "lora_text": built["lora_text"],
            "settings_text": built["settings_text"],
        }, ensure_ascii=False)

        return {
            "ui": {
                "summary": [built["summary"]],
                "category": [built["category"]],
                "request_signature": [request_signature(image, extra_metadata, prompt_chars)],
                "sections": [sections],
            },
            "result": (
                pixels,
                mask,
                built["positive"],
                built["negative"],
                built["lora_tags"],
                built["lora_tags_path"],
                built["lora_rows"],
                built["settings_json"],
                built["category"],
                built["summary"],
                built["missing"],
                built["report_json"],
            ),
        }


NODE_CLASS_MAPPINGS = {
    "ImageMetaInspector": ImageMetaInspector,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "ImageMetaInspector": "Image Meta Inspector（元数据解析 / 分类 / 框架入库）",
}
