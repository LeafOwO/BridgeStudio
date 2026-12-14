"""HTTP adapters for queue; the host owns access checks and legacy URLs."""
from __future__ import annotations

from pathlib import Path
import urllib.parse

from agentbridge import config, plugins
from agentbridge.output import CliError
from agentbridge.services import queue
from agentbridge.comfy import ComfyClient, verdict_hint


def api_cancel_pending(query, body):
    if plugins.current_role() != 'admin':
        raise CliError('forbidden', '只有管理员可以取消等待任务')
    if query:
        raise CliError('bad_param', '请在请求体中指定一个 prompt_id')
    return queue.cancel_pending(queue.payload_id(body))


def api_job(web, q):
    pid = web.first(q, 'id')
    if 'detail' in q:
        # The legacy job status GET is also available to viewers. Never broaden it.
        if plugins.current_role() != 'admin':
            return web.err('forbidden', '任务详情只允许管理员访问', status=403)
        if q['detail'] != ['1'] or len(q.get('id', [])) != 1:
            return web.err('bad_param', '请指定唯一的 id 和 detail=1')
        data = web.upstream(lambda: queue.detail(pid, timeout=web.timeout))
        status, headers, body = web.ok(data)
        return status, {**headers, 'Cache-Control': 'private, no-store'}, body
    if not pid:
        return web.err("bad_param", "缺少 id")
    is_admin = plugins.current_role() == "admin"
    c = ComfyClient(timeout=web.timeout)
    hist = web.upstream(lambda: c.history(pid))
    if hist:
        state, detail = c.history_status(hist)
        if state == "cancelled":
            return web.ok({"status": "cancelled", "detail": detail if is_admin else "任务已取消"})
        if state == "error":
            if not is_admin:
                return web.ok({"status": "error", "detail": "任务执行失败"})
            failure = c.failure_verdict(pid, hist)
            return web.ok(
                {
                    "status": "error",
                    "detail": detail,
                    "failure": failure,
                    "hint": verdict_hint(failure),
                }
            )
        outputs = c.extract_outputs(hist)
        items = []
        for o in outputs:
            row = dict(o)
            # 用 ComfyUI 返回的已校验落点反推 rel，不直接拼 filename：
            # 自定义节点能往 filename 塞 `?`/`#`，那样查询参数会被前端截断，
            # 扩展名白名单也会失效（`/api/image?path=x.png?...`）。
            if row.get("path"):
                row["url"] = "/api/image?path=" + urllib.parse.quote(
                    str(Path(row["path"]).relative_to(config.output_dir())).replace("\\", "/")
                )
                row["name"] = row.get("filename") or Path(row["path"]).name
            if not is_admin:
                row.pop("path", None)
                row.pop("content", None)
                if not row.get("url"):
                    row.pop("url", None)
            items.append(row)
        return web.ok({"status": "done", "images": [i for i in items if i.get("kind") == "image"], "outputs": items})

    state = web.job_state(pid)
    if state:
        return web.ok(state)
    return web.ok({"status": "unknown"})


def api_progress(web, q):
    from agentbridge.services import progress

    pid = web.first(q, "id")
    if not pid:
        return web.err("bad_param", "缺少 id")
    progress.start()
    return web.ok({"prompt_id": pid, **progress.snapshot(pid), "watcher": progress.status()})


def api_interrupt(web, q):
    web.upstream(lambda: ComfyClient(timeout=web.timeout).interrupt())
    return web.ok({"interrupted": True})


def api_free(web, q):
    """卸载模型、释放显存（等价于 `comfyctl free`）。

    ComfyUI 跑完不会主动卸模型，缓存会一直占着；存面板里给一只手点的地方。
    """
    def work():
        c = ComfyClient(timeout=web.timeout)
        if c.probe(web.timeout) is None:
            return False
        c.free_memory()
        return True

    if not web.upstream(work):
        return web.err("comfy_down", "ComfyUI 没在跑，无需释放显存")
    return web.ok({"freed": True})


def api_clear(web, q):
    def work():
        c = ComfyClient(timeout=web.timeout)
        qd = c.queue()
        ids = [str(i[1]) for i in (qd.get("queue_pending") or []) if len(i) > 1]
        if ids:
            c.delete_queued(ids)
        return len(ids)

    return web.ok({"removed": web.upstream(work)})


HANDLERS = {
    'api_job': api_job,
    'api_progress': api_progress,
    'api_interrupt': api_interrupt,
    'api_free': api_free,
    'api_clear': api_clear,
}
