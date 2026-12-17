"""toolflow HTTP API（/api/toolflow/v1/*）。"""

from __future__ import annotations

import json

from agentbridge import plugins, registry, workflow_store
from agentbridge.output import CliError

from . import bridge, editor, importer, runner, store
from .errors import E_BAD_PARAM, E_NOT_FOUND


def _first(q: dict, key: str, default: str = "") -> str:
    raw = q.get(key)
    if isinstance(raw, list):
        return str(raw[0]) if raw else default
    if raw is None:
        return default
    return str(raw)


def _err(exc: CliError):
    body = {
        "ok": False,
        "data": exc.data,
        "error": {"code": exc.code, "message": exc.message, "hint": exc.hint},
    }
    status = 400 if exc.code in (E_BAD_PARAM, "path_denied") else 403 if exc.code == "forbidden" else 404 if exc.code == E_NOT_FOUND else 422
    return status, {"Content-Type": "application/json; charset=utf-8"}, json.dumps(body, ensure_ascii=False).encode("utf-8")


def _api(fn):
    def wrapped(q, body=None):
        try:
            return fn(q or {}, body or {})
        except CliError as exc:
            return _err(exc)
        except Exception as exc:  # noqa: BLE001
            import sys
            print(f"[toolflow] internal error: {type(exc).__name__}: {exc}", file=sys.stderr)
            return _err(CliError("internal_error", "服务器内部错误，详情见开发者日志"))
    wrapped.__name__ = getattr(fn, "__name__", "handler")
    return wrapped


def _require_write(ctx):
    if not ctx.can_write():
        raise CliError("forbidden", "只读会话不能修改工作流")


def _require_local(ctx):
    if not ctx.is_loopback():
        raise CliError("forbidden", "该操作只允许本机")


def routes(ctx):
    def get(path):
        return lambda fn: ("GET", path, _api(fn(ctx)))

    def post(path):
        return lambda fn: ("POST", path, _api(fn(ctx)))

    handlers = []

    @get("/api/toolflow/v1/capabilities")
    def cap(ctx):
        def h(q, b):
            return {"capabilities": plugins.capabilities(_first(q, "kind") or None)}
        return h

    @get("/api/toolflow/v1/workflows")
    def workflows(ctx):
        def h(q, b):
            return bridge.cap_catalog({})
        return h

    @get("/api/toolflow/v1/workflow")
    def workflow(ctx):
        def h(q, b):
            wf = _first(q, "id")
            spec = registry.get(wf)
            data = {
                "id": spec["id"], "name": spec.get("name"),
                "description": spec.get("description", ""),
                "prompt_slot": spec.get("prompt_slot"),
                "source": spec.get("_source", "user"),
                "source_format": spec.get("source_format") or "api",
                "field_keys": [f.get("key") for f in spec.get("fields") or []],
                "fields": spec.get("fields") if ctx.can_write() else registry.public_fields(spec),
                "defaults": (spec.get("defaults") or {}) if ctx.can_write() else {},
                "has_defaults": bool(spec.get("defaults")),
            }
            try:
                data["analysis"] = store.summary(importer.get_analysis(wf))
            except CliError:
                data["analysis"] = None
            return data
        return h

    @get("/api/toolflow/v1/local-workflows")
    def local_workflows(ctx):
        def h(q, b):
            data = importer.scan_local()
            items = []
            for it in data.get("items") or []:
                items.append({
                    "name": it.get("name"), "id": it.get("id"),
                    "folder": it.get("folder"), "mtime": it.get("mtime"),
                    "registered": it.get("registered"),
                    "nodes": it.get("nodes"), "source": it.get("source"),
                })
            return {"items": items, "truncated": data.get("truncated"),
                    "scanned": data.get("scanned")}
        return h

    @post("/api/toolflow/v1/scan")
    def scan(ctx):
        def h(q, b):
            _require_write(ctx)
            _require_local(ctx)
            return importer.scan_local()
        return h

    @post("/api/toolflow/v1/import")
    def import_wf(ctx):
        def h(q, b):
            _require_write(ctx)
            path = str(b.get("path") or "").strip()
            text = b.get("text")
            filename = str(b.get("filename") or "").strip() or None
            if path and not ctx.is_loopback():
                raise CliError("forbidden", "远程不能按路径导入；请粘贴 JSON 文本")
            return importer.import_workflow(
                path=path or None, text=None if path else text,
                filename=filename,
                wf_id=str(b.get("id") or "").strip(),
                name=b.get("name"), apply=bool(b.get("apply")),
                force=bool(b.get("force")),
                allow_duplicate=bool(b.get("allow_duplicate")),
            )
        return h

    @post("/api/toolflow/v1/analyze")
    def analyze(ctx):
        def h(q, b):
            wf = str(b.get("id") or "").strip()
            if wf:
                data = importer.get_analysis(wf, refresh=bool(b.get("refresh")))
                return data if ctx.can_write() else store.summary(data)
            filename = str(b.get("filename") or "").strip() or None
            data = importer.preview(text=str(b.get("text") or ""), filename=filename)
            if not ctx.can_write():
                # viewer 只回摘要：预览结果里的 graph / 原始分析都可能带提示词正文
                if data.get("analysis"):
                    data["analysis"] = store.summary(data["analysis"])
                data.pop("graph", None)
                data.pop("convert_raw", None)
            return data
        return h

    @post("/api/toolflow/v1/resolve")
    def resolve(ctx):
        def h(q, b):
            _require_write(ctx)
            wf = str(b.get("id") or "").strip()
            analysis = importer.get_analysis(wf, refresh=True)
            if not b.get("apply"):
                return {"analysis": analysis, "applied": False}
            spec = registry.get(wf)
            graph = registry.load_graph(spec)
            importer._apply_remaps(graph, analysis)

            def mutate_graph(g):
                g.clear()
                g.update(graph)
                if b.get("filter_missing_lora"):
                    for st in (analysis.get("lora") or {}).get("stacks") or []:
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
                        if isinstance(ins.get("text"), str):
                            ins["text"] = " ".join(
                                f"<lora:{e.get('name')}:{e.get('strength', 1.0)}>"
                                for e in keep if isinstance(e, dict) and e.get("name") and e.get("active", True)
                            )

            res = workflow_store.mutate(wf, "resolve_assets", mutate_graph=mutate_graph)
            return {"analysis": importer.get_analysis(wf, refresh=True), "applied": True,
                    "backup": res.get("backup")}
        return h

    @post("/api/toolflow/v1/fields")
    def fields(ctx):
        def h(q, b):
            _require_write(ctx)
            return editor.update_fields(str(b.get("id") or ""), b.get("fields") or [],
                                        b["prompt_slot"] if "prompt_slot" in b else ...)
        return h

    @post("/api/toolflow/v1/defaults")
    def defaults(ctx):
        def h(q, b):
            _require_write(ctx)
            return editor.update_defaults(str(b.get("id") or ""), b.get("defaults") or {})
        return h

    @post("/api/toolflow/v1/node")
    def node(ctx):
        def h(q, b):
            _require_write(ctx)
            return editor.update_node(str(b.get("id") or ""), str(b.get("node") or ""),
                                      str(b.get("input") or ""), b.get("value"),
                                      str(b.get("target") or "auto"))
        return h

    @post("/api/toolflow/v1/meta")
    def meta(ctx):
        def h(q, b):
            _require_write(ctx)
            return editor.update_meta(str(b.get("id") or ""), b.get("name"), b.get("description"))
        return h

    @post("/api/toolflow/v1/rename")
    def rename(ctx):
        def h(q, b):
            _require_write(ctx)
            return editor.rename(str(b.get("id") or ""), str(b.get("new_id") or ""),
                                 str(b.get("scope") or "effective"), bool(b.get("force_refs")))
        return h

    @post("/api/toolflow/v1/copy")
    def copy(ctx):
        def h(q, b):
            _require_write(ctx)
            return editor.copy(str(b.get("id") or ""), str(b.get("new_id") or ""),
                               b.get("name"), bool(b.get("force")))
        return h

    @post("/api/toolflow/v1/delete")
    def delete(ctx):
        def h(q, b):
            _require_write(ctx)
            if not b.get("confirm"):
                raise CliError(E_BAD_PARAM, "删除需要 confirm=true")
            return editor.delete(str(b.get("id") or ""), str(b.get("scope") or "effective"),
                                 bool(b.get("force_refs")))
        return h

    @post("/api/toolflow/v1/default")
    def default(ctx):
        def h(q, b):
            _require_write(ctx)
            return editor.set_default(str(b.get("id") or ""))
        return h

    @get("/api/toolflow/v1/backups")
    def backups(ctx):
        def h(q, b):
            return {"items": editor.backups(_first(q, "id"))}
        return h

    @post("/api/toolflow/v1/restore")
    def restore(ctx):
        def h(q, b):
            _require_write(ctx)
            return editor.restore(str(b.get("id") or ""), str(b.get("ts") or ""),
                                  str(b.get("target_layer") or "auto"))
        return h

    @post("/api/toolflow/v1/validate")
    def validate(ctx):
        def h(q, b):
            return runner.validate(str(b.get("id") or ""), b.get("params") or {})
        return h

    @post("/api/toolflow/v1/run")
    def run(ctx):
        def h(q, b):
            _require_write(ctx)
            wf = str(b.get("id") or "")
            params = b.get("params") or {}
            spec = registry.get(wf)
            from agentbridge.services import run_api

            run_api.validate_remote_images(spec, params, ctx.current_remote())
            return runner.submit(wf, params, validate_first=bool(b.get("validate")),
                                 remote=ctx.current_remote())
        return h

    @get("/api/toolflow/v1/job")
    def job(ctx):
        def h(q, b):
            return runner.job(_first(q, "id"))
        return h

    @get("/api/toolflow/v1/prompts")
    def prompts(ctx):
        def h(q, b):
            providers = plugins.capability_providers("prompt.list")
            out = []
            for p in providers:
                try:
                    res = plugins.call_capability(
                        "prompt.list",
                        {"q": _first(q, "q"), "limit": _first(q, "limit") or "20"},
                        plugin=p["plugin"],
                    )
                    out.append({"plugin": p["plugin"], "result": res.get("result")})
                except CliError as exc:
                    out.append({"plugin": p["plugin"], "error": exc.message})
            return {"providers": out}
        return h

    @post("/api/toolflow/v1/prompt/save")
    def prompt_save(ctx):
        def h(q, b):
            _require_write(ctx)
            return bridge.save_prompt(str(b.get("id") or ""), b.get("sink_plugin"),
                                      b.get("library_id"), b.get("source_node"),
                                      bool(b.get("composed")))
        return h

    @post("/api/toolflow/v1/style/save")
    def style_save(ctx):
        def h(q, b):
            _require_write(ctx)
            return bridge.save_style(str(b.get("id") or ""), b.get("sink_plugin"),
                                     b.get("title"), b.get("library_id"))
        return h

    @post("/api/toolflow/v1/invoke")
    def invoke(ctx):
        def h(q, b):
            _require_write(ctx)
            name = str(b.get("capability") or "")
            provider = b.get("plugin")
            payload = b.get("payload") or {}
            if not isinstance(payload, dict):
                raise CliError(E_BAD_PARAM, "payload 必须是对象")
            if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > 1024 * 1024:
                raise CliError(E_BAD_PARAM, "payload 超过 1MB")
            providers = plugins.capability_providers(name)
            if provider:
                providers = [row for row in providers if row.get("plugin") == provider]
            rows = [row for row in plugins.capabilities()
                    if row.get("name") == name and (not provider or row.get("plugin") == provider)]
            if not providers or not rows:
                raise CliError("capability_not_found", f"没有可调用的能力：{name}")
            # 只允许只读能力与面板已审查的显式动作，避免借通用桥绕过专用限制。
            allowed_actions = {"workflow.prompt.set"}
            if name not in allowed_actions and rows[0].get("kind") not in ("source", "inventory"):
                raise CliError("forbidden", "该能力不允许通过工具台通用入口调用")
            return plugins.call_capability(name, payload, provider)
        return h

    for factory in (cap, workflows, workflow, local_workflows, scan, import_wf, analyze,
                    resolve, fields, defaults, node, meta, rename, copy, delete, default,
                    backups, restore, validate, run, job, prompts, prompt_save, style_save,
                    invoke):
        handlers.append(factory)
    return handlers
