"""发送前的渲染与校验（插件 / 独立适配器共用）。

- `render_entry()`：替换 `[CHARACTER]`，按 slot_seed 确定性解析 `{{slot}}`。
- `validate_prompt()`：EMPTY / PLACEHOLDER / BAD_ASPECT / TOO_LONG 统一在这里抛。

角色和槽位选择都在服务端完成；客户端只传选择项，不传正文。
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from .errors import (
    E_BAD_ASPECT,
    E_BAD_TEXT,
    E_EMPTY,
    E_PLACEHOLDER,
    E_TOO_LONG,
    TerminalCoreError,
)

MAX_TEXT = 200_000

_CHARACTER = re.compile(r"\[CHARACTER\]")
_SLOT = re.compile(r"\{\{\s*([A-Za-z0-9_.\-]{1,64})\s*\}\}")


def _pick(slot_name: str, candidates: list[str], seed: int) -> str:
    """确定性选择：sha256(seed:slot) % len，跨进程 / 跨平台一致。"""
    digest = hashlib.sha256(f"{int(seed)}:{slot_name}".encode("utf-8")).hexdigest()
    idx = int(digest[:16], 16) % len(candidates)
    return candidates[idx]


def render_entry(
    text: str,
    slots: dict | None,
    character: str = "",
    slot_seed: int = 0,
    slot_profile: str = "default",
) -> str:
    """渲染一条正文。

    缺 profile / 缺槽位 / 候选为空时抛 PLACEHOLDER（由服务端拒绝提交）；
    `character` 为空时保留 `[CHARACTER]`，交给 `validate_prompt()` 拦截。
    """
    if not isinstance(text, str):
        raise TerminalCoreError(E_BAD_TEXT, "正文必须是字符串")

    profiles: dict = {}
    if isinstance(slots, dict):
        raw_profiles = slots.get("profiles")
        if isinstance(raw_profiles, dict):
            profiles = raw_profiles

    def repl(match: re.Match) -> str:
        name = match.group(1)
        profile = profiles.get(slot_profile)
        if not isinstance(profile, dict):
            raise TerminalCoreError(
                E_PLACEHOLDER,
                f"槽位配置不存在：{slot_profile}",
            )
        raw = profile.get(name)
        if not isinstance(raw, list):
            raise TerminalCoreError(E_PLACEHOLDER, f"缺少槽位：{name}（profile={slot_profile}）")
        candidates = [c for c in raw if isinstance(c, str) and c.strip()]
        if not candidates:
            raise TerminalCoreError(E_PLACEHOLDER, f"槽位 {name} 没有可用候选")
        return _pick(name, candidates, slot_seed)

    out = _SLOT.sub(repl, text)

    char = (character or "").strip() if isinstance(character, str) else ""
    if char:
        out = _CHARACTER.sub(char, out)
    return out


def validate_prompt(text: str, aspect: Any = None, aspects: Any = None) -> bool:
    """共享校验。成功返回 True，失败抛 TerminalCoreError。"""
    if not isinstance(text, str):
        raise TerminalCoreError(E_BAD_TEXT, "正文必须是字符串")
    stripped = text.strip()
    if not stripped:
        raise TerminalCoreError(E_EMPTY, "正文为空")
    if len(text) > MAX_TEXT:
        raise TerminalCoreError(
            E_TOO_LONG,
            f"正文过长：{len(text)} 字符（上限 {MAX_TEXT}）",
        )
    if "{{" in text or "}}" in text or _CHARACTER.search(text):
        raise TerminalCoreError(E_PLACEHOLDER, "正文仍有占位符（{{slot}} 或 [CHARACTER]）")
    if aspect is not None and aspects is not None:
        allowed = [str(a) for a in aspects]
        if str(aspect) not in allowed:
            raise TerminalCoreError(E_BAD_ASPECT, f"画幅不在允许列表：{aspect}")
    return True
