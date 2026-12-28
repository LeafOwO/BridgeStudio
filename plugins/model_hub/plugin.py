"""模型库插件（K-05 / K-22）— 本机管理员面板与受控下载入口。"""

from __future__ import annotations

import re

from agentbridge import downloads, instances, models_ops
from agentbridge.output import CliError

PLUGIN_ID = "model_hub"
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}\Z")
_SHA_RE = re.compile(r"^[a-f0-9]{64}\Z")
_CIVITAI_FIELDS = {"provider", "filename", "category", "target_rel", "confirm", "expected_sha256",
                   "size_limit", "overwrite", "version_id", "file_id", "download_url", "token"}
_HF_FIELDS = {"provider", "filename", "category", "target_rel", "confirm", "expected_sha256",
              "size_limit", "overwrite", "repo", "path", "revision", "mirror"}
_DIRECT_FIELDS = {"provider", "filename", "category", "target_rel", "confirm", "expected_sha256",
                  "size_limit", "overwrite", "url"}


def _bad(message: str, hint: str = "") -> CliError:
    return CliError("bad_param", message, hint=hint)


def _first(query, key, default=""):
    if not isinstance(query, dict):
        return default
    value = query.get(key)
    if isinstance(value, (list, tuple)):
        value = value[0] if value else default
    return default if value is None else value


def _parse_bool(value, *, name: str = "参数") -> bool:
    if type(value) is bool:
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    raise _bad(f"{name} 必须是布尔值（0/1 或 true/false）。")


def _int_param(value, default: int, low: int, high: int, *, name: str = "参数") -> int:
    if value is None or value == "":
        return default
    if type(value) is int and low <= value <= high:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}", value.strip()):
        number = int(value.strip())
        if low <= number <= high:
            return number
    raise _bad(f"{name} 必须是 {low}..{high} 的整数。")


def setup(ctx):
    def authorize():
        if ctx.current_role() != "admin" or not ctx.is_loopback():
            raise CliError("forbidden", "模型库仅允许本机管理员访问。")

    def setting(name: str, default):
        try:
            return ctx.settings.get(name, default)
        except Exception:
            return default

    def emit(payload: dict) -> None:
        try:
            emitter = getattr(ctx, "emit", None)
            if callable(emitter):
                emitter("model_hub:changed", payload)
        except Exception:
            pass

    def clean_items(raw_items) -> list[dict]:
        if not isinstance(raw_items, list) or not 1 <= len(raw_items) <= 1000:
            raise _bad("items 必须是 1..1000 项的列表。")
        out = []
        for raw in raw_items:
            if not isinstance(raw, dict):
                raise _bad("items 项必须是对象。")
            item: dict = {}
            for key, limit in (("id", 64), ("root_id", 64), ("rel", 1024)):
                if key in raw and raw[key] is not None:
                    value = raw[key]
                    if not isinstance(value, str) or not 1 <= len(value) <= limit:
                        raise _bad(f"items 中的 {key} 不合法。")
                    if key == "id" and not _ID_RE.match(value):
                        raise _bad("items 中的 id 不合法。")
                    item[key] = value
            if "id" not in item and not ("root_id" in item and "rel" in item):
                raise _bad("每一项需要 id 或 root_id + rel。")
            out.append(item)
        return out

    # ---- 本地模型库 ----

    def models_get(query):
        authorize()
        category = _first(query, "category") or None
        text = _first(query, "q", "")
        if not isinstance(text, str):
            raise _bad("q 必须是文本。")
        shared_raw = _first(query, "shared", None)
        shared = bool(setting("auto_union_roots", True)) if shared_raw in (None, "") else _parse_bool(shared_raw, name="shared")
        refresh_raw = _first(query, "refresh", None)
        refresh = False if refresh_raw in (None, "") else _parse_bool(refresh_raw, name="refresh")
        return models_ops.scan_models(category=category, query=text, shared=shared, refresh=refresh)

    def roots_get(query):
        authorize()
        settings = {}
        getter = getattr(getattr(ctx, "settings", None), "get_all", None)
        if callable(getter):
            try:
                settings = dict(getter())
            except Exception:
                settings = {}
        return {
            "roots": models_ops.model_roots(include_shared=True),
            "shared": models_ops.shared_model_dirs_report(),
            "settings": settings,
            "models_root": str(models_ops.models_dir()) if _has_comfy_dir() else "",
        }

    def _has_comfy_dir() -> bool:
        try:
            models_ops.models_dir()
            return True
        except CliError:
            return False

    def hash_post(query, body):
        authorize()
        if body is None:
            body = {}
        if not isinstance(body, dict) or set(body) - {"ids"}:
            raise _bad("哈希计算只接受 ids 字段。")
        ids = body.get("ids")
        if ids is not None:
            if not isinstance(ids, list) or len(ids) > 5000:
                raise _bad("ids 必须是不超过 5000 项的列表。")
            clean = []
            for value in ids:
                if not isinstance(value, str) or not _ID_RE.match(value):
                    raise _bad("ids 项必须是有效的模型 ID。")
                clean.append(value)
            ids = clean
        subtitle = "全部模型" if ids is None else f"已选 {len(ids)} 个模型"

        def work(handle):
            result = models_ops.hash_models(ids, handle=handle)
            emit({"reason": "hash", "count": len(result)})
            return {"hashes": result, "count": len(result)}

        return ctx.run_task("模型库：计算 SHA-256", work, subtitle=subtitle,
                            meta={"kind": "hash", "count": None if ids is None else len(ids)})

    def duplicates_post(query, body):
        authorize()
        if body is None:
            body = {}
        if not isinstance(body, dict) or body:
            raise _bad("查重不接受请求字段。")

        def work(handle):
            return models_ops.find_duplicates(handle=handle)

        return ctx.run_task("模型库：查找重复模型", work, subtitle="按 SHA-256 分组",
                            meta={"kind": "duplicates"})

    def organize_post(query, body):
        authorize()
        if not isinstance(body, dict):
            raise _bad("请求体必须是 JSON 对象。")
        if set(body) - {"items", "target_subdir", "confirm"}:
            raise _bad("整理请求包含未知字段。")
        if body.get("confirm") is not True:
            raise _bad("移动模型需要 confirm: true。")
        items = clean_items(body.get("items"))
        target_subdir = body.get("target_subdir")
        if not isinstance(target_subdir, str):
            raise _bad("target_subdir 必须是相对路径字符串。")
        result = models_ops.organize_move(items, target_subdir, confirm=True, facade=ctx.facade)
        if result.get("moved"):
            emit({"reason": "organize", "moved": len(result.get("moved") or []),
                  "failed": len(result.get("failed") or [])})
        return result

    def trash_post(query, body):
        authorize()
        if not isinstance(body, dict):
            raise _bad("请求体必须是 JSON 对象。")
        if set(body) - {"items", "confirm"}:
            raise _bad("回收站请求包含未知字段。")
        if body.get("confirm") is not True:
            raise _bad("移入回收站需要 confirm: true。")
        items = clean_items(body.get("items"))
        result = models_ops.trash_models(items, confirm=True, facade=ctx.facade)
        if result.get("trashed"):
            emit({"reason": "trash", "trashed": len(result.get("trashed") or []),
                  "failed": len(result.get("failed") or [])})
        return result

    def roots_post(query, body):
        authorize()
        if not isinstance(body, dict):
            raise _bad("请求体必须是 JSON 对象。")
        if set(body) - {"dirs", "scope", "confirm"}:
            raise _bad("共享目录请求包含未知字段。")
        if body.get("confirm") is not True:
            raise _bad("修改共享模型目录需要 confirm: true。")
        dirs = body.get("dirs")
        if not isinstance(dirs, list) or len(dirs) > 32:
            raise _bad("dirs 必须是不超过 32 项的列表。")
        clean_dirs = []
        for value in dirs:
            if not isinstance(value, str) or len(value) > 1024 or any(ord(c) < 32 for c in value):
                raise _bad("dirs 项必须是不超过 1024 字的纯文本路径。")
            clean_dirs.append(value.strip())
        scope = str(body.get("scope") or "global")
        if scope not in ("global", "instance"):
            raise _bad("scope 只能是 global 或 instance。")
        result = instances.set_shared_model_dirs(clean_dirs, scope=scope)
        emit({"reason": "roots", "scope": scope, "count": len(result.get("dirs") or [])})
        return result

    # ---- 市场：Civitai / HuggingFace ----

    def match_result(sha_value=None, model_id=None, token=None):
        if sha_value:
            if not isinstance(sha_value, str) or not _SHA_RE.match(sha_value.strip().lower()):
                raise _bad("sha256 必须是 64 位十六进制。")
            digest = sha_value.strip().lower()
        elif model_id:
            if not isinstance(model_id, str) or not _ID_RE.match(model_id):
                raise _bad("id 必须是有效的本地模型 ID。")
            hashes = models_ops.hash_models([model_id])
            if not hashes:
                raise CliError("not_found", "找不到对应的本地模型。")
            digest = next(iter(hashes.values()))
        else:
            raise _bad("需要 sha256 或本地模型 id。")
        result = dict(models_ops.civitai_match_by_hash(ctx.facade, digest, token=token))
        result["sha256"] = digest
        return result

    def civitai_get(query):
        authorize()
        text = _first(query, "q", "") or _first(query, "query", "")
        if not isinstance(text, str):
            raise _bad("q 必须是文本。")
        limit = _int_param(_first(query, "limit", None), 20, 1, 100, name="limit")
        cursor = _first(query, "cursor", None) or None
        raw_types = query.get("types") if isinstance(query, dict) else None
        if isinstance(raw_types, (list, tuple)):
            types_raw = ",".join(str(part) for part in raw_types if str(part).strip()) or None
        else:
            types_raw = _first(query, "types", None) or None
        types = None
        if types_raw is not None:
            if not isinstance(types_raw, str):
                raise _bad("types 必须是逗号分隔的字符串。")
            types = [part.strip() for part in types_raw.split(",") if part.strip()]
        sort = _first(query, "sort", None) or "Most Downloaded"
        period = _first(query, "period", None) or "AllTime"
        return models_ops.civitai_search(ctx.facade, text, limit=limit, cursor=cursor,
                                         types=types, sort=sort, period=period)

    def civitai_match_get(query):
        authorize()
        sha_value = _first(query, "sha256", None) or None
        model_id = _first(query, "id", None) or None
        token = _first(query, "token", None) or None
        return match_result(sha_value, model_id, token)

    def civitai_match_post(query, body):
        authorize()
        if not isinstance(body, dict) or set(body) - {"sha256", "id", "token"}:
            raise _bad("匹配请求只接受 sha256 / id / token。")
        token = body.get("token")
        if token is not None and not isinstance(token, str):
            raise _bad("token 必须是字符串。")
        return match_result(body.get("sha256"), body.get("id"), token or None)

    def _mirror_default() -> bool:
        return bool(setting("hf_mirror", True))

    def hf_get(query):
        authorize()
        text = _first(query, "q", "")
        if not isinstance(text, str):
            raise _bad("q 必须是文本。")
        limit = _int_param(_first(query, "limit", None), 20, 1, 100, name="limit")
        mirror_raw = _first(query, "mirror", None)
        mirror = _mirror_default() if mirror_raw in (None, "") else _parse_bool(mirror_raw, name="mirror")
        return models_ops.hf_search(ctx.facade, text, limit=limit, mirror=mirror)

    def hf_files_get(query):
        authorize()
        repo = _first(query, "repo", "")
        if not isinstance(repo, str) or not repo:
            raise _bad("缺少 repo 参数。")
        revision = _first(query, "revision", None) or "main"
        if not isinstance(revision, str):
            raise _bad("revision 必须是字符串。")
        mirror_raw = _first(query, "mirror", None)
        mirror = _mirror_default() if mirror_raw in (None, "") else _parse_bool(mirror_raw, name="mirror")
        return models_ops.hf_files(ctx.facade, repo, revision=revision, mirror=mirror)

    # ---- 下载 ----

    def do_download(body):
        if not isinstance(body, dict):
            raise _bad("请求体必须是 JSON 对象。")
        if body.get("confirm") is not True:
            raise _bad("入队下载需要 confirm: true。")
        provider = str(body.get("provider") or "").strip().lower()
        if provider not in ("civitai", "hf", "direct"):
            raise _bad("provider 必须是 civitai / hf / direct。")
        allowed = {"civitai": _CIVITAI_FIELDS, "hf": _HF_FIELDS, "direct": _DIRECT_FIELDS}[provider]
        unknown = set(body) - allowed
        if unknown:
            raise _bad("下载请求包含未知字段：" + ", ".join(sorted(unknown)[:5]))
        filename = body.get("filename")
        if provider == "civitai":
            version_id = body.get("version_id")
            download_url = body.get("download_url")
            if version_id is None and not download_url:
                raise _bad("Civitai 下载需要 version_id。")
            request = models_ops.build_download_request(
                provider, version_id=version_id, file_id=body.get("file_id"),
                download_url=download_url, filename=filename, token=body.get("token"))
        elif provider == "hf":
            if not body.get("repo") or not body.get("path"):
                raise _bad("HuggingFace 下载需要 repo 与 path。")
            mirror_raw = body.get("mirror")
            mirror = _mirror_default() if mirror_raw is None else _parse_bool(mirror_raw, name="mirror")
            provided = filename if isinstance(filename, str) and filename.strip() else None
            request = models_ops.build_download_request(
                provider, repo=body.get("repo"), path=body.get("path"),
                revision=body.get("revision") or "main", mirror=mirror, filename=provided)
        else:
            if not body.get("url"):
                raise _bad("直链下载需要 url。")
            request = models_ops.build_download_request(provider, url=body.get("url"), filename=filename)
        overwrite = body.get("overwrite", False)
        if type(overwrite) is not bool:
            raise _bad("overwrite 必须是布尔值。")
        target_dir = None
        if body.get("target_rel") is not None:
            normalized = models_ops.validate_target_subdir(body.get("target_rel"))
            target_dir = models_ops.models_dir().joinpath(*normalized.split("/"))
        job = models_ops.enqueue_download(
            ctx, provider=provider, url=request["url"], filename=request["filename"],
            category=body.get("category"), target_dir=target_dir, confirm=True,
            headers=request.get("headers"), expected_sha256=body.get("expected_sha256"),
            overwrite=overwrite, size_limit=body.get("size_limit"))
        category_id = models_ops.canonical_category(body.get("category"))
        if category_id is None and isinstance(body.get("target_rel"), str):
            category_id = models_ops.canonical_category(body["target_rel"].split("/")[0])
        emit({"reason": "download_enqueued", "category": category_id,
              "job_id": job.get("id") if isinstance(job, dict) else None})
        return job

    def download_post(query, body):
        authorize()
        return do_download(body)

    def downloads_get(query):
        authorize()
        include_raw = _first(query, "include_done", None)
        include = True if include_raw in (None, "") else _parse_bool(include_raw, name="include_done")
        limit = _int_param(_first(query, "limit", None), 100, 1, 200, name="limit")
        rows = downloads.list_downloads(include_finished=include, limit=limit)
        return {"downloads": rows, "total": len(rows)}

    def download_action_post(query, body):
        authorize()
        if not isinstance(body, dict):
            raise _bad("请求体必须是 JSON 对象。")
        action = body.get("action")
        if action not in ("pause", "resume", "cancel", "retry", "remove", "clear"):
            raise _bad("action 只能是 pause/resume/cancel/retry/remove/clear。")
        if action == "clear":
            if set(body) != {"action", "confirm"} or body.get("confirm") is not True:
                raise _bad("清空已完成任务需要 confirm: true。")
            result = downloads.clear_finished()
        else:
            if set(body) != {"action", "id"}:
                raise _bad("下载操作需要 action 与 id。")
            job_id = body.get("id")
            if not isinstance(job_id, str) or not 1 <= len(job_id) <= 64:
                raise _bad("下载任务 id 不合法。")
            result = getattr(downloads, action)(job_id)
        emit({"reason": "downloads_action", "action": action})
        return result

    def _mark(fn):
        fn.local_browser_only = True
        return fn

    routes = [
        ("GET", "/api/model_hub/models", models_get),
        ("POST", "/api/model_hub/hash", hash_post),
        ("POST", "/api/model_hub/duplicates", duplicates_post),
        ("POST", "/api/model_hub/organize", organize_post),
        ("POST", "/api/model_hub/trash", trash_post),
        ("GET", "/api/model_hub/roots", roots_get),
        ("POST", "/api/model_hub/roots", roots_post),
        ("GET", "/api/model_hub/market/civitai", civitai_get),
        ("GET", "/api/model_hub/market/civitai/match", civitai_match_get),
        ("POST", "/api/model_hub/market/civitai/match", civitai_match_post),
        ("GET", "/api/model_hub/market/hf", hf_get),
        ("GET", "/api/model_hub/market/hf/files", hf_files_get),
        ("POST", "/api/model_hub/download", download_post),
        ("GET", "/api/model_hub/downloads", downloads_get),
        ("POST", "/api/model_hub/downloads/action", download_action_post),
    ]
    for method, path, handler in routes:
        ctx.register_route(method, path, _mark(handler))

    # ---- 能力（供其他插件 / CLI 通过能力总线调用）----

    def scan_capability(payload=None):
        payload = {} if payload is None else payload
        if not isinstance(payload, dict) or set(payload) - {"category", "q", "shared", "refresh"}:
            raise _bad("models.scan 只接受 category / q / shared / refresh。")
        shared = payload.get("shared", True)
        if type(shared) is not bool:
            raise _bad("shared 必须是布尔值。")
        refresh = payload.get("refresh", False)
        if type(refresh) is not bool:
            raise _bad("refresh 必须是布尔值。")
        return models_ops.scan_models(category=payload.get("category"), query=payload.get("q") or "",
                                      shared=shared, refresh=refresh)

    def match_capability(payload=None):
        payload = {} if payload is None else payload
        if not isinstance(payload, dict) or set(payload) - {"sha256", "id", "token"}:
            raise _bad("models.match 只接受 sha256 / id / token。")
        token = payload.get("token")
        if token is not None and not isinstance(token, str):
            raise _bad("token 必须是字符串。")
        return match_result(payload.get("sha256"), payload.get("id"), token or None)

    def download_capability(payload=None):
        return do_download(payload)

    ctx.register_capability("models.scan", scan_capability, title="模型库扫描",
                            kind="inventory", scope="local", admin_only=True,
                            description="只读扫描模型库分类、元数据与共享只读根。")
    ctx.register_capability("models.match", match_capability, title="按哈希匹配 Civitai 模型",
                            kind="action", scope="local", admin_only=True,
                            description="按本地文件 SHA-256 匹配 Civitai 模型与触发词。")
    ctx.register_capability(
        "models.download", download_capability, title="模型下载入队",
        kind="action", scope="local", admin_only=True,
        payload={
            "type": "object",
            "required": ["provider", "filename", "confirm"],
            "properties": {
                "provider": {"type": "string", "enum": ["civitai", "hf", "direct"]},
                "filename": {"type": "string"},
                "category": {"type": "string", "description": "已知模型分类 id，与 target_rel 二选一"},
                "target_rel": {"type": "string", "description": "models 根内的相对目标目录"},
                "confirm": {"type": "boolean", "description": "必须为 true 才会入队"},
            },
            "description": "Civitai 需要 version_id；HF 需要 repo/path；direct 需要 url。",
        },
        description="校验目标分类目录与文件名后，通过宿主统一下载队列入队。")

    def service_scan(payload=None):
        return scan_capability(payload)

    def service_hash(payload=None):
        payload = {} if payload is None else payload
        ids = payload.get("ids") if isinstance(payload, dict) else None
        return models_ops.hash_models(ids)

    def service_duplicates(payload=None):
        return models_ops.find_duplicates()

    ctx.provide_service("model.library", {
        "version": 1,
        "scan": service_scan,
        "roots": lambda payload=None: models_ops.model_roots(include_shared=True),
        "hash": service_hash,
        "duplicates": service_duplicates,
    })

    ctx.register_static("/plugin/model_hub", "static")
    ctx.register_panel({"id": "model_hub", "title": "模型库", "icon": "📦", "order": 26})
