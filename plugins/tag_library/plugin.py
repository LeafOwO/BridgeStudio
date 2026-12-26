"""画师与图鉴插件：CLI + Web 面板 + 能力总线（不开放 Agent 网关）。"""
from __future__ import annotations

from agentbridge.output import CliError, emit_ok

from .tag_library_core.errors import (
    STATUS_BY_CODE,
    TagLibraryError,
    respond_data,
    respond_error,
)
from .tag_library_core.service import TagLibraryService
from .tag_library_core import hf_tags


def _q1(qs: dict, key: str, default: str = "") -> str:
    raw = qs.get(key) if isinstance(qs, dict) else None
    if isinstance(raw, list):
        return str(raw[0]) if raw else default
    if raw is None:
        return default
    return str(raw)


def _qlist(qs: dict, key: str) -> list:
    raw = qs.get(key) if isinstance(qs, dict) else None
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(item) for item in raw]
    return [str(raw)]


def setup(ctx):
    svc = TagLibraryService(ctx)
    ctx.tag_library_service = svc

    def route(handler, *, admin: bool = False, local: bool = False):
        def invoke(query, body=None):
            try:
                if admin and not (ctx.current_role() == "admin" and ctx.can_write()):
                    raise TagLibraryError("forbidden", "只读会话不能执行此操作", 403)
                if local and not ctx.is_loopback():
                    raise TagLibraryError("forbidden", "该操作只允许本机管理员", 403)
                payload = body if isinstance(body, dict) else {}
                data = handler(query or {}, payload)
                return respond_data(data)
            except TagLibraryError as exc:
                return respond_error(exc.code, exc.message, exc.hint, exc.status)
            except CliError as exc:
                return respond_error(exc.code, exc.message, getattr(exc, "hint", ""),
                                     STATUS_BY_CODE.get(exc.code, 400))
            except Exception as exc:  # noqa: BLE001
                try:
                    ctx.log(f"route error: {type(exc).__name__}: {exc}")
                except Exception:
                    pass
                return respond_error("internal_error", "内部错误，请查看服务日志", "", 500)

        if local:
            invoke.local_browser_only = True
        return invoke

    def get_status(q, b):
        return svc.status()

    def get_search(q, b):
        term = _q1(q, "query").strip()
        if len(term) > 120:
            raise TagLibraryError("bad_param", "搜索词最多 120 个字符")
        return svc.capability_search({"query": term, "category": _q1(q, "category"),
                                      "limit": 60, "offset": _q1(q, "offset", "0")})

    def get_structure(q, b):
        return svc.structure()

    def get_subcategories(q, b):
        return svc.subcategories(_q1(q, "primary"))

    def get_tags(q, b):
        is_predefined = _q1(q, "isPredefined", "")
        return svc.tags(
            _q1(q, "primary"), _q1(q, "sub"), _q1(q, "taxonomyCategory"),
            None if is_predefined == "" else is_predefined,
        )

    def get_review_states(q, b):
        return svc.review_states(_qlist(q, "name"))

    def get_decision(q, b):
        return svc.decision(_q1(q, "id"))

    def get_anima(q, b):
        return svc.get_anima()

    def get_extractor_libraries(q, b):
        return svc.extractor_libraries()

    def get_jobs(q, b):
        return svc.get_job(_q1(q, "id"))

    def post_ranking_refresh(q, b):
        return svc.ranking_refresh(
            b.get("primary") if isinstance(b.get("primary"), str) else "",
            b.get("sub") if isinstance(b.get("sub"), str) else "",
            b.get("taxonomyCategory") if isinstance(b.get("taxonomyCategory"), str) else "",
            b.get("isPredefined"),
        )

    def post_send_to_extractor(q, b):
        tags = b.get("tags")
        if not isinstance(tags, list):
            raise TagLibraryError("bad_param", "tags 必须是字符串数组")
        library_id = b.get("library_id")
        if library_id is not None and not isinstance(library_id, str):
            raise TagLibraryError("bad_param", "library_id 必须是字符串")
        return svc.send_to_extractor(tags, library_id)

    def post_import(q, b):
        return svc.import_text(b)

    def post_import_path(q, b):
        return svc.import_path(b)

    def post_reindex(q, b):
        return svc.reindex()

    def post_jobs_cancel(q, b):
        return svc.cancel_job(b.get("id") if isinstance(b.get("id"), str) else "")

    ctx.register_static("/plugin/tag_library", "static")
    ctx.register_panel({"id": "tag_library", "title": "画师与图鉴", "icon": "✦", "order": 21})

    ctx.register_route("GET", "/api/tag_library/v1/status", route(get_status))
    ctx.register_route("GET", "/api/tag_library/v1/search", route(get_search))
    ctx.register_route("POST", "/api/tag_library/v1/anima-tags",
                       route(lambda q, b: hf_tags.start(svc, b), admin=True, local=True))
    ctx.register_route("GET", "/api/tag_library/v1/structure", route(get_structure))
    ctx.register_route("GET", "/api/tag_library/v1/subcategories", route(get_subcategories))
    ctx.register_route("GET", "/api/tag_library/v1/tags", route(get_tags))
    ctx.register_route("GET", "/api/tag_library/v1/review-states", route(get_review_states))
    ctx.register_route("GET", "/api/tag_library/v1/decision", route(get_decision))
    ctx.register_route("GET", "/api/tag_library/v1/anima", route(get_anima))
    ctx.register_route("GET", "/api/tag_library/v1/extractor/libraries", route(get_extractor_libraries))
    ctx.register_route("GET", "/api/tag_library/v1/jobs", route(get_jobs, admin=True))
    ctx.register_route("POST", "/api/tag_library/v1/ranking/refresh", route(post_ranking_refresh, admin=True))
    ctx.register_route("POST", "/api/tag_library/v1/send-to-extractor", route(post_send_to_extractor, admin=True))
    ctx.register_route("POST", "/api/tag_library/v1/import", route(post_import, admin=True))
    ctx.register_route("POST", "/api/tag_library/v1/import-path",
                       route(post_import_path, admin=True, local=True))
    ctx.register_route("POST", "/api/tag_library/v1/reindex", route(post_reindex, admin=True, local=True))
    ctx.register_route("POST", "/api/tag_library/v1/jobs/cancel", route(post_jobs_cancel, admin=True))

    # ---------------- capabilities ----------------
    ctx.register_capability(
        "tag_library.search", svc.capability_search, title="画师与图鉴搜索",
        kind="source", scope="any", description="按名称/分类/卡片检索本地标签库",
    )
    ctx.register_capability(
        "tag_library.stats", svc.capability_stats, title="画师与图鉴统计",
        kind="source", scope="any", description="返回标签库统计与索引状态",
    )
    ctx.register_capability(
        "tag_library.structure", svc.capability_structure, title="画师与图鉴结构",
        kind="source", scope="any", description="返回词库分组、大类与子分类结构",
    )

    # ---------------- CLI ----------------
    def _cli(call):
        try:
            return call()
        except TagLibraryError as exc:
            raise CliError(exc.code, exc.message, exc.hint) from exc

    def cmd_status(args):
        data = _cli(svc.status)
        human = (
            f"标签 {data['total_tags']} · 译文 {data['total_translations']} · "
            f"画师 {data['total_artists']} · 角色 {data['total_characters']} · "
            f"裁决 {data['total_decisions']} · seed {data['seed_version']}"
        )
        emit_ok(data, human=human, as_json=not args.human)
        return 0

    def cmd_search(args):
        data = _cli(lambda: svc.cli_search(
            args.query, category=args.category, card=args.card, limit=args.limit,
            offset=args.offset, match_mode=args.match_mode,
        ))
        lines = [f"{item['name']}\t{item.get('translated') or ''}" for item in data.get("items", [])[:20]]
        emit_ok(data, human="\n".join(lines) or "无匹配", as_json=not args.human)
        return 0

    def cmd_import(args):
        data = _cli(lambda: svc.cli_import(
            args.path, fmt=args.format, mode=args.mode,
            confirm_replace=bool(args.confirm_replace), apply=bool(args.apply),
        ))
        if data.get("target") == "anima_pools":
            human = (
                f"Anima 词库 {'已导入' if data.get('applied') else '预演'}："
                f"{data.get('counters', {}).get('sections', 0)} 段 / "
                f"{data.get('counters', {}).get('options', 0)} 选项"
            )
        else:
            stats = data.get("stats", {})
            mode = "已导入" if data.get("applied") else "预演"
            human = (
                f"标签数据集{mode}：tags {stats.get('tags_processed', 0)} "
                f"(new {stats.get('new_tags', 0)})，translations {stats.get('translations_processed', 0)} "
                f"(new {stats.get('new_translations', 0)})"
            )
        emit_ok(data, human=human, as_json=not args.human)
        return 0

    def register(sub, root):
        cmd = sub.add_parser("tag_library", help="画师与图鉴 · 本地标签库")
        actions = cmd.add_subparsers(required=True)
        status_parser = actions.add_parser("status", help="查看本地标签库统计")
        status_parser.set_defaults(handler=cmd_status)
        search_parser = actions.add_parser("search", help="检索标签")
        search_parser.add_argument("query", nargs="?", default="")
        search_parser.add_argument("--category", type=int, default=None)
        search_parser.add_argument("--card", default=None)
        search_parser.add_argument("--limit", type=int, default=50)
        search_parser.add_argument("--offset", type=int, default=0)
        search_parser.add_argument("--match-mode", dest="match_mode", default="prefix",
                                   choices=["prefix", "token", "suffix"])
        search_parser.set_defaults(handler=cmd_search)
        import_parser = actions.add_parser("import", help="导入标签数据集或 Anima 词库")
        import_parser.add_argument("path")
        import_parser.add_argument("--format", default="auto")
        import_parser.add_argument("--mode", default="merge", choices=["merge", "replace"])
        import_parser.add_argument("--confirm-replace", action="store_true")
        import_parser.add_argument("--apply", action="store_true")
        import_parser.set_defaults(handler=cmd_import)

    ctx.register_command(register)
