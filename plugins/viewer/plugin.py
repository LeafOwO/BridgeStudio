"""Built-in web gallery viewer (static panel only)."""
from __future__ import annotations

PLUGIN_ID = "viewer"


def setup(ctx) -> None:
    ctx.register_static(f"/plugin/{PLUGIN_ID}", "static")
    ctx.register_panel({
        "id": PLUGIN_ID,
        "title": "图库查看器",
        "icon": "◉",
        "url": f"/plugin/{PLUGIN_ID}/",
        "order": 26,
    })


__all__ = ["setup"]
