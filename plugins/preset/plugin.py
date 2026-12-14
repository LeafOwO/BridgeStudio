"""预设命令：把 services 里的注册函数接到 CLI。删掉目录就少一组命令。"""

from agentbridge.services import presets as svc


def setup(ctx):
    from .web_api import HANDLERS
    ctx.web_handlers = HANDLERS
    ctx.register_command(svc.register)
    add = ctx.register_capability

    add("preset.list", lambda p=None: {
        "presets": svc.list_presets(str((p or {}).get("kind") or "prompt"),
                                    (p or {}).get("workflow"))
    }, title="预设列表", kind="source")
    add("preset.apply", lambda p=None: svc.apply_preset(
        str((p or {}).get("kind") or "prompt"), str((p or {}).get("name") or ""),
        (p or {}).get("workflow")), title="应用预设", kind="action", admin_only=True)
