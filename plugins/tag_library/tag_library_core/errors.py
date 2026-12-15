"""统一错误类型与 HTTP 状态映射。"""
from __future__ import annotations

STATUS_BY_CODE = {
    "bad_param": 400,
    "unsupported_db": 400,
    "bad_file": 400,
    "confirmation_required": 400,
    "forbidden": 403,
    "read_only": 403,
    "path_denied": 403,
    "not_found": 404,
    "busy": 409,
    "limit_exceeded": 413,
    "extractor_unavailable": 503,
    "extractor_failed": 502,
    "write_failed": 500,
    "internal_error": 500,
}


class TagLibraryError(Exception):
    def __init__(self, code: str, message: str, status: int | None = None, hint: str = ""):
        super().__init__(message)
        self.code = str(code or "internal_error")
        self.message = str(message or "")
        self.status = int(status) if status is not None else STATUS_BY_CODE.get(self.code, 400)
        self.hint = str(hint or "")


import json as _json

CONTENT_TYPE = "application/json; charset=utf-8"


def json_bytes(obj) -> bytes:
    return _json.dumps(obj, ensure_ascii=False, sort_keys=False, allow_nan=False).encode("utf-8")


def respond_data(data, status: int = 200):
    body = json_bytes({"ok": True, "data": data, "error": None})
    return status, {"Content-Type": CONTENT_TYPE}, body


def respond_error(code: str, message: str, hint: str = "", status: int = 400):
    body = json_bytes({"ok": False, "data": None, "error": {
        "code": str(code), "message": str(message), "hint": str(hint)}})
    return status, {"Content-Type": CONTENT_TYPE}, body
