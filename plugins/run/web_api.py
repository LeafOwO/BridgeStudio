"""HTTP adapters for run; the host owns access checks and legacy URLs."""
from __future__ import annotations

from agentbridge import plugins
from agentbridge.services import run_api
from agentbridge.output import CliError


def api_run(web, q, body):
    """兼容入口：与 CLI / 插件共用 run_api.submit 的单一提交流程。"""
    wf = body.get("workflow")
    params = body.get("params") or {}
    if not wf:
        return web.err("bad_param", "缺少 workflow")
    if not isinstance(params, dict):
        return web.err("bad_param", "params 必须是 JSON 对象")
    try:
        result = run_api.submit(str(wf), params, remote=plugins.current_remote())
    except CliError as exc:
        return web.err(exc.code, exc.message, exc.hint, status=run_api.http_status(exc.code, 400))
    return web.ok(result)


HANDLERS = {
    'api_run': api_run,
}
