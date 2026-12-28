"""工作流整理元数据与依赖清单导出（K-15）。

- 元数据独立保存在 `.state/workflows/meta.json`，不改 workflow JSON 本体；
- 损坏的元数据文件会改名留存并回退为空表，不影响工作流加载；
- 依赖清单从工作流图提取节点类名与模型/LoRA 引用（只做解析，不猜缺失节点）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

from agentbridge import config, node_catalog, registry
from agentbridge.output import CliError

_MAX_META = 4096
_MODEL_EXT = r"(?:safetensors|ckpt|pt|pt2|pth|bin|gguf|onnx)"
_MODEL_RE = re.compile(r"([A-Za-z0-9_\- .+()\[\]]{1,200}\." + _MODEL_EXT + r")", re.I)
_LORA_TOKEN_RE = re.compile(r"<lora:([^:>]+)(?::[^>]*)?>", re.I)
_ALLOWED_FIELDS = {"favorite", "tags", "note", "cover", "order"}


def _meta_path() -> Path:
    return config.state_dir("workflows") / "meta.json"


def _valid_id(wf_id) -> bool:
    return isinstance(wf_id, str) and bool(wf_id) and len(wf_id) <= 80 and bool(registry.valid_id(wf_id))


def _require_workflow(wf_id: str) -> dict:
    if not _valid_id(wf_id):
        raise CliError("bad_param", "工作流 id 不合法")
    try:
        return registry.get(wf_id)
    except CliError:
        raise CliError("not_found", f"没有注册名为 {wf_id} 的工作流") from None


def _quarantine(path: Path) -> str:
    dest = path.with_name(path.name + f".corrupt-{int(time.time())}")
    try:
        path.replace(dest)
        return dest.name
    except OSError:
        return ""


def load_store() -> dict:
    path = _meta_path()
    if not path.exists():
        return {"version": 1, "workflows": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        _quarantine(path)
        return {"version": 1, "workflows": {}}
    if not isinstance(data, dict) or not isinstance(data.get("workflows"), dict):
        _quarantine(path)
        return {"version": 1, "workflows": {}}
    clean = {}
    for wid, item in data["workflows"].items():
        if isinstance(wid, str) and _valid_id(wid) and isinstance(item, dict):
            clean[wid] = _clean_stored(item)
    return {"version": 1, "workflows": clean}


def _clean_stored(raw: dict) -> dict:
    out = {}
    if raw.get("favorite") is True:
        out["favorite"] = True
    tags = raw.get("tags")
    if isinstance(tags, list):
        clean_tags = []
        for tag in tags:
            if isinstance(tag, str):
                text = tag.strip()[:24]
                if text and text not in clean_tags and len(clean_tags) < 20:
                    clean_tags.append(text)
        if clean_tags:
            out["tags"] = clean_tags
    if isinstance(raw.get("note"), str) and raw["note"].strip():
        out["note"] = raw["note"][:2000]
    if isinstance(raw.get("cover"), str) and raw["cover"].strip():
        out["cover"] = raw["cover"][:300]
    if type(raw.get("order")) is int and 0 <= raw["order"] <= 100000:
        out["order"] = raw["order"]
    if isinstance(raw.get("updated_at"), (int, float)):
        out["updated_at"] = raw["updated_at"]
    return out


def _save_store(store: dict) -> Path:
    path = _meta_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(store, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return path


def list_meta() -> dict:
    store = load_store()
    workflows = store["workflows"]
    if len(workflows) > _MAX_META:
        workflows = dict(list(workflows.items())[:_MAX_META])
    return workflows


def get_meta(wf_id: str) -> dict:
    _require_workflow(wf_id)
    return dict(load_store()["workflows"].get(wf_id) or {})


def _clean_changes(changes: dict) -> dict:
    if not isinstance(changes, dict) or not changes:
        raise CliError("bad_param", "缺少要保存的元数据字段")
    unknown = set(changes) - _ALLOWED_FIELDS
    if unknown:
        raise CliError("bad_param", "未知元数据字段：" + ", ".join(sorted(unknown)[:5]))
    out = {}
    if "favorite" in changes:
        if type(changes["favorite"]) is not bool:
            raise CliError("bad_param", "favorite 必须是布尔值")
        out["favorite"] = changes["favorite"]
    if "tags" in changes:
        tags = changes["tags"]
        if not isinstance(tags, list) or len(tags) > 20:
            raise CliError("bad_param", "tags 必须是最多 20 项的列表")
        clean = []
        for tag in tags:
            if not isinstance(tag, str):
                raise CliError("bad_param", "tag 必须是字符串")
            text = tag.strip()
            if len(text) > 24 or re.search(r"[\x00-\x1f\x7f<>]", text):
                raise CliError("bad_param", f"tag 不合法：{text[:30]!r}")
            if text and text not in clean:
                clean.append(text)
        out["tags"] = clean
    if "note" in changes:
        note = changes["note"]
        if not isinstance(note, str) or len(note) > 2000 or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", note):
            raise CliError("bad_param", "note 必须是最多 2000 字文本")
        out["note"] = note
    if "cover" in changes:
        cover = changes["cover"]
        if not isinstance(cover, str) or len(cover) > 300 or re.search(r"[\x00-\x1f\x7f<>]", cover):
            raise CliError("bad_param", "cover 必须是最多 300 字文本")
        out["cover"] = cover.strip()
    if "order" in changes:
        order = changes["order"]
        if type(order) is not int or not 0 <= order <= 100000:
            raise CliError("bad_param", "order 必须是 0..100000 的整数")
        out["order"] = order
    return out


def update_meta(wf_id: str, changes: dict) -> dict:
    _require_workflow(wf_id)
    clean = _clean_changes(changes)
    store = load_store()
    current = dict(store["workflows"].get(wf_id) or {})
    for key, value in clean.items():
        if key == "tags" and not value:
            current.pop("tags", None)
        elif key == "favorite" and value is False:
            current.pop("favorite", None)
        elif key == "cover" and not value:
            current.pop("cover", None)
        elif key == "note" and not value:
            current.pop("note", None)
        else:
            current[key] = value
    current["updated_at"] = time.time()
    if set(current) == {"updated_at"}:
        store["workflows"].pop(wf_id, None)
    else:
        store["workflows"][wf_id] = current
    _save_store(store)
    return {"workflow": wf_id, "meta": current}


def _collect_strings(value, out: list[str], limit: int = 2000):
    if len(out) >= limit:
        return
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for item in value.values():
            _collect_strings(item, out, limit)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_strings(item, out, limit)


def _classify_model(key: str, name: str, raw_text: str = "") -> str:
    k = (key or "").lower()
    n = (name or "").lower()
    if "lora" in k or "lora" in n or "<lora:" in (raw_text or "").lower():
        return "loras"
    if "vae" in k or "vae" in n:
        return "vae"
    if "control" in k or "control" in n:
        return "controlnet"
    if "upscale" in k or "esrgan" in n or "realesrgan" in n:
        return "upscale_models"
    if "clip_vision" in k:
        return "clip_vision"
    if "clip" in k or "text_encoder" in k or "t5" in n or "clip" in n:
        return "text_encoders"
    if "embedding" in k or "embedding" in n:
        return "embeddings"
    if "ckpt" in k or "checkpoint" in k or "checkpoint" in n:
        return "checkpoints"
    if "unet" in k or "diffusion" in k:
        return "diffusion_models"
    return "other"


def analyze_dependencies(wf_id: str) -> dict:
    """从工作流图提取节点类名与模型/LoRA 引用清单（只比较已解析字段）。"""
    spec = _require_workflow(wf_id)
    graph = registry.load_graph(spec)
    classes: dict[str, int] = {}
    missing_known: set[str] = set()
    models: dict[str, set[str]] = {
        "checkpoints": set(), "diffusion_models": set(), "text_encoders": set(),
        "loras": set(), "vae": set(), "controlnet": set(), "upscale_models": set(),
        "embeddings": set(), "clip_vision": set(), "other": set(),
    }
    catalog = node_catalog.CATALOG
    if isinstance(graph, dict):
        for node in graph.values():
            if not isinstance(node, dict):
                continue
            cls = node.get("class_type")
            if isinstance(cls, str) and cls:
                classes[cls] = classes.get(cls, 0) + 1
                if cls not in catalog:
                    missing_known.add(cls)
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            strings: list[str] = []
            _collect_strings(inputs, strings)
            for key, value in inputs.items():
                if isinstance(value, str):
                    _scan_value(str(key), value, models)
                elif isinstance(value, dict):
                    for subkey, subval in value.items():
                        if isinstance(subval, str):
                            _scan_value(str(key) + "." + str(subkey), subval, models)
    return {
        "workflow": wf_id,
        "name": spec.get("name") or wf_id,
        "generated_at": time.time(),
        "classes": [{"class_type": k, "count": classes[k]} for k in sorted(classes)],
        "node_count": sum(classes.values()),
        "models": {k: sorted(v) for k, v in models.items()},
        "missing_from_builtin_catalog": sorted(missing_known),
    }


def _scan_value(key: str, value: str, models: dict[str, set[str]]):
    text = value.strip()
    if not text:
        return
    for match in _LORA_TOKEN_RE.finditer(text):
        name = match.group(1).strip()
        if name and len(name) <= 200:
            models["loras"].add(name)
    for match in _MODEL_RE.finditer(text):
        name = match.group(1).strip()
        if name:
            if any(token in name for token in ("<", ">", "\n")):
                continue
            category = _classify_model(key, name, text)
            models.setdefault(category, set()).add(name)


def format_dependencies(dep: dict) -> str:
    lines = [f"工作流：{dep.get('name')}（{dep.get('workflow')}）", f"节点数：{dep.get('node_count')}", "", "节点类名："]
    for row in dep.get("classes") or []:
        lines.append(f"  - {row['class_type']} × {row['count']}")
    lines.append("")
    lines.append("模型 / LoRA 引用：")
    labels = {
        "checkpoints": "检查点", "diffusion_models": "扩散模型", "text_encoders": "文本编码器",
        "loras": "LoRA", "vae": "VAE", "controlnet": "ControlNet", "upscale_models": "放大模型",
        "embeddings": "Embedding", "clip_vision": "CLIP Vision", "other": "其他",
    }
    total = 0
    for key, label in labels.items():
        items = (dep.get("models") or {}).get(key) or []
        if items:
            total += len(items)
            lines.append(f"  {label}：")
            for item in items:
                lines.append(f"    - {item}")
    if not total:
        lines.append("  （未解析到模型文件引用）")
    if dep.get("missing_from_builtin_catalog"):
        lines.append("")
        lines.append("内置节点目录未登记（可能来自第三方节点包）：")
        for cls in dep["missing_from_builtin_catalog"]:
            lines.append(f"  - {cls}")
    return "\n".join(lines)
