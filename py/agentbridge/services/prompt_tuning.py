"""可选衣橱微调。只锁定本进程已验证的 SFW 单抽值，不接受客户端提供的选项正文。"""
from __future__ import annotations

import json
import re
import secrets
import threading
import time

from ..output import CliError, E_BAD_PARAM, E_COMFY_HTTP

_snapshots = {}
_guard = threading.Lock()


def _safe_section(section):
    return (isinstance(section, dict) and isinstance(section.get("id"), str)
            and type(section.get("max_level")) is int and section["max_level"] == 0)


def fields(contract, options):
    limits = contract.get("weights")
    sections, available = contract.get("sections"), options.get("sections")
    if (contract.get("plugin") != "Comfyui-Anima-Wardrobe-V6"
            or not isinstance(limits, dict) or limits.get("min") != 0 or limits.get("max") != 3
            or not isinstance(options.get("weights_default"), dict)
            or not isinstance(sections, list) or not isinstance(available, list)):
        raise CliError(E_COMFY_HTTP, "该版本衣橱不支持微调，请关闭微调后重试")
    safe = {s["id"] for s in available if _safe_section(s)}
    labels = {}
    for section in sections:
        if not _safe_section(section) or section["id"] not in safe:
            continue
        rows = section.get("fields")
        if not isinstance(rows, list):
            continue
        for field in rows:
            if not isinstance(field, dict) or field.get("type") != "select":
                continue
            key, label = field.get("key"), field.get("lab")
            if (not isinstance(key, str) or not re.fullmatch("[a-z][a-z0-9_]{0,47}", key)
                    or key in ("role", "count", "n_canon") or not isinstance(label, str)):
                continue
            labels[key] = label[:48] or key
    if not 1 <= len(labels) <= 256:
        raise CliError(E_COMFY_HTTP, "没有兼容的 0 级微调字段，请关闭微调")
    return labels


def capture(target, labels, state):
    if not isinstance(state, dict):
        raise CliError(E_COMFY_HTTP, "衣橱没有返回字段状态，请关闭微调")
    values = {key: value for key in labels if isinstance(value := state.get(key), str)
              and value.strip() and len(value) <= 160 and not re.search(r"[\x00-\x1f<>]", value)}
    token = secrets.token_hex(16)
    with _guard:
        now = time.monotonic()
        for k in list(_snapshots):
            if _snapshots[k][0] <= now:
                del _snapshots[k]
        if len(_snapshots) >= 64:
            del _snapshots[next(iter(_snapshots))]
        _snapshots[token] = (now + 900, target, values)
    return dict(id=token, fields=[dict(key=k, label=v, value=values.get(k, "")) for k, v in labels.items()])


def prepare(target, labels, options):
    weights = options.get("weights", {})
    if (not isinstance(weights, dict) or len(weights) > 16
            or any(k not in labels or type(v) not in (float, int) or not 0 <= v <= 3
                   for k, v in weights.items())):
        raise CliError(E_BAD_PARAM, "请为最多 16 个可用字段设置 0 至 3 的权重")
    pinned = {}
    if "locks" in options:
        locks = options["locks"]
        keys = locks.get("fields") if isinstance(locks, dict) else None
        if (not isinstance(keys, list) or not 1 <= len(keys) <= 16
                or set(locks) != {"id", "fields"} or not isinstance(locks["id"], str)
                or any(not isinstance(k, str) or k not in labels or k in weights for k in keys)
                or len(set(keys)) != len(keys)):
            raise CliError(E_BAD_PARAM, "最多锁定 16 个有值的字段，锁定时请移除同字段的权重")
        with _guard:
            saved = _snapshots.get(locks["id"])
            if not saved or saved[0] <= time.monotonic() or saved[1] != target:
                raise CliError(E_BAD_PARAM, "锁定快照已过期或实例已变化，请清除锁定后重新单抽")
            if any(k not in saved[2] for k in keys):
                raise CliError(E_BAD_PARAM, "锁定的字段没有可复用值")
            pinned = {k: saved[2][k] for k in keys}
    # V6 的 lock_fields 只跳过抽取，不能回填旧值。使用选项权重并核验实际结果。
    knobs = dict(fields=weights, options={k: {v: 3} for k, v in pinned.items()})
    return json.dumps(knobs, ensure_ascii=False, allow_nan=False), pinned
