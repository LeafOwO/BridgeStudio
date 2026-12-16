"""Scene / Project / Pack 校验与归一化（只清洗已出现字段，不注入对象缺省值）。"""
from __future__ import annotations

import math
import re
from typing import Any

from .errors import PrevizError

COLOR_RE = re.compile(r"^(?:#[0-9a-fA-F]{3}|#[0-9a-fA-F]{4}|#[0-9a-fA-F]{6}|#[0-9a-fA-F]{8})$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,40}$")
CAT_RE = re.compile(r"^[a-z][a-z0-9_-]{1,32}$")
OBJ_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
REF_ID_RE = re.compile(r"^ref_[0-9a-f]{8}$")
SAFE_STR_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

JOINT_KEYS = {
    "headYaw", "headPitch", "headRoll", "torsoPitch", "torsoRoll", "torsoYaw",
    "lArmPitch", "lArmSpread", "lArmTwist", "lElbow", "lElbowSwing",
    "rArmPitch", "rArmSpread", "rArmTwist", "rElbow", "rElbowSwing",
    "lLegPitch", "lLegSpread", "lLegTwist", "lKnee", "lKneeSwing",
    "rLegPitch", "rLegSpread", "rLegTwist", "rKnee", "rKneeSwing",
}
LEGACY_JOINT_ALIASES = {"lArm", "rArm", "lLeg", "rLeg"}
JOINT_ALL = JOINT_KEYS | LEGACY_JOINT_ALIASES

OBJ_TYPES = {"human", "box", "plane", "frame"}
CROP_RATIOS = {"moss", "none", "16:9", "4:3", "1:1", "9:16", "2.35:1"}
LAYOUT_KINDS = {"text_title", "text_sub", "negative_space"}
LAYOUT_LAYERS = {"front", "behind"}
SHOW_KEYS = {"x", "y", "z", "horizon", "fovRings", "diag", "vp", "cubes", "cubeSolid",
             "groundGrid", "shadow", "thirds", "centerCross"}
COLOR_KEYS = {"x", "y", "z", "horizon", "fov", "diag"}
SELECTED_JOINT_KEYS = {"torso", "head", "lArm_root", "rArm_root", "lArm_mid", "rArm_mid",
                       "lLeg_root", "rLeg_root", "lLeg_mid", "rLeg_mid"}
PROJECT_ONLY_KEYS = {
    "mossRes", "cropRatio", "activePlane", "planeOffset", "paperBg", "colors", "isDark",
    "gridDensity", "gridOpacity", "gridWidth", "cubeOpacity", "refOpacity", "strokeColor",
    "brushSize", "gizmoMode", "selectedJointKey", "showBboxOverlay", "mirrorPose",
    "customPoses", "scenePreset", "sphereStrokes", "strokes3D",
    "selectedObjectId", "selectedObjectIds", "poseStudioOpen",
}
SCENE_KEYS = {
    "width", "height", "canvasMode", "projA", "projB", "blendEnabled", "blendWeight", "fov",
    "yaw", "pitch", "roll", "camMode", "camDist", "orbitTarget", "freeCamPos",
    "clampAboveGround", "light", "show", "objects", "layout2dBoxes", "lookAt", "lookAtOffset",
    "reset", "lightClockDeg", "lightElevDeg", "lightShape", "lightIntensity", "lightHardness",
    "lightColorTemp",
}
VIEW_PATCH_KEYS = {
    "projA", "projB", "blendEnabled", "blendWeight", "fov", "yaw", "pitch", "roll",
    "camMode", "camDist", "orbitTarget", "freeCamPos", "freeCamHeightM", "clampAboveGround",
}
LIGHT_ALIASES = {
    "clockDeg": "clockDeg", "lightClockDeg": "clockDeg",
    "elevDeg": "elevDeg", "lightElevDeg": "elevDeg", "elevation_deg": "elevDeg",
    "shape": "shape", "lightShape": "shape",
    "intensity": "intensity", "lightIntensity": "intensity",
    "hardness": "hardness", "lightHardness": "hardness",
    "color_temp": "color_temp", "colorTemp": "color_temp", "lightColorTemp": "color_temp",
}


def _fail(msg: str, code: str = "bad_param"):
    raise PrevizError(code, msg)


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _num(v, name: str, lo=None, hi=None, *, integer=False, code="bad_param"):
    if not _is_num(v):
        _fail(f"{name} 必须是有限数字", code)
    if integer and (not isinstance(v, int) or isinstance(v, bool)):
        _fail(f"{name} 必须是整数", code)
    n = float(v)
    if lo is not None and n < lo:
        _fail(f"{name} 超出范围（应 ≥ {lo}）", code)
    if hi is not None and n > hi:
        _fail(f"{name} 超出范围（应 ≤ {hi}）", code)
    if integer:
        return int(v)
    return round(n, 6) if isinstance(v, float) else v


def _text(v, name: str, max_len: int, *, min_len: int = 1, code="bad_param", pattern=None):
    if not isinstance(v, str):
        _fail(f"{name} 必须是字符串", code)
    s = v.strip()
    if len(s) < min_len or len(s) > max_len:
        _fail(f"{name} 长度必须在 {min_len}..{max_len} 之间", code)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in s):
        _fail(f"{name} 含控制字符", code)
    if pattern is not None and not pattern.match(s):
        _fail(f"{name} 格式不合法", code)
    return s


def _bool(v, name: str):
    if not isinstance(v, bool):
        _fail(f"{name} 必须是布尔值")
    return v


def _color(v, name: str):
    if not isinstance(v, str) or not COLOR_RE.match(v):
        _fail(f"{name} 必须是合法十六进制颜色（#RGB/#RGBA/#RRGGBB/#RRGGBBAA）")
    return v


def _vec3(v, name: str):
    if not isinstance(v, dict):
        _fail(f"{name} 必须是对象")
    out = {}
    for k in ("x", "y", "z"):
        if k in v:
            out[k] = _num(v[k], f"{name}.{k}", -100, 100)
    return out


def _ids(items):
    return {str(x.get("id")) for x in items if isinstance(x, dict) and x.get("id")}


def _projection_map(builtin):
    return {p["id"]: p for p in builtin["projections"]}


def _light_options(builtin):
    return builtin["render_modes"].get("light_options") or {}


def _legacy_map(builtin):
    return {p["id"].lower(): p for p in builtin["poses"]["legacy"]}


def _lib_pose_map(builtin, extra_poses=()):
    out = {}
    for p in list(builtin["poses"]["library"]) + list(extra_poses):
        if isinstance(p, dict) and p.get("id"):
            out[p["id"].lower()] = p
    return out


def _resolve_pose(raw: str, builtin, extra_poses=(), custom_poses=()) -> str | None:
    """解析姿势，返回规范 ID（legacy 小写 / 库或自定义条目原始 id）。"""
    if not isinstance(raw, str):
        return None
    val = raw.strip()
    low = val.lower()
    legacy = _legacy_map(builtin)
    if low in legacy:
        return low
    items = list(builtin["poses"]["library"]) + list(extra_poses) + list(custom_poses)
    for p in items:
        if isinstance(p, dict) and str(p.get("id", "")).lower() == low:
            return str(p["id"])
    for p in items:
        if isinstance(p, dict) and p.get("name") == val:
            return str(p["id"])
    libs = _lib_pose_map(builtin, list(extra_poses) + list(custom_poses))
    stripped = low[4:] if low.startswith("lib_") else low
    if f"lib_{stripped}" in libs:
        return str(libs[f"lib_{stripped}"]["id"])
    if stripped in libs:
        return str(libs[stripped]["id"])
    return None


def _validate_categories(cats, name: str, builtin_cats, known_ids=None):
    if cats is None:
        return []
    if not isinstance(cats, list):
        _fail(f"{name} 必须是数组")
    out = []
    seen = set()
    builtin_by = {c["id"]: c["name"] for c in builtin_cats}
    for i, c in enumerate(cats):
        if not isinstance(c, dict):
            _fail(f"{name}[{i}] 必须是对象")
        cid = _text(c.get("id"), f"{name}[{i}].id", 32, pattern=CAT_RE)
        label = _text(c.get("name"), f"{name}[{i}].name", 30)
        if cid in seen:
            _fail(f"{name} 分类 ID 重复：{cid}", "conflict")
        if cid in builtin_by and builtin_by[cid] != label:
            _fail(f"分类 {cid} 与内置名称冲突", "conflict")
        if known_ids is not None and cid in known_ids and known_ids[cid] != label:
            _fail(f"分类 {cid} 与已有自定义名称冲突", "conflict")
        seen.add(cid)
        out.append({"id": cid, "name": label})
    return out


def _validate_joints(j: Any, name: str):
    if not isinstance(j, dict):
        _fail(f"{name} 必须是对象")
    out = {}
    for k, v in j.items():
        if k not in JOINT_ALL:
            _fail(f"{name} 含未知关节：{k}")
        out[k] = _num(v, f"{name}.{k}", -360, 360)
    return out


def _validate_pose_item(item: Any, builtin, categories, *, where="pose", allow_custom_cat=False,
                        extra_poses=(), reserved_ids=None):
    if not isinstance(item, dict):
        _fail(f"{where} 必须是对象")
    allowed = {"id", "name", "cat", "tag", "hipDrop", "j", "custom"}
    for k in item:
        if k not in allowed:
            _fail(f"{where} 含未知字段：{k}")
    pid = _text(item.get("id"), f"{where}.id", 40, pattern=ID_RE)
    if reserved_ids is not None and pid in reserved_ids:
        _fail(f"{where} ID 与内置/已有条目冲突：{pid}", "conflict")
    name = _text(item.get("name"), f"{where}.name", 40)
    cat = _text(item.get("cat", "custom"), f"{where}.cat", 32, pattern=CAT_RE)
    cat_ids = {c["id"] for c in categories}
    if cat not in cat_ids and not allow_custom_cat:
        _fail(f"{where}.cat 分类不存在：{cat}")
    tag = item.get("tag", "")
    if not isinstance(tag, str) or len(tag.strip()) > 80 or any(ord(ch) < 32 or ord(ch) == 127 for ch in tag):
        _fail(f"{where}.tag 不合法（≤80 且无控制字符）")
    hip = item.get("hipDrop", 0)
    hip = _num(hip, f"{where}.hipDrop", -1, 1)
    j = _validate_joints(item.get("j", {}), f"{where}.j")
    return {"id": pid, "name": name, "cat": cat, "tag": tag.strip(), "hipDrop": hip, "j": j}


def _validate_view_item(item: Any, builtin, categories, *, where="view", reserved_ids=None, extra_poses=()):
    if not isinstance(item, dict):
        _fail(f"{where} 必须是对象")
    for k in item:
        if k not in {"id", "name", "cat", "toast", "patch", "custom"}:
            _fail(f"{where} 含未知字段：{k}")
    vid = _text(item.get("id"), f"{where}.id", 40, pattern=ID_RE)
    if reserved_ids is not None and vid in reserved_ids:
        _fail(f"{where} ID 与内置/已有条目冲突：{vid}", "conflict")
    name = _text(item.get("name"), f"{where}.name", 40)
    cat = _text(item.get("cat"), f"{where}.cat", 32, pattern=CAT_RE)
    if cat not in {c["id"] for c in categories}:
        _fail(f"{where}.cat 分类不存在：{cat}")
    out = {"id": vid, "name": name, "cat": cat}
    if "toast" in item:
        t = item["toast"]
        if not isinstance(t, str) or len(t) > 80 or any(ord(ch) < 32 or ord(ch) == 127 for ch in t):
            _fail(f"{where}.toast 必须 ≤80 字且无控制字符")
        out["toast"] = t
    patch = item.get("patch", {})
    if not isinstance(patch, dict):
        _fail(f"{where}.patch 必须是对象")
    projs = _projection_map(builtin)
    np = {}
    for k, v in patch.items():
        if k not in VIEW_PATCH_KEYS:
            _fail(f"{where}.patch 含未知字段：{k}")
        if k in ("projA", "projB"):
            if not isinstance(v, str) or v not in projs:
                _fail(f"{where}.patch.{k} 投影不存在")
            np[k] = v
        elif k in ("blendEnabled", "clampAboveGround"):
            np[k] = _bool(v, f"{where}.patch.{k}")
        elif k == "blendWeight":
            np[k] = _num(v, f"{where}.patch.{k}", 0, 1)
        elif k == "fov":
            np[k] = _num(v, f"{where}.patch.{k}", 15, 360)
        elif k == "yaw":
            np[k] = _num(v, f"{where}.patch.{k}", -360, 360)
        elif k == "pitch":
            np[k] = _num(v, f"{where}.patch.{k}", -89, 89)
        elif k == "roll":
            np[k] = _num(v, f"{where}.patch.{k}", -180, 180)
        elif k == "camMode":
            if v not in ("orbit", "free"):
                _fail(f"{where}.patch.camMode 必须是 orbit/free")
            np[k] = v
        elif k == "camDist":
            np[k] = _num(v, f"{where}.patch.{k}", 0.25, 20)
        elif k in ("orbitTarget", "freeCamPos"):
            np[k] = _vec3(v, f"{where}.patch.{k}")
            if not np[k]:
                _fail(f"{where}.patch.{k} 至少提供一个坐标")
        elif k == "freeCamHeightM":
            np[k] = _num(v, f"{where}.patch.{k}", -10, 20)
    if "projA" in np and "fov" in np and np["fov"] > projs[np["projA"]]["maxFov"]:
        _fail(f"{where}.patch.fov 超过投影 {np['projA']} 的上限 {projs[np['projA']]['maxFov']}")
    out["patch"] = np
    return out


def _check_stack(objects: list, where: str):
    by_name = {}
    by_id = {}
    for idx, o in enumerate(objects):
        if o.get("name"):
            by_name.setdefault(o["name"], idx)
        if o.get("id"):
            by_id[o["id"]] = idx
    links = {}
    for idx, o in enumerate(objects):
        ref = o.get("stackOn")
        if ref is None:
            continue
        target = by_id.get(ref)
        if target is None:
            target = by_name.get(ref)
        if target is None:
            _fail(f"{where}[{idx}].stackOn 引用了不存在的对象：{ref}")
        if target == idx:
            _fail(f"{where}[{idx}].stackOn 不能引用自身")
        links[idx] = target
    for start in links:
        seen = set()
        cur = start
        while cur in links:
            if cur in seen:
                _fail(f"{where} 的 stackOn 存在环")
            seen.add(cur)
            cur = links[cur]


def validate_objects(objects: Any, builtin, *, where="objects", extra_poses=(), custom_poses=()):
    if not isinstance(objects, list):
        _fail(f"{where} 必须是数组")
    if len(objects) > 128:
        _fail(f"{where} 最多 128 个对象", "too_large")
    out = []
    ids = set()
    for i, raw in enumerate(objects):
        w = f"{where}[{i}]"
        if not isinstance(raw, dict):
            _fail(f"{w} 必须是对象")
        o = {}
        if "id" in raw:
            o["id"] = _text(raw["id"], f"{w}.id", 64, pattern=OBJ_ID_RE)
            if o["id"] in ids:
                _fail(f"{w}.id 重复：{o['id']}")
            ids.add(o["id"])
        otype = raw.get("type", "box")
        if otype not in OBJ_TYPES:
            _fail(f"{w}.type 必须是 human/box/plane/frame")
        o["type"] = otype
        if "name" in raw:
            o["name"] = _text(raw["name"], f"{w}.name", 80)
        if "poseLabel" in raw:
            o["poseLabel"] = _text(raw["poseLabel"], f"{w}.poseLabel", 80)
        for k in ("x", "y", "z"):
            if k in raw:
                o[k] = _num(raw[k], f"{w}.{k}", -100, 100)
        for k in ("sx", "sy", "sz"):
            if k in raw:
                lo = 0.04 if otype != "human" else 0.04
                o[k] = _num(raw[k], f"{w}.{k}", lo, 24)
        for k in ("rotX", "rotY", "rotZ"):
            if k in raw:
                o[k] = _num(raw[k], f"{w}.{k}", -360, 360)
        if "scale" in raw:
            o["scale"] = _num(raw["scale"], f"{w}.scale", 0.15, 6)
        if "height_cm" in raw:
            o["height_cm"] = _num(raw["height_cm"], f"{w}.height_cm", 90, 230)
        if "thickness" in raw:
            o["thickness"] = _num(raw["thickness"], f"{w}.thickness", 0.01, 2)
        if "hipDropOverride" in raw:
            o["hipDropOverride"] = _num(raw["hipDropOverride"], f"{w}.hipDropOverride", -1, 1)
        if "snapGround" in raw:
            o["snapGround"] = _bool(raw["snapGround"], f"{w}.snapGround")
        stack = raw.get("stackOn", raw.get("_stackOn"))
        if stack is not None:
            o["stackOn"] = _text(stack, f"{w}.stackOn", 80)
        if "stackOffsetY" in raw:
            o["stackOffsetY"] = _num(raw["stackOffsetY"], f"{w}.stackOffsetY", -10, 10)
        if "joints" in raw:
            o["joints"] = _validate_joints(raw["joints"], f"{w}.joints")
        if "pose" in raw and raw["pose"] is not None:
            pose = _text(raw["pose"], f"{w}.pose", 80)
            canonical = _resolve_pose(pose, builtin, extra_poses, custom_poses)
            if canonical is None:
                _fail(f"{w}.pose 未知姿势：{pose}（可用内置/自定义姿势 ID 或中文名称）")
            o["pose"] = canonical
        out.append(o)
    _check_stack(out, where)
    return out


def _validate_layout(layout: Any, where="layout2dBoxes"):
    if not isinstance(layout, list):
        _fail(f"{where} 必须是数组")
    if len(layout) > 64:
        _fail(f"{where} 最多 64 个", "too_large")
    out = []
    seen_ids = set()
    for i, b in enumerate(layout):
        w = f"{where}[{i}]"
        if not isinstance(b, dict):
            _fail(f"{w} 必须是对象")
        for k in b:
            if k not in {"id", "kind", "layer", "label", "text", "nx1", "ny1", "nx2", "ny2", "sx", "sy"}:
                _fail(f"{w} 含未知字段：{k}")
        item = {}
        if "id" in b:
            item["id"] = _text(b["id"], f"{w}.id", 64, pattern=OBJ_ID_RE)
            if item["id"] in seen_ids:
                _fail(f"{w}.id 重复：{item['id']}")
            seen_ids.add(item["id"])
        kind = b.get("kind")
        if kind not in LAYOUT_KINDS:
            _fail(f"{w}.kind 必须是 text_title/text_sub/negative_space")
        item["kind"] = kind
        layer = b.get("layer", "front")
        if layer not in LAYOUT_LAYERS:
            _fail(f"{w}.layer 必须是 front/behind")
        item["layer"] = layer
        item["label"] = _text(b.get("label", kind), f"{w}.label", 80)
        if "text" in b:
            if not isinstance(b["text"], str) or len(b["text"]) > 200:
                _fail(f"{w}.text 必须 ≤200 字")
            item["text"] = b["text"]
        coords = []
        for k in ("nx1", "ny1", "nx2", "ny2"):
            coords.append(_num(b.get(k, 0), f"{w}.{k}", 0, 1))
        x1, y1, x2, y2 = coords
        item["nx1"], item["ny1"], item["nx2"], item["ny2"] = min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)
        for k in ("sx", "sy"):
            if k in b:
                item[k] = _num(b[k], f"{w}.{k}", 0, 1)
        out.append(item)
    return out


def _validate_strokes(strokes: Any, name: str, *, is3d=False):
    if not isinstance(strokes, list):
        _fail(f"{name} 必须是数组")
    if len(strokes) > 200:
        _fail(f"{name} 最多 200 条笔触", "too_large")
    out = []
    total = 0
    for i, st in enumerate(strokes):
        w = f"{name}[{i}]"
        if not isinstance(st, dict):
            _fail(f"{w} 必须是对象")
        item = {"color": _color(st.get("color"), f"{w}.color"),
                "width": _num(st.get("width", 2.5), f"{w}.width", 0.5, 20)}
        if is3d:
            plane = st.get("plane", "xz")
            if plane not in ("xz", "xy", "yz"):
                _fail(f"{w}.plane 必须是 xz/xy/yz")
            item["plane"] = plane
        pts = st.get("points")
        if not isinstance(pts, list):
            _fail(f"{w}.points 必须是数组")
        total += len(pts)
        if total > 50000:
            _fail("笔触点总数超过 50,000", "too_large")
        npts = []
        for j, p in enumerate(pts):
            if not isinstance(p, dict):
                _fail(f"{w}.points[{j}] 必须是对象")
            npts.append({k: _num(p.get(k, 0), f"{w}.points[{j}].{k}", -100, 100) for k in ("x", "y", "z")})
        item["points"] = npts
        out.append(item)
    return out


def _validate_light(raw: dict, builtin, top: dict):
    opts = _light_options(builtin)
    out = {}
    merged = {}
    for k in ("lightClockDeg", "lightElevDeg", "lightShape", "lightIntensity", "lightHardness", "lightColorTemp"):
        if k in top:
            merged[LIGHT_ALIASES[k]] = top[k]
    if "light" in raw and raw["light"] is not None:
        if not isinstance(raw["light"], dict):
            _fail("light 必须是对象")
        for k, v in raw["light"].items():
            ck = LIGHT_ALIASES.get(k)
            if ck is None:
                continue
            merged[ck] = v
    if not merged:
        return None
    if "clockDeg" in merged:
        out["clockDeg"] = _num(merged["clockDeg"], "light.clockDeg", -100000, 100000) % 360
    if "elevDeg" in merged:
        out["elevDeg"] = _num(merged["elevDeg"], "light.elevDeg", 5, 85)
    if "shape" in merged:
        if merged["shape"] not in (opts.get("shapes") or []):
            _fail("light.shape 取值不支持")
        out["shape"] = merged["shape"]
    if "intensity" in merged:
        if merged["intensity"] not in (opts.get("intensities") or []):
            _fail("light.intensity 取值不支持")
        out["intensity"] = merged["intensity"]
    if "hardness" in merged:
        if merged["hardness"] not in (opts.get("hardnesses") or []):
            _fail("light.hardness 取值不支持")
        out["hardness"] = merged["hardness"]
    if "color_temp" in merged:
        if merged["color_temp"] not in (opts.get("color_temps") or []):
            _fail("light.color_temp 取值不支持")
        out["color_temp"] = merged["color_temp"]
    return out


def _scene_core(raw: dict, builtin, *, full: bool, where="scene", custom_poses=()):
    if not isinstance(raw, dict):
        _fail(f"{where} 必须是对象")
    out = {}
    warnings = []
    allowed = set(SCENE_KEYS) | (PROJECT_ONLY_KEYS if full else set())
    for k in raw:
        if k not in allowed:
            if k in PROJECT_ONLY_KEYS and not full:
                warnings.append(f"ignored_project_field:{k}")
            elif SAFE_STR_RE.match(str(k)):
                warnings.append(f"ignored_unknown_field:{k}")
    if len(warnings) > 20:
        warnings = warnings[:20]
    projs = _projection_map(builtin)
    if "width" in raw:
        w = _num(raw["width"], "width", 16, 4096, integer=True)
        out["width"] = w
        if w % 16:
            warnings.append("width_not_multiple_of_16")
    if "height" in raw:
        h = _num(raw["height"], "height", 16, 4096, integer=True)
        out["height"] = h
        if h % 16:
            warnings.append("height_not_multiple_of_16")
    if out.get("width") and out.get("height") and out["width"] * out["height"] > 16_777_216:
        _fail("宽高乘积超过 16,777,216", "too_large")
    if "canvasMode" in raw:
        if raw["canvasMode"] not in ("sphere", "3d"):
            _fail("canvasMode 必须是 sphere/3d")
        out["canvasMode"] = raw["canvasMode"]
    for k in ("projA", "projB"):
        if k in raw:
            if raw[k] not in projs:
                _fail(f"{k} 投影不存在：{raw[k]}")
            out[k] = raw[k]
    for k in ("blendEnabled", "clampAboveGround", "reset"):
        if k in raw:
            out[k] = _bool(raw[k], k)
    for k in ("blendWeight", "gridOpacity", "refOpacity"):
        if k in raw and (k != "blendWeight" or "blendWeight" in raw):
            pass
    if "blendWeight" in raw:
        out["blendWeight"] = _num(raw["blendWeight"], "blendWeight", 0, 1)
    if "fov" in raw:
        fov = _num(raw["fov"], "fov", 15, 360)
        if "projA" in out and fov > projs[out["projA"]]["maxFov"]:
            _fail(f"fov 超过投影 {out['projA']} 的上限 {projs[out['projA']]['maxFov']}")
        if out.get("projB") and out.get("blendEnabled") and out.get("blendWeight", 0) > 0 and fov > projs[out["projB"]]["maxFov"]:
            _fail(f"fov 超过混合投影 {out['projB']} 的上限 {projs[out['projB']]['maxFov']}")
        out["fov"] = fov
    for k, lo, hi in (("yaw", -360, 360), ("pitch", -89, 89), ("roll", -180, 180), ("camDist", 0.25, 20)):
        if k in raw:
            out[k] = _num(raw[k], k, lo, hi)
    if "camMode" in raw:
        if raw["camMode"] not in ("orbit", "free"):
            _fail("camMode 必须是 orbit/free")
        out["camMode"] = raw["camMode"]
    for k in ("orbitTarget", "freeCamPos"):
        if k in raw:
            out[k] = _vec3(raw[k], k)
    if "show" in raw:
        if not isinstance(raw["show"], dict):
            _fail("show 必须是对象")
        show = {}
        for k, v in raw["show"].items():
            if k in SHOW_KEYS:
                show[k] = _bool(v, f"show.{k}")
        out["show"] = show
    light = _validate_light(raw, builtin, raw)
    if light is not None:
        out["light"] = light
    # layout2dBoxes can be validated after customPoses is known
    cp = []
    if full and "customPoses" in raw:
        if not isinstance(raw["customPoses"], list) or len(raw["customPoses"]) > 200:
            _fail("customPoses 必须是最多 200 项的数组", "too_large")
        cats = list(builtin["poses"]["categories"])
        reserved_pose = _ids(builtin["poses"]["legacy"]) | _ids(builtin["poses"]["library"])
        for i, p in enumerate(raw["customPoses"]):
            cp.append(_validate_pose_item(p, builtin, cats, where=f"customPoses[{i}]", allow_custom_cat=True,
                                          reserved_ids=reserved_pose | _ids(cp)))
    extra_poses = [p for p in cp if p.get("id", "").startswith("lib_")] + [p for p in cp if not p.get("id", "").startswith("lib_")]
    if "objects" in raw:
        out["objects"] = validate_objects(raw["objects"], builtin, extra_poses=extra_poses, custom_poses=cp)
    elif "objects" in raw:
        pass
    if "layout2dBoxes" in raw:
        out["layout2dBoxes"] = _validate_layout(raw["layout2dBoxes"])
    if "lookAt" in raw:
        la = raw["lookAt"]
        if isinstance(la, str):
            out["lookAt"] = _text(la, "lookAt", 120)
        elif isinstance(la, list):
            if len(la) != 3:
                _fail("lookAt 数组必须恰好 3 个数")
            out["lookAt"] = [_num(la[i], f"lookAt[{i}]", -100, 100) for i in range(3)]
        elif isinstance(la, dict):
            out["lookAt"] = _vec3(la, "lookAt")
        elif la is not None:
            _fail("lookAt 必须是字符串、数组或对象")
    if "lookAtOffset" in raw:
        lo = raw["lookAtOffset"]
        if not isinstance(lo, list) or len(lo) != 3:
            _fail("lookAtOffset 必须是长度 3 的数组")
        out["lookAtOffset"] = [_num(lo[i], f"lookAtOffset[{i}]", -100, 100) for i in range(3)]
    if isinstance(out.get("lookAt"), str) and "objects" in out:
        ref = out["lookAt"].split(":", 1)[0]
        if not any((o.get("name") == ref or o.get("id") == ref) for o in out["objects"]):
            warnings.append("look_at_reference_not_found")
    if full:
        if "mossRes" in raw:
            vals = [x["value"] for x in builtin["render_modes"].get("moss_resolutions", [])]
            if raw["mossRes"] not in vals:
                _fail("mossRes 不在允许的取景分辨率中")
            out["mossRes"] = raw["mossRes"]
        if "cropRatio" in raw:
            if raw["cropRatio"] not in CROP_RATIOS:
                _fail("cropRatio 取值不支持")
            out["cropRatio"] = raw["cropRatio"]
        if "activePlane" in raw:
            if raw["activePlane"] not in ("xz", "xy", "yz"):
                _fail("activePlane 必须是 xz/xy/yz")
            out["activePlane"] = raw["activePlane"]
        if "planeOffset" in raw:
            out["planeOffset"] = _num(raw["planeOffset"], "planeOffset", -10, 10)
        for k in ("paperBg", "strokeColor"):
            if k in raw:
                out[k] = _color(raw[k], k)
        if "colors" in raw:
            if not isinstance(raw["colors"], dict):
                _fail("colors 必须是对象")
            colors = {}
            for k, v in raw["colors"].items():
                if k in COLOR_KEYS:
                    colors[k] = _color(v, f"colors.{k}")
            out["colors"] = colors
        if "isDark" in raw:
            out["isDark"] = _bool(raw["isDark"], "isDark")
        if "gridDensity" in raw:
            out["gridDensity"] = _num(raw["gridDensity"], "gridDensity", 4, 24, integer=True)
        for k, lo, hi in (("gridOpacity", 0.1, 1), ("gridWidth", 0.5, 3), ("cubeOpacity", 0.1, 1),
                          ("refOpacity", 0.05, 1), ("brushSize", 1, 8)):
            if k in raw:
                out[k] = _num(raw[k], k, lo, hi)
        if "gizmoMode" in raw:
            if raw["gizmoMode"] not in ("move", "rotate", "scale"):
                _fail("gizmoMode 必须是 move/rotate/scale")
            out["gizmoMode"] = raw["gizmoMode"]
        if "selectedJointKey" in raw:
            if raw["selectedJointKey"] not in SELECTED_JOINT_KEYS:
                _fail("selectedJointKey 不支持")
            out["selectedJointKey"] = raw["selectedJointKey"]
        for k in ("showBboxOverlay", "mirrorPose"):
            if k in raw:
                out[k] = _bool(raw[k], k)
        if "scenePreset" in raw:
            if not isinstance(raw["scenePreset"], str) or len(raw["scenePreset"]) > 40:
                _fail("scenePreset 必须 ≤40 字")
            out["scenePreset"] = raw["scenePreset"]
        if "poseStudioOpen" in raw:
            out["poseStudioOpen"] = _bool(raw["poseStudioOpen"], "poseStudioOpen")
        if "selectedObjectId" in raw:
            sel = raw["selectedObjectId"]
            if sel is not None:
                sel = _text(sel, "selectedObjectId", 64, pattern=OBJ_ID_RE)
            out["selectedObjectId"] = sel
        if "selectedObjectIds" in raw:
            ids = raw["selectedObjectIds"]
            if not isinstance(ids, list) or len(ids) > 128:
                _fail("selectedObjectIds 必须是最多 128 项的数组", "too_large")
            out["selectedObjectIds"] = [_text(x, f"selectedObjectIds[{i}]", 64, pattern=OBJ_ID_RE) for i, x in enumerate(ids)]
        if cp:
            out["customPoses"] = cp
        if "sphereStrokes" in raw:
            out["sphereStrokes"] = _validate_strokes(raw["sphereStrokes"], "sphereStrokes", is3d=False)
        if "strokes3D" in raw:
            out["strokes3D"] = _validate_strokes(raw["strokes3D"], "strokes3D", is3d=True)
    return out, warnings


def validate_scene(data: Any, builtin: dict):
    return _scene_core(data, builtin, full=False, where="scene")


def validate_scene_full(data: Any, builtin: dict):
    """v4 project 的 scene 字段（含 UI 状态字段）。"""
    return _scene_core(data, builtin, full=True, where="scene")


def _v3_to_scene(data: dict) -> dict:
    scene = {}
    mapping = {
        "sceneObjects": "objects", "version": None, "name": None,
    }
    for k, v in data.items():
        if k in ("sceneObjects", "version", "name"):
            continue
        if k == "objects":
            scene["objects"] = v
        elif k == "customPoses":
            scene["customPoses"] = v
        else:
            scene[k] = v
    if "sceneObjects" in data:
        scene["objects"] = data["sceneObjects"]
    return scene


def validate_project(data: Any, builtin: dict):
    if not isinstance(data, dict):
        _fail("project 必须是对象")
    if isinstance(data.get("scene"), dict) and data.get("schema_version") == 4:
        name = data.get("name", "导入工程")
        name = _text(name, "name", 80)
        scene, warnings = _scene_core(data["scene"], builtin, full=True, where="scene")
        return {"schema_version": 4, "name": name, "scene": scene}, warnings
    if "sceneObjects" in data or data.get("version") == 3:
        raw_name = data.get("name")
        if isinstance(raw_name, str) and raw_name.strip():
            name = _text(raw_name, "name", 80)
        else:
            name = "导入工程"
        mapped = _v3_to_scene(data)
        scene, warnings = _scene_core(mapped, builtin, full=True, where="scene")
        return {"schema_version": 4, "name": name, "scene": scene}, warnings
    if "scene" in data and isinstance(data["scene"], dict):
        # 宽松 v4：无 schema_version 但包了 scene
        name = data.get("name", "导入工程")
        name = _text(name, "name", 80)
        scene, warnings = _scene_core(data["scene"], builtin, full=True, where="scene")
        return {"schema_version": 4, "name": name, "scene": scene}, warnings
    if "objects" in data:
        # 原始 scene spec 当 project 导入：name 默认
        name = data.get("name", "导入工程")
        name = _text(name, "name", 80)
        scene, warnings = _scene_core(data, builtin, full=True, where="scene")
        return {"schema_version": 4, "name": name, "scene": scene}, warnings
    _fail("无法识别的工程格式（需要 v4、v3 或 scene spec）")


def _existing_category_maps(lib: dict, builtin: dict):
    maps = {}
    for kind in ("poses", "views"):
        base = {c["id"]: c["name"] for c in (builtin["poses"]["categories"] if kind == "poses" else builtin["views"]["categories"])}
        for c in (lib.get("categories") or {}).get(kind, []):
            base[c["id"]] = c["name"]
        maps[kind] = base
    return maps


def validate_library_data(data: Any, builtin: dict):
    """校验 .state/previz/library.json；错误抛 PrevizError。"""
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        _fail("library.json 结构无效", "storage_error")
    for k in ("poses", "views", "scenes"):
        if not isinstance(data.get(k, []), list):
            _fail("library.json 条目无效", "storage_error")
        if len(data.get(k, [])) > (200 if k == "poses" else 100 if k == "views" else 50):
            _fail("library.json 条目超限", "storage_error")
    lib = empty_library_shape()
    cats = data.get("categories") or {"poses": [], "views": []}
    if not isinstance(cats, dict):
        _fail("library.json 分类无效", "storage_error")
    existing = {}
    for kind, builtin_cats in (("poses", builtin["poses"]["categories"]), ("views", builtin["views"]["categories"])):
        builtin_by = {c["id"]: c["name"] for c in builtin_cats}
        out_cats = []
        seen = set()
        raw_kind_cats = cats.get(kind, [])
        if raw_kind_cats is None:
            raw_kind_cats = []
        if not isinstance(raw_kind_cats, list):
            raise PrevizError("storage_error", "library.json 分类结构无效")
        for i, c in enumerate(raw_kind_cats):
            if not isinstance(c, dict):
                raise PrevizError("storage_error", "library.json 分类项无效")
            try:
                cid = _text(c.get("id"), f"{kind}.categories[{i}].id", 32, pattern=CAT_RE)
                label = _text(c.get("name"), f"{kind}.categories[{i}].name", 30)
            except PrevizError as exc:
                raise PrevizError("storage_error", exc.message) from exc
            if cid in seen or (cid in builtin_by and builtin_by[cid] != label) or (cid in existing.get(kind, {}) and existing[kind][cid] != label):
                raise PrevizError("storage_error", f"library.json 分类冲突：{cid}")
            seen.add(cid)
            existing.setdefault(kind, {})[cid] = label
            out_cats.append({"id": cid, "name": label})
        lib["categories"][kind] = out_cats
    pose_cats = _merge_cats(builtin["poses"]["categories"], lib["categories"]["poses"])
    view_cats = _merge_cats(builtin["views"]["categories"], lib["categories"]["views"])
    builtin_pose_ids = _ids(builtin["poses"]["legacy"]) | _ids(builtin["poses"]["library"])
    builtin_view_ids = _ids(builtin["views"]["views"])
    builtin_scene_ids = _ids(builtin["scenes"]["scenes"])
    try:
        for i, p in enumerate(data.get("poses", [])):
            lib["poses"].append(_validate_pose_item(p, builtin, pose_cats, where=f"poses[{i}]", reserved_ids=builtin_pose_ids))
        for i, v in enumerate(data.get("views", [])):
            lib["views"].append(_validate_view_item(v, builtin, view_cats, where=f"views[{i}]", reserved_ids=builtin_view_ids))
        seen_scene = set()
        for i, s in enumerate(data.get("scenes", [])):
            item = _validate_scene_item(s, builtin, f"scenes[{i}]", reserved=builtin_scene_ids, extra_poses=lib["poses"])
            if item["id"] in seen_scene:
                _fail(f"library.json scene ID 重复：{item['id']}", "conflict")
            seen_scene.add(item["id"])
            lib["scenes"].append(item)
    except PrevizError as exc:
        if exc.code == "storage_error":
            raise
        raise PrevizError("storage_error", f"library.json 无效：{exc.message}") from exc
    # 同 kind 内重复 ID
    for kind, items in (("poses", lib["poses"]), ("views", lib["views"]), ("scenes", lib["scenes"])):
        if len(items) != len({x["id"] for x in items}):
            raise PrevizError("storage_error", f"library.json {kind} ID 重复")
    return lib


def empty_library_shape():
    return {"schema_version": 1, "categories": {"poses": [], "views": []}, "poses": [], "views": [], "scenes": []}


def _merge_cats(builtin_cats, custom_cats):
    out = [dict(c) for c in builtin_cats]
    known = {c["id"] for c in out}
    for c in custom_cats:
        if c["id"] not in known:
            out.append(dict(c))
            known.add(c["id"])
    return out


def _validate_scene_item(item: Any, builtin, where: str, *, reserved=None, extra_poses=()):
    if not isinstance(item, dict):
        _fail(f"{where} 必须是对象")
    allowed = {"id", "name", "objects", "snapAllGround", "selectedIndex", "custom", "snap_ground_all"}
    for k in item:
        if k not in allowed:
            _fail(f"{where} 含未知字段：{k}")
    sid = _text(item.get("id"), f"{where}.id", 40, pattern=ID_RE)
    if reserved is not None and sid in reserved:
        _fail(f"{where} ID 与内置条目冲突：{sid}", "conflict")
    name = _text(item.get("name"), f"{where}.name", 40)
    out = {"id": sid, "name": name}
    objs = validate_objects(item.get("objects", []), builtin, where=f"{where}.objects", extra_poses=extra_poses)
    out["objects"] = objs
    if "snapAllGround" in item:
        out["snapAllGround"] = _bool(item["snapAllGround"], f"{where}.snapAllGround")
    if "selectedIndex" in item:
        if not objs:
            _fail(f"{where}.selectedIndex 在空场景中无效")
        out["selectedIndex"] = _num(item["selectedIndex"], f"{where}.selectedIndex", 0, len(objs) - 1, integer=True)
    return out


def validate_pack(data: Any, builtin: dict, existing_lib: dict, replace_existing: bool = False):
    if not isinstance(data, dict):
        _fail("pack 必须是对象")
    import json as _json
    try:
        if len(_json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")) > 2 * 1024 * 1024:
            _fail("pack 序列化大小超过 2 MiB", "too_large")
    except (TypeError, ValueError) as exc:
        raise PrevizError("bad_param", "pack 含有无法序列化的值") from exc
    if data.get("format") != "previz-pack/1":
        _fail('pack.format 必须为 "previz-pack/1"')
    name = data.get("name", "")
    if not isinstance(name, str) or len(name) > 80:
        _fail("pack.name 必须 ≤80 字")
    for k in data:
        if k not in ("format", "name", "categories", "poses", "views", "scenes"):
            _fail(f"pack 含未知字段：{k}")
    for k in ("poses", "views", "scenes"):
        if k in data and not isinstance(data[k], list):
            _fail(f"pack.{k} 必须是数组")
        lim = 200 if k == "poses" else 100 if k == "views" else 50
        if len(data.get(k, [])) > lim:
            _fail(f"pack.{k} 超过上限 {lim}", "too_large")
    cats_raw = data.get("categories") or {}
    if not isinstance(cats_raw, dict):
        _fail("pack.categories 必须是对象")
    for k in cats_raw:
        if k not in ("poses", "views"):
            _fail(f"pack.categories 含未知分类组：{k}")
    existing_cats = _existing_category_maps(existing_lib, builtin)
    new_cats = {}
    for kind, builtin_cats in (("poses", builtin["poses"]["categories"]), ("views", builtin["views"]["categories"])):
        new_cats[kind] = _validate_categories(cats_raw.get(kind, []), f"pack.categories.{kind}", builtin_cats, existing_cats[kind])
    pose_cats = _merge_cats(_merge_cats(builtin["poses"]["categories"], existing_lib.get("categories", {}).get("poses", [])), new_cats["poses"])
    view_cats = _merge_cats(_merge_cats(builtin["views"]["categories"], existing_lib.get("categories", {}).get("views", [])), new_cats["views"])
    out = {"format": "previz-pack/1", "name": name, "categories": new_cats, "poses": [], "views": [], "scenes": []}
    builtin_pose_ids = _ids(builtin["poses"]["legacy"]) | _ids(builtin["poses"]["library"])
    existing_pose_ids = _ids(existing_lib.get("poses", []))
    seen = set()
    for i, p in enumerate(data.get("poses", [])):
        pid = p.get("id") if isinstance(p, dict) else None
        if not isinstance(pid, str):
            _fail(f"pack.poses[{i}].id 必须是字符串")
        if pid in seen:
            _fail(f"pack.poses ID 重复：{pid}", "conflict")
        if pid in builtin_pose_ids:
            _fail(f"pack.poses ID 与内置冲突：{pid}", "conflict")
        if pid in existing_pose_ids and not replace_existing:
            _fail(f"pack.poses ID 与已有自定义冲突：{pid}", "conflict")
        item = _validate_pose_item(p, builtin, pose_cats, where=f"pack.poses[{i}]")
        seen.add(pid)
        out["poses"].append(item)
    all_poses = list(existing_lib.get("poses", [])) + out["poses"]
    builtin_view_ids = _ids(builtin["views"]["views"])
    existing_view_ids = _ids(existing_lib.get("views", []))
    seen = set()
    for i, v in enumerate(data.get("views", [])):
        vid = v.get("id") if isinstance(v, dict) else None
        if not isinstance(vid, str):
            _fail(f"pack.views[{i}].id 必须是字符串")
        if vid in seen:
            _fail(f"pack.views ID 重复：{vid}", "conflict")
        if vid in builtin_view_ids:
            _fail(f"pack.views ID 与内置冲突：{vid}", "conflict")
        if vid in existing_view_ids and not replace_existing:
            _fail(f"pack.views ID 与已有自定义冲突：{vid}", "conflict")
        item = _validate_view_item(v, builtin, view_cats, where=f"pack.views[{i}]")
        seen.add(vid)
        out["views"].append(item)
    builtin_scene_ids = _ids(builtin["scenes"]["scenes"])
    existing_scene_ids = _ids(existing_lib.get("scenes", []))
    seen = set()
    for i, sc in enumerate(data.get("scenes", [])):
        sid = sc.get("id") if isinstance(sc, dict) else None
        if not isinstance(sid, str):
            _fail(f"pack.scenes[{i}].id 必须是字符串")
        if sid in seen:
            _fail(f"pack.scenes ID 重复：{sid}", "conflict")
        if sid in builtin_scene_ids:
            _fail(f"pack.scenes ID 与内置冲突：{sid}", "conflict")
        if sid in existing_scene_ids and not replace_existing:
            _fail(f"pack.scenes ID 与已有自定义冲突：{sid}", "conflict")
        item = _validate_scene_item(sc, builtin, f"pack.scenes[{i}]", extra_poses=all_poses)
        seen.add(sid)
        out["scenes"].append(item)
    return out
