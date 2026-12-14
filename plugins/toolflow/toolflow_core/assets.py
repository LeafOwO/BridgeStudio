"""本机资产清单与匹配：/models ∪ LoRA 扫描 ∪ 文件系统。"""

from __future__ import annotations

from pathlib import Path

from agentbridge import config

FOLDERS = {
    "checkpoint": ("checkpoints",),
    "unet": ("diffusion_models", "unet"),
    "vae": ("vae",),
    "clip": ("text_encoders", "clip"),
    "clip_vision": ("clip_vision",),
    "lora": ("loras",),
    "controlnet": ("controlnet",),
    "upscaler": ("upscale_models",),
}
EXTS = {".safetensors", ".ckpt", ".pt", ".pth", ".bin"}


def _norm(raw: str) -> str:
    return str(raw or "").replace("\\", "/").strip()


def _candidates_fs() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {k: [] for k in FOLDERS}
    base = config.path("comfy_dir")
    if not base:
        return out
    models = Path(base) / "models"
    for kind, folders in FOLDERS.items():
        for folder in folders:
            root = models / folder
            if not root.is_dir():
                continue
            for p in root.rglob("*"):
                if not p.is_file() or p.suffix.lower() not in EXTS:
                    continue
                rel = _norm(str(p.relative_to(root)))
                out[kind].append({"name": p.name, "rel": rel, "stem": p.stem, "source": "fs"})
    return out


def _candidates_comfy() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {k: [] for k in FOLDERS}
    try:
        from agentbridge.comfy import ComfyClient

        c = ComfyClient(timeout=3)
        if not c.alive():
            return out
        folders = c.get("/models") or []
        if not isinstance(folders, list):
            return out
        available = {str(x) for x in folders}
        for kind, wanted in FOLDERS.items():
            for folder in wanted:
                if folder not in available:
                    continue
                try:
                    files = c.get(f"/models/{folder}") or []
                except Exception:
                    continue
                for raw in files if isinstance(files, list) else []:
                    name = _norm(str(raw))
                    out[kind].append({
                        "name": name.rsplit("/", 1)[-1],
                        "rel": name,
                        "stem": name.rsplit("/", 1)[-1].rsplit(".", 1)[0],
                        "source": "comfy",
                    })
    except Exception:
        pass
    return out


def _candidates_lora() -> list[dict]:
    try:
        from agentbridge.services.lora import scan_loras

        rows = []
        for item in scan_loras()[:5000]:
            rel = _norm(item.get("rel") or item.get("name") or "")
            rows.append({
                "name": item.get("name") or rel,
                "rel": rel,
                "stem": str(item.get("name") or rel).rsplit("\\", 1)[-1].rsplit(".", 1)[0],
                "source": "lora",
            })
        return rows
    except Exception:
        return []


def inventory() -> dict[str, list[dict]]:
    fs = _candidates_fs()
    comfy = _candidates_comfy()
    lora = _candidates_lora()
    out: dict[str, list[dict]] = {}
    for kind in FOLDERS:
        merged: dict[str, dict] = {}
        for row in fs.get(kind, []) + comfy.get(kind, []) + (lora if kind == "lora" else []):
            key = _norm(row.get("rel") or row.get("name")).casefold()
            if key and key not in merged:
                merged[key] = row
        out[kind] = list(merged.values())
    return out


def match(kind: str, value: str, inv: dict | None = None) -> dict:
    value = _norm(value)
    rows = (inv or inventory()).get(kind) or []
    if not value:
        return {"status": "missing", "local_name": "", "candidates": []}
    vbase = value.rsplit("/", 1)[-1]
    vstem = vbase.rsplit(".", 1)[0]
    tiers: list[tuple[str, list[dict]]] = [
        ("exact_rel", [r for r in rows if _norm(r["rel"]).casefold() == value.casefold()]),
        ("exact_base", [r for r in rows if _norm(r["name"]).casefold() == vbase.casefold()]),
        ("ci_stem", [r for r in rows if str(r["stem"]).casefold() == vstem.casefold()]),
    ]
    fuzzy = [r for r in rows if vstem.casefold() in str(r["stem"]).casefold()
             or str(r["stem"]).casefold() in vstem.casefold()]
    for _tier, hit in tiers:
        if len(hit) == 1:
            local = str(hit[0]["rel"]).replace("/", chr(92))
            return {"status": "remapped" if _norm(hit[0]["rel"]).casefold() != value.casefold() else "ok",
                    "local_name": local, "candidates": []}
        if len(hit) > 1:
            return {"status": "ambiguous", "local_name": "", "candidates": [r["rel"] for r in hit[:8]]}
    return {"status": "missing", "local_name": "", "candidates": [r["rel"] for r in fuzzy[:8]]}


def resolve_analysis(analysis: dict) -> dict:
    inv = inventory()
    for asset in analysis.get("assets") or []:
        m = match(str(asset.get("kind")), str(asset.get("value")), inv)
        asset.update(m)
    for stack in (analysis.get("lora") or {}).get("stacks") or []:
        for item in stack.get("items") or []:
            m = match("lora", str(item.get("name")), inv)
            item.update({
                "status": m["status"], "local_name": m["local_name"],
                "candidates": m["candidates"], "local": m["status"] in ("ok", "remapped"),
            })
    return analysis


def filter_missing_lora(analysis: dict) -> list[dict]:
    """返回应删除的 active missing 条目 [{stack,node,index,name}]；不改图。"""
    out = []
    for stack in (analysis.get("lora") or {}).get("stacks") or []:
        if stack.get("bypassed") or stack.get("format") == "power":
            continue
        for idx, item in enumerate(stack.get("items") or []):
            if item.get("active", True) and item.get("status") == "missing":
                out.append({"stack": stack.get("node"), "index": idx, "name": item.get("name")})
    return out
