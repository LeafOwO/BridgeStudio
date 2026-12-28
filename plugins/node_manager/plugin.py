"""节点管理（K-03 / K-04）：自定义节点扫描、安装、启停、更新、回滚、依赖诊断。

所有数据路由均标记 `local_browser_only`，且处理器内再次校验本机管理员；
写操作必须显式 confirm=true。安装/更新/回滚等耗时操作交给宿主任务中心。
"""

from __future__ import annotations

from agentbridge import node_ops
from agentbridge.output import CliError

ROUTE_PREFIX = "/api/node_manager/"


def setup(ctx):
    ctx.register_static("/plugin/node_manager", "static")
    ctx.register_panel({"id": "node_manager", "title": "节点管理", "icon": "🧩", "order": 36})

    def _forbid():
        if ctx.current_role() != "admin" or not ctx.is_loopback():
            raise CliError("forbidden", "节点管理仅限本机管理员使用。")

    def _confirm(body):
        if not isinstance(body, dict) or body.get("confirm") is not True:
            raise CliError("bad_param", "需要 confirm: true 确认执行写操作。")

    def _fields(body, allowed, required=()):
        if not isinstance(body, dict):
            raise CliError("bad_param", "请提交 JSON 对象。")
        extra = set(body) - set(allowed)
        if extra:
            raise CliError("bad_param", "请求包含未知字段：" + ", ".join(sorted(extra)[:5]))
        for key in required:
            if key not in body:
                raise CliError("bad_param", f"缺少字段：{key}")

    def _route(name, method, handler):
        def endpoint(query, body=None):
            _forbid()
            if set(query or ()) - {"t"}:
                raise CliError("bad_param", "不支持的查询参数。")
            if method == "GET":
                if body not in (None, {}):
                    raise CliError("bad_param", "查询接口不接受请求体。")
                return handler()
            if not isinstance(body, dict):
                raise CliError("bad_param", "请提交 JSON 对象。")
            return handler(body)
        endpoint.local_browser_only = True
        ctx.register_route(method, ROUTE_PREFIX + name, endpoint)
        return endpoint

    # ---- 设置 ----
    def _auto_snapshot():
        return ctx.settings.get("auto_snapshot", True) is not False

    def _default_depth():
        value = ctx.settings.get("default_depth", 1)
        return value if type(value) is int and value > 0 else None

    def _emit(action, **extra):
        try:
            ctx.emit("node_manager:changed", {"action": action, **extra})
        except Exception:
            pass

    # ---- 参数校验 ----
    def _opt_str(body, key):
        value = body.get(key)
        if value is None:
            return None
        if not isinstance(value, str):
            raise CliError("bad_param", f"{key} 必须是字符串")
        return value.strip() or None

    def _validate_install(body):
        _fields(body, ("repo_url", "name", "branch", "tag", "ref", "depth", "confirm"), ("repo_url", "confirm"))
        _confirm(body)
        repo_url = body.get("repo_url")
        if not isinstance(repo_url, str) or not repo_url.strip():
            raise CliError("bad_param", "repo_url 必须是非空字符串")
        opts = {
            "repo_url": repo_url.strip(),
            "name": _opt_str(body, "name"),
            "branch": _opt_str(body, "branch"),
            "tag": _opt_str(body, "tag"),
            "ref": _opt_str(body, "ref"),
        }
        depth = body.get("depth")
        if depth is None:
            depth = _default_depth()
        elif type(depth) is not int:
            raise CliError("bad_param", "depth 必须是整数")
        opts["depth"] = depth
        return opts

    def _submit_install(opts):
        name_hint = opts.get("name") or ""

        def work(handle):
            try:
                result = node_ops.install_node(
                    opts["repo_url"], name=opts["name"], branch=opts["branch"],
                    tag=opts["tag"], ref=opts["ref"], depth=opts["depth"],
                    facade=ctx.facade, handle=handle, auto_snapshot=_auto_snapshot())
            except BaseException:
                _emit("install", name=name_hint, ok=False)
                raise
            _emit("install", name=result.get("name"), ok=True,
                  deps_status=result.get("deps_status"))
            return result

        return ctx.run_task(
            f"安装节点：{name_hint or opts['repo_url']}", work,
            subtitle="克隆源码并安装依赖", cancellable=True,
            meta={"action": "install", "name": name_hint})

    def _validate_update(body):
        _fields(body, ("name", "confirm"), ("name", "confirm"))
        _confirm(body)
        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise CliError("bad_param", "name 必须是非空字符串")
        return name.strip()

    def _submit_update(name):
        if node_ops.check_comfy_running(facade=ctx.facade):
            raise CliError("comfy_running", "请先停止 ComfyUI 再更新节点。",
                           hint="ComfyUI 运行中可能占用节点文件；停止后重试。")

        def work(handle):
            try:
                result = node_ops.update_node(name, confirm=True, facade=ctx.facade, handle=handle)
            except BaseException:
                _emit("update", name=name, ok=False)
                raise
            _emit("update", name=result.get("name", name), ok=True,
                  commit=result.get("to"))
            return result

        return ctx.run_task(f"更新节点：{name}", work, subtitle="拉取并快进到上游最新",
                            cancellable=True, meta={"action": "update", "name": name})

    def _validate_rollback(body):
        _fields(body, ("name", "commit", "allow_overwrite_local", "confirm"),
                ("name", "confirm"))
        _confirm(body)
        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise CliError("bad_param", "name 必须是非空字符串")
        commit = body.get("commit")
        if commit is not None and not isinstance(commit, str):
            raise CliError("bad_param", "commit 必须是字符串")
        overwrite = body.get("allow_overwrite_local", False)
        if type(overwrite) is not bool:
            raise CliError("bad_param", "allow_overwrite_local 必须是布尔值")
        return name.strip(), (commit.strip() if isinstance(commit, str) and commit.strip() else None), overwrite

    def _submit_rollback(name, commit, allow_overwrite_local):
        if node_ops.check_comfy_running(facade=ctx.facade):
            raise CliError("comfy_running", "请先停止 ComfyUI 再回滚节点。",
                           hint="ComfyUI 运行中可能占用节点文件；停止后重试。")

        def work(handle):
            try:
                result = node_ops.rollback_node(
                    name, commit=commit, confirm=True,
                    allow_overwrite_local=allow_overwrite_local,
                    facade=ctx.facade, handle=handle)
            except BaseException:
                _emit("rollback", name=name, ok=False)
                raise
            _emit("rollback", name=result.get("name", name), ok=True,
                  commit=result.get("to"))
            return result

        return ctx.run_task(f"回滚节点：{name}", work, subtitle="检出上一版本",
                            cancellable=True, meta={"action": "rollback", "name": name})

    # ---- 只读路由 ----
    _route("status", "GET", lambda: {
        "scan": node_ops.scan_nodes(facade=ctx.facade),
        "startup": node_ops.startup_diagnostics(facade=ctx.facade),
        "comfy_running": bool(node_ops.check_comfy_running(facade=ctx.facade)),
        "settings": {
            "auto_snapshot": _auto_snapshot(),
            "default_depth": ctx.settings.get("default_depth", 1),
        },
    })
    _route("catalog", "GET", lambda: node_ops.load_node_catalog())

    # ---- 目录导入 / 映射 ----
    def catalog_import(body):
        _fields(body, ("raw_text", "confirm"), ("raw_text", "confirm"))
        _confirm(body)
        raw_text = body.get("raw_text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            raise CliError("bad_param", "raw_text 必须是非空字符串")
        result = node_ops.import_node_catalog(raw_text)
        _emit("catalog_import", ok=True, count=result.get("count"))
        return result

    _route("catalog/import", "POST", catalog_import)

    def missing_map(body):
        _fields(body, ("class_names",), ("class_names",))
        class_names = body.get("class_names")
        if not isinstance(class_names, list):
            raise CliError("bad_param", "class_names 必须是字符串列表")
        items = node_ops.map_missing_nodes(class_names)
        return {"items": items, "count": len(items)}

    _route("missing/map", "POST", missing_map)

    def missing_check(body):
        _fields(body, ("class_names",), ("class_names",))
        return node_ops.check_node_classes(body["class_names"])

    _route("missing/check", "POST", missing_check)

    # ---- 检查更新（有网络 fetch，放 POST + 任务）----
    def updates(body):
        _fields(body, ("names",))
        names = body.get("names")
        if names is not None:
            if not isinstance(names, list) or any(not isinstance(x, str) for x in names):
                raise CliError("bad_param", "names 必须是字符串列表")

        def work(handle):
            try:
                result = node_ops.check_updates(names, facade=ctx.facade, handle=handle)
            except BaseException:
                _emit("check_updates", ok=False)
                raise
            _emit("check_updates", ok=True, count=result.get("count"))
            return result

        return ctx.run_task("检查节点更新", work, subtitle="git fetch 并比较上游提交",
                            cancellable=True, meta={"action": "check_updates"})

    _route("updates", "POST", updates)

    # ---- 安装 / 依赖重试 ----
    _route("install", "POST", lambda body: _submit_install(_validate_install(body)))

    def retry_deps(body):
        _fields(body, ("name", "confirm"), ("name", "confirm"))
        _confirm(body)
        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise CliError("bad_param", "name 必须是非空字符串")
        name = name.strip()

        def work(handle):
            try:
                result = node_ops.retry_node_deps(name, facade=ctx.facade, handle=handle)
            except BaseException:
                _emit("retry_deps", name=name, ok=False)
                raise
            _emit("retry_deps", name=name, ok=True,
                  deps_status=result.get("deps_status"))
            return result

        return ctx.run_task(f"重试节点依赖：{name}", work, subtitle="重新安装 requirements.txt",
                            cancellable=True, meta={"action": "retry_deps", "name": name})

    _route("retry-deps", "POST", retry_deps)

    # ---- 启停 / 卸载（同步小操作）----
    def toggle(body):
        _fields(body, ("name", "enabled", "confirm"), ("name", "enabled", "confirm"))
        _confirm(body)
        name = body.get("name")
        enabled = body.get("enabled")
        if not isinstance(name, str) or not name.strip():
            raise CliError("bad_param", "name 必须是非空字符串")
        if type(enabled) is not bool:
            raise CliError("bad_param", "enabled 必须是布尔值")
        result = node_ops.set_node_enabled(name.strip(), enabled, confirm=True, facade=ctx.facade)
        _emit("toggle", name=result.get("name"), enabled=enabled, ok=True)
        return result

    _route("toggle", "POST", toggle)

    def remove(body):
        _fields(body, ("name", "confirm"), ("name", "confirm"))
        _confirm(body)
        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise CliError("bad_param", "name 必须是非空字符串")
        result = node_ops.remove_node(name.strip(), confirm=True, facade=ctx.facade)
        _emit("remove", name=result.get("name"), ok=True)
        return result

    _route("remove", "POST", remove)

    # ---- 更新 / 回滚（任务）----
    _route("update", "POST", lambda body: _submit_update(_validate_update(body)))

    def rollback(body):
        name, commit, overwrite = _validate_rollback(body)
        return _submit_rollback(name, commit, overwrite)

    _route("rollback", "POST", rollback)

    # ---- 依赖静态扫描 ----
    def deps_scan(body):
        _fields(body, ())
        return node_ops.dependency_scan(facade=ctx.facade)

    _route("deps/scan", "POST", deps_scan)

    # ---- 能力总线（写入能力必须 confirm=true，后台任务返回 task）----
    def cap_install(payload=None):
        return _submit_install(_validate_install(payload if isinstance(payload, dict) else {}))

    def cap_update(payload=None):
        payload = payload if isinstance(payload, dict) else {}
        return _submit_update(_validate_update(payload))

    def cap_rollback(payload=None):
        name, commit, overwrite = _validate_rollback(payload if isinstance(payload, dict) else {})
        return _submit_rollback(name, commit, overwrite)

    ctx.register_capability(
        "nodes.scan", lambda p=None: node_ops.scan_nodes(facade=ctx.facade),
        title="扫描自定义节点", kind="inventory", admin_only=True, scope="local",
        description="列出 custom_nodes 目录、git 状态与依赖文件（只读）")
    ctx.register_capability(
        "nodes.startup_report", lambda p=None: node_ops.startup_diagnostics(facade=ctx.facade),
        title="节点启动诊断", kind="inventory", admin_only=True, scope="local",
        description="解析 ComfyUI 启动日志的导入失败与缺失模块")
    def cap_map(payload=None):
        payload = payload if isinstance(payload, dict) else {}
        names = payload.get("class_names") or []
        if not isinstance(names, list):
            raise CliError("bad_param", "class_names 必须是字符串列表")
        items = node_ops.map_missing_nodes(names)
        return {"items": items, "count": len(items)}

    ctx.register_capability(
        "nodes.map", cap_map,
        title="缺失节点映射", kind="inventory", admin_only=True, scope="local",
        description="按本地节点目录精确映射缺失节点类名（不猜测）")
    ctx.register_capability(
        "nodes.install", cap_install, title="安装自定义节点", kind="action",
        admin_only=True, scope="local",
        description="经 Git 镜像克隆到 custom_nodes 并安装依赖；需要 confirm=true")
    ctx.register_capability(
        "nodes.update", cap_update, title="更新自定义节点", kind="action",
        admin_only=True, scope="local",
        description="git fetch 并快进到上游；需要 confirm=true 且 ComfyUI 未运行")
    ctx.register_capability(
        "nodes.rollback", cap_rollback, title="回滚自定义节点", kind="action",
        admin_only=True, scope="local",
        description="检出上一版本或指定 commit/tag；需要 confirm=true 且 ComfyUI 未运行")

    ctx.provide_service("node.manager", {
        "scan": lambda: node_ops.scan_nodes(facade=ctx.facade),
        "startup_diagnostics": lambda: node_ops.startup_diagnostics(facade=ctx.facade),
        "map_missing": lambda class_names: node_ops.map_missing_nodes(class_names),
        "check_comfy_running": lambda: bool(node_ops.check_comfy_running(facade=ctx.facade)),
    })
