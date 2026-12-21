# -*- coding: utf-8 -*-
"""把 ComfyUI 的 UI 格式工作流 json 转成 API 格式 graph。

转换核心统一复用 plugins/toolflow/toolflow_core/uiconvert.py，避免两份实现漂移；
本文件只保留独立 CLI 入口、路径白名单、object_info 抓取与输出打印。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

ALLOWED_SCHEMES = {"http", "https"}
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}

PROJECT_ROOT = Path(__file__).resolve().parents[1]
for _path in (PROJECT_ROOT / "plugins" / "toolflow", PROJECT_ROOT / "py"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))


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
    host_text = f"[{host}]" if ":" in host else host
    return f"{parsed.scheme}://{host_text}:{port}/object_info"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_object_info(base: str) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    with opener.open(object_info_url(base), timeout=30) as resp:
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


def build(ui: dict, object_info: dict) -> dict:
    from toolflow_core import uiconvert

    result = uiconvert.convert(ui, object_info, strict=False)
    graph = result.get("graph")
    if not isinstance(graph, dict):
        graph = {}
    for cls in result.get("missing_classes") or []:
        print(f"[warn] 节点类 {cls} 在 /object_info 里查不到，相关节点已跳过", file=sys.stderr)
    for warning in result.get("warnings") or []:
        if isinstance(warning, str):
            print(f"[warn] {warning}", file=sys.stderr)
    return graph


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
