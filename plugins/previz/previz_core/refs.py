"""外部姿势参考库（ai-pose-gallery-zh）本地登记适配器。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import threading
from pathlib import Path
from urllib.parse import urlencode

from agentbridge import pathsafe

from .catalog import REF_ATTRIBUTION
from .errors import PrevizError

INDEX_REL = "data/pose-zh.json"
INDEX_MAX = 4 * 1024 * 1024
MAX_RECORDS = 10000
MAX_GALLERIES = 8
ITEM_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")
REQ_FIELDS = ("id", "体系", "姿势编号", "分类", "姿势名称", "角度", "缩略图", "原图")
IMAGE_EXTS = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
THUMB_MAX = 2 * 1024 * 1024
FULL_MAX = 16 * 1024 * 1024


def _is_reparse(info) -> bool:
    attrs = getattr(info, "st_file_attributes", 0) or 0
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _ensure_plain_file(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        raise PrevizError("not_found", "文件不存在") from exc
    except OSError as exc:
        raise PrevizError("path_denied", "文件不可访问") from exc
    if stat.S_ISLNK(info.st_mode) or _is_reparse(info) or not stat.S_ISREG(info.st_mode):
        raise PrevizError("path_denied", "不允许符号链接/重解析点或非常规文件")
    return info


def _rel_ok(rel: str) -> bool:
    if not isinstance(rel, str) or not rel or len(rel) > 200 or "\x00" in rel:
        return False
    if rel.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", rel):
        return False
    parts = re.split(r"[\\/]+", rel)
    if any(p in ("", ".", "..") for p in parts):
        return False
    if os.name == "nt" and any(":" in p for p in parts):
        return False
    return True


def _resolve_asset(root: Path, rel: str) -> Path:
    if not _rel_ok(rel):
        raise PrevizError("path_denied", "图片路径不合法")
    root_real = Path(os.path.realpath(str(root)))
    raw = root_real / rel
    # 原始未解引用路径逐级检查（防目录内 symlink/重解析点）
    cur = root_real
    for part in re.split(r"[\\/]+", rel):
        cur = cur / part
        if cur.exists() or cur.is_symlink():
            try:
                info = cur.lstat()
            except OSError as exc:
                raise PrevizError("path_denied", "图片路径不可访问") from exc
            if stat.S_ISLNK(info.st_mode) or _is_reparse(info):
                raise PrevizError("path_denied", "图片路径不允许符号链接/重解析点")
    resolved = pathsafe.resolve_within(root_real, rel)
    if resolved is None:
        raise PrevizError("path_denied", "图片路径越界")
    resolved = Path(resolved)
    if not resolved.is_file():
        raise PrevizError("not_found", "图片文件不存在")
    return resolved


class RefGalleryManager:
    def __init__(self, store):
        self.store = store
        self._lock = threading.Lock()
        self._cache = {}  # gallery id -> (signature, parsed_or_None)

    # ---------- state ----------
    def _state(self, strict: bool):
        try:
            raw = self.store.read_ref_galleries()
        except PrevizError as exc:
            if strict:
                raise PrevizError("storage_error", "参考库状态损坏或无法读取") from exc
            return None, "storage_error"
        if raw is None:
            return {"schema_version": 1, "galleries": []}, None
        if not isinstance(raw, dict) or raw.get("schema_version") != 1 or not isinstance(raw.get("galleries"), list):
            if strict:
                raise PrevizError("storage_error", "参考库状态结构无效")
            return None, "storage_error"
        if len(raw["galleries"]) > MAX_GALLERIES:
            if strict:
                raise PrevizError("storage_error", "参考库状态条目超限")
            return None, "storage_error"
        clean = []
        seen_ids = set()
        for i, g in enumerate(raw["galleries"]):
            ok_root = False
            if isinstance(g, dict) and isinstance(g.get("root"), str) and g["root"] and "\x00" not in g["root"] and len(g["root"]) <= 1024:
                try:
                    ok_root = Path(g["root"]).is_absolute()
                except (OSError, ValueError):
                    ok_root = False
            if not (isinstance(g, dict) and isinstance(g.get("id"), str) and re.match(r"^ref_[0-9a-f]{8}$", g["id"])
                    and g.get("format") == "ai-pose-gallery-zh" and ok_root
                    and isinstance(g.get("title"), str) and 1 <= len(g["title"]) <= 80
                    and g["id"] not in seen_ids):
                if strict:
                    raise PrevizError("storage_error", "参考库状态条目无效")
                return None, "storage_error"
            seen_ids.add(g["id"])
            clean.append({"id": g["id"], "title": g["title"], "format": g["format"], "root": g["root"],
                          "registered_at": g.get("registered_at", "")})
        return {"schema_version": 1, "galleries": clean}, None

    # ---------- parse ----------
    def _parse_root(self, root: str) -> dict:
        root_path = Path(root)
        try:
            if not root_path.is_dir():
                raise PrevizError("bad_file", "图库根目录不存在或不是目录")
        except OSError as exc:
            raise PrevizError("bad_file", "图库根目录不可访问") from exc
        # 索引必须位于 canonical root 内、原始路径常规文件非重解析点
        idx_raw = root_path / INDEX_REL
        try:
            info = idx_raw.lstat()
        except FileNotFoundError as exc:
            raise PrevizError("bad_file", "缺少 data/pose-zh.json") from exc
        except OSError as exc:
            raise PrevizError("path_denied", "索引文件不可访问") from exc
        if stat.S_ISLNK(info.st_mode) or _is_reparse(info) or not stat.S_ISREG(info.st_mode):
            raise PrevizError("path_denied", "索引文件不允许符号链接/重解析点")
        if info.st_size > INDEX_MAX:
            raise PrevizError("too_large", "索引文件超过 4 MiB")
        resolved = pathsafe.resolve_within(root_path, INDEX_REL)
        if resolved is None or Path(resolved) != Path(os.path.realpath(str(idx_raw))):
            raise PrevizError("path_denied", "索引文件越界")
        try:
            raw = json.loads(Path(resolved).read_text(encoding="utf-8-sig"))
        except Exception as exc:  # noqa: BLE001
            raise PrevizError("bad_file", "pose-zh.json 不是合法 JSON") from exc
        if not isinstance(raw, list):
            raise PrevizError("bad_file", "pose-zh.json 顶层必须是数组")
        if len(raw) > MAX_RECORDS:
            raise PrevizError("too_large", "索引条目超过 10,000")
        items = {}
        skipped = 0
        for rec in raw:
            if not isinstance(rec, dict):
                skipped += 1
                continue
            ok = True
            for f in REQ_FIELDS:
                v = rec.get(f)
                if not isinstance(v, str) or not v.strip() or len(v) > 200:
                    ok = False
                    break
            if not ok:
                skipped += 1
                continue
            iid = rec["id"].strip()
            if not ITEM_ID_RE.match(iid) or iid in items:
                skipped += 1
                continue
            if not _rel_ok(rec["缩略图"]) or not _rel_ok(rec["原图"]):
                skipped += 1
                continue
            search = rec.get("检索")
            if search is None or (isinstance(search, str) and not search.strip()):
                search = " ".join(rec.get(k, "") for k in ("id", "体系", "姿势编号", "分类", "姿势名称", "角度"))
            if not isinstance(search, str) or len(search) > 200:
                skipped += 1
                continue
            item = {
                "id": iid,
                "system": rec["体系"].strip(),
                "number": rec["姿势编号"].strip(),
                "category": rec["分类"].strip(),
                "name": rec["姿势名称"].strip(),
                "angle": rec["角度"].strip(),
                "thumb": rec["缩略图"],
                "image": rec["原图"],
                "search": search,
            }
            item["_search_low"] = " ".join([item["id"], item["system"], item["number"], item["category"], item["name"], item["angle"], search]).lower()
            items[iid] = item
        if not items:
            raise PrevizError("bad_file", "索引没有可用条目")
        groups = {}
        group_order = []
        systems = {}
        categories = {}
        angles = {}
        for item in items.values():
            key = (item["system"], item["number"])
            gid = "g_" + hashlib.sha1((key[0] + "\x00" + key[1]).encode("utf-8")).hexdigest()[:12]
            if gid not in groups:
                groups[gid] = {
                    "group_id": gid, "number": item["number"], "name": item["name"],
                    "system": item["system"], "category": item["category"], "angles": [], "_ids": [],
                }
                group_order.append(gid)
            g = groups[gid]
            if not any(a["angle"] == item["angle"] for a in g["angles"]):
                g["angles"].append({"angle": item["angle"], "item_id": item["id"]})
                g["_ids"].append(item["id"])
            systems[item["system"]] = systems.get(item["system"], 0) + 1
            categories[item["category"]] = categories.get(item["category"], 0) + 1
            angles[item["angle"]] = angles.get(item["angle"], 0) + 1
        def natkey(s):
            import re as _re
            return [int(x) if x.isdigit() else x.lower() for x in _re.split(r"(\d+)", str(s))]
        system_order = list(systems.keys())
        ordered_groups = []
        for sysname in system_order:
            gs = [groups[g] for g in group_order if groups[g]["system"] == sysname]
            gs.sort(key=lambda g: natkey(g["number"]))
            ordered_groups.extend(gs)
        return {
            "available": True,
            "count": len(items),
            "skipped": skipped,
            "groups_total": len(groups),
            "systems": [{"name": k, "count": systems[k]} for k in system_order],
            "categories": [{"name": k, "count": v} for k, v in categories.items()],
            "angles": [{"name": k, "count": v} for k, v in angles.items()],
            "groups": ordered_groups,
            "items": items,
        }

    def _gallery_info(self, g: dict):
        root = Path(g["root"])
        idx = root / INDEX_REL
        try:
            st = idx.stat()
            sig = (st.st_mtime_ns, st.st_size, str(root))
        except (OSError, ValueError):
            return None, "source_missing"
        with self._lock:
            hit = self._cache.get(g["id"])
            if hit and hit[0] == sig:
                return hit[1], None
        try:
            parsed = self._parse_root(g["root"])
        except PrevizError as exc:
            if exc.code in ("bad_file", "path_denied", "not_found", "too_large") and not idx.exists():
                return None, "source_missing"
            return None, exc.message
        with self._lock:
            self._cache[g["id"]] = (sig, parsed)
        return parsed, None

    # ---------- public ops ----------
    def register(self, path: str, title: str | None = None):
        if not isinstance(path, str) or not path.strip() or len(path) > 1024 or "\x00" in path:
            raise PrevizError("bad_param", "path 必须是非空绝对路径字符串")
        raw = Path(path.strip())
        if not raw.is_absolute():
            raise PrevizError("bad_param", "path 必须是绝对路径")
        try:
            canonical = Path(os.path.realpath(str(raw)))
        except OSError as exc:
            raise PrevizError("bad_file", "路径无法解析") from exc
        if not canonical.is_dir():
            raise PrevizError("bad_file", "路径不存在或不是目录")
        parsed = self._parse_root(str(canonical))
        if title is not None:
            if not isinstance(title, str):
                raise PrevizError("bad_param", "title 必须是字符串")
            t = title.strip()
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in t):
                raise PrevizError("bad_param", "title 含控制字符")
            if len(t) > 80:
                raise PrevizError("bad_param", "title 最多 80 字")
        else:
            t = ""
        with self.store.lock("refs"):
            state, warn = self._state(strict=True)
            for g in state["galleries"]:
                if Path(os.path.realpath(g["root"])) == canonical:
                    if t:
                        g["title"] = t
                        self.store.write_ref_galleries(state)
                    with self._lock:
                        self._cache[g["id"]] = ((parsed and (Path(canonical) / INDEX_REL).stat().st_mtime_ns,
                                                 (Path(canonical) / INDEX_REL).stat().st_size, str(canonical)), parsed)
                    return {"created": False, "id": g["id"], "title": g["title"], "count": parsed["count"],
                            "groups": parsed["groups_total"], "skipped": parsed["skipped"]}
            if len(state["galleries"]) >= MAX_GALLERIES:
                raise PrevizError("conflict", f"最多登记 {MAX_GALLERIES} 个参考库")
            gid = "ref_" + secrets.token_hex(4)
            while any(g["id"] == gid for g in state["galleries"]):
                gid = "ref_" + secrets.token_hex(4)
            title = t or "姿势参考库"
            entry = {"id": gid, "title": title, "format": "ai-pose-gallery-zh", "root": str(canonical),
                     "registered_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(timespec="seconds")}
            state["galleries"].append(entry)
            self.store.write_ref_galleries(state)
            idx = canonical / INDEX_REL
            st = idx.stat()
            with self._lock:
                self._cache[gid] = ((st.st_mtime_ns, st.st_size, str(canonical)), parsed)
            return {"created": True, "id": gid, "title": title, "count": parsed["count"],
                    "groups": parsed["groups_total"], "skipped": parsed["skipped"]}

    def remove(self, gallery_id: str):
        if not isinstance(gallery_id, str) or not re.match(r"^ref_[0-9a-f]{8}$", gallery_id):
            raise PrevizError("bad_param", "gallery id 不合法")
        with self.store.lock("refs"):
            state, warn = self._state(strict=True)
            hit = next((g for g in state["galleries"] if g["id"] == gallery_id), None)
            if not hit:
                raise PrevizError("not_found", "参考库不存在")
            state["galleries"] = [g for g in state["galleries"] if g["id"] != gallery_id]
            self.store.write_ref_galleries(state)
            with self._lock:
                self._cache.pop(gallery_id, None)
            return {"id": gallery_id, "deleted": True}

    def list_galleries(self):
        state, warn = self._state(strict=False)
        if state is None:
            return {"galleries": [], "warning": "storage_error"}
        out = []
        for g in state["galleries"]:
            parsed, perr = self._gallery_info(g)
            if parsed:
                out.append({
                    "id": g["id"], "title": g["title"], "format": g["format"], "available": True,
                    "count": parsed["count"], "groups": parsed["groups_total"], "skipped": parsed["skipped"],
                    "systems": parsed["systems"], "categories": parsed["categories"], "angles": parsed["angles"],
                    "attribution": REF_ATTRIBUTION,
                })
            else:
                out.append({
                    "id": g["id"], "title": g["title"], "format": g["format"], "available": False,
                    "count": 0, "groups": 0, "skipped": 0, "warning": perr or "source_missing",
                    "systems": [], "categories": [], "angles": [], "attribution": REF_ATTRIBUTION,
                })
        return {"galleries": out}

    def _find_gallery(self, gallery_id: str):
        if not isinstance(gallery_id, str) or not re.match(r"^ref_[0-9a-f]{8}$", gallery_id):
            raise PrevizError("bad_param", "gallery id 不合法")
        state, warn = self._state(strict=False)
        if state is None:
            raise PrevizError("storage_error", "参考库状态损坏")
        g = next((x for x in state["galleries"] if x["id"] == gallery_id), None)
        if not g:
            raise PrevizError("not_found", "参考库不存在")
        parsed, perr = self._gallery_info(g)
        if not parsed:
            raise PrevizError("bad_file", "参考库源目录不可用")
        return g, parsed

    def groups(self, gallery_id: str, *, q="", system="", category="", angle="", limit=24, offset=0):
        g, parsed = self._find_gallery(gallery_id)
        if not isinstance(q, str) or len(q) > 100:
            raise PrevizError("bad_param", "q 最多 100 字")
        for name, val in (("system", system), ("category", category), ("angle", angle)):
            if not isinstance(val, str) or len(val) > 80:
                raise PrevizError("bad_param", f"{name} 不合法")
        try:
            limit = int(limit)
            offset = int(offset)
        except (TypeError, ValueError) as exc:
            raise PrevizError("bad_param", "limit/offset 必须是整数") from exc
        if limit < 1 or limit > 96 or offset < 0:
            raise PrevizError("bad_param", "limit 需 1..96，offset 需 ≥0")
        ql = q.strip().lower()
        rows = []
        for grp in parsed["groups"]:
            if system and grp["system"] != system:
                continue
            if category and grp["category"] != category:
                continue
            if angle and not any(a["angle"] == angle for a in grp["angles"]):
                continue
            if ql:
                matched = any(ql in parsed["items"][iid]["_search_low"] for iid in grp["_ids"])
                if not matched:
                    continue
            rows.append(grp)
        total = len(rows)
        page = rows[offset:offset + limit]

        def url(iid, size):
            return "/api/previz/v1/refs/image?" + urlencode({"gallery": gallery_id, "item": iid, "size": size})

        items = []
        for grp in page:
            angles = []
            for a in grp["angles"]:
                it = parsed["items"][a["item_id"]]
                angles.append({
                    "angle": a["angle"], "item_id": a["item_id"], "检索": it["search"],
                    "thumb_url": url(a["item_id"], "thumb"), "image_url": url(a["item_id"], "full"),
                })
            items.append({
                "group_id": grp["group_id"], "number": grp["number"], "name": grp["name"],
                "system": grp["system"], "category": grp["category"], "angles": angles,
            })
        return {"total": total, "offset": offset, "limit": limit, "available": True, "items": items,
                "gallery": {"id": g["id"], "title": g["title"]}, "attribution": REF_ATTRIBUTION}

    def image(self, gallery_id: str, item_id: str, size: str = "thumb"):
        if not isinstance(item_id, str) or not ITEM_ID_RE.match(item_id):
            raise PrevizError("bad_param", "item 不合法")
        if size not in ("thumb", "full"):
            raise PrevizError("bad_param", "size 必须是 thumb/full")
        g, parsed = self._find_gallery(gallery_id)
        it = parsed["items"].get(item_id)
        if not it:
            raise PrevizError("not_found", "条目不存在")
        order = [("thumb", it["thumb"]), ("full", it["image"])] if size == "thumb" else [("full", it["image"]), ("thumb", it["thumb"])]
        last_err = None
        for mode, rel in order:
            path = None
            try:
                path = _resolve_asset(Path(g["root"]), rel)
            except PrevizError as exc:
                last_err = exc
                continue
            ext = path.suffix.lower()
            if ext not in IMAGE_EXTS:
                last_err = PrevizError("not_found", "不支持的图片格式")
                continue
            limit = THUMB_MAX if mode == "thumb" else FULL_MAX
            try:
                st = _ensure_plain_file(path)
                if st.st_size > limit:
                    raise PrevizError("too_large", "图片超过大小上限")
                data = path.read_bytes()
            except PrevizError as exc:
                last_err = exc
                continue
            except OSError as exc:
                last_err = PrevizError("not_found", "图片读取失败")
                continue
            headers = {
                "Content-Type": IMAGE_EXTS[ext],
                "Cache-Control": "private, max-age=3600",
                "ETag": f'"{st.st_mtime_ns:x}-{st.st_size:x}"',
            }
            return data, headers
        raise last_err or PrevizError("not_found", "图片不存在")
