"""工作流格式识别与大小/结构校验。

支持：
  · UI 格式 `{"nodes": [...], "links": [...]}`
  · API 格式 `{"1": {"class_type": "...", "inputs": {...}}}`
"""

from __future__ import annotations

from .errors import CliError, E_BAD_PARAM

MAX_NODES = 5000
MAX_DEPTH = 32
MAX_TEXT = 1_000_000
META_KEYS = {"_meta", "extra_data", "client_id", "extra"}


def _bad(msg: str):
    raise CliError(E_BAD_PARAM, msg)


def _check_depth(value, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        _bad(f"输入嵌套超过 {MAX_DEPTH} 层")
    if isinstance(value, dict):
        for v in value.values():
            _check_depth(v, depth + 1)
    elif isinstance(value, list):
        for v in value:
            _check_depth(v, depth + 1)
    elif isinstance(value, str) and len(value) > MAX_TEXT:
        _bad(f"单个字符串超过 {MAX_TEXT} 字符")


def _valid_link(value) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and isinstance(value[0], (str, int))
        and not isinstance(value[0], bool)
        and isinstance(value[1], int)
        and not isinstance(value[1], bool)
    )


def validate_ui(data: dict) -> None:
    nodes = data.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        _bad("UI 工作流的 nodes 必须是非空数组")
    if len(nodes) > MAX_NODES:
        _bad(f"节点数超过 {MAX_NODES}")
    for node in nodes:
        if not isinstance(node, dict):
            _bad("UI 节点不是对象")
        if "id" not in node or "type" not in node:
            _bad("UI 节点缺少 id/type")
        if not isinstance(node.get("type"), str) or not node["type"].strip():
            _bad("UI 节点 type 不是非空字符串")
    links = data.get("links")
    if links is not None:
        if not isinstance(links, list):
            _bad("UI links 必须是数组")
        for link in links:
            if isinstance(link, dict):
                if "id" not in link:
                    _bad("UI link 缺少 id")
            elif not (isinstance(link, list) and len(link) == 6):
                _bad("UI link 必须是对象或 6 元数组")
    _check_depth(data)


def validate_api(data: dict) -> None:
    nodes = {k: v for k, v in data.items() if k not in META_KEYS and not str(k).startswith("_")}
    if not nodes:
        _bad("API 工作流是空的")
    if len(nodes) > MAX_NODES:
        _bad(f"节点数超过 {MAX_NODES}")
    for nid, node in nodes.items():
        if not isinstance(node, dict):
            _bad(f"节点 {nid} 不是对象")
        cls = node.get("class_type")
        if not isinstance(cls, str) or not cls.strip():
            _bad(f"节点 {nid} 缺少 class_type")
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            _bad(f"节点 {nid} 的 inputs 不是对象")
        for name, value in inputs.items():
            if _valid_link(value):
                continue
            if isinstance(value, dict):
                if "__value__" not in value or not isinstance(value["__value__"], list):
                    _bad(f"节点 {nid}.{name} 的对象值只允许 __value__ 数组")
                _check_depth(value["__value__"])
                continue
            if isinstance(value, (list, tuple)):
                _bad(f"节点 {nid}.{name} 的数组值只允许 [node, slot] 或 __value__")
            if isinstance(value, str) and len(value) > MAX_TEXT:
                _bad(f"节点 {nid}.{name} 字符串过长")
            _check_depth(value)


def detect(data) -> str:
    """返回 `ui` 或 `api`；无法识别时抛 bad_param。"""
    if not isinstance(data, dict) or not data:
        _bad("工作流必须是非空 JSON 对象")
    if "nodes" in data:
        if not isinstance(data.get("nodes"), list) or not data.get("nodes"):
            _bad("nodes 存在但不是非空数组（可能是空画布或 API 格式混入 nodes）")
        validate_ui(data)
        return "ui"
    validate_api(data)
    return "api"
