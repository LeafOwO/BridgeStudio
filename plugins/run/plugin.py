"""Delete this directory and the command disappears; the rest of the framework is unaffected."""

from agentbridge.services import run as svc


def setup(ctx):
    from .web_api import HANDLERS
    ctx.web_handlers = HANDLERS
    ctx.register_command(svc.register)
    add = ctx.register_capability
    from agentbridge.services import run_api

    add("run.submit", lambda p=None: run_api.submit(
        str((p or {}).get("workflow") or ""), (p or {}).get("params") or {}),
        title="提交工作流", kind="action", scope="local", admin_only=True)
