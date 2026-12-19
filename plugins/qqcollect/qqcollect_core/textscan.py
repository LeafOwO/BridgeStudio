"""文本消息与图片内嵌元数据的工作流 / 提示词识别辅助。"""
from __future__ import annotations

import json

MAX_WORKFLOW_BYTES = 2 * 1024 * 1024
MAX_PROMPT_CHARS = 16384
MIN_PROMPT_CHARS = 8
MAX_NODES = 10000


def _json_obj(text: str):
    stripped = text.strip()
    if not stripped.startswith("{"):
        return None
    try:
        data = json.loads(stripped)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def workflow_shape(data) -> str:
    """识别 ComfyUI UI 工作流（nodes/links）或 API 图（节点表含 class_type）。"""
    if not isinstance(data, dict) or not data:
        return ""
    nodes = data.get("nodes")
    if isinstance(nodes, list) and len(nodes) <= MAX_NODES and "links" in data and isinstance(data["links"], list):
        return "ui"
    if len(data) > MAX_NODES:
        return ""
    if any(isinstance(v, dict) and v.get("class_type") for v in data.values()) and all(
            isinstance(v, dict) and (v.get("class_type") or k in ("_meta",)) for k, v in data.items()):
        return "api"
    return ""


def classify_workflow_text(text: str) -> dict | None:
    """整段文本是否 ComfyUI 工作流 JSON。返回 {format, raw} 或 None。"""
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None
    raw_size = len(stripped.encode("utf-8", "replace"))
    if raw_size > MAX_WORKFLOW_BYTES:
        # 只有看起来像 JSON 才报超限，避免把长中文正文计入 workflow_too_large。
        if stripped.startswith("{") and ('"nodes"' in stripped[:4096] or '"class_type"' in stripped[:4096]):
            return {"too_large": True, "bytes": raw_size}
        return None
    data = _json_obj(stripped)
    if data is None:
        return None
    fmt = workflow_shape(data)
    if not fmt:
        return None
    return {"format": fmt, "raw": stripped, "nodes": _node_count(data, fmt)}


def _node_count(data: dict, fmt: str) -> int:
    if fmt == "ui":
        return len(data.get("nodes") or [])
    return sum(1 for v in data.values() if isinstance(v, dict) and v.get("class_type"))


def workflow_title(fmt: str, nodes: int) -> str:
    if fmt == "ui":
        return f"ComfyUI 工作流 · {nodes} 节点"
    return f"ComfyUI API 图 · {nodes} 节点"


def _graphs_from_obj(data, depth: int = 0):
    """从 dict 本身或 {workflow/prompt: ...} 包装对象中提取 ComfyUI 图。"""
    if depth > 3 or not isinstance(data, dict):
        return []
    fmt = workflow_shape(data)
    if fmt:
        return [{"format": fmt, "data": data, "nodes": _node_count(data, fmt)}]
    out = []
    for key in ("workflow", "prompt", "comment", "description"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            nested = _json_obj(value)
            if nested is not None:
                out.extend(_graphs_from_obj(nested, depth + 1))
        elif isinstance(value, dict):
            out.extend(_graphs_from_obj(value, depth + 1))
    return out


def workflows_from_fields(fields: dict) -> list[dict]:
    """从媒体容器字段（workflow/prompt/comment/description/parameters）提取 ComfyUI 图。"""
    out = []
    if not isinstance(fields, dict):
        return out
    lowered = {str(k).lower(): v for k, v in fields.items()}
    seen = set()
    for key in ("workflow", "prompt", "comment", "description", "parameters"):
        value = lowered.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        raw = value.strip()
        if len(raw.encode("utf-8", "replace")) > MAX_WORKFLOW_BYTES:
            continue
        data = _json_obj(raw)
        if data is None:
            continue
        fmt = workflow_shape(data)
        if fmt:
            graphs = [{"format": fmt, "data": data, "nodes": _node_count(data, fmt), "top": True}]
        else:
            graphs = _graphs_from_obj(data)
        for graph in graphs:
            graph_raw = raw if graph.pop("top", False) else json.dumps(
                graph["data"], ensure_ascii=False, separators=(",", ":"))
            if len(graph_raw.encode("utf-8", "replace")) > MAX_WORKFLOW_BYTES:
                continue
            digest = graph_raw
            if digest in seen:
                continue
            seen.add(digest)
            out.append({"format": graph["format"], "raw": graph_raw, "nodes": graph["nodes"],
                        "title": workflow_title(graph["format"], graph["nodes"])})
    return out


def keyword_prompt(text: str, keywords: list[str]) -> str | None:
    """文本以「关键词 + 冒号」开头时返回剩余正文。"""
    if not isinstance(text, str):
        return None
    stripped = text.lstrip()
    for word in sorted((str(k) for k in (keywords or []) if str(k)), key=len, reverse=True):
        for sep in ("：", ":"):
            if stripped.startswith(word + sep):
                body = stripped[len(word) + len(sep):].strip()
                if body:
                    return body
    return None
