"""可选插件联动的薄封装：只通过宿主能力调用，缺失时返回可读降级。"""
from __future__ import annotations

import base64
import json

from agentbridge import plugins, registry
from agentbridge.output import CliError

INTAKE = "intake"
RUN = "run"
ANNOTATIONS = "annotations"
EXTRACTOR = "extractor"


def _has(name: str, plugin: str | None = None) -> bool:
    try:
        rows = plugins.capability_providers(name)
    except Exception:
        return False
    return any(plugin is None or str(p.get("plugin")) == plugin for p in rows if isinstance(p, dict))


def available() -> dict:
    return {
        "intake": _has("asset.inspect", INTAKE),
        "annotations": _has("annotations.update", ANNOTATIONS),
        "run": _has("run.submit", RUN),
        "extractor": _has("prompt.save", EXTRACTOR) and _has("prompt.libraries", EXTRACTOR),
    }


def _missing(plugin: str, label: str) -> CliError:
    return CliError("unavailable", f"请先启用{label}插件（{plugin}）。")


def _call(name: str, payload: dict, plugin: str, label: str) -> dict:
    try:
        result = plugins.call_capability(name, payload, plugin=plugin)["result"]
    except CliError as exc:
        if exc.code == "capability_not_found":
            raise _missing(plugin, label) from None
        raise
    return result if isinstance(result, dict) else {}


def _require(name: str, plugin: str, label: str) -> None:
    if not _has(name, plugin):
        raise _missing(plugin, label)


def inspect_image(raw: bytes) -> dict:
    _require("asset.inspect", INTAKE, "画风档案库")
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise CliError("bad_param", "图片为空。")
    encoded = base64.b64encode(bytes(raw)).decode("ascii")
    result = _call("asset.inspect", {"image_b64": encoded}, INTAKE, "画风档案库")
    return result if isinstance(result, dict) else {}


def inspect_text(text: str) -> dict:
    _require("asset.inspect", INTAKE, "画风档案库")
    if not isinstance(text, str):
        raise CliError("bad_param", "文字无效。")
    result = _call("asset.inspect", {"text": text, "manual": False}, INTAKE, "画风档案库")
    return result if isinstance(result, dict) else {}


def libraries() -> dict:
    _require("asset.libraries", INTAKE, "画风档案库")
    result = _call("asset.libraries", {}, INTAKE, "画风档案库")
    return result if isinstance(result, dict) else {"libraries": []}


def contribute(payload: dict) -> dict:
    _require("asset.contribute", INTAKE, "画风档案库")
    # 只投影直接需要的字段，避免把大字段传给调用方。
    result = _call("asset.contribute", dict(payload), INTAKE, "画风档案库")
    return {k: result.get(k) for k in ("id", "duplicate", "has_original", "preview_ready", "legacy_status")}


def _annotation_key(group_code: str, md5: str) -> str:
    return json.dumps([str(group_code), str(md5)], ensure_ascii=False, separators=(",", ":"))


def mirror_favorite(group_code: str, md5: str, enabled: bool) -> dict:
    """收藏镜像到 annotations（单向）；不存在或失败不抛错。"""
    if not _has("annotations.update", ANNOTATIONS):
        return {"mirrored": False, "reason": "annotations 插件未启用"}
    try:
        result = _call("annotations.update", {
            "type": "qqcollect", "id": _annotation_key(group_code, md5), "favorite": bool(enabled),
        }, ANNOTATIONS, "收藏与标记")
        return {"mirrored": True, "favorite": bool(result.get("favorite", enabled))}
    except CliError as exc:
        return {"mirrored": False, "reason": exc.message}


def run_targets() -> list[dict]:
    out = []
    try:
        specs = registry.load_all()
    except Exception:
        return []
    for wf_id, spec in sorted(specs.items()):
        try:
            variant = registry.variant_id(spec, None) if registry.variants(spec) else None
        except CliError:
            variant = None
        active = {}
        for field in spec.get("fields") or []:
            if not isinstance(field, dict):
                continue
            key = field.get("key")
            if not isinstance(key, str) or not key or field.get("virtual"):
                continue
            if not registry.field_active(field, variant):
                continue
            active[key] = field
        prompt_slot = spec.get("prompt_slot")
        positive = prompt_slot if prompt_slot in active else ("positive" if "positive" in active else None)
        negative = "negative" if "negative" in active else None
        seeds = [key for key, field in active.items() if field.get("type") == "seed"]
        note = ""
        if positive is None:
            note = "工作流没有可写的正向提示词字段"
        elif not seeds:
            note = "工作流没有可映射的种子字段"
        out.append({
            "id": wf_id,
            "name": spec.get("name") or wf_id,
            "prompt_slot": prompt_slot,
            "positive_field": positive,
            "negative_field": negative,
            "seed_fields": seeds,
            "note": note,
        })
    return out


def submit_run(workflow: str, params: dict) -> dict:
    _require("run.submit", RUN, "出图")
    result = _call("run.submit", {"workflow": workflow, "params": params}, RUN, "出图")
    return {k: result.get(k) for k in ("prompt_id", "workflow", "status")}


def extractor_libraries() -> dict:
    _require("prompt.libraries", EXTRACTOR, "抽取器")
    result = _call("prompt.libraries", {}, EXTRACTOR, "抽取器")
    return {"libraries": result.get("libraries") or []}


def save_to_extractor(text: str, library_id: str = "") -> dict:
    _require("prompt.save", EXTRACTOR, "抽取器")
    payload = {"text": str(text)}
    if library_id:
        payload["library_id"] = str(library_id)
    result = _call("prompt.save", payload, EXTRACTOR, "抽取器")
    return {k: v for k, v in result.items() if k in ("ok", "id", "entry_id", "library_id", "created", "skipped",
                                                     "duplicate", "message", "count", "imported")}
