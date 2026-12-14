"""Compatibility for the optional local node plugin. Public plugins own their capabilities."""
from __future__ import annotations


def register(ctx, plugin_id: str) -> None:
    if plugin_id != 'comfy_nodes':
        raise ValueError('请升级该插件，能力声明由其 setup 注册')
    add = ctx.register_capability
    from agentbridge.services import nodes as svc

    add("nodes.status", lambda p=None: {
        "items": svc.status((p or {}).get("id"))
    }, title="节点包状态", kind="inventory")
