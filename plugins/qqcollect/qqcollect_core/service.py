"""采集任务、调度、查询与联动编排。"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from agentbridge import config as host_config
from agentbridge import media_meta, plugins, registry
from agentbridge.output import CliError

from . import config as cfg_mod
from . import groupfiles, integration, qce, textscan, thumbs
from .store import Store

MAX_IMAGES = 8 * 1024 * 1024
MAX_BATCH_INGEST = 40
_EXT_TYPE = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
_GROUP = re.compile(r"^[1-9][0-9]{0,19}$")
_MD5 = re.compile(r"^[0-9a-f]{32}$")


def now_ms() -> int:
    return int(time.time() * 1000)


def month_start_ms() -> int:
    now = time.localtime()
    first = time.mktime((now.tm_year, now.tm_mon, 1, 0, 0, 0, 0, 0, -1))
    return int(first * 1000)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _is_md5(value) -> bool:
    return isinstance(value, str) and bool(_MD5.fullmatch(value))


def _within(path: Path, base: Path) -> bool:
    try:
        return path.resolve().is_relative_to(base.resolve())
    except (OSError, ValueError):
        return False


def _read_bounded(path: Path, limit: int = MAX_IMAGES) -> bytes:
    try:
        info = path.stat()
        if not path.is_file() or info.st_size > limit:
            raise CliError("bad_param", "文件超过大小上限或不是普通文件。")
        with path.open("rb") as fh:
            data = fh.read(limit + 1)
    except OSError:
        raise CliError("not_found", "文件不可读。") from None
    if len(data) > limit:
        raise CliError("bad_param", "文件超过大小上限。")
    return data


class CollectorService:
    def __init__(self, ctx):
        self.ctx = ctx
        self.root = Path(ctx.state_dir("qqcollect"))
        self.config, self.config_error = cfg_mod.load(self.root)
        self.store = Store(self.root)
        self._lock = threading.RLock()
        self._logs: deque[str] = deque(maxlen=200)
        self._job: dict | None = None
        self._cancel: threading.Event | None = None
        self._scheduler_stop = threading.Event()
        self._scheduler: threading.Thread | None = None
        self._retired = False
        self._rkey_lock = threading.Lock()
        self._file_job: dict | None = None
        self._file_cancel: threading.Event | None = None
        self._file_thread: threading.Thread | None = None
        self._dl_job: dict | None = None
        self._dl_cancel: threading.Event | None = None
        self._dl_thread: threading.Thread | None = None
        if self.config.get("auto_enabled"):
            self._ensure_scheduler()

    # ---- 基础 ----
    def _log(self, message: str) -> None:
        text = str(message).replace("\n", " ")[:300]
        with self._lock:
            self._logs.append(time.strftime("%H:%M:%S ") + text)

    def recent_logs(self) -> list[str]:
        with self._lock:
            return list(self._logs)

    def _job_snapshot(self) -> dict:
        with self._lock:
            if not self._job:
                return {"state": "idle", "running": False}
            snapshot = json.loads(json.dumps(self._job, ensure_ascii=False))
        snapshot["running"] = snapshot.get("state") in ("running", "cancelling")
        return snapshot

    def _update_job(self, **values) -> None:
        with self._lock:
            if self._job is not None:
                self._job.update(values)

    def _group_names(self) -> dict[str, str]:
        return {g["code"]: g["name"] for g in self.config.get("groups") or []}

    def _blacklist(self) -> list[str]:
        return list(self.config.get("blacklist") or [])

    def _starred(self) -> list[str]:
        return list(self.config.get("starred") or [])

    def _is_blacklisted(self, sender_qq: str) -> bool:
        return bool(sender_qq) and sender_qq in (self.config.get("blacklist") or [])

    def _visible_item(self, item: dict | None) -> bool:
        return bool(item) and not self._is_blacklisted(str(item.get("sender_qq") or ""))

    def _file_job_snapshot(self) -> dict:
        with self._lock:
            if not self._file_job:
                return {"state": "idle"}
            snap = json.loads(json.dumps(self._file_job, ensure_ascii=False))
        snap["running"] = snap.get("state") == "running"
        return snap

    def _dl_job_snapshot(self) -> dict:
        with self._lock:
            if not self._dl_job:
                return {"state": "idle"}
            snap = json.loads(json.dumps(self._dl_job, ensure_ascii=False))
        snap["running"] = snap.get("state") == "running"
        return snap

    def _group_info(self) -> list[dict]:
        cursors = self.store.cursors()
        out = []
        for group in self.config.get("groups") or []:
            cur = cursors.get(group["code"], {})
            out.append(dict(group, last_ms=cur.get("last_ms"), last_run_at=cur.get("last_run_at"),
                            last_error=cur.get("last_error") or ""))
        return out

    def status(self) -> dict:
        counts = self.store.counts(self._blacklist())
        return {
            "job": self._job_snapshot(),
            "files_job": self._file_job_snapshot(),
            "file_download_job": self._dl_job_snapshot(),
            "logs": self.recent_logs(),
            "counts": counts,
            "groups": self._group_info(),
            "config": self.config,
            "config_error": self.config_error,
            "token_exists": qce.token_exists(self.config),
            "capabilities": integration.available(),
        }

    def save_config(self, values: dict) -> dict:
        with self._lock:
            clean = cfg_mod.validate(values, self.config)
            clean = cfg_mod.save(self.root, clean)
            self.config = clean
            self.config_error = ""
            if clean.get("auto_enabled"):
                self._ensure_scheduler()
            else:
                self._stop_scheduler()
        return self.status()

    # ---- 自动调度 ----
    def _ensure_scheduler(self) -> None:
        with self._lock:
            if self._retired:
                return
            if self._scheduler is not None and self._scheduler.is_alive():
                return
            self._scheduler_stop = threading.Event()
            stop = self._scheduler_stop
            thread = threading.Thread(target=self._scheduler_loop, args=(stop,), daemon=True,
                                      name="qqcollect-scheduler")
            self._scheduler = thread
            thread.start()

    def _stop_scheduler(self) -> None:
        with self._lock:
            self._scheduler_stop.set()
            self._scheduler = None

    def _scheduler_loop(self, stop: threading.Event) -> None:
        while not stop.is_set() and not self._retired:
            interval = max(5, min(1440, int(self.config.get("auto_interval_minutes") or 30))) * 60
            if stop.wait(interval):
                return
            if stop.is_set() or self._retired or not self.config.get("auto_enabled"):
                return
            try:
                with self._lock:
                    self._start_job_locked({"mode": "incremental"}, from_scheduler=True)
            except CliError as exc:
                self._log("自动增量未启动：" + exc.message)
            except Exception as exc:  # noqa: BLE001
                self._log("自动增量异常：" + type(exc).__name__)
                return

    # ---- 任务控制 ----
    def start(self, body: dict) -> dict:
        with self._lock:
            return self._start_job_locked(body)

    def _start_job_locked(self, body: dict, *, from_scheduler: bool = False) -> dict:
        if self._retired:
            raise CliError("unavailable", "插件已重新加载。")
        if self._job and self._job.get("state") in ("running", "cancelling"):
            raise CliError("bad_param", "已有采集任务正在运行，请等待完成或先取消。")
        if not isinstance(body, dict):
            raise CliError("bad_param", "请求格式不正确。")
        mode = body.get("mode")
        if mode not in ("incremental", "days", "month", "recheck"):
            raise CliError("bad_param", "采集模式只支持 incremental / days / month / recheck。")
        group = body.get("group") or ""
        if group and not isinstance(group, str):
            raise CliError("bad_param", "群号无效。")
        codes = [g["code"] for g in self.config.get("groups") or []]
        if group and group not in codes:
            raise CliError("bad_param", "所选群不在配置中。")
        if not codes:
            raise CliError("bad_param", "请先在设置里添加至少一个 QQ 群。")
        days = None
        if mode == "days":
            raw = body.get("days")
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not 0.1 <= float(raw) <= 366:
                raise CliError("bad_param", "回看天数必须在 0.1–366 之间。")
            days = float(raw)
        if not integration._has("asset.inspect", integration.INTAKE):
            raise CliError("unavailable", "请先启用画风档案库插件（intake），独立版采集器需要它解析图片元数据。")
        token = ""
        if mode != "recheck":
            try:
                token = qce.read_token(self.config)
            except qce.CollectError as exc:
                raise CliError("bad_param", exc.args[0] if exc.args else "QCE token 不可用。") from None
        self._cancel = threading.Event()
        self._job = {
            "state": "running", "mode": mode, "days": days, "group": group,
            "phase": "准备", "started_at": int(time.time()), "ended_at": None,
            "groups_total": len(codes), "groups_done": 0,
            "messages": 0, "image_candidates": 0, "prefix_passed": 0, "prefix_skipped": 0,
            "downloaded": 0, "kept": 0, "no_metadata": 0, "too_large": 0, "unsupported_format": 0,
            "failed": 0, "duplicates": 0, "blacklisted": 0, "prompts_added": 0, "workflows_added": 0,
            "workflow_too_large": 0, "text_too_long": 0, "recheck_dropped": 0,
            "error": "", "cancelled": False,
        }
        thread = threading.Thread(target=self._run_job, args=(self._job, self.config, token, group or None, mode,
                                                              days, self._cancel, from_scheduler),
                                  daemon=True, name="qqcollect-job")
        self._log("开始采集：" + ("全量重查" if mode == "recheck" else mode))
        thread.start()
        return self.status()

    def cancel(self) -> dict:
        with self._lock:
            if self._job and self._job.get("state") == "running":
                self._job["state"] = "cancelling"
                if self._cancel is not None:
                    self._cancel.set()
                self._log("已请求取消，等待当前请求结束")
        return self.status()

    def retire(self) -> None:
        # 退役回调只置事件：不 join、不读盘、不调用能力。
        self._retired = True
        if self._cancel is not None:
            self._cancel.set()
        if self._file_cancel is not None:
            self._file_cancel.set()
        if self._dl_cancel is not None:
            self._dl_cancel.set()
        self._scheduler_stop.set()

    # ---- 任务执行 ----
    def _run_job(self, job: dict, cfg: dict, token: str, only_group: str | None, mode: str, days, cancel, _sched) -> None:
        try:
            if mode == "recheck":
                self._run_recheck(job, cfg, only_group, cancel)
            else:
                self._run_collect(job, cfg, token, only_group, mode, days, cancel)
            with self._lock:
                if cancel.is_set():
                    job["state"] = "cancelled"
                    job["cancelled"] = True
                else:
                    job["state"] = "done"
                job["phase"] = "完成" if not cancel.is_set() else "已取消"
                job["ended_at"] = int(time.time())
            self._log("采集结束：" + job["state"])
            try:
                self.store.prune_seen()
            except Exception:  # noqa: BLE001
                pass
        except qce.Cancelled:
            with self._lock:
                job["state"] = "cancelled"
                job["cancelled"] = True
                job["phase"] = "已取消"
                job["ended_at"] = int(time.time())
            self._log("采集已取消")
        except CliError as exc:
            with self._lock:
                job["state"] = "error"
                job["error"] = exc.message
                job["phase"] = "失败"
                job["ended_at"] = int(time.time())
            self._log("采集失败：" + exc.message)
        except qce.CollectError as exc:
            message = exc.args[0] if exc.args else "取数失败"
            with self._lock:
                job["state"] = "error"
                job["error"] = str(message)
                job["phase"] = "失败"
                job["ended_at"] = int(time.time())
            self._log("采集失败：" + str(message))
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                job["state"] = "error"
                job["error"] = "内部错误：" + type(exc).__name__
                job["phase"] = "失败"
                job["ended_at"] = int(time.time())
            self._log("采集内部错误：" + type(exc).__name__)

    def _run_recheck(self, job: dict, cfg: dict, only_group: str | None, cancel) -> None:
        self._update_job(phase="重查元数据")
        if not integration._has("asset.inspect", integration.INTAKE):
            raise CliError("unavailable", "请先启用画风档案库插件（intake）。")
        groups = [g["code"] for g in cfg["groups"] if not only_group or g["code"] == only_group]
        names = {g["code"]: g["name"] for g in cfg["groups"]}
        keep = drop = failed = 0
        for code in groups:
            if cancel.is_set():
                raise qce.Cancelled("已取消")
            all_items = []
            offset = 0
            while True:
                page, total = self.store.list_images(group=code, limit=120, offset=offset)
                all_items.extend(page)
                if len(page) < 120 or len(all_items) >= total:
                    break
                offset += 120
            for item in all_items:
                if cancel.is_set():
                    raise qce.Cancelled("已取消")
                md5 = item["md5"]
                path = self._image_path(code, item["file"])
                if not path.is_file():
                    failed += 1
                    continue
                try:
                    raw = _read_bounded(path)
                    result = integration.inspect_image(raw)
                except CliError as exc:
                    if exc.code in ("unavailable", "capability_not_found"):
                        raise
                    failed += 1
                    continue
                if result.get("has_metadata") is True:
                    meta = self._meta_from_inspect(result)
                    self.store.update_image_meta(md5, meta)
                    keep += 1
                else:
                    try:
                        self._move_to_trash(code, item["file"], md5)
                    except CliError:
                        failed += 1
                        continue
                    drop += 1
            _ = names.get(code, code)
        self._update_job(kept=keep, recheck_dropped=drop, failed=failed)

    def _run_collect(self, job: dict, cfg: dict, token: str, only_group: str | None, mode: str, days,
                     cancel: threading.Event) -> None:
        groups = [g for g in cfg["groups"] if not only_group or g["code"] == only_group]
        end = now_ms()
        rkey_box = {"v": None}

        def refresh_rkey():
            with self._rkey_lock:
                try:
                    value = qce.get_rkey(cfg, groups, log=self._log, cancel_event=cancel)
                except qce.Cancelled:
                    raise
                except Exception:  # noqa: BLE001
                    value = None
                if value:
                    rkey_box["v"] = value
                return value

        rkey_box["refresh"] = refresh_rkey
        self._update_job(groups_total=len(groups))
        for idx, group in enumerate(groups, 1):
            if cancel.is_set():
                raise qce.Cancelled("已取消")
            code = group["code"]
            cursors = self.store.cursors()
            last = (cursors.get(code) or {}).get("last_ms")
            if mode == "days":
                start = end - int(float(days) * 86400_000)
            elif mode == "month":
                start = month_start_ms()
            elif last:
                start = max(0, int(last) - 120_000)
            else:
                start = month_start_ms()
            self._update_job(phase=f"拉取消息 · {group['name']}", current_group=code)
            self._log(f"群 {group['name']}：拉取 {qce._fmt_ms(start)} ~ {qce._fmt_ms(end)}")
            msgs, failed_windows = qce.fetch_range(cfg, token, code, start, end, cancel_event=cancel, log=self._log)
            if cancel.is_set():
                raise qce.Cancelled("已取消")
            self._update_job(messages=int(job.get("messages") or 0) + len(msgs))
            images = qce.extract_images(msgs)
            self._update_job(image_candidates=int(job.get("image_candidates") or 0) + len(images))
            self._collect_images(job, cfg, group, images, rkey_box, cancel)
            if cancel.is_set():
                raise qce.Cancelled("已取消")
            if cfg.get("collect_workflows") or cfg.get("collect_prompts"):
                self._collect_texts(job, cfg, group, msgs, cancel)
            if cancel.is_set():
                raise qce.Cancelled("已取消")
            error = "" if failed_windows == 0 else f"{failed_windows} 个时间窗口拉取失败"
            if failed_windows == 0:
                self.store.set_cursor(code, end, error="", run_at=int(time.time()))
            else:
                self.store.set_cursor(code, None, error=error, run_at=int(time.time()))
                self._log(f"群 {group['name']}：{error}，保留旧游标下轮重拉")
            self._update_job(groups_done=idx)

    def _meta_from_inspect(self, result: dict) -> dict:
        return {
            "positive": str(result.get("positive") or ""),
            "negative": str(result.get("negative") or ""),
            "model": str(result.get("model") or ""),
            "groups": result.get("groups") if isinstance(result.get("groups"), list) else [],
            "sampler": result.get("sampler") if isinstance(result.get("sampler"), dict) else {},
            "size": result.get("size") if isinstance(result.get("size"), list) else [],
            "source": str(result.get("source") or ""),
            "category": str(result.get("reason") or ""),
        }

    def _collect_images(self, job: dict, cfg: dict, group: dict, records: dict, rkey_box: dict,
                        cancel: threading.Event) -> None:
        code = group["code"]
        todo = []
        for md5, rec in records.items():
            if self.store.image_exists(md5, include_deleted=True):
                self._bump(job, "duplicates")
                continue
            qqs = [str(q) for q in (rec.get("sender_qqs") or []) if q]
            if not qqs and rec.get("sender_qq"):
                qqs = [str(rec["sender_qq"])]
            allowed = next((q for q in qqs if not self._is_blacklisted(q)), "")
            if qqs and not allowed:
                self._bump(job, "blacklisted")
                continue
            if allowed and allowed != str(rec.get("sender_qq") or ""):
                rec = dict(rec, sender_qq=allowed)
            if int(rec.get("size") or 0) > MAX_IMAGES:
                self._bump(job, "too_large")
                continue
            todo.append((md5, rec))
        if not todo:
            return
        self._update_job(phase=f"前缀筛查 · {group['name']}")
        passed = []

        def prefix_one(item):
            md5, rec = item
            try:
                prefix = qce.fetch_prefix(cfg, rec, rkey_box, log=self._log, cancel_event=cancel)
                force = False
                if (prefix is not None and not qce.prefix_has_meta(prefix)
                        and qce.prefix_needs_tail(prefix)):
                    tail = qce.fetch_tail(cfg, rec, rkey_box, log=self._log, cancel_event=cancel)
                    force = True if tail is None else qce.tail_has_meta(tail)
                return md5, rec, prefix, True, force
            except qce.Cancelled:
                raise
            except Exception:  # noqa: BLE001
                return md5, rec, None, False, False

        def prefix_done(result):
            md5, rec, prefix, ok, force = result
            if not ok:
                self._bump(job, "failed")
                return
            if not force and prefix is not None and not qce.prefix_has_meta(prefix):
                self._bump(job, "prefix_skipped")
            else:
                passed.append((md5, rec))
                self._bump(job, "prefix_passed")

        self._bounded_map(todo, prefix_one, min(12, len(todo)), cancel, prefix_done)
        if cancel.is_set():
            return
        if not passed:
            return
        self._update_job(phase=f"下载图片 · {group['name']}")

        def download_one(item):
            md5, rec = item
            try:
                return md5, rec, qce.download_image(cfg, rec, rkey_box, log=self._log, cancel_event=cancel), None
            except qce.Cancelled:
                raise
            except qce.CollectError as exc:
                return md5, rec, None, (exc.args[0] if exc.args else "下载失败")
            except Exception as exc:  # noqa: BLE001
                return md5, rec, None, type(exc).__name__

        def download_done(result):
            md5, rec, data, err = result
            if err is not None or data is None:
                self._bump(job, "failed")
                return
            self._bump(job, "downloaded")
            self._ingest_downloaded(job, code, group, md5, rec, data, cancel)

        self._bounded_map(passed, download_one, min(8, len(passed)), cancel, download_done)

    def _bounded_map(self, items, worker, max_workers: int, cancel: threading.Event, handle) -> None:
        """有界提交 + 取消感知：取消时取消排队 future，不等待在途网络任务全部结束。"""
        if not items or max_workers <= 0:
            return
        pending = {}
        iterator = iter(items)
        executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="qqcollect-pool")

        def fill():
            while len(pending) < max_workers * 2 and not cancel.is_set():
                try:
                    item = next(iterator)
                except StopIteration:
                    return
                pending[executor.submit(worker, item)] = item

        try:
            fill()
            while pending and not cancel.is_set():
                done, _ = wait(list(pending), return_when=FIRST_COMPLETED)
                for fut in done:
                    pending.pop(fut, None)
                    if cancel.is_set():
                        break
                    try:
                        handle(fut.result())
                    except qce.Cancelled:
                        return
                if not cancel.is_set():
                    fill()
            # 取消时不再调用 handle，也不阻塞等待在途网络任务。
        finally:
            cancelled = cancel.is_set()
            if cancelled:
                for fut in list(pending):
                    fut.cancel()
                executor.shutdown(wait=False, cancel_futures=True)
            else:
                executor.shutdown(wait=True)

    def _ingest_downloaded(self, job: dict, code: str, group: dict, md5: str, rec: dict, data: bytes,
                           cancel: threading.Event) -> None:
        if cancel.is_set():
            return
        if len(data) > MAX_IMAGES:
            self._bump(job, "too_large")
            return
        kind = media_meta.sniff_image(data)
        if kind not in _EXT_TYPE:
            self._bump(job, "unsupported_format")
            return
        try:
            result = integration.inspect_image(data)
        except CliError as exc:
            if exc.code in ("unavailable", "capability_not_found"):
                raise
            self._bump(job, "failed")
            return
        if result.get("has_metadata") is not True or not result.get("matched"):
            self._bump(job, "no_metadata")
            return
        meta = self._meta_from_inspect(result)
        size = meta.get("size") or [0, 0]
        width = int(rec.get("w") or (size[0] if len(size) > 0 else 0) or 0)
        height = int(rec.get("h") or (size[1] if len(size) > 1 else 0) or 0)
        ext = "jpg" if kind == "jpg" else kind
        filename = f"{md5}.{ext}"
        group_dir = self.root / "images" / code
        group_dir.mkdir(parents=True, exist_ok=True)
        target = group_dir / filename
        tmp = group_dir / f".{md5}.tmp"
        try:
            tmp.write_bytes(data)
            os.replace(tmp, target)
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass
            self._bump(job, "failed")
            return
        record = {
            "group_code": code, "file": filename, "ext": ext, "size": len(data),
            "w": width, "h": height, "time": int(rec.get("time") or 0), "sender": str(rec.get("sender") or ""),
            "sender_qq": str(rec.get("sender_qq") or ""),
        }
        inserted = self.store.insert_image(md5, record, meta)
        if not inserted:
            self._bump(job, "duplicates")
            return
        if not thumbs.make_thumb(target, self.root / "thumbs" / f"{md5}.jpg"):
            self._log(f"缩略图生成失败：{md5[:8]}")
        if self.config.get("collect_workflows"):
            try:
                fields, _size, _dup = media_meta.read_container_tags(target)
            except Exception:  # noqa: BLE001
                fields = {}
            for wf in textscan.workflows_from_fields(fields):
                inserted_wf, _cid = self.store.add_candidate(
                    "workflow", _sha256(wf["raw"]), wf["format"], wf["raw"],
                    {"nodes": wf["nodes"]}, title=wf["title"], image_md5=md5,
                    group_code=code, sender=str(rec.get("sender") or ""), msg_time=int(rec.get("time") or 0),
                    sender_qq=str(rec.get("sender_qq") or ""),
                )
                if inserted_wf:
                    self._bump(job, "workflows_added")
        self._bump(job, "kept")
        self._log(f"收录 {md5[:8]} · {group['name']} · {meta.get('source') or '生成图'}")

    def _collect_texts(self, job: dict, cfg: dict, group: dict, msgs: dict, cancel: threading.Event) -> None:
        code = group["code"]
        items = qce.extract_texts(msgs)
        if not items:
            return
        seen = self.store.seen_ids(code)
        processed = []
        self._update_job(phase=f"识别文本 · {group['name']}")
        for item in items:
            if cancel.is_set():
                return
            mid = item["msg_id"]
            if mid in seen:
                continue
            if self._is_blacklisted(str(item.get("sender_qq") or "")):
                self._bump(job, "blacklisted")
                processed.append(mid)
                continue
            text = item["text"].strip()
            if not text:
                processed.append(mid)
                continue
            wf = textscan.classify_workflow_text(text)
            if wf is not None:
                if cfg.get("collect_workflows"):
                    if wf.get("too_large"):
                        self._bump(job, "workflow_too_large")
                    else:
                        inserted, _cid = self.store.add_candidate(
                            "workflow", _sha256(wf["raw"]), wf["format"], wf["raw"], {"nodes": wf["nodes"]},
                            title=textscan.workflow_title(wf["format"], wf["nodes"]),
                            group_code=code, sender=item["sender"], msg_time=item["time"],
                            sender_qq=item.get("sender_qq") or "",
                        )
                        if inserted:
                            self._bump(job, "workflows_added")
                    processed.append(mid)
                continue
            if not cfg.get("collect_prompts"):
                continue
            body = None
            meta = None
            keyword_body = textscan.keyword_prompt(text, cfg.get("prompt_keywords") or [])
            if keyword_body is not None:
                if len(keyword_body) > textscan.MAX_PROMPT_CHARS:
                    self._bump(job, "text_too_long")
                    processed.append(mid)
                    continue
                body = keyword_body
                try:
                    res = integration.inspect_text(body)
                except CliError as exc:
                    if exc.code in ("unavailable", "capability_not_found"):
                        raise
                    res = {}
                if res.get("matched"):
                    meta = self._meta_from_inspect(res)
                else:
                    meta = {"positive": body, "negative": "", "model": "", "groups": [], "sampler": {},
                            "size": [], "source": "text", "category": "关键词"}
            else:
                if len(text) > textscan.MAX_PROMPT_CHARS:
                    self._bump(job, "text_too_long")
                    processed.append(mid)
                    continue
                if len(text) < textscan.MIN_PROMPT_CHARS:
                    processed.append(mid)
                    continue
                try:
                    res = integration.inspect_text(text)
                except CliError as exc:
                    if exc.code in ("unavailable", "capability_not_found"):
                        raise
                    res = {}
                if not res.get("matched"):
                    processed.append(mid)
                    continue
                body = text
                meta = self._meta_from_inspect(res)
            inserted, _cid = self.store.add_candidate(
                "prompt", _sha256(body), "text", body, meta,
                title=(meta.get("positive") or body)[:60], group_code=code,
                sender=item["sender"], msg_time=item["time"],
                sender_qq=item.get("sender_qq") or "",
            )
            if inserted:
                self._bump(job, "prompts_added")
            processed.append(mid)
        if processed and not cancel.is_set():
            self.store.add_seen(code, processed)

    def _bump(self, job: dict, key: str) -> None:
        with self._lock:
            job[key] = int(job.get(key) or 0) + 1

    # ---- 路径 ----
    def _image_path(self, group_code: str, filename: str) -> Path:
        if not _GROUP.fullmatch(str(group_code)) or not filename or Path(filename).name != filename:
            raise CliError("bad_param", "文件路径无效。")
        path = self.root / "images" / group_code / filename
        if not _within(path, self.root / "images"):
            raise CliError("bad_param", "文件路径越界。")
        return path

    def _trash_path(self, group_code: str, filename: str) -> Path:
        if not _GROUP.fullmatch(str(group_code)) or not filename or Path(filename).name != filename:
            raise CliError("bad_param", "待删文件路径无效。")
        path = self.root / "trash" / group_code / filename
        if not _within(path, self.root / "trash"):
            raise CliError("bad_param", "待删文件路径越界。")
        return path

    def _move_to_trash(self, group_code: str, file_name: str, md5: str) -> str:
        src = self._image_path(group_code, file_name)
        if not src.is_file():
            raise CliError("not_found", "原图文件不存在，无法移入待删箱。")
        trash_dir = self.root / "trash" / group_code
        trash_dir.mkdir(parents=True, exist_ok=True)
        base, ext = os.path.splitext(file_name)
        name = file_name
        counter = 2
        while (trash_dir / name).exists():
            name = f"{base}_{counter}{ext}"
            counter += 1
        dst = trash_dir / name
        try:
            shutil.move(str(src), str(dst))
        except OSError:
            raise CliError("bad_param", "移动图片到待删箱失败。") from None
        try:
            if not self.store.mark_deleted(md5, name, int(time.time())):
                raise CliError("not_found", "图片记录不存在或已移走。")
        except Exception:
            try:
                shutil.move(str(dst), str(src))
            except OSError:
                pass
            raise
        return name

    # ---- 图库查询 ----
    def _format_item(self, item: dict, names: dict[str, str]) -> dict:
        positive = str(item.get("positive") or "")
        sender_qq = str(item.get("sender_qq") or "")
        return {
            "md5": item["md5"], "group_code": item["group_code"], "group_name": names.get(item["group_code"], item["group_code"]),
            "file": item["file"], "ext": item["ext"], "size": item["size"], "width": item["width"],
            "height": item["height"], "msg_time": item["msg_time"], "sender": item["sender"],
            "sender_qq": sender_qq, "starred": bool(sender_qq and sender_qq in self._starred()),
            "source": item["source"], "category": item["category"], "model": item["model"],
            "preview": positive[:160], "loras": item.get("loras") or [], "favorite": bool(item.get("favorite")),
            "bookmarked": bool(item.get("bookmarked")), "ingested_asset_id": item.get("ingested_asset_id"),
            "created_at": item.get("created_at"),
        }

    def _image_detail(self, item: dict, names: dict[str, str]) -> dict:
        out = self._format_item(item, names)
        out.update({
            "positive": str(item.get("positive") or ""), "negative": str(item.get("negative") or ""),
            "meta": {k: item.get("meta", {}).get(k) for k in
                     ("positive", "negative", "model", "groups", "sampler", "size", "source", "category", "reason") if k in item.get("meta", {})},
            "workflows": self.store.candidates_for_image(item["md5"]),
        })
        return out

    def list_items(self, *, group="", q="", source="", model="", lora="", favorite=False, bookmarked=False,
                   from_ms=None, to_ms=None, sort="latest", limit=48, offset=0, special=False) -> dict:
        if group and not _GROUP.fullmatch(group):
            raise CliError("bad_param", "群号无效。")
        for key, value, cap in (("q", q, 128), ("source", source, 64), ("model", model, 256), ("lora", lora, 256)):
            if not isinstance(value, str) or len(value) > cap:
                raise CliError("bad_param", f"筛选字段 {key} 无效。")
        if type(favorite) is not bool or type(bookmarked) is not bool or type(special) is not bool:
            raise CliError("bad_param", "收藏 / 书签 / 特别关心筛选必须是布尔值。")
        if from_ms is not None and (type(from_ms) is not int or from_ms < 0):
            raise CliError("bad_param", "起始时间无效。")
        if to_ms is not None and (type(to_ms) is not int or to_ms < 0):
            raise CliError("bad_param", "结束时间无效。")
        if sort not in ("latest", "oldest", "size", "random"):
            raise CliError("bad_param", "排序方式不支持。")
        if type(limit) is not int or not 1 <= limit <= 120:
            raise CliError("bad_param", "每页数量必须是 1–120。")
        if type(offset) is not int or not 0 <= offset <= 1000000:
            raise CliError("bad_param", "分页偏移无效。")
        items, total = self.store.list_images(
            group=group, q=q, source=source, model=model, lora=lora, favorite=favorite,
            bookmarked=bookmarked, from_ms=from_ms, to_ms=to_ms, sort=sort, limit=limit, offset=offset,
            blacklist=self._blacklist(), starred=self._starred() if special else None,
        )
        names = self._group_names()
        return {"items": [self._format_item(i, names) for i in items], "total": total, "offset": offset, "limit": limit}

    def get_item(self, md5: str) -> dict:
        if not _is_md5(md5):
            raise CliError("bad_param", "图片标识无效。")
        item = self.store.image(md5)
        if not item or not self._visible_item(item):
            raise CliError("not_found", "图片不存在或已移入待删箱。")
        return self._image_detail(item, self._group_names())

    def facets(self, group: str = "") -> dict:
        if group and not _GROUP.fullmatch(group):
            raise CliError("bad_param", "群号无效。")
        return self.store.facets(group, blacklist=self._blacklist())

    def recipes(self, group: str = "") -> list[dict]:
        if group and not _GROUP.fullmatch(group):
            raise CliError("bad_param", "群号无效。")
        return self.store.recipes(group, blacklist=self._blacklist())

    def stats(self, group: str = "") -> dict:
        if group and not _GROUP.fullmatch(group):
            raise CliError("bad_param", "群号无效。")
        return self.store.stats(group, blacklist=self._blacklist())

    def media(self, md5: str, kind: str) -> tuple[str, bytes]:
        if not _is_md5(md5):
            raise CliError("bad_param", "图片标识无效。")
        if kind not in ("thumb", "original"):
            raise CliError("bad_param", "媒体类型只支持 thumb / original。")
        item = self.store.image(md5)
        if not item or not self._visible_item(item):
            raise CliError("not_found", "图片不存在或已移入待删箱。")
        if kind == "thumb":
            path = self.root / "thumbs" / f"{md5}.jpg"
            if not _within(path, self.root / "thumbs") or not path.is_file():
                raise CliError("not_found", "缩略图尚未生成。")
            mime = "image/jpeg"
        else:
            path = self._image_path(item["group_code"], item["file"])
            if not path.is_file():
                raise CliError("not_found", "原图文件不存在。")
            mime = _EXT_TYPE.get(item["ext"], "application/octet-stream")
        return mime, _read_bounded(path, MAX_IMAGES)

    # ---- 收藏 / 书签 / 待删 ----
    def set_favorite(self, md5: str, enabled: bool) -> dict:
        if not _is_md5(md5):
            raise CliError("bad_param", "图片标识无效。")
        if type(enabled) is not bool:
            raise CliError("bad_param", "收藏开关必须是布尔值。")
        item = self.store.image(md5)
        if not item or not self._visible_item(item):
            raise CliError("not_found", "图片不存在或已移入待删箱。")
        marks = self.store.set_mark(md5, "favorite", enabled)
        mirror = integration.mirror_favorite(item["group_code"], md5, marks["favorite"])
        return {"md5": md5, **marks, "mirrored": mirror.get("mirrored"), "reason": mirror.get("reason", "")}

    def set_bookmark(self, md5: str, enabled: bool) -> dict:
        if not _is_md5(md5):
            raise CliError("bad_param", "图片标识无效。")
        if type(enabled) is not bool:
            raise CliError("bad_param", "书签开关必须是布尔值。")
        item = self.store.image(md5)
        if not item or not self._visible_item(item):
            raise CliError("not_found", "图片不存在或已移入待删箱。")
        marks = self.store.set_mark(md5, "bookmarked", enabled)
        return {"md5": md5, **marks}

    def delete_image(self, md5: str) -> dict:
        if not _is_md5(md5):
            raise CliError("bad_param", "图片标识无效。")
        item = self.store.image(md5)
        if not item or not self._visible_item(item):
            raise CliError("not_found", "图片不存在或已移入待删箱。")
        name = self._move_to_trash(item["group_code"], item["file"], md5)
        return {"md5": md5, "trash_name": name}

    def list_trash(self, group: str = "") -> dict:
        if group and not _GROUP.fullmatch(group):
            raise CliError("bad_param", "群号无效。")
        names = self._group_names()
        rows = self.store.list_trash(group, blacklist=self._blacklist())
        items = []
        for row in rows:
            items.append({
                "md5": row["md5"], "group_code": row["group_code"],
                "group_name": names.get(row["group_code"], row["group_code"]),
                "file": row["file"], "ext": row["ext"], "size": row["size"],
                "width": row["width"], "height": row["height"], "msg_time": row["msg_time"],
                "sender": row["sender"], "sender_qq": row.get("sender_qq") or "",
                "deleted_at": row["deleted_at"], "trash_name": row["trash_name"],
            })
        return {"items": items}

    def restore_image(self, md5: str) -> dict:
        if not _is_md5(md5):
            raise CliError("bad_param", "图片标识无效。")
        item = self.store.image(md5, include_deleted=True)
        if not item or item.get("deleted_at") is None or not item.get("trash_name"):
            raise CliError("not_found", "待删记录不存在。")
        if not self._visible_item(item):
            raise CliError("not_found", "待删记录不存在。")
        trash_name = item["trash_name"]
        if Path(trash_name).name != trash_name:
            raise CliError("bad_param", "待删文件名无效。")
        src = self._trash_path(item["group_code"], trash_name)
        dst = self._image_path(item["group_code"], item["file"])
        if not src.is_file():
            raise CliError("not_found", "待删文件不存在。")
        if dst.exists():
            raise CliError("stale_media", "目标图片已存在，无法恢复。")
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(src), str(dst))
        except OSError:
            raise CliError("bad_param", "恢复文件失败。") from None
        try:
            if not self.store.mark_restored(md5):
                raise CliError("not_found", "待删记录不存在。")
        except Exception:
            try:
                shutil.move(str(dst), str(src))
            except OSError:
                pass
            raise
        return {"md5": md5, "restored": True}

    # ---- 外部只读代理 ----
    def libraries(self) -> dict:
        return integration.libraries()

    # ---- 快捷入库 ----
    def _usable_image(self, item: dict) -> tuple[Path, bytes]:
        if item["ext"] not in _EXT_TYPE:
            raise CliError("bad_param", "仅支持 PNG / JPEG / WebP 图片快捷入库。")
        path = self._image_path(item["group_code"], item["file"])
        if not path.is_file():
            raise CliError("not_found", "原图文件不存在。")
        raw = _read_bounded(path)
        if not raw:
            raise CliError("bad_param", "图片为空或超过 8 MiB，无法快捷入库。")
        return path, raw

    def _clean_contribute_fields(self, body: dict, meta: dict) -> dict:
        def text(key, default, limit):
            value = body.get(key, default)
            if value is None:
                value = ""
            if not isinstance(value, str) or len(value) > limit or "\x00" in value:
                raise CliError("bad_param", f"{key} 文字无效或超过 {limit} 字符。")
            return value.strip()

        positive = text("positive", meta.get("positive", ""), 16384)
        negative = text("negative", meta.get("negative", ""), 16384)
        model = text("model", meta.get("model", ""), 256)
        slug = text("slug", "", 256)
        tags = body.get("tags", [])
        if not isinstance(tags, list) or len(tags) > 64 or any(
                not isinstance(t, str) or not t.strip() or len(t) > 80 for t in tags):
            raise CliError("bad_param", "标签最多 64 个且每个不超过 80 字。")
        tags = [t.strip() for t in tags]
        groups = body.get("groups", meta.get("groups", []))
        if not isinstance(groups, list) or len(groups) > 128:
            raise CliError("bad_param", "LoRA 分组无效。")
        sampler = body.get("sampler", meta.get("sampler", {}))
        if not isinstance(sampler, dict):
            raise CliError("bad_param", "采样参数无效。")
        size = body.get("size", meta.get("size", []))
        if not isinstance(size, list):
            raise CliError("bad_param", "尺寸无效。")
        targets = body.get("targets")
        if not isinstance(targets, list) or not targets or len(targets) > 64 or any(
                not isinstance(t, str) or not t.strip() or len(t) > 120 for t in targets):
            raise CliError("bad_param", "请选择 1–64 个目标库。")
        targets = list(dict.fromkeys(t.strip() for t in targets))
        return {"positive": positive, "negative": negative, "model": model, "slug": slug, "tags": tags,
                "groups": groups, "sampler": sampler, "size": size, "targets": targets}

    def ingest_preview(self, md5: str) -> dict:
        if not _is_md5(md5):
            raise CliError("bad_param", "图片标识无效。")
        item = self.store.image(md5)
        if not item or not self._visible_item(item):
            raise CliError("not_found", "图片不存在或已移入待删箱。")
        _path, raw = self._usable_image(item)
        result = integration.inspect_image(raw)
        if result.get("has_metadata") is not True or not result.get("matched"):
            raise CliError("bad_param", "这张图片没有可复核的生成数据，不能快捷入库。")
        meta = self._meta_from_inspect(result)
        return {"md5": md5, "positive": meta["positive"], "negative": meta["negative"], "model": meta["model"],
                "groups": meta["groups"], "sampler": meta["sampler"], "size": meta["size"],
                "source": meta["source"], "reason": meta["category"], "tags": [], "slug": ""}

    def ingest(self, body: dict) -> dict:
        md5 = body.get("md5")
        if not _is_md5(md5):
            raise CliError("bad_param", "图片标识无效。")
        item = self.store.image(md5)
        if not item or not self._visible_item(item):
            raise CliError("not_found", "图片不存在或已移入待删箱。")
        _path, raw = self._usable_image(item)
        result = integration.inspect_image(raw)
        if result.get("has_metadata") is not True or not result.get("matched"):
            raise CliError("bad_param", "这张图片没有可复核的生成数据，不能快捷入库。")
        meta = self._meta_from_inspect(result)
        fields = self._clean_contribute_fields(body, meta)
        keep = body.get("keep_original", False)
        if type(keep) is not bool:
            raise CliError("bad_param", "keep_original 必须是布尔值。")
        payload = {**fields, "keep_original": keep,
                   "image_b64": base64.b64encode(raw).decode("ascii")}
        saved = integration.contribute(payload)
        if isinstance(saved.get("id"), int):
            self.store.set_image_ingested(md5, saved["id"])
        return saved

    def ingest_batch(self, body: dict) -> dict:
        raw = body.get("md5s")
        if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_BATCH_INGEST:
            raise CliError("bad_param", f"批量入库一次需要 1–{MAX_BATCH_INGEST} 张图片。")
        md5s = []
        for value in raw:
            if not _is_md5(value):
                raise CliError("bad_param", "图片标识无效。")
            if value not in md5s:
                md5s.append(value)
        keep = body.get("keep_original", False)
        if type(keep) is not bool:
            raise CliError("bad_param", "keep_original 必须是布尔值。")
        if not integration._has("asset.inspect", integration.INTAKE) or not integration._has(
                "asset.contribute", integration.INTAKE):
            raise CliError("unavailable", "请先启用画风档案库插件（intake）并确认其入库能力可用。")
        common = self._clean_contribute_fields(body, {})
        results = []
        succeeded = failed = duplicates = 0
        for md5 in md5s:
            item = self.store.image(md5)
            if not item or not self._visible_item(item):
                failed += 1
                results.append({"md5": md5, "ok": False, "error": "图片不存在或已移入待删箱。"})
                continue
            try:
                _path, raw_data = self._usable_image(item)
                result = integration.inspect_image(raw_data)
                if result.get("has_metadata") is not True or not result.get("matched"):
                    raise CliError("bad_param", "这张图片没有可复核的生成数据，不能快捷入库。")
                meta = self._meta_from_inspect(result)
                fields = {**common, "positive": meta["positive"], "negative": meta["negative"],
                          "model": meta["model"], "groups": meta["groups"], "sampler": meta["sampler"],
                          "size": meta["size"]}
                saved = integration.contribute({**fields, "keep_original": keep,
                                                "image_b64": base64.b64encode(raw_data).decode("ascii")})
            except CliError as exc:
                if exc.code in ("unavailable", "capability_not_found"):
                    raise
                failed += 1
                results.append({"md5": md5, "ok": False, "error": exc.message})
                continue
            except Exception as exc:  # noqa: BLE001
                failed += 1
                results.append({"md5": md5, "ok": False, "error": "入库失败：" + type(exc).__name__})
                continue
            if not isinstance(saved.get("id"), int):
                failed += 1
                results.append({"md5": md5, "ok": False, "error": "入库服务未返回编号。"})
                continue
            self.store.set_image_ingested(md5, saved["id"])
            succeeded += 1
            if saved.get("duplicate"):
                duplicates += 1
            results.append({"md5": md5, "ok": True, "id": saved["id"],
                            "duplicate": bool(saved.get("duplicate")),
                            "preview_ready": bool(saved.get("preview_ready"))})
        return {"results": results, "total": len(md5s), "succeeded": succeeded,
                "failed": failed, "duplicates": duplicates}

    def candidate_list(self, *, kind: str = "", q: str = "", limit: int = 50, offset: int = 0) -> dict:
        if kind and kind not in ("prompt", "workflow"):
            raise CliError("bad_param", "候选类型只支持 prompt / workflow。")
        if not isinstance(q, str) or len(q) > 128:
            raise CliError("bad_param", "搜索词无效。")
        if type(limit) is not int or not 1 <= limit <= 120:
            raise CliError("bad_param", "每页数量必须是 1–120。")
        if type(offset) is not int or not 0 <= offset <= 1000000:
            raise CliError("bad_param", "分页偏移无效。")
        items, total = self.store.list_candidates(kind=kind, q=q, limit=limit, offset=offset,
                                                  blacklist=self._blacklist())
        names = self._group_names()
        for item in items:
            item["group_name"] = names.get(item.get("group_code") or "", item.get("group_code") or "")
        return {"items": items, "total": total, "offset": offset, "limit": limit}

    def candidate_detail(self, cid: int) -> dict:
        if type(cid) is not int or cid <= 0:
            raise CliError("bad_param", "候选编号无效。")
        item = self.store.candidate(cid)
        if not item or not self._visible_item(item):
            raise CliError("not_found", "候选不存在或已删除。")
        item["group_name"] = self._group_names().get(item.get("group_code") or "", item.get("group_code") or "")
        item["meta"] = {k: item.get("meta", {}).get(k) for k in
                        ("positive", "negative", "model", "groups", "sampler", "size", "source", "category",
                         "reason") if k in item.get("meta", {})}
        return item

    def candidate_import(self, kind: str, text: str) -> dict:
        if kind == "text":
            kind = "prompt"
        if kind not in ("prompt", "workflow"):
            raise CliError("bad_param", "kind 只支持 prompt / workflow / text。")
        if not isinstance(text, str) or "\x00" in text:
            raise CliError("bad_param", "内容无效。")
        if kind == "workflow":
            wf = textscan.classify_workflow_text(text)
            if wf is None:
                raise CliError("bad_param", "这段内容不是有效的 ComfyUI 工作流 JSON。")
            if wf.get("too_large"):
                raise CliError("bad_param", "工作流 JSON 超过 2 MiB 上限。")
            inserted, cid = self.store.add_candidate(
                "workflow", _sha256(wf["raw"]), wf["format"], wf["raw"], {"nodes": wf["nodes"]},
                title=textscan.workflow_title(wf["format"], wf["nodes"]),
            )
            return {"id": cid, "kind": "workflow", "duplicate": not inserted}
        body = text.strip()
        if not (textscan.MIN_PROMPT_CHARS <= len(body) <= textscan.MAX_PROMPT_CHARS):
            raise CliError("bad_param", "提示词正文长度必须在 8–16384 字符。")
        meta = None
        if integration._has("asset.inspect", integration.INTAKE):
            try:
                res = integration.inspect_text(body)
                if res.get("matched"):
                    meta = self._meta_from_inspect(res)
            except CliError:
                meta = None
        if meta is None:
            meta = {"positive": body, "negative": "", "model": "", "groups": [], "sampler": {}, "size": [],
                    "source": "text", "category": "手动导入"}
        inserted, cid = self.store.add_candidate(
            "prompt", _sha256(body), "text", body, meta, title=body[:60],
        )
        return {"id": cid, "kind": "prompt", "duplicate": not inserted}

    def candidate_delete(self, cid: int) -> dict:
        if type(cid) is not int or cid <= 0:
            raise CliError("bad_param", "候选编号无效。")
        item = self.store.candidate(cid)
        if not item or not self._visible_item(item):
            raise CliError("not_found", "候选不存在或已删除。")
        if not self.store.delete_candidate(cid):
            raise CliError("not_found", "候选不存在或已删除。")
        return {"id": cid, "deleted": True}

    def candidate_ingest(self, body: dict) -> dict:
        cid = body.get("id")
        if type(cid) is not int or cid <= 0:
            raise CliError("bad_param", "候选编号无效。")
        item = self.store.candidate(cid)
        if not item or not self._visible_item(item):
            raise CliError("not_found", "候选不存在或已删除。")
        if item.get("kind") != "prompt":
            raise CliError("bad_param", "只有提示词候选可以快捷入库；工作流暂不直接入库。")
        meta = item.get("meta") or {}
        fields = self._clean_contribute_fields(body, {
            "positive": meta.get("positive") or item.get("content") or "",
            "negative": meta.get("negative") or "", "model": meta.get("model") or "",
            "groups": meta.get("groups") or [], "sampler": meta.get("sampler") or {},
            "size": meta.get("size") or [],
        })
        payload = {**fields, "keep_original": False}
        saved = integration.contribute(payload)
        if isinstance(saved.get("id"), int):
            self.store.set_candidate_ingested(cid, saved["id"])
        return saved

    def extractor_libraries(self) -> dict:
        return integration.extractor_libraries()

    def save_to_extractor(self, body: dict) -> dict:
        cid = body.get("id")
        if type(cid) is not int or cid <= 0:
            raise CliError("bad_param", "候选编号无效。")
        library_id = body.get("library_id", "")
        if not isinstance(library_id, str) or len(library_id) > 200:
            raise CliError("bad_param", "抽取器库标识无效。")
        item = self.store.candidate(cid)
        if not item or not self._visible_item(item):
            raise CliError("not_found", "候选不存在或已删除。")
        if item.get("kind") != "prompt":
            raise CliError("bad_param", "只有提示词候选可以保存到抽取器。")
        return integration.save_to_extractor(item.get("content") or "", library_id)

    # ---- 一键跑图 ----
    def run_targets(self) -> dict:
        targets = integration.run_targets()
        ids = {t["id"] for t in targets}
        default = self.config.get("run_workflow") or ""
        if default not in ids:
            try:
                host_default = str(host_config.load().get("default_workflow") or "")
            except Exception:  # noqa: BLE001
                host_default = ""
            default = host_default if host_default in ids else ""
        return {"workflows": targets, "default_run_workflow": default,
                "run_available": integration._has("run.submit", integration.RUN)}

    def run_submit(self, body: dict) -> dict:
        md5 = body.get("md5")
        if not _is_md5(md5):
            raise CliError("bad_param", "图片标识无效。")
        item = self.store.image(md5)
        if not item or not self._visible_item(item):
            raise CliError("not_found", "图片不存在或已移入待删箱。")
        workflow = body.get("workflow")
        if not isinstance(workflow, str) or not workflow or not registry.valid_id(workflow):
            raise CliError("bad_param", "请选择已登记的工作流。")
        try:
            spec = registry.get(workflow)
        except CliError as exc:
            raise CliError("bad_param", exc.message) from None
        variant = registry.variant_id(spec, None) if registry.variants(spec) else None
        fields = {}
        for field in spec.get("fields") or []:
            if not isinstance(field, dict):
                continue
            key = field.get("key")
            if not isinstance(key, str) or not key or field.get("virtual"):
                continue
            if not registry.field_active(field, variant):
                continue
            fields[key] = field
        prompt_slot = spec.get("prompt_slot")
        pfield = prompt_slot if prompt_slot in fields else ("positive" if "positive" in fields else None)
        if not pfield:
            raise CliError("bad_param", "所选工作流没有可写的正向提示词字段。")
        meta = item.get("meta") or {}
        provided_negative = "negative" in body
        positive = body.get("positive", item.get("positive") or meta.get("positive") or "")
        negative = body.get("negative") if provided_negative else (item.get("negative") or meta.get("negative") or "")
        if not isinstance(positive, str) or len(positive) > 200_000:
            raise CliError("bad_param", "正向提示词无效或过长。")
        if not isinstance(negative, str) or len(negative) > 200_000:
            raise CliError("bad_param", "负向提示词无效或过长。")
        params = {pfield: positive}
        nfield = "negative" if "negative" in fields else None
        if nfield and (provided_negative or negative.strip()):
            params[nfield] = negative
        seed_mode = body.get("seed_mode", "keep")
        if seed_mode not in ("keep", "random", "none"):
            raise CliError("bad_param", "种子模式只支持 keep / random / none。")
        seed_fields = [key for key, field in fields.items() if field.get("type") == "seed"]
        if seed_mode != "none" and seed_fields:
            seed = None
            if seed_mode == "keep":
                raw_seed = (meta.get("sampler") or {}).get("seed") if isinstance(meta.get("sampler"), dict) else None
                if type(raw_seed) is int:
                    seed = raw_seed
            else:
                seed = secrets.randbelow(1 << 63)
            if seed is not None:
                for key in seed_fields:
                    params[key] = seed
        result = integration.submit_run(workflow, params)
        return result

    # ---- 群文件扫描与下载 ----
    def file_scan(self, body: dict) -> dict:
        group = body.get("group") or ""
        if not isinstance(group, str):
            raise CliError("bad_param", "群号无效。")
        groups = list(self.config.get("groups") or [])
        if group:
            selected = [g for g in groups if g["code"] == group]
            if not selected:
                raise CliError("bad_param", "所选群不在配置中。")
            groups = selected
        if not groups:
            raise CliError("bad_param", "请先在设置里添加至少一个 QQ 群。")
        with self._lock:
            if self._file_job and self._file_job.get("state") == "running":
                raise CliError("bad_param", "已有群文件扫描正在运行。")
            cancel = threading.Event()
            self._file_cancel = cancel
            self._file_job = {
                "state": "running", "started_at": int(time.time()), "ended_at": None,
                "groups_total": len(groups), "groups_done": 0, "group": group,
                "current": "", "current_group": "", "files": 0, "new": 0, "errors": [],
                "error": "", "cancelled": False,
            }
            thread = threading.Thread(target=self._run_file_scan, args=(groups, self.config, cancel),
                                      daemon=True, name="qqcollect-filescan")
            self._file_thread = thread
        self._log("开始扫描群文件：" + ("指定群 " + group if group else f"{len(groups)} 个群"))
        thread.start()
        return self.status()

    def _run_file_scan(self, groups: list[dict], cfg: dict, cancel: threading.Event) -> None:
        job = self._file_job
        total_files = total_new = 0
        try:
            for idx, group in enumerate(groups, 1):
                if cancel.is_set():
                    break
                self._update_file_job(current=group["name"], current_group=group["code"])
                self._log(f"扫描群文件：{group['name']}")
                base_files, base_new = total_files, total_new

                def progress(files, new, base_files=base_files, base_new=base_new):
                    self._update_file_job(files=base_files + files, new=base_new + new)

                try:
                    result = groupfiles.scan_group(cfg, self.store, group["code"], group["name"],
                                                   cancel=cancel, on_progress=progress)
                except groupfiles.GroupFileError as exc:
                    with self._lock:
                        if self._file_job is job:
                            job["errors"].append(f"{group['name']}：{str(exc)[:200]}")
                    self._log(f"群文件扫描失败（{group['name']}）：{str(exc)[:200]}")
                    continue
                total_files += result["files"]
                total_new += result["new"]
                self._update_file_job(groups_done=idx, files=total_files, new=total_new)
            with self._lock:
                if self._file_job is job:
                    if cancel.is_set():
                        job["state"] = "cancelled"
                        job["cancelled"] = True
                    else:
                        job["state"] = "done"
                    job["ended_at"] = int(time.time())
            self._log("群文件扫描结束：" + job["state"])
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                if self._file_job is job:
                    job["state"] = "error"
                    job["error"] = "内部错误：" + type(exc).__name__
                    job["ended_at"] = int(time.time())
            self._log("群文件扫描异常：" + type(exc).__name__)

    def _update_file_job(self, **values) -> None:
        with self._lock:
            if self._file_job is not None:
                self._file_job.update(values)

    def list_group_files(self, *, group="", q="", uploader="", ext="", min_size=None, max_size=None,
                         from_ms=None, to_ms=None, sort="latest", limit=50, offset=0, special=False) -> dict:
        if group and not _GROUP.fullmatch(group):
            raise CliError("bad_param", "群号无效。")
        if uploader and not _GROUP.fullmatch(uploader):
            raise CliError("bad_param", "上传者 QQ 无效。")
        if ext and not re.fullmatch(r"[A-Za-z0-9]{1,10}", ext):
            raise CliError("bad_param", "扩展名无效。")
        if not isinstance(q, str) or len(q) > 128:
            raise CliError("bad_param", "搜索词无效。")
        for label, value in (("最小大小", min_size), ("最大大小", max_size), ("起始时间", from_ms),
                             ("结束时间", to_ms)):
            if value is not None and (type(value) is not int or value < 0):
                raise CliError("bad_param", f"{label}无效。")
        if sort not in ("latest", "oldest", "name", "size", "uploader"):
            raise CliError("bad_param", "排序方式不支持。")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise CliError("bad_param", "每页数量必须是 1–200。")
        if type(offset) is not int or not 0 <= offset <= 1000000:
            raise CliError("bad_param", "分页偏移无效。")
        if type(special) is not bool:
            raise CliError("bad_param", "特别关心筛选必须是布尔值。")
        items, total = self.store.list_group_files(
            group=group, q=q, uploader=uploader, ext=ext,
            min_size=min_size or 0, max_size=max_size or 0,
            from_ms=from_ms or 0, to_ms=to_ms or 0, sort=sort, limit=limit, offset=offset,
            blacklist=self._blacklist(), starred=self._starred() if special else None,
        )
        return {"items": items, "total": total, "offset": offset, "limit": limit}

    def group_file_groups(self) -> dict:
        return {"groups": self.store.group_file_groups(blacklist=self._blacklist()),
                "files_job": self._file_job_snapshot(), "file_download_job": self._dl_job_snapshot()}

    def start_file_download(self, body: dict) -> dict:
        ids = body.get("ids")
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 20
                or any(type(v) is not int or v <= 0 for v in ids)):
            raise CliError("bad_param", "请选择 1–20 个群文件。")
        ids = list(dict.fromkeys(ids))
        known_total = 0
        for file_pk in ids:
            record = self.store.group_file(file_pk)
            if record and not self._visible_group_file(record):
                raise CliError("not_found", "群文件不存在或已隐藏。")
            if record:
                size = int(record.get("size") or 0)
                if size > groupfiles.MAX_GROUP_FILE_BYTES:
                    raise CliError("bad_param", "所选群文件超过单文件下载上限。")
                known_total += size
        if known_total > groupfiles.MAX_GROUP_DOWNLOAD_TOTAL:
            raise CliError("bad_param", "所选群文件总量超过单次下载上限。")
        with self._lock:
            if self._dl_job and self._dl_job.get("state") == "running":
                raise CliError("bad_param", "已有群文件下载任务正在运行。")
            cancel = threading.Event()
            self._dl_cancel = cancel
            self._dl_job = {
                "state": "running", "started_at": int(time.time()), "ended_at": None,
                "total": len(ids), "done": 0, "failed": 0, "skipped": 0, "current": "",
                "results": [], "error": "", "cancelled": False,
            }
            thread = threading.Thread(target=self._run_file_download, args=(ids, self.config, cancel),
                                      daemon=True, name="qqcollect-filedl")
            self._dl_thread = thread
        self._log(f"开始下载群文件：{len(ids)} 个")
        thread.start()
        return self.status()

    def cancel_file_jobs(self) -> dict:
        with self._lock:
            if self._file_cancel is not None:
                self._file_cancel.set()
            if self._dl_cancel is not None:
                self._dl_cancel.set()
        return self.status()

    def _visible_group_file(self, record: dict | None) -> bool:
        return bool(record) and not self._is_blacklisted(str(record.get("uploader_qq") or ""))

    def _run_file_download(self, ids: list[int], cfg: dict, cancel: threading.Event) -> None:
        job = self._dl_job
        dest_root = self.root / "group_files"
        done = failed = skipped = 0
        budget = groupfiles.MAX_GROUP_DOWNLOAD_TOTAL
        results: list[dict] = []
        try:
            for file_pk in ids:
                if cancel.is_set():
                    break
                record = self.store.group_file(file_pk)
                if not record or not self._visible_group_file(record):
                    failed += 1
                    results.append({"id": file_pk, "ok": False, "error": "群文件不在索引中或已隐藏。"})
                    self._update_dl_job(done=done, failed=failed, skipped=skipped)
                    continue
                size = int(record.get("size") or 0)
                if budget <= 0 or size > budget or size > groupfiles.MAX_GROUP_FILE_BYTES:
                    failed += 1
                    results.append({"id": file_pk, "ok": False, "error": "群文件超过单次或单文件下载上限。"})
                    self._update_dl_job(done=done, failed=failed, skipped=skipped, results=results[-20:])
                    continue
                self._update_dl_job(current=record["name"])
                try:
                    path = groupfiles.download_file(
                        cfg, self.store, record, dest_root, cancel=cancel,
                        max_bytes=min(groupfiles.MAX_GROUP_FILE_BYTES, budget))
                    done += 1
                    results.append({"id": file_pk, "ok": True, "path": path})
                    try:
                        actual = Path(path).stat().st_size
                    except OSError:
                        actual = size
                    budget -= max(0, int(actual))
                    self._log(f"群文件已下载：{record['name']}")
                except groupfiles.DownloadCancelled:
                    skipped += 1
                    results.append({"id": file_pk, "ok": False, "error": "已取消"})
                    break
                except groupfiles.GroupFileError as exc:
                    failed += 1
                    results.append({"id": file_pk, "ok": False, "error": str(exc)[:200]})
                    self._log(f"群文件下载失败（{record['name']}）：{str(exc)[:160]}")
                except Exception as exc:  # noqa: BLE001
                    failed += 1
                    results.append({"id": file_pk, "ok": False, "error": "内部错误：" + type(exc).__name__})
                self._update_dl_job(done=done, failed=failed, skipped=skipped,
                                    results=results[-20:])
            with self._lock:
                if self._dl_job is job:
                    job.update(done=done, failed=failed, skipped=skipped, results=results[-20:])
                    if cancel.is_set():
                        job["state"] = "cancelled"
                        job["cancelled"] = True
                    else:
                        job["state"] = "done"
                    job["ended_at"] = int(time.time())
            self._log(f"群文件下载结束：成功 {done}，失败 {failed}")
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                if self._dl_job is job:
                    job["state"] = "error"
                    job["error"] = "内部错误：" + type(exc).__name__
                    job["ended_at"] = int(time.time())
            self._log("群文件下载异常：" + type(exc).__name__)

    def _update_dl_job(self, **values) -> None:
        with self._lock:
            if self._dl_job is not None:
                self._dl_job.update(values)
