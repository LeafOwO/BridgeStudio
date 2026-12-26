"""画师与图鉴服务层：锁/任务状态机、查询策略、导入、Anima、联动。"""
from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import sqlite3
import stat
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from agentbridge import config, plugins, sqlite_util
from agentbridge.filelock import FileLock
from agentbridge.output import CliError

from . import anima, db as dbmod, decisions, hf_tags, importers, query, taxonomy
from .errors import TagLibraryError
from .text import normalize_tag_list, safe_basename, trim_shared


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _bool_query(value, default=False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    return default


def _first(qs, key, default=""):
    if not isinstance(qs, dict):
        return default
    raw = qs.get(key)
    if isinstance(raw, list):
        return str(raw[0]) if raw else default
    if raw is None:
        return default
    return str(raw)


class TagLibraryService:
    JOB_LOCK_WAIT = 10.0
    SYNC_LOCK_WAIT = 5.0
    RANKING_CACHE_LOCK_WAIT = 0.2
    JOB_RETENTION_SECONDS = 600
    JOB_RETENTION_COUNT = 20

    def __init__(self, ctx):
        self.ctx = ctx
        self._write_lock = threading.Lock()
        self._job_lock = threading.Lock()
        self.active_job_id: str | None = None
        self.sync_writer = False
        self._jobs: dict[str, dict] = {}

    # ---------------- paths ----------------
    def home(self) -> Path:
        raw = os.environ.get("TAG_LIBRARY_HOME")
        if raw and raw.strip():
            return Path(raw).expanduser()
        return Path(self.ctx.state_dir("tag_library"))

    @property
    def db_path(self) -> Path:
        return self.home() / "tags.sqlite"

    @property
    def lock_path(self) -> Path:
        return self.home() / "import.lock"

    @property
    def backups_dir(self) -> Path:
        return self.home() / "backups"

    @property
    def imports_dir(self) -> Path:
        return self.home() / "imports"

    def _prepare(self) -> None:
        db_path = self.db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(dbmod.connect(db_path)) as conn:
            dbmod.ensure_schema(conn, db_path)
            dbmod.migrate_and_seed(conn, db_path)

    @contextlib.contextmanager
    def _read_conn(self):
        self._prepare()
        conn = dbmod.connect(self.db_path)
        try:
            yield conn
        finally:
            conn.close()

    # ---------------- locks ----------------
    @contextlib.contextmanager
    def write_guard(self, wait: float):
        acquired = self._write_lock.acquire(timeout=max(0.0, float(wait)))
        if not acquired:
            raise TagLibraryError("busy", "另一个写入任务正在进行，请稍后再试", 409)
        lock = None
        try:
            lock = FileLock(self.lock_path, timeout=float(wait))
            try:
                lock.acquire()
            except Exception as exc:
                raise TagLibraryError("busy", "另一个写入任务正在进行，请稍后再试", 409) from exc
            yield
        finally:
            if lock is not None:
                try:
                    lock.release()
                except RuntimeError:
                    pass
            self._write_lock.release()

    def _reserve_sync(self) -> None:
        with self._job_lock:
            if self.active_job_id is not None or self.sync_writer:
                raise TagLibraryError("busy", "已有写入任务正在进行，请稍后再试", 409)
            self.sync_writer = True

    def _release_sync(self) -> None:
        with self._job_lock:
            self.sync_writer = False

    # ---------------- jobs ----------------
    def _job_view(self, job: dict) -> dict:
        out = {
            "id": job["id"], "kind": job["kind"], "status": job["status"],
            "phase": job["phase"], "processed": job["processed"], "total": job["total"],
        }
        if job.get("result") is not None:
            out["result"] = job["result"]
        if job.get("error") is not None:
            out["error"] = job["error"]
        return out

    def _prune_jobs_locked(self) -> None:
        now = time.time()
        for job_id in list(self._jobs):
            job = self._jobs[job_id]
            if job["status"] in ("done", "error", "cancelled") and now - job["created_at"] > self.JOB_RETENTION_SECONDS:
                self._jobs.pop(job_id, None)
        if len(self._jobs) > self.JOB_RETENTION_COUNT:
            finished = sorted(
                (job for job in self._jobs.values() if job["status"] in ("done", "error", "cancelled")),
                key=lambda item: item["created_at"],
            )
            overflow = len(self._jobs) - self.JOB_RETENTION_COUNT
            for job in finished[:max(0, overflow)]:
                self._jobs.pop(job["id"], None)

    def _update_job(self, job: dict, **fields) -> None:
        with self._job_lock:
            job.update(fields)

    def _job_progress(self, job: dict, phase: str, processed: int, total: int) -> None:
        with self._job_lock:
            job["phase"] = phase
            job["processed"] = int(processed)
            job["total"] = int(total)

    def start_job(self, kind: str, runner, total: int = 0) -> dict:
        with self._job_lock:
            if self.active_job_id is not None or self.sync_writer:
                raise TagLibraryError("busy", "已有写入任务正在进行，请稍后再试", 409)
            self._prune_jobs_locked()
            job_id = secrets.token_hex(12)
            job = {
                "id": job_id, "kind": kind, "status": "queued", "phase": "queued",
                "processed": 0, "total": int(total), "result": None, "error": None,
                "cancel": threading.Event(), "created_at": time.time(),
            }
            self._jobs[job_id] = job
            self.active_job_id = job_id

        def target():
            try:
                with self.write_guard(self.JOB_LOCK_WAIT):
                    self._update_job(job, status="running", phase="starting")
                    if job["cancel"].is_set():
                        raise importers.CancelledError()
                    result = runner(job)
                    self._update_job(job, status="done", phase="done", result=result)
            except importers.CancelledError:
                self._update_job(job, status="cancelled", phase="cancelled")
            except TagLibraryError as exc:
                self._update_job(job, status="error", phase="error",
                                 error={"code": exc.code, "message": exc.message})
            except Exception:
                self._update_job(job, status="error", phase="error",
                                 error={"code": "internal_error", "message": "后台任务失败，请查看服务日志"})
            finally:
                with self._job_lock:
                    if self.active_job_id == job["id"]:
                        self.active_job_id = None

        try:
            threading.Thread(target=target, daemon=True, name="tag-library-" + kind).start()
        except RuntimeError as exc:
            with self._job_lock:
                if self.active_job_id == job["id"]:
                    self.active_job_id = None
            raise TagLibraryError("busy", "暂时无法启动后台任务", 409) from exc
        return {"job_id": job_id, "status": "queued"}

    def get_job(self, job_id: str) -> dict:
        if not isinstance(job_id, str) or not job_id or len(job_id) > 128:
            raise TagLibraryError("bad_param", "缺少有效的任务编号")
        with self._job_lock:
            self._prune_jobs_locked()
            job = self._jobs.get(job_id)
            if not job:
                raise TagLibraryError("not_found", "任务不存在或已过期")
            return self._job_view(job)

    def cancel_job(self, job_id: str) -> dict:
        if not isinstance(job_id, str) or not job_id or len(job_id) > 128:
            raise TagLibraryError("bad_param", "缺少有效的任务编号")
        with self._job_lock:
            self._prune_jobs_locked()
            job = self._jobs.get(job_id)
            if not job:
                raise TagLibraryError("not_found", "任务不存在或已过期")
            job["cancel"].set()
            return self._job_view(job)

    # ---------------- ranking cache ----------------
    def _best_effort_save_ranking(self, ranking_type: str, tags: list, success: bool, can_write: bool) -> bool:
        if not can_write:
            return False
        with self._job_lock:
            if self.active_job_id is not None or self.sync_writer:
                return False
            self.sync_writer = True
        guard = None
        try:
            guard = self.write_guard(self.RANKING_CACHE_LOCK_WAIT)
            guard.__enter__()
            try:
                with contextlib.closing(dbmod.connect(self.db_path)) as conn:
                    with sqlite_util.immediate_tx(conn):
                        query.save_ranking_cache_locked(conn, ranking_type, tags, success)
            finally:
                guard.__exit__(None, None, None)
            return True
        except Exception:
            return False
        finally:
            self._release_sync()

    def ranking_refresh(self, primary: str, sub_name: str = "", taxonomy_category: str = "",
                        is_predefined=None) -> dict:
        primary_item_info = taxonomy.find_item(primary)
        if not primary_item_info:
            raise TagLibraryError("bad_param", "未知的一级分类")
        self._prepare()
        self._reserve_sync()
        guard = None
        entered = False
        try:
            guard = self.write_guard(self.SYNC_LOCK_WAIT)
            guard.__enter__()
            entered = True
            try:
                with contextlib.closing(dbmod.connect(self.db_path)) as conn:
                    subs = self._build_subs(primary_item_info, conn)
                    sub = self._resolve_sub(primary_item_info, subs["subs"], sub_name,
                                            taxonomy_category, is_predefined)
                    ranking_type = query.get_ranking_type(sub)
                    if not ranking_type:
                        raise TagLibraryError("bad_param", "该子分类不是游戏/番剧总榜")
                    aliases = query.load_search_aliases(conn)
                    terms = query.build_copyright_search_terms(sub.get("copyrights") or [], aliases)
                    cached = query.load_ranking_cache(conn, ranking_type)
                    current = cached["tags"] if cached and isinstance(cached.get("tags"), list) else []
                    if not terms:
                        raise TagLibraryError("bad_param", "总榜缺少版权名单")
                    all_chars = query.get_character_tags_by_copyrights(conn, terms, 200, 0)
                    filtered = query.filter_tags_by_copyright_disambiguation(all_chars, terms)
                    deduped = []
                    seen_ids = set()
                    for tag in filtered:
                        tag_id = tag.get("id")
                        if tag_id in seen_ids:
                            continue
                        seen_ids.add(tag_id)
                        deduped.append(tag)
                    deduped.sort(key=lambda item: -(item.get("post_count") or 0))
                    new_tags = [item for item in deduped if (item.get("post_count") or 0) >= 2000]
                    if len(new_tags) != len(current) or len(new_tags) == 0 or not current or (
                            new_tags[0].get("id") != current[0].get("id")
                            or new_tags[-1].get("id") != current[-1].get("id")):
                        ids_changed = True
                    else:
                        ids_changed = False
                    save_tags = new_tags if ids_changed else current
                    with sqlite_util.immediate_tx(conn):
                        query.save_ranking_cache_locked(conn, ranking_type, save_tags, True)
                    return {
                        "rankingType": ranking_type,
                        "items": save_tags,
                        "scope": {"kind": "top", "returned": len(save_tags), "limit": None},
                        "refreshed": bool(ids_changed),
                    }
            finally:
                if entered:
                    guard.__exit__(None, None, None)
        except TagLibraryError:
            raise
        except Exception as exc:
            raise TagLibraryError("write_failed", "排名缓存写入失败", 500) from exc
        finally:
            if not entered and guard is not None:
                try:
                    guard.__exit__(None, None, None)
                except Exception:
                    pass
            self._release_sync()

    # ---------------- status / structure ----------------
    def _extractor_available(self) -> bool:
        try:
            return bool(plugins.capability_providers("prompt.save"))
        except Exception:
            return False

    def status(self) -> dict:
        self._prepare()
        with contextlib.closing(dbmod.connect(self.db_path)) as conn:
            total_tags = int(conn.execute("SELECT COUNT(*) FROM tags").fetchone()[0] or 0)
            total_translations = int(conn.execute("SELECT COUNT(*) FROM tag_translations").fetchone()[0] or 0)
            total_decisions = int(conn.execute("SELECT COUNT(*) FROM tag_classification_decisions").fetchone()[0] or 0)
            by_category = {}
            for row in conn.execute("SELECT category, COUNT(*) FROM tags GROUP BY category").fetchall():
                by_category[str(row[0])] = int(row[1] or 0)
            hf_ready = dbmod.read_metadata(conn, hf_tags.META) == hf_tags.REVISION
            seed_raw = dbmod.read_metadata(conn, dbmod.SEED_VERSION_KEY)
            try:
                seed_version = int(seed_raw) if seed_raw is not None else None
            except (TypeError, ValueError):
                seed_version = None
            indexed_raw = dbmod.read_metadata(conn, "last_indexed_at")
            try:
                last_indexed_at = int(indexed_raw) if indexed_raw is not None else None
            except (TypeError, ValueError):
                last_indexed_at = None
            anima_imported = conn.execute("SELECT 1 FROM tag_library_anima_pack WHERE id = 1").fetchone() is not None
        try:
            db_bytes = self.db_path.stat().st_size
        except OSError:
            db_bytes = 0
        role = self.ctx.current_role()
        return {
            "ready": True,
            "total_tags": total_tags,
            "total_translations": total_translations,
            "total_artists": int(by_category.get("1", 0)),
            "total_characters": int(by_category.get("4", 0)),
            "total_decisions": total_decisions,
            "by_category": by_category,
            "seed_version": seed_version,
            "last_indexed_at": last_indexed_at,
            "db_bytes": db_bytes,
            "extractor_available": self._extractor_available(),
            "can_write": self.ctx.can_write(),
            "local_admin": role == "admin" and self.ctx.is_loopback(),
            "anima_imported": anima_imported,
            "hf_ready": hf_ready,
            "hf_job": self._current_hf_job() if role == "admin" and self.ctx.is_loopback() else None,
        }

    def _current_hf_job(self):
        with self._job_lock:
            job = self._jobs.get(self.active_job_id)
            return job["id"] if job and job["kind"] == "hf_tags" else None

    def structure(self) -> dict:
        with self._read_conn() as conn:
            groups = query.build_structure_groups(conn)
            stored_cards = query.list_stored_cards(conn)
            overview = query.list_overview_categories(conn)
        items = []
        for group in groups:
            for item in group.get("items", []):
                copy = dict(item)
                copy["groupName"] = group.get("group")
                items.append(copy)
        return {
            "groups": groups,
            "items": items,
            "storedCards": stored_cards,
            "overviewCategories": overview,
            "fallbackCards": taxonomy.FALLBACK_CARDS,
            "categoryDisplay": taxonomy.CATEGORY_DISPLAY,
            "categoryKeyMap": {str(k): v for k, v in taxonomy.CATEGORY_KEY_MAP.items()},
        }

    # ---------------- subcategories / tags ----------------
    def _build_subs(self, primary_info: dict, conn: sqlite3.Connection) -> dict:
        item = primary_info["item"]
        primary_id = item.get("id")
        label = item.get("label")
        sub_groups = item.get("subGroups")
        stored = query.list_stored_cards(conn)
        category_items = query.load_category_items(conn)
        if isinstance(sub_groups, list) and len(sub_groups) > 0:
            overview_set = set(query.list_overview_categories(conn))
            subs = []
            if primary_id in overview_set:
                subs.append({
                    "name": f"{label}总览", "query": "", "isPredefined": True,
                    "taxonomyCategory": primary_id,
                })
            preset_ids = set()
            for sub in sub_groups:
                sub_label = sub.get("label")
                if not sub_label:
                    continue
                tc = f"{primary_id}/{sub_label}"
                preset_ids.add(tc)
                mapped = {
                    "name": sub_label, "query": sub.get("query") or "",
                    "isPredefined": True, "taxonomyCategory": tc,
                }
                if sub.get("matchMode"):
                    mapped["matchMode"] = sub["matchMode"]
                bucket = category_items.get((primary_id, sub_label))
                if bucket:
                    if bucket["kind"] == "artists":
                        mapped["artists"] = list(bucket["names"])
                    else:
                        mapped["copyrights"] = list(bucket["names"])
                if isinstance(sub.get("artists"), list) and sub["artists"] and "artists" not in mapped:
                    mapped["artists"] = list(sub["artists"])
                if isinstance(sub.get("copyrights"), list) and sub["copyrights"] and "copyrights" not in mapped:
                    mapped["copyrights"] = list(sub["copyrights"])
                subs.append(mapped)
            extra_ids = set()
            for card in stored:
                category = card.get("category")
                card_group = card.get("cardGroup")
                if category != primary_id or taxonomy.is_long_tail_card_group(category, card_group):
                    continue
                tc = f"{category}/{card_group}"
                if tc in preset_ids or tc in extra_ids:
                    continue
                extra_ids.add(tc)
                subs.append({
                    "name": card_group, "query": "", "isPredefined": True, "taxonomyCategory": tc,
                })
            long_tail = taxonomy.find_general_long_tail(primary_id)
            if long_tail and any(
                card.get("category") == primary_id and taxonomy.is_long_tail_card_group(primary_id, card.get("cardGroup"))
                for card in stored
            ):
                subs.append({
                    "name": long_tail["cardGroup"], "query": "", "isPredefined": True,
                    "taxonomyCategory": f"{primary_id}/{long_tail['cardGroup']}",
                })
            return {"subs": subs, "scope": {"kind": "complete", "returned": len(subs), "limit": None}}
        dynamic = query.search_tags(
            conn, query=item.get("search") or "", category=item.get("category"), limit=80,
        )["items"]
        subs = [{
            "name": label, "query": "", "isPredefined": True,
            "taxonomyCategory": f"{primary_id}/{label}",
        }]
        for tag in dynamic:
            subs.append({
                "name": tag["name"], "query": tag["name"], "isPredefined": False,
                "id": tag["id"], "post_count": tag["post_count"],
            })
        return {"subs": subs, "scope": {"kind": "top", "returned": len(dynamic), "limit": 80}}

    def subcategories(self, primary: str) -> dict:
        if not isinstance(primary, str) or not primary.strip():
            raise TagLibraryError("bad_param", "缺少一级分类")
        info = taxonomy.find_item(primary.strip())
        if not info:
            raise TagLibraryError("bad_param", "未知的一级分类")
        with self._read_conn() as conn:
            built = self._build_subs(info, conn)
        return {"primary": info["item"]["id"], "subs": built["subs"], "scope": built["scope"]}

    def _resolve_sub(self, primary_info: dict, subs: list, sub_name: str, taxonomy_category: str,
                     is_predefined=None) -> dict:
        tc = trim_shared(taxonomy_category) if isinstance(taxonomy_category, str) else ""
        name = trim_shared(sub_name) if isinstance(sub_name, str) else ""
        found = None
        if tc:
            found = next((sub for sub in subs if sub.get("taxonomyCategory") == tc), None)
        elif name:
            found = next((sub for sub in subs if sub.get("name") == name), None)
            if found is None:
                found = next((sub for sub in subs if sub.get("query") == name and sub.get("query")), None)
        if found is None and not tc and not name:
            found = subs[0] if subs else None
        if found is None:
            raise TagLibraryError("bad_param", "未知的子分类")
        if is_predefined not in (None, ""):
            expected = _bool_query(is_predefined, True)
            if bool(found.get("isPredefined")) != expected:
                raise TagLibraryError("bad_param", "子分类类型不匹配")
        return found

    def _load_final_tags(self, conn: sqlite3.Connection, primary_item: dict, sub: dict,
                         allow_cache_write: bool) -> dict:
        ranking_type = query.get_ranking_type(sub)
        should_refresh = False
        scope_kind = "complete"
        scope_limit = None
        results = []
        loaded = False
        can_write = allow_cache_write and self.ctx.can_write()
        try:
            if ranking_type:
                cached = query.load_ranking_cache(conn, ranking_type)
                if cached and cached.get("tags"):
                    results = cached["tags"]
                    loaded = True
                    should_refresh = bool(cached.get("shouldUpdate"))
                if loaded:
                    scope_kind = "top"
                    scope_limit = None
            if not loaded:
                card_beats_copyrights = (
                    not ranking_type
                    and isinstance(sub.get("taxonomyCategory"), str)
                    and "/" in sub.get("taxonomyCategory")
                )
                if sub.get("artists"):
                    scope_kind = "complete"
                    scope_limit = None
                    results = query.get_tags_by_names(conn, sub["artists"], 1)
                    results.sort(key=lambda item: -(item.get("post_count") or 0))
                elif not card_beats_copyrights and sub.get("copyrights"):
                    scope_kind = "top"
                    scope_limit = query.TAG_LIBRARY_TOP_RESULT_LIMIT
                    aliases = query.load_search_aliases(conn)
                    terms = query.build_copyright_search_terms(sub["copyrights"], aliases)
                    results = query.get_character_tags_by_copyrights(conn, terms, 100, 2000)
                    if ranking_type:
                        self._best_effort_save_ranking(ranking_type, results, True, can_write)
                else:
                    query_str = (sub.get("query") if sub.get("isPredefined") else sub.get("name")) or ""
                    if sub.get("isPredefined"):
                        match_mode = sub.get("matchMode") or "token"
                    else:
                        match_mode = "prefix"
                    drill = primary_item.get("drillDownCategory")
                    final_category = drill if (not sub.get("isPredefined") and drill is not None) else primary_item.get("category")
                    tax = sub.get("taxonomyCategory")
                    if tax:
                        scope_kind = "complete"
                        scope_limit = None
                    else:
                        scope_kind = "top"
                        scope_limit = query.TAG_LIBRARY_TOP_RESULT_LIMIT
                    res = query.search_tags(
                        conn, query=query_str, category=final_category, limit=100,
                        match_mode=match_mode, taxonomy_category=tax,
                    )
                    results = res.get("items") or []
        except Exception:
            if ranking_type:
                cached = query.load_ranking_cache(conn, ranking_type)
                if cached and cached.get("tags"):
                    self._best_effort_save_ranking(ranking_type, cached["tags"], False, can_write)
                    return {
                        "items": cached["tags"],
                        "scope": {"kind": "top", "returned": len(cached["tags"]), "limit": None},
                        "rankingType": ranking_type,
                        "shouldRefreshRanking": False,
                    }
            raise
        return {
            "items": results,
            "scope": {"kind": scope_kind, "returned": len(results), "limit": scope_limit},
            "rankingType": ranking_type,
            "shouldRefreshRanking": bool(should_refresh),
        }

    def tags(self, primary: str, sub: str = "", taxonomy_category: str = "", is_predefined=None) -> dict:
        if not isinstance(primary, str) or not primary.strip():
            raise TagLibraryError("bad_param", "缺少一级分类")
        info = taxonomy.find_item(primary.strip())
        if not info:
            raise TagLibraryError("bad_param", "未知的一级分类")
        with self._read_conn() as conn:
            subs = self._build_subs(info, conn)
            sub_obj = self._resolve_sub(info, subs["subs"], sub, taxonomy_category, is_predefined)
            loaded = self._load_final_tags(conn, info["item"], sub_obj, allow_cache_write=True)
        items = loaded["items"]
        scope = loaded["scope"]
        if info["item"].get("id") == "hair":
            filtered = [row for row in items if not query.is_hair_filtered(row.get("name"), "hair")]
            items = filtered
            scope = {"kind": scope["kind"], "returned": len(items), "limit": scope["limit"]}
        return {
            "primary": info["item"]["id"],
            "active_sub": sub_obj,
            "items": items,
            "scope": scope,
            "rankingType": loaded["rankingType"],
            "shouldRefreshRanking": loaded["shouldRefreshRanking"],
        }

    # ---------------- review / decision ----------------
    def review_states(self, names: list) -> dict:
        if not isinstance(names, list) or not names or len(names) > 1000:
            raise TagLibraryError("bad_param", "标签名数量需在 1..1000 之间")
        clean = []
        for name in names:
            if not isinstance(name, str) or not name or len(name) > 1000:
                raise TagLibraryError("bad_param", "标签名不合法")
            clean.append(name)
        with self._read_conn() as conn:
            items = decisions.review_states(conn, clean)
        return {"items": items}

    def decision(self, decision_id: str) -> dict:
        if not isinstance(decision_id, str) or not decision_id or len(decision_id) > 512:
            raise TagLibraryError("bad_param", "缺少有效的裁决编号")
        with self._read_conn() as conn:
            return decisions.get_decision(conn, decision_id)

    # ---------------- anima ----------------
    def get_anima(self) -> dict:
        with self._read_conn() as conn:
            row = conn.execute("SELECT meta_json, data_json FROM tag_library_anima_pack WHERE id = 1").fetchone()
            if not row:
                return anima.empty_view()
            view = anima.load_stored_view(row[0], row[1])
            anima.check_response_limit(view)
            return view

    def import_anima_text(self, text: str, filename: str | None = None, *, dry_run: bool = True, wait: float | None = None) -> dict:
        if not isinstance(text, str):
            raise TagLibraryError("bad_param", "Anima 词库内容必须是文本")
        return self.import_anima_raw(text.encode("utf-8"), filename, dry_run=dry_run, wait=wait)

    def import_anima_raw(self, raw: bytes, filename: str | None = None, *, dry_run: bool = True, wait: float | None = None) -> dict:
        if not isinstance(raw, (bytes, bytearray)):
            raise TagLibraryError("bad_param", "Anima 词库内容必须是字节或文本")
        imported_at = int(time.time() * 1000)
        parsed = anima.parse_raw_bytes(bytes(raw), filename, imported_at=imported_at)
        response = {
            "dry_run": bool(dry_run),
            "target": "anima_pools",
            "format": "anima-pools",
            "schema": parsed["schema"],
            "counters": parsed["counters"],
            "errors": parsed["errors"],
            "warnings": parsed["warnings"],
            "applied": False,
        }
        if dry_run:
            return response
        self._prepare()
        self._reserve_sync()
        guard = None
        entered = False
        try:
            guard = self.write_guard(self.SYNC_LOCK_WAIT if wait is None else wait)
            guard.__enter__()
            entered = True
            meta = parsed["meta"]
            data = parsed["data"]
            meta_json = json.dumps(meta, ensure_ascii=False, sort_keys=False, allow_nan=False)
            data_json = json.dumps(data, ensure_ascii=False, sort_keys=False, allow_nan=False)
            source_file = meta.get("source_file") or None
            with contextlib.closing(dbmod.connect(self.db_path)) as conn:
                with sqlite_util.immediate_tx(conn):
                    conn.execute(
                        "INSERT INTO tag_library_anima_pack(id, schema, source_file, source_sha256, meta_json, data_json, imported_at) "
                        "VALUES (1, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                        "schema = excluded.schema, source_file = excluded.source_file, "
                        "source_sha256 = excluded.source_sha256, meta_json = excluded.meta_json, "
                        "data_json = excluded.data_json, imported_at = excluded.imported_at",
                        (parsed["schema"], source_file, meta.get("source_sha256"), meta_json, data_json, imported_at),
                    )
            response["applied"] = True
            response["imported_at"] = imported_at
            return response
        finally:
            if guard is not None and entered:
                try:
                    guard.__exit__(None, None, None)
                except Exception:
                    pass
            self._release_sync()

    # ---------------- extractor linkage ----------------
    def extractor_libraries(self) -> dict:
        try:
            result = plugins.call_capability("prompt.libraries", {}, plugin="extractor")
        except CliError as exc:
            raise TagLibraryError("extractor_unavailable", "抽取器不可用：" + (exc.message or ""), 503) from exc
        except Exception as exc:
            raise TagLibraryError("extractor_unavailable", "抽取器不可用", 503) from exc
        data = result.get("result") if isinstance(result, dict) else None
        libraries = data.get("libraries") if isinstance(data, dict) else None
        if not isinstance(libraries, list):
            raise TagLibraryError("extractor_failed", "抽取器返回数据不合法", 502)
        return {"libraries": libraries}

    def send_to_extractor(self, tags, library_id=None) -> dict:
        normalized = normalize_tag_list(tags)
        if not normalized.get("ok"):
            error = normalized.get("error")
            messages = {
                "empty": "没有可发送的标签",
                "too_many": "标签过多（最多 200 个）",
                "too_long_item": "单个标签过长（最多 256 字符）",
                "too_long_total": "标签总长度超过 200000 字符",
            }
            raise TagLibraryError("bad_param", messages.get(error, "标签列表不合法"))
        clean_tags = normalized["tags"]
        joined = ", ".join(clean_tags)
        payload = {"text": joined}
        if isinstance(library_id, str) and library_id.strip():
            payload["library_id"] = library_id.strip()
        try:
            result = plugins.call_capability("prompt.save", payload, plugin="extractor")
        except CliError as exc:
            if exc.code in ("capability_not_found", "capability_ambiguous"):
                raise TagLibraryError("extractor_unavailable", "抽取器不可用", 503) from exc
            raise TagLibraryError("extractor_failed", "抽取器保存失败：" + (exc.message or ""), 502) from exc
        except Exception as exc:
            raise TagLibraryError("extractor_failed", "抽取器保存失败", 502) from exc
        data = result.get("result") if isinstance(result, dict) else None
        if not isinstance(data, dict) or "id" not in data or "library_id" not in data:
            raise TagLibraryError("extractor_failed", "抽取器返回数据不合法", 502)
        out = {
            "id": data.get("id"),
            "library_id": data.get("library_id"),
            "added": bool(data.get("added")),
            "duplicate": bool(data.get("duplicate")),
            "count": data.get("count"),
            "tag_count": len(clean_tags),
            "text_length": len(joined),
        }
        if "seq" in data and data.get("seq") is not None:
            out["seq"] = data.get("seq")
        return out

    # ---------------- import helpers ----------------
    def _normalize_import_params(self, body: dict, *, is_db: bool = False):
        if not isinstance(body, dict):
            raise TagLibraryError("bad_param", "请求体必须是对象")
        fmt = body.get("format", "auto")
        if fmt is None:
            fmt = "auto"
        if not isinstance(fmt, str):
            raise TagLibraryError("bad_param", "format 不合法")
        fmt = fmt.strip() or "auto"
        allowed = {"auto", "json", "csv", "tsv", "txt", "anima-pools",
                   "qianhui-tags-sqlite", "danbooru-dictionary"}
        if fmt not in allowed:
            raise TagLibraryError("bad_param", "不支持的导入格式")
        mode = body.get("mode", "merge")
        if mode not in ("merge", "replace"):
            raise TagLibraryError("bad_param", "mode 只能是 merge 或 replace")
        dry_run = body.get("dry_run", True)
        if not isinstance(dry_run, bool):
            raise TagLibraryError("bad_param", "dry_run 必须是布尔值")
        confirm_replace = body.get("confirm_replace", False)
        if not isinstance(confirm_replace, bool):
            raise TagLibraryError("bad_param", "confirm_replace 必须是布尔值")
        if not is_db and fmt in ("qianhui-tags-sqlite", "danbooru-dictionary"):
            raise TagLibraryError("bad_param", "该格式只能从 SQLite 文件路径导入")
        return fmt, mode, dry_run, confirm_replace

    def _tag_text_response(self, dataset: dict, mode: str, dry_run: bool, confirm_replace: bool) -> dict:
        if mode == "replace" and not confirm_replace:
            raise TagLibraryError("confirmation_required", "替换标签数据集需要 confirm_replace=true")
        self._prepare()
        with contextlib.closing(dbmod.connect(self.db_path)) as conn:
            importers.assign_synthetic_ids(dataset, importers.next_synthetic_id(conn))
            stats = importers.compute_stats(conn, dataset, mode)
        if dry_run:
            return {
                "dry_run": True,
                "target": "tags",
                "format": dataset["format"],
                "mode": mode,
                "errors": dataset["errors"],
                "warnings": [],
                "stats": stats,
                "applied": False,
            }
        return self._start_tag_import_job(dataset, mode, stats)

    def _start_tag_import_job(self, dataset: dict, mode: str, stats: dict) -> dict:
        total = len(dataset["tags"]) + len(dataset["translations"]) + len(dataset["decisions"])

        def runner(job):
            def progress(phase, processed, total_count):
                self._job_progress(job, phase, processed, total_count)

            def cancel():
                return job["cancel"].is_set()

            if mode == "replace":
                self._job_progress(job, "backup", 0, 1)
                if cancel():
                    raise importers.CancelledError()
                self._backup_db()
            with contextlib.closing(dbmod.connect(self.db_path)) as conn:
                with sqlite_util.immediate_tx(conn):
                    if mode == "replace":
                        result_stats = importers.apply_replace(conn, dataset, progress=progress, cancel=cancel)
                    else:
                        result_stats = importers.apply_merge(conn, dataset, progress=progress, cancel=cancel)
            return {
                "target": "tags", "format": dataset["format"], "mode": mode,
                "errors": dataset["errors"], "stats": result_stats, "applied": True,
            }

        return self.start_job("import", runner, total=total)

    def _backup_db(self) -> Path:
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        dest = self.backups_dir / f"tags-{_utc_stamp()}-{secrets.token_hex(4)}.sqlite"
        src = None
        dst = None
        try:
            src = dbmod.connect(self.db_path)
            dst = sqlite3.connect(str(dest))
            src.backup(dst)
            dst.commit()
        except Exception as exc:
            if dst is not None:
                dst.close()
            if src is not None:
                src.close()
            try:
                if dest.exists():
                    dest.unlink()
            except OSError:
                pass
            raise TagLibraryError("write_failed", "备份数据库失败，已中止替换", 500) from exc
        finally:
            if dst is not None:
                try:
                    dst.close()
                except Exception:
                    pass
            if src is not None:
                try:
                    src.close()
                except Exception:
                    pass
        return dest

    def _detect_anima_obj(self, text: str):
        stripped = text.lstrip("\ufeff").strip()
        if not stripped.startswith("{"):
            return None
        try:
            obj = json.loads(stripped)
        except Exception:
            return None
        return obj if anima.looks_like_anima(obj) else None

    def _validate_common_format_dry(self, body: dict):
        if not isinstance(body, dict):
            raise TagLibraryError("bad_param", "请求体必须是对象")
        fmt = body.get("format", "auto")
        if fmt is None:
            fmt = "auto"
        if not isinstance(fmt, str):
            raise TagLibraryError("bad_param", "format 不合法")
        fmt = fmt.strip() or "auto"
        allowed = {"auto", "json", "csv", "tsv", "txt", "anima-pools",
                   "qianhui-tags-sqlite", "danbooru-dictionary"}
        if fmt not in allowed:
            raise TagLibraryError("bad_param", "不支持的导入格式")
        dry_run = body.get("dry_run", True)
        if not isinstance(dry_run, bool):
            raise TagLibraryError("bad_param", "dry_run 必须是布尔值")
        return fmt, dry_run

    def import_text(self, body: dict) -> dict:
        if not isinstance(body, dict):
            raise TagLibraryError("bad_param", "请求体必须是对象")
        fmt_peek, dry_run = self._validate_common_format_dry(body)
        filename = safe_basename(body.get("filename")) if isinstance(body.get("filename"), str) else None
        text = None
        if "text" in body:
            if not isinstance(body["text"], str):
                raise TagLibraryError("bad_param", "text 必须是字符串")
            text = body["text"]
        elif "data" in body or "payload" in body:
            obj = body.get("data") if "data" in body else body.get("payload")
            if isinstance(obj, str):
                text = obj
            else:
                try:
                    text = json.dumps(obj, ensure_ascii=False, allow_nan=False)
                except Exception as exc:
                    raise TagLibraryError("bad_param", "payload 无法序列化") from exc
        else:
            raise TagLibraryError("bad_param", "缺少导入文本或 payload")
        raw_bytes = text.encode("utf-8")
        if len(raw_bytes) > 8 * 1024 * 1024:
            raise TagLibraryError("limit_exceeded", "导入文本超过 8MB", 413)
        if fmt_peek == "anima-pools":
            return self.import_anima_text(text, filename, dry_run=dry_run)
        if fmt_peek == "auto":
            anima_obj = self._detect_anima_obj(text)
            if anima_obj is not None:
                return self.import_anima_text(text, filename, dry_run=dry_run)
        fmt, mode, dry_run, confirm_replace = self._normalize_import_params(body)
        dataset = importers.parse_text_dataset(text, fmt if fmt != "auto" else "auto")
        return self._tag_text_response(dataset, mode, dry_run, confirm_replace)

    def _allowed_import_roots(self) -> list[Path]:
        roots = [self.imports_dir.resolve()]
        cfg = {}
        try:
            cfg = self.ctx.config()
        except Exception:
            cfg = {}
        raw_roots = cfg.get("tag_library_import_roots") if isinstance(cfg, dict) else None
        if isinstance(raw_roots, list):
            for raw in raw_roots:
                if isinstance(raw, str) and raw.strip():
                    try:
                        roots.append(Path(os.path.expanduser(raw.strip())).resolve())
                    except OSError:
                        continue
        return roots

    @staticmethod
    def _path_within(path: Path, root: Path) -> bool:
        try:
            target = os.path.normcase(os.path.realpath(str(path)))
            base = os.path.normcase(os.path.realpath(str(root)))
            return os.path.commonpath([target, base]) == base
        except (OSError, ValueError):
            return False

    def _validate_import_path(self, raw) -> Path:
        if not isinstance(raw, str) or not raw.strip() or "\x00" in raw or len(raw) > 500:
            raise TagLibraryError("bad_param", "文件路径不合法")
        candidate = Path(raw.strip())
        if not candidate.is_absolute():
            raise TagLibraryError("path_denied", "只允许绝对路径")
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise TagLibraryError("bad_file", "文件不存在或不可读") from exc
        try:
            info = os.lstat(resolved)
        except OSError as exc:
            raise TagLibraryError("bad_file", "文件不存在或不可读") from exc
        if not stat.S_ISREG(info.st_mode):
            raise TagLibraryError("bad_file", "目标不是常规文件")
        if getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400) or stat.S_ISLNK(info.st_mode):
            raise TagLibraryError("bad_file", "目标不能是链接/重解析点")
        for forbidden in (self.db_path, self.lock_path):
            try:
                if os.path.normcase(str(resolved)) == os.path.normcase(str(forbidden.resolve())):
                    raise TagLibraryError("bad_file", "不能导入数据库自身或锁文件")
            except OSError:
                continue
        if not any(self._path_within(resolved, root) for root in self._allowed_import_roots()):
            raise TagLibraryError("path_denied", "路径不在允许的导入目录内")
        return resolved

    def _read_import_file(self, resolved: Path, fmt: str):
        """返回 ('anima', payload) 或 ('tags', dataset, mode...) 的原始材料。"""
        suffix = resolved.suffix.lower()
        size = resolved.stat().st_size
        if suffix in (".db", ".sqlite", ".sqlite3"):
            if fmt in ("json", "csv", "tsv", "txt", "anima-pools"):
                raise TagLibraryError("bad_param", "SQLite 文件不能按文本格式导入")
            if size > 2 * 1024 * 1024 * 1024:
                raise TagLibraryError("limit_exceeded", "SQLite 文件超过 2GB", 413)
            hint = fmt if fmt in ("qianhui-tags-sqlite", "danbooru-dictionary") else None
            dataset = importers.read_tag_database(resolved, format_hint=hint)
            return ("tags", dataset)
        if fmt in ("qianhui-tags-sqlite", "danbooru-dictionary"):
            raise TagLibraryError("bad_param", "该格式需要 SQLite 文件")
        if size > 8 * 1024 * 1024:
            raise TagLibraryError("limit_exceeded", "文本文件超过 8MB", 413)
        try:
            raw = resolved.read_bytes()
        except OSError as exc:
            raise TagLibraryError("bad_file", "读取文件失败") from exc
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise TagLibraryError("bad_param", "文本文件不是合法 UTF-8") from exc
        if fmt == "anima-pools":
            if len(raw) > anima.ANIMA_MAX_INPUT_BYTES:
                raise TagLibraryError("limit_exceeded", "Anima 词库输入超过 4MB", 413)
            return ("anima", raw)
        if fmt == "auto":
            anima_obj = self._detect_anima_obj(text)
            if anima_obj is not None:
                if len(raw) > anima.ANIMA_MAX_INPUT_BYTES:
                    raise TagLibraryError("limit_exceeded", "Anima 词库输入超过 4MB", 413)
                return ("anima", raw)
        dataset = importers.parse_text_dataset(text, fmt if fmt != "auto" else "auto")
        return ("tags", dataset)

    def import_path(self, body: dict) -> dict:
        if not isinstance(body, dict):
            raise TagLibraryError("bad_param", "请求体必须是对象")
        fmt_peek, dry_run = self._validate_common_format_dry(body)
        raw_path = body.get("path")
        resolved = self._validate_import_path(raw_path)
        kind, payload = self._read_import_file(resolved, fmt_peek)
        if kind == "anima":
            return self.import_anima_raw(payload, resolved.name, dry_run=dry_run)
        fmt, mode, dry_run, confirm_replace = self._normalize_import_params(body)
        return self._tag_text_response(payload, mode, dry_run, confirm_replace)

    def reindex(self) -> dict:
        self._prepare()

        def runner(job):
            self._job_progress(job, "indexing", 0, 1)
            if job["cancel"].is_set():
                raise importers.CancelledError()
            with contextlib.closing(dbmod.connect(self.db_path)) as conn:
                with sqlite_util.immediate_tx(conn):
                    count = dbmod.rebuild_fts(conn)
                    dbmod.touch_indexed(conn)
            self._job_progress(job, "indexing", 1, 1)
            return {"reindexed": True, "tags": count}

        return self.start_job("reindex", runner, total=1)

    def cli_import(self, path: str, fmt: str = "auto", mode: str = "merge",
                   confirm_replace: bool = False, apply: bool = False) -> dict:
        if not isinstance(path, str) or not path.strip():
            raise TagLibraryError("bad_param", "缺少文件路径")
        candidate = Path(path.strip())
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise TagLibraryError("bad_file", "文件不存在或不可读") from exc
        try:
            info = os.lstat(resolved)
        except OSError as exc:
            raise TagLibraryError("bad_file", "文件不存在或不可读") from exc
        if not stat.S_ISREG(info.st_mode):
            raise TagLibraryError("bad_file", "目标不是常规文件")
        if getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400) or stat.S_ISLNK(info.st_mode):
            raise TagLibraryError("bad_file", "目标不能是链接/重解析点")
        if fmt not in ("auto", "json", "csv", "tsv", "txt", "anima-pools",
                       "qianhui-tags-sqlite", "danbooru-dictionary"):
            raise TagLibraryError("bad_param", "不支持的导入格式")
        if mode not in ("merge", "replace"):
            raise TagLibraryError("bad_param", "mode 只能是 merge 或 replace")
        kind, payload = self._read_import_file(resolved, fmt)
        if kind == "anima":
            return self.import_anima_raw(payload, resolved.name, dry_run=not apply, wait=self.JOB_LOCK_WAIT)
        if mode == "replace" and not confirm_replace:
            raise TagLibraryError("confirmation_required", "替换标签数据集需要 --confirm-replace")
        self._prepare()
        with contextlib.closing(dbmod.connect(self.db_path)) as conn:
            importers.assign_synthetic_ids(payload, importers.next_synthetic_id(conn))
            stats = importers.compute_stats(conn, payload, mode)
        if not apply:
            return {
                "dry_run": True, "target": "tags", "format": payload["format"], "mode": mode,
                "errors": payload["errors"], "warnings": [], "stats": stats, "applied": False,
            }
        with self.write_guard(self.JOB_LOCK_WAIT):
            if mode == "replace":
                self._backup_db()
            with contextlib.closing(dbmod.connect(self.db_path)) as conn:
                with sqlite_util.immediate_tx(conn):
                    if mode == "replace":
                        result_stats = importers.apply_replace(conn, payload)
                    else:
                        result_stats = importers.apply_merge(conn, payload)
        return {
            "dry_run": False, "target": "tags", "format": payload["format"], "mode": mode,
            "errors": payload["errors"], "warnings": [], "stats": result_stats, "applied": True,
        }

    # ---------------- capabilities ----------------
    def capability_search(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise TagLibraryError("bad_param", "payload 必须是对象")
        query_text = payload.get("query", "")
        if query_text is None:
            query_text = ""
        if not isinstance(query_text, str):
            raise TagLibraryError("bad_param", "query 必须是字符串")
        match_mode = payload.get("matchMode", "prefix")
        if match_mode not in query.MATCH_MODES:
            match_mode = "prefix"
        category = payload.get("category")
        if category in (None, ""):
            category = None
        else:
            try:
                category = int(category)
            except (TypeError, ValueError):
                raise TagLibraryError("bad_param", "category 必须是整数")
        limit = payload.get("limit", 50)
        offset = payload.get("offset", 0)
        try:
            limit = int(limit)
            offset = int(offset)
        except (TypeError, ValueError):
            raise TagLibraryError("bad_param", "limit/offset 必须是整数")
        if not (1 <= limit <= 300) or offset < 0:
            raise TagLibraryError("bad_param", "limit 需在 1..300，offset 不能为负")
        taxonomy_category = payload.get("taxonomyCategory")
        if taxonomy_category is not None and not isinstance(taxonomy_category, str):
            raise TagLibraryError("bad_param", "taxonomyCategory 必须是字符串")
        with self._read_conn() as conn:
            return query.search_tags(
                conn, query=query_text, category=category, limit=limit, offset=offset,
                match_mode=match_mode, taxonomy_category=taxonomy_category,
            )

    def capability_stats(self, payload: dict) -> dict:
        data = self.status()
        return {key: data[key] for key in (
            "ready", "total_tags", "total_translations", "total_artists",
            "total_characters", "total_decisions", "seed_version", "last_indexed_at",
        )}

    def capability_structure(self, payload: dict) -> dict:
        data = self.structure()
        return {"groups": data["groups"], "items": data["items"]}

    def cli_search(self, query_text: str, category=None, card: str | None = None,
                   limit: int = 50, offset: int = 0, match_mode: str = "prefix") -> dict:
        if match_mode not in query.MATCH_MODES:
            raise TagLibraryError("bad_param", "match-mode 只能是 prefix/token/suffix")
        cat = None
        if category not in (None, ""):
            try:
                cat = int(category)
            except (TypeError, ValueError):
                raise TagLibraryError("bad_param", "category 必须是整数")
        if not (1 <= int(limit) <= 300) or int(offset) < 0:
            raise TagLibraryError("bad_param", "参数超出范围")
        with self._read_conn() as conn:
            return query.search_tags(
                conn, query=query_text or "", category=cat, limit=int(limit), offset=int(offset),
                match_mode=match_mode, taxonomy_category=card or None,
            )
