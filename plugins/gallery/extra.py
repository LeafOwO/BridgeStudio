"""图库交互增强（K-16）：参数差异表与批量移动/复制/重命名。

只读差异只比较已解析字段；写操作要求确认、目标不覆盖同名文件、限制在同一
图库来源根内，且不吃掉共享/回收站目录。所有路由沿用本机管理员校验。
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from agentbridge import pathsafe
from agentbridge.output import CliError

from . import folders, shelf

_MAX_ITEMS = 100


def _require(ok, message: str = "参数不合法"):
    if not ok:
        raise CliError("bad_param", message)


def _ref(value) -> dict:
    _require(isinstance(value, dict), "需要作品引用对象")
    allowed = {"scope", "relative", "version"}
    if set(value) - allowed - {"trash_id"}:
        raise CliError("bad_param", "作品引用包含未知字段")
    if value.get("trash_id") is not None:
        raise CliError("bad_param", "回收站中的作品不支持该操作")
    for key in ("scope", "relative", "version"):
        if not isinstance(value.get(key), str) or not value.get(key):
            raise CliError("bad_param", f"缺少作品字段：{key}")
    return {k: value[k] for k in ("scope", "relative", "version")}


def _flatten(detail: dict) -> dict[str, tuple[str, str]]:
    """把 detail 的已解析字段摊平成 {key: (label, display)}。"""
    out: dict[str, tuple[str, str]] = {}
    auto = detail.get("auto") if isinstance(detail.get("auto"), dict) else {}
    manual = detail.get("manual") if isinstance(detail.get("manual"), dict) else {}

    def put(key, label, value):
        if value is None:
            return
        if isinstance(value, (dict, list)):
            if not value:
                return
            text = str(value)
        else:
            text = str(value)
        if not text.strip():
            return
        out[key] = (label, text)

    if detail.get("source") or auto.get("source"):
        put("source", "来源", detail.get("source") or auto.get("source"))
    put("positive", "正向提示词", detail.get("positive") or manual.get("positive") or auto.get("positive"))
    put("negative", "反向提示词", detail.get("negative") or manual.get("negative") or auto.get("negative"))
    put("model", "模型", auto.get("model"))
    loras = auto.get("loras")
    if isinstance(loras, list) and loras:
        parts = []
        for item in loras:
            if isinstance(item, dict):
                name = str(item.get("name") or "")
                mw = item.get("model_weight")
                cw = item.get("clip_weight")
                parts.append(f"{name}@{mw}" + (f"/{cw}" if cw is not None and cw != mw else ""))
            else:
                parts.append(str(item))
        put("loras", "LoRA", parts)
    settings = auto.get("settings") if isinstance(auto.get("settings"), dict) else {}
    for key in sorted(settings):
        value = settings[key]
        if isinstance(value, (dict, list)):
            if not value:
                continue
            text = str(value)
        else:
            text = str(value)
        if not text.strip():
            continue
        out[f"settings.{key}"] = (f"设置 · {key}", text)
    return out


def diff_items(a, b) -> dict:
    ra, rb = _ref(a), _ref(b)
    try:
        da = shelf.detail({**ra})
        db = shelf.detail({**rb})
    except CliError:
        raise
    fa, fb = _flatten(da), _flatten(db)
    keys = list(dict.fromkeys([*fa.keys(), *fb.keys()]))
    fields = []
    changed = 0
    for key in keys:
        label = (fa.get(key) or fb.get(key))[0]
        va = fa.get(key, ("", ""))[1]
        vb = fb.get(key, ("", ""))[1]
        diff = va != vb
        if diff:
            changed += 1
        fields.append({"key": key, "label": label, "a": va, "b": vb, "changed": diff})
    return {
        "a": {"scope": ra["scope"], "relative": ra["relative"], "name": ra["relative"].rsplit("/", 1)[-1],
              "parsed": bool(da.get("source") or da.get("auto"))},
        "b": {"scope": rb["scope"], "relative": rb["relative"], "name": rb["relative"].rsplit("/", 1)[-1],
              "parsed": bool(db.get("source") or db.get("auto"))},
        "fields": fields,
        "changed": changed,
        "identical": changed == 0,
    }


def _target_rel(raw) -> str:
    if raw in (None, ""):
        return ""
    if not isinstance(raw, str) or len(raw) > 200 or "\\" in raw or raw.startswith("/"):
        raise CliError("bad_param", "目标子目录不合法")
    parts = raw.strip("/").split("/")
    if not parts or any(not folders._component(part) for part in parts):
        raise CliError("bad_param", "目标子目录含非法字符")
    if any(folders._reserved(part) for part in parts):
        raise CliError("bad_param", "目标子目录不可用")
    return "/".join(parts)


def batch_files(body) -> dict:
    if not isinstance(body, dict):
        raise CliError("bad_param", "请求体必须是对象")
    if body.get("confirm") is not True:
        raise CliError("bad_param", "批量文件操作需要 confirm: true")
    action = body.get("action")
    if action not in ("move", "copy", "rename"):
        raise CliError("bad_param", "只支持 move / copy / rename")
    allowed = {"action", "items", "target_rel", "new_name", "confirm"}
    if set(body) - allowed:
        raise CliError("bad_param", "请求包含未知字段")
    items = body.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= _MAX_ITEMS:
        raise CliError("bad_param", f"一次请选择 1 到 {_MAX_ITEMS} 个作品")
    refs = [_ref(item) for item in items]
    results = []
    if action == "rename":
        if len(refs) != 1:
            raise CliError("bad_param", "重命名一次只能处理一个文件")
        new_name = body.get("new_name")
        if not isinstance(new_name, str) or not new_name or len(new_name) > 160:
            raise CliError("bad_param", "缺少合法的 new_name")
        if "/" in new_name or "\\" in new_name or not folders._component(new_name):
            raise CliError("bad_param", "新文件名不合法")
        ref = refs[0]
        old_suffix = Path(ref["relative"]).suffix.lower()
        if Path(new_name).suffix.lower() != old_suffix:
            raise CliError("bad_param", "重命名请保持文件扩展名不变")
        with folders._store() as (db, home):
            src, path, st = folders._target(db, home, ref["scope"], ref["relative"], ref["version"])
            root = Path(src.root)
            dest = path.with_name(new_name)
            if not pathsafe.is_within(root, dest):
                raise CliError("path_denied", "重命名目标不在来源目录内")
            if dest.exists():
                results.append({"ok": False, "scope": ref["scope"], "relative": ref["relative"],
                                "code": "file_exists", "error": "目标文件名已存在"})
            else:
                try:
                    os.replace(path, dest)
                    results.append({"ok": True, "scope": ref["scope"], "relative": ref["relative"],
                                    "to": dest.relative_to(root).as_posix()})
                except OSError as exc:
                    results.append({"ok": False, "scope": ref["scope"], "relative": ref["relative"],
                                    "code": "io_error", "error": f"重命名失败：{type(exc).__name__}"})
        ok = sum(1 for r in results if r["ok"])
        return {"results": results, "success": ok, "failed": len(results) - ok}
    target_rel = _target_rel(body.get("target_rel"))
    for ref in refs:
        try:
            with folders._store() as (db, home):
                src, path, st = folders._target(db, home, ref["scope"], ref["relative"], ref["version"])
                root = Path(src.root)
                target_dir = root / target_rel if target_rel else root
                if not pathsafe.is_within(root, target_dir):
                    raise CliError("path_denied", "目标目录不在来源目录内")
                if target_dir.exists() and not target_dir.is_dir():
                    raise CliError("bad_param", "目标路径不是目录")
                target_dir.mkdir(parents=True, exist_ok=True)
                if not pathsafe.is_within(root, target_dir):
                    raise CliError("path_denied", "目标目录不在来源目录内")
                dest = target_dir / path.name
                if dest.exists():
                    results.append({"ok": False, "scope": ref["scope"], "relative": ref["relative"],
                                    "code": "file_exists", "error": "目标目录已有同名文件"})
                    continue
                try:
                    if action == "move":
                        shutil.move(str(path), str(dest))
                    else:
                        shutil.copy2(str(path), str(dest))
                    results.append({"ok": True, "scope": ref["scope"], "relative": ref["relative"],
                                    "to": dest.relative_to(root).as_posix()})
                except OSError as exc:
                    results.append({"ok": False, "scope": ref["scope"], "relative": ref["relative"],
                                    "code": "io_error", "error": f"文件操作失败：{type(exc).__name__}"})
        except CliError as exc:
            results.append({"ok": False, "scope": ref["scope"], "relative": ref["relative"],
                            "code": exc.code, "error": exc.message})
        except OSError as exc:
            results.append({"ok": False, "scope": ref["scope"], "relative": ref["relative"],
                            "code": "io_error", "error": f"目录不可用：{type(exc).__name__}"})
    ok = sum(1 for r in results if r["ok"])
    return {"results": results, "success": ok, "failed": len(results) - ok}


def register(ctx):
    def mount(method, name, fn):
        def call(query, body=None):
            if ctx.current_role() != "admin" or not ctx.current_remote() or not ctx.is_loopback():
                raise CliError("forbidden", "请使用本机管理员面板。")
            data = body if method == "POST" else query
            try:
                return fn(data)
            except CliError:
                raise
            except (OSError, ValueError):
                raise CliError("gallery_io", "目录或索引暂不可用，请检查文件与目录权限。") from None
        call.local_browser_only = True
        ctx.register_route(method, "/api/gallery/" + name, call)

    def _diff(body):
        if not isinstance(body, dict) or set(body) != {"a", "b"}:
            raise CliError("bad_param", "需要 a 与 b 两个作品引用")
        return diff_items(body["a"], body["b"])

    mount("POST", "diff", _diff)
    mount("POST", "files", batch_files)
