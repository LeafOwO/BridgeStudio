"""首次设置命令：把 services 里的注册函数接到 CLI。删掉目录就少一组命令。"""

from agentbridge.services import setup as svc


def setup(ctx):
    from .web_api import HANDLERS
    ctx.web_handlers = HANDLERS
    ctx.register_command(svc.register)
    add = ctx.register_capability

    add("workflow.scan_local", lambda p=None: {"items": svc.scan_workflows()},
        title="扫描本机工作流", kind="source", scope="local", admin_only=True)
