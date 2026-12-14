"""Delete this directory and the command disappears; the rest of the framework is unaffected."""

from agentbridge.services import web as svc


def setup(ctx):
    ctx.register_command(svc.register)
