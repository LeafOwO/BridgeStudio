"""Delete this directory and the command disappears; the rest of the framework is unaffected."""

from agentbridge.output import CliError
from agentbridge.services import prompt as svc, prompt_sources


def setup(ctx):
    ctx.register_command(svc.register)

    def register(name, fn):
        def handle(query, body):
            if ctx.current_role() != "admin" or not ctx.is_loopback() or not ctx.can_write():
                raise CliError("forbidden", "请从本机管理员面板操作")
            return fn(body)

        handle.local_browser_only = True
        handle.no_store = True
        ctx.register_route("POST", "/api/prompt/v1/" + name, handle)

    register("sources", lambda body: prompt_sources.catalog())
    register("preview", prompt_sources.preview)
    register("directory", prompt_sources.directory)
    register("thumbnails", prompt_sources.thumbnails)

    add = ctx.register_capability

    add("prompt.pools", lambda p=None: svc.list_pools(),
        title="提示词池", kind="source")
    add("prompt.random", lambda p=None: svc.random_scene(
        str((p or {}).get("pool") or ""), (p or {}).get("character"),
        (p or {}).get("seed"), (p or {}).get("id")),
        title="随机提示词", kind="source")
