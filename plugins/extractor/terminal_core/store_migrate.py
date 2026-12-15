"""抽取器终端存储 · 迁移域：备份/回滚、导入建库、注册表记录与 manual 迁移。"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any
from .errors import (
    E_BAD_IMPORT,
    E_BAD_PARAM,
    E_BAD_PATH,
    E_CONFLICT,
    E_DATA_CORRUPT,
    E_EMPTY,
    E_ENTRY_NOT_FOUND,
    E_LIBRARY_NOT_FOUND,
    E_LIMIT,
    E_NOT_FOUND,
    E_SCHEMA,
    E_TOO_LONG,
    E_WRITE_FAILED,
    TerminalCoreError,
)
from .importers import (
    MAX_IMPORT_BYTES,
    MAX_IMPORT_ENTRIES,
    detect_kind,
    extract_entries,
    flatten_import_payload,
    normalize_slots,
)
from .jsonio import (
    FileLock,
    append_line,
    atomic_write_json,
    atomic_write_text,
    ensure_dir,
    read_json,
    write_probe,
)
from .normalize import (
    ID_SCHEME_VERSION,
    entry_id,
    has_blank_line,
    new_import_id,
    new_library_id,
    normalize_text,
    prepare_body,
    text_digest,
)
from .render import (
    MAX_TEXT,
    render_entry,
    validate_prompt,
)

from .store_core import (
    KEEP_BACKUPS,
    SCHEMA_VERSION,
    _VOLUME,
    _now,
    _safe_rel,
    validate_fs_path,
)

class StoreMigrateMixin:
    def _prune_backups(self) -> None:
        base = self.root / "backups"
        if not base.is_dir():
            return
        dirs = [d for d in base.iterdir() if d.is_dir() and not d.name.startswith("corrupt-")]
        dirs.sort(key=lambda p: p.name, reverse=True)
        for d in dirs[KEEP_BACKUPS:]:
            shutil.rmtree(d, ignore_errors=True)

    def _backup_paths(
        self,
        paths: list[Path],
        label: str,
        *,
        managed_dir: Path | None = None,
        managed_patterns: tuple[str, ...] = (),
    ) -> str | None:
        """把文件复制到 backups/<id>/ 并写 ROLLBACK.json；返回 backup id。

        `managed_dir` + `managed_patterns` 记录“这个库的条目文件集合”：
        回滚时会把备份之后新增的同模式文件删掉，再还原备份内容。
        """
        existing = [p for p in paths if p.exists()]
        if not existing:
            return None
        backup_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{label}-{new_import_id()[:6]}"
        dest = self.root / "backups" / backup_id
        ensure_dir(dest)
        manifest = {"schema_version": SCHEMA_VERSION, "created_at": _now(), "files": []}
        for fp in existing:
            rel = fp.resolve().relative_to(self.root.resolve()).as_posix()
            target = dest / rel
            ensure_dir(target.parent)
            shutil.copy2(fp, target)
            manifest["files"].append({"path": rel})
        if managed_dir is not None:
            manifest["managed_dir"] = managed_dir.resolve().relative_to(self.root.resolve()).as_posix()
            manifest["managed_patterns"] = list(managed_patterns)
        atomic_write_json(dest / "ROLLBACK.json", manifest)
        self._prune_backups()
        return backup_id

    def _backup_library(self, lib: dict, label: str) -> str | None:
        directory = self._library_dir(lib)
        paths = [self.index_path]
        if directory.is_dir():
            for fp in directory.iterdir():
                if not fp.is_file():
                    continue
                if _VOLUME.match(fp.name) or fp.name in ("entries.jsonl", "library.json", "slots.json"):
                    paths.append(fp)
        return self._backup_paths(
            paths,
            label,
            managed_dir=directory,
            managed_patterns=("manual-C*.txt", "entries.jsonl", "library.json", "slots.json"),
        )

    def rollback_backup(self, backup_id: str) -> dict:
        safe_id = str(backup_id or "")
        if not re.match(r"^[A-Za-z0-9_.\-]{1,80}$", safe_id):
            raise TerminalCoreError(E_BAD_PARAM, "backup id 不合法")
        directory = self.root / "backups" / safe_id
        manifest_fp = directory / "ROLLBACK.json"
        if not manifest_fp.exists():
            raise TerminalCoreError(E_NOT_FOUND, f"备份不存在：{safe_id}")
        try:
            manifest = read_json(manifest_fp, None)
        except (ValueError, OSError) as exc:
            raise TerminalCoreError(
                E_DATA_CORRUPT, f"ROLLBACK.json 损坏，已备份到 {self._index_corrupt(manifest_fp).name}"
            ) from exc
        if not isinstance(manifest, dict):
            raise self._corrupt(manifest_fp, "ROLLBACK.json")
        self._schema_guard(manifest, manifest_fp, "ROLLBACK.json")
        restored = []
        removed = []
        with self._lock:
            self._ensure_layout()
            known = {str((item or {}).get("path") or "") for item in manifest.get("files") or []}
            managed_rel = manifest.get("managed_dir")
            patterns = [str(p) for p in (manifest.get("managed_patterns") or [])]
            if managed_rel and patterns:
                managed = _safe_rel(self.root, self.root / str(managed_rel))
                if managed.is_dir():
                    for fp in managed.iterdir():
                        if not fp.is_file():
                            continue
                        rel = fp.resolve().relative_to(self.root.resolve()).as_posix()
                        if rel in known:
                            continue
                        if any(fp.match(pat) for pat in patterns):
                            fp.unlink()
                            removed.append(rel)
            for item in manifest.get("files") or []:
                rel = str((item or {}).get("path") or "")
                if not rel:
                    continue
                target = _safe_rel(self.root, self.root / rel)
                src = directory / rel
                if not src.exists():
                    raise TerminalCoreError(E_DATA_CORRUPT, f"备份缺少文件：{rel}")
                atomic_write_text(target, src.read_text(encoding="utf-8"))
                restored.append(rel)
            self._invalidate()
        return {"backup_id": safe_id, "restored": restored, "removed": removed}

    def _content_digest(self, bodies: list[str]) -> str:
        uniq = sorted({text_digest(b) for b in bodies})
        import hashlib

        return hashlib.sha256("\n".join(uniq).encode("utf-8")).hexdigest()

    def import_entries(
        self,
        bodies: list[str],
        *,
        kind: str = "json",
        source: str = "",
        name: str = "",
        library_id: str | None = None,
        slots: Any = None,
        dry_run: bool = False,
    ) -> dict:
        if not bodies:
            raise TerminalCoreError(E_BAD_IMPORT, "没有可导入的条目")
        if len(bodies) > MAX_IMPORT_ENTRIES:
            raise TerminalCoreError(E_LIMIT, f"条目数超过上限 {MAX_IMPORT_ENTRIES}")
        prepared: list[str] = []
        total_bytes = 0
        for body in bodies:
            b = prepare_body(body)
            if not b:
                continue
            if len(b) > MAX_TEXT:
                raise TerminalCoreError(E_TOO_LONG, "导入条目过长")
            total_bytes += len(b.encode("utf-8"))
            if total_bytes > MAX_IMPORT_BYTES:
                raise TerminalCoreError(
                    E_LIMIT, f"导入总大小超过上限 {MAX_IMPORT_BYTES // 1024 // 1024} MB"
                )
            prepared.append(b)
        if not prepared:
            raise TerminalCoreError(E_BAD_IMPORT, "没有可导入的条目")
        digest = self._content_digest(prepared)
        if slots is not None:
            # slots 先验：任何不合法 / 过新都在写条目之前失败，避免部分写入
            slots = normalize_slots(slots)
        if not dry_run:
            # 先验导入登记表：schema 过新 / 损坏时不允许先写条目再报错
            self._registry_check()

        with self._lock:
            cache = self._ensure_index()
            if library_id:
                lib = self._resolve_library(cache, library_id)
                if lib.get("kind") == "manual" and not name:
                    pass
                existing = cache["libraries"][lib["id"]]
                existing_ids = set(existing["by_id"])
                created_new = False
            else:
                lib = None
                existing = None
                existing_ids = set()
                wanted = {text_digest(body) for body in prepared}

                def _have(item) -> set[str]:
                    lid = str(item["meta"].get("id") or "")
                    return {
                        str(eid).split(":", 1)[1]
                        for eid in item["by_id"]
                        if str(eid).startswith(lid + ":")
                    }

                ordered = sorted(
                    cache["libraries"].values(),
                    key=lambda it: (str(it["meta"].get("kind") or ""), str(it["meta"].get("id") or "")),
                )
                # 同一内容重复导入：直接返回已有导入库
                for item in ordered:
                    meta = item["meta"]
                    if meta.get("kind") == "imported" and meta.get("source_digest") == digest:
                        lib = meta
                        existing = item
                        existing_ids = set(item["by_id"])
                        break
                # 整批内容已完整存在于某个库（imported 优先，其次 manual）：不新建
                if lib is None:
                    for item in ordered:
                        if wanted <= _have(item):
                            lib = item["meta"]
                            existing = item
                            existing_ids = set(item["by_id"])
                            break
                # 跨库覆盖：每个条目都在现有库里，但没有一个库单独覆盖全部 → 不新建
                if lib is None:
                    union: set[str] = set()
                    cover_ids: list[str] = []
                    cover_names: list[str] = []
                    for item in ordered:
                        have = _have(item)
                        if not (wanted & have):
                            continue
                        union |= have
                        lid = str(item["meta"].get("id") or "")
                        if lid:
                            cover_ids.append(lid)
                            cover_names.append(str(item["meta"].get("name") or lid))
                    if wanted <= union:
                        result = {
                            "dry_run": bool(dry_run),
                            "library_id": cover_ids[0] if cover_ids else None,
                            "planned_library_id": None,
                            "source": source,
                            "kind": kind,
                            "entries": len(prepared),
                            "added": 0,
                            "duplicates": len(prepared),
                            "content_digest": digest,
                            "duplicate": True,
                            "duplicate_of": {
                                "library_id": cover_ids[0] if cover_ids else "",
                                "library_ids": cover_ids,
                                "libraries": [
                                    {"id": lid, "name": name}
                                    for lid, name in zip(cover_ids, cover_names)
                                ],
                                "name": "、".join(cover_names) or "多个现有库",
                            },
                            "message": "导入内容已存在于多个现有库，未新建库、未写入任何条目。",
                        }
                        if not dry_run:
                            self._record_import(result, slots is not None)
                            self._invalidate()
                        return result
                # 部分重叠：并入 overlap 最大的 imported 库，避免新建重复库
                if lib is None:
                    candidates = []
                    for item in ordered:
                        if item["meta"].get("kind") != "imported":
                            continue
                        overlap = len(wanted & _have(item))
                        if overlap:
                            candidates.append((overlap, item))
                    if candidates:
                        candidates.sort(key=lambda pair: (-pair[0], str(pair[1]["meta"].get("id") or "")))
                        item = candidates[0][1]
                        lib = item["meta"]
                        existing = item
                        existing_ids = set(item["by_id"])
                created_new = lib is None

            if slots is not None and not created_new and lib is not None:
                # 目标库既有 slots.json 先 checked：过新/损坏时不得先追加条目
                self._checked_slots(self._slots_path(lib))

            seen = set(existing_ids)
            seen_digests: set[str] = set()
            if not library_id:
                for item in cache["libraries"].values():
                    seen_digests |= _have(item)
            to_add: list[str] = []
            skipped = 0
            for body in prepared:
                eid = entry_id(lib["id"] if lib else "pending", body)
                if eid in seen or (not library_id and text_digest(body) in seen_digests):
                    skipped += 1
                    continue
                seen.add(eid)
                to_add.append(body)
            # 新建库时上面的 id 用 pending 前缀，重算真实 id
            if created_new and to_add:
                tmp_id = new_library_id()
                tmp_seen = set()
                real: list[str] = []
                for body in to_add:
                    eid = entry_id(tmp_id, body)
                    if eid in tmp_seen:
                        skipped += 1
                        continue
                    tmp_seen.add(eid)
                    real.append(body)
                to_add = real
                result_lib_id = tmp_id
            elif lib is not None:
                result_lib_id = lib["id"]
            else:
                result_lib_id = ""

            result = {
                "dry_run": bool(dry_run),
                "library_id": result_lib_id if not (created_new and dry_run) else None,
                "planned_library_id": result_lib_id if created_new else None,
                "source": source,
                "kind": kind,
                "entries": len(prepared),
                "added": len(to_add),
                "duplicates": skipped,
                "content_digest": digest,
            }
            all_duplicate = bool(skipped) and not to_add
            result["duplicate"] = all_duplicate
            # `duplicate_of` 统一形状（跨库覆盖分支同口径）：
            # library_id = 主引用；library_ids = 全部覆盖库；libraries = id+name 明细。
            if all_duplicate and lib is not None:
                lib_id = str(lib.get("id") or "")
                lib_name = str(lib.get("name") or "") or lib_id
                result["duplicate_of"] = {
                    "library_id": lib_id,
                    "library_ids": [lib_id],
                    "libraries": [{"id": lib_id, "name": lib_name}],
                    "name": lib_name,
                }
            else:
                result["duplicate_of"] = None
            if all_duplicate:
                result["message"] = (
                    f"导入内容与现有库「{lib.get('name') or lib.get('id')}」完全一致，已跳过录入。"
                    if lib is not None else
                    "导入内容全部重复，未新建库、未写入任何条目。"
                )
            elif skipped:
                result["message"] = f"已跳过 {skipped} 条与库中完全一致的条目。"
            else:
                result["message"] = ""
            if dry_run:
                return result

            if created_new:
                self._create_imported_library(
                    result_lib_id,
                    name or (Path(source).name if source else f"导入库 {result_lib_id[:8]}"),
                    to_add,
                    digest,
                    slots,
                )
            else:
                if to_add:
                    self._backup_library(lib, "import")
                    self._append_many(lib, to_add)
                    existing["meta"]["count"] = len(existing["entries"]) + len(to_add)
                    existing["meta"]["source_digest"] = digest if not existing_ids else existing["meta"].get("source_digest", "")
                    self._sync_library_count(cache, lib["id"], existing["meta"]["count"])
                if slots is not None:
                    self.save_slots(lib["id"], slots)
            self._record_import(result, slots is not None)
            self._invalidate()
            result["library_id"] = result_lib_id
            return result

    def _create_imported_library(
        self,
        lib_id: str,
        name: str,
        bodies: list[str],
        digest: str,
        slots: Any = None,
    ) -> None:
        parent = self.root / "libraries" / "imported"
        ensure_dir(parent)
        tmp = parent / f".tmp-{new_import_id()}"
        final = parent / lib_id
        try:
            ensure_dir(tmp)
            meta = {
                "id": lib_id,
                "name": (name or f"导入库 {lib_id[:8]}")[:120],
                "kind": "imported",
                "created_at": _now(),
                "source_digest": digest,
            }
            atomic_write_json(tmp / "library.json", {"schema_version": SCHEMA_VERSION, **meta})
            lines = "".join(
                json.dumps({"text": body, "added_at": _now()}, ensure_ascii=False) + "\n"
                for body in bodies
            )
            atomic_write_text(tmp / "entries.jsonl", lines)
            if slots is not None:
                atomic_write_json(tmp / "slots.json", normalize_slots(slots))
            if final.exists():
                raise TerminalCoreError(E_CONFLICT, f"库目录已存在：{lib_id}")
            os.replace(tmp, final)
        except Exception:
            shutil.rmtree(tmp, ignore_errors=True)
            raise

        cache = self._ensure_index()
        cache["raw"]["libraries"].append(
            {
                **{
                    "id": lib_id,
                    "name": (name or f"导入库 {lib_id[:8]}")[:120],
                    "kind": "imported",
                    "created_at": _now(),
                },
                "storage": "jsonl",
                "dir": f"libraries/imported/{lib_id}",
                "source_digest": digest,
                "count": len(bodies),
            }
        )
        self._write_index(cache["raw"])

    def import_payload(
        self,
        *,
        kind: str | None = None,
        raw: str | None = None,
        payload: Any = None,
        filename: str = "",
        source: str = "",
        name: str = "",
        library_id: str | None = None,
        slots: Any = None,
        dry_run: bool = False,
    ) -> dict:
        if payload is not None:
            bodies = flatten_import_payload(payload)
            resolved_kind = kind or "json"
        else:
            if not isinstance(raw, str):
                raise TerminalCoreError(E_BAD_IMPORT, "缺少导入内容")
            resolved_kind = kind or detect_kind(raw, filename)
            bodies = extract_entries(resolved_kind, raw, max_entries=MAX_IMPORT_ENTRIES)
        return self.import_entries(
            bodies,
            kind=resolved_kind,
            source=source or filename,
            name=name,
            library_id=library_id,
            slots=slots,
            dry_run=dry_run,
        )

    def _registry_check(self) -> None:
        """导入登记表：缺失=空表；损坏 → 备份 + DATA_CORRUPT；过新 → SCHEMA_UNSUPPORTED。"""
        data = self._load_json_checked(self.imports_path, None, "imports/registry.json")
        if data is not None and not isinstance(data, dict):
            raise self._corrupt(self.imports_path, "imports/registry.json")

    def _record_import(self, result: dict, with_slots: bool) -> None:
        self._registry_check()
        data = self._load_json_checked(self.imports_path, None, "imports/registry.json")
        if data is None:
            data = {"schema_version": SCHEMA_VERSION, "items": []}
        items = data.get("items")
        if not isinstance(items, list):
            raise self._corrupt(self.imports_path, "imports/registry.json")
        data["items"] = items
        data["items"].append(
            {
                "ts": _now(),
                "kind": result.get("kind"),
                "source": str(result.get("source") or "")[:300],
                "library_id": result.get("library_id"),
                "entries": result.get("entries"),
                "added": result.get("added"),
                "duplicates": result.get("duplicates"),
                "content_digest": result.get("content_digest"),
                "with_slots": bool(with_slots),
            }
        )
        data["items"] = data["items"][-500:]
        data["schema_version"] = SCHEMA_VERSION
        atomic_write_json(self.imports_path, data)

    def migrate_manual(self, source_root: str | Path, *, dry_run: bool = True) -> dict:
        src = validate_fs_path(source_root)
        if not src.is_dir():
            raise TerminalCoreError(E_NOT_FOUND, f"迁移源目录不存在：{src}")
        files = []
        total = 0
        total_bytes = 0
        bodies: list[str] = []
        for fp in sorted(src.iterdir()):
            if not fp.is_file():
                continue
            if not _VOLUME.match(fp.name):
                continue
            if len(files) >= 500:
                raise TerminalCoreError(E_LIMIT, "源卷文件过多（上限 500）")
            if fp.stat().st_size > MAX_IMPORT_BYTES:
                raise TerminalCoreError(E_LIMIT, f"源卷过大：{fp.name}")
            total_bytes += fp.stat().st_size
            if total_bytes > MAX_IMPORT_BYTES:
                raise TerminalCoreError(E_LIMIT, "迁移总大小超过上限")
            try:
                raw = fp.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as exc:
                raise TerminalCoreError(E_DATA_CORRUPT, f"源卷读取失败：{fp.name}") from exc
            blocks = [prepare_body(b) for b in re.split(r"\n[^\S\n]*\n", raw)]
            blocks = [b for b in blocks if b]
            if total + len(blocks) > MAX_IMPORT_ENTRIES:
                raise TerminalCoreError(E_LIMIT, f"迁移条目超过上限 {MAX_IMPORT_ENTRIES}")
            total += len(blocks)
            bodies.extend(blocks)
            files.append({"file": fp.name, "entries": len(blocks)})
        if not files:
            raise TerminalCoreError(E_NOT_FOUND, "源目录里没有 manual-C*.txt")

        def pending_for(cache: dict) -> tuple[dict, dict, list[str]]:
            lib = self._resolve_library(cache, None)
            item = cache["libraries"][lib["id"]]
            seen = set(item["by_id"])
            new_bodies: list[str] = []
            for body in bodies:
                eid = entry_id(lib["id"], body)
                if eid in seen:
                    continue
                seen.add(eid)
                new_bodies.append(body)
            return lib, item, new_bodies

        if dry_run:
            cache = self._ensure_index()
            lib, _item, new_bodies = pending_for(cache)
            return {
                "dry_run": True,
                "source": str(src),
                "target_library": lib["id"],
                "files": files,
                "entries": total,
                "added": len(new_bodies),
                "duplicates": total - len(new_bodies),
            }

        self._registry_check()
        with self._lock:
            self._ensure_layout()
            cache = self._ensure_index()
            lib, item, new_bodies = pending_for(cache)
            result = {
                "dry_run": False,
                "source": str(src),
                "target_library": lib["id"],
                "files": files,
                "entries": total,
                "added": len(new_bodies),
                "duplicates": total - len(new_bodies),
            }
            backup_id = self._backup_library(lib, "migrate")
            before = len(item["entries"])
            self._append_many(lib, new_bodies)
            count = before + len(new_bodies)
            item["meta"]["count"] = count
            self._sync_library_count(cache, lib["id"], count)
            self._record_import(
                {
                    "kind": "migrate",
                    "source": str(src),
                    "library_id": lib["id"],
                    "entries": total,
                    "added": len(new_bodies),
                    "duplicates": total - len(new_bodies),
                },
                False,
            )
            self._invalidate()
            result.update({"backup_id": backup_id, "target_count": count})
            return result
