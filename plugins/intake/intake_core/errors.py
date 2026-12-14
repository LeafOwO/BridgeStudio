"""intake_core 的异常与路径校验：框架类优先，独立运行时自带等价实现。

两个模块（`libraries` / `importer` / `api`）都从这里取 `CliError`，保证同一个
进程里只有**一个**异常类：

- 框架模式（`agentbridge` 可 import）：`CliError` 就是 `agentbridge.output.CliError`，
  `web/server.py` 的 `except CliError` 能捕到 → 业务错误转 4xx；
- 独立模式（没有 agentbridge）：本地等价类，字段 `code / message / hint / data`
  与框架一致，standalone 自己按 code 判状态码。

`resolve_within` 与 `agentbridge.pathsafe.resolve_within` 逐字同语义：
**越界返回 None，绝不抛异常**。`plugin.py` 的多根解析（uploads → vault → output）
依赖这个 None-continue 语义。
"""

from __future__ import annotations

import os
from pathlib import Path

try:  # 框架模式：py/ 已在 sys.path 上（框架加载插件时必然如此）
    from agentbridge.output import CliError  # type: ignore[assignment]

    HAS_FRAMEWORK = True
except Exception:  # noqa: BLE001 - 独立运行：等价本地类
    HAS_FRAMEWORK = False

    class CliError(Exception):  # type: ignore[no-redef]
        """与 `agentbridge.output.CliError` 同形状：code / message / hint / data。"""

        def __init__(self, code: str, message: str = "", hint: str = "", data=None):
            super().__init__(message or code)
            self.code = code
            self.message = message or code
            self.hint = hint
            self.data = data


try:  # 框架模式：直接用框架实现（realpath + is_relative_to）
    from agentbridge.pathsafe import resolve_within  # type: ignore[assignment]
except Exception:  # noqa: BLE001 - 独立运行：逐字同语义的本地实现
    def _norm(path) -> Path:
        """绝对化 + 解符号链接；不存在的路径也能算（strict=False）。"""
        try:
            return Path(os.path.realpath(str(path)))
        except OSError:  # pragma: no cover - 极端路径
            return Path(os.path.abspath(str(path)))

    def resolve_within(root: Path | str, raw: str | Path) -> Path | None:
        """`raw` 解析成绝对路径；落点不在 `root` 内返回 None（不抛）。

        相对路径按 `root` 展开——与框架 `pathsafe.resolve_within` 一致。
        """
        root_n = _norm(Path(root))
        candidate = Path(str(raw))
        if not candidate.is_absolute():
            candidate = root_n / candidate
        target = _norm(candidate)
        try:
            if target == root_n or target.is_relative_to(root_n):
                return target
        except ValueError:  # 不同盘符
            return None
        return None


__all__ = ["CliError", "HAS_FRAMEWORK", "resolve_within"]
