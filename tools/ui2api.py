# -*- coding: utf-8 -*-
"""把 ComfyUI 的 UI 格式工作流 json 转成 API 格式 graph。"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

WIDGET_TYPES = {"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO"}
WRAPPED_LIST_TYPES = {"LORAS", "LORA_STACK"}
SKIP_TYPES = {"Note", "MarkdownNote", "Reroute", "PrimitiveNode", "mute"}
MODE_MUTED = 2
MODE_BYPASS = 4

ALLOWED_SCHEMES = {"http", "https"}
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _allowed_roots() -> tuple[Path, ...]:
    roots = [PROJECT_ROOT, Path.cwd()]
    for extra in os.environ.get("AGENT_BRIDGE_UI_ROOTS", "").replace(";", ",").split(","):
        if extra.strip():
            roots.append(Path(extra.strip()).expanduser().resolve())
    return tuple(roots)


ALLOWED_ROOTS = _allowed_roots()


def object_info_url(base: str) -> str:
    parsed = urlparse(base)
    if parsed.scheme not in ALLOWED_SCHEMES:
        raise SystemExit(f": http/https, got {parsed.scheme!r}")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_HOSTS:
        raise SystemExit(f": ComfyUI ({sorted(ALLOWED_HOSTS)}), got {host!r}")
    port = parsed.port or 8188
    return f"{parsed.scheme}://{host}:{port}/object_info"


def fetch_object_info(base: str) -> dict:
    with urllib.request.urlopen(object_info_url(base), timeout=30) as resp:
        return json.load(resp)


def safe_file(raw: str) -> Path:
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    p = p.resolve()
    for root in ALLOWED_ROOTS:
        if p.is_relative_to(root):
            return p
    allowed = "、".join(str(r) for r in ALLOWED_ROOTS)
    raise SystemExit(f": {p} ({allowed})")


SEED_CONTROLS = {"fixed", "increment", "decrement", "randomize"}


def widget_specs(info: dict, linked_names: set[str] | None = None) -> list[tuple[str, dict, bool]]:
    """按节点声明顺序列出所有 widget 形输入。

    `linked_names` 只影响返回值过滤，不参与定位：UI 的 widgets_values 里
    **链接化后的 widget 仍然占一个槽位**，先按全量规格对位、再决定取链接还是取值，
    否则一旦有 widget 被转成输入，后面所有值都会整体错位。
    """
    specs: list[tuple[str, dict, bool]] = []
    inp = (info or {}).get("input", {})
    for section in ("required", "optional"):
        for name, spec in (inp.get(section) or {}).items():
            if not isinstance(spec, list) or not spec:
                continue
            typ = spec[0]
            opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
            is_widget = isinstance(typ, list) or (
                isinstance(typ, str) and typ in WIDGET_TYPES and not opts.get("forceInput")
            )
            if not is_widget:
                continue
            specs.append((name, opts, bool(opts.get("control_after_generate"))))
    if linked_names is None:
        return specs
    return [s for s in specs if s[0] not in linked_names]


def build(ui: dict, object_info: dict) -> dict:
    nodes = {n["id"]: n for n in ui.get("nodes", [])}
    link_src: dict[int, tuple[int, int]] = {}
    for link in ui.get("links", []) or []:
        # [link_id, origin_node, origin_slot, target_node, target_slot, type]
        if isinstance(link, dict):
            link_src[link["id"]] = (link["origin_id"], link["origin_slot"])
        else:
            link_src[link[0]] = (link[1], link[2])

    def resolve(link_id: int, depth: int = 0) -> tuple[int, int] | None:
        if depth > 32 or link_id not in link_src:
            return None
        nid, slot = link_src[link_id]
        node = nodes.get(nid)
        if node is None:
            return None
        if node.get("type") == "Reroute":
            upstream = (node.get("inputs") or [{}])[0].get("link")
            if upstream is None:
                return None
            return resolve(upstream, depth + 1)
        return nid, slot

    api: dict[str, dict] = {}
    for nid, node in nodes.items():
        ctype = node.get("type")
        if ctype in SKIP_TYPES or node.get("mode") == MODE_MUTED:
            continue
        info = object_info.get(ctype)
        if info is None:
            print(f"[warn] 节点 {nid}（{ctype}）在 /object_info 里查不到，跳过它的默认值推断", file=sys.stderr)
            continue

        inputs: dict[str, object] = {}
        linked_names: set[str] = set()
        for slot in node.get("inputs") or []:
            link_id = slot.get("link")
            if link_id is None:
                continue
            src = resolve(link_id)
            if src is None:
                continue
            name = slot.get("name")
            linked_names.add(name)
            inputs[name] = [str(src[0]), src[1]]

        if node.get("mode") == MODE_BYPASS:
            api[str(nid)] = {
                "class_type": ctype,
                "inputs": inputs,
                "_meta": {"title": node.get("title") or ctype, "_bypass": True},
            }
            continue

        wv = node.get("widgets_values")
        if isinstance(wv, dict):
            for k, v in wv.items():
                if k not in linked_names:
                    inputs[k] = v
        else:
            values = list(wv or [])
            idx = 0
            for name, opts, takes_control in widget_specs(info):
                if idx >= len(values):
                    break
                val = values[idx]
                idx += 1
                # 有的自定义节点（AnimaV5RandomPrompt 这类）界面上有「生成后」下拉，
                # 但 INPUT_TYPES 里没声明 control_after_generate，值仍然占一位。
                # 名字里带 seed 且下一位确实是 fixed/randomize… 就吞掉它。
                seedish = takes_control or ("seed" in name.lower())
                if seedish and idx < len(values) and values[idx] in SEED_CONTROLS:
                    idx += 1
                if name in linked_names:
                    continue
                inputs[name] = val
            leftover = [
                v for v in values[idx:]
                if not (isinstance(v, dict) and "version" in v)
            ]
            if leftover:
                required_specs = (info or {}).get("input", {}).get("required") or {}
                unfilled = [
                    (name, required_specs[name][0] if isinstance(required_specs[name], list)
                     and required_specs[name] else None)
                    for name in required_specs
                    if name not in inputs and name not in linked_names
                ]
                for (name, typ), val in zip(unfilled, leftover):
                    if typ in WRAPPED_LIST_TYPES and isinstance(val, list):
                        val = {"__value__": val}
                    inputs[name] = val

        api[str(nid)] = {
            "class_type": ctype,
            "inputs": inputs,
            "_meta": {"title": node.get("title") or ctype},
        }
    return api


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--comfy", default="http://127.0.0.1:8188")
    args = ap.parse_args()

    src_path = safe_file(args.src)
    dst_path = safe_file(args.dst)
    ui = json.loads(src_path.read_text(encoding="utf-8"))
    if "nodes" not in ui:
        print("UI", file=sys.stderr)
        return 2
    info = fetch_object_info(args.comfy)
    api = build(ui, info)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_text(json.dumps(api, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{dst_path}, total {len(api)} nodes")
    for nid, n in api.items():
        print(f"  {nid:>4} {n['class_type']:<28} title={n['_meta']['title']} "
              f"inputs={list(n['inputs'].keys())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
