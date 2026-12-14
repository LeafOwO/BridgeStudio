"""批量出图命令：把 services 里的注册函数接到 CLI。删掉目录就少一组命令。"""

from agentbridge.services import batch as svc


def setup(ctx):
    ctx.register_command(svc.register)
    add = ctx.register_capability

    add("batch.list", lambda p=None: {
        "items": svc.list_batches(int((p or {}).get("limit") or 20))
    }, title="批次列表", kind="inventory")
