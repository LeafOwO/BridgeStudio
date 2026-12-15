"""TerminalStore：零依赖领域存储。

数据根布局：

    manual/                         默认手动库（旧 manual-C*.txt 可平迁）
      library.json                  库身份（UUID 不随卷变）
      manual-C{start}-{end}.txt     手动卷（空行分隔）
      entries.jsonl                 含空行 / 超限条目
      slots.json
    libraries/imported/<uuid>/
      library.json
      entries.jsonl
      slots.json
    libraries/index.json            库目录（可重建）
    favorites.json
    settings.json
    submissions.jsonl               只有元数据，没有正文
    imports/registry.json
    backups/<id>/ROLLBACK.json
    .lock                           跨进程锁

所有写入：随机 tmp + flush + fsync + os.replace；索引按文件指纹失效。
"""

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

SCHEMA_VERSION = 1
MAX_PAGE = 200
DEFAULT_PAGE = 50
HISTORY_MAX_LINES = 5000
HISTORY_MAX_BYTES = 2 * 1024 * 1024
KEEP_BACKUPS = 10
MAX_PATH_CHARS = 500
MAX_PATH_DEPTH = 32

SETTING_KEYS = ("default_aspect", "default_workflow", "page_size", "slot_profile", "scan_dirs")
DEFAULT_SETTINGS = {
    "schema_version": SCHEMA_VERSION,
    "default_aspect": "",
    "default_workflow": "",
    "page_size": DEFAULT_PAGE,
    "slot_profile": "default",
    "scan_dirs": "",
}
HISTORY_KEYS = (
    "ts",
    "library_id",
    "entry_id",
    "workflow",
    "aspect",
    "prompt_id",
    "status",
    "error_code",
)

_VOLUME = re.compile(r"^manual-C(\d+)-(\d+)\.txt$")


def _now() -> int:
    return int(time.time())


def _safe_rel(base: Path, path: Path) -> Path:
    """确保 path 在 base 内（resolve 后比较）。"""
    try:
        resolved = path.resolve()
        base_r = base.resolve()
    except OSError as exc:
        raise TerminalCoreError(E_BAD_PARAM, f"路径不可用：{path}") from exc
    if resolved != base_r and base_r not in resolved.parents:
        raise TerminalCoreError(E_BAD_PARAM, f"路径越界：{path}")
    return resolved


def _page_limit(value: Any, default: int = DEFAULT_PAGE) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return max(1, min(MAX_PAGE, n))


def schema_version_of(data: Any) -> int | None:
    """解析 schema_version；缺省视为 0，非法类型返回 None。"""
    if not isinstance(data, dict):
        return None
    raw = data.get("schema_version")
    if raw is None:
        return 0
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return None


def validate_fs_path(
    raw: Any,
    *,
    max_chars: int = MAX_PATH_CHARS,
    max_depth: int = MAX_PATH_DEPTH,
) -> Path:
    """文件系统路径入参校验（路径导入 / 迁移 / 数据根）。

    - 空 / 含 NUL / 超过 `max_chars` → `BAD_PATH`；
    - 层级超过 `max_depth` → `LIMIT_EXCEEDED`。
    """
    text = str(raw or "").strip()
    if not text:
        raise TerminalCoreError(E_BAD_PATH, "路径不能为空")
    if "\x00" in text:
        raise TerminalCoreError(E_BAD_PATH, "路径含非法字符")
    if len(text) > max_chars:
        raise TerminalCoreError(E_BAD_PATH, f"路径过长（上限 {max_chars} 字符）")
    try:
        path = Path(text).expanduser()
        depth = len(path.parts)
    except (OSError, ValueError) as exc:
        raise TerminalCoreError(E_BAD_PATH, f"路径不合法：{text[:120]}") from exc
    if depth > max_depth:
        raise TerminalCoreError(E_LIMIT, f"目录层级过深（上限 {max_depth} 层）")
    return path


class TerminalStore:
    def __init__(
        self,
        root: str | Path,
        *,
        volume_size: int = 100,
        lock_timeout: float = 15.0,
        create: bool = True,
    ):
        self.root = Path(root)
        self.volume_size = max(1, int(volume_size))
        self._lock = FileLock(self.root / ".lock", timeout=lock_timeout)
        self._rlock = threading.RLock()
        self._cache: dict | None = None
        self._create = bool(create)
        self._ephemeral_manual_id: str | None = None
        # 目录只在需要时创建：不可写数据根仍要能构造 / 浏览（capabilities 200）
        if self._create:
            try:
                self._ensure_layout()
            except TerminalCoreError:
                pass

    def _ensure_layout(self) -> None:
        """建齐数据根布局；写路径入口显式调用（失败抛 WRITE_FAILED）。"""
        if not self._create:
            return
        ensure_dir(self.root)
        ensure_dir(self.manual_dir)
        ensure_dir(self.root / "libraries" / "imported")
        ensure_dir(self.root / "imports")
        ensure_dir(self.root / "backups")

    # ------------------------------------------------------------------ 基础
    @property
    def manual_dir(self) -> Path:
        return self.root / "manual"

    @property
    def index_path(self) -> Path:
        return self.root / "libraries" / "index.json"

    @property
    def settings_path(self) -> Path:
        return self.root / "settings.json"

    @property
    def favorites_path(self) -> Path:
        return self.root / "favorites.json"

    @property
    def history_path(self) -> Path:
        return self.root / "submissions.jsonl"

    @property
    def imports_path(self) -> Path:
        return self.root / "imports" / "registry.json"

    def limits(self) -> dict:
        return {
            "max_text": MAX_TEXT,
            "max_import_entries": MAX_IMPORT_ENTRIES,
            "max_import_bytes": MAX_IMPORT_BYTES,
            "max_page": MAX_PAGE,
            "default_page": DEFAULT_PAGE,
            "volume_size": self.volume_size,
        }

    def writable(self) -> bool:
        """数据根是否可写：根目录能落临时文件，且 manual 目录能建出来。"""
        if not write_probe(self.root):
            return False
        try:
            ensure_dir(self.manual_dir)
        except TerminalCoreError:
            return False
        return True

    # ------------------------------------------------------------------ 索引
    def _signature(self) -> tuple:
        items: list[tuple] = []
        manual = self.manual_dir
        if manual.is_dir():
            for fp in sorted(manual.glob("manual-C*.txt")):
                items.append(self._stat_tuple(fp))
            extra = manual / "entries.jsonl"
            if extra.exists():
                items.append(self._stat_tuple(extra))
        imported = self.root / "libraries" / "imported"
        if imported.is_dir():
            for d in sorted(imported.iterdir()):
                if not d.is_dir() or d.name.startswith("."):
                    continue
                fp = d / "entries.jsonl"
                if fp.exists():
                    items.append(self._stat_tuple(fp))
                else:
                    items.append(("missing-entries", d.name))
        return tuple(items)

    @staticmethod
    def _stat_tuple(fp: Path) -> tuple:
        try:
            st = fp.stat()
            return (fp.as_posix(), st.st_mtime_ns, st.st_size, getattr(st, "st_ino", 0))
        except OSError:
            return (fp.as_posix(), 0, 0, 0)

    def _index_corrupt(self, path: Path) -> Path:
        """把损坏文件复制到 backups/corrupt-*；只读根上备份失败不算错。"""
        dest = self.root / "backups" / f"corrupt-{_now()}-{path.name}"
        try:
            ensure_dir(self.root / "backups")
            shutil.copy2(path, dest)
        except (OSError, TerminalCoreError):
            pass
        return dest

    def _corrupt(self, path: Path, label: str) -> TerminalCoreError:
        dest = self._index_corrupt(path)
        return TerminalCoreError(E_DATA_CORRUPT, f"{label} 损坏，已备份到 {dest.name}")

    def _schema_guard(self, data: dict, path: Path, label: str) -> int:
        """统一 schema 校验：过新 → SCHEMA_UNSUPPORTED；非法 → 备份 + DATA_CORRUPT。"""
        version = schema_version_of(data)
        if version is None:
            dest = self._index_corrupt(path)
            raise TerminalCoreError(
                E_DATA_CORRUPT, f"{label} 的 schema_version 非法，已备份到 {dest.name}"
            )
        if version > SCHEMA_VERSION:
            raise TerminalCoreError(
                E_SCHEMA,
                f"{label} schema_version={version} 高于支持的 {SCHEMA_VERSION}",
            )
        return version

    def _try_write_json(self, path: Path, obj: Any) -> bool:
        """派生数据 / 身份自愈写：只读根上失败返回 False，不抛错。"""
        try:
            atomic_write_json(path, obj)
            return True
        except TerminalCoreError as exc:
            if exc.code == E_WRITE_FAILED:
                return False
            raise

    def _new_manual_id(self) -> str:
        """只读根上的手动库 id 只能留在内存里；同一实例内保持稳定。"""
        if self._ephemeral_manual_id is None:
            self._ephemeral_manual_id = new_library_id()
        return self._ephemeral_manual_id

    def _manual_has_data(self, directory: Path) -> bool:
        try:
            if not directory.is_dir():
                return False
            if (directory / "entries.jsonl").exists():
                return True
            return any(directory.glob("manual-C*.txt"))
        except OSError:
            return False

    def _library_meta_payload(self, lib: dict) -> dict:
        payload = {
            "schema_version": SCHEMA_VERSION,
            "id": str(lib["id"]),
            "name": str(lib.get("name") or lib["id"])[:120],
            "kind": str(lib.get("kind") or "imported"),
            "created_at": int(lib.get("created_at") or _now()),
        }
        digest = str(lib.get("source_digest") or "")
        if digest:
            payload["source_digest"] = digest
        return payload

    def _load_library_meta(self, directory: Path, fallback_kind: str = "imported") -> dict:
        """读库身份。损坏 → 备份 + DATA_CORRUPT；缺失不得静默换 id。"""
        fp = directory / "library.json"
        if not fp.exists():
            if fallback_kind == "manual":
                if self._manual_has_data(directory):
                    raise TerminalCoreError(
                        E_DATA_CORRUPT,
                        "manual/library.json 缺失且持久索引无记录，拒绝生成新 library id",
                    )
                lid = self._new_manual_id()
            else:
                lid = directory.name
                if not lid:
                    raise TerminalCoreError(E_DATA_CORRUPT, "导入库目录名缺失，无法确定库 id")
            return {
                "id": lid,
                "name": "手动录入" if fallback_kind == "manual" else f"导入库 {lid[:8]}",
                "kind": fallback_kind,
                "created_at": _now(),
                "source_digest": "",
            }
        try:
            data = read_json(fp, None)
        except (ValueError, OSError) as exc:
            dest = self._index_corrupt(fp)
            raise TerminalCoreError(
                E_DATA_CORRUPT, f"library.json 损坏，已备份到 {dest.name}"
            ) from exc
        if not isinstance(data, dict):
            raise self._corrupt(fp, "library.json")
        self._schema_guard(data, fp, "library.json")
        lid = str(data.get("id") or "").strip()
        if not lid:
            if fallback_kind == "imported" and directory.name:
                lid = directory.name
            else:
                raise self._corrupt(fp, "library.json（缺少 id）")
        try:
            created = int(data.get("created_at") or _now())
        except (TypeError, ValueError):
            created = _now()
        return {
            "id": lid,
            "name": str(data.get("name") or lid)[:120],
            "kind": str(data.get("kind") or fallback_kind),
            "created_at": created,
            "source_digest": str(data.get("source_digest") or ""),
        }

    def _rebuild_index(self) -> dict:
        """索引缺失 / 损坏时从各库目录重建（索引是派生数据）。

        只读根：身份与索引只存在内存里，目录建不出来也不抛错。
        """
        libs: list[dict] = []
        manual_dir = self.manual_dir
        manual_meta = self._load_library_meta(manual_dir, "manual")
        meta_fp = manual_dir / "library.json"
        if not meta_fp.exists():
            try:
                ensure_dir(manual_dir)
            except TerminalCoreError:
                pass
            else:
                self._try_write_json(meta_fp, {"schema_version": SCHEMA_VERSION, **manual_meta})
        libs.append(
            {
                **manual_meta,
                "storage": "volumes",
                "dir": "manual",
                "source_digest": manual_meta.get("source_digest", ""),
            }
        )

        imported = self.root / "libraries" / "imported"
        try:
            ensure_dir(imported)
        except TerminalCoreError:
            pass
        if imported.is_dir():
            for d in sorted(imported.iterdir()):
                if not d.is_dir() or d.name.startswith("."):
                    continue
                if not (d / "entries.jsonl").exists():
                    continue
                meta = self._load_library_meta(d, "imported")
                lib_json = d / "library.json"
                if not lib_json.exists():
                    self._try_write_json(lib_json, {"schema_version": SCHEMA_VERSION, **meta})
                libs.append(
                    {
                        **meta,
                        "storage": "jsonl",
                        "dir": f"libraries/imported/{d.name}",
                        "source_digest": meta.get("source_digest", ""),
                    }
                )
        return {"schema_version": SCHEMA_VERSION, "libraries": libs}

    def _heal_library_metas(self, data: dict) -> None:
        """索引里已经有 id 但 library.json 被删：用索引内容把身份写回去。"""
        for lib in data.get("libraries") or []:
            if not isinstance(lib, dict) or not lib.get("id") or not lib.get("dir"):
                continue
            try:
                directory = self._library_dir(lib)
            except TerminalCoreError:
                continue
            if not directory.is_dir():
                continue
            fp = directory / "library.json"
            if fp.exists():
                continue
            self._try_write_json(fp, self._library_meta_payload(lib))

    def _validate_library_meta_files(self, data: dict) -> None:
        """索引存在时也要校验每个 library.json：损坏/非法先备份再报错。"""
        for lib in data.get("libraries") or []:
            if not isinstance(lib, dict) or not lib.get("id") or not lib.get("dir"):
                continue
            try:
                directory = self._library_dir(lib)
            except TerminalCoreError:
                continue
            fp = directory / "library.json"
            if not fp.exists():
                continue
            try:
                meta = read_json(fp, None)
            except (ValueError, OSError) as exc:
                dest = self._index_corrupt(fp)
                raise TerminalCoreError(
                    E_DATA_CORRUPT, f"library.json 损坏，已备份到 {dest.name}"
                ) from exc
            if not isinstance(meta, dict):
                raise self._corrupt(fp, "library.json")
            self._schema_guard(meta, fp, "library.json")
            meta_id = str(meta.get("id") or "").strip()
            if meta_id and meta_id != str(lib["id"]):
                dest = self._index_corrupt(fp)
                raise TerminalCoreError(
                    E_DATA_CORRUPT,
                    f"library.json 的 id 与索引不一致（已备份到 {dest.name}）："
                    f"{meta_id} != {lib['id']}",
                )

    def _read_index_strict(self) -> dict:
        fp = self.index_path
        if not fp.exists():
            data = self._rebuild_index()
            self._try_write_index(data)
            self._heal_library_metas(data)
            return data
        try:
            data = read_json(fp, None)
        except (ValueError, OSError):
            self._index_corrupt(fp)
            data = self._rebuild_index()
            self._try_write_index(data)
            self._heal_library_metas(data)
            return data
        if not isinstance(data, dict):
            self._index_corrupt(fp)
            data = self._rebuild_index()
            self._try_write_index(data)
            self._heal_library_metas(data)
            return data
        # 先判版本、再判结构：999 的索引无论长什么样都只能被拒绝，不能被重写成 1
        self._schema_guard(data, fp, "libraries/index.json")
        if not isinstance(data.get("libraries"), list):
            if "schema_version" in data:
                # 声称是已知版本却不是 v1 结构（如键名换成 collections）：备份后拒绝
                raise self._corrupt(fp, "libraries/index.json（结构不是 v1）")
            self._index_corrupt(fp)
            data = self._rebuild_index()
            self._try_write_index(data)
            self._heal_library_metas(data)
            return data
        self._validate_library_meta_files(data)
        # 保证手动库存在（缺失时只从持久索引补，不新造 id）
        if not any(
            isinstance(lib, dict) and lib.get("kind") == "manual" for lib in data["libraries"]
        ):
            data["libraries"].append(
                {
                    **self._load_library_meta(self.manual_dir, "manual"),
                    "storage": "volumes",
                    "dir": "manual",
                    "source_digest": "",
                }
            )
            self._try_write_index(data)
        self._heal_library_metas(data)
        return data

    def _assert_index_not_downgrade(self) -> None:
        """磁盘索引版本高于当前版本时，禁止任何写回（999 不得被重写成 1）。"""
        fp = self.index_path
        if not fp.exists():
            return
        try:
            on_disk = read_json(fp, None)
        except (ValueError, OSError):
            return
        if not isinstance(on_disk, dict):
            return
        version = schema_version_of(on_disk)
        if version is not None and version > SCHEMA_VERSION:
            raise TerminalCoreError(
                E_SCHEMA,
                f"libraries/index.json schema_version={version} 高于支持的 "
                f"{SCHEMA_VERSION}，拒绝写入",
            )

    def _try_write_index(self, data: dict) -> None:
        self._assert_index_not_downgrade()
        payload = dict(data)
        payload["schema_version"] = SCHEMA_VERSION
        self._try_write_json(self.index_path, payload)

    def _write_index(self, data: dict) -> None:
        self._assert_index_not_downgrade()
        data["schema_version"] = SCHEMA_VERSION
        atomic_write_json(self.index_path, data)

    def _library_dir(self, lib: dict) -> Path:
        rel = str(lib.get("dir") or "")
        if not rel:
            raise TerminalCoreError(E_DATA_CORRUPT, "库目录缺失")
        return _safe_rel(self.root, self.root / rel)

    @staticmethod
    def _entries_file(lib: dict) -> Path:
        return Path(str(lib.get("dir"))) / "entries.jsonl"

    @staticmethod
    def _volume_files(directory: Path) -> list[tuple[int, int, Path]]:
        """按 (start, end) 数值排序的卷列表（`C10-19` 不得排在 `C2-9` 前）。"""
        out: list[tuple[int, int, Path]] = []
        try:
            candidates = list(directory.glob("manual-C*.txt"))
        except OSError:
            return out
        for fp in candidates:
            m = _VOLUME.match(fp.name)
            if m:
                out.append((int(m.group(1)), int(m.group(2)), fp))
        out.sort(key=lambda item: (item[0], item[1], item[2].name))
        return out

    def _scan_library(self, lib: dict) -> tuple[list[dict], dict[str, dict]]:
        """返回 (entries 元数据, id→entry)。正文不常驻，只记录定位信息。"""
        directory = self._library_dir(lib)
        entries: list[dict] = []
        by_id: dict[str, dict] = {}
        seq = 0

        def add(body: str, loc: dict, added_at: int) -> None:
            nonlocal seq
            if not body:
                return
            eid = entry_id(lib["id"], body)
            if eid in by_id:
                return  # 重复正文默认跳过
            seq += 1
            meta = {
                "id": eid,
                "library_id": lib["id"],
                "seq": seq,
                "length": len(body),
                "added_at": int(added_at or 0),
                "loc": loc,
            }
            entries.append(meta)
            by_id[eid] = meta

        if lib.get("storage") == "volumes":
            for _start, _end, fp in self._volume_files(directory):
                try:
                    st = fp.stat()
                    raw = fp.read_text(encoding="utf-8-sig")
                except (OSError, UnicodeDecodeError) as exc:
                    self._index_corrupt(fp)
                    raise TerminalCoreError(E_DATA_CORRUPT, f"手动卷读取失败：{fp.name}：{exc}") from exc
                for idx, block in enumerate(re.split(r"\n[^\S\n]*\n", raw)):
                    body = prepare_body(block)
                    add(body, {"type": "volume", "file": fp.name, "block": idx}, int(st.st_mtime))
            extra = directory / "entries.jsonl"
            if extra.exists():
                self._scan_jsonl(extra, add)
        else:
            fp = directory / "entries.jsonl"
            if fp.exists():
                self._scan_jsonl(fp, add)
        return entries, by_id

    def _scan_jsonl_line(self, line: str, lineno: int, add, *, torn_ok: bool, fp: Path) -> None:
        text = line.strip()
        if not text:
            return
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            if torn_ok:
                # 崩溃留下的半行：读路径直接忽略，只读根上也能继续浏览
                return
            self._index_corrupt(fp)
            raise TerminalCoreError(E_DATA_CORRUPT, f"JSONL 损坏：{fp.name} 第 {lineno} 行")
        if isinstance(obj, str):
            body, ts = obj, 0
        elif isinstance(obj, dict):
            try:
                ts = int(obj.get("added_at") or 0)
            except (TypeError, ValueError):
                ts = 0
            body = obj.get("text")
        else:
            return
        if isinstance(body, str):
            add(prepare_body(body), {"type": "jsonl", "file": fp.name, "line": lineno - 1}, ts)

    def _scan_jsonl(self, fp: Path, add) -> None:
        """逐行读；只有**末尾没有换行**的残行允许解析失败（M4 崩溃残留）。"""
        try:
            with open(fp, "r", encoding="utf-8-sig") as fh:
                pending: str | None = None
                pending_no = 0
                for lineno, line in enumerate(fh, 1):
                    if pending is not None:
                        self._scan_jsonl_line(pending, pending_no, add, torn_ok=False, fp=fp)
                    pending = line
                    pending_no = lineno
                if pending is not None:
                    torn = not pending.endswith("\n")
                    self._scan_jsonl_line(pending, pending_no, add, torn_ok=torn, fp=fp)
        except (OSError, UnicodeDecodeError) as exc:
            self._index_corrupt(fp)
            raise TerminalCoreError(E_DATA_CORRUPT, f"JSONL 读取失败：{fp.name}：{exc}") from exc

    def _ensure_index(self) -> dict:
        sig = self._signature()
        # 快路径只拿内存锁；释放后再拿跨进程锁，避免与写路径形成
        # “RLock → FileLock / FileLock → RLock” 的反向等待。
        with self._rlock:
            cache = self._cache
            if cache is not None and cache.get("sig") == sig:
                return cache
        with self._lock:
            with self._rlock:
                sig2 = self._signature()
                cache = self._cache
                if cache is not None and cache.get("sig") == sig2:
                    return cache
                data = self._read_index_strict()
                libs: dict[str, dict] = {}
                for lib in data["libraries"]:
                    if not isinstance(lib, dict) or not lib.get("id"):
                        continue
                    entries, by_id = self._scan_library(lib)
                    lib["count"] = len(entries)
                    libs[lib["id"]] = {"meta": lib, "entries": entries, "by_id": by_id}
                self._cache = {"sig": sig2, "libraries": libs, "raw": data}
                return self._cache

    def _invalidate(self) -> None:
        with self._rlock:
            self._cache = None

    def _resolve_library(self, cache: dict, library_id: str | None) -> dict:
        libs = cache["libraries"]
        if library_id:
            lib = libs.get(str(library_id))
            if lib is None:
                raise TerminalCoreError(E_LIBRARY_NOT_FOUND, f"库不存在：{library_id}")
            return lib["meta"]
        manual = [x["meta"] for x in libs.values() if x["meta"].get("kind") == "manual"]
        if not manual:
            raise TerminalCoreError(E_LIBRARY_NOT_FOUND, "默认手动库不存在")
        return sorted(manual, key=lambda x: (x.get("created_at", 0), x["id"]))[0]

    # ------------------------------------------------------------------ 库
    def list_libraries(self) -> list[dict]:
        cache = self._ensure_index()
        out = []
        for item in cache["libraries"].values():
            meta = item["meta"]
            out.append(
                {
                    "id": meta["id"],
                    "name": meta.get("name") or meta["id"],
                    "kind": meta.get("kind") or "imported",
                    "created_at": int(meta.get("created_at") or 0),
                    "count": len(item["entries"]),
                    "storage": meta.get("storage") or ("volumes" if meta.get("kind") == "manual" else "jsonl"),
                }
            )
        out.sort(key=lambda x: (x["kind"] != "manual", x["created_at"], x["id"]))
        return out

    def create_library(self, name: str, kind: str = "imported") -> dict:
        name = (name or "").strip()[:120]
        if not name:
            raise TerminalCoreError(E_BAD_PARAM, "库名称不能为空")
        with self._lock:
            self._ensure_layout()
            cache = self._ensure_index()
            lib_id = new_library_id()
            rel = f"libraries/imported/{lib_id}"
            directory = _safe_rel(self.root, self.root / rel)
            ensure_dir(directory)
            meta = {"id": lib_id, "name": name, "kind": kind, "created_at": _now()}
            atomic_write_json(directory / "library.json", {"schema_version": SCHEMA_VERSION, **meta})
            atomic_write_text(directory / "entries.jsonl", "")
            cache["raw"]["libraries"].append(
                {**meta, "storage": "jsonl", "dir": rel, "source_digest": "", "count": 0}
            )
            self._write_index(cache["raw"])
            self._invalidate()
        return {"id": lib_id, "name": name, "kind": kind, "count": 0}

    # ------------------------------------------------------------------ 条目
    def _filtered_entries(self, item: dict, favs: set[str], favorite=None, query=None) -> list[dict]:
        rows = item["entries"]
        if favorite is not None:
            rows = [r for r in rows if (r["id"] in favs) == bool(favorite)]
        if not query:
            return rows
        needle = normalize_text(str(query))
        if not needle:
            return rows
        lib = item["meta"]
        directory = self._library_dir(lib)
        matched_ids: set[str] = set()
        by_jsonl: dict[str, dict[int, list[dict]]] = {}
        by_volume: dict[str, dict[int, list[dict]]] = {}
        fallback: list[dict] = []
        for row in rows:
            loc = row.get("loc") or {}
            kind, file = loc.get("type"), str(loc.get("file") or "")
            try:
                index = int(loc.get("line") if kind == "jsonl" else loc.get("block"))
            except (TypeError, ValueError):
                index = -1
            if kind == "jsonl" and file and index >= 0:
                by_jsonl.setdefault(file, {}).setdefault(index, []).append(row)
            elif kind == "volume" and file and index >= 0:
                by_volume.setdefault(file, {}).setdefault(index, []).append(row)
            else:
                fallback.append(row)
        # JSONL：每个文件只顺序读一遍，不再对每条记录从第 0 行重开。
        for name, needed in by_jsonl.items():
            fp = directory / name
            try:
                found: dict[int, bool] = {}
                with open(fp, "r", encoding="utf-8-sig") as fh:
                    for lineno, line in enumerate(fh):
                        targets = needed.get(lineno)
                        if targets is None:
                            continue
                        if not line.strip():
                            found[lineno] = False
                            continue
                        obj = json.loads(line)
                        body = obj if isinstance(obj, str) else obj.get("text")
                        found[lineno] = (isinstance(body, str) and
                                         needle in normalize_text(prepare_body(body)))
                for index, group in needed.items():
                    hit = found.get(index)
                    if hit:
                        matched_ids.update(row["id"] for row in group)
                    elif hit is None:
                        fallback.extend(group)
            except (OSError, ValueError, IndexError, json.JSONDecodeError):
                fallback.extend(row for group in needed.values() for row in group)
        # 手动卷：每个文件只读一次并切块，按块号核对命中。
        for name, needed in by_volume.items():
            fp = directory / name
            try:
                blocks = re.split(r"\n[^\S\n]*\n", fp.read_text(encoding="utf-8-sig"))
                for index, group in needed.items():
                    if 0 <= index < len(blocks):
                        body = prepare_body(blocks[index])
                        if needle in normalize_text(body):
                            matched_ids.update(row["id"] for row in group)
                    # 越界块与旧实现一样跳过
            except (OSError, UnicodeDecodeError):
                fallback.extend(row for group in needed.values() for row in group)
        for row in fallback:
            try:
                body = self._read_body(item, row)
            except TerminalCoreError:
                continue
            if needle in normalize_text(body):
                matched_ids.add(row["id"])
        return [row for row in rows if row["id"] in matched_ids]

    def list_entries(
        self,
        library_id: str | None = None,
        *,
        cursor: int | str | None = None,
        limit: int | None = None,
        favorite: bool | None = None,
        query: str | None = None,
    ) -> dict:
        cache = self._ensure_index()
        lib = self._resolve_library(cache, library_id)
        item = cache["libraries"][lib["id"]]
        favs = self._favorites_set()
        rows = self._filtered_entries(item, favs, favorite, query)

        total = len(rows)
        try:
            offset = max(0, int(cursor or 0))
        except (TypeError, ValueError):
            offset = 0
        if limit is None:
            limit = self.get_settings().get("page_size") or DEFAULT_PAGE
        limit = _page_limit(limit)
        page = rows[offset : offset + limit]
        next_cursor = offset + limit if offset + limit < total else None

        items = [
            {
                "id": r["id"],
                "library_id": lib["id"],
                "library_name": str(lib.get("name") or lib["id"]),
                "seq": r["seq"],
                "length": r["length"],
                "added_at": r["added_at"],
                "favorite": r["id"] in favs,
            }
            for r in page
        ]
        return {
            "library_id": lib["id"],
            "library_ids": [lib["id"]],
            "libraries": [{
                "id": lib["id"],
                "name": str(lib.get("name") or lib["id"]),
                "total": total,
            }],
            "total": total,
            "cursor": offset,
            "limit": limit,
            "next_cursor": next_cursor,
            "items": items,
        }

    def list_entries_multi(
        self,
        library_ids,
        *,
        cursor: int | str | None = None,
        limit: int | None = None,
        favorite: bool | None = None,
        query: str | None = None,
    ) -> dict:
        """多个库按请求顺序合并分页；条目保留自己的 library_id/library_name。"""
        ids: list[str] = []
        for raw in library_ids or []:
            text = str(raw or "").strip()
            if text and text not in ids:
                ids.append(text)
        if not ids:
            raise TerminalCoreError(E_BAD_PARAM, "至少选一个库")
        cache = self._ensure_index()
        favs = self._favorites_set()
        merged: list[tuple[dict, dict]] = []
        libraries = []
        for lib_id in ids:
            lib = self._resolve_library(cache, lib_id)
            item = cache["libraries"][lib["id"]]
            rows = self._filtered_entries(item, favs, favorite, query)
            libraries.append({
                "id": lib["id"],
                "name": str(lib.get("name") or lib["id"]),
                "total": len(rows),
            })
            merged.extend((lib, row) for row in rows)

        total = len(merged)
        try:
            offset = max(0, int(cursor or 0))
        except (TypeError, ValueError):
            offset = 0
        if limit is None:
            limit = self.get_settings().get("page_size") or DEFAULT_PAGE
        limit = _page_limit(limit)
        page = merged[offset : offset + limit]
        next_cursor = offset + limit if offset + limit < total else None
        items = [
            {
                "id": r["id"],
                "library_id": lib["id"],
                "library_name": str(lib.get("name") or lib["id"]),
                "seq": r["seq"],
                "length": r["length"],
                "added_at": r["added_at"],
                "favorite": r["id"] in favs,
            }
            for lib, r in page
        ]
        return {
            "library_id": ids[0],
            "library_ids": ids,
            "libraries": libraries,
            "total": total,
            "cursor": offset,
            "limit": limit,
            "next_cursor": next_cursor,
            "items": items,
        }

    def _read_body(self, item: dict, row: dict) -> str:
        lib = item["meta"]
        directory = self._library_dir(lib)
        loc = row.get("loc") or {}
        try:
            if loc.get("type") == "volume":
                fp = directory / str(loc.get("file"))
                raw = fp.read_text(encoding="utf-8-sig")
                blocks = re.split(r"\n[^\S\n]*\n", raw)
                idx = int(loc.get("block") or 0)
                if idx >= len(blocks):
                    raise IndexError(idx)
                return prepare_body(blocks[idx])
            if loc.get("type") == "jsonl":
                fp = directory / str(loc.get("file"))
                target = int(loc.get("line") or 0)
                with open(fp, "r", encoding="utf-8-sig") as fh:
                    for lineno, line in enumerate(fh):
                        if lineno != target:
                            continue
                        line = line.strip()
                        if not line:
                            break
                        obj = json.loads(line)
                        body = obj if isinstance(obj, str) else obj.get("text")
                        if isinstance(body, str):
                            return prepare_body(body)
                        break
        except (OSError, ValueError, IndexError, json.JSONDecodeError):
            pass
        # 文件被外部改动：指纹本会失效，这里再给一次机会
        self._invalidate()
        cache = self._ensure_index()
        fresh = cache["libraries"].get(lib["id"])
        if fresh and row["id"] in fresh["by_id"]:
            new_row = fresh["by_id"][row["id"]]
            if new_row is not row:
                return self._read_body(fresh, new_row)
        raise TerminalCoreError(E_ENTRY_NOT_FOUND, f"条目不存在：{row['id']}")

    def get_entry(self, library_id: str | None, entry_id_value: str) -> dict:
        if not entry_id_value:
            raise TerminalCoreError(E_BAD_PARAM, "缺少 entry id")
        cache = self._ensure_index()
        lib = self._resolve_library(cache, library_id)
        item = cache["libraries"][lib["id"]]
        row = item["by_id"].get(str(entry_id_value))
        if row is None:
            raise TerminalCoreError(E_ENTRY_NOT_FOUND, "条目不属于该库或不存在")
        body = self._read_body(item, row)
        # 完整性：正文重算 id 必须相等
        if entry_id(lib["id"], body) != row["id"]:
            raise TerminalCoreError(E_DATA_CORRUPT, "条目正文与索引不一致")
        return {
            "id": row["id"],
            "library_id": lib["id"],
            "seq": row["seq"],
            "length": row["length"],
            "added_at": row["added_at"],
            "text": body,
        }

    # ------------------------------------------------------------------ 手动卷（旧接口兼容）
    def manual_volumes(self) -> list[dict]:
        """旧 `/manual/list` 用：每个 manual-C*.txt 的区间与条目数（按数值区间排序）。"""
        out: list[dict] = []
        directory = self.manual_dir
        if not directory.is_dir():
            return out
        for start, end, fp in self._volume_files(directory):
            try:
                raw = fp.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError):
                continue
            blocks = [b for b in re.split(r"\n[^\S\n]*\n", raw) if b.strip()]
            out.append({"range": f"C{start}-{end}", "file": fp.name, "count": len(blocks)})
        return out

    def manual_volume_items(self, range_name: str) -> list[str]:
        if not re.match(r"^C\d+-\d+$", str(range_name or "")):
            raise TerminalCoreError(E_BAD_PARAM, "range 不合法")
        fp = self.manual_dir / f"manual-{range_name}.txt"
        if not fp.is_file():
            raise TerminalCoreError(E_NOT_FOUND, f"没有这个卷：{range_name}")
        try:
            raw = fp.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise TerminalCoreError(E_DATA_CORRUPT, f"卷读取失败：{range_name}") from exc
        return [prepare_body(b) for b in re.split(r"\n[^\S\n]*\n", raw) if b.strip()]

    # ------------------------------------------------------------------ 保存
    def save(self, text: str, library_id: str | None = None) -> dict:
        body = prepare_body(text)
        if not body:
            raise TerminalCoreError(E_EMPTY, "正文为空")
        if len(body) > MAX_TEXT:
            raise TerminalCoreError(E_TOO_LONG, f"正文过长：{len(body)} 字符（上限 {MAX_TEXT}）")

        with self._lock:
            self._ensure_layout()
            cache = self._ensure_index()
            lib = self._resolve_library(cache, library_id)
            item = cache["libraries"][lib["id"]]
            eid = entry_id(lib["id"], body)
            if eid in item["by_id"]:
                return {
                    "id": eid,
                    "library_id": lib["id"],
                    "added": False,
                    "duplicate": True,
                    "count": len(item["entries"]),
                }
            seq = len(item["entries"]) + 1
            if lib.get("storage") == "volumes":
                self._append_manual(lib, body)
            else:
                self._append_jsonl(lib, body)
            item["meta"]["count"] = seq
            self._sync_library_count(cache, lib["id"], seq)
            self._invalidate()
        return {
            "id": eid,
            "library_id": lib["id"],
            "added": True,
            "duplicate": False,
            "seq": seq,
            "count": seq,
        }

    def _append_manual(self, lib: dict, body: str) -> None:
        directory = self._library_dir(lib)
        ensure_dir(directory)
        if has_blank_line(body):
            append_line(
                directory / "entries.jsonl",
                json.dumps({"text": body, "added_at": _now()}, ensure_ascii=False) + "\n",
                backup_dir=self.root / "backups",
            )
            return
        volumes = self._volume_files(directory)
        last = volumes[-1] if volumes else None
        if last is not None:
            try:
                raw = last[2].read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as exc:
                raise TerminalCoreError(E_DATA_CORRUPT, f"手动卷读取失败：{last[2].name}") from exc
            blocks = [b for b in re.split(r"\n[^\S\n]*\n", raw) if b.strip()]
            if len(blocks) < self.volume_size:
                text = raw.rstrip("\n")
                atomic_write_text(last[2], (text + "\n\n" + body + "\n") if text else body + "\n")
                return
            start = last[1] + 1
        else:
            start = 1
        end = start + self.volume_size - 1
        atomic_write_text(directory / f"manual-C{start}-{end}.txt", body + "\n")

    def _append_jsonl(self, lib: dict, body: str) -> None:
        directory = self._library_dir(lib)
        ensure_dir(directory)
        append_line(
            directory / "entries.jsonl",
            json.dumps({"text": body, "added_at": _now()}, ensure_ascii=False) + "\n",
            backup_dir=self.root / "backups",
        )

    def _append_many(self, lib: dict, bodies: list[str]) -> None:
        """批量导入：同一卷/同一 JSONL 只写一次并 fsync，避免逐条重写。"""
        if not bodies:
            return
        directory = self._library_dir(lib)
        ensure_dir(directory)
        if lib.get("storage") != "volumes":
            lines = "".join(
                json.dumps({"text": body, "added_at": _now()}, ensure_ascii=False) + "\n"
                for body in bodies
            )
            append_line(directory / "entries.jsonl", lines, backup_dir=self.root / "backups")
            return
        blanks = [body for body in bodies if has_blank_line(body)]
        normal = [body for body in bodies if not has_blank_line(body)]
        if blanks:
            lines = "".join(
                json.dumps({"text": body, "added_at": _now()}, ensure_ascii=False) + "\n"
                for body in blanks
            )
            append_line(directory / "entries.jsonl", lines, backup_dir=self.root / "backups")
        if not normal:
            return
        volumes = self._volume_files(directory)
        last = volumes[-1] if volumes else None
        offset = 0
        if last is not None:
            try:
                raw = last[2].read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as exc:
                raise TerminalCoreError(E_DATA_CORRUPT, f"手动卷读取失败：{last[2].name}") from exc
            blocks = [b for b in re.split(r"\n[^\S\n]*\n", raw) if b.strip()]
            capacity = self.volume_size - len(blocks)
            if capacity > 0:
                taken = normal[:capacity]
                text = raw.rstrip("\n")
                addition = "\n\n".join(taken)
                atomic_write_text(last[2], (text + "\n\n" + addition + "\n") if text else addition + "\n")
                offset = len(taken)
            start = last[1] + 1
        else:
            start = 1
        while offset < len(normal):
            chunk = normal[offset:offset + self.volume_size]
            end = start + self.volume_size - 1
            atomic_write_text(directory / f"manual-C{start}-{end}.txt", "\n\n".join(chunk) + "\n")
            start = end + 1
            offset += len(chunk)

    def _sync_library_count(self, cache: dict, lib_id: str, count: int) -> None:
        for lib in cache["raw"]["libraries"]:
            if lib.get("id") == lib_id:
                lib["count"] = int(count)
                break
        self._write_index(cache["raw"])

    def _load_json_checked(self, path: Path, default: Any, label: str) -> Any:
        """核心 JSON：损坏先备份再 `DATA_CORRUPT`，schema 过新 `SCHEMA_UNSUPPORTED`。"""
        if not path.exists():
            return default
        try:
            data = read_json(path, default)
        except (ValueError, OSError) as exc:
            dest = self._index_corrupt(path)
            raise TerminalCoreError(
                E_DATA_CORRUPT, f"{label} 损坏，已备份到 {dest.name}"
            ) from exc
        if isinstance(data, dict):
            self._schema_guard(data, path, label)
        return data

    # ------------------------------------------------------------------ 收藏
    def _favorites_set(self) -> set[str]:
        data = self._load_json_checked(
            self.favorites_path, None, "favorites.json"
        )
        if data is None:
            return set()
        if not isinstance(data, dict):
            raise self._corrupt(self.favorites_path, "favorites.json")
        items = data.get("items")
        if not isinstance(items, list):
            return set()
        out = set()
        for it in items:
            if isinstance(it, dict) and it.get("library_id") and it.get("entry_id"):
                eid = str(it["entry_id"])
                lib_id = str(it["library_id"])
                # 新格式 entry_id 已含库前缀；旧格式可能只存裸 id，补全
                out.add(eid if eid.startswith(lib_id + ":") else f"{lib_id}:{eid}")
        return out

    def favorites(self) -> list[dict]:
        data = self._load_json_checked(
            self.favorites_path,
            {"schema_version": SCHEMA_VERSION, "items": []},
            "favorites.json",
        )
        if not isinstance(data, dict):
            raise self._corrupt(self.favorites_path, "favorites.json")
        items = data.get("items")
        if not isinstance(items, list):
            return []
        return [dict(x) for x in items if isinstance(x, dict)]

    def set_favorite(self, library_id: str, entry_id_value: str, on: bool) -> dict:
        cache = self._ensure_index()
        lib = self._resolve_library(cache, library_id)
        item = cache["libraries"][lib["id"]]
        row = item["by_id"].get(str(entry_id_value))
        if row is None:
            raise TerminalCoreError(E_ENTRY_NOT_FOUND, "条目不属于该库或不存在")
        key = row["id"]
        with self._lock:
            self._ensure_layout()
            data = self._load_json_checked(self.favorites_path, None, "favorites.json")
            if data is None:
                data = {"schema_version": SCHEMA_VERSION, "items": []}
            if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                raise self._corrupt(self.favorites_path, "favorites.json")
            items = []
            found = False
            for it in data["items"]:
                if not isinstance(it, dict):
                    continue
                raw_eid = str(it.get("entry_id") or "")
                same = raw_eid == key or f"{it.get('library_id')}:{raw_eid}" == key
                if same:
                    found = True
                    if on:
                        items.append(it)
                else:
                    items.append(it)
            if on and not found:
                items.append(
                    {"library_id": lib["id"], "entry_id": row["id"], "added_at": _now()}
                )
            data["items"] = items
            data["schema_version"] = SCHEMA_VERSION
            atomic_write_json(self.favorites_path, data)
        return {"library_id": lib["id"], "entry_id": row["id"], "favorite": bool(on)}

    # ------------------------------------------------------------------ 设置
    def get_settings(self) -> dict:
        data = self._load_json_checked(self.settings_path, None, "settings.json")
        if data is None:
            return dict(DEFAULT_SETTINGS)
        if not isinstance(data, dict):
            raise self._corrupt(self.settings_path, "settings.json")
        out = dict(DEFAULT_SETTINGS)
        for key in SETTING_KEYS:
            if key in data:
                out[key] = data[key]
        return out

    def update_settings(self, patch: dict, *, dry_run: bool = False) -> dict:
        """更新设置。`dry_run=True` 只返回合并后的结果，不落盘。

        真正写入前把旧 settings.json 备份到 backups/<id>/（写 ROLLBACK.json），
        失败可用 `rollback_backup()` 恢复。读写合并全程在锁内完成，避免并发覆盖。
        """
        if not isinstance(patch, dict):
            raise TerminalCoreError(E_BAD_PARAM, "settings 必须是对象")
        unknown = sorted(set(patch) - set(SETTING_KEYS))
        if unknown:
            raise TerminalCoreError(E_BAD_PARAM, f"不支持的设置项：{', '.join(unknown)}")

        def merged(base: dict) -> dict:
            current = dict(base)
            for key, value in patch.items():
                if key == "page_size":
                    try:
                        n = int(value)
                    except (TypeError, ValueError):
                        raise TerminalCoreError(E_BAD_PARAM, "page_size 必须是整数")
                    if not 1 <= n <= MAX_PAGE:
                        raise TerminalCoreError(E_BAD_PARAM, f"page_size 超出范围 1..{MAX_PAGE}")
                    current[key] = n
                elif key == "slot_profile":
                    s = str(value or "").strip()
                    if not re.match(r"^[A-Za-z0-9_.\-]{1,64}$", s):
                        raise TerminalCoreError(E_BAD_PARAM, "slot_profile 名称不合法")
                    current[key] = s
                elif key == "default_workflow":
                    s = str(value or "").strip()
                    if len(s) > 128 or (s and not re.match(r"^[A-Za-z0-9_.\-]{1,128}$", s)):
                        raise TerminalCoreError(E_BAD_PARAM, "default_workflow 名称不合法")
                    current[key] = s
                elif key == "scan_dirs":
                    if isinstance(value, (list, tuple)):
                        lines = [str(x) for x in value]
                    else:
                        lines = re.split(r"[\r\n;]+", str(value or ""))
                    dirs = []
                    for line in lines:
                        text = str(line or "").strip()
                        if not text:
                            continue
                        if len(text) > MAX_PATH_CHARS:
                            raise TerminalCoreError(E_BAD_PARAM, "scan_dirs 里有路径过长")
                        if text not in dirs:
                            dirs.append(text)
                    if len(dirs) > 20:
                        raise TerminalCoreError(E_BAD_PARAM, "scan_dirs 最多 20 个目录")
                    current[key] = "\n".join(dirs)
                else:
                    s = str(value if value is not None else "").strip()
                    if len(s) > 200:
                        raise TerminalCoreError(E_BAD_PARAM, f"{key} 过长（上限 200）")
                    current[key] = s
            current["schema_version"] = SCHEMA_VERSION
            return current

        if dry_run:
            return {**merged(self.get_settings()), "dry_run": True, "backup_id": None}
        with self._lock:
            self._ensure_layout()
            current = merged(self.get_settings())
            backup_id = None
            if self.settings_path.exists():
                backup_id = self._backup_paths([self.settings_path], "settings")
            atomic_write_json(self.settings_path, current)
        out = dict(current)
        out["backup_id"] = backup_id
        return out

    # ------------------------------------------------------------------ 槽位
    def _slots_path(self, lib: dict) -> Path:
        return self._library_dir(lib) / "slots.json"

    def _checked_slots(self, fp: Path) -> dict | None:
        """checked 读取既有 slots.json：损坏 / 非法 / 版本过新都直接拒绝，绝不覆盖。"""
        data = self._load_json_checked(fp, None, "slots.json")
        if data is not None and not isinstance(data, dict):
            raise self._corrupt(fp, "slots.json")
        return data

    def get_slots(self, library_id: str | None = None) -> dict:
        cache = self._ensure_index()
        lib = self._resolve_library(cache, library_id)
        fp = self._slots_path(lib)
        data = self._checked_slots(fp)
        if data is None:
            return {"schema_version": SCHEMA_VERSION, "profiles": {}}
        try:
            return normalize_slots(data)
        except TerminalCoreError:
            raise self._corrupt(fp, "slots.json")

    def save_slots(self, library_id: str, slots: Any, *, dry_run: bool = False) -> dict:
        clean = normalize_slots(slots)
        cache = self._ensure_index()
        lib = self._resolve_library(cache, library_id)
        fp = self._slots_path(lib)
        # 写前 checked：既有 slots.json 若损坏或 schema 过新，一律拒绝且不写回 1
        self._checked_slots(fp)
        profiles = clean["profiles"]
        summary = {
            "dry_run": bool(dry_run),
            "library_id": lib["id"],
            "profiles": len(profiles),
            "slots": sum(len(v) for v in profiles.values()),
        }
        if dry_run:
            return summary
        with self._lock:
            self._ensure_layout()
            # 锁内二次确认，防“读后被换版本”的 TOCTOU
            self._checked_slots(fp)
            if fp.exists():
                self._backup_paths([fp], "slots")
            atomic_write_json(fp, clean)
        return summary

    def import_slots(self, library_id: str, payload: Any, *, dry_run: bool = False) -> dict:
        return self.save_slots(library_id, payload, dry_run=dry_run)

    # ------------------------------------------------------------------ 历史
    def record_submission(self, **meta: Any) -> dict:
        extra = sorted(set(meta) - set(HISTORY_KEYS))
        if extra:
            raise TerminalCoreError(E_BAD_PARAM, f"历史只存元数据，不允许字段：{', '.join(extra)}")
        row = {k: meta.get(k) for k in HISTORY_KEYS}
        row["ts"] = row.get("ts") or _now()
        for key in ("library_id", "entry_id", "workflow", "aspect", "prompt_id", "status", "error_code"):
            if row.get(key) is not None:
                row[key] = str(row[key])[:300]
        with self._lock:
            self._ensure_layout()
            self._rotate_history()
            append_line(
                self.history_path,
                json.dumps(row, ensure_ascii=False) + "\n",
                backup_dir=self.root / "backups",
            )
        return row

    def try_record_submission(self, log=None, **meta: Any) -> dict | None:
        """历史是旁路：写入失败只记日志，绝不把已入队的提交变成错误。"""
        try:
            return self.record_submission(**meta)
        except Exception as exc:  # noqa: BLE001 - 旁路失败不允许影响主流程
            if log is not None:
                try:
                    log(exc)
                except Exception:  # noqa: BLE001
                    pass
            return None

    def _rotate_history(self) -> None:
        fp = self.history_path
        if not fp.exists():
            return
        try:
            size = fp.stat().st_size
        except OSError:
            return
        over_lines = False
        if size <= HISTORY_MAX_BYTES:
            try:
                with open(fp, "r", encoding="utf-8-sig") as fh:
                    over_lines = sum(1 for _ in fh) > HISTORY_MAX_LINES
            except OSError:
                return
        if not over_lines and size <= HISTORY_MAX_BYTES:
            return
        for i in range(2, 0, -1):
            src = fp.with_name(f"{fp.name}.{i}")
            if src.exists():
                src.replace(fp.with_name(f"{fp.name}.{i + 1}"))
        fp.replace(fp.with_name(f"{fp.name}.1"))

    def history(self, limit: int = 50) -> list[dict]:
        limit = _page_limit(limit)
        fp = self.history_path
        if not fp.exists():
            return []
        try:
            raw = fp.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise TerminalCoreError(E_DATA_CORRUPT, f"历史读取失败：{exc}") from exc
        rows: list[dict] = []
        for line in raw.splitlines()[-limit:]:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                rows.append({k: obj.get(k) for k in HISTORY_KEYS})
        return rows

    # ------------------------------------------------------------------ 备份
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

    # ------------------------------------------------------------------ 导入 / 迁移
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

    # ------------------------------------------------------------------ 发送辅助
    def render(self, library_id: str, entry_id_value: str, render: dict | None = None) -> dict:
        entry = self.get_entry(library_id, entry_id_value)
        render = render or {}
        if not isinstance(render, dict):
            raise TerminalCoreError(E_BAD_PARAM, "render 必须是对象")
        allowed = {"character", "slot_seed", "slot_profile"}
        unknown = sorted(set(render) - allowed)
        if unknown:
            raise TerminalCoreError(E_BAD_PARAM, f"render 不支持的字段：{', '.join(unknown)}")
        try:
            seed = int(render.get("slot_seed") or 0)
        except (TypeError, ValueError):
            raise TerminalCoreError(E_BAD_PARAM, "slot_seed 必须是整数")
        profile = str(render.get("slot_profile") or "default")
        slots = self.get_slots(library_id)
        text = render_entry(
            entry["text"],
            slots,
            character=str(render.get("character") or ""),
            slot_seed=seed,
            slot_profile=profile,
        )
        return {
            "entry": entry,
            "text": text,
            "aspect": None,
            "slot_profile": profile,
            "slot_seed": seed,
        }


__all__ = [
    "TerminalStore",
    "TerminalCoreError",
    "SCHEMA_VERSION",
    "ID_SCHEME_VERSION",
    "MAX_TEXT",
    "MAX_PATH_CHARS",
    "MAX_PATH_DEPTH",
    "render_entry",
    "validate_prompt",
    "validate_fs_path",
    "schema_version_of",
]
