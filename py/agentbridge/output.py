"""输出契约。三个字段冻结：ok / data / error。

调用方（AI 或脚本）只依赖这三个字段。错误必须带 `code`（给程序判）和
`hint`（给 AI 的下一步动作）。错误码只增不改。
"""

from __future__ import annotations

import json
import sys
from typing import Any

# Error codes (append-only)
E_COMFY_DOWN = "comfy_down"
E_COMFY_TIMEOUT = "comfy_timeout"
E_COMFY_HTTP = "comfy_http_error"
E_WF_NOT_FOUND = "workflow_not_found"
E_WF_INVALID = "workflow_invalid"
E_BAD_PARAM = "bad_param"
E_IMAGE_MISSING = "image_missing"
E_NOT_FOUND = "not_found"
E_PATH_DENIED = "path_denied"
E_USAGE = "usage_error"
E_INTERNAL = "internal_error"
E_EXECUTION_FAILED = "execution_failed"
E_INTERRUPTED = "task_interrupted"
E_VALIDATION = "workflow_validation_failed"
E_UPLOAD_FAILED = "upload_failed"
E_TOO_LARGE = "too_large"

HINTS = {
    E_COMFY_DOWN: "ComfyUI 没在跑。先 `comfyctl status` 确认地址，再 `comfyctl up`（需要 config.json 配 comfy_start_bat），或手动启动后 30 秒重试。",
    E_COMFY_TIMEOUT: "等待超时。先 `comfyctl queue` 看是不是排在别人后面；大模型可以调大 --timeout。",
    E_COMFY_HTTP: "ComfyUI 拒绝了请求，通常是参数类型不对或模型名不存在。用 `comfyctl wf show <id>` 核对字段和可选值。",
    E_WF_NOT_FOUND: "工作流没注册。`comfyctl wf list` 看现有 id，或用 `comfyctl setup import` 导入。",
    E_WF_INVALID: "工作流描述文件不合法。检查 workflows/<id>.json 的必填键（id / api_file / fields）。",
    E_BAD_PARAM: "参数名或取值不对。用 `comfyctl wf show <id>` 看 fields[].key 和可选值。",
    E_IMAGE_MISSING: "执行结束了但没有图片：图里很可能没有 SaveImage / PreviewImage / SaveImageKJ / SaveVideo 等输出节点，或输出文件尚未落盘。",
    E_NOT_FOUND: "目标不存在。先确认路径 / id 拼写，再用对应的 list 命令看现有哪些。",
    E_PATH_DENIED: "路径越界：只允许操作 ComfyUI 输出目录内的文件。",
    E_USAGE: "命令行参数用法错误，看 `--help`。",
    E_INTERNAL: "框架内部错误；把这行输出连同复现命令贴给开发者。",
    E_EXECUTION_FAILED: "节点执行时抛异常。看 error.data.failure 里的 node_id / type / message（这是 ComfyUI 自己的报错，不是命令行参数问题）。",
    E_INTERRUPTED: "任务在跑的过程中被中断（手动 cancel、ComfyUI 重启、或显存不足被杀）。重新提交即可。",
    E_VALIDATION: "工作流和当前 ComfyUI 装的东西对不上。按 errors[] 里的 node / input 改，或先补装缺的节点包。",
    E_UPLOAD_FAILED: "图片上传到 ComfyUI input 目录失败。确认文件存在、格式是图片、ComfyUI 在跑。",
    E_TOO_LARGE: "输出文件超过预览接口的大小上限，无法通过预览面板读取；请直接到输出目录或图库查看。",
}


class CliError(Exception):
    def __init__(self, code: str, message: str, hint: str = "", data: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint or HINTS.get(code, "")
        self.data = data


_INDENT: int | None = 2


def set_compact(on: bool) -> None:
    """--compact：单行 JSON，省 token。"""
    global _INDENT
    _INDENT = None if on else 2


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=_INDENT, default=str)


def emit_ok(data: Any, human: str | None = None, as_json: bool = True) -> None:
    if as_json:
        print(_dump({"ok": True, "data": data, "error": None}))
    else:
        print(human if human is not None else _dump(data))


def emit_err(err: CliError, as_json: bool = True) -> int:
    if as_json:
        print(
            _dump(
                {
                    "ok": False,
                    "data": err.data,
                    "error": {"code": err.code, "message": err.message, "hint": err.hint},
                }
            )
        )
    else:
        print(f"[{err.code}] {err.message}")
        if err.hint:
            print(f"  -> {err.hint}")
    return 1


def fail(code: str, message: str, hint: str = "", data: Any = None) -> None:
    raise CliError(code, message, hint, data)


def configure_streams() -> None:
    """Windows 控制台默认不是 UTF-8：强制 UTF-8，编码失败也不许崩。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
