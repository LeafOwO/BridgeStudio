"""任务记忆：记录最近入队的任务参数，ComfyUI 意外关闭后可一键重跑未完成任务。

记录来源有两个：框架提交（ComfyClient.submit / 重抽成功时立即写入）和
ComfyUI 前端（后台轮询 /queue 发现新 prompt_id 时补录）。缓存写在框架目录
的 queue_cache/ 下，最多保留 100 条，超出时丢弃最早记录；框架启动时清空，
所以重启后的记忆只包含本次运行期间的任务。任务在 ComfyUI 历史中出现成功
记录后标记为 done；队列消失且没有历史记录的进行中任务标记为 lost，供一键重跑。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from .. import config
from ..filelock import FileLock
from ..output import CliError, E_COMFY_DOWN, E_COMFY_TIMEOUT

MAX_RECORDS = 100
MAX_PROMPT_BYTES = 4 * 1024 * 1024
MAX_CACHE_BYTES = 32 * 1024 * 1024
POLL_INTERVAL = 2.0
POLL_DOWN_INTERVAL = 3.0
MISSING_POLLS_TO_LOST = 2
MAX_HISTORY_CHECKS = 24
LOST_RECHECK_SECONDS = 30.0
CACHE_DIR_NAME = "queue_cache"

_STATUSES = {"queued", "running", "done", "error", "cancelled", "lost", "rerunning", "uncertain"}
_TERMINAL = {"done", "error", "cancelled"}
_UNFINISHED = {"queued", "running", "lost"}
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,200}")

_state_lock = threading.Lock()
_rerun_lock = threading.Lock()
_poll_lock = threading.Lock()
_stop = threading.Event()
_thread: threading.Thread | None = None
_last_error = ""
_last_ok = 0.0
_comfy_up = False


def enabled() -> bool:
    try:
        return bool(config.get("queue_memory_enabled", True))
    except Exception:
        return True


def cache_dir() -> Path:
    override = str(os.environ.get("AGENT_BRIDGE_QUEUE_CACHE") or "").strip()
    if override:
        return Path(override)
    return Path(config.data_root()) / CACHE_DIR_NAME


def _tasks_path() -> Path:
    return cache_dir() / "tasks.json"


def _lock_path() -> Path:
    return cache_dir() / "tasks.lock"


def _valid_id(value) -> bool:
    return isinstance(value, str) and _ID_RE.fullmatch(value) is not None


def require_id(value) -> str:
    if not _valid_id(value):
        raise CliError("bad_param", "请选择一个有效的任务 ID")
    return value


def _prompt_bytes(prompt) -> bytes | None:
    if not isinstance(prompt, dict) or not prompt:
        return None
    try:
        raw = json.dumps(prompt, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RuntimeError, RecursionError):
        return None
    if len(raw) > MAX_PROMPT_BYTES:
        return None
    return raw


def _prompt_preview(prompt: dict) -> str:
    """从 API 图里取一段最长的文本输入，作为列表里的提示词预览。"""
    best = ""
    best_score = 0
    if not isinstance(prompt, dict):
        return ""
    for node in list(prompt.values())[:256]:
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        cls = str(node.get("class_type") or "").lower()
        for key, val in list(inputs.items())[:64]:
            if not isinstance(val, str):
                continue
            text = " ".join(val.split())
            if not text or len(text) > 8000:
                continue
            score = 0
            low_key = str(key).lower()
            if low_key in ("text", "text_g", "text_l"):
                score = 3
            elif low_key == "prompt" or ("prompt" in cls and low_key in ("text", "value")):
                score = 3
            elif low_key.startswith("string") and ("string" in cls or "prompt" in cls):
                score = 2
            if score and (score > best_score or (score == best_score and len(text) > len(best))):
                best, best_score = text, score
    if len(best) > 180:
        return best[:179] + "…"
    return best


def _clean_task(item, now: float | None = None):
    if not isinstance(item, dict):
        return None
    pid = item.get("prompt_id")
    prompt = item.get("prompt")
    if not _valid_id(pid) or not isinstance(prompt, dict) or not prompt:
        return None
    task = dict(item)
    task["prompt_id"] = pid
    task["prompt"] = prompt
    status = item.get("status")
    task["status"] = status if status in _STATUSES else "queued"
    source = item.get("source")
    task["source"] = source if source in ("framework", "comfyui") else "comfyui"
    ts = now if now is not None else time.time()
    for key, default in (("created_at", ts), ("updated_at", ts)):
        value = item.get(key)
        task[key] = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default
    task["preview"] = item.get("preview") if isinstance(item.get("preview"), str) else _prompt_preview(prompt)
    task["seen_live"] = bool(item.get("seen_live"))
    try:
        task["missing_polls"] = max(0, int(item.get("missing_polls") or 0))
        task["run_count"] = max(1, int(item.get("run_count") or 1))
        task["output_count"] = max(0, int(item.get("output_count") or 0))
    except (TypeError, ValueError):
        task["missing_polls"], task["run_count"], task["output_count"] = 0, 1, 0
    prev = item.get("previous_prompt_ids")
    task["previous_prompt_ids"] = (
        [str(x) for x in prev if _valid_id(x)][-20:] if isinstance(prev, list) else []
    )
    outputs = item.get("outputs")
    cleaned = []
    if isinstance(outputs, list):
        for row in outputs[:32]:
            if not isinstance(row, dict):
                continue
            kept = {}
            for key in ("kind", "filename", "subfolder", "type", "node"):
                val = row.get(key)
                if isinstance(val, str) and len(val) <= 255:
                    kept[key] = val
            if kept:
                cleaned.append(kept)
    task["outputs"] = cleaned
    if isinstance(item.get("error"), str):
        task["error"] = item["error"][:300]
    else:
        task.pop("error", None)
    if isinstance(item.get("lost_at"), (int, float)) and not isinstance(item.get("lost_at"), bool):
        task["lost_at"] = float(item["lost_at"])
    else:
        task.pop("lost_at", None)
    if isinstance(item.get("lost_checked_at"), (int, float)) and not isinstance(item.get("lost_checked_at"), bool):
        task["lost_checked_at"] = float(item["lost_checked_at"])
    else:
        task.pop("lost_checked_at", None)
    if isinstance(item.get("rerun_claim"), dict):
        task["rerun_claim"] = item["rerun_claim"]
    else:
        task.pop("rerun_claim", None)
    return task


def _load_unlocked(path: Path) -> list[dict]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return []
    items = raw.get("tasks") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    out = []
    seen = set()
    for item in items[-MAX_RECORDS:]:
        task = _clean_task(item)
        if task is None or task["prompt_id"] in seen:
            continue
        if _prompt_bytes(task.get("prompt")) is None:
            continue
        seen.add(task["prompt_id"])
        out.append(task)
    return out


def _save_unlocked(tasks: list[dict]) -> None:
    directory = cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "tasks.json"
    tasks = tasks[-MAX_RECORDS:]
    while True:
        data = {"version": 1, "limit": MAX_RECORDS, "updated_at": time.time(), "tasks": tasks}
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        if len(raw) <= MAX_CACHE_BYTES or len(tasks) <= 1:
            break
        tasks = tasks[1:]
    fd, tmp = tempfile.mkstemp(prefix="tasks.json.", suffix=".tmp", dir=str(directory))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _file_lock() -> FileLock:
    directory = cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return FileLock(directory / "tasks.lock", timeout=5.0, required=True)


def _rerun_file_lock() -> FileLock:
    directory = cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return FileLock(directory / "rerun.lock", timeout=0.5, required=True)


def _note_error(exc: BaseException) -> None:
    global _last_error
    _last_error = f"{type(exc).__name__}"[:200]


def _load_tasks() -> list[dict]:
    try:
        with _file_lock():
            return _load_unlocked(_tasks_path())
    except Exception as exc:
        _note_error(exc)
        return []


def _new_task(prompt_id: str, prompt: dict, source: str, now: float) -> dict:
    return {
        "prompt_id": prompt_id,
        "status": "queued",
        "source": source,
        "created_at": now,
        "updated_at": now,
        "prompt": prompt,
        "preview": _prompt_preview(prompt),
        "seen_live": False,
        "missing_polls": 0,
        "run_count": 1,
        "previous_prompt_ids": [],
        "outputs": [],
        "output_count": 0,
    }


def _mutate_tasks(mutator) -> bool:
    """在文件锁内读-改-写；mutator 返回是否修改。异常向上抛给调用方决定吞不吞。"""
    with _file_lock():
        tasks = _load_unlocked(_tasks_path())
        changed = bool(mutator(tasks))
        if changed:
            tasks = tasks[-MAX_RECORDS:]
            _save_unlocked(tasks)
        return changed


def record_submission(prompt_id, prompt, *, source: str = "framework") -> bool:
    """记录一条由框架提交的任务。发生任何错误都不影响原提交结果。"""
    try:
        if not enabled() or not _valid_id(prompt_id):
            return False
        raw = _prompt_bytes(prompt)
        if raw is None:
            return False
        copied = json.loads(raw)
        now = time.time()

        def mutate(tasks):
            for task in tasks:
                if task.get("prompt_id") == prompt_id:
                    if source == "framework":
                        task["source"] = "framework"
                    task["updated_at"] = now
                    return True
            tasks.append(_new_task(prompt_id, copied, source, now))
            return True

        return _mutate_tasks(mutate)
    except Exception as exc:
        _note_error(exc)
        return False


def mark_cancelled(prompt_id) -> bool:
    """框架侧确认取消/移除后同步状态，避免被当成丢失任务重跑。"""
    if not enabled() or not _valid_id(prompt_id):
        return False
    now = time.time()

    def mutate(tasks):
        for task in tasks:
            if task.get("prompt_id") == prompt_id and task.get("status") not in _TERMINAL:
                task["status"] = "cancelled"
                task["error"] = "任务已取消"
                task["updated_at"] = now
                task["missing_polls"] = 0
                task.pop("lost_at", None)
                return True
        return False

    try:
        return _mutate_tasks(mutate)
    except Exception as exc:
        _note_error(exc)
        return False


def clear_cache() -> None:
    """清空本功能的缓存文件；只删 tasks.json 及其原子写临时文件。"""
    try:
        directory = cache_dir()
        directory.mkdir(parents=True, exist_ok=True)
        with _file_lock():
            for child in list(directory.iterdir()):
                try:
                    if child.is_symlink() or not child.is_file():
                        continue
                    name = child.name
                    if name == "tasks.json" or name.startswith("tasks.json.") or child.suffix == ".tmp":
                        child.unlink(missing_ok=True)
                except OSError:
                    pass
    except Exception as exc:
        _note_error(exc)


def _queue_live(qd) -> tuple[dict[str, str], list[tuple]]:
    live: dict[str, str] = {}
    entries: list[tuple] = []
    if not isinstance(qd, dict):
        return live, entries
    for key, state in (("queue_running", "running"), ("queue_pending", "queued")):
        rows = qd.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, (list, tuple)) or len(row) < 2 or not _valid_id(row[1]):
                continue
            pid = row[1]
            prompt = row[2] if len(row) > 2 and isinstance(row[2], dict) else None
            extra = row[3] if len(row) > 3 and isinstance(row[3], dict) else {}
            live[pid] = state
            entries.append((pid, state, prompt, extra))
    return live, entries


def _source_from_extra(extra: dict) -> str:
    cid = extra.get("client_id") if isinstance(extra, dict) else None
    try:
        from .. import comfy
        if isinstance(cid, str) and cid and cid == comfy.bridge_client_id():
            return "framework"
    except Exception:
        pass
    return "comfyui"


def _scrub_error(text) -> str:
    value = " ".join(str(text or "任务执行失败").split())[:300]
    value = re.sub(r"(?i)(?:[a-z]:[\/]|\\|file:)[^\s\"']*", "<hidden>", value)
    try:
        from ..plugins import safe_public
        value = str(safe_public({"error": value})["error"])
    except Exception:
        pass
    return value[:300]


def _terminal_from_history(client, pid: str):
    """返回 (found, state, fields)。仅接受明确的终态 status_str；网络错误向上抛。"""
    hist = client.history(pid)
    if not isinstance(hist, dict) or not hist:
        return False, None, None
    status = hist.get("status")
    if not isinstance(status, dict):
        return False, None, None
    raw = str(status.get("status_str") or "").strip().lower()
    if raw in ("success", "completed"):
        try:
            outputs = client.extract_outputs(hist, discover_files=False, include_preview=False)
        except Exception:
            outputs = []
        rows = []
        for row in outputs[:32]:
            if not isinstance(row, dict):
                continue
            kept = {}
            for key in ("kind", "filename", "subfolder", "type", "node"):
                val = row.get(key)
                if isinstance(val, str) and len(val) <= 255:
                    kept[key] = val
            if kept:
                rows.append(kept)
        return True, "done", {"outputs": rows, "output_count": len(outputs)}
    if raw == "error":
        state, detail = client.history_status(hist)
        if state == "cancelled":
            return True, "cancelled", {"error": "任务被中断"}
        return True, "error", {"error": _scrub_error(detail)}
    return False, None, None

def _apply_poll(new_records: list[dict], changes: dict[str, dict]) -> int:
    now = time.time()
    added = 0

    def mutate(tasks):
        nonlocal added
        by_id = {t["prompt_id"]: t for t in tasks}
        changed = False
        for rec in new_records:
            pid = rec["prompt_id"]
            if pid in by_id:
                continue
            if _prompt_bytes(rec.get("prompt")) is None:
                continue
            tasks.append(rec)
            by_id[pid] = rec
            added += 1
            changed = True
        for pid, fields in changes.items():
            rec = by_id.get(pid)
            if rec is None:
                continue
            if rec.get("status") in _TERMINAL and fields.get("status") != rec.get("status"):
                # 终态只允许同态更新（例如 done 后补 outputs），不因迟到的队列快照回退。
                if fields.get("status") in ("queued", "running", "lost"):
                    continue
            dirty = False
            for key, val in fields.items():
                if rec.get(key) != val:
                    rec[key] = val
                    dirty = True
            if fields.get("status") == "done":
                for key in ("error", "lost_at", "lost_checked_at", "rerun_claim"):
                    if key in rec:
                        rec.pop(key, None)
                        dirty = True
            if dirty:
                rec["updated_at"] = now
                changed = True
        return changed

    try:
        _mutate_tasks(mutate)
    except Exception as exc:
        _note_error(exc)
    return added


def _set_comfy(up: bool) -> None:
    global _comfy_up, _last_ok
    with _state_lock:
        _comfy_up = bool(up)
        if up:
            _last_ok = time.time()


def poll_once(client=None) -> dict:
    """同步一次 ComfyUI 队列与已记录任务的状态；网络异常只记录不抛出。"""
    if not enabled():
        return {"enabled": False, "comfy_up": False}
    own_client = client is None
    if own_client:
        from ..comfy import ComfyClient
        client = ComfyClient(timeout=4.0)
    try:
        try:
            qd = client.queue()
        except Exception as exc:
            _note_error(exc)
            _set_comfy(False)
            return {"enabled": True, "comfy_up": False, "error": "comfy_unavailable"}
        if (not isinstance(qd, dict) or not isinstance(qd.get("queue_running"), list)
                or not isinstance(qd.get("queue_pending"), list)):
            _note_error(ValueError("bad queue snapshot"))
            _set_comfy(False)
            return {"enabled": True, "comfy_up": False, "error": "comfy_unavailable"}
        live, entries = _queue_live(qd)
        snapshot = _load_tasks()
        by_id = {t["prompt_id"]: t for t in snapshot}
        now = time.time()
        new_records = []
        changes: dict[str, dict] = {}
        for pid, state, prompt, extra in entries:
            changes[pid] = {"status": state, "seen_live": True, "missing_polls": 0}
            if pid in by_id:
                continue
            if prompt is None or _prompt_bytes(prompt) is None:
                continue
            rec = _new_task(pid, prompt, _source_from_extra(extra), now)
            rec["status"] = state
            rec["seen_live"] = True
            new_records.append(rec)
            by_id[pid] = rec
        to_check = [t for t in snapshot
                    if t.get("status") in ("queued", "running") and t["prompt_id"] not in live]
        lost_due = [t for t in snapshot
                    if t.get("status") == "lost"
                    and now - float(t.get("lost_checked_at") or 0) >= LOST_RECHECK_SECONDS]
        checked = 0
        history_errors = 0
        for task in (to_check + lost_due)[:MAX_HISTORY_CHECKS]:
            pid = task["prompt_id"]
            checked += 1
            try:
                found, state, fields = _terminal_from_history(client, pid)
            except Exception as exc:
                _note_error(exc)
                history_errors += 1
                continue
            if found:
                update = dict(fields or {})
                update["status"] = state
                update["missing_polls"] = 0
                changes[pid] = update
            elif task.get("status") == "lost":
                changes[pid] = {"lost_checked_at": now}
            else:
                misses = int(task.get("missing_polls") or 0) + 1
                if misses >= MISSING_POLLS_TO_LOST:
                    changes[pid] = {"status": "lost", "missing_polls": misses,
                                    "lost_at": now, "lost_checked_at": now}
                else:
                    changes[pid] = {"missing_polls": misses}
        added = _apply_poll(new_records, changes)
        _set_comfy(True)
        counts: dict[str, int] = {}
        for task in _load_tasks():
            counts[task["status"]] = counts.get(task["status"], 0) + 1
        return {"enabled": True, "comfy_up": True, "added": added,
                "checked": checked, "history_errors": history_errors, "counts": counts}
    finally:
        if own_client:
            try:
                client.close()
            except Exception:
                pass

def _update_record(old_pid: str, fields: dict, remove=()) -> bool:
    now = time.time()
    def mutate(tasks):
        for rec in tasks:
            if rec.get("prompt_id") != old_pid:
                continue
            rec.update(fields)
            for key in remove:
                rec.pop(key, None)
            if "updated_at" not in fields:
                rec["updated_at"] = now
            if fields.get("status") == "done":
                rec.pop("error", None)
                rec.pop("lost_at", None)
            return True
        return False
    try:
        return _mutate_tasks(mutate)
    except Exception as exc:
        _note_error(exc)
        return False


def rerun_unfinished(prompt_id=None) -> dict:
    """把未完成任务按原参数重新提交给 ComfyUI；提交前持久化占位防重复。"""
    if not enabled():
        raise CliError("queue_memory_disabled", "任务记忆功能已关闭")
    if prompt_id is not None:
        require_id(prompt_id)
    if not _rerun_lock.acquire(blocking=False):
        raise CliError("busy", "已有重跑任务正在进行，请稍候重试")
    rerun_file = None
    poll_held = False
    try:
        try:
            rerun_file = _rerun_file_lock()
            rerun_file.acquire()
        except Exception:
            raise CliError("busy", "已有重跑任务正在进行，请稍候重试") from None
        if not _poll_lock.acquire(timeout=2.0):
            raise CliError("busy", "队列轮询正忙，请稍后重试")
        poll_held = True
        selected = None
        if prompt_id is not None:
            matches = [t for t in _load_tasks() if t.get("prompt_id") == prompt_id]
            if not matches:
                raise CliError("not_found", "任务记忆中没有这个任务")
            selected = matches[0]
        from ..comfy import ComfyClient
        client = ComfyClient(timeout=10.0)
        try:
            try:
                qd = client.queue()
            except Exception as exc:
                raise CliError(
                    E_COMFY_DOWN,
                    "ComfyUI 未运行或不可用，无法重跑未完成任务",
                    hint="请先启动 ComfyUI；任务记忆已保留。",
                ) from exc
            if (not isinstance(qd, dict) or not isinstance(qd.get("queue_running"), list)
                    or not isinstance(qd.get("queue_pending"), list)):
                raise CliError(E_COMFY_DOWN, "ComfyUI 队列响应异常，无法重跑未完成任务",
                               hint="任务记忆已保留，请稍后重试。")
            live, _entries = _queue_live(qd)
            tasks = [selected] if selected is not None else _load_tasks()
            reran = []
            failed = []
            skipped = 0
            for task in tasks:
                old_pid = task["prompt_id"]
                status = task.get("status")
                if status not in _UNFINISHED:
                    skipped += 1
                    continue
                if old_pid in live:
                    _update_record(old_pid, {"status": live[old_pid], "seen_live": True, "missing_polls": 0})
                    skipped += 1
                    continue
                try:
                    found, state, fields = _terminal_from_history(client, old_pid)
                except Exception:
                    failed.append({"prompt_id": old_pid, "code": "history_failed",
                                   "message": "历史记录读取失败，未提交"})
                    continue
                if found:
                    update = dict(fields or {})
                    update["status"] = state
                    update["missing_polls"] = 0
                    _update_record(old_pid, update)
                    skipped += 1
                    continue
                prompt = task.get("prompt")
                if not isinstance(prompt, dict) or not prompt:
                    failed.append({"prompt_id": old_pid, "code": "no_prompt",
                                   "message": "没有保存可重跑的提示词"})
                    continue
                claim = {"at": time.time(), "pid": os.getpid(), "tid": threading.get_ident()}
                if not _update_record(old_pid, {"status": "rerunning", "rerun_claim": claim}):
                    failed.append({"prompt_id": old_pid, "code": "claim_failed",
                                   "message": "无法写入重跑占位，未提交"})
                    continue
                try:
                    new_pid = client.submit(prompt, remember=False)
                except CliError as exc:
                    code = exc.code or "submit_failed"
                    rejected = False
                    if code == "comfy_http_error":
                        match = re.search(r"返回 (\d{3})", exc.message or "")
                        rejected = bool(match and match.group(1).startswith("4"))
                    if rejected:
                        _update_record(old_pid, {"status": "lost"}, remove=("rerun_claim",))
                        failed.append({"prompt_id": old_pid, "code": code,
                                       "message": "ComfyUI 拒绝了该任务"})
                        continue
                    _update_record(old_pid, {"status": "uncertain",
                                             "error": "重跑提交结果未确认，请刷新队列核对"},
                                   remove=("rerun_claim",))
                    failed.append({"prompt_id": old_pid, "code": "uncertain",
                                   "message": "提交结果未确认，请先核对队列，勿重复提交"})
                    if code in (E_COMFY_DOWN, E_COMFY_TIMEOUT):
                        break
                    continue
                except Exception:
                    _update_record(old_pid, {"status": "uncertain",
                                             "error": "重跑提交结果未确认，请刷新队列核对"},
                                   remove=("rerun_claim",))
                    failed.append({"prompt_id": old_pid, "code": "uncertain",
                                   "message": "提交结果未确认，请先核对队列，勿重复提交"})
                    continue
                now = time.time()
                prev = list(task.get("previous_prompt_ids") or [])
                prev.append(old_pid)
                prev = prev[-20:]
                fields = {
                    "prompt_id": new_pid,
                    "status": "queued",
                    "updated_at": now,
                    "seen_live": False,
                    "missing_polls": 0,
                    "run_count": max(1, int(task.get("run_count") or 1)) + 1,
                    "previous_prompt_ids": prev,
                    "outputs": [],
                    "output_count": 0,
                }
                if not _update_record(old_pid, fields,
                                      remove=("error", "lost_at", "lost_checked_at", "rerun_claim")):
                    failed.append({"prompt_id": old_pid, "new_prompt_id": new_pid,
                                   "code": "record_update_failed",
                                   "message": "已提交但任务记忆更新失败，请到任务中心核对"})
                    continue
                reran.append({"prompt_id": new_pid, "previous_prompt_id": old_pid})
            after = _load_tasks()
            unfinished = sum(1 for t in after if t.get("status") in _UNFINISHED)
            return {"total": len(tasks), "reran": reran, "skipped": skipped,
                    "failed": failed, "unfinished": unfinished}
        finally:
            try:
                client.close()
            except Exception:
                pass
    finally:
        if poll_held:
            _poll_lock.release()
        if rerun_file is not None:
            try:
                rerun_file.release()
            except Exception:
                pass
        _rerun_lock.release()

def _public_item(task: dict) -> dict:
    status = task.get("status") or "queued"
    item = {
        "prompt_id": task["prompt_id"],
        "status": status,
        "source": task.get("source") or "comfyui",
        "created_at": task.get("created_at"),
        "updated_at": task.get("updated_at"),
        "run_count": int(task.get("run_count") or 1),
        "preview": task.get("preview") or "",
        "has_prompt": bool(task.get("prompt")),
        "can_rerun": status in _UNFINISHED,
        "output_count": int(task.get("output_count") or 0),
    }
    prev = task.get("previous_prompt_ids")
    if isinstance(prev, list) and prev:
        item["previous_prompt_ids"] = prev[-5:]
    outputs = task.get("outputs")
    if isinstance(outputs, list) and outputs:
        item["outputs"] = outputs[:4]
    if isinstance(task.get("error"), str) and task["error"]:
        item["error"] = task["error"]
    try:
        from ..plugins import safe_public
        item = safe_public(item)
    except Exception:
        pass
    return item


def list_state() -> dict:
    if not enabled():
        return {"enabled": False, "limit": MAX_RECORDS, "count": 0, "unfinished": 0,
                "statuses": {}, "items": [], "watcher": watcher_status()}
    tasks = _load_tasks()
    counts: dict[str, int] = {}
    unfinished = 0
    for task in tasks:
        status = task.get("status") or "queued"
        counts[status] = counts.get(status, 0) + 1
        if status in _UNFINISHED:
            unfinished += 1
    return {
        "enabled": True,
        "limit": MAX_RECORDS,
        "count": len(tasks),
        "unfinished": unfinished,
        "statuses": counts,
        "items": [_public_item(task) for task in reversed(tasks)],
        "watcher": watcher_status(),
    }


def detail(prompt_id: str) -> dict:
    if not enabled():
        raise CliError("queue_memory_disabled", "任务记忆功能已关闭")
    require_id(prompt_id)
    task = next((t for t in _load_tasks() if t.get("prompt_id") == prompt_id), None)
    if task is None:
        raise CliError("not_found", "任务记忆中没有这个任务")
    from . import queue as queue_service
    data = queue_service._project(prompt_id, task.get("status") or "queued", "memory", task.get("prompt"))
    data["run_count"] = int(task.get("run_count") or 1)
    data["output_count"] = int(task.get("output_count") or 0)
    data["previous_prompt_ids"] = list(task.get("previous_prompt_ids") or [])
    return data


def watcher_status() -> dict:
    with _state_lock:
        thread = _thread
        return {
            "running": bool(thread is not None and thread.is_alive() and not _stop.is_set()),
            "comfy_up": bool(_comfy_up),
            "last_ok": _last_ok,
        }


def _loop(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        if not enabled():
            stop_event.wait(5.0)
            continue
        if not _poll_lock.acquire(blocking=False):
            stop_event.wait(0.5)
            continue
        delay = POLL_DOWN_INTERVAL
        try:
            info = poll_once()
            delay = POLL_INTERVAL if info.get("comfy_up") else POLL_DOWN_INTERVAL
        except Exception as exc:
            _note_error(exc)
        finally:
            _poll_lock.release()
        stop_event.wait(delay)


def start(*, clear: bool = True) -> bool:
    """启动后台轮询；框架启动时清空上次缓存。幂等，已运行则不重复清空。"""
    global _thread, _stop, _comfy_up, _last_ok
    with _state_lock:
        old_thread = _thread
        old_event = _stop
        running = bool(old_thread is not None and old_thread.is_alive() and not old_event.is_set())
    if running:
        return True
    if old_thread is not None and old_thread.is_alive():
        old_event.set()
        old_thread.join(timeout=2.0)
        if old_thread.is_alive():
            return False
    if clear:
        clear_cache()
    if not enabled():
        stop()
        return False
    with _state_lock:
        if _thread is not None and _thread.is_alive() and not _stop.is_set():
            return True
        event = threading.Event()
        _stop = event
        _comfy_up = False
        _last_ok = 0.0
        thread = threading.Thread(target=_loop, args=(event,), name="ab-queue-memory", daemon=True)
        _thread = thread
        thread.start()
        return True

def stop() -> None:
    global _thread
    with _state_lock:
        thread = _thread
        event = _stop
        _thread = None
    event.set()
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=1.5)
