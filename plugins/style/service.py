"""画风预设：一条命令切换整条画风链。

一个画风 = 目标工作流 + LoRA 栈 + 该工作流的参数覆盖。
存 `.state/presets/style.json`：

    {
      "赛璐璐": {
        "workflow": "anima2d",
        "extends": "动漫底子",          // 可选：继承另一条画风的栈和参数
        "lora": "a:0.8,b:0.5",         // 可选：整栈替换（字符串或列表，写了就不看 extends 的栈）
        "lora_remove": ["线条"],        // 可选：从继承结果里摘掉
        "lora_add": {"平涂": 0.7},      // 可选：加一条 / 改权重
        "params": {"quality_prefix": "..."},   // 可选：字段级覆盖（steps / cfg / negative ...）
        "created": 1764...,
      }
    }

为什么要有 extends + lora_add / lora_remove：
LoRA 链通常是「公共底子 + 一条画风件」。每条画风都抄一遍 12 条，改底子时就要改 12 份；
继承之后底子只维护一处，画风只写差异。

撤销：每次 `use` 前把目标工作流会被覆盖的 defaults 存进 `style.undo.json`，
`style undo` 原样还回去（原来没有的键就删掉，回到 graph 里的值）。
"""

from __future__ import annotations

import functools
import json
import math
import os
import tempfile
import threading
import time
from pathlib import Path

from agentbridge import config, registry
from agentbridge.output import CliError, E_BAD_PARAM, E_NOT_FOUND, emit_ok

FILE_NAME = "style.json"
UNDO_NAME = "style.undo.json"
_LOCK = threading.RLock()
_LOAD_CACHE: dict[tuple, dict] = {}
_LOAD_CACHE_LOCK = threading.Lock()


def _locked(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _LOCK:
            return fn(*args, **kwargs)
    return wrapper


# ---------------- 存储 ----------------

def _path() -> Path:
    return config.state_dir("presets") / FILE_NAME


def _undo_path() -> Path:
    return config.state_dir("presets") / UNDO_NAME


def _load() -> dict:
    f = _path()
    try:
        info = f.stat()
    except OSError:
        return {}
    key = (str(f), int(info.st_mtime_ns), int(info.st_size))
    with _LOAD_CACHE_LOCK:
        hit = _LOAD_CACHE.get(key)
    if hit is not None:
        return dict(hit)
    try:
        data = json.loads(f.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise CliError(E_BAD_PARAM, f"画风文件不是合法 JSON：{f}", hint=str(exc))
    if not isinstance(data, dict):
        return {}
    with _LOAD_CACHE_LOCK:
        if len(_LOAD_CACHE) >= 32:
            _LOAD_CACHE.clear()
        _LOAD_CACHE[key] = data
    return dict(data)


def _write_json_atomic(f: Path, data: dict) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{f.stem}-", suffix=".tmp", dir=str(f.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(data, ensure_ascii=False, indent=2))
        os.replace(tmp, f)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _save(data: dict) -> Path:
    f = _path()
    _write_json_atomic(f, data)
    return f


def _load_json(f: Path) -> dict:
    if not f.exists():
        return {}
    try:
        return json.loads(f.read_text(encoding="utf-8-sig")) or {}
    except Exception:
        return {}


# ---------------- 解析 ----------------

def _upsert(entries: list[dict], name: str, value) -> None:
    """加一条或改权重。value 可以是数字，也可以是 {strength, clipStrength, active}。"""
    name = str(name).strip()
    if not name:
        raise CliError(E_BAD_PARAM, "LoRA 名不能为空")
    if isinstance(value, dict):
        strength = float(value.get("strength", 1.0))
        clip = float(value.get("clipStrength", strength))
        active = bool(value.get("active", True))
    else:
        strength = float(value)
        clip = strength
        active = True
    for e in entries:
        if str(e.get("name") or "").lower() == name.lower():
            e["strength"] = strength
            e["clipStrength"] = clip
            e["active"] = active
            return
    entries.append({
        "name": name,
        "strength": strength,
        "clipStrength": clip,
        "active": active,
    })


def resolve_style(name: str, _chain: tuple[str, ...] = (), _data: dict | None = None) -> dict:
    """展开继承链，得到最终 {workflow, lora, params, chain}。"""
    data = _data if _data is not None else _load()
    if name not in data:
        raise CliError(
            E_NOT_FOUND,
            f"没有名为 {name} 的画风",
            data={"available": sorted(data)},
        )
    if len(_chain) >= 32:
        raise CliError(E_BAD_PARAM, "画风继承链过深（上限 32 层）")
    if name in _chain:
        raise CliError(E_BAD_PARAM, f"画风继承成环：{' → '.join([*_chain, name])}")

    item = data[name]
    parent_name = str(item.get("extends") or "").strip()
    parent = resolve_style(parent_name, (*_chain, name), data) if parent_name else None
    out_chain = [*(parent or {}).get("chain", []), name]

    workflow = str(item.get("workflow") or (parent or {}).get("workflow") or "").strip()

    if item.get("lora") is not None:
        entries = registry.parse_lora_specs(item["lora"])
    else:
        entries = [dict(e) for e in (parent or {}).get("lora", [])]

    remove = {str(x).strip().lower() for x in (item.get("lora_remove") or []) if str(x).strip()}
    if remove:
        entries = [e for e in entries if str(e.get("name") or "").lower() not in remove]

    for lname, value in (item.get("lora_add") or {}).items():
        _upsert(entries, lname, value)

    params = dict((parent or {}).get("params") or {})
    params.update({k: v for k, v in (item.get("params") or {}).items() if v is not None})

    return {
        "name": name,
        "workflow": workflow,
        "extends": parent_name or None,
        "chain": out_chain,
        "lora": entries,
        "params": params,
    }


def _stack_key(entries: list[dict]) -> tuple:
    out = []
    for e in entries:
        if not e.get("active", True):
            continue
        out.append((
            str(e.get("name") or "").lower(),
            round(float(e.get("strength", 1.0)), 3),
            round(float(e.get("clipStrength", e.get("strength", 1.0))), 3),
        ))
    return tuple(sorted(out))


# ---------------- 查询 ----------------

def _list_styles(data: dict, workflow: str | None = None) -> list[dict]:
    rows = []
    resolved: dict[str, dict | CliError] = {}
    for name in data:
        row = {"name": name, "workflow": data[name].get("workflow"), "created": data[name].get("created")}
        try:
            r = resolve_style(name, _data=data)
            resolved[name] = r
            row.update(
                workflow=r["workflow"],
                extends=r["extends"],
                chain=r["chain"],
                lora_count=len(r["lora"]),
                param_keys=sorted(r["params"]),
            )
        except CliError as exc:
            resolved[name] = exc
            row.update(error=exc.message)
        if workflow and row.get("workflow") not in (None, "", workflow):
            continue
        rows.append(row)
    rows.sort(key=lambda x: (x.get("workflow") or "", x["name"]))
    return rows


def list_styles(workflow: str | None = None) -> list[dict]:
    return _list_styles(_load(), workflow)


def match_current(workflow: str) -> list[str]:
    """当前工作流栈正好等于哪些画风（只比栈，不比参数）。"""
    spec = registry.get(workflow)
    from agentbridge.services import lora as lora_svc

    entries, _src = lora_svc.current_stack(spec)
    key = _stack_key(entries)
    hits = []
    data = _load()
    for name in data:
        try:
            r = resolve_style(name, _data=data)
        except CliError:
            continue
        if r["workflow"] == workflow and _stack_key(r["lora"]) == key:
            hits.append(name)
    return hits


def check_lora_names(entries: list[dict]) -> list[str]:
    """返回工程里找不到的 LoRA 名（按 name 或 rel 匹配，大小写不敏感）。"""
    from agentbridge.services import lora as lora_svc

    try:
        known = lora_svc.scan_loras(source="fs")
    except CliError:
        return []
    names = {str(i.get("name") or "").lower() for i in known}
    rels = {str(i.get("rel") or "").lower() for i in known}
    unknown = []
    for e in entries:
        n = str(e.get("name") or "").lower()
        if n and n not in names and n not in rels:
            unknown.append(e.get("name"))
    return unknown


# ---------------- 写入 ----------------

def _field_keys(spec: dict) -> set[str]:
    return set(registry.field_map(spec))


def _snapshot_defaults(defaults: dict, keys: list[str]) -> dict:
    return {
        "set": {k: defaults[k] for k in keys if k in defaults},
        "remove": [k for k in keys if k not in defaults],
    }


@_locked
def _write_undo(workflow: str, style_name: str, snap: dict) -> None:
    data = _load_json(_undo_path())
    data[workflow] = {"style": style_name, "ts": int(time.time()), **snap}
    _write_json_atomic(_undo_path(), data)


@_locked
def apply_style(name: str, workflow: str | None = None, dry_run: bool = False) -> dict:
    r = resolve_style(name)
    wf = str(workflow or r["workflow"] or "").strip()
    if not wf:
        raise CliError(
            E_BAD_PARAM,
            f"画风 {name} 没有绑定工作流",
            hint="保存时加 --wf，或应用时用 --wf 指定。",
        )
    spec = registry.get(wf)
    known = _field_keys(spec)
    unknown = [k for k in r["params"] if k not in known]
    if unknown:
        raise CliError(
            E_BAD_PARAM,
            f"画风 {name} 里的参数在工作流 {wf} 上不存在：{', '.join(unknown)}",
            hint="可用参数：" + ", ".join(sorted(known)),
        )

    stack = registry.dump_lora_specs(r["lora"])
    include_stack = "lora_stack" in known or spec.get("lora_backend") == "chain" or bool(stack)
    touched = (["lora_stack"] if include_stack else []) + list(r["params"])
    old_defaults = dict(spec.get("defaults") or {})
    snap = _snapshot_defaults(old_defaults, touched)

    if dry_run:
        return {
            "name": name, "workflow": wf, "dry_run": True,
            "lora_count": len(stack), "params": r["params"],
            "before": snap["set"], "undo": snap,
        }

    def mutate(data: dict) -> None:
        defaults = data.setdefault("defaults", {})
        if include_stack:
            defaults["lora_stack"] = stack
        for k, v in r["params"].items():
            defaults[k] = v

    undo_path = _undo_path()
    before_undo = undo_path.read_bytes() if undo_path.is_file() else None
    # 先写可撤销快照，再改工作流；若改工作流失败，恢复旧 undo 文件避免脏记录。
    _write_undo(wf, name, snap)
    try:
        registry.update_spec_file(wf, mutate)
    except BaseException:
        if before_undo is None:
            try:
                undo_path.unlink(missing_ok=True)
            except OSError:
                pass
        else:
            try:
                previous = json.loads(before_undo.decode('utf-8-sig'))
            except Exception:
                previous = {}
            _write_json_atomic(undo_path, previous if isinstance(previous, dict) else {})
        raise

    return {
        "name": name,
        "workflow": wf,
        "lora_count": len(stack),
        "lora": [{"name": e["name"], "strength": e["strength"]} for e in stack],
        "params": r["params"],
        "chain": r["chain"],
        "undo": snap,
    }


@_locked
def undo_style(workflow: str) -> dict:
    data = _load_json(_undo_path())
    if workflow not in data:
        raise CliError(E_NOT_FOUND, f"{workflow} 没有可撤销的切换记录")
    rec = data[workflow]
    registry.get(workflow)  # 确认工作流仍存在

    def mutate(d: dict) -> None:
        defaults = d.setdefault("defaults", {})
        for k, v in (rec.get("set") or {}).items():
            defaults[k] = v
        for k in rec.get("remove") or []:
            defaults.pop(k, None)

    registry.update_spec_file(workflow, mutate)
    data.pop(workflow, None)
    _write_json_atomic(_undo_path(), data)
    return {"workflow": workflow, "restored": rec.get("style"), "keys": sorted((rec.get("set") or {}).keys())}


@_locked
def save_style(
    name: str,
    workflow: str | None = None,
    extends: str | None = None,
    keys: list[str] | None = None,
) -> dict:
    """把工作流当前状态存成画风：LoRA 栈必存，params 按 keys 抓当前值。"""
    wf = str(workflow or config.load().get("default_workflow") or "").strip()
    if not wf:
        raise CliError(E_BAD_PARAM, "保存画风需要 --wf")
    spec = registry.get(wf)
    from agentbridge.services import lora as lora_svc

    entries = []
    if any(f.get("type") == "loras" for f in spec.get("fields", [])) or spec.get("lora_backend") == "chain":
        entries, _src = lora_svc.current_stack(spec)
    item: dict = {
        "workflow": wf,
        "lora": registry.dump_lora_specs(entries),
        "created": int(time.time()),
    }
    if extends:
        item["extends"] = extends
    if keys:
        current = {}
        try:
            desc = registry.describe(spec, full=True)
            current = {f["key"]: f.get("default") for f in desc.get("fields", [])}
        except Exception:
            pass
        item["params"] = {
            k: current[k] for k in keys
            if k in current and current[k] not in (None, "")
        }

    data = _load()
    data[name] = item
    _save(data)
    return {"name": name, "workflow": wf, "lora_count": len(entries), "params": sorted((item.get("params") or {}))}


@_locked
def define_style(
    name: str,
    workflow: str | None = None,
    stack: str | None = None,
    extends: str | None = None,
    params: dict | None = None,
    add: list[str] | None = None,
    remove: list[str] | None = None,
) -> dict:
    """按参数定义 / 局部修改一条画风（没给的字段保持原样）。"""
    data = _load()
    item = dict(data.get(name) or {})
    if workflow:
        item["workflow"] = workflow
    if extends is not None:
        item["extends"] = extends or None
    if stack is not None:
        item["lora"] = stack
    if params:
        merged = dict(item.get("params") or {})
        merged.update(params)
        item["params"] = merged
    if add:
        merged_add = dict(item.get("lora_add") or {})
        for raw in add:
            lname, _, weight = raw.rpartition(":")
            if not lname:  # 没写权重：整条当名字，权重 1.0
                lname, weight = raw, "1.0"
            merged_add[lname.strip()] = float(weight)
        item["lora_add"] = merged_add
    if remove:
        merged_rm = list(item.get("lora_remove") or [])
        for lname in remove:
            if lname not in merged_rm:
                merged_rm.append(lname)
        item["lora_remove"] = merged_rm
    if not item.get("workflow") and not item.get("extends"):
        raise CliError(E_BAD_PARAM, "新建画风至少要给 --wf 或 --extends")
    item.setdefault("created", int(time.time()))
    data[name] = item
    _save(data)
    return {"name": name, "saved": sorted(item), "count": len(data)}


@_locked
def recipe_from_archive(payload: dict) -> dict:
    """从画风档案（intake style-md）一键生成工作流配方（参数快照）。

    只写 style.json，不修改工作流 defaults；之后可在「工作流配方」面板一键切换/撤销。
    未指定 workflow 时绑定到当前默认工作流；没有默认工作流则明确报错。
    """
    from agentbridge import plugins
    if not plugins.can_write():
        raise CliError("forbidden", "只读账号不能生成工作流配方")
    payload = payload if isinstance(payload, dict) else {}
    workflow = payload.get("workflow")
    if workflow is not None and not isinstance(workflow, str):
        raise CliError(E_BAD_PARAM, "workflow 必须是字符串")
    workflow = str(workflow or "").strip()
    if not workflow:
        workflow = str(config.load().get("default_workflow") or "").strip()
    if not workflow:
        raise CliError(
            E_BAD_PARAM,
            "没有绑定工作流，无法生成配方",
            hint="先在创作台选择工作流，或在请求里指定 workflow。",
        )
    spec = registry.get(workflow)
    known = {str(f.get("key") or "") for f in (spec.get("fields") or []) if isinstance(f, dict)}

    def number(raw, label, *, minimum=None, maximum=None, integer=False):
        if isinstance(raw, bool):
            raise CliError(E_BAD_PARAM, f"{label} 必须是数值")
        try:
            value = float(raw)
        except (TypeError, ValueError, OverflowError):
            raise CliError(E_BAD_PARAM, f"{label} 必须是数值") from None
        if not math.isfinite(value):
            raise CliError(E_BAD_PARAM, f"{label} 必须是有限数值")
        if minimum is not None and value < minimum:
            raise CliError(E_BAD_PARAM, f"{label} 不能小于 {minimum}")
        if maximum is not None and value > maximum:
            raise CliError(E_BAD_PARAM, f"{label} 不能大于 {maximum}")
        if integer:
            if value != int(value):
                raise CliError(E_BAD_PARAM, f"{label} 必须是整数")
            return int(value)
        return value

    def text_value(raw, label, limit=500000):
        if raw is None:
            return ""
        if not isinstance(raw, str):
            raise CliError(E_BAD_PARAM, f"{label} 必须是文本")
        if len(raw) > limit or "\x00" in raw:
            raise CliError(E_BAD_PARAM, f"{label} 过长或含非法字符")
        return raw

    def select_value(raw, label):
        if not isinstance(raw, str) or not raw.strip() or len(raw) > 128 or not raw.strip().isprintable():
            raise CliError(E_BAD_PARAM, f"{label} 必须是 1..128 个可打印字符")
        return raw.strip()

    raw_loras = payload.get("loras")
    if raw_loras is None:
        raw_loras = payload.get("all_loras")
    if raw_loras is None:
        raw_loras = []
    if not isinstance(raw_loras, list):
        raise CliError(E_BAD_PARAM, "loras 必须是数组")
    if len(raw_loras) > 128:
        raise CliError(E_BAD_PARAM, "loras 最多 128 条")
    entries = []
    for raw in raw_loras:
        if not isinstance(raw, dict):
            raise CliError(E_BAD_PARAM, "loras 条目必须是对象")
        name_raw = raw.get("name")
        if not isinstance(name_raw, str):
            raise CliError(E_BAD_PARAM, "LoRA 名称必须是字符串")
        name_raw = name_raw.strip()
        if not name_raw or len(name_raw) > 512 or any(ord(ch) < 32 for ch in name_raw):
            raise CliError(E_BAD_PARAM, "LoRA 名称不合法")
        active = raw.get("active", True)
        if not isinstance(active, bool):
            raise CliError(E_BAD_PARAM, "LoRA active 必须是布尔值")
        if not active:
            continue
        strength = number(raw.get("strength", raw.get("model_weight", 1.0)),
                          "LoRA 模型权重", minimum=-100, maximum=100)
        clip_raw = raw.get("clip_strength", raw.get("clipStrength", raw.get("clip_weight", strength)))
        clip = number(clip_raw, "LoRA CLIP 权重", minimum=-100, maximum=100)
        entries.append({
            "name": name_raw,
            "strength": strength,
            "clipStrength": clip,
            "active": True,
        })
    try:
        parsed_stack = registry.parse_lora_specs(entries)
    except CliError:
        raise
    except (TypeError, ValueError, OverflowError) as exc:
        raise CliError(E_BAD_PARAM, f"LoRA 栈无效：{exc}") from None
    stack = registry.dump_lora_specs(parsed_stack)

    data = _load()
    title_raw = payload.get("title", payload.get("name", "画风档案"))
    if title_raw is None:
        title_raw = "画风档案"
    if not isinstance(title_raw, str):
        raise CliError(E_BAD_PARAM, "title 必须是字符串")
    cleaned_title = "".join(" " if ord(ch) < 32 else ch for ch in title_raw)
    base = cleaned_title.strip()[:80].strip() or "画风档案"
    recipe_name = base
    suffix = 2
    while recipe_name in data:
        recipe_name = f"{base} {suffix}"
        suffix += 1

    params = {}
    positive = text_value(payload.get("positive"), "positive")
    if positive.strip():
        slot = str(spec.get("prompt_slot") or "")
        if slot and slot in known:
            params[slot] = positive
    negative = text_value(payload.get("negative"), "negative")
    if negative.strip() and "negative" in known:
        params["negative"] = negative

    sampler = payload.get("sampler")
    if sampler is not None and not isinstance(sampler, dict):
        raise CliError(E_BAD_PARAM, "sampler 必须是对象")
    validated = {}
    if isinstance(sampler, dict):
        if sampler.get("steps") is not None:
            validated["steps"] = number(sampler.get("steps"), "steps",
                                        minimum=1, maximum=10000, integer=True)
        if sampler.get("cfg") is not None:
            validated["cfg"] = number(sampler.get("cfg"), "cfg", minimum=0, maximum=1000)
        chosen_sampler = sampler.get("sampler_name")
        if chosen_sampler is None:
            chosen_sampler = sampler.get("sampler")
        if chosen_sampler is not None:
            validated["sampler_name"] = select_value(chosen_sampler, "sampler_name")
        if sampler.get("scheduler") is not None:
            validated["scheduler"] = select_value(sampler.get("scheduler"), "scheduler")
        if sampler.get("denoise") is not None:
            validated["denoise"] = number(sampler.get("denoise"), "denoise",
                                          minimum=0, maximum=10)
    for key, value in validated.items():
        if key in known and key not in params:
            params[key] = value

    item = {"workflow": workflow, "lora": stack, "created": int(time.time())}
    if params:
        item["params"] = params
    data[recipe_name] = item
    _save(data)
    source = payload.get("file") or payload.get("source") or ""
    return {
        "name": recipe_name,
        "workflow": workflow,
        "lora_count": len(stack),
        "params": sorted(params),
        "source": str(source)[:512] if isinstance(source, str) else "",
    }


@_locked
def delete_style(name: str) -> dict:
    data = _load()
    if name not in data:
        raise CliError(E_NOT_FOUND, f"没有名为 {name} 的画风", data={"available": sorted(data)})
    data.pop(name)
    _save(data)
    return {"removed": name, "count": len(data)}


def export_styles(names: list[str] | None = None) -> dict:
    data = _load()
    if names:
        data = {k: v for k, v in data.items() if k in names}
    return {"styles": data, "count": len(data)}


@_locked
def import_styles(payload: dict, overwrite: bool = True) -> dict:
    incoming = payload.get("styles") if isinstance(payload, dict) and "styles" in payload else payload
    if not isinstance(incoming, dict):
        raise CliError(E_BAD_PARAM, "导入内容必须是 {名字: 画风} 形式的对象")
    data = _load()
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
    _save(data)
    return {"added": added, "skipped": skipped, "count": len(data)}


# ---------------- CLI ----------------

def _parse_params(raw: list[str] | None) -> dict:
    out: dict = {}
    for pair in raw or []:
        key, sep, value = pair.partition("=")
        if not sep or not key.strip():
            raise CliError(E_BAD_PARAM, f"--param 要写成 key=value，收到 {pair!r}")
        out[key.strip()] = value
    return out


def register(sub, root):
    p = sub.add_parser("style", help="画风：list / show / use / save / set / undo / rm / 导入导出")
    sp = p.add_subparsers(dest="style_action", required=True)

    a = sp.add_parser("ls", aliases=["list"], help="列出画风")
    a.add_argument("--wf", help="只看某个工作流的")
    a.add_argument("--human", action="store_true")
    a.set_defaults(handler=_run_ls)

    b = sp.add_parser("show", help="看一条画风展开后的样子")
    b.add_argument("name")
    b.add_argument("--check", action="store_true", help="校验 LoRA 名是否都存在")
    b.add_argument("--human", action="store_true")
    b.set_defaults(handler=_run_show)

    c = sp.add_parser("use", help="一键切换画风（写进工作流 defaults，下次出图生效）")
    c.add_argument("name")
    c.add_argument("--wf", help="覆盖画风里绑定的工作流")
    c.add_argument("--dry-run", action="store_true", help="只看会改成什么，不落盘")
    c.add_argument("--check", action="store_true", help="先校验 LoRA 名，缺了就报错")
    c.add_argument("--human", action="store_true")
    c.set_defaults(handler=_run_use)

    d = sp.add_parser("undo", help="撤回到上一次切换之前")
    d.add_argument("--wf", required=True)
    d.add_argument("--human", action="store_true")
    d.set_defaults(handler=_run_undo)

    e = sp.add_parser("save", help="把工作流当前状态存成画风")
    e.add_argument("name")
    e.add_argument("--wf")
    e.add_argument("--extends")
    e.add_argument("--keys", help="顺带抓哪些参数当前值，例：positive,negative,steps,cfg")
    e.add_argument("--human", action="store_true")
    e.set_defaults(handler=_run_save)

    f = sp.add_parser("set", help="手工定义 / 局部修改画风")
    f.add_argument("name")
    f.add_argument("--wf")
    f.add_argument("--stack", help='整栈，例："a:0.8,b:0.5"')
    f.add_argument("--extends")
    f.add_argument("--param", action="append", metavar="K=V", help="字段覆盖，可重复")
    f.add_argument("--add", action="append", metavar="NAME[:S]", help="加/改一条 LoRA，可重复")
    f.add_argument("--rm", action="append", metavar="NAME", help="摘掉一条 LoRA，可重复")
    f.add_argument("--human", action="store_true")
    f.set_defaults(handler=_run_set)

    g = sp.add_parser("rm", help="删除画风")
    g.add_argument("name")
    g.add_argument("--human", action="store_true")
    g.set_defaults(handler=_run_rm)

    h = sp.add_parser("export", help="导出到 JSON")
    h.add_argument("--out", required=True)
    h.add_argument("--human", action="store_true")
    h.set_defaults(handler=_run_export)

    i = sp.add_parser("import", help="从 JSON 导入")
    i.add_argument("file")
    i.add_argument("--no-overwrite", action="store_true")
    i.add_argument("--human", action="store_true")
    i.set_defaults(handler=_run_import)


def _run_ls(args) -> int:
    rows = list_styles(args.wf)
    human = "\n".join(
        f"{r['name']:<18} {str(r.get('workflow') or '-'):<12} LoRA {r.get('lora_count', '?'):<3} "
        f"参数 {','.join(r.get('param_keys') or []) or '-'}"
        + (f"  [!] {r['error']}" if r.get("error") else "")
        for r in rows
    ) or "（没有画风，先用 style save / style set 建一条）"
    emit_ok({"count": len(rows), "styles": rows}, human=human, as_json=not args.human)
    return 0


def _run_show(args) -> int:
    r = resolve_style(args.name)
    if args.check:
        r["unknown_loras"] = check_lora_names(r["lora"])
    human = (
        f"画风 {r['name']} → {r['workflow'] or '(未绑定)'}\n"
        f"继承链：{' → '.join(r['chain'])}\n"
        f"LoRA（{len(r['lora'])}）：\n"
        + "\n".join(f"  {e['name']}:{e['strength']} active={e.get('active', True)}" for e in r["lora"])
        + (f"\n参数：{json.dumps(r['params'], ensure_ascii=False)}" if r["params"] else "")
        + (f"\n⚠ 找不到：{', '.join(r['unknown_loras'])}" if r.get("unknown_loras") else "")
    )
    emit_ok(r, human=human, as_json=not args.human)
    return 0


def _run_use(args) -> int:
    if args.check:
        r = resolve_style(args.name)
        unknown = check_lora_names(r["lora"])
        if unknown:
            raise CliError(
                E_NOT_FOUND,
                f"画风 {args.name} 里有找不到的 LoRA：{', '.join(unknown)}",
                hint="用 `style show <名字> --check` 看全量，改完再切。",
            )
    res = apply_style(args.name, args.wf, dry_run=args.dry_run)
    human = (
        f"[{'预演' if args.dry_run else '已切换'}] {args.name} → {res['workflow']}"
        f"（{res['lora_count']} 条 LoRA"
        + (f"，参数 {', '.join(sorted(res['params']))}" if res["params"] else "")
        + "）"
        + ("" if args.dry_run else "\n下次出图生效；改错了用 `style undo --wf " + res["workflow"] + "`")
    )
    emit_ok(res, human=human, as_json=not args.human)
    return 0


def _run_undo(args) -> int:
    res = undo_style(args.wf)
    emit_ok(res, human=f"已撤销 {args.wf} 的上一次切换（{res['restored']}）", as_json=not args.human)
    return 0


def _run_save(args) -> int:
    keys = [k.strip() for k in (args.keys or "").split(",") if k.strip()]
    res = save_style(args.name, args.wf, args.extends, keys or None)
    emit_ok(
        res,
        human=f"已保存画风 {args.name} → {res['workflow']}（{res['lora_count']} 条 LoRA）",
        as_json=not args.human,
    )
    return 0


def _run_set(args) -> int:
    res = define_style(
        args.name, args.wf, args.stack, args.extends,
        _parse_params(args.param), args.add, args.rm,
    )
    emit_ok(res, human=f"画风 {args.name} 已更新", as_json=not args.human)
    return 0


def _run_rm(args) -> int:
    res = delete_style(args.name)
    emit_ok(res, human=f"已删除画风 {res['removed']}", as_json=not args.human)
    return 0


def _run_export(args) -> int:
    res = export_styles()
    out = Path(args.out)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    emit_ok(
        {"count": res["count"], "out": str(out.resolve())},
        human=f"已导出 {res['count']} 条画风 → {args.out}",
        as_json=not args.human,
    )
    return 0


def _run_import(args) -> int:
    fp = Path(args.file)
    if not fp.exists():
        raise CliError(E_NOT_FOUND, f"找不到文件：{fp}")
    payload = json.loads(fp.read_text(encoding="utf-8-sig"))
    res = import_styles(payload, overwrite=not args.no_overwrite)
    emit_ok(
        res,
        human=f"新增 {len(res['added'])} 条，跳过 {len(res['skipped'])} 条",
        as_json=not args.human,
    )
    return 0


# ---------------- Web 路由 ----------------

def _q(query: dict, key: str) -> str:
    return (query.get(key) or [""])[0]


def _api_list(query):
    wf = _q(query, "wf") or None
    data = _load()
    items = _list_styles(data, wf)
    workflows = sorted({i["workflow"] for i in items if i.get("workflow")})
    # 一次展开全部画风，再按工作流分组比对当前栈，避免每个工作流重复读盘/解析。
    by_workflow: dict[str, list[tuple[str, tuple]]] = {}
    for name in data:
        try:
            r = resolve_style(name, _data=data)
        except CliError:
            continue
        if r.get("workflow"):
            by_workflow.setdefault(str(r["workflow"]), []).append((name, _stack_key(r["lora"])))
    current = {}
    if workflows:
        from agentbridge.services import lora as lora_svc
        for w in workflows:
            try:
                spec = registry.get(w)
                entries, _src = lora_svc.current_stack(spec)
                key = _stack_key(entries)
                current[w] = [name for name, stack_key in by_workflow.get(w, []) if stack_key == key]
            except Exception:
                current[w] = []
    return {"items": items, "workflows": workflows, "current": current}


def style_text(payload):
    from agentbridge import plugins
    if not plugins.can_write():
        raise CliError('forbidden', '仅管理员可查看画风文本')
    name = payload.get('name')
    if not isinstance(name, str) or not name.strip() or len(name) > 512:
        raise CliError(E_BAD_PARAM, '请选择一条有效的画风')
    style = resolve_style(name)
    # 仅投影可读文本。不要把模型文件名、未识别参数或整份工作流给翻译器。
    params = style['params']
    parts = []
    for key in ('quality_prefix', 'positive', 'positive_prompt', 'prompt', 'style_prompt',
                'prefix', 'suffix', 'negative', 'negative_prompt'):
        text = params.get(key)
        if isinstance(text, str) and text.strip() and text.strip() not in parts:
            parts.append(text.strip())
    return {'name': name, 'text': '\n'.join(parts) or name}


def _api_use(query, body):
    name = str((body or {}).get("name") or _q(query, "name")).strip()
    if not name:
        raise CliError(E_BAD_PARAM, "name 必填")
    return apply_style(name, (body or {}).get("workflow") or _q(query, "wf") or None)


def _api_undo(query, body):
    wf = str((body or {}).get("workflow") or _q(query, "wf")).strip()
    if not wf:
        raise CliError(E_BAD_PARAM, "workflow 必填")
    return undo_style(wf)


def _api_save(query, body):
    body = body or {}
    name = str(body.get("name") or "").strip()
    if not name:
        raise CliError(E_BAD_PARAM, "name 必填")
    keys = body.get("keys") or None
    if isinstance(keys, str):
        keys = [k.strip() for k in keys.split(",") if k.strip()]
    return save_style(name, body.get("workflow"), body.get("extends"), keys)


def _api_delete(query, body):
    name = str((body or {}).get("name") or "").strip()
    if not name:
        raise CliError(E_BAD_PARAM, "name 必填")
    return delete_style(name)


def _api_from_archive(query, body):
    return recipe_from_archive(body or {})


_api_from_archive.local_browser_only = True


def register_routes(ctx) -> None:
    ctx.register_route("GET", "/api/style/list", _api_list)
    ctx.register_route("GET", "/api/style/text", lambda query: style_text({'name': _q(query, 'name')}))
    ctx.register_capability('style.text', style_text, title='读取画风文本', kind='source', admin_only=True)
    ctx.register_route("POST", "/api/style/use", _api_use)
    ctx.register_route("POST", "/api/style/undo", _api_undo)
    ctx.register_route("POST", "/api/style/save", _api_save)
    ctx.register_route("POST", "/api/style/delete", _api_delete)
    ctx.register_route("POST", "/api/style/from_archive", _api_from_archive)
