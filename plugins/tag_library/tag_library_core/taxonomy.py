"""分类树、静态种子与注册表（只读模块级缓存）。"""
from __future__ import annotations

import copy
import json
import re
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

CATEGORY_KEY_MAP = {0: "general", 1: "artist", 3: "copyright", 4: "character", 5: "meta"}
TOP_LEVEL = frozenset({"general", "artist", "copyright", "character", "meta"})
CATEGORY_DISPLAY = {
    "general": {"label": "通用", "color": "text-blue-600", "bg": "bg-blue-50"},
    "artist": {"label": "画师", "color": "text-rose-600", "bg": "bg-rose-50"},
    "copyright": {"label": "版权", "color": "text-purple-600", "bg": "bg-purple-50"},
    "character": {"label": "角色", "color": "text-emerald-600", "bg": "bg-emerald-50"},
    "meta": {"label": "元数据", "color": "text-slate-500", "bg": "bg-slate-100"},
    "hairstyle": {"label": "发型", "color": "text-rose-500", "bg": "bg-rose-50"},
    "hair_color": {"label": "发色", "color": "text-pink-600", "bg": "bg-pink-50"},
    "hair_feature": {"label": "发饰/特征", "color": "text-fuchsia-500", "bg": "bg-fuchsia-50"},
    "eyes": {"label": "瞳色/眼部", "color": "text-violet-600", "bg": "bg-violet-50"},
    "face": {"label": "面部表情", "color": "text-orange-600", "bg": "bg-orange-50"},
    "body_features": {"label": "身体特征", "color": "text-amber-600", "bg": "bg-amber-50"},
    "non_human": {"label": "非人特征", "color": "text-teal-600", "bg": "bg-teal-50"},
    "clothing_tops": {"label": "上装/全身", "color": "text-sky-600", "bg": "bg-sky-50"},
    "clothing_bottoms": {"label": "下装/腿部", "color": "text-indigo-600", "bg": "bg-indigo-50"},
    "swimwear_lingerie": {"label": "泳装/内衣", "color": "text-cyan-600", "bg": "bg-cyan-50"},
    "theme_outfit": {"label": "主题套装", "color": "text-fuchsia-600", "bg": "bg-fuchsia-50"},
    "accessories": {"label": "饰品/配件", "color": "text-yellow-600", "bg": "bg-yellow-50"},
    "pose_standing": {"label": "站坐卧姿", "color": "text-lime-600", "bg": "bg-lime-50"},
    "pose_arms": {"label": "手臂/手势", "color": "text-green-600", "bg": "bg-green-50"},
    "gaze": {"label": "视线/目光", "color": "text-blue-500", "bg": "bg-blue-50"},
    "people_count": {"label": "人数/组合", "color": "text-slate-600", "bg": "bg-slate-50"},
    "scene_indoor": {"label": "室内场景", "color": "text-stone-600", "bg": "bg-stone-50"},
    "scene_outdoor": {"label": "自然/户外", "color": "text-emerald-500", "bg": "bg-emerald-50"},
    "atmosphere": {"label": "天气/光照", "color": "text-amber-500", "bg": "bg-amber-50"},
    "nature_items": {"label": "自然元素", "color": "text-green-500", "bg": "bg-green-50"},
    "composition": {"label": "镜头/构图", "color": "text-gray-600", "bg": "bg-gray-50"},
    "art_style": {"label": "画风风格", "color": "text-rose-500", "bg": "bg-rose-50"},
    "effects": {"label": "特效", "color": "text-purple-500", "bg": "bg-purple-50"},
    "meta_tags": {"label": "元数据/质量", "color": "text-slate-500", "bg": "bg-slate-100"},
    "weapons": {"label": "武器", "color": "text-red-600", "bg": "bg-red-50"},
    "daily_items": {"label": "日常物品", "color": "text-teal-500", "bg": "bg-teal-50"},
    "food_drink": {"label": "食物/饮品", "color": "text-orange-500", "bg": "bg-orange-50"},
    "other": {"label": "其他", "color": "text-gray-500", "bg": "bg-gray-50"},
}

WORK_CATEGORY_SET = frozenset({"anime", "game", "vtuber", "copyright_all"})
FALLBACK_CARDS = {
    "artist": {"category": "artist", "cardGroup": "人气总榜 (Top Popular)"},
    "copyright": {"category": "copyright_all", "cardGroup": "全部版权"},
    "character": {"category": "character", "cardGroup": "热门角色"},
}
FALLBACK_PAIRS = frozenset(
    f"{item['category']}/{item['cardGroup']}" for item in FALLBACK_CARDS.values()
)


@lru_cache(maxsize=None)
def _load(name: str):
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def taxonomy_groups() -> list:
    return copy.deepcopy(_load("taxonomy.json")["groups"])


def seed_data() -> dict:
    return _load("static_tag_data.seed.json")


def registry_data() -> dict:
    return _load("general_card_registry.seed.json")


@lru_cache(maxsize=None)
def _entries() -> tuple:
    out = []
    for group in _load("taxonomy.json")["groups"]:
        for item in group["items"]:
            subs = item.get("subGroups") or []
            if not subs:
                out.append({"id": f"{item['id']}/{item['label']}", "group": group["group"],
                            "itemId": item["id"], "label": item["label"], "query": ""})
                continue
            for sub in subs:
                label = sub.get("label")
                if not label:
                    continue
                out.append({"id": f"{item['id']}/{label}", "group": group["group"],
                            "itemId": item["id"], "label": label, "query": sub.get("query") or ""})
    return tuple(out)


def taxonomy_entries() -> list:
    return [dict(e) for e in _entries()]


@lru_cache(maxsize=None)
def _category_set() -> frozenset:
    return frozenset(e["itemId"] for e in _entries())


def category_set() -> frozenset:
    return _category_set()


def general_category_set() -> frozenset:
    return frozenset(c for c in _category_set() if c not in WORK_CATEGORY_SET and c not in ("artist", "character"))


def allowed_categories_for(kind) -> frozenset | None:
    if kind is None or isinstance(kind, bool) or not isinstance(kind, int):
        return None
    if kind == 0:
        return general_category_set() - {"meta_tags"}
    if kind == 1:
        return frozenset({"artist"})
    if kind == 3:
        return WORK_CATEGORY_SET
    if kind == 4:
        return WORK_CATEGORY_SET | frozenset({"character"})
    if kind == 5:
        return frozenset({"meta_tags"})
    return None


def structural_valid_category(category: str) -> bool:
    return category == "general" or category in _category_set()


def _items_map() -> dict:
    out = {}
    for group in _load("taxonomy.json")["groups"]:
        for item in group["items"]:
            out[item["id"]] = {"group": group["group"], "item": item}
    return out


def find_item(item_id: str):
    entry = _items_map().get(str(item_id or ""))
    return copy.deepcopy(entry) if entry else None


def items_flat() -> list:
    out = []
    for group in taxonomy_groups():
        for item in group["items"]:
            item = dict(item)
            item["groupName"] = group["group"]
            out.append(item)
    return out


@lru_cache(maxsize=None)
def _long_tail_map() -> dict:
    return {e["category"]: e for e in registry_data().get("longTails", [])}


def find_general_long_tail(category: str):
    entry = _long_tail_map().get(str(category or ""))
    return copy.deepcopy(entry) if entry else None


def normalize_long_tail_key(raw) -> str:
    if not isinstance(raw, str):
        return ""
    text = re.sub(r"[^\x20-\x7E]", " ", raw)
    text = text.replace("(", " ").replace(")", " ")
    text = text.strip().lower()
    text = re.sub(r"[\s_]+", "_", text)
    return text.strip("_")


def fold_long_tail_key(raw) -> str:
    if not isinstance(raw, str):
        return ""
    text = re.sub(r"[^\x20-\x7E]", " ", raw)
    text = text.replace("(", " ").replace(")", " ")
    text = text.strip().lower()
    text = re.sub(r"[\s_]+", "_", text)
    return text.strip("_")


def is_long_tail_card_group(category, card_group) -> bool:
    if not isinstance(category, str) or not category or not isinstance(card_group, str) or not card_group:
        return False
    return fold_long_tail_key(card_group) == f"{fold_long_tail_key(category)}_long_tail"


def normalize_general_card_key(raw) -> str:
    if not isinstance(raw, str):
        return ""
    return re.sub(r"[\s_]+", "_", raw.strip().lower()).strip("_")


def card_name_key(raw) -> str:
    if not isinstance(raw, str):
        return ""
    name = raw.strip()
    if not name:
        return ""
    match = re.match(r"^(.*) \((.*)\)$", name)
    return normalize_general_card_key(match.group(2) if match else name)
