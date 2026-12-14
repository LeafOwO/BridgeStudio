"""Delete this directory and the command disappears; the rest of the framework is unaffected."""

from agentbridge.services import workflow as svc


def setup(ctx):
    from .web_api import HANDLERS
    ctx.web_handlers = HANDLERS
    ctx.register_command(svc.register)
