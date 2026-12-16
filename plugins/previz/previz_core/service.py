"""Previz 业务服务：catalog / validate / projects / library / refs。"""
from __future__ import annotations

import copy
import re
import secrets
from pathlib import Path

from . import catalog as catalog_mod
from . import cdp, schema
from .errors import PrevizError
from .refs import RefGalleryManager
from .store import PrevizStore


def _get_kind(kind: str):
    if not isinstance(kind, str):
        kind = "scene"
    kind = kind.strip().lower() or "scene"
    if kind not in ("scene", "project", "pack"):
        raise PrevizError("bad_param", "kind 必须是 scene/project/pack")
    return kind


class PrevizService:
    def __init__(self, ctx):
        self.ctx = ctx
        self.builtin = catalog_mod.load_builtin()
        self.store = PrevizStore(Path(ctx.state_dir("previz")))
        self.refs = RefGalleryManager(self.store)
        self._browser_probe = None

    # ---------- library helpers ----------
    def _library_empty(self):
        return catalog_mod.empty_library()

    def _load_library(self, *, strict: bool):
        try:
            raw = self.store.read_library()
            if raw is None:
                return self._library_empty(), None
            lib = schema.validate_library_data(raw, self.builtin)
            return lib, None
        except PrevizError as exc:
            if strict:
                if exc.code == "storage_error":
                    raise
                raise PrevizError("storage_error", "扩展库文件损坏") from exc
            return self._library_empty(), "library_unreadable"
        except Exception as exc:  # noqa: BLE001 - 损坏库畸形结构统一降级
            if strict:
                raise PrevizError("storage_error", "扩展库文件损坏") from exc
            return self._library_empty(), "library_unreadable"

    # ---------- catalog / status ----------
    def catalog(self):
        lib, warning = self._load_library(strict=False)
        cat = catalog_mod.compose_catalog(self.builtin, lib)
        if warning:
            cat["warnings"] = [warning]
        return cat

    def status(self):
        lib, warning = self._load_library(strict=False)
        cat = catalog_mod.compose_catalog(self.builtin, lib)
        refs_summary = self.refs.list_galleries()
        browser = None
        try:
            path, family = cdp.find_browser(None)
            browser = {"available": True, "family": family}
        except PrevizError:
            browser = {"available": False, "family": ""}
        projects = 0
        try:
            projects = len(self.store.list_projects())
        except PrevizError:
            projects = 0
        return {
            "version": self.ctx.manifest.get("version", "1.0.0"),
            "generator": catalog_mod.GENERATOR,
            "modules": len(cat["modules"]),
            "projections": len(cat["projections"]),
            "poses": {
                "legacy": len(cat["poses"]["legacy"]),
                "library": len(cat["poses"]["library"]),
                "custom": len(cat["poses"]["custom"]),
            },
            "views": len(cat["views"]["items"]),
            "scenes": len(cat["scenes"]["items"]),
            "projects": projects,
            "ref_galleries": {
                "registered": len(refs_summary.get("galleries", [])),
                "available": sum(1 for g in refs_summary.get("galleries", []) if g.get("available")),
            },
            "headless": browser,
            **({"library_warning": warning} if warning else {}),
        }

    # ---------- validate ----------
    def validate(self, kind: str, data, *, replace_existing: bool = False):
        kind = _get_kind(kind)
        if kind == "scene":
            normalized, warnings = schema.validate_scene(data, self.builtin)
        elif kind == "project":
            normalized, warnings = schema.validate_project(data, self.builtin)
        else:
            lib, warning = self._load_library(strict=False)
            if warning:
                # 损坏库不影响结构预演，但导入应用会拒绝
                lib = self._library_empty()
            normalized = schema.validate_pack(data, self.builtin, lib, replace_existing=replace_existing)
            warnings = []
        return {"kind": kind, "normalized": normalized, "warnings": warnings}

    # ---------- projects ----------
    def projects_list(self):
        return {"projects": self.store.list_projects()}

    def projects_get(self, pid: str):
        if not isinstance(pid, str) or not pid:
            raise PrevizError("bad_param", "缺少项目 id")
        project = self.store.get_project(pid, validate=schema.validate_project, builtin=self.builtin)
        return project

    def projects_save(self, body: dict):
        if not isinstance(body, dict):
            raise PrevizError("bad_param", "请求体必须是 JSON 对象")
        name = body.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
            raise PrevizError("bad_param", "name 必须是 1..80 字字符串")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in name.strip()):
            raise PrevizError("bad_param", "name 含控制字符")
        scene = body.get("scene")
        if not isinstance(scene, dict):
            raise PrevizError("bad_param", "scene 必须是对象")
        pid = body.get("id")
        if pid is not None and not isinstance(pid, str):
            raise PrevizError("bad_param", "id 必须是字符串")
        normalized, warnings = schema.validate_scene_full(scene, self.builtin)
        result = self.store.save_project(name.strip(), normalized, pid=pid)
        return {"id": result["summary"]["id"], "summary": result["summary"], "created": result["created"],
                "warnings": warnings}

    def projects_delete(self, body: dict):
        if not isinstance(body, dict):
            raise PrevizError("bad_param", "请求体必须是 JSON 对象")
        return self.store.delete_project(body.get("id"))

    # ---------- library ----------
    def _merged_cats(self, lib, kind):
        base = self.builtin["poses"]["categories"] if kind == "poses" else self.builtin["views"]["categories"]
        out = [dict(c) for c in base]
        known = {c["id"] for c in out}
        for c in (lib.get("categories") or {}).get(kind, []):
            if c["id"] not in known:
                out.append(dict(c))
                known.add(c["id"])
        return out

    def library_export(self):
        lib, warning = self._load_library(strict=True)
        return {
            "format": "previz-pack/1",
            "name": "我的扩展库",
            "categories": {"poses": lib["categories"]["poses"], "views": lib["categories"]["views"]},
            "poses": lib["poses"],
            "views": lib["views"],
            "scenes": lib["scenes"],
        }

    def library_save(self, body: dict):
        if not isinstance(body, dict):
            raise PrevizError("bad_param", "请求体必须是 JSON 对象")
        kind = body.get("kind")
        if kind not in ("pose", "view", "scene"):
            raise PrevizError("bad_param", "kind 必须是 pose/view/scene")
        item = body.get("item")
        if not isinstance(item, dict):
            raise PrevizError("bad_param", "item 必须是对象")
        update = body.get("update", False)
        if not isinstance(update, bool):
            raise PrevizError("bad_param", "update 必须是布尔值")
        limits = {"pose": 200, "view": 100, "scene": 50}
        with self.store.lock("library"):
            lib, _w = self._load_library(strict=True)
            if kind == "pose":
                reserved = schema._ids(self.builtin["poses"]["legacy"]) | schema._ids(self.builtin["poses"]["library"]) | schema._ids(lib["poses"])
                cats = self._merged_cats(lib, "poses")
                norm = schema._validate_pose_item(item, self.builtin, cats, where="item", reserved_ids=(reserved - schema._ids(lib["poses"])))
                target_list = lib["poses"]
                builtin_ids = schema._ids(self.builtin["poses"]["legacy"]) | schema._ids(self.builtin["poses"]["library"])
            elif kind == "view":
                builtin_ids = schema._ids(self.builtin["views"]["views"])
                cats = self._merged_cats(lib, "views")
                norm = schema._validate_view_item(item, self.builtin, cats, where="item")
                target_list = lib["views"]
            else:
                builtin_ids = schema._ids(self.builtin["scenes"]["scenes"])
                norm = schema._validate_scene_item(item, self.builtin, "item", extra_poses=lib["poses"])
                target_list = lib["scenes"]
            if norm["id"] in builtin_ids:
                raise PrevizError("conflict", "内置条目不可覆盖")
            existing = next((x for x in target_list if x["id"] == norm["id"]), None)
            if existing is not None and not update:
                raise PrevizError("conflict", "同 ID 自定义条目已存在；如需修改请显式 update")
            if update and existing is None:
                raise PrevizError("not_found", "要更新的自定义条目不存在")
            if existing is not None:
                target_list[target_list.index(existing)] = norm
            else:
                if len(target_list) >= limits[kind]:
                    raise PrevizError("too_large", f"自定义 {kind} 数量已达上限 {limits[kind]}")
                target_list.append(norm)
            self.store.write_library(lib)
            return {"item": norm, "counts": {"poses": len(lib["poses"]), "views": len(lib["views"]), "scenes": len(lib["scenes"])}}

    def library_delete(self, body: dict):
        if not isinstance(body, dict):
            raise PrevizError("bad_param", "请求体必须是 JSON 对象")
        kind = body.get("kind")
        if kind not in ("pose", "view", "scene"):
            raise PrevizError("bad_param", "kind 必须是 pose/view/scene")
        item_id = body.get("id")
        if not isinstance(item_id, str) or not schema.ID_RE.match(item_id):
            raise PrevizError("bad_param", "id 不合法")
        with self.store.lock("library"):
            lib, _w = self._load_library(strict=True)
            key = {"pose": "poses", "view": "views", "scene": "scenes"}[kind]
            builtin_ids = {
                "pose": schema._ids(self.builtin["poses"]["legacy"]) | schema._ids(self.builtin["poses"]["library"]),
                "view": schema._ids(self.builtin["views"]["views"]),
                "scene": schema._ids(self.builtin["scenes"]["scenes"]),
            }[kind]
            if item_id in builtin_ids:
                raise PrevizError("conflict", "内置条目不可删除")
            target = next((x for x in lib[key] if x["id"] == item_id), None)
            if target is None:
                raise PrevizError("not_found", "自定义条目不存在")
            if kind == "pose":
                for sc in lib["scenes"]:
                    for obj in sc.get("objects", []):
                        raw_pose = obj.get("pose")
                        if isinstance(raw_pose, str):
                            resolved = schema._resolve_pose(raw_pose, self.builtin, extra_poses=lib["poses"])
                            if resolved == item_id or raw_pose == item_id or raw_pose.strip().lower() == item_id.lower() or raw_pose == target.get("name"):
                                raise PrevizError("conflict", f"该姿势被自定义场景 {sc['id']} 引用，请先删除或修改场景")
            lib[key] = [x for x in lib[key] if x["id"] != item_id]
            self.store.write_library(lib)
            return {"deleted": True, "id": item_id, "counts": {"poses": len(lib["poses"]), "views": len(lib["views"]), "scenes": len(lib["scenes"])}}

    def library_import(self, body: dict):
        if not isinstance(body, dict):
            raise PrevizError("bad_param", "请求体必须是 JSON 对象")
        pack_raw = body.get("pack")
        dry_run = body.get("dry_run", True)
        replace_existing = body.get("replace_existing", False)
        if not isinstance(dry_run, bool) or not isinstance(replace_existing, bool):
            raise PrevizError("bad_param", "dry_run/replace_existing 必须是布尔值")
        with self.store.lock("library"):
            lib, _w = self._load_library(strict=True)
            pack = schema.validate_pack(pack_raw, self.builtin, lib, replace_existing=replace_existing)
            added = {"poses": [], "views": [], "scenes": []}
            replaced = {"poses": [], "views": [], "scenes": []}
            for kind_in, kind_lib, field in (("poses", "poses", "poses"), ("views", "views", "views"), ("scenes", "scenes", "scenes")):
                existing_ids = {x["id"] for x in lib[field]}
                for item in pack[field]:
                    if item["id"] in existing_ids:
                        replaced[kind_in].append(item["id"])
                    else:
                        added[kind_in].append(item["id"])
            cats_added = 0
            for ck, pk in (("poses", "poses"), ("views", "views")):
                have = {c["id"] for c in lib["categories"][pk]}
                for c in pack["categories"].get(pk, []):
                    if c["id"] not in have:
                        cats_added += 1
            limits = {"poses": 200, "views": 100, "scenes": 50}
            for field, lim in limits.items():
                final_ids = {x["id"] for x in lib[field]} | {x["id"] for x in pack[field]}
                if len(final_ids) > lim:
                    raise PrevizError("too_large", f"扩展包合并后 {field} 数量超过上限 {lim}")
            result = {
                "dry_run": dry_run, "added": added, "replaced": replaced,
                "ids": {k: [x["id"] for x in pack[k]] for k in ("poses", "views", "scenes")},
                "categories_added": cats_added,
            }
            if dry_run:
                return result
            for ck, pk in (("poses", "poses"), ("views", "views")):
                have = {c["id"] for c in lib["categories"][pk]}
                for c in pack["categories"].get(pk, []):
                    if c["id"] not in have:
                        lib["categories"][pk].append(dict(c))
                        have.add(c["id"])
            for field in ("poses", "views", "scenes"):
                by_id = {x["id"]: i for i, x in enumerate(lib[field])}
                for item in pack[field]:
                    if item["id"] in by_id:
                        lib[field][by_id[item["id"]]] = item
                    else:
                        lib[field].append(item)
            self.store.write_library(lib)
            result["counts"] = {"poses": len(lib["poses"]), "views": len(lib["views"]), "scenes": len(lib["scenes"])}
            return result

    # ---------- refs ----------
    def refs_galleries(self):
        return self.refs.list_galleries()

    def refs_register(self, body: dict):
        if not isinstance(body, dict):
            raise PrevizError("bad_param", "请求体必须是 JSON 对象")
        return self.refs.register(body.get("path"), body.get("title"))

    def refs_remove(self, body: dict):
        if not isinstance(body, dict):
            raise PrevizError("bad_param", "请求体必须是 JSON 对象")
        return self.refs.remove(body.get("id"))

    def refs_groups(self, query: dict):
        return self.refs.groups(
            query.get("gallery"), q=query.get("q", ""), system=query.get("system", ""),
            category=query.get("category", ""), angle=query.get("angle", ""),
            limit=query.get("limit", 24), offset=query.get("offset", 0),
        )

    def refs_image(self, query: dict):
        data, headers = self.refs.image(query.get("gallery"), query.get("item"), query.get("size", "thumb"))
        return 200, headers, data
