"""构图预演（previz）插件：Frustum 3D 视锥预演 + 扩展库 + 外部姿势参考库 + 无头渲染。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from agentbridge.output import CliError, emit_ok

from .previz_core import headless
from .previz_core.errors import STATUS_BY_CODE, PrevizError, respond_data, respond_error
from .previz_core.service import PrevizService


def _q1(query: dict, key: str, default: str = "") -> str:
    raw = query.get(key) if isinstance(query, dict) else None
    if isinstance(raw, list):
        return str(raw[0]) if raw else default
    if raw is None:
        return default
    return str(raw)


def _plain_query(query):
    out = {}
    if isinstance(query, dict):
        for k, v in query.items():
            if k == "t":
                continue
            if isinstance(v, list):
                out[k] = str(v[0]) if v else ""
            elif v is not None:
                out[k] = str(v)
    return out


def _read_json_file(path: str, *, limit: int = 2 * 1024 * 1024):
    p = Path(path)
    try:
        if not p.is_file():
            raise PrevizError("bad_file", f"文件不存在：{path}")
        if p.stat().st_size > limit:
            raise PrevizError("too_large", "JSON 文件超过大小上限")
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except PrevizError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PrevizError("bad_file", "JSON 文件无法解析") from exc


def setup(ctx):
    svc = PrevizService(ctx)
    ctx.previz_service = svc

    def route(handler, *, admin: bool = False, local: bool = False, raw: bool = False):
        def invoke(query, body=None):
            try:
                if admin and not (ctx.current_role() == "admin" and ctx.can_write()):
                    raise PrevizError("forbidden", "只读会话不能执行此操作")
                if local and not ctx.is_loopback():
                    raise PrevizError("forbidden", "该操作只允许本机管理员")
                payload = body if isinstance(body, dict) else {}
                if raw and not isinstance(query, dict):
                    raise PrevizError("bad_param", "查询参数无效")
                data = handler(_plain_query(query), payload)
                if raw:
                    return data
                return respond_data(data)
            except PrevizError as exc:
                return respond_error(exc.code, exc.message, exc.hint, exc.status)
            except CliError as exc:
                return respond_error(exc.code, exc.message, getattr(exc, "hint", ""),
                                     STATUS_BY_CODE.get(exc.code, 400))
            except Exception as exc:  # noqa: BLE001
                try:
                    ctx.log(f"route error: {type(exc).__name__}")
                except Exception:  # noqa: BLE001
                    pass
                return respond_error("internal_error", "内部错误，请查看服务日志", "", 500)

        if local:
            invoke.local_browser_only = True
        return invoke

    # GET
    ctx.register_route("GET", "/api/previz/v1/status", route(lambda q, b: svc.status()))
    ctx.register_route("GET", "/api/previz/v1/catalog", route(lambda q, b: svc.catalog()))
    ctx.register_route("GET", "/api/previz/v1/projects", route(lambda q, b: svc.projects_list()))
    ctx.register_route("GET", "/api/previz/v1/projects/get", route(lambda q, b: svc.projects_get(_q1(q, "id"))))
    ctx.register_route("GET", "/api/previz/v1/library/export", route(lambda q, b: svc.library_export()))
    ctx.register_route("GET", "/api/previz/v1/refs/galleries", route(lambda q, b: svc.refs_galleries()))
    ctx.register_route("GET", "/api/previz/v1/refs/groups", route(lambda q, b: svc.refs_groups(q)))
    ctx.register_route("GET", "/api/previz/v1/refs/image", route(lambda q, b: svc.refs_image(q), raw=True))

    # POST（全部 admin）
    ctx.register_route("POST", "/api/previz/v1/validate", route(
        lambda q, b: svc.validate(b.get("kind", "scene") if isinstance(b.get("kind", "scene"), str) else "scene", b.get("data")), admin=True))
    ctx.register_route("POST", "/api/previz/v1/projects/save", route(lambda q, b: svc.projects_save(b), admin=True))
    ctx.register_route("POST", "/api/previz/v1/projects/delete", route(lambda q, b: svc.projects_delete(b), admin=True))
    ctx.register_route("POST", "/api/previz/v1/library/save", route(lambda q, b: svc.library_save(b), admin=True))
    ctx.register_route("POST", "/api/previz/v1/library/delete", route(lambda q, b: svc.library_delete(b), admin=True))
    ctx.register_route("POST", "/api/previz/v1/library/import", route(lambda q, b: svc.library_import(b), admin=True))
    ctx.register_route("POST", "/api/previz/v1/refs/register", route(lambda q, b: svc.refs_register(b), admin=True, local=True))
    ctx.register_route("POST", "/api/previz/v1/refs/remove", route(lambda q, b: svc.refs_remove(b), admin=True, local=True))

    ctx.register_static("/plugin/previz", "static")
    ctx.register_panel({"id": "previz", "title": "构图预演（试验版）", "icon": "◭", "order": 23})

    # capabilities（只读；不加入 agent_gateway POLICY，不暴露参考库路径访问）
    ctx.register_capability("previz.catalog", lambda p=None: svc.catalog(), title="构图预演目录",
                            kind="source", scope="any", description="返回 previz 内置与自定义姿势/视角/场景/投影目录")
    ctx.register_capability("previz.scene.validate", lambda p=None: svc.validate(
        (p or {}).get("kind", "scene") if isinstance(p, dict) else "scene",
        (p or {}).get("data") if isinstance(p, dict) else None),
        title="构图预演场景校验", kind="inventory", scope="any",
        description="校验并归一化 scene/project/pack 数据（不落盘）")

    # ---------------- CLI ----------------
    def _cli(fn):
        def call(args):
            try:
                return fn(args)
            except PrevizError as exc:
                raise CliError(exc.code, exc.message, exc.hint) from exc
        return call

    def cmd_status(args):
        data = svc.status()
        human = (f"构图预演 {data['version']} · 投影 {data['projections']} · 姿势 {data['poses']['library']} +短 {data['poses']['legacy']}"
                 f" · 视角 {data['views']} · 场景 {data['scenes']} · 参考库 {data['ref_galleries']['registered']}"
                 f" · 无头浏览器 {'可用' if data['headless']['available'] else '不可用'}")
        emit_ok(data, human=human, as_json=not getattr(args, "human", False))
        return 0

    def cmd_catalog(args):
        cat = svc.catalog()
        kind = args.kind
        if kind == "catalog":
            data = cat
        elif kind == "projections":
            data = {"projections": cat["projections"]}
        elif kind == "poses":
            data = {"poses": cat["poses"]}
        elif kind == "views":
            data = {"views": cat["views"]}
        elif kind == "scenes":
            data = {"scenes": cat["scenes"]}
        else:
            data = {"modules": cat["modules"]}
        human = f"投影 {len(cat['projections'])} · 姿势 {len(cat['poses']['library'])} +短 {len(cat['poses']['legacy'])} · 视角 {len(cat['views']['items'])} · 场景 {len(cat['scenes']['items'])}"
        emit_ok(data, human=human, as_json=not getattr(args, "human", False))
        return 0

    def cmd_validate(args):
        data = _read_json_file(args.path)
        res = svc.validate(args.kind, data)
        emit_ok(res, human=f"{res['kind']} 校验通过（warnings {len(res['warnings'])}）", as_json=not getattr(args, "human", False))
        return 0

    def cmd_render(args):
        if args.html is not None:
            raise PrevizError("bad_param", "合并版使用内置引擎，不再支持 --html", "请移除 --html 参数")
        if args.spec and args.batch:
            raise PrevizError("bad_param", "--spec 与 --batch 不能同时使用")
        if not args.spec and not args.batch:
            raise PrevizError("bad_param", "需要 --spec <json> 或 --batch <json...>")
        if args.batch and not args.out_dir:
            raise PrevizError("bad_param", "--batch 需要 --out-dir")
        if args.batch and args.out:
            raise PrevizError("bad_param", "--out 仅用于单镜模式")
        if args.batch and args.out_json:
            raise PrevizError("bad_param", "--out-json 仅用于单镜模式")
        if args.spec and not args.out:
            raise PrevizError("bad_param", "单镜模式需要 --out <png>")
        if args.spec and (args.write_json or args.contact_sheet or args.cols is not None or args.out_dir):
            raise PrevizError("bad_param", "--out-dir/--write-json/--contact-sheet/--cols 仅用于批量模式")
        if args.batch and args.out_dir and (args.out_dir == args.out):
            raise PrevizError("bad_param", "输出参数冲突")
        modes = headless.parse_modes(args.mode, args.modes)
        cols = 0 if args.cols is None else int(args.cols)
        if cols < 0 or cols > 8:
            raise PrevizError("bad_param", "--cols 必须在 0..8")
        cat = svc.catalog()
        specs = []
        if args.batch:
            stems = set()
            for sp in args.batch:
                p = Path(sp)
                stem = p.stem
                if stem in stems:
                    raise PrevizError("bad_param", f"批量 spec 文件名重复：{stem}")
                stems.add(stem)
                raw = _read_json_file(sp)
                specs.append((p, raw))
        else:
            p = Path(args.spec)
            raw = _read_json_file(p)
            specs.append((p, raw))
        jobs = []
        out_dir = Path(args.out_dir) if args.out_dir else None
        for p, raw in specs:
            _vr = svc.validate("scene", raw)
            normalized, warnings = _vr["normalized"], _vr["warnings"]
            for _w in warnings:
                print(f"[previz] WARN({p.name}): {_w}", file=sys.stderr)
            w = args.width if args.width is not None else int(normalized.get("width", raw.get("width", 1280) if isinstance(raw, dict) else 1280))
            h = args.height if args.height is not None else int(normalized.get("height", raw.get("height", 896) if isinstance(raw, dict) else 896))
            if not (16 <= w <= 4096 and 16 <= h <= 4096 and w * h <= 16_777_216):
                raise PrevizError("bad_param", "宽高必须在 16..4096 且乘积 ≤16,777,216")
            if args.batch:
                primary = out_dir / f"{p.stem}.png"
                out_json = (out_dir / f"{p.stem}_layout.json") if args.write_json else None
            else:
                primary = Path(args.out).resolve()
                out_json = Path(args.out_json).resolve() if args.out_json else None
            jobs.append({
                "name": p.stem, "spec": normalized, "raw_spec": raw, "width": w, "height": h,
                "primary_out": str(primary), "out_json": str(out_json) if out_json else None,
                "modes": modes, "bbox": not args.no_bbox, "grid": not args.no_grid,
            })
        for j in jobs:
            print(f"[previz] 渲染 {j['name']} {j['width']}x{j['height']} modes={','.join(j['modes'])}", file=sys.stderr)
        results = headless.render_jobs(jobs, cat, browser=args.browser)
        sheet_info = None
        if args.contact_sheet:
            entries = [(r["name"], r["images"][r["modes"][0]], r["compiled"]) for r in results]
            sheet_info = headless.build_contact_sheet(entries, Path(args.contact_sheet), cols)
        outputs = []
        for r in results:
            outputs.append({k: r[k] for k in ("name", "png", "passes", "json", "modes", "warnings_count")})
            if r["warnings_count"]:
                for w_msg in r["warnings"]:
                    print(f"[previz] WARN: {w_msg}", file=sys.stderr)
        payload = {"outputs": outputs, **({"contact_sheet": sheet_info["path"]} if sheet_info else {})}
        human = "\n".join(f"{o['name']} -> {o['png']} ({o['warnings_count']} warnings)" for o in outputs)
        emit_ok(payload, human=human, as_json=not getattr(args, "human", False))
        return 0

    def cmd_refs_list(args):
        res = svc.refs_galleries()
        human = "\n".join(f"{g['id']} {g['title']} · {g['count']} 条/{g['groups']} 组" + ("" if g["available"] else f" · 不可用({g.get('warning','')})") for g in res["galleries"]) or "未登记参考库"
        emit_ok(res, human=human, as_json=not getattr(args, "human", False))
        return 0

    def cmd_refs_register(args):
        res = svc.refs.register(args.path, args.title)
        emit_ok(res, human=f"参考库已{'登记' if res['created'] else '更新'}：{res['id']} {res['title']} · {res['count']} 条/{res['groups']} 组", as_json=not getattr(args, "human", False))
        return 0

    def cmd_refs_remove(args):
        res = svc.refs.remove(args.id)
        emit_ok(res, human=f"已移除参考库登记：{args.id}", as_json=not getattr(args, "human", False))
        return 0

    def register(sub, root):
        cmd = sub.add_parser("previz", help="构图预演 · Frustum 3D 视锥预演与无头渲染（试验版）")
        actions = cmd.add_subparsers(required=True)
        p = actions.add_parser("status", help="查看插件与无头浏览器状态")
        p.set_defaults(handler=_cli(cmd_status))
        p = actions.add_parser("catalog", help="查看投影/姿势/视角/场景目录")
        p.add_argument("--kind", default="catalog", choices=["catalog", "projections", "poses", "views", "scenes", "modules"])
        p.set_defaults(handler=_cli(cmd_catalog))
        p = actions.add_parser("validate", help="校验 scene/project/pack JSON")
        p.add_argument("path")
        p.add_argument("--kind", default="scene", choices=["scene", "project", "pack"])
        p.set_defaults(handler=_cli(cmd_validate))
        p = actions.add_parser("render", help="无头渲染单镜或批量镜头")
        p.add_argument("--spec", default=None)
        p.add_argument("--out", default=None)
        p.add_argument("--out-json", dest="out_json", default=None)
        p.add_argument("--batch", nargs="+", default=None)
        p.add_argument("--out-dir", dest="out_dir", default=None)
        p.add_argument("--write-json", action="store_true")
        p.add_argument("--contact-sheet", default=None)
        p.add_argument("--cols", type=int, default=None)
        p.add_argument("--width", type=int, default=None)
        p.add_argument("--height", type=int, default=None)
        p.add_argument("--mode", default="standard", choices=list(headless.VALID_MODES))
        p.add_argument("--modes", default=None)
        p.add_argument("--no-bbox", action="store_true")
        p.add_argument("--no-grid", action="store_true")
        p.add_argument("--browser", default=None)
        p.add_argument("--html", default=None, help="已移除；传入会明确报错")
        p.set_defaults(handler=_cli(cmd_render))
        refs = actions.add_parser("refs", help="外部姿势参考库（本地登记，不随包分发）")
        ref_actions = refs.add_subparsers(required=True)
        rp = ref_actions.add_parser("list", help="列出已登记参考库")
        rp.set_defaults(handler=_cli(cmd_refs_list))
        rp = ref_actions.add_parser("register", help="登记本地 ai-pose-gallery-zh / GHIL pose 目录")
        rp.add_argument("path")
        rp.add_argument("--title", default=None)
        rp.set_defaults(handler=_cli(cmd_refs_register))
        rp = ref_actions.add_parser("remove", help="移除参考库登记（不删源文件）")
        rp.add_argument("id")
        rp.set_defaults(handler=_cli(cmd_refs_remove))

    ctx.register_command(register)
