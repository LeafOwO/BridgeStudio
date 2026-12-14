"""model enumeration: list checkpoints / LoRAs / samplers / schedulers

Delete this directory and the command disappears; the rest of the framework is unaffected."""

from agentbridge.services import models as svc


def setup(ctx):
    from .web_api import HANDLERS
    ctx.web_handlers = HANDLERS
    ctx.register_command(svc.register)
    add = ctx.register_capability

    add("model.inventory", lambda p=None: svc.inventory((p or {}).get("folder")),
        title="模型清单", kind="inventory")
