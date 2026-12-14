"""示例插件：演示四类扩展点（CLI 命令 / Web 路由 / 静态资源 / 钩子 + KV 存储）。

删掉这个目录，`hello` 命令和 `/api/hello` 就消失，框架其它部分不受影响。
"""

from __future__ import annotations


def setup(ctx):
    def register(sub, root):
        p = sub.add_parser("hello", help="示例插件：打招呼并累计调用次数")
        p.add_argument("--name", default="world")
        p.set_defaults(handler=run)

    def run(args) -> int:
        count = int(ctx.store.get("count", 0)) + 1
        ctx.store.set("count", count)
        from agentbridge.output import emit_ok

        emit_ok(
            {"hello": args.name, "calls": count, "plugin": ctx.plugin_id},
            human=f"你好，{args.name}（第 {count} 次调用）",
            as_json=not getattr(args, "human", False),
        )
        return 0

    ctx.register_command(register)

    def api_hello(query):
        return {
            "plugin": ctx.plugin_id,
            "calls": int(ctx.store.get("count", 0)),
            "message": "示例插件在线",
        }

    ctx.register_route("GET", "/api/hello", api_hello)

    ctx.register_static("/plugin/hello", "static")

    def before_run(payload):
        ctx.log(f"准备提交工作流：{payload.get('workflow')}")
        return None

    def after_run(payload):
        ctx.log(f"任务结束：{payload.get('prompt_id')}")
        return None

    ctx.register_hook("before_run", before_run)
    ctx.register_hook("after_run", after_run)
