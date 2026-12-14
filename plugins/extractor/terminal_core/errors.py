"""共享错误类型。

核心不依赖 agentbridge：插件层把它翻译成 CliError / HTTP，独立层直接映射状态码。
错误码保持稳定（前端按 code 分支），http 只是建议值。
"""

from __future__ import annotations

from typing import Any

# 输入 / 渲染
E_EMPTY = "EMPTY"
E_PLACEHOLDER = "PLACEHOLDER"
E_BAD_ASPECT = "BAD_ASPECT"
E_TOO_LONG = "TOO_LONG"
E_BAD_TEXT = "BAD_TEXT"
E_BAD_PARAM = "BAD_PARAM"

# 数据 / 存储
E_NOT_FOUND = "NOT_FOUND"
E_LIBRARY_NOT_FOUND = "LIBRARY_NOT_FOUND"
E_ENTRY_NOT_FOUND = "ENTRY_NOT_FOUND"
E_BAD_IMPORT = "BAD_IMPORT"
E_LIMIT = "LIMIT_EXCEEDED"
E_DATA_CORRUPT = "DATA_CORRUPT"
E_SCHEMA = "SCHEMA_UNSUPPORTED"
E_WRITE_FAILED = "WRITE_FAILED"
E_LOCK_TIMEOUT = "LOCK_TIMEOUT"
E_READ_ONLY = "READ_ONLY"
E_BAD_PATH = "BAD_PATH"
E_CONFLICT = "CONFLICT"

_DEFAULT_HTTP = {
    E_EMPTY: 422,
    E_PLACEHOLDER: 422,
    E_BAD_ASPECT: 422,
    E_TOO_LONG: 413,
    E_BAD_TEXT: 400,
    E_BAD_PARAM: 400,
    E_NOT_FOUND: 404,
    E_LIBRARY_NOT_FOUND: 404,
    E_ENTRY_NOT_FOUND: 404,
    E_BAD_IMPORT: 400,
    E_LIMIT: 413,
    E_DATA_CORRUPT: 500,
    E_SCHEMA: 500,
    E_WRITE_FAILED: 500,
    E_LOCK_TIMEOUT: 503,
    E_READ_ONLY: 403,
    E_BAD_PATH: 400,
    E_CONFLICT: 409,
}


class TerminalCoreError(Exception):
    """带稳定 code 的领域错误。"""

    def __init__(self, code: str, message: str, http: int | None = None, data: Any = None):
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.http = int(http if http is not None else _DEFAULT_HTTP.get(self.code, 400))
        self.data = data

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "http": self.http, "data": self.data}

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"TerminalCoreError({self.code!r}, {self.message!r}, http={self.http})"
