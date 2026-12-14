"""HTTP adapters for models; the host owns access checks and legacy URLs."""
from __future__ import annotations

from agentbridge.comfy import ComfyClient


def api_models(web, q):
    from agentbridge.services.models import SOURCES, _options

    only = web.first(q, "only") or None
    grep = web.first(q, "grep") or None
    selected = [(name, node, field) for name, (node, field) in SOURCES.items()
                if not only or name == only]
    nodes = list(dict.fromkeys(node for _name, node, _field in selected))
    info = web.upstream(
        lambda: ComfyClient(timeout=web.timeout).object_info_for(nodes)
    ) if nodes else {}
    out = {}
    for name, node, field in selected:
        opts = _options(info, node, field)
        if grep:
            opts = [o for o in opts if grep.lower() in str(o).lower()]
        out[name] = opts
    return web.ok(out)


HANDLERS = {
    'api_models': api_models,
}
