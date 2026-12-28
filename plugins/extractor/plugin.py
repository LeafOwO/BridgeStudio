"""抽取器终端插件（API v2）。

- CLI：`comfyctl extractor status|library|import|migrate|save`
- Web：`/api/extractor/v1/*`（全部 /api/ 前缀，沿用框架 token/admin 守卫）
- 面板：`/plugin/extractor/`
- 发送：服务端取正文 → render → validate → `run_api.submit`，强制覆盖 prompt_slot
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from agentbridge import registry
from agentbridge.comfy import ComfyClient
from agentbridge.output import CliError, emit_ok
from agentbridge.services import run_api

from .terminal_core import (
    TerminalCoreError,
    TerminalStore,
    atomic_write_json,
    scan_prompt_sources,
    validate_fs_path,
    validate_prompt,
)
from .terminal_core.errors import E_BAD_PARAM, E_BAD_PATH, E_NOT_FOUND, E_READ_ONLY
from .terminal_core.importers import MAX_IMPORT_BYTES

PLUGIN_ID = "extractor"
API_VERSION = 2
STATE_SUB = "extractor"
LOCATION_FILE = "location.json"

_lock = threading.RLock()
_state: dict = {"root": None, "store": None, "source": None}
_comfy_cache: dict = {"at": 0.0, "up": False}
_lora_cache: dict = {"at": 0.0, "items": []}


# ------------------------------------------------------------------ 工具
def _first(q: dict, key: str, default: str = "") -> str:
    raw = q.get(key)
    if isinstance(raw, list):
        return str(raw[0]) if raw else default
    if raw is None:
        return default
    return str(raw)


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).lower() in ("1", "true", "yes", "on")


def _json_error(code: str, message: str, http: int, data: Any = None) -> tuple:
    body = json.dumps(
        {"ok": False, "data": data, "error": {"code": code, "message": message, "hint": ""}},
        ensure_ascii=False,
    ).encode("utf-8")
    return http, {"Content-Type": "application/json; charset=utf-8"}, body


def _api(fn):
    """统一把领域错误翻译成 (status, headers, body)。"""

    def wrapped(q, body=None):
        try:
            return fn(q or {}, body or {})
        except TerminalCoreError as exc:
            return _json_error(exc.code, exc.message, exc.http, exc.data)
        except CliError as exc:
            return _json_error(
                exc.code, exc.message, run_api.http_status(exc.code, 400), exc.data
            )

    wrapped.__name__ = getattr(fn, "__name__", "handler")
    return wrapped


def _pointer_path(ctx) -> Path:
    return ctx.state_dir(STATE_SUB) / LOCATION_FILE


def _read_pointer(ctx) -> Path | None:
    fp = _pointer_path(ctx)
    try:
        data = json.loads(fp.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    raw = str((data or {}).get("data_root") or "").strip()
    if not raw:
        return None
    try:
        return Path(raw).expanduser().resolve()
    except OSError:
        return None


def _resolve_data_root(ctx) -> tuple[Path, str]:
    env = str(os.environ.get("EXTRACTOR_HOME") or "").strip()
    if env:
        return Path(env).expanduser().resolve(), "env"
    pointer = _read_pointer(ctx)
    if pointer is not None:
        return pointer, "pointer"
    return ctx.state_dir(STATE_SUB), "default"


def _get_store(ctx) -> tuple[TerminalStore, Path, str]:
    root, source = _resolve_data_root(ctx)
    with _lock:
        if _state.get("root") != str(root) or _state.get("store") is None:
            _state.update(
                root=str(root),
                store=TerminalStore(root),
                source=source,
            )
        return _state["store"], root, source


def _require_write(ctx) -> None:
    if not ctx.can_write():
        raise TerminalCoreError(E_READ_ONLY, "只读会话不能修改抽取器数据", http=403)


def _require_local_write(ctx) -> None:
    _require_write(ctx)
    if not ctx.is_loopback():
        raise TerminalCoreError(E_READ_ONLY, "路径导入/迁移/数据根只允许本机管理员", http=403)


def _history_log(exc: BaseException) -> None:
    """历史是旁路：写不进去只记一行日志，不影响提交结果。"""
    print(f"[plugin:extractor] 历史写入失败（已忽略）：{exc}", file=sys.stderr)


def _comfy_up() -> bool:
    now = time.time()
    if now - float(_comfy_cache.get("at") or 0) < 5.0:
        return bool(_comfy_cache.get("up"))
    try:
        up = ComfyClient(timeout=1.5).probe(1.5) is not None
    except Exception:  # noqa: BLE001
        up = False
    _comfy_cache.update(at=now, up=bool(up))
    return bool(up)


def _lora_names() -> list[str]:
    now = time.time()
    if now - float(_lora_cache.get("at") or 0) < 60.0:
        return list(_lora_cache.get("items") or [])
    items: list[str] = []
    try:
        from agentbridge.services.lora import scan_loras

        for row in scan_loras()[:500]:
            name = row.get("name") if isinstance(row, dict) else None
            if name:
                items.append(str(name))
    except Exception:  # noqa: BLE001 - ComfyUI 离线时 LoRA 列表留空
        items = []
    _lora_cache.update(at=now, items=items)
    return items


def _aspect_field(spec: dict) -> dict | None:
    for f in spec.get("fields") or []:
        key = str(f.get("key") or "")
        if key in ("aspect_ratio", "aspect"):
            return f
        if "aspect" in key.lower() and f.get("type") == "select":
            return f
    return None


def _aspects_for(spec: dict) -> list[str]:
    f = _aspect_field(spec)
    if not f:
        return []
    opts = f.get("options")
    return [str(o) for o in opts] if isinstance(opts, list) else []


def _aspect_mode(spec: dict) -> tuple[str, list[str]]:
    """画幅三种落点：field(aspect_ratio) / size(width+height) / none。"""
    f = _aspect_field(spec)
    if f:
        return "field", [str(f["key"])]
    keys = {str(x.get("key")) for x in spec.get("fields") or []}
    if "width" in keys and "height" in keys:
        return "size", ["width", "height"]
    return "none", []


def _capabilities(ctx) -> dict:
    store, root, source = _get_store(ctx)
    try:
        writable = bool(store.writable())
    except TerminalCoreError:
        writable = False
    return {
        "mode": "plugin",
        "api_version": 1,
        "plugin_api": API_VERSION,
        "id_scheme_version": 1,
        "version": str(ctx.manifest.get("version") or ""),
        "can_write": bool(ctx.can_write()),
        "data_root_source": source,
        "data_root_writable": writable,
        "comfy_up": _comfy_up(),
        "limits": store.limits(),
        "prompt_slot_rule": "server_overrides",
    }


def _options(ctx) -> dict:
    store, _root, _source = _get_store(ctx)
    settings = store.get_settings()
    loras = _lora_names()
    workflows = []
    aspects: list[str] = []
    for spec in registry.load_all().values():
        slot = spec.get("prompt_slot")
        if not slot:
            continue
        fields = registry.public_fields(spec, lora_options=loras)
        aspect_mode, aspect_fields = _aspect_mode(spec)
        workflows.append(
            {
                "id": spec["id"],
                "name": spec.get("name") or spec["id"],
                "prompt_slot": slot,
                "fields": fields,
                "aspect_mode": aspect_mode,
                "aspect_fields": aspect_fields,
            }
        )
        if not aspects:
            aspects = _aspects_for(spec)
    workflows.sort(key=lambda w: w["id"])
    default = str(settings.get("default_workflow") or "")
    if default not in {w["id"] for w in workflows}:
        default = workflows[0]["id"] if workflows else ""
    return {
        "workflows": workflows,
        "aspects": aspects,
        "default_workflow": default,
        "default_aspect": settings.get("default_aspect") or (aspects[0] if aspects else ""),
        "mode": "plugin",
    }


def _entry_meta(store: TerminalStore, library_id: str, entry_id: str) -> dict:
    return store.get_entry(library_id, entry_id)


# ------------------------------------------------------------------ Web 接口
def _api_capabilities(ctx):
    @_api
    def handler(q, body):
        return _capabilities(ctx)

    return handler


def _api_libraries(ctx):
    @_api
    def handler(q, body):
        store, _root, _source = _get_store(ctx)
        return {"libraries": store.list_libraries()}

    return handler


def _api_entries(ctx):
    @_api
    def handler(q, body):
        store, _root, _source = _get_store(ctx)
        favorite = None
        if "favorite" in q:
            favorite = _truthy(_first(q, "favorite"))
        raw = _first(q, "library") or _first(q, "libraries")
        ids = [part.strip() for part in raw.replace("，", ",").split(",") if part.strip()]
        kwargs = {
            "cursor": _first(q, "cursor") or None,
            "limit": _first(q, "limit") or None,
            "favorite": favorite,
            "query": _first(q, "q") or None,
        }
        if len(ids) > 1:
            return store.list_entries_multi(ids, **kwargs)
        return store.list_entries(ids[0] if ids else None, **kwargs)

    return handler


def _api_entry(ctx):
    @_api
    def handler(q, body):
        store, _root, _source = _get_store(ctx)
        library = _first(q, "library") or None
        entry = _first(q, "id")
        return _entry_meta(store, library, entry) if library else store.get_entry(None, entry)

    return handler


def _api_save(ctx):
    @_api
    def handler(q, body):
        _require_write(ctx)
        store, _root, _source = _get_store(ctx)
        return store.save(body.get("text"), body.get("library_id") or None)

    return handler


def _api_favorite(ctx):
    @_api
    def handler(q, body):
        _require_write(ctx)
        store, _root, _source = _get_store(ctx)
        library = str(body.get("library_id") or "")
        entry = str(body.get("entry_id") or "")
        if not library or not entry:
            raise TerminalCoreError(E_BAD_PARAM, "library_id 和 entry_id 必填")
        return store.set_favorite(library, entry, _truthy(body.get("on")))

    return handler


def _api_history(ctx):
    @_api
    def handler(q, body):
        store, _root, _source = _get_store(ctx)
        return {"items": store.history(_first(q, "limit") or 50)}

    return handler


def _scan_dirs_from_settings(store) -> list[str]:
    """本机扫描目录：默认路径、插件贡献、用户配置，按顺序去重。"""
    from agentbridge import plugins

    dirs = list(plugins.run_hooks('library.scan_dirs', []))
    raw = str(store.get_settings().get('scan_dirs') or '')
    dirs.extend(line.strip() for line in raw.replace(';', '\n').splitlines() if line.strip())
    return list(dict.fromkeys(dirs))


def _api_scan_dirs(ctx):
    @_api
    def handler(q, body):
        _require_write(ctx)
        if not ctx.is_loopback():
            raise CliError("forbidden", "扫描目录只允许本机调用")
        store, _root, _source = _get_store(ctx)
        raw = body.get("dirs")
        if isinstance(raw, list) and raw:
            dirs = [str(x).strip() for x in raw if str(x).strip()]
        elif isinstance(raw, str) and raw.strip():
            dirs = raw
        else:
            dirs = _scan_dirs_from_settings(store)
        return scan_prompt_sources(dirs)

    return handler


def _api_settings(ctx):
    @_api
    def handler(q, body):
        store, _root, _source = _get_store(ctx)
        data = dict(store.get_settings())
        if not ctx.can_write():
            data.pop("scan_dirs", None)
        return data

    return handler


def _api_settings_post(ctx):
    @_api
    def handler(q, body):
        _require_write(ctx)
        store, _root, _source = _get_store(ctx)
        dry_run = _truthy(body.get("dry_run")) if "dry_run" in body else False
        patch = {k: v for k, v in body.items() if k != "dry_run"}
        return store.update_settings(patch, dry_run=dry_run)

    return handler


def _api_import(ctx):
    @_api
    def handler(q, body):
        _require_write(ctx)
        store, _root, _source = _get_store(ctx)
        dry_run = True
        if "apply" in body:
            dry_run = not _truthy(body.get("apply"))
        elif "dry_run" in body:
            dry_run = _truthy(body.get("dry_run"))

        path = str(body.get("path") or "").strip()
        raw = body.get("text")
        if path:
            _require_local_write(ctx)
            from agentbridge import pathsafe
            fp = pathsafe.safe_local_file(path, max_bytes=store.limits()["max_import_bytes"], allow_state=True)
            if fp is None:
                raise TerminalCoreError(E_BAD_PATH, f"文件不存在或不允许读取：{path[:200]}")
            try:
                raw = fp.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as exc:
                raise TerminalCoreError("BAD_IMPORT", f"导入文件读取失败：{exc}") from exc
            filename = fp.name
        else:
            filename = str(body.get("filename") or "")
        payload = body.get("payload")
        if payload is None and raw is None:
            raise TerminalCoreError(E_BAD_PARAM, "缺少 text / payload / path")
        return store.import_payload(
            kind=body.get("kind") or None,
            raw=raw if payload is None else None,
            payload=payload,
            filename=filename,
            source=str(body.get("source") or filename),
            name=str(body.get("name") or ""),
            library_id=body.get("library_id") or None,
            slots=body.get("slots"),
            dry_run=dry_run,
        )

    return handler


def _api_migrate(ctx):
    @_api
    def handler(q, body):
        _require_local_write(ctx)
        store, _root, _source = _get_store(ctx)
        path = str(body.get("path") or body.get("source") or "").strip()
        if not path:
            raise TerminalCoreError(E_BAD_PARAM, "缺少 path")
        validate_fs_path(path)
        dry_run = True
        if "apply" in body:
            dry_run = not _truthy(body.get("apply"))
        elif "dry_run" in body:
            dry_run = _truthy(body.get("dry_run"))
        return store.migrate_manual(path, dry_run=dry_run)

    return handler


def _api_options(ctx):
    @_api
    def handler(q, body):
        return _options(ctx)

    return handler


def _api_send(ctx):
    @_api
    def handler(q, body):
        _require_write(ctx)
        store, _root, _source = _get_store(ctx)
        library = str(body.get("library_id") or "")
        entry = str(body.get("entry_id") or "")
        workflow = str(body.get("workflow") or "")
        params = body.get("params") or {}
        render = body.get("render") or {}
        if not library or not entry or not workflow:
            raise TerminalCoreError(E_BAD_PARAM, "library_id / entry_id / workflow 必填")
        if not isinstance(params, dict):
            raise TerminalCoreError(E_BAD_PARAM, "params 必须是对象")
        if not isinstance(render, dict):
            raise TerminalCoreError(E_BAD_PARAM, "render 必须是对象")

        prepared = store.render(library, entry, render)
        text = prepared["text"]
        spec = registry.get(workflow)
        slot = spec.get("prompt_slot")
        if not slot:
            raise CliError("bad_param", f"工作流 {workflow} 没有 prompt_slot")
        aspect_field = _aspect_field(spec)
        aspect_key = aspect_field["key"] if aspect_field else ""
        aspects = _aspects_for(spec)
        aspect = params.get(aspect_key) if aspect_key else None
        if aspect_key and aspect is None:
            default = str(store.get_settings().get("default_aspect") or "")
            if default and (not aspects or default in aspects):
                aspect = default
                params = {**params, aspect_key: default}
        validate_prompt(text, aspect if aspect is not None else None, aspects or None)

        clean = dict(params)
        # 服务端强制覆盖：客户端提供的同名字段一律作废
        clean[slot] = text
        try:
            result = run_api.submit(workflow, clean, remote=ctx.current_remote())
        except Exception as exc:  # noqa: BLE001
            # 历史写失败不得掩盖原始提交错误
            store.try_record_submission(
                _history_log,
                library_id=library,
                entry_id=entry,
                workflow=workflow,
                aspect=str(aspect or ""),
                prompt_id="",
                status="error",
                error_code=str(getattr(exc, "code", "ERROR")),
            )
            raise
        # 已入队：历史是旁路，写不进去也只记日志
        store.try_record_submission(
            _history_log,
            library_id=library,
            entry_id=entry,
            workflow=workflow,
            aspect=str(aspect or ""),
            prompt_id=str(result.get("prompt_id") or ""),
            status=str(result.get("status") or "queued"),
            error_code="",
        )
        return {
            "prompt_id": result.get("prompt_id"),
            "workflow": workflow,
            "status": result.get("status") or "queued",
            "aspect": aspect,
            "library_id": library,
            "entry_id": entry,
        }

    return handler


def _api_status(ctx):
    @_api
    def handler(q, body):
        pid = _first(q, "prompt_id") or _first(q, "id")
        if not pid:
            raise TerminalCoreError(E_BAD_PARAM, "缺少 prompt_id")
        c = ComfyClient(timeout=5)
        hist = c.history(pid)
        if hist:
            state, detail = c.history_status(hist)
            if state == "done":
                outputs = c.extract_outputs(hist)
                images = [
                    {
                        "filename": o.get("filename"),
                        "subfolder": o.get("subfolder"),
                        "kind": o.get("kind"),
                    }
                    for o in outputs
                    if o.get("kind") in ("image", "video", "audio", "3d")
                ]
                return {"prompt_id": pid, "status": "done", "images": images}
            if state == "cancelled":
                return {"prompt_id": pid, "status": "cancelled", "detail": detail}
            if not ctx.can_write():
                return {"prompt_id": pid, "status": "error", "failure": {}}
            failure = c.failure_verdict(pid, hist)
            return {"prompt_id": pid, "status": "error", "failure": failure}
        qd = c.queue()
        running = [str(i[1]) for i in (qd.get("queue_running") or []) if len(i) > 1]
        pending = [str(i[1]) for i in (qd.get("queue_pending") or []) if len(i) > 1]
        if pid in running:
            return {"prompt_id": pid, "status": "running"}
        if pid in pending:
            return {"prompt_id": pid, "status": "queued", "queue_pos": pending.index(pid) + 1}
        return {"prompt_id": pid, "status": "unknown"}

    return handler


def _api_data_root(ctx):
    @_api
    def get_handler(q, body):
        store, root, source = _get_store(ctx)
        data = {
            "source": source,
            "writable": bool(store.writable()),
            "env_locked": bool(str(os.environ.get("EXTRACTOR_HOME") or "").strip()),
        }
        # 绝对路径只给可写会话；只读账号只要状态
        if ctx.can_write():
            data["data_root"] = str(root)
        return data

    return get_handler


def _api_data_root_post(ctx):
    @_api
    def handler(q, body):
        # 数据根是绝对路径写操作：与 import/migrate 同口径，远程 admin 一律拒绝
        # （否则远程会话能把整个数据根指到任意目录）。
        _require_local_write(ctx)
        if str(os.environ.get("EXTRACTOR_HOME") or "").strip():
            raise TerminalCoreError(E_READ_ONLY, "EXTRACTOR_HOME 已锁定数据根", http=403)
        raw = str(body.get("path") or "").strip()
        if not raw:
            raise TerminalCoreError(E_BAD_PARAM, "path 不合法")
        target = validate_fs_path(raw)
        if not target.is_absolute():
            raise TerminalCoreError(E_BAD_PATH, "path 必须是绝对路径")
        from agentbridge import pathsafe
        if pathsafe.is_sensitive_path(target):
            raise TerminalCoreError(E_BAD_PATH, "path 指向敏感目录或凭据文件")
        probe_path = target
        while True:
            try:
                if probe_path.exists():
                    info = probe_path.lstat()
                    if pathsafe.is_reparse_info(info):
                        raise TerminalCoreError(E_BAD_PATH, "path 含符号链接或重解析点")
                    break
            except OSError:
                raise TerminalCoreError(E_BAD_PATH, "path 不可访问") from None
            if probe_path.parent == probe_path:
                break
            probe_path = probe_path.parent
        target = target.resolve()
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise TerminalCoreError("WRITE_FAILED", f"无法创建数据根：{exc}", http=500)
        probe = target / ".write-probe"
        try:
            probe.write_text("x", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            raise TerminalCoreError(E_READ_ONLY, f"数据根不可写：{exc}", http=403)
        # 外层只保存路径指针；数据根内 settings.json 不保存自身路径
        atomic_write_json(
            _pointer_path(ctx),
            {"schema_version": 1, "data_root": str(target)},
        )
        with _lock:
            _state.update(root=None, store=None, source=None)
        store, root, source = _get_store(ctx)
        return {"data_root": str(root), "source": source, "writable": bool(store.writable())}

    return handler


# ------------------------------------------------------------------ CLI
def _emit(args, data: dict, human: str) -> int:
    emit_ok(data, human=human, as_json=not getattr(args, "human", False))
    return 0


def _register_cli(ctx):
    def register(sub, root):
        p = sub.add_parser("extractor", help="抽取器终端：库 / 导入 / 迁移 / 状态")
        sp = p.add_subparsers(dest="extractor_cmd", required=True)

        st = sp.add_parser("status", help="数据根 / ComfyUI / 限制")
        st.set_defaults(handler=lambda a: _cli_status(ctx, a))

        lib = sp.add_parser("library", help="库管理")
        lsub = lib.add_subparsers(dest="library_cmd", required=True)
        ll = lsub.add_parser("list", help="列出库")
        ll.set_defaults(handler=lambda a: _cli_lib_list(ctx, a))
        la = lsub.add_parser("add", help="新建导入库")
        la.add_argument("name")
        la.set_defaults(handler=lambda a: _cli_lib_add(ctx, a))

        imp = sp.add_parser("import", help="导入 JSON / JSONL / HTML / 文本")
        imp.add_argument("path")
        imp.add_argument("--kind", choices=["json", "jsonl", "html", "text"])
        imp.add_argument("--name", default="")
        imp.add_argument("--library", default="")
        imp.add_argument("--slots", default="", help="随库导入 slots.json")
        imp.add_argument("--apply", action="store_true", help="真正写入（默认 dry-run）")
        imp.set_defaults(handler=lambda a: _cli_import(ctx, a))

        mig = sp.add_parser("migrate", help="旧手动卷迁移（默认 dry-run）")
        mig.add_argument("source")
        mig.add_argument("--apply", action="store_true")
        mig.set_defaults(handler=lambda a: _cli_migrate(ctx, a))

        sv = sp.add_parser("save", help="追加一条（默认手动库）")
        sv.add_argument("text")
        sv.add_argument("--library", default="")
        sv.set_defaults(handler=lambda a: _cli_save(ctx, a))

    ctx.register_command(register)


def _cli_status(ctx, args) -> int:
    data = _capabilities(ctx)
    return _emit(
        args,
        data,
        f"mode={data['mode']} root_source={data['data_root_source']} "
        f"writable={data['data_root_writable']} comfy_up={data['comfy_up']}",
    )


def _cli_lib_list(ctx, args) -> int:
    store, _root, _source = _get_store(ctx)
    rows = store.list_libraries()
    return _emit(args, {"libraries": rows}, "\n".join(f"{r['id']}  {r['count']:>5}  {r['name']}" for r in rows))


def _cli_lib_add(ctx, args) -> int:
    store, _root, _source = _get_store(ctx)
    return _emit(args, store.create_library(args.name), f"已创建 {args.name}")


def _cli_import(ctx, args) -> int:
    store, _root, _source = _get_store(ctx)
    fp = Path(args.path)
    if not fp.is_file():
        raise CliError(E_NOT_FOUND, f"文件不存在：{fp}")
    try:
        raw = fp.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError(E_BAD_PARAM, f"导入文件读取失败：{exc}")
    slots = None
    if args.slots:
        try:
            slots = json.loads(Path(args.slots).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise CliError(E_BAD_PARAM, f"slots 文件读取失败：{exc}")
    result = store.import_payload(
        kind=args.kind,
        raw=raw,
        filename=fp.name,
        name=args.name,
        library_id=args.library or None,
        slots=slots,
        dry_run=not args.apply,
    )
    return _emit(args, result, json.dumps(result, ensure_ascii=False))


def _cli_migrate(ctx, args) -> int:
    store, _root, _source = _get_store(ctx)
    result = store.migrate_manual(args.source, dry_run=not args.apply)
    return _emit(args, result, json.dumps(result, ensure_ascii=False))


def _cli_save(ctx, args) -> int:
    store, _root, _source = _get_store(ctx)
    result = store.save(args.text, args.library or None)
    return _emit(args, result, f"added={result['added']} id={result['id']}")


# ------------------------------------------------------------------ setup
def _register_capabilities(ctx) -> None:
    """能力总线：prompt.save / libraries / list / get / import_text|path。"""

    def wrap(fn):
        def h(payload=None):
            try:
                return fn(payload or {})
            except TerminalCoreError as exc:
                raise CliError(exc.code, exc.message)
        return h

    def save(payload):
        store, _root, _source = _get_store(ctx)
        return store.save(str(payload.get("text") or ""), payload.get("library_id") or None)

    def libraries(payload):
        store, _root, _source = _get_store(ctx)
        return {"libraries": store.list_libraries()}

    def entries(payload):
        store, _root, _source = _get_store(ctx)
        return store.list_entries(
            payload.get("library") or None,
            cursor=payload.get("cursor") or None,
            limit=payload.get("limit") or None,
            query=payload.get("q") or None,
        )

    def get(payload):
        store, _root, _source = _get_store(ctx)
        entry = store.get_entry(payload.get("library_id") or None, str(payload.get("entry_id") or ""))
        body = str(entry.get("text") or "")
        out = {
            "id": entry.get("id"),
            "library_id": entry.get("library_id"),
            "length": len(body),
            "sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
        }
        if payload.get("include_text") and ctx.can_write():
            out["text"] = body
        return out

    def import_text(payload):
        store, _root, _source = _get_store(ctx)
        return store.import_payload(
            kind=payload.get("kind") or None,
            raw=str(payload.get("text") or ""),
            filename=str(payload.get("filename") or "toolflow.txt"),
            source=str(payload.get("source") or "toolflow"),
            name=str(payload.get("name") or ""),
            library_id=payload.get("library_id") or None,
            slots=payload.get("slots"),
            dry_run=bool(payload.get("dry_run", True)),
        )

    def import_path(payload):
        if not ctx.is_loopback():
            raise CliError("forbidden", "路径导入只允许本机")
        store, _root, _source = _get_store(ctx)
        from agentbridge import pathsafe
        fp = pathsafe.safe_local_file(payload.get("path"), max_bytes=MAX_IMPORT_BYTES, allow_state=True)
        if fp is None:
            raise CliError("not_found", "文件不存在或不允许读取")
        try:
            raw = fp.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise CliError("bad_param", f"读取文件失败：{exc}") from None
        return store.import_payload(
            kind=payload.get("kind") or None,
            raw=raw,
            filename=fp.name,
            source=str(payload.get("source") or fp.name),
            name=str(payload.get("name") or ""),
            library_id=payload.get("library_id") or None,
            slots=payload.get("slots"),
            dry_run=bool(payload.get("dry_run", True)),
        )

    add = ctx.register_capability
    add("prompt.save", wrap(save), title="保存提示词", kind="sink", admin_only=True,
        description="落点由抽取器自己的库设置决定")
    add("prompt.libraries", wrap(libraries), title="抽取器库列表", kind="source")
    add("prompt.list", wrap(entries), title="抽取器条目", kind="source")
    add("prompt.get", wrap(get), title="条目摘要", kind="source",
        description="默认只给 length/sha256；include_text 仅 admin")
    add("prompt.import_text", wrap(import_text), title="导入提示词文本", kind="action",
        admin_only=True)
    add("prompt.import_path", wrap(import_path), title="导入提示词文件", kind="action",
        scope="local", admin_only=True, path_keys=("path",))


def setup(ctx) -> None:
    ctx.register_panel(
        {
            "id": "extractor",
            "title": "提示词工作台",
            "icon": "✂",
            "url": "/plugin/extractor/",
            "order": 20,
        }
    )
    ctx.register_static("/plugin/extractor", "static")

    routes = [
        ("GET", "/api/extractor/v1/capabilities", _api_capabilities(ctx)),
        ("GET", "/api/extractor/v1/libraries", _api_libraries(ctx)),
        ("GET", "/api/extractor/v1/entries", _api_entries(ctx)),
        ("GET", "/api/extractor/v1/entry", _api_entry(ctx)),
        ("POST", "/api/extractor/v1/save", _api_save(ctx)),
        ("POST", "/api/extractor/v1/favorite", _api_favorite(ctx)),
        ("GET", "/api/extractor/v1/history", _api_history(ctx)),
        ("GET", "/api/extractor/v1/settings", _api_settings(ctx)),
        ("POST", "/api/extractor/v1/scan-dirs", _api_scan_dirs(ctx)),
        ("POST", "/api/extractor/v1/settings", _api_settings_post(ctx)),
        ("POST", "/api/extractor/v1/import", _api_import(ctx)),
        ("POST", "/api/extractor/v1/migrate", _api_migrate(ctx)),
        ("GET", "/api/extractor/v1/options", _api_options(ctx)),
        ("POST", "/api/extractor/v1/send", _api_send(ctx)),
        ("GET", "/api/extractor/v1/status", _api_status(ctx)),
        ("GET", "/api/extractor/v1/data_root", _api_data_root(ctx)),
        ("POST", "/api/extractor/v1/data_root", _api_data_root_post(ctx)),
    ]
    for method, path, handler in routes:
        ctx.register_route(method, path, handler)

    from . import mix
    mix.register(ctx)
    _register_cli(ctx)
    if hasattr(ctx, "register_capability"):
        _register_capabilities(ctx)
