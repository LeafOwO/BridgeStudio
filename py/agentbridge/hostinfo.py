"""本机只读硬件信息（复用 status 插件的采样实现，不新增依赖）。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from . import config

_module = None


def _metrics_module():
    global _module
    if _module is not None:
        return _module
    path = Path(config.ROOT) / "plugins" / "status" / "metrics.py"
    spec = importlib.util.spec_from_file_location("agentbridge_status_metrics", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载本机指标采样模块")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _module = module
    return module


def system_metrics() -> dict:
    return _metrics_module().read()
