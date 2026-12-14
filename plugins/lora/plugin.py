"""Delete this directory and the command disappears; the rest of the framework is unaffected."""

from agentbridge.services import lora as svc


def setup(ctx):
    from .web_api import HANDLERS
    ctx.web_handlers = HANDLERS
    ctx.register_command(svc.register)
    add = ctx.register_capability
    from agentbridge import registry

    def stacks_get(p=None):
        wf = str((p or {}).get("workflow") or "")
        spec = registry.get(wf)
        entries, source = svc.current_stack(spec)
        items = [{"name": e.get("name"), "strength": e.get("strength"),
                  "clip": e.get("clipStrength"), "active": e.get("active", True)}
                 for e in entries]
        return {"workflow": wf, "source": source, "count": len(items), "items": items,
                "legacy_items": items, "stacks": [
                    {"node": str((svc._lora_field(spec) or {}).get("node") or ""),
                     "format": "manager" if (svc._lora_field(spec) or {}).get("input") == "loras" else "chain",
                     "bypassed": False, "items": items}
                ] if items else []}

    def inventory(p=None):
        rows = svc.scan_loras()
        return {
            "count": len(rows),
            "items": [{"name": i.get("name"), "rel": i.get("rel"), "dir": i.get("dir")}
                      for i in rows[:1000]],
        }

    add("lora.inventory", inventory, title="LoRA 清单", kind="inventory")
    add("lora.stacks.get", stacks_get, title="LoRA 栈", kind="source")
    add("lora.stacks.set", lambda p=None: svc.set_stack(
        str((p or {}).get("workflow") or ""),
        [{"name": e.get("name"), "strength": e.get("strength"),
          "clipStrength": e.get("clip_strength", e.get("clipStrength"))}
         for e in ((p or {}).get("items") or []) if e.get("name")],
        (p or {}).get("backend")), title="写 LoRA 栈", kind="action", admin_only=True)
