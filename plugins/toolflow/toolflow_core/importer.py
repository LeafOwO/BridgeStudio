"""导入 / 预览 / 分析：UI 与 API 两种格式。"""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from pathlib import Path

from agentbridge import registry, workflow_store
from agentbridge.comfy import ComfyClient

from . import analyzer, assets, format as fmt, recipes, store, uiconvert
from .errors import E_BAD_PARAM, E_BLOCKED, CliError


def _object_info(classes: list[str] | None = None, timeout: float = 20.0) -> dict:
    try:
        c = ComfyClient(timeout=timeout)
        if not c.alive():
            return {}
        info = c.object_info()
        if classes and isinstance(info, dict):
            return {k: v for k, v in info.items() if k in classes}
        return info if isinstance(info, dict) else {}
    except Exception:
        return {}


def _read_text(path: str | Path | None = None, text: str | None = None) -> str:
    if text is not None:
        if len(text.encode("utf-8")) > 8 * 1024 * 1024:
            raise CliError(E_BAD_PARAM, "工作流文本超过 8MB")
        return text
    if not path:
        raise CliError(E_BAD_PARAM, "缺少 path 或 text")
    fp = Path(path)
    if not fp.is_file():
        raise CliError(E_BAD_PARAM, f"文件不存在：{fp}")
    if fp.suffix.lower() != ".json":
        raise CliError(E_BAD_PARAM, f"只接受 .json：{fp.name}")
    if fp.stat().st_size > 20 * 1024 * 1024:
        raise CliError(E_BAD_PARAM, "工作流文件超过 20MB")
    return fp.read_text(encoding="utf-8-sig")


def _analyze_graph(graph: dict, ui: dict | None, conv: dict | None,
                   object_info: dict | None) -> dict:
    bypass = (conv or {}).get("bypass_nodes") or []
    muted = (conv or {}).get("muted_nodes") or []
    analysis = analyzer.analyze(graph, ui, bypass, muted, object_info)
    analysis["status"] = "ok"
    analysis["source_format"] = "ui" if ui is not None else "api"
    analysis["source"] = {
        "nodes": len(graph),
        "ui_nodes": (conv or {}).get("stats", {}).get("ui_nodes"),
    }
    analysis["convert"] = (conv or {}).get("stats") or {}
    assets.resolve_analysis(analysis)
    analysis["recipes"] = recipes.suggest(analysis)
    return analysis


def _json_fingerprint(value) -> str:
    payload = json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def preview(path: str | None = None, text: str | None = None) -> dict:
    raw = _read_text(path, text)
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise CliError(E_BAD_PARAM, f"不是合法 JSON：{exc}")
    kind = fmt.detect(data)
    conv = None
    if kind == "ui":
        info = _object_info()
        if not info:
            raise CliError(
                E_BLOCKED,
                "UI 格式转换需要 ComfyUI 的 object_info；请先启动 ComfyUI",
                hint="API 格式工作流不依赖它，可直接导入。",
            )
        conv = uiconvert.convert(data, info, strict=True)
        if conv["status"] != "ok":
            return {
                "status": conv["status"],
                "source_format": "ui",
                "convert": conv.get("stats"),
                "missing_classes": conv.get("missing_classes"),
                "unsupported": conv.get("unsupported"),
                "warnings": conv.get("warnings"),
                "analysis": None,
            }
        graph = conv["graph"]
        analysis = _analyze_graph(graph, data, conv, info)
    else:
        graph = {
            k: v for k, v in data.items()
            if isinstance(v, dict) and k not in fmt.META_KEYS and not str(k).startswith("_")
        }
        analysis = _analyze_graph(graph, None, None, _object_info())
    return {
        "status": "ok",
        "source_format": kind,
        "source_fingerprint": _json_fingerprint(data),
        "convert": (conv or {}).get("stats"),
        "analysis": analysis,
        "graph": graph,
        "convert_raw": conv,
    }


def _apply_remaps(graph: dict, analysis: dict) -> None:
    for asset in analysis.get("assets") or []:
        if asset.get("status") != "remapped" or not asset.get("local_name"):
            continue
        node = graph.get(str(asset.get("node"))) or {}
        ins = node.get("inputs")
        if isinstance(ins, dict):
            ins[str(asset.get("input"))] = asset["local_name"]
    for stack in (analysis.get("lora") or {}).get("stacks") or []:
        if stack.get("bypassed") or stack.get("format") == "power":
            continue
        node = graph.get(str(stack.get("node"))) or {}
        ins = node.get("inputs") if isinstance(node.get("inputs"), dict) else None
        if ins is None:
            continue
        items = stack.get("items") or []
        if isinstance(ins.get("loras"), (dict, list)):
            raw = ins["loras"]
            entries = raw.get("__value__") if isinstance(raw, dict) else raw
            if not isinstance(entries, list):
                continue
            by_name = {str(it.get("name")): it.get("local_name") for it in items
                       if it.get("status") == "remapped" and it.get("local_name")}
            for e in entries:
                if isinstance(e, dict) and str(e.get("name")) in by_name:
                    e["name"] = by_name[str(e.get("name"))]
            ins["loras"] = {"__value__": entries} if isinstance(raw, dict) else entries
            if isinstance(ins.get("text"), str):
                ins["text"] = " ".join(
                    f"<lora:{e.get('name')}:{e.get('strength', 1.0)}>"
                    for e in entries if isinstance(e, dict) and e.get("name") and e.get("active", True)
                )
        elif isinstance(ins.get("lora_name"), str) and items:
            first = items[0]
            if first.get("status") == "remapped" and first.get("local_name"):
                ins["lora_name"] = first["local_name"]


def _src_name(wf_id: str, source_format: str) -> str:
    return f"_src_{wf_id}.{'ui' if source_format == 'ui' else 'api'}.json"


def graph_fingerprint(graph: dict) -> str:
    """Canonical sha256 of the execution graph (key order independent)."""
    return _json_fingerprint(graph)


def _duplicate_hit(wf_id: str, other_id: str, spec: dict, reason: str) -> dict:
    return {
        "id": other_id,
        "name": str(spec.get("name") or other_id),
        "source": str(spec.get("_source") or ""),
        "same_id": other_id == wf_id,
        "reason": reason,
    }


def _find_duplicate_workflow(wf_id: str, *graphs: dict,
                             source_fp: str = "",
                             source_format: str = "") -> dict | None:
    """Find an existing workflow with the same source file or execution graph.

    Remap drift is the reason this checks three layers:
      1. `<spec_dir>/_src_<id>.<api|ui>.json` — the exact imported source;
      2. the raw imported graph;
      3. the post-remap graph.
    If a local LoRA/asset disappears, a re-import may no longer remap the same
    names, so the effective graph differs even though the JSON file is identical.
    """
    digests = {graph_fingerprint(graph) for graph in graphs if isinstance(graph, dict)}
    if not digests and not source_fp:
        return None
    for other_id, spec in sorted(registry.load_all().items()):
        if source_fp and source_format:
            spec_path = Path(str(spec.get("_file") or ""))
            if spec_path:
                src = spec_path.parent / _src_name(other_id, source_format)
                try:
                    if src.is_file():
                        raw_data = json.loads(src.read_text(encoding="utf-8-sig"))
                        if _json_fingerprint(raw_data) == source_fp:
                            return _duplicate_hit(wf_id, other_id, spec, "source")
                except (OSError, ValueError):
                    pass
        if not digests:
            continue
        try:
            other_graph = registry.load_graph(spec)
        except Exception:  # noqa: BLE001 - broken entry must not block imports
            continue
        if isinstance(other_graph, dict) and graph_fingerprint(other_graph) in digests:
            return _duplicate_hit(wf_id, other_id, spec, "graph")
    return None


def import_workflow(*, path: str | None = None, text: str | None = None,
                    wf_id: str, name: str | None = None, apply: bool = False,
                    force: bool = False, allow_duplicate: bool = False) -> dict:
    wf_id = str(wf_id or "").strip()
    if not registry.valid_id(wf_id):
        raise CliError(E_BAD_PARAM, f"工作流 id 不合法：{wf_id!r}")
    prev = preview(path, text)
    if prev["status"] != "ok":
        return {
            "status": prev["status"], "applied": False, "id": wf_id,
            "source_format": prev.get("source_format"),
            "convert": prev.get("convert"),
            "missing_classes": prev.get("missing_classes"),
            "unsupported": prev.get("unsupported"),
            "warnings": prev.get("warnings"),
        }
    analysis = prev["analysis"]
    graph = json.loads(json.dumps(prev["graph"]))  # deep copy
    _apply_remaps(graph, analysis)
    analysis["workflow"] = wf_id
    analysis["source_format"] = prev["source_format"]
    analysis["generated_at"] = int(time.time())

    duplicate = None if allow_duplicate else _find_duplicate_workflow(
        wf_id, prev["graph"], graph,
        source_fp=str(prev.get("source_fingerprint") or ""),
        source_format=str(prev.get("source_format") or ""),
    )
    if duplicate is not None:
        label = f"「{duplicate['name']}」（{duplicate['id']}）"
        return {
            "status": "duplicate",
            "applied": False,
            "id": wf_id,
            "source_format": prev["source_format"],
            "duplicate_of": duplicate,
            "message": f"与现有工作流{label}完全一致，已跳过导入。",
            "summary": store.summary(analysis),
            "analysis": analysis,
        }

    if not apply:
        return {
            "status": "ok", "applied": False, "id": wf_id,
            "source_format": prev["source_format"], "convert": prev.get("convert"),
            "analysis": analysis, "summary": store.summary(analysis),
        }

    prompts = analysis.get("prompts") or {}
    spec = {
        "id": wf_id,
        "name": name or wf_id,
        "description": f"toolflow 导入（{prev['source_format']}）",
        "api_file": f"{wf_id}.api.json",
        "source_format": prev["source_format"],
        "prompt_slot": prompts.get("prompt_slot"),
        "fields": prompts.get("fields") or [],
        "defaults": {},
        "_toolflow": {"source_format": prev["source_format"]},
    }

    def mutate_spec(d):
        d.update(spec)

    res = workflow_store.mutate(
        wf_id, "import", create=True, force=force,
        mutate_spec=mutate_spec, mutate_graph=lambda g: g.update(graph),
    )
    src_copy = Path(res["spec_path"]).parent / _src_name(wf_id, prev["source_format"])
    warning = ""
    try:
        if path:
            shutil.copy2(Path(path), src_copy)
        elif text is not None:
            src_copy.write_text(text, encoding="utf-8")
    except OSError as exc:
        warning = f"源文件保存失败：{exc}"
    analysis["source"]["file"] = src_copy.name
    try:
        analysis["spec_sha256"] = store.file_sha256(Path(res["spec_path"]))
        analysis["api_sha256"] = store.file_sha256(Path(res["api_path"]))
    except OSError:
        pass
    store.write_analysis(wf_id, analysis)
    return {
        "status": "ok", "applied": True, "id": wf_id,
        "source_format": prev["source_format"],
        "spec_file": res["spec_path"], "api_file": res["api_path"],
        "convert": prev.get("convert"),
        "backup": res.get("backup"), "warning": warning,
        "summary": store.summary(analysis), "analysis": analysis,
    }


def analyze_existing(wf_id: str) -> dict:
    spec = registry.get(wf_id)
    graph_path = workflow_store.resolve_graph(spec)
    graph = registry.load_graph(spec)
    source_format = str(spec.get("source_format") or "api")
    ui = None
    conv = None
    src = Path(spec["_file"]).parent / _src_name(wf_id, source_format)
    if source_format == "ui" and src.is_file():
        try:
            ui = json.loads(src.read_text(encoding="utf-8-sig"))
            info = _object_info()
            if info:
                conv = uiconvert.convert(ui, info, strict=False)
                if conv.get("status") == "ok" and conv.get("graph"):
                    graph = conv["graph"]
        except Exception:
            pass
    analysis = _analyze_graph(graph, ui, conv, _object_info())
    analysis["workflow"] = wf_id
    analysis["source_format"] = source_format
    analysis["source"]["file"] = src.name if src.is_file() else ""
    try:
        analysis["spec_sha256"] = store.file_sha256(Path(spec["_file"]))
        analysis["api_sha256"] = store.file_sha256(graph_path)
    except OSError:
        pass
    store.write_analysis(wf_id, analysis)
    return analysis


def get_analysis(wf_id: str, refresh: bool = False) -> dict:
    if refresh:
        return analyze_existing(wf_id)
    data = store.read_analysis(wf_id)
    if not data:
        return analyze_existing(wf_id)
    spec = registry.get(wf_id)
    graph_path = workflow_store.resolve_graph(spec)
    if store.is_stale(data, spec, graph_path):
        return analyze_existing(wf_id)
    return data


def scan_local() -> dict:
    from agentbridge.services import setup as setup_svc

    report = setup_svc.scan_workflows_report()
    return {
        "items": report.get("items") or [],
        "truncated": report.get("truncated"),
        "scanned": report.get("scanned"),
    }
