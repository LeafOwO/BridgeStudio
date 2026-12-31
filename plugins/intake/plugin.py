"""intake 插件入口：11 条 CLI + 18 条 Web 路由 + 1 个静态目录 + 1 个导航面板。

业务逻辑全部在 `intake_core/api.py`（纯函数层，可脱离框架运行）；本文件只做：
argparse / query / body 的参数适配、CLI 输出（JSON / 人话）、错误转译与注册。

路径解析统一为 **CLI 参数 > 进程级 env > 默认**：

    INTAKE_VAULT / INTAKE_STATE / INTAKE_REGISTRY / INTAKE_SETTINGS

默认值惰性求值：`config.state_dir()` 调用即 mkdir，所以只有真正落到默认值时才碰它
（`api.state_dir()` 已经按这个约定实现）。HTTP 路由不接受这四个路径参数，
只按 env/默认解析——防止已认证的会话改库路径。
"""

from __future__ import annotations

import functools
import os
import threading
import time
from contextvars import copy_context
from pathlib import Path

from agentbridge import config as framework_config
from agentbridge.output import emit_ok

from .intake_core import api, availability, importer, libraries
from .intake_core.errors import CliError

_CTX = None
_prepared_state = None


def _prepare_state(state):
    global _prepared_state
    try:
        _prepared_state = api.ensure_state(state)
    except Exception as error:  # 仍允许使用显式 CLI 路径和可用的只读功能。
        _CTX.log(f"首启初始化失败：{type(error).__name__}: {error}")


def _call_in_instance(handler, *args, **kwargs):
    # 用同一份配置解析两个根，避免切换实例时一次导入跨越两个库。
    cfg = framework_config.load()
    state = api._as_path(os.environ.get("INTAKE_STATE")) or framework_config.state_root(cfg=cfg) / "intake"
    output = framework_config.path("output_dir", cfg=cfg) or Path.cwd() / "output"
    api._HOST_PATHS.set(api.InstancePaths(state, output, cfg["active_instance"]))
    if state != _prepared_state:
        with libraries._CROSS_LOCK:
            if state != _prepared_state:
                _prepare_state(state)
    return handler(*args, **kwargs)


def _in_instance(handler):
    @functools.wraps(handler)
    def wrapped(*args, **kwargs):
        # 继承宿主权限上下文，库路径和设置仅在本次调用内绑定。
        return copy_context().run(_call_in_instance, handler, *args, **kwargs)

    return wrapped


# --------------------------------------------------------------------------- #
# 路径解析：CLI > env > 默认（实现在 api，这里只做 argparse 适配）
# --------------------------------------------------------------------------- #

def _arg_path(args, name: str) -> Path | None:
    return api._as_path(getattr(args, name, None))


def _state_of(args=None) -> Path:
    return api.state_dir(_arg_path(args, "state"))


def _registry_path_of(state: Path, args=None) -> Path:
    return api.registry_path(state, _arg_path(args, "registry"))


def _settings_of(state: Path, args=None) -> tuple[dict, Path]:
    return api.load_settings(state, _arg_path(args, "settings"))


def _vault_of(args, settings: dict) -> Path:
    """CLI --vault > INTAKE_VAULT > settings.vault_root > 插件状态目录。"""
    return api.vault_of(_arg_path(args, "vault"), settings or {})


def _vault_or_none(args, settings: dict) -> Path | None:
    """只读命令的目标 vault：同 `_vault_of` 的优先级，但不存在时返回 None。

    scan / thumb 允许在没有 vault 的环境里只靠 cwd / output / uploads 工作；
    import / styles 这类必须落库的命令仍走 `_vault_of`（vault 缺失是配置错误）。
    """
    return api.vault_or_none(_arg_path(args, "vault"), settings or {})


# --------------------------------------------------------------------------- #
# CLI 公共件
# --------------------------------------------------------------------------- #

def _as_json(args) -> bool:
    """默认 JSON（框架约定）；`--json` 显式强制，`--human` 切人话。"""
    if getattr(args, "json", False):
        return True
    return not getattr(args, "human", False)


def _emit(args, data, human: str | None = None) -> int:
    emit_ok(data, human=human, as_json=_as_json(args))
    return 0


def _add_paths(parser, *, vault=True, state=True, registry=True, settings=True) -> None:
    if vault:
        parser.add_argument("--vault", default=None, help="vault 根目录（默认 INTAKE_VAULT / settings / 插件状态目录）")
    if state:
        parser.add_argument("--state", default=None, help="插件 state 目录（默认 INTAKE_STATE / config.state_dir('intake')）")
    if registry:
        parser.add_argument("--registry", default=None, help="库注册表文件（默认 INTAKE_REGISTRY / <state>/library-registry.json）")
    if settings:
        parser.add_argument("--settings", default=None, help="设置文件（默认 INTAKE_SETTINGS / <state>/settings.json）")


def _add_json(parser) -> None:
    parser.add_argument("--json", action="store_true", help="输出 JSON（默认）；与 --human 二选一")


def _register_legacy_opt(explicit, settings: dict) -> bool:
    """CLI 未给 `--register-legacy` 时读 settings.register_legacy（N4）。"""
    return bool(explicit) or api.truthy((settings or {}).get("register_legacy"))


def _libs_human(libs: list[dict]) -> str:
    if not libs:
        return "没有库：先 `intake init --vault <dir> --registry <file>`，或检查 vault 是否存在。"
    return "\n".join(
        f"{lib.get('id', '')}\t{lib.get('name', '')}\t{lib.get('type', '')}\t{lib.get('path', '')}"
        for lib in libs
    )


def _import_human(result: dict) -> str:
    lines = []
    asset = (result or {}).get('asset')
    if asset:
        lines.append(f"[OK] 统一资源库 #{asset['id']}" + ('（复用原图）' if asset['duplicate'] else ''))
    for item in (result or {}).get("results", []):
        target = item.get("target", "?")
        if item.get('legacy_status') == 'disabled':
            lines.append(f"[OK] {target} 已入库，未开启兼容导出")
            continue
        if item.get('indexed'):
            target = f"{target} 兼容导出"
        if item.get("ok"):
            if item.get("duplicate"):
                lines.append(f"[DUP] {target} {item.get('message', '与库中已有内容完全一致，已跳过')}".rstrip())
                continue
            extra = "skipped" if item.get("skipped") else item.get("path", "")
            lines.append(f"[OK] {target} {extra}".rstrip())
        else:
            lines.append(f"[FAIL] {target} {item.get('error', '')}".rstrip())
    return "\n".join(lines) or "没有可导入的目标。"


def _log_import_failure(state: Path, source, targets, error: BaseException) -> None:
    """源解析阶段的失败也落一行 `<state>/imports.jsonl`（F4：每次调用都有一行）。

    审计旁路：任何异常都吞掉，绝不让“记日志失败”盖过原本的导入错误。
    """
    try:
        importer._append_import_log(
            Path(state),
            {
                "source": str(source or ""),
                "targets": [str(item) for item in (targets or [])],
                "ok": False,
                "error": importer._error_text(error),
                "results": [],
            },
        )
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
# CLI 实现
# --------------------------------------------------------------------------- #

def _cmd_init(args) -> int:
    vault = _arg_path(args, "vault")
    registry = _arg_path(args, "registry")
    if vault is None or registry is None:
        raise CliError("bad_param", "init 需要 --vault 与 --registry。", hint="示例：intake init --vault <vault 目录> --registry <注册表文件>。")
    libs = libraries.seed_registry(registry, vault)
    payload = {"vault": str(Path(vault)), "libraries": [str(lib.get("id") or "") for lib in libs]}
    return _emit(args, payload, human=f"已初始化 vault：{vault}（{len(libs)} 个库）")


def _cmd_libs(args) -> int:
    state = _state_of(args)
    settings, _settings_path = _settings_of(state, args)
    data = api.libraries_data(
        state=state,
        vault=_arg_path(args, "vault"),
        registry=_registry_path_of(state, args),
        settings=settings,
        brief=False,
    )
    if data.get("hint") == "vault_not_found":
        human = "vault 不存在：用 --vault 或 INTAKE_VAULT 指定后重试。"
    else:
        human = _libs_human(data.get("libraries") or [])
    return _emit(args, data, human=human)


def _cmd_scan(args) -> int:
    state = _state_of(args)
    settings, _settings_path = _settings_of(state, args)
    vault = _vault_or_none(args, settings)  # 先定目标 vault，源解析不再自己读 env/settings
    src = _cli_source(_arg_path(args, "image"), state, vault)
    meta = api.scan_source(src, state, token="")
    human = (
        f"来源 {meta.get('source', 'none')} | 正向 {len(str(meta.get('positive') or ''))} 字"
        f" | {len(meta.get('groups') or [])} 组"
    )
    return _emit(args, meta, human=human)


def _cmd_import(args) -> int:
    state = _state_of(args)
    settings, _settings_path = _settings_of(state, args)
    # 目标 vault 必须在读源图**之前**定下来：否则 --vault 被源解析忽略，
    # settings.vault_root / INTAKE_VAULT 会把图从别的 vault 读进来再写进 --vault。
    vault = _vault_of(args, settings)
    registry = _registry_path_of(state, args)
    libs = libraries.load_registry(registry, vault)
    targets = api.parse_targets(args.to, [lib.get("id") for lib in libs])
    if not targets:
        raise CliError(
            "bad_param",
            "--to 至少要给一个目标（prompt / style / 库 id）。",
            hint="示例：--to prompt,style 或 --to moss-719。",
        )
    try:
        src = _cli_source(_arg_path(args, "image"), state, vault)
    except CliError as error:
        if error.code in ("image_missing", "path_denied"):
            _log_import_failure(state, getattr(args, "image", ""), targets, error)
        raise
    allow_duplicate = bool(getattr(args, "allow_duplicate", False))
    allow_cross = allow_duplicate or not api.truthy(settings.get("cross_library_dedupe", True))
    result = api.import_from(
        src,
        targets,
        state=state,
        vault=vault,
        registry=registry,
        settings=settings,
        slug=str(getattr(args, "slug", "") or ""),
        register_legacy=_register_legacy_opt(getattr(args, "register_legacy", False), settings),
        cross_libs=libs,
        allow_cross=allow_cross,
    )
    return _emit(args, result, human=_import_human(result))


def _cmd_styles(args) -> int:
    state = _state_of(args)
    settings, _settings_path = _settings_of(state, args)
    data = api.styles(
        q=str(getattr(args, "q", "") or ""),
        limit=getattr(args, "limit", 100),
        token="",
        cap=None,
        state=state,
        vault=_arg_path(args, "vault"),
        registry=_registry_path_of(state, args),
        settings=settings,
    )
    if data.get("hint") == "vault_not_found":
        human = "vault 不存在：没有可浏览的画风。"
    else:
        human = f"{len(data.get('items') or [])} 条画风档案。"
    return _emit(args, data, human=human)


def _cmd_dedupe(args) -> int:
    state = _state_of(args)
    settings, _settings_path = _settings_of(state, args)
    data = api.dedupe(
        state=state,
        vault=_arg_path(args, "vault"),
        registry=_registry_path_of(state, args),
        settings=settings,
    )
    if data.get("hint") == "vault_not_found":
        human = "vault 不存在：没有可去重的画风档案。"
    elif not data.get("dup_groups"):
        human = (
            f"没有重复画风（扫描 {data.get('total', 0)} 条，"
            f"{data.get('skipped', 0)} 条无 LoRA）。"
        )
    else:
        human = (
            f"{data.get('dup_groups', 0)} 组重复，共 {data.get('dup_items', 0)} 条"
            f"（扫描 {data.get('total', 0)} 条，{data.get('skipped', 0)} 条无 LoRA 跳过）。"
        )
    return _emit(args, data, human=human)


def _cmd_prompts(args) -> int:
    state = _state_of(args)
    settings, _settings_path = _settings_of(state, args)
    registry = _registry_path_of(state, args)
    vault = _vault_of(args, settings)
    libs = libraries.load_registry(registry, vault)
    wanted = str(getattr(args, "lib", "") or "").strip()
    lib = api.pick_prompt_lib(libs, wanted)
    if lib is None:
        if wanted:
            raise CliError("not_found", f"没有这个提示词库：{wanted}", hint="先 `intake libs` 看库 id。")
        return _emit(args, {"items": [], "total": 0}, human="没有启用中的 prompt-json 库。")

    entries = api.read_prompt_entries(lib)
    q = str(getattr(args, "q", "") or "").strip().casefold()
    if q:
        entries = [
            entry for entry in entries
            if q in entry["p"].casefold() or q in entry["n"].casefold()
        ]
    total = len(entries)
    offset = max(0, api.int_value(getattr(args, "offset", 0), 0))
    limit = max(1, api.int_value(getattr(args, "limit", 50), 50))
    page = entries[offset:offset + limit]
    payload = {"items": page, "total": total}
    return _emit(args, payload, human=f"{len(page)} / {total} 条提示词（库 {lib.get('id', '')}）。")


def _cmd_thumb(args) -> int:
    state = _state_of(args)
    settings, _settings_path = _settings_of(state, args)
    vault = _vault_or_none(args, settings)
    src = _cli_source(_arg_path(args, "image"), state, vault)
    payload = api.make_thumb_payload(src, state)
    return _emit(args, payload, human=f"{payload['path']}（{payload['bytes']} B）")


def _cmd_viewer(args) -> int:
    state = _state_of(args)
    settings, _settings_path = _settings_of(state, args)
    exe = _arg_path(args, "viewer_exe") or api._as_path(settings.get("viewer_exe"))
    data = api.viewer_open(exe) if getattr(args, "open", False) else api.viewer_status(exe)
    if data.get("running"):
        human = f"查看器在跑：{data.get('url')}"
    elif data.get("error") == "viewer_not_found":
        human = "没有找到查看器：用 --viewer-exe 指定，或在 settings.json 里写 viewer_exe。"
    else:
        human = f"查看器没起来：{data.get('message') or data.get('error') or '未知原因'}"
    return _emit(args, data, human=human)


def _cmd_backfill(args) -> int:
    state = _state_of(args)
    settings, _settings_path = _settings_of(state, args)
    vault = _vault_of(args, settings)
    result = importer.backfill(vault, state)
    human = (
        f"style-index.json：{result.get('converted', 0)} 条转换"
        f"，{result.get('skipped', 0)} 条跳过，{result.get('conflicts', 0)} 条冲突。"
    )
    return _emit(args, result, human=human)


def _cmd_clipmap(args) -> int:
    """旧画风档案补写 `intake-clip-map`：默认只预览，`--apply` 才落盘。"""
    state = _state_of(args)
    settings, _settings_path = _settings_of(state, args)
    vault = _vault_of(args, settings)
    registry_path = _registry_path_of(state, args)
    registered = libraries.load_registry(registry_path, vault)
    dirs = [
        Path(str(lib.get("path") or ""))
        for lib in registered
        if str(lib.get("type") or "") == "style-md"
        and lib.get("enabled") is not False
        and lib.get("broken") is not True
        and str(lib.get("path") or "")
    ]
    result = libraries.backfill_clip_maps(dirs, dry_run=not bool(getattr(args, "apply", False)))
    skipped = result.get("skipped") or {}
    detail = "、".join(f"{key} {value}" for key, value in sorted(skipped.items())) or "无"
    human = (
        f"{'预览' if result.get('dry_run') else '写入'}：{result.get('written', 0)} 个档案"
        f"补写 CLIP 映射，跳过（{detail}）。"
    )
    return _emit(args, result, human=human)


# --------------------------------------------------------------------------- #
# CLI 源解析（cwd 优先；HTTP 不这样解析，见 api.resolve_allowed_path）
# --------------------------------------------------------------------------- #

def _cli_source(raw, state: Path, vault: Path | None) -> Path:
    """CLI 图片参数：先按 cwd 解析；不是文件再按 vault / output / uploads 根解析。"""
    if raw is not None and Path(raw).is_file():
        return Path(raw)
    if raw is not None:
        try:
            return api.resolve_allowed_path(str(raw), state, vault)
        except CliError as error:
            if error.code not in ("image_missing", "path_denied"):
                raise
    raise CliError(
        "image_missing",
        f"图片不存在：{raw}",
        hint="确认路径存在，或给 vault / output / uploads 内的相对路径；文件需是 png / jpg / webp。",
    )


# --------------------------------------------------------------------------- #
# Web 路由（薄包装：解析 query/body → api.* → 原样返回）
# --------------------------------------------------------------------------- #

def _q(query, key: str, default: str = "") -> str:
    values = (query or {}).get(key) or []
    return str(values[0]) if values else default


def _api_libraries(query, body=None) -> dict:
    """GET 列表（?full=1 带路径）；POST 走库管理 action（add/update/remove/set_default）。"""
    action = str((body or {}).get("action") or "").strip() if isinstance(body, dict) else ""
    if action:
        _require_settings_write()
    elif _q(query, "full") not in ("", "0", "false", "no", "off", "否"):
        # 带绝对路径的完整清单只给可写账号；只读仍可拿精简清单
        if _CTX is not None and not _CTX.can_write():
            raise CliError("forbidden", "只读账号不能查看库路径")
    return api.libraries(query, body)


def _with_lora_status(result, references) -> dict:
    if not references:
        return result
    inventory = _load_loras()
    result["lora_checked"] = inventory is not None
    if inventory is not None:
        _, names = inventory
        missing = [name for key, name in references.items() if key not in names]
        result["missing_loras"] = missing
        if missing:
            result.setdefault("warnings", []).append("本地缺少 LoRA：" + "、".join(missing))
    return result


def _api_scan(query, body) -> dict:
    meta = api.scan(body, token=_q(query, "t"))
    if not meta.get("ok"):
        return meta
    if isinstance(body, dict) and body.get("gallery") is True:
        from agentbridge.media_meta import split_gallery_loras
        meta["loras"] = availability._active_loras(meta)
        split_gallery_loras(meta)
        references = availability.active_lora_names({"all_loras": meta["loras"]})
    else:
        references = availability.active_lora_names(meta)
    return _with_lora_status(meta, references)


def _api_import(query, body) -> dict:
    result = api.import_images(body)
    references = result.pop("lora_references", {})
    return _with_lora_status(result, references)


def _api_styles(query) -> dict:
    return api.styles(
        q=_q(query, "q"),
        limit=_q(query, "limit", "100"),
        token=_q(query, "t"),
    )


_INVENTORY_TTL = 60.0


def _cached_inventory(load):
    """每种清单独立加锁，图库和入库扫描无需等待底模清单。"""
    lock = threading.Lock()
    expires = 0.0
    cached_instance = None
    result = None

    def get():
        nonlocal expires, cached_instance, result
        with lock:
            instance = api._HOST_PATHS.get().instance_id
            if cached_instance == instance and time.monotonic() < expires:
                return result
            # 慢导入期间可能已切换实例。当前实例的清单不能用于核对上一个实例。
            if framework_config.get("active_instance") != instance:
                return None
            try:
                found = load()
            except Exception as exc:  # 入库可能已写入档案，清单异常只记录并跳过核对。
                if _CTX is not None:
                    _CTX.log(f"资源清单读取失败，已跳过核对（{load.__name__} / {type(exc).__name__}）")
                found = None
            if framework_config.get("active_instance") != instance:
                return None
            result = found
            cached_instance = instance
            expires = time.monotonic() + _INVENTORY_TTL
            return result

    return get


@_cached_inventory
def _load_loras():
    from agentbridge.services import lora as lora_svc

    items = lora_svc.scan_loras(with_meta=False, source="auto")
    # 空清单也可能表示管理器不可用。仅在有有效条目时判断缺失。
    names = frozenset(row["norm"] for row in availability.lora_entries(items))
    return (items, names) if names else None


@_cached_inventory
def _load_models():
    from agentbridge.services import models as model_svc

    found = model_svc.inventory()
    return found if isinstance(found, dict) and found.get("folders") else None


def _api_style_check(query) -> dict:
    """`GET /api/intake/style-check?file=<md>&path=<相对路径>`：画风引用是否本机可用。"""
    ctx = _CTX
    if ctx is not None and hasattr(ctx, "can_write") and not ctx.can_write():
        raise CliError("forbidden", "只读账号不能执行画风资源检查。")
    file = _q(query, "file")
    path = _q(query, "path")
    inventory = _load_loras()
    loras = inventory[0] if inventory else None
    models = _load_models()
    return api.style_check(file, path, local_loras=loras, local_models=models)


def _api_dedupe(query, body) -> dict:
    """`POST /api/intake/dedupe`：按 LoRA 签名分组，只返回重复组（不改库；会按需生成缩略图缓存）。"""
    return api.dedupe()


def _api_prompts(query) -> dict:
    return api.prompts(
        lib=_q(query, "lib"),
        q=_q(query, "q"),
        limit=_q(query, "limit", "50"),
        offset=_q(query, "offset", "0"),
    )


def _api_thumb(query):
    return api.thumb(_q(query, "h"))


def _api_pin(query, body) -> dict:
    return api.pin(body)


def _require_settings_write() -> None:
    if _CTX is not None and not _CTX.can_write():
        raise CliError("forbidden", "只读账号不能修改存储设置")
    if _CTX is not None and not _CTX.is_loopback():
        raise CliError("forbidden", "存储设置只允许本机修改")


def _api_settings(query, body) -> dict:
    if _CTX is not None and not _CTX.can_write():
        raise CliError("forbidden", "只读账号不能查看存储设置")
    return api.settings_data()


def _api_settings_post(query, body) -> dict:
    _require_settings_write()
    patch = body.get("settings") if isinstance(body.get("settings"), dict) else body
    if not isinstance(patch, dict) or not patch:
        raise CliError("bad_param", "缺少 settings")
    return api.update_settings(patch)


def _api_edit(query, body) -> dict:
    """`{file, patch:{title?,trigger?,pinned?,note?}}` → 只改目标行。"""
    return api.edit(body)


def _api_export(query):
    """`?kind=md|json|image&path=` → `(200, headers, bytes)` 附件下载。"""
    if _CTX is not None and not _CTX.can_write():
        raise CliError("forbidden", "只读账号不能导出文件。")
    if _CTX is not None and not _CTX.is_loopback():
        raise CliError("forbidden", "导出只允许本机操作。")
    return api.export(_q(query, "kind"), _q(query, "path"))


def _api_gallery(query) -> dict:
    return api.gallery(
        limit=_q(query, "limit", "100"),
        offset=_q(query, "offset", "0"),
        token=_q(query, "t"),
    )


def _api_file(query):
    """`?path=`（gallery 的 items[].path）→ `(200, {"Content-Type": ...}, bytes)`。"""
    return api.file(_q(query, "path"))


def _api_push_node(query, body) -> dict:
    """`POST /api/intake/push-node`：把面板内容推到 ComfyUI 的 ImageMetaInspector 节点。

    纯转发（不写库）：ComfyUI 收到后广播 websocket，由节点前端填字段。
    ComfyUI 地址取 config.json 的 `comfy_url`（默认 127.0.0.1:8188）。
    """
    ctx = _CTX
    if ctx is not None and hasattr(ctx, "can_write") and not ctx.can_write():
        raise CliError("forbidden", "只读账号不能把内容推到 ComfyUI 节点。")
    from .intake_core import node_push

    comfy_url = str(framework_config.load().get("comfy_url") or "http://127.0.0.1:8188")
    return node_push.push_to_node(body, comfy_url)


# --------------------------------------------------------------------------- #
# 注册
# --------------------------------------------------------------------------- #

def _register_commands(ctx) -> None:
    def register(sub, root):
        parser = sub.add_parser(
            "intake",
            help="画风档案库：元数据解析 / 一键入库 / 画风与提示词浏览",
            description="画风档案库工作台：解析 ComfyUI/A1111 元数据，导入 prompt-json / style-md，浏览并复制。",
        )
        commands = parser.add_subparsers(
            dest="intake_cmd",
            required=True,
            metavar="{init,libs,scan,import,styles,dedupe,prompts,thumb,viewer,backfill,clipmap}",
        )

        def bind(child, name):
            child.set_defaults(handler=_run, intake_cmd=name)
            return child

        init = bind(commands.add_parser("init", help="创建 vault 目录树与注册表"), "init")
        init.add_argument("--vault", required=True, help="vault 根目录")
        init.add_argument("--registry", required=True, help="注册表文件落点")
        _add_json(init)

        libs = bind(commands.add_parser("libs", help="列出注册表里的库"), "libs")
        _add_paths(libs)
        _add_json(libs)

        scan = bind(commands.add_parser("scan", help="解析图片元数据并生成缩略图"), "scan")
        scan.add_argument("image", help="图片路径")
        _add_paths(scan)
        _add_json(scan)

        imp = bind(commands.add_parser("import", help="把图片导入 prompt / style 库"), "import")
        imp.add_argument("image", help="图片路径")
        imp.add_argument("--to", required=True, help="目标库：prompt[,style] 或注册表库 id（可多个）")
        imp.add_argument("--slug", default="", help="style-md 文件名里的 slug")
        imp.add_argument("--allow-duplicate", action="store_true", help="允许跨库重复录入（默认跨库去重）")
        imp.add_argument("--register-legacy", action="store_true", help="导入后重跑旧总览脚本")
        _add_paths(imp)
        _add_json(imp)

        styles = bind(commands.add_parser("styles", help="列出画风档案（含复制串与缩略图）"), "styles")
        styles.add_argument("--q", default="", help="关键字过滤")
        styles.add_argument("--limit", type=int, default=100, help="最多返回条数（默认 100）")
        _add_paths(styles)
        _add_json(styles)

        dedupe = bind(commands.add_parser("dedupe", help="按 LoRA 签名列出重复画风"), "dedupe")
        _add_paths(dedupe)
        _add_json(dedupe)

        prompts = bind(commands.add_parser("prompts", help="列出提示词库条目"), "prompts")
        prompts.add_argument("--lib", default="", help="prompt-json 库 id（默认第一个）")
        prompts.add_argument("--q", default="", help="关键字过滤")
        prompts.add_argument("--limit", type=int, default=50, help="每页条数（默认 50）")
        prompts.add_argument("--offset", type=int, default=0, help="偏移（默认 0）")
        _add_paths(prompts)
        _add_json(prompts)

        thumb = bind(commands.add_parser("thumb", help="生成并返回缩略图信息"), "thumb")
        thumb.add_argument("image", help="图片路径")
        _add_paths(thumb, registry=False)
        _add_json(thumb)

        viewer = bind(commands.add_parser("viewer", help="查看器状态 / 启动"), "viewer")
        action = viewer.add_mutually_exclusive_group(required=True)
        action.add_argument("--status", action="store_true", help="只看状态（不启动）")
        action.add_argument("--open", action="store_true", help="启动查看器")
        viewer.add_argument("--viewer-exe", default=None, help="查看器可执行文件（只校验存在，不限扩展名）")
        _add_paths(viewer, vault=False, registry=False)
        _add_json(viewer)

        backfill = bind(commands.add_parser("backfill", help="旧样图映射 → style-index.json"), "backfill")
        _add_paths(backfill, registry=False)
        _add_json(backfill)

        clipmap = bind(commands.add_parser(
            "clipmap", help="旧画风档案补写 CLIP 逐行映射（缺省只预览）"), "clipmap")
        clipmap.add_argument("--apply", action="store_true", help="实际写入（默认只预览）")
        _add_paths(clipmap)
        _add_json(clipmap)

    ctx.register_command(register)


_COMMANDS = {
    "init": _cmd_init,
    "libs": _cmd_libs,
    "scan": _cmd_scan,
    "import": _cmd_import,
    "styles": _cmd_styles,
    "dedupe": _cmd_dedupe,
    "prompts": _cmd_prompts,
    "thumb": _cmd_thumb,
    "viewer": _cmd_viewer,
    "backfill": _cmd_backfill,
    "clipmap": _cmd_clipmap,
}


@_in_instance
def _run(args) -> int:
    command = str(getattr(args, "intake_cmd", "") or "")
    handler = _COMMANDS.get(command)
    if handler is None:
        raise CliError("usage_error", f"未知子命令：{command}")
    return int(handler(args) or 0)


def _require_local_admin() -> None:
    ctx = _CTX
    if ctx is None:
        raise CliError("forbidden", "仅本机管理员可访问画风档案库。")
    role = ctx.current_role() if hasattr(ctx, "current_role") else None
    if role != "admin":
        raise CliError("forbidden", "仅本机管理员可访问画风档案库。")
    if not ctx.can_write():
        raise CliError("forbidden", "只读账号不能访问画风档案库。")
    if not ctx.is_loopback():
        raise CliError("forbidden", "画风档案库仅允许本机访问。")


def _local_route(handler):
    handler = _in_instance(handler)

    @functools.wraps(handler)
    def wrapped(*args, **kwargs):
        _require_local_admin()
        return handler(*args, **kwargs)

    wrapped.local_browser_only = True
    return wrapped


def _register_routes(ctx) -> None:
    from . import prompt_cards
    prompt_cards.register(ctx, _local_route, _in_instance)
    api.resources.routes(ctx, local_route=_local_route, scoped=_in_instance)
    ctx.register_route("GET", "/api/intake/libraries", _local_route(_api_libraries))
    ctx.register_route("POST", "/api/intake/libraries", _local_route(_api_libraries))
    ctx.register_route("POST", "/api/intake/scan", _local_route(_api_scan))
    ctx.register_route("POST", "/api/intake/import", _local_route(_api_import))
    ctx.register_route("GET", "/api/intake/styles", _local_route(_api_styles))
    ctx.register_route("GET", "/api/intake/style-check", _local_route(_api_style_check))
    ctx.register_route("POST", "/api/intake/dedupe", _local_route(_api_dedupe))
    ctx.register_route("GET", "/api/intake/prompts", _local_route(_api_prompts))
    ctx.register_route("GET", "/api/intake/thumb", _local_route(_api_thumb))
    ctx.register_route("POST", "/api/intake/pin", _local_route(_api_pin))
    ctx.register_route("POST", "/api/intake/edit", _local_route(_api_edit))
    ctx.register_route("GET", "/api/intake/export", _local_route(_api_export))
    ctx.register_route("GET", "/api/intake/gallery", _local_route(_api_gallery))
    ctx.register_route("GET", "/api/intake/file", _local_route(_api_file))
    ctx.register_route("POST", "/api/intake/push-node", _local_route(_api_push_node))
    ctx.register_route("GET", "/api/intake/settings", _local_route(_api_settings))
    ctx.register_route("POST", "/api/intake/settings", _local_route(_api_settings_post))


def setup(ctx):
    """首启建 state 四件套（vault 探测成功才种库），再挂 11 CLI + 18 route + 1 static + 1 panel。

    初始化失败不让插件加载失败：日志留原因，命令与路由照常注册，调用时再报具体错误。
    """
    global _CTX
    _CTX = ctx
    _prepare_state(api.state_dir())

    _register_commands(ctx)
    _register_routes(ctx)
    ctx.register_static("/plugin/intake", "static")
    # 导航面板：id 必须等于 plugin_id，URL 由框架固定为 /plugin/<id>/（plugins.py:245-275）
    ctx.register_panel({"id": "intake", "title": "画风档案库", "icon": "▣", "order": 20})
    if hasattr(ctx, "register_capability"):
        from .capabilities import register_capabilities

        register_capabilities(ctx, _in_instance)
