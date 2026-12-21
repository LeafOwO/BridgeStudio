"""工作流命令：list / show / import / path。

`show` 是 AI 最常用的命令：字段表 + 默认值 + 动态可选值 + 一条能直接复制的调用示例。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .. import config, node_catalog, registry
from ..output import (CliError, E_BAD_PARAM, E_COMFY_DOWN, E_NOT_FOUND,
                      E_WF_INVALID, emit_ok)


def register(sub, root):
    p = sub.add_parser("wf", help="工作流：list / show / import / path / validate / notes")
    sp = p.add_subparsers(dest="wf_action", required=True)

    a = sp.add_parser("list", help="已注册的工作流")
    a.set_defaults(handler=run_list)

    b = sp.add_parser("show", help="字段表 + 可选值 + 调用示例（给 AI 看）")
    b.add_argument("id")
    b.add_argument("--offline", action="store_true", help="不连 ComfyUI 拉动态选项")
    b.set_defaults(handler=run_show)

    c = sp.add_parser("import", help="把 ComfyUI UI 格式 json 转成 API graph")
    c.add_argument("ui_json")
    c.add_argument("--id", required=True, help="注册 id，例：moss")
    c.add_argument("--name", default=None)
    c.add_argument("--force", action="store_true", help="覆盖同名工作流")
    c.set_defaults(handler=run_import)

    d = sp.add_parser("path", help="workflows 目录")
    d.set_defaults(handler=run_path)

    v = sp.add_parser("validate", help="提交前预检：对着 /object_info 检查节点 / 必填 / 下拉值 / 范围")
    v.add_argument("id")
    v.add_argument("--json-params", help="整包参数 JSON（会先套进图再校验）")
    v.add_argument("--params-file", help="参数 JSON 文件")
    v.add_argument("--max-errors", type=int, default=50, help="最多列多少条错误，默认 50")
    v.set_defaults(handler=run_validate)

    n = sp.add_parser("notes", help="读画布里 Note / MarkdownNote 节点的说明文字")
    n.add_argument("ui_json", help="ComfyUI UI 格式的工作流 json")
    n.set_defaults(handler=run_notes)


FIELD_TYPES = ("text", "textarea", "int", "float", "bool", "select", "seed", "loras", "image")
_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def validate_fields(raw) -> list[dict]:
    """校验面板提交的字段表；返回清洗后的列表，出错抛 bad_param。"""
    if not isinstance(raw, list):
        raise CliError(E_BAD_PARAM, "fields 必须是数组")
    out: list[dict] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise CliError(E_BAD_PARAM, f"第 {i+1} 个字段不是对象")
        key = str(item.get("key") or "").strip()
        if not _KEY_RE.match(key):
            raise CliError(E_BAD_PARAM, f"字段名不合法：{key!r}（只能是字母/数字/下划线，且不以数字开头）")
        if key in seen:
            raise CliError(E_BAD_PARAM, f"字段名重复：{key}")
        seen.add(key)
        typ = str(item.get("type") or "text")
        if typ not in FIELD_TYPES:
            raise CliError(E_BAD_PARAM, f"{key} 的类型不支持：{typ}")
        node = str(item.get("node") or "").strip()
        inp = str(item.get("input") or "").strip()
        virtual = bool(item.get("virtual"))
        # loras 字段允许留空（chain 后端不需要节点）；virtual 字段只参与本地选路
        if not virtual and (typ != "loras" or node or inp) and (not node or not inp):
            raise CliError(E_BAD_PARAM, f"{key} 必须填 node 和 input")
        entry: dict = {"key": key, "type": typ}
        for k in ("label", "hint", "section"):
            v = str(item.get(k) or "").strip()
            if v:
                entry[k] = v
        if node:
            entry["node"] = node
        if inp:
            entry["input"] = inp
        for k in ("min", "max", "step"):
            if item.get(k) not in (None, ""):
                try:
                    entry[k] = float(item[k]) if typ == "float" else int(float(item[k]))
                except (TypeError, ValueError):
                    raise CliError(E_BAD_PARAM, f"{key} 的 {k} 不是数字：{item[k]!r}")
        if isinstance(item.get("options"), list) and item["options"]:
            entry["options"] = [str(x) for x in item["options"]]
        if isinstance(item.get("lookup"), list) and len(item["lookup"]) == 2:
            entry["lookup"] = [str(item["lookup"][0]), str(item["lookup"][1])]
        if isinstance(item.get("choices"), list) and item["choices"]:
            choices = []
            for c in item["choices"]:
                if not isinstance(c, dict):
                    continue
                value = c.get("value")
                if isinstance(value, (dict, list, tuple)) or value is None:
                    continue
                label = str(c.get("label") if c.get("label") is not None else value)
                choices.append({"value": value, "label": label})
            if choices:
                entry["choices"] = choices
        if isinstance(item.get("variants"), list):
            vs = [str(v).strip() for v in item["variants"] if str(v).strip()]
            if vs:
                entry["variants"] = vs
        if isinstance(item.get("targets"), dict):
            targets = {}
            for vid, tgt in item["targets"].items():
                if not isinstance(tgt, dict):
                    continue
                tn = str(tgt.get("node") or "").strip()
                ti = str(tgt.get("input") or "").strip()
                if tn and ti:
                    targets[str(vid)] = {"node": tn, "input": ti}
            if targets:
                entry["targets"] = targets
        if isinstance(item.get("variant_defaults"), dict):
            vdef = {}
            for vid, v in item["variant_defaults"].items():
                if isinstance(v, (str, int, float, bool)) and not isinstance(v, complex):
                    vdef[str(vid)] = v
            if vdef:
                entry["variant_defaults"] = vdef
        if virtual:
            entry["virtual"] = True
        if item.get("hidden"):
            entry["hidden"] = True
        if item.get("advanced"):
            entry["advanced"] = True
        out.append(entry)
    return out


def replace_fields(wf_id: str, fields, prompt_slot=...) -> dict:
    """整体替换某个工作流的 fields（面板的字段编辑器用）。"""
    cleaned = validate_fields(fields)
    keys = {f["key"] for f in cleaned}
    slot = None
    if prompt_slot is not ...:
        slot = str(prompt_slot or "").strip() or None
        if slot and slot not in keys:
            raise CliError(E_BAD_PARAM, f"prompt_slot={slot} 不在字段表里")

    def mutate(data: dict) -> None:
        data["fields"] = cleaned
        if prompt_slot is not ...:
            data["prompt_slot"] = slot

    registry.update_spec_file(wf_id, mutate)
    return registry.describe(registry.get(wf_id), full=False)


def run_list(args) -> int:
    items = registry.load_all()
    default_id = str(config.load().get("default_workflow") or "")
    out = [
        {
            "id": s["id"],
            "name": s.get("name"),
            "prompt_slot": s.get("prompt_slot"),
            "fields": len(s.get("fields", [])),
            "description": s.get("description", ""),
            "source": s.get("_source", "user"),
            "default": s["id"] == default_id,
        }
        for s in items.values()
    ]
    out.sort(key=lambda x: (not x["default"], x["source"] != "builtin", x["id"]))
    human = "\n".join(
        f"{'*' if x['default'] else ' '}{x['id']:<14} {x['name']:<24} {x['fields']} 个参数  "
        f"[{x['source']}]  {x['description']}"
        for x in out
    ) or "（还没有注册工作流）"
    human += "\n\n  * = 面板默认调用的工作流（config.json 的 default_workflow）"
    bad = registry.load_errors()
    if bad:
        human += "\n\n⚠ 跳过了 " + str(len(bad)) + " 个写坏的文件：\n" + "\n".join(
            f"  ✗ {b['file']}: {b['error']}" for b in bad
        )
    emit_ok({"count": len(out), "default": default_id, "workflows": out, "invalid": bad},
            human=human, as_json=not args.human)
    return 0


def _fill_lookup_options(fields: list[dict], graph: dict) -> int:
    """从 /object_info 拉 select 字段的可选值（ComfyUI 离线时静默跳过）。"""
    from ..comfy import ComfyClient, list_options

    c = ComfyClient(timeout=5)
    cache: dict[str, dict] = {}
    filled = 0
    for f in fields:
        lk = f.get("lookup")
        if not lk:
            continue
        node = graph.get(str(lk[0])) or {}
        cls = node.get("class_type")
        if not cls:
            continue
        if cls not in cache:
            try:
                from urllib.parse import quote

                cache[cls] = c.get(f"/object_info/{quote(str(cls), safe='')}") or {}
            except Exception:
                cache[cls] = {}
        opts = list_options(cache[cls], cls, lk[1])
        if opts:
            f["options"] = opts
            f["options_count"] = len(opts)
            filled += 1
    return filled


def _short(v, n: int = 60) -> str:
    s = str(v).replace("\n", "\\n")
    return s if len(s) <= n else f"{s[:n]}…（共 {len(s)} 字）"


def run_show(args) -> int:
    spec = registry.get(args.id)
    d = registry.describe(spec, full=True)

    if not getattr(args, "offline", False):
        try:
            d["options_filled"] = _fill_lookup_options(d["fields"], registry.load_graph(spec))
        except Exception:
            d["options_filled"] = 0

    slot = spec.get("prompt_slot")
    ex = {"argv": ["comfyctl", "run-wait", spec["id"]]}
    if slot:
        ex["argv"] += ["--set", f'{slot}=""']

    added = 0
    for f in d["fields"]:
        if added >= 3:
            break
        if f["key"] == slot:
            continue
        if f.get("type") in ("text", "textarea"):
            continue
        sample = f.get("default")
        if sample in (None, "", []):
            if f.get("options"):
                sample = f["options"][0]
            elif f.get("type") in ("int", "float", "seed"):
                sample = f.get("min", 0)
            else:
                continue
        ex["argv"] += ["--set", f"{f['key']}={sample}"]
        added += 1
    d["example"] = " ".join(ex["argv"])
    d["example_note"] = '长提示词改用 --json-params \'{"key":"..."}\'，或在 Windows 下用 --params-file。'

    human_lines = [f"{d['id']} · {d['name']}", d.get("description", ""), f"提示词字段：{slot}", "参数："]
    for f in d["fields"]:
        rng = ""
        if "min" in f and "max" in f:
            rng = f"  [{f['min']}..{f['max']}]"
        default = f.get("default")
        if f.get("type") == "loras" and isinstance(default, list):
            preview = ", ".join(str(x) for x in default[:3])
            more = f" …共 {len(default)} 个" if len(default) > 3 else ""
            dflt = f"  {preview}{more}"
        elif default not in (None, ""):
            dflt = f"  default={_short(default)!r}"
        else:
            dflt = "  default=（空）"
        human_lines.append(f"  {f['key']:<12} {f.get('type',''):<9}{rng:<16}{dflt}  {f.get('label','')}")
        if f.get("options"):
            opts = [str(o) for o in f["options"]]
            more = f" ... 共 {len(opts)} 个" if len(opts) > 8 else ""
            human_lines.append(f"      可选值：{', '.join(opts[:8])}{more}")
    human_lines += ["", "示例：", d["example"], f"说明：{d['example_note']}"]
    emit_ok(d, human="\n".join(human_lines), as_json=not args.human)
    return 0


def run_path(args) -> int:
    d = Path(config.load()["_root"]) / "workflows"
    emit_ok({"path": str(d)}, human=str(d), as_json=not args.human)
    return 0


def _ui2api() -> Path | None:
    """找 ui2api 转换脚本（本项目的 tools/ 优先）。"""
    root = Path(config.load()["_root"])
    for cand in (
        root / "tools" / "ui2api.py",
        root.parent / "comfyui-mobile" / "tools" / "ui2api.py",
    ):
        if cand.exists():
            return cand
    return None


def run_import(args) -> int:
    src = Path(args.ui_json)
    if not src.exists():
        raise CliError(E_WF_INVALID, f"找不到文件：{src}")
    if src.suffix.lower() != ".json":
        raise CliError(E_WF_INVALID, f"只接受 .json：{src.name}")
    if not registry.valid_id(str(args.id or "")):
        raise CliError(
            E_BAD_PARAM,
            f"工作流 id 不合法：{args.id!r}",
            hint="不能用路径分隔符、盘符、.. 或 Windows 保留名。",
        )

    conv = _ui2api()
    if not conv:
        raise CliError(
            E_WF_INVALID,
            "找不到 ui2api.py",
            hint="它应该在 agent-bridge/tools/ui2api.py；确认项目完整。",
        )

    tmp_dir = config.state_dir("workflow_store") / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, raw_out = tempfile.mkstemp(prefix="convert_", suffix=".api.json", dir=str(tmp_dir))
    os.close(fd)
    api_out = Path(raw_out)
    py = config.load().get("comfy_python") or sys.executable
    env = {**os.environ, "AGENT_BRIDGE_UI_ROOTS": str(src.parent) + "," + str(tmp_dir)}
    try:
        try:
            proc = subprocess.run(
                [py, str(conv), str(src), str(api_out)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=120,
            )
        except subprocess.TimeoutExpired:
            raise CliError(E_WF_INVALID, "UI → API 转换超时（120 秒）")
        except OSError as exc:
            raise CliError(E_WF_INVALID, f"无法启动转换进程：{exc}")
        if proc.returncode != 0 or not api_out.exists():
            raise CliError(
                E_WF_INVALID,
                "UI → API 转换失败",
                hint=(proc.stderr or proc.stdout or "")[-1200:],
            )
        graph = json.loads(api_out.read_text(encoding="utf-8-sig"))
    finally:
        try:
            api_out.unlink()
        except OSError:
            pass

    spec = {
        "id": args.id,
        "name": args.name or args.id,
        "description": f"从 {src.name} 导入，字段需手工补。",
        "api_file": f"{args.id}.api.json",
        "prompt_slot": None,
        "fields": [],
        "defaults": {},
        "checkpoint_hint": "fields 还没填，先 `setup import` 自动推断，或手工补 fields 再 run；节点结构见 graph。",
        "_graph_nodes": {k: v.get("class_type") for k, v in graph.items()},
    }
    fp = registry.register(spec, overwrite=args.force, graph=graph)

    # 源画布旁路保存：失败只记提示
    src_copy = fp.parent / f"_src_{args.id}.ui.json"
    warning = ""
    try:
        if src.resolve() != src_copy.resolve():
            shutil.copy2(src, src_copy)
    except OSError as exc:
        warning = f"源工作流复制失败：{exc}"

    from .. import workflow_store

    try:
        api_file = str(workflow_store.resolve_graph(registry.get(args.id)))
    except CliError:
        api_file = str(fp.parent / f"{args.id}.api.json")
    emit_ok(
        {"id": args.id, "spec_file": str(fp), "api_file": api_file,
         "ui_source": str(src_copy) if not warning else "", "nodes": len(graph),
         "warning": warning},
        human=f"已导入 {args.id}（{len(graph)} 个节点，源画布存到 {src_copy.name}）。下一步：编辑 {fp} 补 fields。"
        + (f"\n警告：{warning}" if warning else ""),
        as_json=not args.human,
    )
    return 0


# ---------- 预检：图 vs /object_info ----------

_NUMERIC = ("INT", "FLOAT")
# 动态增长的输入组：图里写成 `values.a` / `values.b`，声明处只有一个 `values`。
_AUTOGROW = "COMFY_AUTOGROW_V3"


def _is_autogrow(raw) -> bool:
    return (
        isinstance(raw, (list, tuple))
        and bool(raw)
        and str(raw[0]).upper() == _AUTOGROW
    )


def _input_spec(raw) -> tuple[str, list | None, dict]:
    """拆开 object_info 的输入声明 → (类型名, 下拉候选, 约束字典)。

    三种形态都见过：`["INT", {"min":1}]`、`[["a","b"], {...}]`（旧的 COMBO 写法）、
    `["COMBO", {"options": [...]}]`（新的 COMBO 写法）。
    """
    if not isinstance(raw, (list, tuple)) or not raw:
        return "", None, {}
    head = raw[0]
    opts = raw[1] if len(raw) > 1 and isinstance(raw[1], dict) else {}
    if isinstance(head, list):
        return "COMBO", list(head), opts
    if str(head).upper() == "COMBO":
        return "COMBO", list(opts.get("options") or []), opts
    return str(head), None, opts


def _suggest(value, options: list, n: int = 3) -> list:
    """值不在下拉里时给几条最像的候选（包含 / 被包含关系）。"""
    text = str(value).lower()
    if not text:
        return []
    hits = []
    for opt in options:
        o = str(opt).lower()
        if text in o or o in text:
            hits.append(str(opt))
        if len(hits) >= n:
            break
    return hits


def validate_graph(graph: dict, object_info: dict, max_errors: int = 50) -> dict:
    """拿 `/object_info` 当权威，检查一张 API 图能不能在这台机器上跑。

    只做本地能查实的事：节点类是否存在、必填输入齐不齐、连线指向是否有效、
    下拉值是否在候选里、数值是否越界。查不了的（比如输出槽位下标）留给 ComfyUI。
    """
    errors: list[dict] = []
    warnings: list[dict] = []
    checked = 0

    def add(bucket: list, node_id, cls, code: str, message: str, **extra) -> None:
        if len(bucket) >= max_errors:
            return
        item = {"node": str(node_id), "class_type": cls, "code": code, "message": message}
        item.update(extra)
        bucket.append(item)

    for node_id, node in graph.items():
        if not isinstance(node, dict):
            add(errors, node_id, "", "bad_node", "节点不是对象")
            continue
        cls = str(node.get("class_type") or "")
        if not cls:
            add(errors, node_id, "", "missing_class", "节点没有 class_type")
            continue
        spec = object_info.get(cls)
        if not spec:
            add(
                errors,
                node_id,
                cls,
                "unknown_node",
                f"当前 ComfyUI 没有节点类 {cls}（节点包没装或改名了）",
                hint="到 ComfyUI-Manager 查这个类属于哪个节点包，或先核对工作流导入时使用的节点定义。",
            )
            continue
        checked += 1
        inputs = node.get("inputs") or {}
        decl = spec.get("input") or {}
        required = decl.get("required") or {}
        optional = decl.get("optional") or {}
        known = {**optional, **required}

        for name in required:
            if name not in inputs:
                # autogrow 组只有真的一个子项都没有才算缺
                if _is_autogrow(required[name]) and any(
                    str(k).startswith(f"{name}.") for k in inputs
                ):
                    continue
                add(
                    errors,
                    node_id,
                    cls,
                    "missing_input",
                    f"{cls}.{name} 是必填项，图里没有给值",
                    input=name,
                )

        for name, value in inputs.items():
            raw = known.get(name)
            if raw is None:
                parent = name.rpartition(".")[0]
                if parent and _is_autogrow(known.get(parent)):
                    continue
                # 节点兼容目录登记的动态输入（Any Switch 的 any_N、Join 的
                # string_N、LoraManager 的可选 clip 等）不当作未知输入。
                if node_catalog.accepts_dynamic_input(cls, name):
                    continue
                add(
                    warnings,
                    node_id,
                    cls,
                    "unexpected_input",
                    f"{cls} 不认识输入 {name}（可能是新版本加了 / 老版本删了）",
                    input=name,
                )
                continue
            # 连线：[上游节点 id, 输出槽]。槽位必须是 int，否则可能只是某个
            # 刚好两元素的列表型 widget 值，别误报成断链。
            if (
                isinstance(value, (list, tuple))
                and len(value) == 2
                and isinstance(value[1], int)
                and not isinstance(value[1], bool)
            ):
                target = str(value[0])
                if target not in graph:
                    add(
                        errors,
                        node_id,
                        cls,
                        "broken_link",
                        f"{cls}.{name} 连到了不存在的节点 {target}",
                        input=name,
                    )
                continue
            typ, options, opts = _input_spec(raw)
            if typ == "COMBO":
                if isinstance(value, dict):     # LoraManager 的 {"__value__": [...]}
                    continue
                if options and value not in options:
                    add(
                        errors,
                        node_id,
                        cls,
                        "bad_option",
                        f"{cls}.{name} 的值 {value!r} 不在可选项里",
                        input=name,
                        suggestions=_suggest(value, options),
                    )
                continue
            if typ in _NUMERIC and isinstance(value, (int, float)) and not isinstance(value, bool):
                lo, hi = opts.get("min"), opts.get("max")
                if lo is not None and value < lo:
                    add(errors, node_id, cls, "out_of_range",
                        f"{cls}.{name} = {value}，小于下限 {lo}", input=name)
                if hi is not None and value > hi:
                    add(errors, node_id, cls, "out_of_range",
                        f"{cls}.{name} = {value}，大于上限 {hi}", input=name)

    return {
        "valid": not errors,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "checked_nodes": checked,
        "total_nodes": len(graph),
        "errors": errors,
        "warnings": warnings,
    }


def _load_params(args) -> dict:
    params: dict = {}
    pf = getattr(args, "params_file", None)
    if pf:
        fp = Path(pf)
        if not fp.exists():
            raise CliError(E_BAD_PARAM, f"参数文件不存在：{fp}")
        try:
            obj = json.loads(fp.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise CliError(E_BAD_PARAM, f"{fp.name} 不是合法 JSON：{exc}")
        if not isinstance(obj, dict):
            raise CliError(E_BAD_PARAM, "参数文件必须是 JSON 对象")
        params.update(obj)
    jp = getattr(args, "json_params", None)
    if jp:
        try:
            obj = json.loads(jp)
        except json.JSONDecodeError as exc:
            raise CliError(E_BAD_PARAM, f"--json-params 不是合法 JSON：{exc}")
        if not isinstance(obj, dict):
            raise CliError(E_BAD_PARAM, "--json-params 必须是 JSON 对象")
        params.update(obj)
    return params


def run_validate(args) -> int:
    from ..comfy import ComfyClient

    spec = registry.get(args.id)
    params = _load_params(args)
    registry.validate_param_shape(spec, params)
    graph = registry.apply_values(registry.load_graph(spec, params), spec, params)

    c = ComfyClient(timeout=10)
    if not c.alive():
        raise CliError(
            E_COMFY_DOWN,
            f"ComfyUI 没在跑，无法预检（{c.base_url}）",
            hint="预检要对着真实的 /object_info 比对；先 `comfyctl up` 或手动启动 ComfyUI。",
        )
    classes = sorted(
        {str(n.get("class_type")) for n in graph.values() if isinstance(n, dict) and n.get("class_type")}
    )
    info = c.object_info_for(classes)
    report = validate_graph(graph, info, max_errors=max(1, args.max_errors))
    report["workflow"] = spec["id"]
    report["params_applied"] = sorted(params)

    human_lines = [f"{spec['id']}：{report['checked_nodes']}/{report['total_nodes']} 个节点能对上"]
    if report["valid"]:
        human_lines.append("✓ 预检通过" + (f"（{report['warning_count']} 条提醒）" if report["warning_count"] else ""))
    else:
        human_lines.append(f"✗ {report['error_count']} 个错误：")
        for e in report["errors"][:20]:
            human_lines.append(f"  · 节点 {e['node']} {e.get('class_type','')} [{e['code']}] {e['message']}")
    for w in report["warnings"][:5]:
        human_lines.append(f"  ? 节点 {w['node']} [{w['code']}] {w['message']}")

    emit_ok(report, human="\n".join(human_lines), as_json=not args.human)
    return 0 if report["valid"] else 1


# ---------- 画布说明节点 ----------

_NOTE_TYPES = ("Note", "MarkdownNote")


def extract_notes(data: dict) -> list[dict]:
    """从 UI 格式工作流里抽出 Note / MarkdownNote 的文字。

    说明节点是作者写在画布上的使用文档（触发词、模型下载地址、注意事项），
    ComfyUI 的 API 格式导出会把它们丢掉，所以只能读 UI 格式原件。
    """
    notes: list[dict] = []
    for node in data.get("nodes") or []:
        if not isinstance(node, dict) or node.get("type") not in _NOTE_TYPES:
            continue
        wv = node.get("widgets_values") or []
        text = ""
        if isinstance(wv, list) and wv:
            text = str(wv[0] or "")
        elif isinstance(wv, str):
            text = wv
        if not text:
            text = str(node.get("text") or "")
        notes.append(
            {
                "id": node.get("id"),
                "type": node.get("type"),
                "title": node.get("title") or "",
                "text": text,
                "pos": node.get("pos"),
                "size": node.get("size"),
            }
        )
    return notes


def run_notes(args) -> int:
    fp = Path(args.ui_json)
    if not fp.exists():
        raise CliError(
            E_NOT_FOUND,
            f"找不到文件：{fp}",
            hint="要 ComfyUI 导出的 UI 格式（带 nodes 的那个），不是 API 格式。",
        )
    try:
        data = json.loads(fp.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise CliError(E_WF_INVALID, f"{fp.name} 解析失败：{exc}")
    if not isinstance(data, dict) or "nodes" not in data:
        raise CliError(
            E_WF_INVALID,
            f"{fp.name} 不是 UI 格式工作流（没有 nodes 数组）",
            hint="API 格式导出会把说明节点丢掉；请在 ComfyUI 里重新导出 UI 格式。",
        )
    notes = extract_notes(data)
    human = "\n\n".join(
        f"[{n['id']}] {n.get('title') or n['type']}\n{n['text']}" for n in notes
    ) or "（没有说明节点）"
    emit_ok({"file": str(fp), "count": len(notes), "notes": notes}, human=human, as_json=not args.human)
    return 0
