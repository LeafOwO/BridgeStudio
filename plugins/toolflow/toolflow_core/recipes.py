"""模型族识别与参数建议（只建议，不自动写）。"""

from __future__ import annotations


def _models(analysis: dict) -> list[str]:
    names = []
    for a in analysis.get("assets") or []:
        if a.get("kind") in ("unet", "checkpoint") and a.get("value"):
            names.append(str(a["value"]))
    return names


def suggest(analysis: dict) -> list[dict]:
    text = " ".join(_models(analysis)).lower()
    out: list[dict] = []
    if "moss" in text:
        out.append({
            "family": "moss",
            "basis": "unet/checkpoint 名称含 moss",
            "suggest": {"steps": 12, "cfg": 1.0, "sampler": "euler",
                        "scheduler": "simple", "denoise": 1.0},
        })
    if "krea" in text or "k2" in text:
        out.append({
            "family": "krea2",
            "basis": "unet/checkpoint 名称含 krea/k2",
            "suggest": {"steps": 8, "cfg": 1.0, "sampler": "euler",
                        "scheduler": "simple", "denoise": 1.0},
        })
    if "anima" in text:
        out.append({
            "family": "anima",
            "basis": "unet/checkpoint 名称含 anima",
            "suggest": {"steps": 20, "cfg": 4.0, "sampler": "er_sde",
                        "scheduler": "simple", "denoise": 1.0},
        })
    return out
