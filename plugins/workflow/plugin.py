"""Delete this directory and the command disappears; the rest of the framework is unaffected."""

from agentbridge.output import CliError
from agentbridge.services import workflow as svc


def _first(query, key):
    raw = (query or {}).get(key)
    if isinstance(raw, (list, tuple)):
        return str(raw[0]) if raw else ""
    return str(raw or "")


def setup(ctx):
    from .web_api import HANDLERS
    from . import meta as meta_svc
    ctx.web_handlers = HANDLERS
    ctx.register_command(svc.register)

    def _authorize_write():
        if ctx.current_role() != "admin" or not ctx.is_loopback():
            raise CliError("forbidden", "仅本机管理员可修改工作流整理信息。")

    def get_meta(query=None, body=None):
        wid = _first(query, "id")
        if wid:
            return {"workflow": wid, "meta": meta_svc.get_meta(wid)}
        return {"meta": meta_svc.list_meta()}

    def post_meta(query, body):
        _authorize_write()
        if not isinstance(body, dict) or set(body) != {"workflow", "changes"}:
            raise CliError("bad_param", "需要 workflow 与 changes")
        if not isinstance(body["changes"], dict):
            raise CliError("bad_param", "changes 必须是对象")
        return meta_svc.update_meta(body["workflow"], body["changes"])

    def dependencies(query, body=None):
        wid = _first(query, "id")
        if not wid:
            raise CliError("bad_param", "缺少 id")
        dep = meta_svc.analyze_dependencies(wid)
        dep["text"] = meta_svc.format_dependencies(dep)
        return dep

    def trash(query, body):
        _authorize_write()
        if not isinstance(body, dict) or body.get("confirm") is not True:
            raise CliError("bad_param", "移入备份回收需要 confirm: true")
        if set(body) - {"id", "confirm", "force_refs"}:
            raise CliError("bad_param", "请求包含未知字段")
        wid = body.get("id")
        if not isinstance(wid, str) or not wid:
            raise CliError("bad_param", "缺少 id")
        from agentbridge import workflow_store
        try:
            return workflow_store.delete(wid, force_refs=body.get("force_refs") is True)
        except CliError:
            raise

    ctx.register_route("GET", "/api/workflow/meta", get_meta)
    ctx.register_route("POST", "/api/workflow/meta", post_meta)
    post_meta.local_browser_only = True
    ctx.register_route("GET", "/api/workflow/dependencies", dependencies)
    ctx.register_route("POST", "/api/workflow/trash", trash)
    trash.local_browser_only = True

    ctx.register_capability(
        "workflow.dependencies",
        lambda p=None: meta_svc.analyze_dependencies(str((p or {}).get("id") or "")),
        title="工作流依赖清单", kind="inventory", admin_only=True, scope="local")
    ctx.register_capability(
        "workflow.meta",
        lambda p=None: meta_svc.list_meta(),
        title="工作流整理元数据", kind="inventory")
