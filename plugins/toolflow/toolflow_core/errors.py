"""toolflow 插件的共享错误/常量。"""

from __future__ import annotations

from agentbridge.output import CliError, E_BAD_PARAM, E_NOT_FOUND, E_WF_INVALID

E_UNSUPPORTED = "unsupported"
E_BLOCKED = "blocked"
E_CONFLICT = "conflict"

__all__ = [
    "CliError",
    "E_BAD_PARAM",
    "E_NOT_FOUND",
    "E_WF_INVALID",
    "E_UNSUPPORTED",
    "E_BLOCKED",
    "E_CONFLICT",
]
