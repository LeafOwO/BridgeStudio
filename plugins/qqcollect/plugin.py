"""Studio API 2 · 群聊采集器（独立版）。仅本机管理员路由与面板。"""
from __future__ import annotations

from agentbridge.output import CliError
from .qqcollect_core import config as cfg_mod
from .qqcollect_core.service import CollectorService

_PREFIX = "/api/qqcollect/"

_GET = {
    "status": set(),
    "items": {"group", "q", "source", "model", "lora", "favorite", "bookmarked", "from", "to", "sort",
              "limit", "offset", "special"},
    "files": {"group", "q", "uploader", "ext", "min_size", "max_size", "from", "to", "sort", "limit",
              "offset", "special"},
    "files/groups": set(),
    "item": {"md5"},
    "media": {"md5", "kind"},
    "facets": {"group"},
    "recipes": {"group"},
    "stats": {"group"},
    "libraries": set(),
    "trash": {"group"},
    "prompts": {"kind", "q", "limit", "offset"},
    "prompt": {"id"},
    "extractor_libraries": set(),
    "run/targets": set(),
}

_POST = {
    "config": set(cfg_mod.DEFAULTS),
    "start": {"mode", "days", "group"},
    "cancel": set(),
    "favorite": {"md5", "enabled"},
    "bookmark": {"md5", "enabled"},
    "delete": {"md5"},
    "restore": {"md5"},
    "ingest/preview": {"md5"},
    "ingest": {"md5", "targets", "positive", "negative", "model", "groups", "sampler", "size", "slug", "tags",
               "keep_original"},
    "ingest/batch": {"md5s", "targets", "slug", "tags", "keep_original"},
    "prompts/import": {"kind", "text"},
    "prompts/delete": {"id"},
    "prompts/ingest": {"id", "targets", "positive", "negative", "model", "groups", "sampler", "size", "slug", "tags"},
    "prompts/save_extractor": {"id", "library_id"},
    "run": {"md5", "workflow", "positive", "negative", "seed_mode"},
    "files/scan": {"group"},
    "files/download": {"ids"},
    "files/cancel": set(),
}


def _scalar_query(query, allowed: set[str]) -> dict:
    if query is None:
        query = {}
    if not isinstance(query, dict):
        raise CliError("bad_param", "查询参数格式不正确。")
    if set(query) - (allowed | {"t"}):
        raise CliError("bad_param", "查询参数包含未知字段。")
    out = {}
    for key, value in query.items():
        if key == "t":
            continue
        if isinstance(value, (list, tuple)):
            if len(value) != 1:
                raise CliError("bad_param", f"参数 {key} 只能出现一次。")
            value = value[0]
        if not isinstance(value, str) or "\x00" in value:
            raise CliError("bad_param", f"参数 {key} 无效。")
        out[key] = value
    return out


def _bool_query(raw, key: str) -> bool:
    if raw in (None, "", "0", "false"):
        return False
    if raw in ("1", "true"):
        return True
    raise CliError("bad_param", f"参数 {key} 必须是 0/1。")


def _int_query(raw, key: str, default: int | None = None) -> int | None:
    if raw in (None, ""):
        return default
    if not str(raw).isdigit() or len(str(raw)) > 18:
        raise CliError("bad_param", f"参数 {key} 必须是非负整数。")
    return int(raw)


def setup(ctx):
    service = CollectorService(ctx)
    ctx.register_retire(service.retire)
    ctx.register_static("/plugin/qqcollect", "static")
    ctx.register_panel(dict(id="qqcollect", title="群聊采集器 · 独立版", icon="▤", url="/plugin/qqcollect/", order=28))

    def guard(handler, method: str, allowed: set[str]):
        def local(query, body):
            if ctx.current_role() != "admin" or not ctx.current_remote() or not ctx.is_loopback():
                raise CliError("forbidden", "群聊采集器仅限本机管理员使用。")
            if method == "GET":
                return handler(_scalar_query(query, allowed))
            if not isinstance(body, dict) or set(body) - allowed:
                raise CliError("bad_param", "请检查请求字段。")
            return handler(body)

        local.local_browser_only = True
        return local

    def _items(q):
        return service.list_items(
            group=q.get("group", ""), q=q.get("q", ""), source=q.get("source", ""), model=q.get("model", ""),
            lora=q.get("lora", ""), favorite=_bool_query(q.get("favorite"), "favorite"),
            bookmarked=_bool_query(q.get("bookmarked"), "bookmarked"),
            from_ms=_int_query(q.get("from"), "from"), to_ms=_int_query(q.get("to"), "to"),
            sort=q.get("sort", "latest"), limit=_int_query(q.get("limit"), "limit", 48),
            offset=_int_query(q.get("offset"), "offset", 0),
            special=_bool_query(q.get("special"), "special"),
        )

    def _files(q):
        return service.list_group_files(
            group=q.get("group", ""), q=q.get("q", ""), uploader=q.get("uploader", ""),
            ext=q.get("ext", ""), min_size=_int_query(q.get("min_size"), "min_size"),
            max_size=_int_query(q.get("max_size"), "max_size"),
            from_ms=_int_query(q.get("from"), "from"), to_ms=_int_query(q.get("to"), "to"),
            sort=q.get("sort", "latest"), limit=_int_query(q.get("limit"), "limit", 50),
            offset=_int_query(q.get("offset"), "offset", 0),
            special=_bool_query(q.get("special"), "special"),
        )

    def _item(q):
        return service.get_item(q.get("md5", ""))

    def _media(q):
        mime, data = service.media(q.get("md5", ""), q.get("kind", "thumb"))
        return 200, {"Content-Type": mime, "Cache-Control": "private, no-store"}, data

    def _prompts(q):
        return service.candidate_list(kind=q.get("kind", ""), q=q.get("q", ""),
                                      limit=_int_query(q.get("limit"), "limit", 50),
                                      offset=_int_query(q.get("offset"), "offset", 0))

    def _prompt(q):
        raw = q.get("id", "")
        if not raw.isdigit() or len(raw) > 18:
            raise CliError("bad_param", "候选编号无效。")
        return service.candidate_detail(int(raw))

    def _prompts_delete(body):
        cid = body.get("id")
        if type(cid) is not int:
            raise CliError("bad_param", "候选编号无效。")
        return service.candidate_delete(cid)

    def _save_extractor(body):
        if type(body.get("id")) is not int:
            raise CliError("bad_param", "候选编号无效。")
        return service.save_to_extractor(body)

    get_handlers = {
        "status": lambda q: service.status(),
        "items": _items,
        "item": _item,
        "media": _media,
        "facets": lambda q: service.facets(q.get("group", "")),
        "recipes": lambda q: service.recipes(q.get("group", "")),
        "stats": lambda q: service.stats(q.get("group", "")),
        "libraries": lambda q: service.libraries(),
        "trash": lambda q: service.list_trash(q.get("group", "")),
        "prompts": _prompts,
        "prompt": _prompt,
        "extractor_libraries": lambda q: service.extractor_libraries(),
        "run/targets": lambda q: service.run_targets(),
        "files": _files,
        "files/groups": lambda q: service.group_file_groups(),
    }
    post_handlers = {
        "config": lambda b: service.save_config(b),
        "start": lambda b: service.start(b),
        "cancel": lambda b: service.cancel(),
        "favorite": lambda b: service.set_favorite(b.get("md5", ""), b.get("enabled")),
        "bookmark": lambda b: service.set_bookmark(b.get("md5", ""), b.get("enabled")),
        "delete": lambda b: service.delete_image(b.get("md5", "")),
        "restore": lambda b: service.restore_image(b.get("md5", "")),
        "ingest/preview": lambda b: service.ingest_preview(b.get("md5", "")),
        "ingest": lambda b: service.ingest(b),
        "ingest/batch": lambda b: service.ingest_batch(b),
        "prompts/import": lambda b: service.candidate_import(b.get("kind", ""), b.get("text", "")),
        "prompts/delete": _prompts_delete,
        "prompts/ingest": lambda b: service.candidate_ingest(b),
        "prompts/save_extractor": _save_extractor,
        "run": lambda b: service.run_submit(b),
        "files/scan": lambda b: service.file_scan(b),
        "files/download": lambda b: service.start_file_download(b),
        "files/cancel": lambda b: service.cancel_file_jobs(),
    }
    for name, allowed in _GET.items():
        ctx.register_route("GET", _PREFIX + name, guard(get_handlers[name], "GET", allowed))
    for name, allowed in _POST.items():
        ctx.register_route("POST", _PREFIX + name, guard(post_handlers[name], "POST", allowed))
