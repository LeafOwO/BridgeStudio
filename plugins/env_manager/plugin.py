"""环境管理插件：体检、依赖安装、加速组件、快照回滚与可复现配方。"""
from __future__ import annotations

from pathlib import Path

from agentbridge import config, env_ops, env_snapshot, recipe
from agentbridge.output import CliError


def _bad(message: str, hint: str = "") -> CliError:
    return CliError("bad_param", message, hint=hint)


def setup(ctx):
    def setting(key: str, default=None):
        try:
            return ctx.settings.get(key, default)
        except Exception:  # noqa: BLE001 - 设置缺失按默认值
            return default

    def setting_saved() -> dict:
        try:
            return ctx.settings.describe()
        except Exception:  # noqa: BLE001
            return {}

    def require_admin():
        if ctx.current_role() != "admin" or not ctx.is_loopback():
            raise CliError(
                "forbidden",
                "仅本机管理员可访问环境管理。",
                hint="请从本机管理员的 Bridge Studio 会话打开此面板后重试。",
            )

    def _path_key(raw) -> str:
        try:
            return str(Path(str(raw)).resolve(strict=False)).casefold()
        except (OSError, ValueError):
            return str(raw).casefold()

    def _candidates(cfg: dict) -> list[dict]:
        return [dict(item) for item in env_ops.python_candidates(cfg)]

    def _match_candidate(raw: str | None, cfg: dict) -> str | None:
        text = str(raw or "").strip()
        if not text:
            return None
        existing = {
            _path_key(item["path"]): item["path"]
            for item in env_ops.python_candidates(cfg)
            if item.get("exists")
        }
        key = _path_key(text)
        if key not in existing:
            raise CliError(
                "bad_param",
                f"指定的 Python 不在可探测候选中：{Path(text).name or text}",
                hint="先读取体检接口返回的 pythons 列表，再从已存在的候选路径中选择。",
            )
        return existing[key]

    def _select_python(raw: str | None, cfg: dict) -> str:
        matched = _match_candidate(raw, cfg)
        if matched:
            return matched
        detected = env_ops.detect_python(ctx.facade, cfg)
        if not detected.get("ok"):
            raise CliError(
                "python_not_found",
                f"未找到可用的 Python 解释器：{detected.get('error') or '没有候选'}",
                hint="在设置页填写 comfy_python，或在 ComfyUI 目录创建 venv 后重试。",
            )
        return detected["path"]

    def _inspect_payload(python_override=None) -> dict:
        cfg = ctx.config()
        override = _match_candidate(python_override, cfg) if python_override else None
        env = env_ops.inspect_environment(ctx.facade, python=override, probe_torch=True)
        raw_manifest = setting("accelerator_manifest_url", "") or ""
        manifest_url = raw_manifest.strip() if isinstance(raw_manifest, str) and raw_manifest.strip() else None
        accelerators = env_ops.accelerator_candidates(
            env, manifest_url=manifest_url, facade=ctx.facade,
        )
        selected_path = str((env.get("python") or {}).get("path") or "")
        selected_key = _path_key(selected_path) if selected_path else ""
        pythons = []
        for item in _candidates(cfg):
            row = dict(item)
            row["selected"] = bool(selected_key and _path_key(item.get("path")) == selected_key)
            pythons.append(row)
        raw_index = setting("index_url", "") or ""
        raw_proxy = setting("proxy", "") or ""
        return {
            "inspect": env,
            "accelerators": accelerators,
            "pythons": pythons,
            "settings": {
                "index_url": raw_index if isinstance(raw_index, str) else "",
                "has_proxy": bool(isinstance(raw_proxy, str) and raw_proxy.strip()),
                "skip_dependency_prep": bool(setting("skip_dependency_prep", False)),
            },
        }

    def _allowed_keys(body, allowed: set, label: str = "请求体"):
        if not isinstance(body, dict):
            raise _bad(f"{label}必须是 JSON 对象")
        unknown = set(body) - allowed
        if unknown:
            raise _bad(f"{label}包含未知字段：" + ", ".join(sorted(unknown)[:5]))

    def _bool_field(body: dict, key: str, default: bool = False) -> bool:
        if key not in body:
            return default
        value = body.get(key)
        if type(value) is not bool:
            raise _bad(f"{key} 必须是布尔值 true/false")
        return value

    def _require_confirm(body: dict, action: str):
        if body.get("confirm") is not True:
            raise CliError(
                "bad_param",
                f"{action}需要 confirm: true",
                hint="在请求体中带 confirm: true 表示已确认执行该写操作。",
            )

    def _pick_id(source) -> str:
        if not isinstance(source, dict):
            return ""
        for key in ("id", "snapshot_id"):
            value = source.get(key)
            if isinstance(value, list) and value:
                value = value[0]
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    def _prepare_install(body: dict, *, require_confirm: bool = True) -> dict:
        allowed = {
            "confirm", "packages", "requirements_path", "action", "index_url",
            "proxy", "force", "pre", "no_deps", "upgrade", "allow_downgrade",
            "extra_args", "python",
        }
        _allowed_keys(body, allowed)
        if require_confirm:
            _require_confirm(body, "安装 Python 包")
        cfg = ctx.config()
        python_raw = body.get("python")
        if python_raw is not None and not isinstance(python_raw, str):
            raise _bad("python 必须是字符串")
        python_path = _select_python(python_raw, cfg)
        index_url = body.get("index_url") if "index_url" in body else (setting("index_url", "") or "")
        proxy = body.get("proxy") if "proxy" in body else (setting("proxy", "") or "")
        if index_url is not None and not isinstance(index_url, str):
            raise _bad("index_url 必须是字符串")
        if proxy is not None and not isinstance(proxy, str):
            raise _bad("proxy 必须是字符串")
        index_url = index_url.strip() if isinstance(index_url, str) else ""
        proxy = proxy.strip() if isinstance(proxy, str) else ""
        force = _bool_field(body, "force")
        pre = _bool_field(body, "pre")
        no_deps = _bool_field(body, "no_deps")
        upgrade = _bool_field(body, "upgrade")
        allow_downgrade = _bool_field(body, "allow_downgrade")
        extra_args = body.get("extra_args")
        if extra_args is not None and not isinstance(extra_args, list):
            raise _bad("extra_args 必须是字符串列表")
        action = body.get("action")
        if action is not None and action not in ("install", "install_missing"):
            raise _bad("action 只支持 install 或 install_missing")
        packages = body.get("packages")
        requirements_path = body.get("requirements_path")
        if requirements_path is not None and not isinstance(requirements_path, str):
            raise _bad("requirements_path 必须是字符串")
        if action == "install_missing":
            if packages is not None or requirements_path:
                raise _bad("action=install_missing 时不能再传 packages 或 requirements_path")
            inspected = env_ops.inspect_environment(ctx.facade, python=python_path, probe_torch=False)
            missing_specs = [
                str(item.get("spec") or "").strip()
                for item in inspected.get("missing_packages") or []
                if str(item.get("spec") or "").strip()
            ]
            if not missing_specs:
                raise CliError(
                    "nothing_to_install",
                    "体检未发现缺失的依赖包。",
                    hint="如果已安装包版本不符，请在包安装表单里显式填写包名规格并勾选确认后安装。",
                )
            mode = "packages"
            packages = missing_specs
        elif requirements_path is not None and str(requirements_path).strip():
            if packages is not None:
                raise _bad("packages 与 requirements_path 只能提供一个")
            requirements_path = str(requirements_path).strip()
            mode = "requirements"
        elif packages is not None:
            if not isinstance(packages, list) or not packages:
                raise _bad("packages 必须是非空字符串列表")
            if any(not isinstance(item, str) for item in packages):
                raise _bad("packages 只能包含字符串")
            mode = "packages"
        else:
            raise _bad("需要提供 packages 列表、requirements_path 或 action=install_missing")
        return {
            "mode": mode,
            "python": python_path,
            "packages": packages,
            "requirements_path": requirements_path,
            "index_url": index_url or None,
            "proxy": proxy or None,
            "force": force,
            "pre": pre,
            "no_deps": no_deps,
            "upgrade": upgrade,
            "allow_downgrade": allow_downgrade,
            "extra_args": extra_args,
        }

    def _execute_install(params: dict, handle=None) -> dict:
        if handle is not None:
            handle.update(detail="安装前自动创建环境快照…", progress=2)
        snapshot = env_snapshot.snapshot_for_auto(
            ctx.facade, "安装 Python 依赖前自动快照", handle=handle,
        )
        if handle is not None:
            handle.check_cancel()
        if params["mode"] == "requirements":
            result = env_ops.install_requirements(
                ctx.facade, params["python"], params["requirements_path"],
                index_url=params["index_url"], proxy=params["proxy"],
                handle=handle, allow_downgrade=params["allow_downgrade"],
            )
        else:
            result = env_ops.install_packages(
                ctx.facade, params["python"], params["packages"],
                index_url=params["index_url"], proxy=params["proxy"],
                force=params["force"], pre=params["pre"], no_deps=params["no_deps"],
                upgrade=params["upgrade"], allow_downgrade=params["allow_downgrade"],
                extra_args=params["extra_args"], handle=handle,
            )
        return {
            "snapshot_id": snapshot.get("id") if isinstance(snapshot, dict) else None,
            "result": result,
        }

    # ---- 只读路由 ----
    def inspect_route(query):
        require_admin()
        python_override = ""
        if isinstance(query, dict):
            raw = query.get("python")
            if isinstance(raw, list):
                raw = raw[0] if raw else ""
            if isinstance(raw, str):
                python_override = raw.strip()
        return _inspect_payload(python_override or None)

    def health_route(query):
        require_admin()
        flag = False
        if isinstance(query, dict):
            raw = query.get("include_network")
            if isinstance(raw, list):
                raw = raw[0] if raw else ""
            if isinstance(raw, str):
                flag = raw.strip().lower() in ("1", "true", "yes", "on")
        result = env_ops.health_check(ctx.facade, include_network=flag)
        skip_prep = bool(setting("skip_dependency_prep", False)) or bool(config.get("skip_dependency_prep"))
        result["skip_dependency_prep"] = skip_prep
        if skip_prep:
            result.setdefault("items", []).append({
                "id": "skip_dependency_prep",
                "label": "依赖准备",
                "status": "info",
                "message": "已启用跳过依赖准备：体检只提示问题，不会自动安装依赖，也不阻塞启动。",
                "action": "",
            })
        return result

    def snapshots_route(query):
        require_admin()
        sid = _pick_id(query if isinstance(query, dict) else {})
        rows = env_snapshot.list_snapshots()
        snapshot = env_snapshot.get_snapshot(sid) if sid else None
        return {"snapshots": rows, "snapshot": snapshot}

    def snapshots_compare_route(query, body=None):
        require_admin()
        if body is not None:
            if not isinstance(body, dict):
                raise _bad("请求体必须是 JSON 对象")
            if set(body) - {"id", "snapshot_id"}:
                raise _bad("对比请求只接受 id 或 snapshot_id")
        sid = _pick_id(body) or _pick_id(query if isinstance(query, dict) else {})
        if not sid:
            raise _bad("需要提供快照 id", hint="例如 {\"id\": \"20261228-120000-abcd1234\"}。")
        return env_snapshot.compare_snapshot(sid, facade=ctx.facade)

    def export_requirements_route(query, body=None):
        require_admin()
        source = body if isinstance(body, dict) else {}
        if source and set(source) - {"python"}:
            raise _bad("导出依赖只接受 python 字段")
        raw_python = source.get("python") if isinstance(source, dict) and "python" in source else None
        if raw_python is not None and not isinstance(raw_python, str):
            raise _bad("python 必须是字符串")
        if not isinstance(raw_python, str) or not raw_python.strip():
            raw_python = ""
            if isinstance(query, dict):
                value = query.get("python")
                if isinstance(value, list):
                    value = value[0] if value else ""
                if isinstance(value, str):
                    raw_python = value.strip()
        python_path = _select_python(raw_python or None, ctx.config())
        return env_ops.export_requirements(ctx.facade, python_path)

    # ---- 写路由 ----
    def install_route(query, body):
        require_admin()
        if not isinstance(body, dict):
            raise _bad("请求体必须是 JSON 对象")
        params = _prepare_install(body, require_confirm=True)
        subtitle = ("requirements.txt 安装" if params["mode"] == "requirements"
                    else f"安装 {len(params['packages'])} 个包")
        task = ctx.run_task(
            "安装 Python 依赖",
            lambda handle: _execute_install(params, handle),
            subtitle=subtitle,
            meta={"action": "install_packages", "mode": params["mode"],
                  "package_count": 0 if params["mode"] == "requirements" else len(params["packages"])},
        )
        return task

    def uninstall_route(query, body):
        require_admin()
        if not isinstance(body, dict):
            raise _bad("请求体必须是 JSON 对象")
        _allowed_keys(body, {"confirm", "packages", "names", "python"})
        _require_confirm(body, "卸载 Python 包")
        names = body.get("packages") if body.get("packages") is not None else body.get("names")
        if not isinstance(names, list) or not names:
            raise _bad("卸载参数 packages 必须是非空包名列表")
        if any(not isinstance(item, str) for item in names):
            raise _bad("包名必须是字符串")
        raw_python = body.get("python")
        if raw_python is not None and not isinstance(raw_python, str):
            raise _bad("python 必须是字符串")
        python_path = _select_python(raw_python, ctx.config())

        def work(handle):
            handle.update(detail="卸载前自动创建环境快照…", progress=2)
            snapshot = env_snapshot.snapshot_for_auto(
                ctx.facade, "卸载 Python 包前自动快照", handle=handle,
            )
            handle.check_cancel()
            result = env_ops.uninstall_packages(ctx.facade, python_path, names, handle=handle)
            return {
                "snapshot_id": snapshot.get("id") if isinstance(snapshot, dict) else None,
                "result": result,
            }

        return ctx.run_task(
            "卸载 Python 包", work, subtitle=f"卸载 {len(names)} 个包",
            meta={"action": "uninstall_packages", "package_count": len(names)},
        )

    def snapshots_create_route(query, body):
        require_admin()
        if body is None:
            body = {}
        _allowed_keys(body, {"note"})
        note = body.get("note", "")
        if not isinstance(note, str) or len(note) > 500:
            raise _bad("note 必须是不超过 500 字的字符串")
        return env_snapshot.create_snapshot(facade=ctx.facade, note=note, auto=False)

    def snapshots_restore_route(query, body):
        require_admin()
        if not isinstance(body, dict):
            raise _bad("请求体必须是 JSON 对象")
        _allowed_keys(body, {"confirm", "id", "snapshot_id", "scope"})
        _require_confirm(body, "恢复环境快照")
        scope = body.get("scope", "all")
        if scope not in ("all", "comfy", "nodes", "packages"):
            raise _bad("无效的快照恢复范围")
        sid = _pick_id(body)
        if not sid:
            raise _bad("需要提供快照 id")
        env_snapshot.get_snapshot(sid)
        probe = env_ops.probe_comfy(ctx.config(), timeout=1.5)
        if probe.get("online"):
            raise CliError(
                "comfy_running",
                "请先停止 ComfyUI 再恢复环境",
                hint="关闭正在运行的 ComfyUI 进程后重试；恢复前会自动创建当前环境的安全快照。",
            )

        def work(handle):
            return env_snapshot.restore_snapshot(
                sid, confirm=True, facade=ctx.facade, handle=handle, scope=scope,
            )

        return ctx.run_task(
            "恢复环境快照", work, subtitle=f"快照 {sid}",
            meta={"action": "restore_snapshot", "snapshot_id": sid, "scope": scope},
        )

    def snapshots_delete_route(query, body):
        require_admin()
        if not isinstance(body, dict):
            raise _bad("请求体必须是 JSON 对象")
        _allowed_keys(body, {"confirm", "id", "snapshot_id"})
        _require_confirm(body, "删除快照")
        sid = _pick_id(body)
        if not sid:
            raise _bad("需要提供快照 id")
        return env_snapshot.delete_snapshot(sid, confirm=True)

    def start_args_route(query, body):
        require_admin()
        if not isinstance(body, dict):
            raise _bad("请求体必须是 JSON 对象")
        _allowed_keys(body, {"confirm", "args"})
        _require_confirm(body, "写入启动参数")
        args = body.get("args")
        if not isinstance(args, list):
            raise _bad("args 必须是字符串列表")
        return env_ops.record_start_args(args)

    def recipe_export_route(query, body=None):
        require_admin()
        source: dict = {}
        if isinstance(query, dict):
            source.update(query)
        if isinstance(body, dict):
            if set(body) - {"include_models", "include_hashes"}:
                raise _bad("配方导出只接受 include_models 与 include_hashes")
            source.update(body)

        def flag(key: str, default: bool) -> bool:
            if key not in source:
                return default
            value = source[key]
            if isinstance(value, list):
                value = value[0] if value else ""
            if isinstance(value, bool):
                return value
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "on")
            return default

        rec = recipe.export_recipe(
            facade=ctx.facade,
            include_models=flag("include_models", True),
            include_hashes=flag("include_hashes", False),
        )
        saved = setting_saved()
        if saved.get("saved") and isinstance(saved.get("values"), dict):
            if "skip_dependency_prep" in saved["values"]:
                try:
                    rec["launch"]["skip_dependency_prep"] = bool(saved["values"]["skip_dependency_prep"])
                except Exception:  # noqa: BLE001
                    pass
        return rec

    def recipe_import_route(query, body):
        require_admin()
        if not isinstance(body, dict):
            raise _bad("请求体必须是 JSON 对象")
        _allowed_keys(body, {"confirm", "recipe", "allow_downgrade"})
        _require_confirm(body, "应用配方")
        data = body.get("recipe")
        if not isinstance(data, dict):
            raise _bad("recipe 必须是 JSON 对象")
        allow_downgrade = _bool_field(body, "allow_downgrade", False)
        validated = recipe.validate_recipe(data)

        def work(handle):
            return recipe.apply_recipe(
                validated, confirm=True, facade=ctx.facade,
                handle=handle, allow_downgrade=allow_downgrade,
            )

        return ctx.run_task(
            "应用环境配方", work, subtitle="按步骤同步环境",
            meta={"action": "apply_recipe",
                  "node_count": len(validated["custom_nodes"]),
                  "model_count": len(validated["models"])},
        )

    # ---- 能力（供其它插件与 CLI 调用） ----
    def cap_inspect(payload=None):
        payload = payload if isinstance(payload, dict) else {}
        python = payload.get("python")
        if python is not None and not isinstance(python, str):
            raise _bad("python 必须是字符串")
        return _inspect_payload((python or "").strip() or None)

    ctx.register_capability(
        "env.inspect", cap_inspect,
        title="环境体检", kind="inventory", scope="local", admin_only=True,
        description="只读体检 Python、依赖、GPU，并返回加速组件兼容性",
    )

    def cap_health(payload=None):
        payload = payload if isinstance(payload, dict) else {}
        return env_ops.health_check(
            ctx.facade, include_network=bool(payload.get("include_network")),
        )

    ctx.register_capability(
        "env.health", cap_health,
        title="环境健康卡片", kind="inventory", scope="local", admin_only=True,
        description="只读汇总配置、目录、Python、磁盘、GPU、工作流、LoRA 与更新状态",
    )

    def cap_snapshot_create(payload=None):
        payload = payload if isinstance(payload, dict) else {}
        note = payload.get("note", "")
        if not isinstance(note, str):
            raise _bad("note 必须是字符串")
        return env_snapshot.create_snapshot(facade=ctx.facade, note=note, auto=False)

    ctx.register_capability(
        "env.snapshot_create", cap_snapshot_create,
        title="创建环境快照", kind="action", scope="local", admin_only=True,
        description="采集 ComfyUI 核心、自定义节点与 Python 包版本元数据",
    )

    def cap_package_install(payload=None):
        payload = payload if isinstance(payload, dict) else {}
        params = _prepare_install(payload, require_confirm=True)
        return _execute_install(params, None)

    ctx.register_capability(
        "env.package_install", cap_package_install,
        title="安装 Python 包", kind="action", scope="local", admin_only=True,
        description="安装依赖（需 confirm:true，默认拒绝降级）",
    )

    # ---- 路由注册 ----
    ctx.register_route("GET", "/api/env_manager/inspect", inspect_route)
    ctx.register_route("GET", "/api/env_manager/health", health_route)
    ctx.register_route("GET", "/api/env_manager/snapshots", snapshots_route)

    snapshots_compare_route.local_browser_only = False
    ctx.register_route("POST", "/api/env_manager/snapshots/create", snapshots_create_route)
    snapshots_create_route.local_browser_only = True
    ctx.register_route("GET", "/api/env_manager/snapshots/compare", snapshots_compare_route)
    ctx.register_route("POST", "/api/env_manager/snapshots/compare", snapshots_compare_route)
    ctx.register_route("POST", "/api/env_manager/snapshots/restore", snapshots_restore_route)
    snapshots_restore_route.local_browser_only = True
    ctx.register_route("POST", "/api/env_manager/snapshots/delete", snapshots_delete_route)
    snapshots_delete_route.local_browser_only = True

    install_route.local_browser_only = True
    ctx.register_route("POST", "/api/env_manager/packages/install", install_route)
    uninstall_route.local_browser_only = True
    ctx.register_route("POST", "/api/env_manager/packages/uninstall", uninstall_route)
    ctx.register_route("POST", "/api/env_manager/uninstall", uninstall_route)

    ctx.register_route("POST", "/api/env_manager/export-requirements", export_requirements_route)
    ctx.register_route("POST", "/api/env_manager/packages/export-requirements", export_requirements_route)
    ctx.register_route("POST", "/api/env_manager/recipe/export", recipe_export_route)
    ctx.register_route("GET", "/api/env_manager/recipe/export", recipe_export_route)
    recipe_import_route.local_browser_only = True
    ctx.register_route("POST", "/api/env_manager/recipe/import", recipe_import_route)

    start_args_route.local_browser_only = True
    ctx.register_route("POST", "/api/env_manager/start-args", start_args_route)

    ctx.register_static("/plugin/env_manager", "static")
    ctx.register_panel({"id": "env_manager", "title": "环境管理", "icon": "⚙", "order": 35})

    ctx.provide_service("env.manager", {
        "inspect": lambda python=None: _inspect_payload(python),
        "health_check": lambda include_network=False: env_ops.health_check(
            ctx.facade, include_network=bool(include_network)),
        "create_snapshot": lambda note="": env_snapshot.create_snapshot(
            facade=ctx.facade, note=note, auto=False),
        "list_snapshots": env_snapshot.list_snapshots,
        "get_snapshot": env_snapshot.get_snapshot,
        "compare_snapshot": lambda snapshot_id: env_snapshot.compare_snapshot(
            snapshot_id, facade=ctx.facade),
        "restore_snapshot": lambda snapshot_id, confirm=False: env_snapshot.restore_snapshot(
            snapshot_id, confirm=confirm, facade=ctx.facade),
        "delete_snapshot": lambda snapshot_id, confirm=False: env_snapshot.delete_snapshot(
            snapshot_id, confirm=confirm),
        "package_versions": lambda python, handle=None: env_ops.package_versions(
            ctx.facade, python, handle=handle),
        "export_requirements": lambda python, handle=None: env_ops.export_requirements(
            ctx.facade, python, handle=handle),
        "install_packages": lambda python, packages, **kwargs: env_ops.install_packages(
            ctx.facade, python, packages, **kwargs),
        "install_requirements": lambda python, req_path, **kwargs: env_ops.install_requirements(
            ctx.facade, python, req_path, **kwargs),
        "accelerator_candidates": lambda env_info, manifest_url=None: env_ops.accelerator_candidates(
            env_info, manifest_url=manifest_url, facade=ctx.facade),
        "export_recipe": lambda **kwargs: recipe.export_recipe(facade=ctx.facade, **kwargs),
        "apply_recipe": lambda data, **kwargs: recipe.apply_recipe(
            data, facade=ctx.facade, **kwargs),
    })
