"""toolflow CLI：comfyctl toolflow ..."""

from __future__ import annotations

import json
from pathlib import Path

from agentbridge import plugins
from agentbridge.output import CliError, emit_ok

from . import bridge, editor, importer, runner, store
from .errors import E_BAD_PARAM


def _emit(args, data: dict, human: str = "") -> int:
    if getattr(args, "fields", ""):
        keys = [x.strip() for x in str(args.fields).split(",") if x.strip()]
        if isinstance(data.get("sources"), list):
            data = {"sources": [{k: s.get(k) for k in keys} for s in data["sources"]]}
        elif isinstance(data.get("result"), dict) and not any(k in data for k in keys):
            data = {
                "plugin": data.get("plugin"),
                "name": data.get("name"),
                "result": {k: v for k, v in data["result"].items() if k in keys},
            }
        else:
            data = {k: v for k, v in data.items() if k in keys}
    emit_ok(data, human=human or json.dumps(data, ensure_ascii=False)[:2000],
            as_json=not getattr(args, "human", False))
    return 0


def _params(args) -> dict:
    raw = getattr(args, "json", "") or ""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise CliError(E_BAD_PARAM, f"--json 不是合法 JSON：{exc}")
    if not isinstance(data, dict):
        raise CliError(E_BAD_PARAM, "--json 必须是对象")
    return data


def register(sub, root):
    p = sub.add_parser("toolflow", help="工作流工具台：导入/分析/编辑/运行/联动")
    sp = p.add_subparsers(dest="tf_cmd", required=True)

    a = sp.add_parser("list", help="列出工作流")
    a.set_defaults(handler=_list)

    b = sp.add_parser("show", help="工作流详情")
    b.add_argument("id")
    b.set_defaults(handler=_show)

    c = sp.add_parser("scan", help="扫描本机 ComfyUI 工作流")
    c.set_defaults(handler=_scan)

    d = sp.add_parser("convert", help="只识别/转换，不注册")
    d.add_argument("file")
    d.add_argument("--summary", action="store_true")
    d.set_defaults(handler=_convert)

    e = sp.add_parser("import", help="导入 UI/API 工作流（默认 dry-run）")
    e.add_argument("file")
    e.add_argument("--id", required=True)
    e.add_argument("--name")
    e.add_argument("--apply", action="store_true")
    e.add_argument("--force", action="store_true")
    e.add_argument("--allow-duplicate", action="store_true",
                   help="跳过「与现有库完全一致」检查（显式覆盖）")
    e.add_argument("--summary", action="store_true")
    e.set_defaults(handler=_import)

    f = sp.add_parser("import-text", help="从文本文件导入（默认 dry-run）")
    f.add_argument("file")
    f.add_argument("--id", required=True)
    f.add_argument("--name")
    f.add_argument("--apply", action="store_true")
    f.add_argument("--force", action="store_true")
    f.add_argument("--allow-duplicate", action="store_true",
                   help="跳过「与现有库完全一致」检查（显式覆盖）")
    f.set_defaults(handler=_import_text)

    g = sp.add_parser("analyze", help="分析工作流")
    g.add_argument("id", nargs="?")
    g.add_argument("--file")
    g.add_argument("--refresh", action="store_true")
    g.add_argument("--summary", action="store_true")
    g.add_argument("--fields")
    g.set_defaults(handler=_analyze)

    h = sp.add_parser("resolve", help="资产匹配（--apply 写回）")
    h.add_argument("id")
    h.add_argument("--apply", action="store_true")
    h.add_argument("--filter-missing-lora", action="store_true")
    h.set_defaults(handler=_resolve)

    i = sp.add_parser("fields", help="整体替换字段表")
    i.add_argument("id")
    i.add_argument("--file", required=True)
    i.set_defaults(handler=_fields)

    j = sp.add_parser("defaults", help="替换 defaults")
    j.add_argument("id")
    j.add_argument("--file", required=True)
    j.set_defaults(handler=_defaults)

    k = sp.add_parser("node", help="改节点标量参数")
    k.add_argument("id")
    k.add_argument("--node", required=True)
    k.add_argument("--input", required=True)
    k.add_argument("--value", required=True)
    k.add_argument("--target", default="auto", choices=["auto", "graph", "defaults"])
    k.set_defaults(handler=_node)

    l = sp.add_parser("meta", help="改名称/描述")
    l.add_argument("id")
    l.add_argument("--name")
    l.add_argument("--description")
    l.set_defaults(handler=_meta)

    m = sp.add_parser("rename", help="改名")
    m.add_argument("id")
    m.add_argument("new_id")
    m.add_argument("--scope", default="effective", choices=["effective", "all"])
    m.add_argument("--force-refs", action="store_true")
    m.set_defaults(handler=_rename)

    n = sp.add_parser("copy", help="复制")
    n.add_argument("id")
    n.add_argument("new_id")
    n.add_argument("--name")
    n.add_argument("--force", action="store_true")
    n.set_defaults(handler=_copy)

    o = sp.add_parser("rm", help="删除（需 --yes）")
    o.add_argument("id")
    o.add_argument("--yes", action="store_true")
    o.add_argument("--scope", default="effective", choices=["effective", "all"])
    o.add_argument("--force-refs", action="store_true")
    o.set_defaults(handler=_rm)

    q = sp.add_parser("default", help="设为默认工作流")
    q.add_argument("id")
    q.set_defaults(handler=_default)

    r = sp.add_parser("backups", help="备份列表")
    r.add_argument("id")
    r.set_defaults(handler=_backups)

    s = sp.add_parser("restore", help="还原备份")
    s.add_argument("id")
    s.add_argument("ts")
    s.add_argument("--target-layer", default="auto", choices=["auto", "root", "custom"])
    s.set_defaults(handler=_restore)

    t = sp.add_parser("validate", help="预检")
    t.add_argument("id")
    t.add_argument("--params-file")
    t.set_defaults(handler=_validate)

    u = sp.add_parser("run", help="提交")
    u.add_argument("id")
    u.add_argument("--params-file")
    u.add_argument("--validate", action="store_true")
    u.set_defaults(handler=_run)

    v = sp.add_parser("caps", help="列出插件能力")
    v.add_argument("--kind")
    v.set_defaults(handler=_caps)

    w = sp.add_parser("call", help="调用能力")
    w.add_argument("capability")
    w.add_argument("--plugin")
    w.add_argument("--json", default="{}")
    w.add_argument("--fields")
    w.set_defaults(handler=_call)

    x = sp.add_parser("prompt-get", help="提示词摘要（默认不含正文）")
    x.add_argument("id")
    x.add_argument("--summary", action="store_true")
    x.add_argument("--fields")
    x.set_defaults(handler=_prompt_get)

    y = sp.add_parser("prompt-save", help="把提示词入库到目标插件")
    y.add_argument("id")
    y.add_argument("--sink", required=True)
    y.add_argument("--library")
    y.add_argument("--source-node")
    y.add_argument("--composed", action="store_true")
    y.set_defaults(handler=_prompt_save)

    z = sp.add_parser("style-save", help="把画风入库到目标插件")
    z.add_argument("id")
    z.add_argument("--sink", required=True)
    z.add_argument("--title")
    z.add_argument("--library")
    z.set_defaults(handler=_style_save)

    zz = sp.add_parser("style-list", help="列出画风来源")
    zz.add_argument("--fields")
    zz.set_defaults(handler=_style_list)


def _list(args) -> int:
    return _emit(args, bridge.cap_catalog({}))


def _show(args) -> int:
    return _emit(args, bridge.cap_get({"id": args.id}))


def _scan(args) -> int:
    return _emit(args, importer.scan_local())


def _convert(args) -> int:
    res = importer.preview(path=args.file)
    if args.summary:
        out = {
            "status": res.get("status"),
            "source_format": res.get("source_format"),
            "convert": res.get("convert"),
            "missing_classes": res.get("missing_classes"),
            "unsupported": res.get("unsupported"),
            "warnings": (res.get("analysis") or {}).get("warnings") or res.get("warnings"),
        }
        if res.get("analysis"):
            out["summary"] = store.summary(res["analysis"])
        return _emit(args, out)
    return _emit(args, res)


def _import(args) -> int:
    res = importer.import_workflow(path=args.file, wf_id=args.id, name=args.name,
                                   apply=args.apply, force=args.force,
                                   allow_duplicate=bool(getattr(args, "allow_duplicate", False)))
    if args.summary:
        return _emit(args, {
            "status": res.get("status"), "applied": res.get("applied"),
            "id": res.get("id"), "source_format": res.get("source_format"),
            "convert": res.get("convert"),
            "duplicate_of": res.get("duplicate_of"),
            "message": res.get("message"),
            "summary": res.get("summary"),
            "missing_classes": res.get("missing_classes"),
            "unsupported": res.get("unsupported"),
            "warnings": res.get("warnings"),
        })
    return _emit(args, res)


def _import_text(args) -> int:
    text = Path(args.file).read_text(encoding="utf-8-sig")
    res = importer.import_workflow(text=text, wf_id=args.id, name=args.name,
                                   apply=args.apply, force=args.force,
                                   allow_duplicate=bool(getattr(args, "allow_duplicate", False)))
    return _emit(args, res)


def _analyze(args) -> int:
    if args.file:
        res = importer.preview(path=args.file)
        if args.summary:
            if res.get("analysis"):
                res["analysis"] = store.summary(res["analysis"])
            res.pop("graph", None)
            res.pop("convert_raw", None)
        return _emit(args, res)
    data = importer.get_analysis(args.id, refresh=args.refresh)
    if args.summary:
        return _emit(args, store.summary(data))
    return _emit(args, data)


def _resolve(args) -> int:
    from .api import routes  # noqa: F401  (保持导入路径一致)
    data = importer.get_analysis(args.id, refresh=True)
    if not args.apply:
        return _emit(args, {"analysis": data, "applied": False})
    # 复用 API 的 resolve 逻辑
    from agentbridge import registry, workflow_store
    spec = registry.get(args.id)
    graph = registry.load_graph(spec)
    importer._apply_remaps(graph, data)

    def mutate(g):
        g.clear()
        g.update(graph)
        if args.filter_missing_lora:
            for st in (data.get("lora") or {}).get("stacks") or []:
                if st.get("bypassed") or st.get("format") == "power":
                    continue
                node = g.get(str(st.get("node")) or "")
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

    res = workflow_store.mutate(args.id, "resolve_assets", mutate_graph=mutate)
    return _emit(args, {"applied": True, "backup": res.get("backup")})


def _fields(args) -> int:
    fields = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
    return _emit(args, editor.update_fields(args.id, fields))


def _defaults(args) -> int:
    defaults = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
    return _emit(args, editor.update_defaults(args.id, defaults))


def _node(args) -> int:
    return _emit(args, editor.update_node(args.id, args.node, args.input, args.value, args.target))


def _meta(args) -> int:
    return _emit(args, editor.update_meta(args.id, args.name, args.description))


def _rename(args) -> int:
    return _emit(args, editor.rename(args.id, args.new_id, args.scope, args.force_refs))


def _copy(args) -> int:
    res = editor.copy(args.id, args.new_id, args.name, args.force)
    return _emit(args, {
        "id": res.get("id"), "source": res.get("source"),
        "spec_path": res.get("spec_path"), "api_path": res.get("api_path"),
        "backup": (res.get("backup") or {}).get("ts"),
    })


def _rm(args) -> int:
    if not args.yes:
        raise CliError(E_BAD_PARAM, "删除需要 --yes")
    return _emit(args, editor.delete(args.id, args.scope, args.force_refs))


def _default(args) -> int:
    return _emit(args, editor.set_default(args.id))


def _backups(args) -> int:
    return _emit(args, {"items": editor.backups(args.id)})


def _restore(args) -> int:
    return _emit(args, editor.restore(args.id, args.ts, args.target_layer))


def _read_params(args) -> dict:
    if not getattr(args, "params_file", None):
        return {}
    return json.loads(Path(args.params_file).read_text(encoding="utf-8-sig"))


def _validate(args) -> int:
    return _emit(args, runner.validate(args.id, _read_params(args)))


def _run(args) -> int:
    return _emit(args, runner.submit(args.id, _read_params(args), args.validate))


def _caps(args) -> int:
    return _emit(args, {"capabilities": plugins.capabilities(args.kind)})


def _call(args) -> int:
    return _emit(args, plugins.call_capability(args.capability, _params(args), args.plugin))


def _prompt_get(args) -> int:
    data = bridge.cap_prompt_get({"id": args.id})
    rows = []
    for group in ("positive", "negative"):
        rows.extend((data.get(group) or {}).get("sources") or [])
    rows.extend(data.get("others") or [])
    rows.extend(data.get("bypassed_sources") or [])
    if getattr(args, "summary", False):
        # --summary 白名单：只有计数/长度/哈希；连键名都不含正文相关字样
        return _emit(args, {
            "source_count": len(rows),
            "sources": rows,
            "slot": data.get("prompt_slot"),
            "composed_length": data.get("composed_length"),
            "composed_sha256": data.get("composed_sha256"),
        })
    return _emit(args, {
        "sources": rows,
        "composed_length": data.get("composed_length"),
        "composed_sha256": data.get("composed_sha256"),
        "prompt_slot": data.get("prompt_slot"),
    })


def _prompt_save(args) -> int:
    return _emit(args, bridge.save_prompt(args.id, args.sink, args.library,
                                          args.source_node, args.composed))


def _style_save(args) -> int:
    return _emit(args, bridge.save_style(args.id, args.sink, args.title, args.library))


def _style_list(args) -> int:
    out = []
    for p in bridge.style_sinks():
        try:
            res = plugins.call_capability("style.list", {"limit": 20}, plugin=p["plugin"])
            out.append({"plugin": p["plugin"], "result": res.get("result")})
        except CliError as exc:
            out.append({"plugin": p["plugin"], "error": exc.message})
    return _emit(args, {"providers": out})
