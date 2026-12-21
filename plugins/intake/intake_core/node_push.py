"""把 intake 面板里的内容推到 ComfyUI 的 ImageMetaInspector 节点（v3.1 起）。

链路：浏览器 `/api/intake/push-node` → 本模块 → ComfyUI `POST /image_meta_inspector/push`
→ ComfyUI 广播 websocket `image_meta_inspector.push` → 节点前端把字段填进面板。

**不写库、不碰 vault**，纯转发；ComfyUI 那边只做广播（真正的落点是前端选中的节点）。
刻意不放进 `intake_core/api.py`：那一层是「纯函数 + 文件系统」，网络转发属于插件层。
"""

from __future__ import annotations

import ipaddress
import json
import urllib.error
import urllib.parse
import urllib.request

from .errors import CliError

PUSH_PATH = "/image_meta_inspector/push"
DEFAULT_TIMEOUT = 8.0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _push_url(comfy_url) -> str:
    """只允许指向本机回环 ComfyUI 的纯净 HTTP(S) 基址，防 SSRF/凭据/路径拼接。"""
    raw = str(comfy_url or "http://127.0.0.1:8188").strip().rstrip("/")
    try:
        parsed = urllib.parse.urlsplit(raw)
        host = parsed.hostname or ""
    except ValueError as error:
        raise CliError("bad_param", f"comfy_url 无效：{error}") from None
    if (parsed.scheme not in ("http", "https") or not host or parsed.username is not None
            or parsed.password is not None or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment):
        raise CliError("bad_param", "comfy_url 只接受 HTTP(S) 主机及端口，不含凭据、路径或查询参数。")
    if host.lower() == "localhost":
        loopback = True
    else:
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
    if not loopback:
        raise CliError("forbidden", "节点推送只允许本机回环 ComfyUI 地址。")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        from agentbridge import config as _fw_config

        web_port = int(_fw_config.load().get("web_port") or 8196)
    except Exception:  # noqa: BLE001
        web_port = 8196
    if port == web_port:
        raise CliError("forbidden", "节点推送目标不能是框架面板自身端口。")
    return raw + PUSH_PATH

# 面板传来的口语键 → 节点认的标准键（与 nodes.py 的 PUSH_FIELD_ALIASES 保持同一套）
FIELD_ALIASES = {
    "positive": "positive",
    "prompt": "positive",
    "text": "positive",
    "negative": "negative",
    "negative_prompt": "negative",
    "lora": "lora_rows",
    "loras": "lora_rows",
    "lora_text": "lora_rows",
    "lora_rows": "lora_rows",
    "lora_tags": "lora_rows",
    "settings": "settings",
    "settings_text": "settings",
    "overview": "overview",
    "category": "overview",
    "extra_metadata": "extra_metadata",
    "metadata": "extra_metadata",
    "image": "image",
}


def normalize_fields(raw) -> dict:
    """收敛成节点认识的字段；空串保留（表示清空那个框）。"""
    if not isinstance(raw, dict):
        raise CliError("bad_param", "fields 必须是对象", hint='示例：{"positive": "...", "loras": "..."}')
    fields: dict[str, str] = {}
    for key, value in raw.items():
        target = FIELD_ALIASES.get(str(key or "").strip().lower())
        if not target or value is None:
            continue
        fields[target] = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    if not fields:
        raise CliError(
            "bad_param",
            "没有可推送的字段",
            hint="至少给 positive / negative / lora_rows / settings 之一。",
        )
    return fields


def push_to_node(body, comfy_url: str, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """POST 到 ComfyUI 的节点推送路由；返回 `{ok, comfy_url, fields, event}`。"""
    body = body if isinstance(body, dict) else {}
    fields = normalize_fields(body.get("fields") if "fields" in body else body)
    payload = {
        "source": str(body.get("source") or "intake")[:40],
        "title": str(body.get("title") or "")[:200],
        "fields": fields,
    }
    node_id = body.get("node_id")
    if node_id not in (None, ""):
        payload["node_id"] = node_id

    url = _push_url(comfy_url)
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise CliError("bad_response", "ComfyUI 推送响应过大")
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            detail = error.read(65536).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 - 读错误体失败不该盖掉原错误
            detail = ""
        message, code = "", ""
        try:
            parsed = json.loads(detail) if detail else {}
            if isinstance(parsed, dict):
                message = str(parsed.get("error") or "")
                code = str(parsed.get("code") or "")
        except Exception:  # noqa: BLE001
            pass
        if error.code == 404:
            raise CliError(
                "not_found",
                "ComfyUI 上没有 /image_meta_inspector/push（节点需 v3.1，并重启过一次）",
                hint="更新 custom_nodes/ComfyUI-Image-Meta-Inspector 后重启 ComfyUI。",
            ) from error
        raise CliError(code or f"http_{error.code}", message or f"ComfyUI 返回 HTTP {error.code}") from error
    except urllib.error.URLError as error:
        raise CliError(
            "offline",
            f"连不上 ComfyUI：{getattr(error, 'reason', error)}",
            hint="确认 8188 在跑（config.json → comfy_url）。",
        ) from error
    except TimeoutError as error:
        raise CliError("timeout", f"ComfyUI 推送超时（{timeout:g}s）") from error

    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as error:  # noqa: BLE001
        raise CliError("bad_response", "ComfyUI 返回的不是 JSON") from error
    if isinstance(parsed, dict) and parsed.get("ok") is False:
        raise CliError("comfy_rejected", str(parsed.get("error") or "ComfyUI 拒绝推送"))
    data = parsed.get("data") if isinstance(parsed, dict) else {}
    source = data if isinstance(data, dict) and data else (parsed if isinstance(parsed, dict) else {})
    return {
        "ok": True,
        "comfy_url": url,
        "fields": sorted(fields),
        "event": str(source.get("event") or ""),
        "node_id": payload.get("node_id", ""),
    }
