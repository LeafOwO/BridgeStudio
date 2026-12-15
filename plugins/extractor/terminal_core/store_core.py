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


class StoreCoreMixin:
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
