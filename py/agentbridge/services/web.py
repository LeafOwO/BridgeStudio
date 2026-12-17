"""Web 面板启动器（把 web/server.py 当作模块加载）。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from .. import config


def register(sub, root):
    p = sub.add_parser("web", help="启动 Web 面板（手机可访问）")
    p.add_argument("--host", help="监听地址，默认取 config.web_host")
    p.add_argument("--port", type=int, help="端口，默认取 config.web_port")
    p.add_argument("--open", action="store_true", help="启动后自动用默认浏览器打开带令牌的地址")
    p.add_argument("--tray", action="store_true", help="在 Windows 通知区域添加托盘图标（后台运行时提供打开面板/退出入口）")
    p.set_defaults(handler=run)


def _load_server():
    fp = Path(config.load()["_root"]) / "web" / "server.py"
    if not fp.exists():
        raise SystemExit(f"找不到 {fp}")
    spec = importlib.util.spec_from_file_location("agentbridge_web", fp)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["agentbridge_web"] = mod
    spec.loader.exec_module(mod)
    return mod


def run(args) -> int:
    mod = _load_server()
    return mod.main(args.host, args.port, open_browser=bool(getattr(args, "open", False)),
                    tray=bool(getattr(args, "tray", False)))
