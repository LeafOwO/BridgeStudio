"""ComfyUI-Image-Meta-Inspector —— 导入图片即解析元数据、分类，输出提示词与 LoRA 串。"""

import logging
import threading
import time

from . import nodes as _nodes
from .nodes import NODE_CLASS_MAPPINGS, NODE_DISPLAY_NAME_MAPPINGS, register_routes

__version__ = _nodes.NODE_VERSION

try:
    register_routes()
except Exception as exc:  # 路由挂了也不能拖垮节点本身
    logging.getLogger(__name__).warning("[ImageMetaInspector] 路由注册失败：%s", exc)


def _deferred_register_routes() -> None:
    """ComfyUI 在 PromptServer.instance 创建前 import 自定义节点。

    首次 register_routes() 拿不到 instance 时，后台线程等实例就绪再注册；
    nodes.register_routes() 自带 existing 检查，重复调用安全。
    """
    for _ in range(600):
        try:
            from server import PromptServer  # pyright: ignore[reportMissingImports]

            if getattr(PromptServer, "instance", None) is not None:
                register_routes()
                return
        except Exception:
            pass
        time.sleep(0.2)


if not _nodes._ROUTES_REGISTERED:
    threading.Thread(target=_deferred_register_routes, daemon=True, name="imi-route-register").start()

WEB_DIRECTORY = "./web"

__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]
