"""toolflow 的本地状态：analysis 缓存、stale 判定、摘要投影。"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path

from agentbridge import config
from agentbridge.workflow_store import _atomic_replace, safe_id

_lock = threading.RLock()
STATE_SUB = "toolflow"


def analysis_dir() -> Path:
    d = config.state_dir(STATE_SUB) / "analysis"
    d.mkdir(parents=True, exist_ok=True)
    return d


def analysis_path(wf_id: str) -> Path:
    return analysis_dir() / f"{safe_id(wf_id)}.json"


def read_analysis(wf_id: str) -> dict | None:
    fp = analysis_path(wf_id)
    if not fp.is_file():
        return None
    with _lock:
        try:
            data = json.loads(fp.read_text(encoding="utf-8-sig"))
        except Exception:
            return None
    return data if isinstance(data, dict) else None


def write_analysis(wf_id: str, data: dict) -> Path:
    fp = analysis_path(wf_id)
    fp.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        fd, tmp = tempfile.mkstemp(prefix=fp.name + ".", suffix=".tmp", dir=str(fp.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(data, ensure_ascii=False, indent=2))
            _atomic_replace(Path(tmp), fp)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    return fp


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def is_stale(data: dict, spec: dict, graph_path: Path) -> bool:
    if not data:
        return True
    try:
        if spec.get("_file") and data.get("spec_sha256"):
            if file_sha256(Path(spec["_file"])) != data["spec_sha256"]:
                return True
        if graph_path.is_file() and data.get("api_sha256"):
            if file_sha256(graph_path) != data["api_sha256"]:
                return True
    except OSError:
        return True
    return False


def summary(data: dict | None) -> dict:
    """只给计数/状态/哈希，不包含提示词正文或路径。"""
    if not data:
        return {"status": "missing"}
    prompts = data.get("prompts") or {}
    stacks = (data.get("lora") or {}).get("stacks") or []
    assets = data.get("assets") or []
    return {
        "status": data.get("status") or "ok",
        "source_format": data.get("source_format"),
        "node_count": (data.get("source") or {}).get("nodes"),
        "prompt_count": sum(
            len((prompts.get(k) or {}).get("sources") or []) for k in ("positive", "negative")
        ) + len(prompts.get("others") or []) + len(prompts.get("bypassed_sources") or []),
        "prompt_length": len(prompts.get("composed_text") or ""),
        "prompt_sha256": hashlib.sha256((prompts.get("composed_text") or "").encode("utf-8")).hexdigest()
        if prompts.get("composed_text")
        else "",
        "lora_stack_count": len(stacks),
        "lora_items": sum(len(s.get("items") or []) for s in stacks),
        "lora_bypassed": sum(1 for s in stacks if s.get("bypassed")),
        "asset_count": len(assets),
        "asset_missing": sum(1 for a in assets if a.get("status") == "missing"),
        "warnings": len(data.get("warnings") or []),
    }
