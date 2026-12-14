"""命令入口：自动发现插件、解析全局开关、统一错误出口。

`--human` 输出人话，默认输出 `{ok, data, error}` JSON；`--compact` 压成单行省 token；
`--config <file>` 换一份配置文件（后续读写都跟着换）。
"""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .output import CliError, configure_streams, emit_err, set_compact


# 旧版主命令必须归原插件所有，不能由按字母排序更靠前的扩展接管。
_COMMAND_OWNERS = {
    'wf': 'workflow', 'plugins': 'meta', 'config': 'meta', 'wait': 'run', 'run-wait': 'run',
    'up': 'status', 'free': 'status', 'cancel': 'queue', 'clear': 'queue', 'interrupt': 'queue',
    'nodes': 'comfy_nodes',
}


def _add_commands(ctx, root, sub, reserved):
    # 单插件全部注册成功后才合并。别名同样检查，失败不能留下半组命令。
    staging = argparse.ArgumentParser(prog=root.prog, add_help=False)
    staged = staging.add_subparsers(dest='_command')
    for register in ctx._commands:
        register(staged, staging)
    for name in staged.choices:
        owner = _COMMAND_OWNERS.get(name, name if name in reserved else ctx.plugin_id)
        if name in sub.choices or owner != ctx.plugin_id:
            raise ValueError(f'主命令冲突：{name}')
    sub.choices.update(staged.choices)
    # argparse 不提供合并帮助信息的公共接口；这里只合并顶层帮助条目。
    sub._choices_actions.extend(staged._choices_actions)


def build_parser() -> argparse.ArgumentParser:
    from . import plugins

    p = argparse.ArgumentParser(
        prog="comfyctl",
        description="agent-bridge：给本地 AI 用的 ComfyUI 接口层。默认输出 JSON。",
        epilog="业务命令全部来自 plugins/ 下的插件；删掉目录，命令就消失。",
    )
    p.add_argument("--version", action="version", version=f"agent-bridge {__version__}")

    sub = p.add_subparsers(dest="_command", required=True)
    loaded: list[str] = []
    contexts = plugins.discover()
    reserved = {ctx.plugin_id for ctx in contexts}
    for ctx in contexts:
        if not ctx._commands:
            continue
        try:
            _add_commands(ctx, p, sub, reserved)
            loaded.append(ctx.plugin_id)
        except (Exception, SystemExit) as exc:
            print(f"[plugins] {ctx.plugin_id} 注册命令失败: {exc}", file=sys.stderr)

    p.set_defaults(_modules=loaded)
    return p


def _extract_globals(argv: list[str]) -> tuple[list[str], bool, bool, str | None]:
    rest: list[str] = []
    human = False
    compact = False
    cfg: str | None = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--human":
            human = True
        elif a == "--compact":
            compact = True
        elif a == "--config" and i + 1 < len(argv):
            cfg = argv[i + 1]
            i += 1
        elif a.startswith("--config="):
            cfg = a.split("=", 1)[1]
        else:
            rest.append(a)
        i += 1
    return rest, human, compact, cfg


def _log_cli(level: str, msg: str, **extra) -> None:
    """把 CLI 调用写进开发者日志（dev_mode 关闭时 applog 自己会跳过）。"""
    try:
        from .services import applog

        applog.write(level, "cli", msg, **extra)
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    configure_streams()
    raw = list(sys.argv[1:] if argv is None else argv)
    rest, human, compact, cfg_path = _extract_globals(raw)

    if rest == ["--version"]:
        print(f"agent-bridge {__version__}")
        return 0

    if cfg_path:
        from . import config
        config.load(cfg_path)

    parser = build_parser()
    args = parser.parse_args(rest)
    args.human = human
    args.compact = compact
    set_compact(compact)

    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 2

    command = " ".join(a for a in rest[:2] if not a.startswith("-"))
    try:
        rc = handler(args)
        _log_cli("info", command or "(unknown)", rc=int(rc or 0))
        return int(rc or 0)
    except CliError as exc:
        _log_cli("warn", command or "(unknown)", code=exc.code, message=exc.message)
        return emit_err(exc, as_json=not human)
    except KeyboardInterrupt:
        print("\n已中断", file=sys.stderr)
        return 130
    except Exception as exc:
        _log_cli("error", command or "(unknown)", error=f"{type(exc).__name__}: {exc}")
        return emit_err(
            CliError(
                "internal_error",
                f"{type(exc).__name__}: {exc}",
                hint="这是框架内部错误；把这行输出连同复现命令贴给开发者。",
            ),
            as_json=not human,
        )


if __name__ == "__main__":
    raise SystemExit(main())
