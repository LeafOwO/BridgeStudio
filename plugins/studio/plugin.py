"""Web 与 AI 入口。POST 复用管理角色检查，不允许调用任意能力名。"""
from agentbridge.services import studio


def _route(handler):
    def handle(query, body):
        return handler(body)
    return handle


def setup(ctx):
    ctx.register_command(studio.register)
    for name, (handler, title) in studio.OPERATIONS.items():
        ctx.register_route('POST', '/api/studio/' + name, _route(handler))
        if name not in ('queue', 'cancel'):
            ctx.register_capability('studio.' + name, handler, title=title, admin_only=True,
                                    kind='action' if name == 'reference' else 'inventory')
