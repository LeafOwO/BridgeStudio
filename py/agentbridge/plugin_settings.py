"""插件声明式设置（K-08）：manifest.settings schema 校验与隔离存储。

存储位置：`.state/plugin_settings/<plugin_id>.json`，不写入 config.json。
未保存的键返回 default；保存后通知已注册监听者（`ctx.settings.on_change`）。
"""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from . import config
from .output import CliError

TYPES = ("boolean", "string", "number", "select", "path", "text", "port")
_ALLOWED = {
    "id", "label", "type", "default", "description", "placeholder", "options",
    "min", "max", "step", "integer", "order", "required", "optional", "warning", "showWhen",
}
_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,40}\Z")
_PLAIN = re.compile(r"[\x00-\x1f\x7f<>]")

_lock = threading.RLock()
_listeners: dict[str, list] = {}


class SettingsSchemaError(ValueError):
    """manifest.settings 校验错误。"""


def _err(index: int, msg: str) -> SettingsSchemaError:
    return SettingsSchemaError(f"清单 settings[{index}] {msg}。示例："
                               '{"id": "timeout", "label": "超时（秒）", "type": "number", "default": 10}')


def _number(value) -> bool:
    return type(value) in (int, float)


def validate_schema(raw) -> list[dict] | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise SettingsSchemaError("清单 settings 必须是设置项数组")
    if len(raw) > 100:
        raise SettingsSchemaError("清单 settings 最多 100 项")
    out = []
    ids: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise _err(index, "必须是对象")
        unknown = set(item) - _ALLOWED
        if unknown:
            raise _err(index, "含未知字段：" + ", ".join(sorted(unknown)[:5]))
        pid = item.get("id")
        if not isinstance(pid, str) or not _ID_RE.match(pid):
            raise _err(index, "id 只能用小写字母、数字、下划线和连字符，且以字母开头")
        if pid in ids:
            raise _err(index, f"id 重复：{pid}")
        ids.add(pid)
        label = item.get("label")
        if not isinstance(label, str) or not label.strip() or len(label) > 60 or _PLAIN.search(label):
            raise _err(index, "label 必须是 1..60 字纯文本")
        typ = item.get("type")
        if typ not in TYPES:
            raise _err(index, "type 只能是 " + "/".join(TYPES))
        entry: dict = {"id": pid, "label": label.strip(), "type": typ}
        if typ == "select":
            options = item.get("options")
            if not isinstance(options, list) or not 1 <= len(options) <= 64:
                raise _err(index, "select 必须提供 1..64 个 options")
            norm_opts = []
            values = set()
            for opt in options:
                if isinstance(opt, str):
                    val, lab = opt, opt
                elif isinstance(opt, dict) and set(opt) <= {"value", "label"} and "value" in opt:
                    val, lab = opt.get("value"), opt.get("label", opt.get("value"))
                else:
                    raise _err(index, "options 项必须是字符串或 {value,label}")
                if not isinstance(val, str) or not val or len(val) > 128:
                    raise _err(index, "options.value 必须是非空字符串（≤128）")
                if not isinstance(lab, str) or not lab.strip() or len(lab) > 80 or _PLAIN.search(lab):
                    raise _err(index, "options.label 必须是 1..80 字纯文本")
                if val in values:
                    raise _err(index, f"options.value 重复：{val}")
                values.add(val)
                norm_opts.append({"value": val, "label": lab.strip()})
            entry["options"] = norm_opts
        elif "options" in item:
            raise _err(index, "只有 select 类型可以带 options")
        # 默认值
        default = item.get("default")
        if default is None and typ == "boolean":
            default = False
        if default is not None:
            _validate_value(entry, default, index, field="default")
            entry["default"] = default
        # 数值约束
        if typ in ("number", "port"):
            for bound in ("min", "max", "step"):
                val = item.get(bound)
                if val is None:
                    continue
                if not _number(val):
                    raise _err(index, f"{bound} 必须是数字")
                entry[bound] = val
            if "min" in entry and "max" in entry and entry["min"] > entry["max"]:
                raise _err(index, "min 不能大于 max")
            if "step" in entry and entry["step"] <= 0:
                raise _err(index, "step 必须大于 0")
            if item.get("integer") is True:
                entry["integer"] = True
            elif "integer" in item and item["integer"] is not False:
                raise _err(index, "integer 必须是布尔值")
            if typ == "port":
                entry.setdefault("min", 0)
                entry.setdefault("max", 65535)
                entry.setdefault("integer", True)
                if entry.get("default") is None:
                    entry["default"] = 0
        elif any(k in item for k in ("min", "max", "step", "integer")):
            raise _err(index, "只有 number/port 类型可以使用 min/max/step/integer")
        for key, limit in (("description", 300), ("placeholder", 120), ("warning", 300)):
            val = item.get(key)
            if val is None:
                continue
            if not isinstance(val, str) or len(val) > limit or _PLAIN.search(val):
                raise _err(index, f"{key} 必须是不超过 {limit} 字的纯文本")
            if val:
                entry[key] = val
        if "required" in item:
            if type(item["required"]) is not bool:
                raise _err(index, "required 必须是布尔值")
            if item["required"]:
                entry["required"] = True
        if "optional" in item:
            if type(item["optional"]) is not bool:
                raise _err(index, "optional 必须是布尔值")
            if item.get("required") is True and item["optional"]:
                raise _err(index, "required 与 optional 不能同时为 true")
            if item["optional"]:
                entry["optional"] = True
        if "order" in item:
            val = item["order"]
            if type(val) is not int or not 0 <= val <= 10000:
                raise _err(index, "order 必须是 0..10000 的整数")
            entry["order"] = val
        if "showWhen" in item:
            cond = item["showWhen"]
            if not isinstance(cond, dict) or set(cond) != {"field", "equals"}:
                raise _err(index, "showWhen 必须是 {field, equals}")
            field = cond.get("field")
            if not isinstance(field, str) or not _ID_RE.match(field) or field == pid:
                raise _err(index, "showWhen.field 必须是其他设置项 id")
            equals = cond.get("equals")
            if not isinstance(equals, (str, int, float, bool)) or (isinstance(equals, float) and not equals == equals):
                raise _err(index, "showWhen.equals 必须是字符串/数字/布尔值")
            entry["showWhen"] = {"field": field, "equals": equals}
        out.append(entry)
    # 二次检查 showWhen 引用与类型
    by_id = {e["id"]: e for e in out}
    for index, entry in enumerate(out):
        cond = entry.get("showWhen")
        if cond and cond["field"] not in by_id:
            raise _err(index, f"showWhen.field 引用了不存在的设置项：{cond['field']}")
    out.sort(key=lambda e: (e.get("order", 1000), e["id"]))
    return out


def _validate_value(entry: dict, value, index: int | None = 0, *, field: str = "value") -> None:
    typ = entry["type"]
    where = f"清单 settings[{index}]" if field == "default" else f"设置项 {entry['id']}"
    if typ == "boolean":
        if type(value) is not bool:
            raise _err(index, f"{field} 必须是布尔值") if field == "default" else _value_error(entry, "必须是布尔值")
    elif typ in ("string", "text", "path"):
        limit = 4000 if typ == "text" else (1024 if typ == "path" else 1024)
        if not isinstance(value, str) or len(value) > limit:
            if field == "default":
                raise _err(index, "default 必须是字符串")
            _value_error(entry, f"必须是字符串（≤{limit} 字）")
    elif typ == "select":
        values = {o["value"] for o in entry.get("options") or []}
        if not isinstance(value, str) or value not in values:
            if field == "default":
                raise _err(index, "default 必须是 options 中的值")
            _value_error(entry, "不在可选项内")
    elif typ in ("number", "port"):
        if not _number(value):
            if field == "default":
                raise _err(index, "default 必须是数字")
            _value_error(entry, "必须是数字")
        if entry.get("integer") and (type(value) is not int):
            if field == "default":
                raise _err(index, "default 必须是整数")
            _value_error(entry, "必须是整数")
        if "min" in entry and value < entry["min"]:
            if field == "default":
                raise _err(index, "default 小于 min")
            _value_error(entry, f"不能小于 {entry['min']}")
        if "max" in entry and value > entry["max"]:
            if field == "default":
                raise _err(index, "default 大于 max")
            _value_error(entry, f"不能大于 {entry['max']}")


def _value_error(entry: dict, msg: str):
    raise CliError("bad_param", f"设置项 {entry['id']} {msg}")


def defaults_of(schema: list[dict] | None) -> dict:
    out = {}
    for entry in schema or []:
        if "default" in entry:
            out[entry["id"]] = copy.deepcopy(entry["default"])
    return out


def _store_path(plugin_id: str) -> Path:
    if not isinstance(plugin_id, str) or not re.match(r"^[a-z0-9][a-z0-9_-]{0,40}\Z", plugin_id):
        raise CliError("bad_param", "插件 ID 不合法")
    return config.state_dir("plugin_settings") / f"{plugin_id}.json"


def _read_saved(plugin_id: str) -> tuple[dict, str]:
    path = _store_path(plugin_id)
    if not path.exists():
        return {}, ""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}, "设置文件损坏，已按默认值显示"
    if not isinstance(data, dict) or not isinstance(data.get("values"), dict):
        return {}, "设置文件格式不正确，已按默认值显示"
    return data["values"], ""


def _write_saved(plugin_id: str, values: dict) -> Path:
    path = _store_path(plugin_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"plugin": plugin_id, "values": values, "updated_at": time.time()},
                      fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return path


def effective_values(plugin_id: str, schema: list[dict] | None) -> dict:
    saved, _ = _read_saved(plugin_id)
    out = defaults_of(schema)
    known = {e["id"] for e in (schema or [])}
    for key, value in saved.items():
        if key in known:
            out[key] = value
    return out


def get(plugin_id: str, schema: list[dict] | None, key: str, default=None):
    return effective_values(plugin_id, schema).get(key, default)


def get_all(plugin_id: str, schema: list[dict] | None) -> dict:
    saved, error = _read_saved(plugin_id)
    out = defaults_of(schema)
    known = {e["id"] for e in (schema or [])}
    for key, value in saved.items():
        if key in known:
            out[key] = value
    return {"plugin": plugin_id, "schema": list(schema or []), "values": out,
            "saved": bool(saved), "error": error}


def set_values(plugin_id: str, schema: list[dict] | None, changes: dict) -> dict:
    if not isinstance(changes, dict) or not changes:
        raise CliError("bad_param", "缺少要保存的设置值")
    if not schema:
        raise CliError("bad_param", "插件没有声明 settings schema")
    by_id = {e["id"]: e for e in schema}
    saved, _ = _read_saved(plugin_id)
    merged = {k: v for k, v in saved.items() if k in by_id}
    # 以当前有效值（含默认）为底，确保 required 检查覆盖已有字段
    current = defaults_of(schema)
    current.update(merged)
    for key, value in changes.items():
        if key not in by_id:
            raise CliError("bad_param", f"未知设置项：{key}")
        entry = by_id[key]
        if value is None:
            if entry.get("required"):
                raise CliError("bad_param", f"必填项不能清空：{key}")
            current.pop(key, None)
            merged.pop(key, None)
            continue
        _validate_value(entry, value, field="value")
        current[key] = value
        merged[key] = value
    for entry in schema:
        if entry.get("required"):
            val = current.get(entry["id"])
            if val is None or (isinstance(val, str) and not val.strip()):
                raise CliError("bad_param", f"必填项未填写：{entry['id']}")
    _write_saved(plugin_id, merged)
    result = get_all(plugin_id, schema)
    _notify(plugin_id, result["values"])
    return result


def reset(plugin_id: str, schema: list[dict] | None, keys: list[str] | None = None) -> dict:
    if keys is None:
        _write_saved(plugin_id, {})
    else:
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise CliError("bad_param", "keys 必须是字符串列表")
        saved, _ = _read_saved(plugin_id)
        for key in keys:
            saved.pop(key, None)
        _write_saved(plugin_id, saved)
    result = get_all(plugin_id, schema)
    _notify(plugin_id, result["values"])
    return result


def _notify(plugin_id: str, values: dict) -> None:
    with _lock:
        callbacks = list(_listeners.get(plugin_id) or [])
    for fn in callbacks:
        try:
            fn(copy.deepcopy(values))
        except Exception as exc:  # noqa: BLE001 - 监听者失败不影响保存
            from . import plugin_logs
            plugin_logs.log(plugin_id, "error", f"设置变更监听失败：{type(exc).__name__}: {exc}",
                            category="settings")


def add_listener(plugin_id: str, fn) -> None:
    if not callable(fn):
        return
    with _lock:
        _listeners.setdefault(plugin_id, []).append(fn)


def remove_listeners(plugin_id: str) -> None:
    with _lock:
        _listeners.pop(plugin_id, None)


class PluginSettings:
    """`ctx.settings` 门面。"""

    def __init__(self, ctx, schema: list[dict] | None):
        self._ctx = ctx
        self.schema = schema or []

    def get(self, key: str, default=None):
        return get(self._ctx.plugin_id, self.schema, key, default)

    def get_all(self) -> dict:
        return get_all(self._ctx.plugin_id, self.schema)["values"]

    def describe(self) -> dict:
        return get_all(self._ctx.plugin_id, self.schema)

    def set(self, values: dict) -> dict:
        if not isinstance(values, dict):
            raise CliError("bad_param", "设置值必须是对象")
        return set_values(self._ctx.plugin_id, self.schema, values)

    def on_change(self, fn) -> None:
        if callable(fn):
            add_listener(self._ctx.plugin_id, fn)
