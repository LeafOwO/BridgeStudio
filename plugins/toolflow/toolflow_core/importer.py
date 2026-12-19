"""导入 / 预览 / 分析：UI 与 API 两种格式。"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
import time
from pathlib import Path

from agentbridge import registry, workflow_store
from agentbridge.comfy import ComfyClient

from . import analyzer, assets, format as fmt, recipes, store, uiconvert
from .errors import E_BAD_PARAM, E_BLOCKED, CliError


def _graph_classes(graph: dict | None) -> list[str]:
    out: set[str] = set()
    if isinstance(graph, dict):
        for node in graph.values():
            if not isinstance(node, dict):
                continue
            cls = node.get("class_type")
            if isinstance(cls, str) and cls.strip():
                out.add(cls.strip())
    return sorted(out)


def _ui_classes(ui: dict | None) -> list[str]:
    out: set[str] = set()
    if isinstance(ui, dict):
        flat = uiconvert.flatten(ui)
        for node in flat.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            typ = node.get("type")
            if not isinstance(typ, str):
                continue
            typ = typ.strip()
            if not typ or uiconvert.is_frontend_type(typ):
                continue
            out.add(typ)
    return sorted(out)


def _object_info(classes: list[str] | None = None, timeout: float = 20.0) -> dict:
    names: list[str] = []
    for cls in classes or []:
        if isinstance(cls, str):
            cls = cls.strip()
            if cls and cls not in names:
                names.append(cls)
    if not names:
        return {}
    try:
        c = ComfyClient(timeout=timeout)
        info = c.object_info_for(names)
        return info if isinstance(info, dict) else {}
    except Exception:
        return {}


def _safe_id_from_source(source: str | Path | None) -> str:
    text = str(source or "").strip()
    if not text:
        return "wf_imported"
    base = text.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not base:
        return "wf_imported"
    stem = Path(base).stem
    return registry.auto_id(stem)


def _suggested_id(path: str | Path | None = None, filename: str | None = None) -> str:
    if filename is not None and str(filename).strip():
        return _safe_id_from_source(filename)
    if path is not None and str(path).strip():
        return _safe_id_from_source(Path(path).name)
    return "wf_imported"


def _unique_workflow_id(base: str, used: set[str] | None = None) -> str:
    """自动 id 撞名时追加 _2/_3；显式指定的 wf_id 不走这里。"""
    taken = {str(k).casefold() for k in registry.load_all()}
    if used:
        taken.update(str(k).casefold() for k in used)
    candidate, n = base, 2
    while candidate.casefold() in taken or workflow_store.find_layers(candidate):
        suffix = f"_{n}"
        candidate = base[:max(1, 64 - len(suffix))].rstrip("._-") + suffix
        n += 1
    return candidate


def _read_text(path: str | Path | None = None, text: str | None = None) -> str:
    if text is not None:
        if len(text.encode("utf-8")) > 20 * 1024 * 1024:
            raise CliError(E_BAD_PARAM, "工作流文本超过 20MB")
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


def _prepare_preview_data(path: str | None = None, text: str | None = None,
                          filename: str | None = None) -> dict:
    raw = _read_text(path, text)
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise CliError(E_BAD_PARAM, f"不是合法 JSON：{exc}")
    kind = fmt.detect(data)
    prep = {
        "status": "ok",
        "source_format": kind,
        "source_fingerprint": _json_fingerprint(data),
        "suggested_id": _unique_workflow_id(_suggested_id(path, filename)),
        "convert": None,
        "convert_raw": None,
        "analysis": None,
        "graph": None,
    }
    conv = None
    if kind == "ui":
        info = _object_info(_ui_classes(data))
        if not info:
            raise CliError(
                E_BLOCKED,
                "UI 格式转换需要 ComfyUI 的 object_info；请先启动 ComfyUI",
                hint="API 格式工作流不依赖它，可直接导入。",
            )
        conv = uiconvert.convert(data, info, strict=True)
        prep["convert"] = conv.get("stats")
        prep["convert_raw"] = conv
        prep["warnings"] = conv.get("warnings") or []
        if conv["status"] != "ok":
            prep.update({
                "status": conv["status"],
                "missing_classes": conv.get("missing_classes"),
                "unsupported": conv.get("unsupported"),
                "warnings": conv.get("warnings"),
            })
            return prep
        graph = conv["graph"]
        analysis = _analyze_graph(graph, data, conv, info)
    else:
        graph = {
            k: v for k, v in data.items()
            if isinstance(v, dict) and k not in fmt.META_KEYS and not str(k).startswith("_")
        }
        analysis = _analyze_graph(graph, None, None, _object_info(_graph_classes(graph)))
    prep["graph"] = graph
    prep["analysis"] = analysis
    return prep


def preview(path: str | None = None, text: str | None = None,
            filename: str | None = None) -> dict:
    prep = _prepare_preview_data(path, text, filename)
    if prep["status"] != "ok":
        return {
            "status": prep["status"],
            "source_format": prep["source_format"],
            "suggested_id": prep["suggested_id"],
            "convert": prep.get("convert"),
            "missing_classes": prep.get("missing_classes"),
            "unsupported": prep.get("unsupported"),
            "warnings": prep.get("warnings"),
            "analysis": None,
        }
    return {
        "status": "ok",
        "source_format": prep["source_format"],
        "source_fingerprint": prep["source_fingerprint"],
        "suggested_id": prep["suggested_id"],
        "convert": prep.get("convert"),
        "warnings": prep.get("warnings"),
        "analysis": prep["analysis"],
        "graph": prep["graph"],
        "convert_raw": prep.get("convert_raw"),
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
        if stack.get("bypassed"):
            continue
        node = graph.get(str(stack.get("node"))) or {}
        ins = node.get("inputs") if isinstance(node.get("inputs"), dict) else None
        if ins is None:
            continue
        items = stack.get("items") or []
        if stack.get("format") == "power":
            # rgthree Power Lora Loader：inputs 是 lora_1 / lora_2 字典槽。
            by_name = {str(it.get("name")): it.get("local_name") for it in items
                       if it.get("status") == "remapped" and it.get("local_name")}
            for value in ins.values():
                if isinstance(value, dict) and isinstance(value.get("lora"), str):
                    if value["lora"] in by_name:
                        value["lora"] = by_name[value["lora"]]
            continue

        def lora_tags(entries):
            tags = []
            for e in entries:
                if not isinstance(e, dict) or not e.get("name") or not e.get("active", True):
                    continue
                strength = e.get("strength", 1.0)
                clip = e.get("clipStrength", e.get("clip_strength", strength))
                if clip is not None and str(clip) != str(strength):
                    tags.append(f"<lora:{e.get('name')}:{strength}:{clip}>")
                else:
                    tags.append(f"<lora:{e.get('name')}:{strength}>")
            return " ".join(tags)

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
                ins["text"] = lora_tags(entries)
        elif isinstance(ins.get("lora_name"), str) and items:
            first = items[0]
            if first.get("status") == "remapped" and first.get("local_name"):
                ins["lora_name"] = first["local_name"]
        elif isinstance(ins.get("text"), str) and items:
            # LoraManager 只有 text 的图：按分析项重建，保留 clipStrength。
            mapped = []
            for it in items:
                entry = dict(it)
                if entry.get("status") == "remapped" and entry.get("local_name"):
                    entry["name"] = entry["local_name"]
                if entry.get("clip_strength") is not None:
                    entry["clipStrength"] = entry.get("clip_strength")
                mapped.append(entry)
            ins["text"] = lora_tags(mapped)


def filter_missing_lora_graph(graph: dict, analysis: dict) -> None:
    for st in (analysis.get("lora") or {}).get("stacks") or []:
        if st.get("bypassed") or st.get("format") == "power":
            continue
        node = graph.get(str(st.get("node")) or "")
        if not node:
            continue
        ins = node.get("inputs") or {}
        raw = ins.get("loras")
        entries = raw.get("__value__") if isinstance(raw, dict) else raw
        if not isinstance(entries, list):
            continue
        keep = []
        for idx, e in enumerate(entries):
            item = (st.get("items") or [])[idx] if idx < len(st.get("items") or []) else {}
            if item.get("active", True) and item.get("status") == "missing":
                continue
            keep.append(e)
        ins["loras"] = {"__value__": keep} if isinstance(raw, dict) else keep
        if isinstance(ins.get("text"), str):
            ins["text"] = " ".join(
                f"<lora:{e.get('name')}:{e.get('strength', 1.0)}>"
                for e in keep if isinstance(e, dict) and e.get("name") and e.get("active", True)
            )


def resolved_graphs(spec: dict, analysis: dict) -> tuple[dict[str | None, dict], str | None]:
    """加载并按分析结果重映射所有变体图；返回 ({variant: graph}, default_variant)。"""
    variant_ids = sorted(registry.variants(spec))
    if not variant_ids:
        graph = registry.load_graph(spec)
        _apply_remaps(graph, analysis)
        return {None: graph}, None
    vf = str(spec.get("variant_field"))
    default_variant = registry.variant_id(spec, None)
    graphs: dict[str | None, dict] = {}
    for vid in variant_ids:
        graph = registry.load_graph(spec, {vf: vid})
        _apply_remaps(graph, analysis)
        graphs[vid] = graph
    return graphs, default_variant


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
                    filename: str | None = None, wf_id: str | None = None,
                    name: str | None = None, apply: bool = False,
                    force: bool = False, allow_duplicate: bool = False) -> dict:
    wf_id = str(wf_id or "").strip()
    if wf_id:
        if not registry.valid_id(wf_id):
            raise CliError(E_BAD_PARAM, f"工作流 id 不合法：{wf_id!r}")
    else:
        wf_id = _unique_workflow_id(_suggested_id(path, filename))
    prep = _prepare_preview_data(path, text, filename)
    if prep["status"] != "ok":
        return {
            "status": prep["status"], "applied": False, "id": wf_id,
            "source_format": prep.get("source_format"),
            "convert": prep.get("convert"),
            "missing_classes": prep.get("missing_classes"),
            "unsupported": prep.get("unsupported"),
            "warnings": prep.get("warnings"),
        }
    analysis = prep["analysis"]
    graph = json.loads(json.dumps(prep["graph"]))  # deep copy
    _apply_remaps(graph, analysis)
    analysis["workflow"] = wf_id
    analysis["source_format"] = prep["source_format"]
    analysis["generated_at"] = int(time.time())

    duplicate = None if allow_duplicate else _find_duplicate_workflow(
        wf_id, prep["graph"], graph,
        source_fp=str(prep.get("source_fingerprint") or ""),
        source_format=str(prep.get("source_format") or ""),
    )
    if duplicate is not None:
        label = f"「{duplicate['name']}」（{duplicate['id']}）"
        return {
            "status": "duplicate",
            "applied": False,
            "id": wf_id,
            "source_format": prep["source_format"],
            "duplicate_of": duplicate,
            "duplicate_of_id": duplicate.get("id"),
            "duplicate_of_name": duplicate.get("name"),
            "duplicate_reason": duplicate.get("reason"),
            "message": f"与现有工作流{label}完全一致，已跳过导入。",
            "summary": store.summary(analysis),
            "analysis": analysis,
        }

    if not apply:
        return {
            "status": "ok", "applied": False, "id": wf_id,
            "source_format": prep["source_format"], "convert": prep.get("convert"),
            "analysis": analysis, "summary": store.summary(analysis),
        }

    prompts = analysis.get("prompts") or {}
    spec = {
        "id": wf_id,
        "name": name or wf_id,
        "description": f"toolflow 导入（{prep['source_format']}）",
        "api_file": f"{wf_id}.api.json",
        "source_format": prep["source_format"],
        "prompt_slot": prompts.get("prompt_slot"),
        "fields": prompts.get("fields") or [],
        "defaults": {},
        "_toolflow": {"source_format": prep["source_format"]},
    }

    def mutate_spec(d):
        d.update(spec)

    res = workflow_store.mutate(
        wf_id, "import", create=True, force=force,
        mutate_spec=mutate_spec, mutate_graph=lambda g: g.update(graph),
    )
    src_copy = Path(res["spec_path"]).parent / _src_name(wf_id, prep["source_format"])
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
        "source_format": prep["source_format"],
        "spec_file": res["spec_path"], "api_file": res["api_path"],
        "convert": prep.get("convert"),
        "backup": res.get("backup"), "warning": warning,
        "summary": store.summary(analysis), "analysis": analysis,
    }


def _merge_variant_analyses(items: list[tuple[str, dict]]) -> dict:
    base = copy.deepcopy(items[0][1])
    prompts = base.setdefault("prompts", {})
    for role in ("positive", "negative"):
        prompts.setdefault(role, {}).setdefault("sources", [])
    for arr in ("others", "bypassed_sources", "hidden"):
        prompts.setdefault(arr, [])
    composed = ""
    fields: list[dict] = []
    keys: set[str] = set()
    targets: dict[str, tuple[str, object]] = {}
    stacks: list[dict] = []
    stack_ids: set[str] = set()
    assets: list[dict] = []
    asset_keys: set[tuple] = set()
    samplers: list[str] = []
    warnings: list[str] = []
    hidden_sig: set[tuple] = set()
    node_counts: list[int] = []
    for vid, an in items:
        p = an.get("prompts") or {}
        for role in ("positive", "negative"):
            dest = prompts[role]["sources"]
            for s in (p.get(role) or {}).get("sources") or []:
                sig = (s.get("node"), s.get("input"), s.get("text"))
                if not any((x.get("node"), x.get("input"), x.get("text")) == sig for x in dest):
                    dest.append(copy.deepcopy(s))
        for arr_key in ("others", "bypassed_sources", "hidden"):
            dest = prompts.setdefault(arr_key, [])
            for s in p.get(arr_key) or []:
                if arr_key == "hidden":
                    sig = (s.get("node"), s.get("class_type"), s.get("input"), s.get("reason"))
                    if sig in hidden_sig:
                        continue
                    hidden_sig.add(sig)
                    dest.append(copy.deepcopy(s))
                    continue
                raw = json.dumps(s, sort_keys=True, ensure_ascii=False)
                if not any(json.dumps(x, sort_keys=True, ensure_ascii=False) == raw for x in dest):
                    dest.append(copy.deepcopy(s))
        if not composed and p.get("composed_text"):
            composed = p["composed_text"]
        for f in p.get("fields") or []:
            key = str(f.get("key"))
            target = (str(f.get("node")), f.get("input"))
            if key not in keys:
                fields.append(dict(f))
                keys.add(key)
                targets[key] = target
            elif targets.get(key) != target:
                nk = f"{key}_{vid}"
                n = 2
                while nk in keys:
                    nk = f"{key}_{vid}_{n}"
                    n += 1
                fields.append(dict(f, key=nk))
                keys.add(nk)
                targets[nk] = target
        for st in (an.get("lora") or {}).get("stacks") or []:
            sid = str(st.get("id") or st.get("node"))
            if sid in stack_ids:
                continue
            stack_ids.add(sid)
            stacks.append(copy.deepcopy(st))
        for a in an.get("assets") or []:
            ag = (a.get("kind"), a.get("node"), a.get("input"), a.get("value"))
            if ag in asset_keys:
                continue
            asset_keys.add(ag)
            assets.append(copy.deepcopy(a))
        for s in an.get("samplers") or []:
            if str(s) not in samplers:
                samplers.append(str(s))
        for w in an.get("warnings") or []:
            if w not in warnings:
                warnings.append(w)
        try:
            node_counts.append(int((an.get("source") or {}).get("nodes") or 0))
        except (TypeError, ValueError):
            pass
    prompts["fields"] = fields
    prompts["composed_text"] = composed or None
    prompts["hidden"] = prompts.get("hidden") or []
    prompts["hidden_count"] = len(prompts["hidden"])
    base["prompts"] = prompts
    base["lora"] = {"stacks": stacks}
    base["assets"] = assets
    base["samplers"] = samplers
    base["warnings"] = warnings
    base["variants_analyzed"] = [vid for vid, _ in items]
    if node_counts and isinstance(base.get("source"), dict):
        base["source"]["nodes"] = max(node_counts)
    return base


def analyze_existing(wf_id: str) -> dict:
    spec = registry.get(wf_id)
    graph_path = workflow_store.resolve_graph(spec)
    variant_ids = sorted(registry.variants(spec))
    source_format = str(spec.get("source_format") or "api")
    if variant_ids:
        default_variant = registry.variant_id(spec, None)
        graphs: dict[str, dict] = {}
        classes: set[str] = set()
        for vid in variant_ids:
            vg = registry.load_graph(spec, {str(spec.get("variant_field")): vid})
            graphs[vid] = vg
            classes |= set(_graph_classes(vg))
        info = _object_info(sorted(classes))
        items = [(vid, _analyze_graph(graphs[vid], None, None, info)) for vid in variant_ids]
        analysis = _merge_variant_analyses(items)
        analysis["workflow"] = wf_id
        analysis["source_format"] = source_format
        analysis["source"]["file"] = ""
        analysis["variants_analyzed"] = variant_ids
        variant_sha: dict[str, str] = {}
        for vid in variant_ids:
            try:
                variant_sha[vid] = store.file_sha256(registry.api_path(spec, vid))
            except Exception:
                pass
        analysis["api_variants_sha256"] = variant_sha
        try:
            analysis["spec_sha256"] = store.file_sha256(Path(spec["_file"]))
            analysis["api_sha256"] = store.file_sha256(graph_path)
        except OSError:
            pass
        store.write_analysis(wf_id, analysis)
        return analysis
    graph = registry.load_graph(spec)
    ui = None
    conv = None
    ui_classes: list[str] = []
    src = Path(spec["_file"]).parent / _src_name(wf_id, source_format)
    if source_format == "ui" and src.is_file():
        try:
            ui = json.loads(src.read_text(encoding="utf-8-sig"))
            ui_classes = _ui_classes(ui)
        except Exception:
            ui = None
            ui_classes = []
    info = _object_info(sorted(set(_graph_classes(graph)) | set(ui_classes)))
    if ui is not None:
        try:
            if info:
                conv = uiconvert.convert(ui, info, strict=False)
                if conv.get("status") == "ok" and conv.get("graph"):
                    graph = conv["graph"]
        except Exception:
            pass
    analysis = _analyze_graph(graph, ui, conv, info)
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
    variant_ids = sorted(registry.variants(spec))
    if variant_ids:
        saved = data.get("api_variants_sha256")
        if not isinstance(saved, dict) or not saved:
            return analyze_existing(wf_id)
        for vid in variant_ids:
            try:
                current = store.file_sha256(registry.api_path(spec, vid))
            except Exception:
                return analyze_existing(wf_id)
            if saved.get(vid) != current:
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
