"""画风切换插件：CLI + Web 面板。

删掉这个目录，`style` 命令和面板一起消失，不影响框架其它部分。
"""

from .service import register, register_routes


def setup(ctx):
    ctx.register_command(register)
    register_routes(ctx)
    ctx.register_static("/plugin/style", "static")
    ctx.register_panel({
        "id": "style",
        "title": "画风切换",
        "icon": "◈",
        "order": 22,
    })
