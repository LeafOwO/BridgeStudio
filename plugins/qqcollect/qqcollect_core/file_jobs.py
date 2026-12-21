"""群文件任务的状态快照、调度、取消和恢复。"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

from agentbridge.filelock import FileLock
from agentbridge.output import CliError
from . import groupfiles, transfers

_GROUP = re.compile(r"^[1-9][0-9]{0,19}$")


class FileJobsMixin:
    def _init_file_jobs(self):
        self._file_job: dict | None = None
        self._file_cancel: threading.Event | None = None
        self._file_thread: threading.Thread | None = None
        self._dl_job: dict | None = None
        self._dl_cancel: threading.Event | None = None
        self._dl_thread: threading.Thread | None = None
        self._file_guard = FileLock(self.root / "files.lock", timeout=0.2, required=True)
        self._recovered_count = 0
        if self.store.db_path.exists():
            try:
                with self._file_guard:
                    self._recovered_count = len(transfers.recover(self.store, self.root / "group_files"))
            except (OSError, sqlite3.Error):
                self._log("群文件恢复暂缓，将在下次下载时核对。")
        if self._recovered_count:
            self._log(f"已恢复 {self._recovered_count} 个群文件的下载记录。")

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
            if self._retired:
                raise CliError("bad_param", "采集器已停止。")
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
        total_files = total_new = pages = directories = 0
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
                if result.get("partial") and not cancel.is_set():
                    notice = f"{group['name']}：目录不完整，已保留未扫描到的记录。"
                    with self._lock:
                        job["errors"].append(notice)
                    self._log(notice)
                pages += result["pages"]
                directories += result["directories"]
                self._update_file_job(groups_done=idx, files=total_files, new=total_new,
                                      pages=pages, directories=directories)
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
            if self._retired:
                raise CliError("bad_param", "采集器已停止。")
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
                    with self._file_guard:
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
