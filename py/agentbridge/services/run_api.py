"""统一提交服务：Web / 插件 / CLI 都走这里。

单一流程（顺序冻结）：

    registry.get → 合并 defaults → 图片处理 → registry.apply_values
    → before_run 恰好一次 → ComfyClient.submit

返回 `{prompt_id, workflow, status:"queued"}`；不在这里等待出图，
也不触发 `after_run`（只有真正等待终态的 CLI 才触发一次）。
"""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import re
from pathlib import Path
from typing import Any, Callable

from .. import config, pathsafe, plugins, registry
from ..comfy import ComfyClient, stage_image
from ..output import (
    CliError,
    E_BAD_PARAM,
    E_COMFY_DOWN,
    E_COMFY_HTTP,
    E_COMFY_TIMEOUT,
    E_INTERNAL,
    E_NOT_FOUND,
    E_VALIDATION,
    E_WF_INVALID,
    E_WF_NOT_FOUND,
)

# CliError.code → HTTP 状态码（统一映射，插件 / Web 共用）
HTTP_BY_CODE = {
    E_BAD_PARAM: 400,
    E_NOT_FOUND: 404,
    E_WF_NOT_FOUND: 404,
    E_WF_INVALID: 422,
    E_VALIDATION: 422,
    E_COMFY_DOWN: 503,
    E_COMFY_TIMEOUT: 504,
    E_COMFY_HTTP: 502,
    E_INTERNAL: 500,
    "unauthorized": 401,
    "forbidden": 403,
    "read_only": 403,
    "too_many_requests": 429,
    "too_large": 413,
    "plugin_error": 500,
    "capability_not_found": 404,
    "capability_ambiguous": 409,
    "capability_failed": 500,
    "capability_forbidden": 403,
    "path_denied": 400,
    "backup_corrupt": 500,
    "stale_root": 409,
    "stale_media": 409,
    "version_conflict": 409,
    "source_stale": 409,
    "source_overlap": 409,
    "restore_conflict": 409,
    "gallery_io": 503,
}


def http_status(code: str, default: int = 500) -> int:
    return int(HTTP_BY_CODE.get(str(code), default))


def validate_remote_images(spec: dict, params: dict, remote: str | None) -> None:
    """远程提交的 image 字段只接受 ComfyUI input 内的安全引用。

    合并 defaults 后再查；type=image 与指向 LoadImage.image/mask 的字段都算。
    loopback / CLI（remote 为空且当前请求上下文也无远程地址）放行。
    """
    if not remote or plugins.is_loopback(str(remote)):
        return
    input_dir = Path(config.input_dir())
    merged = {**(spec.get("defaults") or {}), **(params or {})}
    graph = registry.load_graph(spec, merged)
    variant = registry.variant_id(spec, merged) if registry.variants(spec) else None
    for f in spec.get("fields", []):
        key = f.get("key")
        node_id, _inp = registry.field_target(f, variant)
        node = graph.get(node_id) or {}
        cls = str(node.get("class_type") or "")
        is_image = f.get("type") == "image" or (
            cls.startswith("LoadImage") and _inp in ("image", "mask")
        )
        if not is_image:
            continue
        val = merged.get(key)
        if not isinstance(val, str):
            continue
        raw = val.strip()
        if not raw or raw.lower() in ("none", "null", "-"):
            continue
        if "\x00" in raw or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            raise CliError("forbidden", f"图片引用含非法字符：{key}")
        norm = raw.replace("\\", "/")
        if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm) or norm.startswith("\\\\"):
            raise CliError("forbidden", f"远程不能使用本机绝对图片路径：{key}")
        segs = norm.split("/")
        if any(s == "" for s in segs) or any(s == "." or s == ".." or ":" in s for s in segs):
            raise CliError("forbidden", f"图片引用不合法：{key}")
        if any(s.startswith("~") for s in segs):
            raise CliError("forbidden", f"图片引用不合法：{key}")
        target = pathsafe.resolve_within(input_dir, raw)
        if target is None or not target.is_file():
            raise CliError(
                "forbidden",
                f"远程图片必须先在 input 目录里（先 /api/upload）：{key}",
            )


def _effective_remote(remote: str | None) -> str | None:
    return remote if remote is not None else plugins.current_remote()


def _remote_restricted(remote: str | None) -> bool:
    effective = _effective_remote(remote)
    return bool(effective and not plugins.is_loopback(str(effective)))


def submission_target() -> tuple[str, str]:
    cfg = config.load()
    return cfg['active_instance'], cfg['comfy_url']


def _stage_images(spec: dict, params: dict, dry: bool = False,
                  remote: str | None = None, *, client: ComfyClient | None = None) -> dict:
    """`type=image` 的字段：本地路径先传到 ComfyUI 的 input 目录，换成引用名。

    没给值的 image 字段不碰（继续用图里原本写死的那张）；`--dry-run` 只校验路径，
    不产生上传副作用。远程提交只接受已校验的 input 内引用，绝不从工作目录上传文件。
    """
    fmap = {f["key"]: f for f in spec.get("fields", [])}
    restricted = _remote_restricted(remote)
    for key, val in list(params.items()):
        f = fmap.get(key)
        if not f or f.get("type") != "image" or not isinstance(val, str) or not val.strip():
            continue
        text = val.strip()
        if text.lower() in ("none", "null", "-"):
            params[key] = ""
            continue
        if restricted:
            params[key] = text.replace("\\", "/")
            continue
        if dry:
            fp = Path(text)
            looks_local = fp.is_absolute() or ":" in text
            if looks_local and not fp.is_file():
                raise CliError(E_BAD_PARAM, f"图片路径不存在：{text}")
            params[key] = text
            continue
        client = client or ComfyClient()
        params[key] = stage_image(text, client)
    return params


def _apply_hook_result(
    spec: dict,
    graph: dict,
    params: dict,
    result: Any,
) -> tuple[dict, dict]:
    """before_run 的返回值：graph 直接替换；params 覆盖并重新写进图。"""
    if not isinstance(result, dict):
        return graph, params
    hook_params = result.get("params")
    hook_graph = result.get("graph")

    if isinstance(hook_params, dict):
        registry.validate_param_shape(spec, hook_params)
        params = dict(hook_params)

    if isinstance(hook_graph, dict):
        graph = hook_graph
    elif isinstance(hook_params, dict):
        # 只改了 params 没给 graph：把覆盖值重新写进图（未提供的键保持不变）
        graph = registry.apply_values(graph, spec, hook_params)
    return graph, params


def prepare_submission(workflow: str, params: dict, *, dry_run: bool = False,
                       remote: str | None = None, client: ComfyClient | None = None) -> dict:
    """构建 graph 并跑 before_run；不提交。"""
    spec = registry.get(workflow)
    if not isinstance(params, dict):
        raise CliError(E_BAD_PARAM, "params 必须是 JSON 对象")
    from . import lora, studio_edits
    if '__studio_words' in params and '__studio_words' not in registry.field_map(spec):
        params = studio_edits.merge_words(spec, params)
    components = {k for k in params if str(k).startswith(studio_edits.COMPONENT)} - set(registry.field_map(spec))
    dynamic = any(str(key).startswith(lora.STUDIO_PREFIX) for key in params)
    if dynamic or components:
        graph = registry.load_graph(spec, params)
        variant = registry.variant_id(spec, params)
        if components:
            if _remote_restricted(remote):
                raise CliError(E_BAD_PARAM, '临时模型组件仅适用于本机创作台')
            spec = studio_edits.extend_components(spec, graph, variant, components)
    if dynamic:
        extras = lora.studio_fields(graph, variant)
        spec = dict(spec, fields=[*spec['fields'], *extras])
    registry.validate_param_shape(spec, params)
    if not dynamic and not components:
        graph = registry.load_graph(spec, params)
    # defaults 里也可能写了 image 路径：一起过一遍落图，否则它会被原样写进节点
    merged = {**(spec.get("defaults") or {}), **params}
    effective_remote = _effective_remote(remote)
    if effective_remote is not None and not plugins.is_loopback(str(effective_remote)):
        validate_remote_images(spec, params, effective_remote)
    staged = _stage_images(spec, merged, dry=bool(dry_run), remote=effective_remote, client=client)
    graph = registry.apply_values(graph, spec, staged)
    if dynamic:
        graph = lora.insert_studio_loras(graph, staged, variant)
    # 对外只报用户真正传的参数，不把整份 defaults 回显
    user_params = {k: v for k, v in staged.items() if k in params}

    payload = {"workflow": spec["id"], "params": user_params, "graph": graph}
    result = plugins.run_hooks("before_run", payload)
    graph, user_params = _apply_hook_result(spec, graph, user_params, result)
    return {
        "spec": spec,
        "graph": graph,
        "params": user_params,
        "submitted": False,
    }


def _preflight(graph: dict, *, client: ComfyClient | None = None) -> None:
    """提交前预检：节点 / 必填 / 下拉值 / 范围，错了当场拦，不排进队列。"""
    from .workflow import validate_graph

    c = client or ComfyClient(timeout=10)
    if not c.alive():
        raise CliError(E_COMFY_DOWN, f"ComfyUI 没在跑，无法预检（{c.base_url}）")
    classes = sorted(
        {str(n.get("class_type")) for n in graph.values() if isinstance(n, dict) and n.get("class_type")}
    )
    report = validate_graph(graph, c.object_info_for(classes))
    if report["valid"]:
        return
    first = (report.get("errors") or [{}])[0]
    raise CliError(
        E_VALIDATION,
        f"预检没过：{report['error_count']} 个错误（首个：节点 {first.get('node')} {first.get('message')}）",
        hint="逐条看 error.data.errors；或先 `comfyctl wf validate <id>` 单独跑。",
        data=report,
    )


def _checked_graph_snapshot(graph: dict, expected: str) -> dict:
    """校验并从同一份 JSON 还原待发图，隔离钩子持有的可变引用。"""
    try:
        encoded = json.dumps(graph, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if isinstance(expected, str) and hashlib.sha256(encoded).hexdigest() == expected:
            return json.loads(encoded)
    except (TypeError, ValueError, OverflowError, RuntimeError):
        # 包括非 JSON 值、非有限数字及序列化期间图被修改；不回显图内容。
        raise CliError("stale_preview", "无法核对最终工作流，未提交，请重新预览。") from None
    raise CliError("stale_preview", "最终工作流与预览不一致，未提交，请重新预览。")


def submit(workflow: str, params: dict, *, dry_run: bool = False, validate: bool = False,
           remote: str | None = None, expected_graph_hash: str | None = None,
           expected_target: tuple[str, str] | None = None) -> dict:
    """dry_run 只构建。提供预览摘要时，在钩子和可选预检后校验实际待发图。"""
    bound = None
    if expected_target is not None and not dry_run:
        if expected_target != submission_target():
            raise CliError("stale_preview", "当前实例已切换，请重新预览。")
        # 暂存、预检和发送固定同一地址，即使配置在最后一次检查后变化也不会改投。
        bound = ComfyClient(base_url=expected_target[1])
    client_args = {'client': bound} if bound is not None else {}
    prepared = prepare_submission(workflow, params, dry_run=dry_run, remote=remote, **client_args)
    spec = prepared["spec"]
    graph = prepared["graph"]
    user_params = prepared["params"]

    if dry_run:
        return {
            "workflow": spec["id"],
            "params": user_params,
            "nodes": len(graph),
            "submitted": False,
            "status": "dry_run",
        }
    if validate:
        _preflight(graph, **client_args)
    if expected_graph_hash is not None:
        graph = _checked_graph_snapshot(graph, expected_graph_hash)

    if expected_target is not None and expected_target != submission_target():
        raise CliError("stale_preview", "当前实例已切换，请重新预览。")
    client = bound or ComfyClient()
    pid = client.submit(graph)
    return {
        "prompt_id": pid,
        "workflow": spec["id"],
        "status": "queued",
        "params": user_params,
    }


# 图库重抽只接收服务端已投影的最终图。与通用提交隔离，不调用插件或暂存图片。
_REROLL_TIMEOUT = 10.0
_REROLL_INFO_LIMIT = 64 * 1024 * 1024
_REROLL_REPLY_LIMIT = 64 * 1024


def _reroll_target():
    # 只解析一次；localhost 也固定成数值地址，禁止 DNS、跨地址回退及配置切换。
    try:
        url = config.get("comfy_url")
        match = re.fullmatch(r"(https?)://(localhost|[0-9.]+|\[[0-9a-f:]+\])(?::([0-9]{1,5}))?/?",
                             url, re.ASCII | re.IGNORECASE)
        if match:
            scheme, host, port = match.groups()
            secure = scheme.lower() == "https"
            ip = ipaddress.ip_address("127.0.0.1" if host.lower() == "localhost" else host.strip("[]"))
            port = int(port) if port else (443 if secure else 80)
            if ip.is_loopback and 1 <= port <= 65535:
                return (http.client.HTTPSConnection if secure else http.client.HTTPConnection), str(ip), port
    except Exception:
        pass
    raise CliError("forbidden", "重抽仅允许配置中的本机回环 ComfyUI。")


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def _reroll_http(target, body: bytes | None = None):
    # http.client 直连，不读取环境代理、不跟随重定向、不重试。只允许这两个固定请求。
    connection, host, port = target
    client = connection(host, port, timeout=_REROLL_TIMEOUT)
    try:
        if body is None:
            client.request("GET", "/object_info")
            limit = _REROLL_INFO_LIMIT
        else:
            client.request("POST", "/prompt", body, {"Content-Type": "application/json"})
            limit = _REROLL_REPLY_LIMIT
        with client.getresponse() as response:
            if response.status != 200 and (body is None or response.status not in (400, 422)):
                raise ValueError("unexpected HTTP status")
            size = response.length
            if size is not None and size > limit:
                raise ValueError("response too large")
            raw = response.read(limit + 1)
            if len(raw) > limit or (size is not None and len(raw) != size):
                raise ValueError("invalid response length")
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
            if not isinstance(data, dict):
                raise ValueError("invalid JSON object")
            return response.status, data
    finally:
        client.close()


def submit_reroll(graph: dict, before_send: Callable[[], None]) -> dict:
    """预检失败不消费草稿；回调异常原样上抛；占位后绝不重投。"""
    from . import queue, queue_memory, workflow

    if not callable(before_send):
        raise CliError(E_BAD_PARAM, "缺少重抽确认回调。")
    target = _reroll_target()
    try:
        # 预检从实际发送的不可变字节取图，避免回调或另一个线程修改原对象。
        body = json.dumps({"prompt": graph}, ensure_ascii=False, allow_nan=False).encode("utf-8")
        final = json.loads(body, object_pairs_hook=_unique_object)["prompt"]
        if not isinstance(final, dict) or not final or any(
            not isinstance(node, dict) or not isinstance(node.get("class_type"), str)
            or not node["class_type"].strip() or not isinstance(node.get("inputs"), dict)
            for node in final.values()
        ):
            raise ValueError("invalid graph")
    except Exception:
        raise CliError(E_WF_INVALID, "重抽工作流结构无效。", "请重新选择已注册的工作流。") from None

    try:
        _, info = _reroll_http(target)
    except TimeoutError:
        raise CliError(E_COMFY_TIMEOUT, "本机预检超时。", "尚未发送任务。") from None
    except OSError:
        raise CliError(E_COMFY_DOWN, "本机 ComfyUI 不可用。", "尚未发送任务。") from None
    except Exception:
        raise CliError(E_COMFY_HTTP, "未获取有效的节点信息。", "尚未发送任务。") from None

    try:
        report = workflow.validate_graph(final, info)
        valid = report["valid"] is True and all(
            isinstance(info[node["class_type"]].get("input"), dict) for node in final.values()
        )
    except Exception:
        valid = False
    if not valid:
        raise CliError(E_VALIDATION, "重抽工作流预检未通过。", "请核对节点、模型和参数。")

    before_send()
    try:
        status, reply = _reroll_http(target, body)
        pid = reply.get("prompt_id")
        if status == 200 and queue._valid_id(pid) and not reply.get("error"):
            try:
                queue_memory.record_submission(pid, final, source="framework")
            except Exception:
                pass
            return {"status": "queued", "prompt_id": pid}
        if status in (400, 422) and "prompt_id" not in reply and reply.get("error"):
            return {"status": "failed", "message": "本机 ComfyUI 已拒绝任务。"}
    except Exception:
        pass  # 请求可能已入队；不得因连接、响应或解码异常再次发送。
    return {"status": "unknown", "message": "提交结果未确认，请先核对任务中心，勿重复发送。"}


__all__ = ["submit", "submit_reroll", "prepare_submission", "http_status", "_preflight", "_stage_images"]
