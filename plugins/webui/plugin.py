"""ComfyUI 原生 WebUI 入口（K-14）：就绪等待、重试提示、日志与外链打开。

不经过 BS HTTP 服务代理 ComfyUI；本插件只做只读探测与日志读取，桌面壳/浏览器
负责打开当前实例的 comfy_url。
"""
from __future__ import annotations

from agentbridge import config
from agentbridge.output import CliError
from agentbridge.services import comfy_log
from agentbridge import remote


def _authorize(ctx):
    if ctx.current_role() != "admin" or not ctx.current_remote() or not ctx.is_loopback():
        raise CliError("forbidden", "仅本机管理员可访问 ComfyUI 原生界面入口。")


def _instance_info(cfg):
    iid = cfg.get("active_instance") or "default"
    name = iid
    for item in cfg.get("instances") or []:
        if isinstance(item, dict) and item.get("id") == iid:
            name = item.get("name") or iid
            break
    return iid, name


def _probe_view(url: str, cfg=None):
    try:
        remote.check_allowed(url, config.load() if cfg is None else cfg)
    except CliError as exc:
        return {"ok": False, "error_code": exc.code, "message": exc.message}
    res = remote.probe(url, timeout=2.0)
    if not res.get("ok"):
        return {"ok": False, "error_code": res.get("error_code") or "comfy_down",
                "message": res.get("message") or "ComfyUI 尚未响应（未启动或端口不可达）"}
    stats = res.get("stats") if isinstance(res.get("stats"), dict) else {}
    system = stats.get("system") if isinstance(stats.get("system"), dict) else {}
    devices = []
    for dev in (stats.get("devices") or [])[:8]:
        if not isinstance(dev, dict):
            continue
        devices.append({
            "name": str(dev.get("name") or "")[:120],
            "vram_total": dev.get("vram_total"),
            "vram_free": dev.get("vram_free"),
        })
    return {"ok": True, "error_code": "", "message": "",
            "version": str(system.get("comfyui_version") or "")[:40],
            "devices": devices}


def setup(ctx):
    def authorize():
        _authorize(ctx)

    def status(query=None, body=None):
        authorize()
        cfg = ctx.config()
        url = str(cfg.get("comfy_url") or "").rstrip("/")
        iid, name = _instance_info(cfg)
        probe = _probe_view(url, cfg)
        return {
            "url": url,
            "instance": {"id": iid, "name": name},
            "loopback": remote.url_loopback(url),
            "up": bool(probe.get("ok")),
            "ready": bool(probe.get("ok")),
            "error_code": probe.get("error_code", ""),
            "message": probe.get("message", ""),
            "version": probe.get("version", ""),
            "devices": probe.get("devices", []),
        }

    status.local_browser_only = True
    ctx.register_route("GET", "/api/webui/status", status)

    def log(query, body=None):
        authorize()
        body = body if isinstance(body, dict) else {}
        if set(body) - {"name", "clear"}:
            raise CliError("bad_param", "日志请求只接受 name 与 clear")
        if body.get("clear") is True and body.get("name") is None:
            raise CliError("bad_param", "清空日志需要指定 name")
        return comfy_log.read(config.state_dir("logs"), body)

    log.local_browser_only = True
    ctx.register_route("GET", "/api/webui/log", log)
    ctx.register_route("POST", "/api/webui/log", log)

    ctx.register_panel({"id": "webui", "title": "ComfyUI 界面", "icon": "🖥", "order": 30})
    ctx.register_static("/plugin/webui", "static")
    ctx.register_capability("webui.status", lambda p=None: status({}), title="ComfyUI 原生界面状态",
                           kind="inventory", admin_only=True, scope="local")
