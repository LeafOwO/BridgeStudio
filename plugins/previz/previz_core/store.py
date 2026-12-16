"""插件状态存储：projects、library.json、ref_galleries.json（锁 + 原子写 + 路径安全）。"""
from __future__ import annotations

import contextlib
import datetime as _dt
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
from pathlib import Path

from agentbridge.filelock import FileLock
from agentbridge import pathsafe

from .errors import PrevizError

PROJECT_ID_RE = re.compile(r"^p_[0-9a-f]{12}$")
PROJECT_MAX = 2 * 1024 * 1024
MAX_PROJECTS = 200
LIBRARY_MAX = 2 * 1024 * 1024
REF_GALLERIES_MAX = 64 * 1024


def _now():
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _is_reparse(info) -> bool:
    attrs = getattr(info, "st_file_attributes", 0) or 0
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


class PrevizStore:
    def __init__(self, state_root: Path):
        self.root = Path(state_root)
        self.projects_dir = self.root / "projects"

    # ---------- 路径安全 ----------
    def _check_plain(self, path: Path, *, directory: bool | None = None, must_exist: bool = False):
        try:
            info = path.lstat()
        except FileNotFoundError:
            if must_exist:
                raise PrevizError("not_found", "状态文件不存在")
            return None
        except OSError as exc:
            raise PrevizError("path_denied", "状态路径不可访问") from exc
        if stat.S_ISLNK(info.st_mode) or _is_reparse(info):
            raise PrevizError("path_denied", "状态路径不允许符号链接/重解析点")
        if directory is True and not stat.S_ISDIR(info.st_mode):
            raise PrevizError("path_denied", "状态目录类型异常")
        if directory is False and not stat.S_ISREG(info.st_mode):
            raise PrevizError("path_denied", "状态文件类型异常")
        return info

    def _ensure_root(self):
        if self.root.exists():
            self._check_plain(self.root, directory=True)
        else:
            self.root.mkdir(parents=True, exist_ok=True)
            self._check_plain(self.root, directory=True)
        if self.projects_dir.exists():
            self._check_plain(self.projects_dir, directory=True)
        else:
            self.projects_dir.mkdir(parents=True, exist_ok=True)
            self._check_plain(self.projects_dir, directory=True)

    def _safe_path(self, name: str, *, in_projects: bool = False, must_exist: bool = False) -> Path:
        if in_projects:
            if not PROJECT_ID_RE.match(name):
                raise PrevizError("bad_param", "项目 ID 不合法")
            filename = f"{name}.json"
            expected_parent = self.projects_dir
        else:
            if name not in ("library.json", "ref_galleries.json", "library.lock", "refs.lock", "projects.lock"):
                raise PrevizError("path_denied", "不允许的状态文件名")
            filename = name
            expected_parent = self.root
        self._ensure_root()
        root_real = Path(os.path.realpath(str(self.root)))
        parent_real = Path(os.path.realpath(str(expected_parent)))
        raw = expected_parent / filename
        # 逐级检查（未解引用 lstat）
        self._check_plain(self.root, directory=True)
        self._check_plain(self.projects_dir, directory=True)
        self._check_plain(raw, directory=False, must_exist=must_exist)
        resolved = pathsafe.resolve_within(root_real, str(raw.relative_to(self.root)))
        if resolved is None:
            raise PrevizError("path_denied", "状态路径越界")
        resolved = Path(resolved)
        if resolved.parent != parent_real or resolved.name != filename:
            raise PrevizError("path_denied", "状态路径父目录异常")
        if must_exist and not resolved.is_file():
            raise PrevizError("not_found", "状态文件不存在")
        return resolved

    @contextlib.contextmanager
    def lock(self, name: str):
        self._ensure_root()
        lock_name = {"projects": "projects.lock", "library": "library.lock", "refs": "refs.lock"}[name]
        path = self._safe_path(lock_name, must_exist=False)
        try:
            lk = FileLock(path, timeout=15.0)
            with lk:
                yield
        except TimeoutError as exc:
            raise PrevizError("conflict", "状态文件正被占用，请稍后重试") from exc

    def _atomic_write(self, path: Path, data: dict, *, max_bytes: int):
        raw = (json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
        if len(raw) > max_bytes:
            raise PrevizError("too_large", "数据超过大小上限")
        try:
            fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=str(path.parent))
        except OSError as exc:
            raise PrevizError("storage_error", "无法写入状态临时文件") from exc
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except OSError as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise PrevizError("storage_error", "状态写入失败") from exc
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def _read_json(self, name: str, *, max_bytes: int, in_projects: bool = False, id_for_projects: str = ""):
        key = id_for_projects if in_projects else name
        path = self._safe_path(key, in_projects=in_projects, must_exist=True)
        try:
            st = path.stat()
            if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
                raise PrevizError("storage_error", "状态文件无效或超过上限")
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except PrevizError:
            raise
        except FileNotFoundError as exc:
            raise PrevizError("not_found", "状态文件不存在") from exc
        except Exception as exc:  # noqa: BLE001
            raise PrevizError("storage_error", "状态文件损坏或无法读取") from exc

    # ---------- projects ----------
    def _project_summary(self, pid: str, data: dict) -> dict:
        scene = data.get("scene") or {}
        objects = scene.get("objects") or []
        return {
            "id": data.get("id", pid),
            "name": data.get("name", ""),
            "created_at": data.get("created_at", ""),
            "updated_at": data.get("updated_at", ""),
            "object_count": len(objects) if isinstance(objects, list) else 0,
            "projection": scene.get("projA", ""),
        }

    def list_projects(self) -> list[dict]:
        self._ensure_root()
        rows = []
        try:
            entries = list(self.projects_dir.iterdir())
        except OSError as exc:
            raise PrevizError("storage_error", "项目目录不可读") from exc
        for p in entries:
            if p.suffix.lower() != ".json" or p.name.startswith("."):
                continue
            pid = p.stem
            if not PROJECT_ID_RE.match(pid):
                continue
            try:
                data = self._read_json("", max_bytes=PROJECT_MAX, in_projects=True, id_for_projects=pid)
                if isinstance(data, dict):
                    rows.append(self._project_summary(pid, data))
            except PrevizError:
                continue
        rows.sort(key=lambda r: (r.get("updated_at", ""), r.get("id", "")), reverse=True)
        return rows[:MAX_PROJECTS]

    def get_project(self, pid: str, validate=None, builtin=None) -> dict:
        if not isinstance(pid, str) or not PROJECT_ID_RE.match(pid):
            raise PrevizError("bad_param", "项目 ID 不合法")
        data = self._read_json("", max_bytes=PROJECT_MAX, in_projects=True, id_for_projects=pid)
        if not isinstance(data, dict):
            raise PrevizError("storage_error", "项目文件损坏")
        if validate is not None and builtin is not None:
            try:
                normalized, _warnings = validate({"schema_version": 4, "name": data.get("name", "导入工程"), "scene": data.get("scene", {})}, builtin)
            except PrevizError as exc:
                raise PrevizError("storage_error", "项目文件内容校验失败") from exc
            data = {**data, "schema_version": 4, "name": normalized["name"], "scene": normalized["scene"]}
        data["id"] = pid
        return data

    def save_project(self, name: str, scene: dict, pid: str | None = None, validate=None, builtin=None) -> dict:
        self._ensure_root()
        with self.lock("projects"):
            if pid is not None:
                if not isinstance(pid, str) or not PROJECT_ID_RE.match(pid):
                    raise PrevizError("bad_param", "项目 ID 不合法")
                path = self._safe_path(pid, in_projects=True, must_exist=True)
                try:
                    old = json.loads(path.read_text(encoding="utf-8-sig"))
                except Exception as exc:  # noqa: BLE001
                    raise PrevizError("storage_error", "原项目文件损坏") from exc
                created_at = old.get("created_at") or _now()
                created = False
            else:
                existing = {p.stem for p in self.projects_dir.iterdir() if p.suffix.lower() == ".json" and PROJECT_ID_RE.match(p.stem)}
                if len(existing) >= MAX_PROJECTS:
                    raise PrevizError("too_large", f"项目数量已达上限 {MAX_PROJECTS}")
                pid = "p_" + secrets.token_hex(6)
                created_at = _now()
                created = True
            payload = {
                "schema_version": 4,
                "id": pid,
                "name": name,
                "created_at": created_at,
                "updated_at": _now(),
                "scene": scene,
            }
            if validate is not None and builtin is not None:
                normalized, _w = validate({"schema_version": 4, "name": name, "scene": scene}, builtin)
                payload["name"] = normalized["name"]
                payload["scene"] = normalized["scene"]
            path = self._safe_path(pid, in_projects=True, must_exist=not created)
            self._atomic_write(path, payload, max_bytes=PROJECT_MAX)
            return {"summary": self._project_summary(pid, payload), "created": created, "project": payload}

    def delete_project(self, pid: str) -> dict:
        if not isinstance(pid, str) or not PROJECT_ID_RE.match(pid):
            raise PrevizError("bad_param", "项目 ID 不合法")
        with self.lock("projects"):
            path = self._safe_path(pid, in_projects=True, must_exist=True)
            try:
                path.unlink()
            except OSError as exc:
                raise PrevizError("storage_error", "删除项目失败") from exc
            return {"id": pid, "deleted": True}

    # ---------- library ----------
    def read_library(self):
        path = self._safe_path("library.json", must_exist=False)
        if not path.exists():
            return None
        return self._read_json("library.json", max_bytes=LIBRARY_MAX)

    def write_library(self, data: dict):
        path = self._safe_path("library.json", must_exist=False)
        self._atomic_write(path, data, max_bytes=LIBRARY_MAX)

    # ---------- ref galleries ----------
    def read_ref_galleries(self):
        path = self._safe_path("ref_galleries.json", must_exist=False)
        if not path.exists():
            return None
        return self._read_json("ref_galleries.json", max_bytes=REF_GALLERIES_MAX)

    def write_ref_galleries(self, data: dict):
        path = self._safe_path("ref_galleries.json", must_exist=False)
        self._atomic_write(path, data, max_bytes=REF_GALLERIES_MAX)
