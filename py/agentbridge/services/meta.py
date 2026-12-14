"""插件与配置的自省命令：plugins list / errors / dir、config。

`config` 只展示解析后的结果（路径已展开），`--show` 才附带原始配置。
"""

from __future__ import annotations

from pathlib import Path

from .. import __version__, config, plugins
from ..output import emit_ok


def register(sub, root):
    p = sub.add_parser("plugins", help="列出已加载插件和加载失败原因")
    sp = p.add_subparsers(dest="plugins_action", required=True)
    a = sp.add_parser("list", help="已加载的插件")
    a.set_defaults(handler=run_list)
    b = sp.add_parser("errors", help="加载失败的插件")
    b.set_defaults(handler=run_errors)
    c = sp.add_parser("dir", help="插件目录路径")
    c.set_defaults(handler=run_dir)

    e = sub.add_parser("config", help="显示生效中的配置（路径已解析）")
    e.add_argument("--show", action="store_true", help="附带原始配置内容")
    e.set_defaults(handler=run_config)


def _print(items, lines, as_json: bool):
    if as_json:
        emit_ok(items, as_json=True)
    else:
        print("\n".join(lines))


def run_list(args) -> int:
    items = plugins.summary()
    lines = [
        f"{i['id']:<18} v{i['version']:<8} 命令 {i['commands']} / 路由 {i['routes']}  {i['name']}"
        for i in items
    ] or ["（没有插件）"]
    errs = plugins.errors()
    if errs:
        lines.append(f"\n{len(errs)} 个插件加载失败，用 `comfyctl plugins errors` 看原因")
    _print({"count": len(items), "plugins": items, "errors": errs}, lines, not args.human)
    return 0


def run_errors(args) -> int:
    errs = plugins.errors()
    lines = [f"{e['dir']}: {e['error']}" for e in errs] or ["（没有失败的插件）"]
    _print({"count": len(errs), "errors": errs}, lines, not args.human)
    return 0


def run_dir(args) -> int:
    d = plugins.plugins_root()
    _print({"path": str(d)}, [str(d)], not args.human)
    return 0


def run_config(args) -> int:
    cfg = config.load()
    resolved = {
        "comfy_dir": str(config.path("comfy_dir") or ""),
        "comfy_url": cfg.get("comfy_url"),
        "output_dir": str(config.output_dir()),
        "input_dir": str(config.input_dir()),
        "comfy_lora_dir": str(config.lora_dir()) if config.lora_dir() else None,
        "data_dir": str(config.data_root()),
        "state_dir": str(config.state_dir()),
        "skill_dirs": [str(p) for p in config.skill_dirs()],
        "web": f"{cfg.get('web_host')}:{cfg.get('web_port')}",
        "default_workflow": cfg.get("default_workflow") or "",
        "workflows_dir": str(Path(cfg.get("_root") or config.ROOT) / "workflows"),
        "config_path": cfg.get("_config_path"),
        "root": cfg.get("_root"),
        "version": __version__,
    }
    if args.show:
        resolved["raw"] = {k: v for k, v in cfg.items() if not k.startswith("_")}
    lines = [f"{k:<15} {v}" for k, v in resolved.items() if k != "raw"]
    _print(resolved, lines, not args.human)
    return 0


def public_config() -> dict:
    """能力用的配置投影：去掉 token / users / 内部键。"""
    cfg = config.load()
    return {k: v for k, v in cfg.items()
            if not str(k).startswith("_") and k not in ("token", "users")}
