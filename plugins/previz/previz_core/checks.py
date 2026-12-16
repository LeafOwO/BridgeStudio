"""原 frustum_preview.py 的两类额外警告（使用原始 spec 语义）。"""
from __future__ import annotations

from typing import List


def _num(value, default=0.0):
    try:
        if isinstance(value, bool):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _check_bystander_camera(compiled: dict, width: int, height: int) -> List[str]:
    cam = compiled.get("camera") or {}
    pitch = _num(cam.get("pitch_deg", 0))
    roll = _num(cam.get("roll_deg", 0))
    horizon = _num(cam.get("horizon_y_ratio", 0.5), 0.5)
    if abs(pitch) >= 12.0 or abs(roll) >= 8.0 or horizon < 0.36 or horizon > 0.64:
        return []
    items = (compiled.get("moss_draft_skeleton") or {}).get("items") or []
    chars = [it for it in items if it.get("label") == "character"]
    if not chars:
        return []
    min_char_depth = min(_num(c.get("depth_m", 999), 999) for c in chars)
    has_fg_slash = any(
        it.get("label") != "character" and "depth_m" in it
        and _num(it.get("depth_m"), 999) < min_char_depth * 0.72
        for it in items
    )
    if has_fg_slash:
        return []
    all_safely_boxed = True
    for c in chars:
        bbox = c.get("bbox") or [0, 0, width, height]
        try:
            x1, y1, x2, y2 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        except (TypeError, ValueError, IndexError):
            all_safely_boxed = False
            break
        h_ratio = (y2 - y1) / max(height, 1)
        edge = (x1 <= width * 0.04 or x2 >= width * 0.96
                or y1 <= height * 0.03 or y2 >= height * 0.96)
        if edge or h_ratio >= 0.78:
            all_safely_boxed = False
            break
    if all_safely_boxed:
        return [
            (
                f"BYSTANDER_CAMERA_WARN: 检测到平庸旁观者安全机位"
                f"（pitch={pitch}°, roll={roll}°, horizon={horizon}，且角色完整落框无前景巨物遮挡或大胆裁切）——"
                f"除非明确需要冷峻对称构图，否则请把相机移入事件内部：拉大仰俯(|pitch|>=20°)、"
                f"加斜角(|roll|>=15°)、把地平线压到顶/底三分之一外，或加前景近大远小斜劈/大胆出框裁切。"
            )
        ]
    return []


def _has_geometric_support(prop_spec: dict, spec_objs: List[dict]) -> bool:
    if prop_spec.get("stackOn") or prop_spec.get("snapGround") is True:
        return True
    ptype = prop_spec.get("type", "box")
    if ptype == "plane":
        return True
    px = _num(prop_spec.get("x", 0))
    py = _num(prop_spec.get("y", 0))
    pz = _num(prop_spec.get("z", 0))
    psc = _num(prop_spec.get("scale", 1.0), 1.0) or 1.0
    psy = _num(prop_spec.get("sy", 1.15), 1.15) * psc
    prop_bottom = py - psy * 0.5
    if prop_bottom <= -1.35:
        return True
    prop_name = prop_spec.get("name")
    for other in spec_objs:
        if other is prop_spec or (prop_name and other.get("name") == prop_name):
            continue
        otype = other.get("type", "box")
        if otype not in ("plane", "box"):
            continue
        ox = _num(other.get("x", 0))
        oy = _num(other.get("y", -1.41 if otype == "plane" else 0))
        oz = _num(other.get("z", 0))
        osc = _num(other.get("scale", 1.0), 1.0) or 1.0
        osx = _num(other.get("sx", 3.2 if otype == "plane" else 1.15), 1.15) * osc
        osy = _num(other.get("sy", 0.08 if otype == "plane" else 1.15), 1.15) * osc
        osz = _num(other.get("sz", 3.2 if otype == "plane" else 1.15), 1.15) * osc
        other_top = oy + osy * 0.5
        if (abs(px - ox) <= osx * 0.58 and abs(pz - oz) <= osz * 0.58
                and other_top <= prop_bottom + 0.15):
            return True
    return False


def _check_floating_props(compiled: dict, spec: dict, width: int, height: int) -> List[str]:
    cam_pitch = _num((compiled.get("camera") or {}).get("pitch_deg", 0))
    if cam_pitch < 12.0:
        return []
    spec_objs = spec.get("objects") or []
    if not isinstance(spec_objs, list):
        spec_objs = []
    spec_by_name = {o.get("name"): o for o in spec_objs if isinstance(o, dict) and o.get("name")}
    warnings = []
    for it in (compiled.get("moss_draft_skeleton") or {}).get("items") or []:
        if it.get("label") != "object":
            continue
        name = it.get("name")
        prop_spec = spec_by_name.get(name)
        if prop_spec and _has_geometric_support(prop_spec, spec_objs):
            continue
        x1, y1, x2, y2 = it.get("bbox", [0, 0, 0, 0])
        if y2 >= height * 0.72 and (x2 <= width * 0.65 or x1 >= width * 0.35):
            warnings.append(
                f"FLOATING_PROP_WARN: 仰拍机位(pitch={cam_pitch}°)下前景物体 {name} 位于下缘角落且下方未检测到承托平面/体块——"
                f"请添加承托地面/台面或使用 stackOn/snapGround，否则物体易悬空飘在天空或远景楼房前。"
            )
    return warnings


def add_extra_warnings(compiled: dict, spec: dict, width: int, height: int) -> dict:
    extra = _check_bystander_camera(compiled, width, height)
    extra.extend(_check_floating_props(compiled, spec, width, height))
    if extra:
        compiled.setdefault("topology_warnings", []).extend(extra)
    return compiled
