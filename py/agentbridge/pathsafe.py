"""路径包含性校验：所有"用户可指定路径"的入口都走这里。

三个坑必须一起防：

1. `str.startswith` 前缀判断会把 `output_bak/` 当成 `output/` 的子目录；
2. Windows 默认不区分目录名大小写；
3. 相对路径里的 `..` 必须先 resolve 再比较，否则 `a/../../etc` 能越界。

`Path.is_relative_to` 在 3.9+ 才有，本项目的部署基线是 3.9，所以直接用。
"""

from __future__ import annotations

import os
from pathlib import Path


def _norm(p: Path) -> Path:
    """绝对化 + 解掉符号链接；不存在的路径也能算（strict=False）。"""
    try:
        return Path(os.path.realpath(str(p)))
    except OSError:  # pragma: no cover - 极端路径
        return Path(os.path.abspath(str(p)))


def resolve_within(root: Path | str, raw: str | Path) -> Path | None:
    """把 `raw` 解析成绝对路径；只要最终落点不在 `root` 内就返回 None。

    `raw` 是相对路径时按 `root` 解析 —— 这正是 Web 路由要的行为。
    """
    root_n = _norm(Path(root))
    cand = Path(str(raw))
    if not cand.is_absolute():
        cand = root_n / cand
    target = _norm(cand)
    try:
        if target == root_n or target.is_relative_to(root_n):
            return target
    except ValueError:  # pragma: no cover - 不同盘符
        return None
    return None


def is_within(root: Path | str, target: Path | str) -> bool:
    return resolve_within(root, target) is not None
