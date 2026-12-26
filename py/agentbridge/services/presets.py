"""预设：LoRA 栈与提示词的命名快照。

存两处：

    .state/presets/lora.json     {name: {workflow, items, created}}
    .state/presets/prompt.json   {name: {positive, negative, params, created}}
"""

from __future__ import annotations

import functools
import json
import os
import tempfile
import threading
import time
from pathlib import Path

from .. import config
from ..output import CliError, E_BAD_PARAM, E_NOT_FOUND, emit_ok

KINDS = ("lora", "prompt")
_LOCK = threading.RLock()


def _locked(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _LOCK:
            return fn(*args, **kwargs)
    return wrapper


def _dir() -> Path:
    return config.state_dir("presets")


def _file(kind: str) -> Path:
    if kind not in KINDS:
        raise CliError(E_BAD_PARAM, f"预设类型必须是 {KINDS} 之一，收到 {kind}")
    return _dir() / f"{kind}.json"


def _load(kind: str) -> dict:
    f = _file(kind)
    if not f.exists():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        raise CliError("storage_corrupt", "预设文件损坏，已停止读写；请先备份并修复该文件") from None
    if not isinstance(data, dict):
        raise CliError("storage_corrupt", "预设文件格式无效，已停止读写；请先备份并修复该文件")
    return data


def _save(kind: str, data: dict) -> Path:
    f = _file(kind)
    f.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{f.stem}-", suffix=".tmp", dir=str(f.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(data, ensure_ascii=False, indent=2))
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp, f)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return f


def list_presets(kind: str, workflow: str | None = None) -> list[dict]:
    data = _load(kind)
    out = []
    for name, item in data.items():
        if workflow and item.get("workflow") not in (None, "", workflow):
            continue
        out.append(
            {
                "name": name,
                "workflow": item.get("workflow"),
                "created": item.get("created"),
                "count": len(item.get("items") or []) if kind == "lora" else 1,
            }
        )
    out.sort(key=lambda x: x.get("created") or 0, reverse=True)
    return out


def _persistent_item(kind: str, item: dict) -> dict:
    """Temporary model branches exist only in a live generation draft."""
    if kind != "prompt" or not isinstance(item.get("params"), dict):
        return item
    from .lora import STUDIO_PREFIX
    return dict(item, params={k: v for k, v in item["params"].items()
                              if not k.startswith(STUDIO_PREFIX)})


def get_preset(kind: str, name: str) -> dict:
    data = _load(kind)
    if name not in data:
        raise CliError(E_NOT_FOUND, f"没有名为 {name} 的预设", data={"available": sorted(data)})
    return _persistent_item(kind, data[name])


@_locked
def save_preset(kind: str, name: str, payload: dict, workflow: str | None = None) -> dict:
    name = str(name or "").strip()
    if not name:
        raise CliError(E_BAD_PARAM, "预设名不能为空")
    data = _load(kind)
    entry = _persistent_item(kind, dict(payload))
    if kind == "prompt" and isinstance(entry.get("negative"), str) and not entry["negative"].strip():
        entry.pop("negative")
    entry["created"] = int(time.time())
    if workflow:
        entry["workflow"] = workflow
    data[name] = entry
    _save(kind, data)
    return {"kind": kind, "name": name, "count": len(data)}


@_locked
def delete_preset(kind: str, name: str) -> dict:
    data = _load(kind)
    if name not in data:
        raise CliError(E_NOT_FOUND, f"没有名为 {name} 的预设")
    data.pop(name)
    _save(kind, data)
    return {"kind": kind, "removed": name, "count": len(data)}


def export_presets(kind: str, names: list[str] | None = None) -> dict:
    data = _load(kind)
    if names:
        data = {k: v for k, v in data.items() if k in names}
    return {"kind": kind, "exported": len(data), "presets": data}


@_locked
def import_presets(kind: str, payload: dict, overwrite: bool = True) -> dict:
    incoming = payload.get("presets") if isinstance(payload, dict) and "presets" in payload else payload
    if not isinstance(incoming, dict):
        raise CliError(E_BAD_PARAM, "导入内容必须是 {名字: 预设} 形式的对象")
    data = _load(kind)
    added, skipped = [], []
    for name, item in incoming.items():
        if not isinstance(item, dict):
            skipped.append(name)
            continue
        if name in data and not overwrite:
            skipped.append(name)
            continue
        data[name] = item
        added.append(name)
    _save(kind, data)
    return {"kind": kind, "added": added, "skipped": skipped, "count": len(data)}


# ---------------- CLI ----------------

def register(sub, root):
    p = sub.add_parser("preset", help="预设：保存 / 应用 / 导入 / 导出 LoRA 栈与提示词")
    sp = p.add_subparsers(dest="preset_action", required=True)

    a = sp.add_parser("list", help="列出预设")
    a.add_argument("kind", choices=KINDS)
    a.add_argument("--wf", help="只看某个工作流的")
    a.set_defaults(handler=run_list)

    b = sp.add_parser("save", help="把当前状态存成预设")
    b.add_argument("kind", choices=KINDS)
    b.add_argument("name")
    b.add_argument("--wf", help="lora 预设必填")
    b.set_defaults(handler=run_save)

    c = sp.add_parser("apply", help="把预设写回工作流")
    c.add_argument("kind", choices=KINDS)
    c.add_argument("name")
    c.add_argument("--wf")
    c.set_defaults(handler=run_apply)

    d = sp.add_parser("rm", help="删除预设")
    d.add_argument("kind", choices=KINDS)
    d.add_argument("name")
    d.set_defaults(handler=run_rm)

    e = sp.add_parser("export", help="导出到 JSON 文件")
    e.add_argument("kind", choices=KINDS)
    e.add_argument("--out", required=True)
    e.set_defaults(handler=run_export)

    f = sp.add_parser("import", help="从 JSON 文件导入")
    f.add_argument("kind", choices=KINDS)
    f.add_argument("file")
    f.add_argument("--no-overwrite", action="store_true")
    f.set_defaults(handler=run_import)


def _current_lora(wf: str) -> dict:
    from . import lora as lora_svc

    spec = registry_get(wf)
    entries, _src = lora_svc.current_stack(spec)
    return {"workflow": wf, "items": entries}


def registry_get(wf):
    from .. import registry

    return registry.get(wf)


def _current_prompt(wf: str) -> dict:
    from .. import registry

    spec = registry.get(wf)
    defaults = spec.get("defaults") or {}
    slot = spec.get("prompt_slot")
    return {
        "workflow": wf,
        "positive": defaults.get(slot, "") if slot else "",
        "negative": defaults.get("negative", ""),
        "params": {k: v for k, v in defaults.items() if k not in (slot, "negative", "lora_stack")},
    }


def run_list(args) -> int:
    items = list_presets(args.kind, args.wf)
    human = "\n".join(
        f"{i['name']:<24} {i.get('workflow') or '-':<10} {i['count']}" for i in items
    ) or "（没有预设）"
    emit_ok({"kind": args.kind, "count": len(items), "presets": items}, human=human, as_json=not args.human)
    return 0


def run_save(args) -> int:
    if args.kind == "lora":
        if not args.wf:
            raise CliError(E_BAD_PARAM, "保存 lora 预设需要 --wf")
        payload = _current_lora(args.wf)
    else:
        if not args.wf:
            raise CliError(E_BAD_PARAM, "保存 prompt 预设需要 --wf")
        payload = _current_prompt(args.wf)
    res = save_preset(args.kind, args.name, payload, args.wf)
    emit_ok(res, human=f"已保存预设 {args.name}（{args.kind}）", as_json=not args.human)
    return 0


def apply_prompt_defaults(defaults: dict, slot: str | None, item: dict) -> None:
    """The optional first negative inherits its workflow value, including for old presets."""
    if slot and item.get("positive") is not None:
        defaults[slot] = item["positive"]
    negative = item.get("negative")
    if isinstance(negative, str) and negative.strip():
        defaults["negative"] = negative
    for key, value in (item.get("params") or {}).items():
        if key == "negative" and (not isinstance(value, str) or not value.strip()):
            continue
        defaults[key] = value


def apply_preset(kind: str, name: str, workflow: str | None = None) -> dict:
    """应用预设（走 workflow_store 事务写）。"""
    from .. import registry

    item = get_preset(kind, name)
    wf = workflow or item.get("workflow")
    if not wf:
        raise CliError(E_BAD_PARAM, "这条预设没有记录工作流，请用 --wf 指定")
    registry.get(wf)

    def mutate(data: dict) -> None:
        defaults = data.setdefault("defaults", {})
        if kind == "lora":
            defaults["lora_stack"] = registry.dump_lora_specs(item.get("items") or [])
        else:
            apply_prompt_defaults(defaults, data.get("prompt_slot"), item)

    registry.update_spec_file(wf, mutate)
    return {"kind": kind, "name": name, "workflow": wf, "preset": item}


def run_apply(args) -> int:
    res = apply_preset(args.kind, args.name, args.wf)
    emit_ok(res, human=f"预设 {args.name} 已应用到 {res['workflow']}", as_json=not args.human)
    return 0


def run_rm(args) -> int:
    res = delete_preset(args.kind, args.name)
    emit_ok(res, human=f"已删除预设 {args.name}", as_json=not args.human)
    return 0


def run_export(args) -> int:
    res = export_presets(args.kind)
    Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    emit_ok(
        {"kind": args.kind, "exported": res["exported"], "out": str(Path(args.out).resolve())},
        human=f"已导出 {res['exported']} 个预设 → {args.out}",
        as_json=not args.human,
    )
    return 0


def run_import(args) -> int:
    fp = Path(args.file)
    if not fp.exists():
        raise CliError(E_NOT_FOUND, f"找不到文件：{fp}")
    payload = json.loads(fp.read_text(encoding="utf-8-sig"))
    res = import_presets(args.kind, payload, overwrite=not args.no_overwrite)
    emit_ok(
        res,
        human=f"新增 {len(res['added'])} 个，跳过 {len(res['skipped'])} 个",
        as_json=not args.human,
    )
    return 0
