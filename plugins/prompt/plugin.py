"""Delete this directory and the command disappears; the rest of the framework is unaffected."""

from agentbridge.services import prompt as svc


def setup(ctx):
    ctx.register_command(svc.register)
    add = ctx.register_capability

    add("prompt.pools", lambda p=None: svc.list_pools(),
        title="提示词池", kind="source")
    add("prompt.random", lambda p=None: svc.random_scene(
        str((p or {}).get("pool") or ""), (p or {}).get("character"),
        (p or {}).get("seed"), (p or {}).get("id")),
        title="随机提示词", kind="source")
