"""内置数据加载与用户库合并。"""
from __future__ import annotations

import copy
import json
from pathlib import Path

from .errors import PrevizError

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
GENERATOR = "bridge-studio-previz/1.0.0"
REF_ATTRIBUTION = {
    "title": "AI Pose Gallery · 中文版（ai-pose-gallery-zh）",
    "author": "原作者 ギア (@giaaibusi)，https://ai-pose-gallery.pages.dev/；中文版 Anhao，https://github.com/anhao/ai-pose-gallery-zh",
    "license": "图片、缩略图与原始数据不适用 MIT，不得商业使用；再分发/转载/再售以原作者条款为准。本插件不附带任何素材，仅供用户本地登记。",
    "upstream": [
        "https://github.com/anhao/ai-pose-gallery-zh",
        "https://ai-pose-gallery.anhao.app/",
    ],
}


def _read_json(name: str):
    path = DATA_DIR / name
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as exc:  # noqa: BLE001
        raise PrevizError("storage_error", f"内置数据损坏：{name}") from exc


def empty_library() -> dict:
    return {
        "schema_version": 1,
        "categories": {"poses": [], "views": []},
        "poses": [],
        "views": [],
        "scenes": [],
    }


def load_builtin() -> dict:
    projections = _read_json("projections.json")
    poses = _read_json("poses.json")
    views = _read_json("views.json")
    scenes = _read_json("scenes.json")
    modules = _read_json("modules.json")
    render_modes = _read_json("render_modes.json")
    sample_spec = _read_json("sample_spec.json")
    proj_list = projections.get("projections") if isinstance(projections, dict) else None
    if not isinstance(proj_list, list) or not proj_list:
        raise PrevizError("storage_error", "内置投影数据无效")
    for p in proj_list:
        for key in ("id", "name", "cat", "defaultFov", "maxFov", "cue"):
            if key not in p:
                raise PrevizError("storage_error", f"内置投影缺少字段：{key}")
    ids = [p["id"] for p in proj_list]
    if len(ids) != len(set(ids)):
        raise PrevizError("storage_error", "内置投影 ID 重复")
    if not isinstance(poses.get("legacy"), list) or not isinstance(poses.get("library"), list):
        raise PrevizError("storage_error", "内置姿势数据无效")
    if not isinstance(views.get("views"), list) or not isinstance(scenes.get("scenes"), list):
        raise PrevizError("storage_error", "内置视角/场景数据无效")
    if not isinstance(render_modes.get("modes"), list):
        raise PrevizError("storage_error", "内置渲染模式数据无效")
    if not isinstance(modules.get("modules"), list):
        raise PrevizError("storage_error", "内置模块数据无效")
    return {
        "projections": proj_list,
        "poses": {
            "categories": list(poses.get("categories") or []),
            "legacy": poses["legacy"],
            "library": poses["library"],
        },
        "views": {
            "categories": list(views.get("categories") or []),
            "views": views["views"],
        },
        "scenes": {"scenes": scenes["scenes"]},
        "modules": modules["modules"],
        "render_modes": render_modes,
        "sample_spec": sample_spec,
        "attribution": REF_ATTRIBUTION,
    }


def _merge_categories(builtin_cats: list, custom_cats: list) -> list:
    out = [dict(c) for c in builtin_cats]
    known = {c["id"] for c in out}
    for c in custom_cats or []:
        if c["id"] not in known:
            out.append(dict(c))
            known.add(c["id"])
    return out


def compose_catalog(builtin: dict, library: dict | None = None) -> dict:
    lib = library or empty_library()
    custom_poses = [dict(p, custom=True) for p in lib.get("poses", [])]
    custom_views = [dict(v, custom=True) for v in lib.get("views", [])]
    custom_scenes = [dict(s, custom=True) for s in lib.get("scenes", [])]
    cats = lib.get("categories") or {}
    pose_cats = _merge_categories(builtin["poses"]["categories"], cats.get("poses", []))
    view_cats = _merge_categories(builtin["views"]["categories"], cats.get("views", []))
    render_modes = copy.deepcopy(builtin["render_modes"])
    return {
        "schema_version": 1,
        "generator": GENERATOR,
        "modules": copy.deepcopy(builtin["modules"]),
        "projections": copy.deepcopy(builtin["projections"]),
        "poses": {
            "categories": pose_cats,
            "legacy": copy.deepcopy(builtin["poses"]["legacy"]),
            "library": copy.deepcopy(builtin["poses"]["library"]) + custom_poses,
            "custom": custom_poses,
        },
        "views": {
            "categories": view_cats,
            "items": copy.deepcopy(builtin["views"]["views"]) + custom_views,
            "custom": custom_views,
        },
        "scenes": {
            "items": copy.deepcopy(builtin["scenes"]["scenes"]) + custom_scenes,
            "custom": custom_scenes,
        },
        "render_modes": render_modes,
        "sample_spec": copy.deepcopy(builtin["sample_spec"]),
        "attribution": copy.deepcopy(builtin["attribution"]),
    }
