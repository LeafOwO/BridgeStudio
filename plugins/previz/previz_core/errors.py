"""统一错误类型与 HTTP 状态映射。"""
from __future__ import annotations

import json

STATUS_BY_CODE = {
    "bad_param": 400,
    "bad_file": 400,
    "confirmation_required": 400,
    "forbidden": 403,
    "path_denied": 403,
    "not_found": 404,
    "conflict": 409,
    "too_large": 413,
    "storage_error": 500,
    "internal_error": 500,
    "browser_unavailable": 503,
    "render_failed": 502,
    "write_failed": 500,
}

CONTENT_TYPE = "application/json; charset=utf-8"


class PrevizError(Exception):
    def __init__(self, code: str, message: str, hint: str = "", status: int | None = None):
        super().__init__(message)
        self.code = str(code or "internal_error")
        self.message = str(message or "")
        self.hint = str(hint or "")
        self.status = int(status) if status is not None else STATUS_BY_CODE.get(self.code, 400)


def json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=False, allow_nan=False).encode("utf-8")


def respond_data(data, status: int = 200):
    return status, {"Content-Type": CONTENT_TYPE}, json_bytes({"ok": True, "data": data, "error": None})


def respond_error(code: str, message: str, hint: str = "", status: int | None = None):
    status = int(status) if status is not None else STATUS_BY_CODE.get(code, 400)
    return status, {"Content-Type": CONTENT_TYPE}, json_bytes({
        "ok": False, "data": None,
        "error": {"code": str(code), "message": str(message), "hint": str(hint)},
    })
