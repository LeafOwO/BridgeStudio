"""预检、提交与任务状态。"""

from __future__ import annotations

from agentbridge import registry
from agentbridge.comfy import ComfyClient
from agentbridge.services import run_api
from agentbridge.services.workflow import validate_graph
from agentbridge.output import CliError, E_COMFY_DOWN


def validate(wf_id: str, params: dict | None = None) -> dict:
    spec = registry.get(wf_id)
    user_params = params or {}
    registry.validate_param_shape(spec, user_params)
    graph = registry.apply_values(registry.load_graph(spec, user_params), spec, user_params)
    c = ComfyClient(timeout=10)
    if not c.alive():
        raise CliError(E_COMFY_DOWN, "ComfyUI 没在跑，无法预检")
    classes = sorted({str(n.get("class_type")) for n in graph.values()
                      if isinstance(n, dict) and n.get("class_type")})
    info = c.object_info_for(classes)
    report = validate_graph(graph, info, max_errors=50)
    report["workflow"] = wf_id
    report["params_applied"] = sorted((params or {}).keys())
    return report


def submit(wf_id: str, params: dict | None = None, validate_first: bool = False,
           remote: str | None = None) -> dict:
    if validate_first:
        report = validate(wf_id, params)
        if not report.get("valid"):
            raise CliError("validation", f"预检失败：{report.get('error_count')} 个错误",
                           data=report)
    return run_api.submit(wf_id, params or {}, remote=remote)


def job(prompt_id: str) -> dict:
    c = ComfyClient(timeout=5)
    hist = c.history(prompt_id)
    if hist:
        state, detail = c.history_status(hist)
        if state == "done":
            outs = c.extract_outputs(hist)
            return {"prompt_id": prompt_id, "status": "done", "images": [
                {"filename": o.get("filename"), "subfolder": o.get("subfolder"), "kind": o.get("kind")}
                for o in outs if o.get("kind") in ("image", "video", "audio", "3d")
            ]}
        if state == "cancelled":
            return {"prompt_id": prompt_id, "status": "cancelled", "detail": detail}
        return {"prompt_id": prompt_id, "status": "error",
                "failure": c.failure_verdict(prompt_id, hist)}
    qd = c.queue()
    running = [str(i[1]) for i in (qd.get("queue_running") or []) if len(i) > 1]
    pending = [str(i[1]) for i in (qd.get("queue_pending") or []) if len(i) > 1]
    if prompt_id in running:
        return {"prompt_id": prompt_id, "status": "running"}
    if prompt_id in pending:
        return {"prompt_id": prompt_id, "status": "queued", "queue_pos": pending.index(prompt_id) + 1}
    return {"prompt_id": prompt_id, "status": "unknown"}
