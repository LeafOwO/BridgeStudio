"""HTTP adapters for setup; the host owns access checks and legacy URLs."""
from __future__ import annotations

from agentbridge import config, plugins, registry
from agentbridge.output import CliError


def api_setup_status(web, q):
    from agentbridge.services import setup as st

    lora = config.lora_dir()
    default_id = str(config.load().get("default_workflow") or "")
    builtin = [
        {"id": s["id"], "name": s.get("name"), "description": s.get("description", "")}
        for s in registry.load_all().values() if s.get("_source") == "builtin"
    ]
    return web.ok(
        {
            "needs_setup": st.needs_setup(),
            "setup_done": bool(config.load().get("setup_done")),
            "comfy_dir": str(config.path("comfy_dir") or ""),
            "lora_state": "unset" if not lora else "ready" if lora.is_dir() else "missing",
            "comfy_up": web.probe()["up"],
            "workflows": len(registry.load_all()),
            "default_workflow": default_id,
            "builtin_workflows": sorted(builtin, key=lambda x: x["id"]),
            "invalid_workflows": registry.load_errors(),
            # 给 agent 看的：面板 / 向导里用户会看到什么、agent 该怎么接手配置
            "ai_hint": {
                "what": "用户可以在面板「设置 → 默认工作流」和首次向导第⑤步里挑默认工作流；"
                        "值存在 config.json 的 default_workflow，必须是一个已注册的 id。",
                "if_empty": "先导入自己的工作流，再从已注册列表选择默认项。",
                "how_to_choose": "核对工作流所需模型和节点，再执行 wf validate。",
                "how_to_customize": "自定义描述存入 workflows/custom/，同名 id 优先。",
            },
        }
    )


def api_setup_scan(web, q):
    from agentbridge.services import setup as st

    if not plugins.is_loopback(plugins.current_remote()):
        return web.err("forbidden", "首次设置扫描只允许本机管理员操作", status=403)
    comfy = web.first(q, "comfy_dir") or None
    if comfy:
        dirs = [{"path": comfy, "source": "specified"}]
        try:
            report = st.scan_workflows_report(comfy)
        except st.ScanBusy as exc:
            return web.err("scan_busy", str(exc), status=503)
        effective = comfy
    else:
        dirs = st.detect_comfy()
        bases = [d["path"] for d in dirs if isinstance(d, dict) and d.get("path")]
        try:
            report = st.scan_workflows_report(bases=bases)
        except st.ScanBusy as exc:
            return web.err("scan_busy", str(exc), status=503)
        effective = bases[0] if bases else None
    loras = st.scan_loras(effective)
    loaders = web.upstream(st.detect_lora_loaders)
    return web.ok(
        {
            "comfy_dirs": dirs,
            "workflows": report["items"],
            "workflows_truncated": report["truncated"],
            "workflows_scanned": report["scanned"],
            "workflows_limit": report["limit"],
            "loras": loras,
            "lora_loaders": loaders,
        }
    )


def api_setup_save(web, q, body):
    from agentbridge.services import setup as st

    if not plugins.is_loopback(plugins.current_remote()):
        return web.err("forbidden", "首次设置保存只允许本机管理员操作", status=403)
    try:
        res = st.save_setup(body)
    except CliError as exc:
        return web.err(exc.code, exc.message, exc.hint)
    return web.ok(res)


def api_setup_import(web, q, body):
    """导入单个 UI 工作流文件：给“扫描列表里没有我这张”的场景兜底。"""
    from agentbridge.services import setup as st

    body = body if isinstance(body, dict) else {}
    text = body.get("text")
    if text is not None and text != "":
        if not plugins.is_loopback(plugins.current_remote()):
            return web.err("forbidden", "工作流上传导入只允许本机管理员操作", status=403)
        try:
            res = st.import_upload(
                text,
                filename=body.get("filename"),
                wf_id=str(body.get("id") or "").strip() or None,
                name=str(body.get("name") or "").strip() or None,
                lora_loader=str(body.get("lora_loader") or "").strip() or None,
                overwrite=bool(body.get("overwrite")),
            )
        except CliError as exc:
            return web.err(exc.code, exc.message, exc.hint)
        return web.ok(res)

    path = str(body.get("path") or "").strip()
    if not path:
        return web.err("bad_param", "缺少 path（工作流 .json 的完整路径）")
    if not path.lower().endswith(".json"):
        return web.err("bad_param", "需要 ComfyUI 的 .json 工作流文件")
    try:
        res = st.import_one(
            path,
            wf_id=str(body.get("id") or "").strip() or None,
            name=str(body.get("name") or "").strip() or None,
            lora_loader=str(body.get("lora_loader") or "").strip() or None,
            overwrite=bool(body.get("overwrite")),
            allow_external=plugins.is_loopback(plugins.current_remote()),
        )
    except CliError as exc:
        return web.err(exc.code, exc.message, exc.hint)
    return web.ok(res)


HANDLERS = {
    'api_setup_status': api_setup_status,
    'api_setup_scan': api_setup_scan,
    'api_setup_save': api_setup_save,
    'api_setup_import': api_setup_import,
}
