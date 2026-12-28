"""统一模型库操作（K-05 / K-22）。

- 只读扫描当前实例 models / LoRA 目录、下载目录与只读共享目录；
- 元数据只解析 .safetensors 头部 __metadata__（受限、失败忽略）；
- SHA-256 懒计算并缓存到 `.state/model_hub/hash_cache.json`，按哈希识别重复；
- 移动/回收站只作用于可写且非共享的模型，目标限定在当前实例 models 内；
- Civitai / HuggingFace 网络访问全部走插件门面（facade），URL 只使用白名单来源；
  令牌只放进请求头，不写入 URL、日志或返回值。
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

from . import config, downloads, instances, pathsafe
from .output import CliError

CATEGORIES = (
    "checkpoints", "diffusion_models", "text_encoders", "loras", "vae", "controlnet",
    "upscale_models", "embeddings", "clip_vision", "style_models", "audio_encoders",
    "ipadapter", "other",
)
ALIASES = {
    "unet": "diffusion_models",
    "clip": "text_encoders",
    "lora": "loras",
    "embedding": "embeddings",
    "upscale": "upscale_models",
    "upscale_models": "upscale_models",
    "embeddings": "embeddings",
    "controlnet": "controlnet",
    "checkpoints": "checkpoints",
    "diffusion_models": "diffusion_models",
    "text_encoders": "text_encoders",
    "vae": "vae",
    "loras": "loras",
    "clip_vision": "clip_vision",
    "style_models": "style_models",
    "audio_encoders": "audio_encoders",
    "ipadapter": "ipadapter",
}
ALLOWED_EXTENSIONS = frozenset({".safetensors", ".ckpt", ".pt", ".pt2", ".pth", ".bin", ".gguf", ".onnx"})
MAX_DEPTH = 8
MAX_FILES = 20000
MAX_ERRORS = 100
MAX_SAFETENSORS_HEADER = 1024 * 1024
HASH_CHUNK = 1024 * 1024
CIVITAI_ORIGINS = ("https://civitai.com", "https://civitai.red")
HF_ORIGINS = ("https://huggingface.co", "https://hf-mirror.com")
CIVITAI_TYPES = (
    "Checkpoint", "TextualInversion", "Hypernetwork", "AestheticGradient", "LORA",
    "LoCon", "DoRA", "Controlnet", "Poses", "Upscaler", "MotionModule", "VAE", "Other",
)
CIVITAI_SORTS = ("Highest Rated", "Most Downloaded", "Newest")
CIVITAI_PERIODS = ("AllTime", "Year", "Month", "Week", "Day")
MAX_JSON_BYTES = 4 * 1024 * 1024

_SHA_RE = re.compile(r"^[a-f0-9]{64}\Z")
_BAD_SEGMENT = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = frozenset({"con", "prn", "aux", "nul"})
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_REV_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}\Z")
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}\Z")
_ROOT_ID_RE = _ID_RE


def _bad(message: str, hint: str = "") -> CliError:
    return CliError("bad_param", message, hint=hint)


# ---------------------------------------------------------------------------
# 分类
# ---------------------------------------------------------------------------

def _path_parts(value) -> list[str]:
    if isinstance(value, (list, tuple)):
        raw = [str(x).strip() for x in value if isinstance(x, str) and str(x).strip()]
    elif isinstance(value, str):
        raw = [p.strip() for p in value.replace("\\", "/").split("/") if p.strip()]
    else:
        return []
    return [p for p in raw if p not in (".", "..")]


def classify_category(value) -> str:
    """把 models 下的子目录（或相对路径片段）归类到已知分类；未知归 other。"""
    parts = _path_parts(value)
    if not parts:
        return "other"
    return ALIASES.get(parts[0].casefold(), "other")


def canonical_category(value) -> str | None:
    """把分类 id / 别名规范成已知分类；未知返回 None。"""
    if not isinstance(value, str):
        return None
    key = value.strip().casefold()
    if key in CATEGORIES:
        return key
    return ALIASES.get(key)


# ---------------------------------------------------------------------------
# 模型根目录（K-22）
# ---------------------------------------------------------------------------

def _resolve_dir(raw) -> Path | None:
    try:
        text = str(raw or "").strip()
        if not text:
            return None
        return Path(os.path.realpath(str(Path(os.path.expandvars(os.path.expanduser(text))))))
    except (OSError, ValueError, TypeError):
        return None


def _is_bad_root(path) -> bool:
    """拒绝把文件系统根 / 盘符根当成模型根。"""
    try:
        p = Path(os.path.realpath(str(path)))
        if p.parent == p:
            return True
        if len(p.parts) <= 1:
            return True
        if str(p) == p.anchor:
            return True
        return False
    except (OSError, ValueError, TypeError):
        return True


def _path_key(path) -> str:
    try:
        return os.path.normcase(os.path.realpath(str(path))).casefold()
    except (OSError, ValueError, TypeError):
        return str(path).casefold()


def _short_key(path) -> str:
    return hashlib.sha1(_path_key(path).encode("utf-8", "replace")).hexdigest()[:8]


def _inside(base: Path, target: Path) -> bool:
    try:
        return pathsafe.is_within(base, target)
    except Exception:
        return False


def model_roots(*, include_shared: bool = True) -> list[dict]:
    """当前实例可扫描的模型根：本地可写根 + 只读共享/附加目录。"""
    out: list[dict] = []
    seen: set[str] = set()

    def add(root_id: str, label: str, path: Path, *, writable: bool, shared: bool,
            kind: str, extra: dict | None = None) -> None:
        if _is_bad_root(path):
            return
        key = _path_key(path)
        if key in seen:
            return
        # 只读共享目录不能覆盖本地可写根的同路径
        seen.add(key)
        row = {
            "id": root_id,
            "label": label,
            "root": str(path),
            "writable": bool(writable),
            "shared": bool(shared),
            "kind": kind,
            "exists": path.is_dir(),
        }
        if extra:
            row.update(extra)
        out.append(row)

    comfy = config.path("comfy_dir")
    models_root = None
    if comfy is not None:
        models_root = Path(os.path.realpath(str(comfy / "models")))
        add("models", "当前实例 models", models_root, writable=True, shared=False, kind="models")

    lora = config.lora_dir()
    if lora is not None:
        lora_path = Path(os.path.realpath(str(lora)))
        if models_root is None or not _inside(models_root, lora_path):
            add("lora", "当前实例 LoRA 目录", lora_path, writable=True, shared=False, kind="lora")

    try:
        download_dirs = config.load().get("download_dirs") or []
    except Exception:
        download_dirs = []
    if isinstance(download_dirs, (list, tuple)):
        for index, raw in enumerate(download_dirs[:32]):
            if not isinstance(raw, str) or not raw.strip():
                continue
            path = _resolve_dir(raw)
            if path is None:
                continue
            add(f"download_{_short_key(path)}", f"下载目录 {index + 1}", path,
                writable=True, shared=False, kind="extra")

    if include_shared:
        try:
            shared_rows = instances.shared_model_dirs()
        except Exception:
            shared_rows = []
        for row in shared_rows:
            path = _resolve_dir(row.get("resolved") or row.get("path"))
            if path is None:
                continue
            scope = str(row.get("scope") or "global")
            add(f"shared_{_short_key(path)}", f"共享目录（{scope}）", path,
                writable=False, shared=True, kind="extra", extra={"scope": scope})
    return out


def shared_model_dirs_report() -> list[dict]:
    """只读共享目录报告（复用 instances.shared_model_dirs，不触发扫描）。"""
    out: list[dict] = []
    try:
        rows = instances.shared_model_dirs()
    except Exception:
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        path = _resolve_dir(row.get("resolved") or row.get("path"))
        if path is None or _is_bad_root(path):
            continue
        out.append({
            "id": f"shared_{_short_key(path)}",
            "path": str(row.get("path") or path),
            "resolved": str(path),
            "root": str(path),
            "scope": str(row.get("scope") or "global"),
            "exists": path.is_dir(),
            "read_only": True,
            "writable": False,
            "shared": True,
            "kind": "extra",
        })
    return out


# ---------------------------------------------------------------------------
# safetensors 元数据（只读头部 __metadata__）
# ---------------------------------------------------------------------------

def _clean_meta_text(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = "".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in value)
    text = " ".join(text.split()).strip()
    return text[:limit]


def parse_safetensors_metadata(path) -> dict:
    """解析 .safetensors 头部 __metadata__ 中的少量字段；任何失败返回 {}。"""
    out: dict = {}
    try:
        with open(path, "rb") as fh:
            head = fh.read(8)
            if len(head) != 8:
                return {}
            length = int.from_bytes(head, "little")
            if length <= 0 or length > MAX_SAFETENSORS_HEADER:
                return {}
            raw = fh.read(length)
            if len(raw) != length:
                return {}
        header = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError, MemoryError):
        return {}
    if not isinstance(header, dict):
        return {}
    meta = header.get("__metadata__")
    if not isinstance(meta, dict):
        return {}

    base_model = None
    for key in ("modelspec.base_model", "base_model", "modelspec.architecture", "ss_base_model_version"):
        text = _clean_meta_text(meta.get(key), 120)
        if text:
            base_model = text
            break
    if base_model:
        out["base_model"] = base_model

    triggers: list[str] = []

    def add_word(raw):
        word = _clean_meta_text(raw, 60)
        if word and word not in triggers:
            triggers.append(word)

    for key in ("modelspec.trigger_phrase", "trigger_phrase", "trigger_words", "trained_words"):
        value = meta.get(key)
        if isinstance(value, str):
            for part in re.split(r"[,;\n]", value):
                add_word(part)
        elif isinstance(value, (list, tuple)):
            for part in value[:32]:
                if isinstance(part, str):
                    add_word(part)
    freq = meta.get("ss_tag_frequency")
    if isinstance(freq, str) and len(freq) <= 200000:
        try:
            parsed = json.loads(freq)
        except (ValueError, RecursionError):
            parsed = None
        if isinstance(parsed, dict):
            counts: dict[str, float] = {}
            for tags in parsed.values():
                if not isinstance(tags, dict):
                    continue
                for tag, count in tags.items():
                    if isinstance(tag, str) and isinstance(count, (int, float)) and not isinstance(count, bool) and count > 0:
                        counts[tag] = counts.get(tag, 0) + float(count)
            for tag, _count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:16]:
                add_word(tag)
    if triggers:
        out["trigger_words"] = triggers[:20]
    return out


# ---------------------------------------------------------------------------
# 扫描
# ---------------------------------------------------------------------------

def _item_id(root_id: str, rel: str) -> str:
    return hashlib.sha1(f"{root_id}\0{rel}".encode("utf-8", "replace")).hexdigest()[:24]


def _add_error(errors: list[dict], code: str, message: str, **extra) -> None:
    if len(errors) >= MAX_ERRORS:
        if not any(e.get("code") == "error_limit" for e in errors):
            errors.append({"code": "error_limit", "message": "错误数量过多，仅保留前部分记录。"})
        return
    row = {"code": code, "message": message}
    row.update({k: v for k, v in extra.items() if v is not None})
    errors.append(row)


def _is_hidden(name: str, info) -> bool:
    if not name or name.startswith("."):
        return True
    attrs = getattr(info, "st_file_attributes", 0)
    return bool(attrs & 0x2)


def _is_link_info(info) -> bool:
    return stat.S_ISLNK(info.st_mode) or pathsafe.is_reparse_info(info)


def _walk_root(root: dict, *, parse_metadata: bool, errors: list[dict], counter: dict) -> list[dict]:
    root_path = Path(root["root"])
    if not root_path.exists():
        _add_error(errors, "root_missing", f"模型根目录不存在：{root_path}", root_id=root["id"])
        return []
    if not root_path.is_dir():
        _add_error(errors, "root_not_dir", f"模型根不是目录：{root_path}", root_id=root["id"])
        return []
    root_name = root_path.name
    root_kind = root.get("kind") or "models"
    root_cat = ALIASES.get(root_name.casefold()) if root_kind == "extra" else None
    items: list[dict] = []
    depth_reported = False
    stack: list[tuple[Path, int, tuple[str, ...]]] = [(root_path, 0, ())]
    while stack:
        dirpath, depth, rel_parts = stack.pop()
        if counter["count"] >= MAX_FILES:
            break
        try:
            with os.scandir(dirpath) as it:
                entries = sorted(it, key=lambda e: e.name.casefold())
        except OSError as exc:
            _add_error(errors, "permission", f"无法读取目录：{dirpath}（{type(exc).__name__}）",
                       root_id=root["id"])
            continue
        subdirs: list[tuple[Path, int, tuple[str, ...]]] = []
        for entry in entries:
            if counter["count"] >= MAX_FILES:
                counter["truncated"] = True
                break
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if _is_link_info(info) or _is_hidden(entry.name, info):
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
                is_file = entry.is_file(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if depth + 1 > MAX_DEPTH:
                    if not depth_reported:
                        depth_reported = True
                        _add_error(errors, "depth_limit",
                                   f"目录层级超过 {MAX_DEPTH} 层，已忽略更深内容。", root_id=root["id"])
                    continue
                subdirs.append((Path(entry.path), depth + 1, rel_parts + (entry.name,)))
                continue
            if not is_file:
                continue
            ext = os.path.splitext(entry.name)[1].lower()
            if ext not in ALLOWED_EXTENSIONS:
                continue
            counter["count"] += 1
            rel = "/".join(rel_parts + (entry.name,))
            if root_kind == "lora":
                category = "loras"
                raw_dir = "loras"
            elif root_kind == "extra" and root_cat:
                category = root_cat
                raw_dir = root_name
            elif depth == 0:
                category = "other"
                raw_dir = ""
            else:
                raw_dir = rel_parts[0]
                category = classify_category(raw_dir)
            metadata: dict = {}
            if parse_metadata and ext == ".safetensors":
                metadata = parse_safetensors_metadata(entry.path)
            items.append({
                "id": _item_id(root["id"], rel),
                "name": entry.name,
                "rel": rel,
                "category": category,
                "raw_dir": raw_dir,
                "size": int(info.st_size),
                "mtime": int(info.st_mtime),
                "ext": ext,
                "root_id": root["id"],
                "writable": bool(root["writable"]),
                "shared": bool(root["shared"]),
                "source": "local",
                "metadata": metadata,
            })
        for sub in reversed(subdirs):
            stack.append(sub)
    return items


def _select_roots(roots, *, shared: bool, errors: list[dict]) -> list[dict]:
    available = model_roots(include_shared=shared)
    if roots is None:
        return available
    if isinstance(roots, str):
        roots = [roots]
    if not isinstance(roots, (list, tuple)):
        raise _bad("roots 必须是根目录 ID 列表。")
    wanted: list[str] = []
    for raw in roots:
        if isinstance(raw, dict):
            raw = raw.get("id")
        if not isinstance(raw, str) or not raw.strip():
            raise _bad("roots 项必须是根目录 ID。")
        wanted.append(raw.strip())
    by_id = {r["id"]: r for r in available}
    selected = []
    seen: set[str] = set()
    for root_id in wanted:
        row = by_id.get(root_id)
        if row is None:
            _add_error(errors, "root_not_found", f"模型根不存在：{root_id}")
            continue
        if root_id not in seen:
            seen.add(root_id)
            selected.append(row)
    return selected


def _collect_items(*, parse_metadata: bool, roots=None, shared: bool = True,
                   refresh: bool = False) -> tuple[list[dict], list[dict], list[dict]]:
    errors: list[dict] = []
    selected = _select_roots(roots, shared=shared, errors=errors)
    if refresh:
        _load_hash_cache(force=True)
    counter = {"count": 0, "truncated": False}
    all_items: list[dict] = []
    truncated_reported = False
    for root in selected:
        if counter["count"] >= MAX_FILES:
            break
        all_items.extend(_walk_root(root, parse_metadata=parse_metadata, errors=errors, counter=counter))
    if counter["truncated"] or counter["count"] >= MAX_FILES:
        if not any(e.get("code") == "file_limit" for e in errors):
            _add_error(errors, "file_limit", f"文件数量超过上限 {MAX_FILES}，结果已截断。")
    return selected, all_items, errors


def _mark_duplicates_from_cache(items: list[dict]) -> None:
    cache = _load_hash_cache()
    if not cache:
        return
    groups: dict[str, list[dict]] = {}
    for item in sorted(items, key=lambda x: (x["root_id"], x["rel"].casefold())):
        key = _cache_key(item["root_id"], item["rel"], item["size"], item["mtime"])
        digest = cache.get(key)
        if digest:
            groups.setdefault(digest, []).append(item)
    for group in groups.values():
        if len(group) < 2:
            continue
        first = group[0]
        for item in group[1:]:
            item["duplicate_of"] = first["id"]


def scan_models(*, roots=None, category=None, query: str = "", shared: bool = True,
                refresh: bool = False) -> dict:
    """扫描模型库（只读；不计算哈希，仅复用已有哈希缓存标记重复）。"""
    if type(shared) is not bool:
        raise _bad("shared 必须是布尔值。")
    if not isinstance(query, str) or len(query) > 120 or any(ord(c) < 32 for c in query):
        raise _bad("query 必须是不超过 120 字的文本。")
    selected, items, errors = _collect_items(parse_metadata=True, roots=roots, shared=shared, refresh=refresh)
    _mark_duplicates_from_cache(items)

    category_filter = None
    if category not in (None, "", "all"):
        if not isinstance(category, str) or len(category) > 64 or any(ord(c) < 32 for c in category):
            raise _bad("category 不合法。")
        key = category.strip().casefold()
        if key in CATEGORIES:
            category_filter = ("category", key)
        elif key in ALIASES:
            category_filter = ("category", ALIASES[key])
        else:
            category_filter = ("raw", key)

    needle = query.strip().casefold()
    filtered: list[dict] = []
    for item in items:
        if category_filter is not None:
            kind, value = category_filter
            if kind == "category":
                if item["category"] != value:
                    continue
            elif item["category"] != "other" or item["raw_dir"].casefold() != value:
                continue
        if needle:
            hay = f"{item['name']}\n{item['rel']}\n{item['raw_dir']}".casefold()
            if needle not in hay:
                continue
        filtered.append(item)

    filtered.sort(key=lambda x: (x["category"], x["name"].casefold(), x["root_id"], x["rel"].casefold()))
    by_category = {name: 0 for name in CATEGORIES}
    for item in filtered:
        by_category[item["category"]] = by_category.get(item["category"], 0) + 1
    return {
        "roots": selected,
        "items": filtered,
        "total": len(filtered),
        "by_category": by_category,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# 哈希与查重
# ---------------------------------------------------------------------------

_hash_lock = threading.RLock()
_hash_cache: dict[str, str] | None = None
_hash_cache_path_used: str | None = None
_hash_dirty = False


def _cache_key(root_id: str, rel: str, size: int, mtime: int) -> str:
    return f"{root_id}|{rel}|{int(size)}|{int(mtime)}"


def _hash_cache_path() -> Path:
    return config.state_dir("model_hub") / "hash_cache.json"


def reset_hash_cache() -> None:
    """清掉进程内哈希缓存（不删除磁盘缓存文件）。"""
    global _hash_cache, _hash_cache_path_used, _hash_dirty
    with _hash_lock:
        _hash_cache = None
        _hash_cache_path_used = None
        _hash_dirty = False


def _load_hash_cache(*, force: bool = False) -> dict[str, str]:
    global _hash_cache, _hash_cache_path_used
    path = _hash_cache_path()
    marker = str(path)
    with _hash_lock:
        if not force and _hash_cache is not None and _hash_cache_path_used == marker:
            return _hash_cache
        data: dict[str, str] = {}
        try:
            if path.is_file():
                raw = json.loads(path.read_text(encoding="utf-8-sig"))
                if isinstance(raw, dict):
                    entries = raw.get("entries") if isinstance(raw.get("entries"), dict) else raw
                    if isinstance(entries, dict):
                        for key, value in entries.items():
                            if (isinstance(key, str) and isinstance(value, str)
                                    and len(key) <= 2048 and _SHA_RE.match(value)):
                                data[key] = value
        except Exception:
            data = {}
        _hash_cache = data
        _hash_cache_path_used = marker
        return data


def _save_hash_cache() -> None:
    global _hash_dirty
    with _hash_lock:
        if _hash_cache is None:
            return
        try:
            path = _hash_cache_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            entries = dict(list(_hash_cache.items())[-50000:])
            payload = {"version": 1, "entries": entries}
            fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                    json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
            _hash_dirty = False
        except OSError:
            pass


def _check_cancel(handle) -> None:
    if handle is None:
        return
    fn = getattr(handle, "check_cancel", None)
    if callable(fn):
        fn()


def _report(handle, *, detail: str | None = None, progress: float | None = None) -> None:
    if handle is None:
        return
    fn = getattr(handle, "update", None)
    if callable(fn):
        try:
            fn(detail=detail, progress=progress)
        except Exception:
            pass


def sha256_file(path, *, handle=None, chunk: int = HASH_CHUNK) -> str:
    if type(chunk) is not int or not 1 <= chunk <= 16 * 1024 * 1024:
        chunk = HASH_CHUNK
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            _check_cancel(handle)
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    _check_cancel(handle)
    return digest.hexdigest()


def file_sha256(path, *, cached: bool = True, handle=None, root_id: str | None = None,
                rel: str | None = None, _save: bool = True) -> str:
    """计算单个文件 SHA-256；按 (root_id, rel, size, mtime) 缓存。"""
    global _hash_dirty
    try:
        st = os.stat(path)
    except OSError as exc:
        raise CliError("not_found", f"无法读取模型文件：{Path(str(path)).name}（{type(exc).__name__}）") from None
    if not stat.S_ISREG(st.st_mode):
        raise _bad("只能对普通文件计算哈希。")
    root_key = root_id or "_path_"
    rel_key = rel or str(Path(path))
    key = _cache_key(root_key, rel_key, int(st.st_size), int(st.st_mtime))
    cache = _load_hash_cache()
    if cached:
        with _hash_lock:
            existing = cache.get(key)
        if existing:
            return existing
    value = sha256_file(path, handle=handle)
    with _hash_lock:
        cache = _load_hash_cache()
        if cache.get(key) != value:
            cache[key] = value
            _hash_dirty = True
    if _save:
        _save_hash_cache()
    return value


def _hash_items(items: list[dict], *, handle=None) -> dict[str, str]:
    roots_by_id = {r["id"]: r for r in model_roots(include_shared=True)}
    out: dict[str, str] = {}
    total = len(items)
    for index, item in enumerate(items):
        _check_cancel(handle)
        root = roots_by_id.get(item.get("root_id"))
        if root is None:
            continue
        try:
            path = _safe_child_path(root["root"], item.get("rel"), must_exist=True)
            if not path.is_file():
                continue
        except CliError:
            continue
        _report(handle, detail=f"计算哈希 {index + 1}/{total}：{item['name']}",
                progress=(100.0 * index / total) if total else 100.0)
        try:
            out[item["id"]] = file_sha256(path, cached=True, handle=handle, root_id=item["root_id"],
                                          rel=item["rel"], _save=False)
        except CliError:
            continue
        except OSError:
            continue
    if _hash_dirty:
        _save_hash_cache()
    _report(handle, detail=f"哈希完成：{len(out)}/{total} 个文件", progress=100.0)
    return out


def hash_models(ids=None, *, handle=None, roots=None) -> dict[str, str]:
    """按扫描项 id 批量计算哈希；ids=None 表示全部模型。返回 {id: sha256}。"""
    _roots, all_items, _errors = _collect_items(parse_metadata=False, roots=roots, shared=True)
    by_id = {item["id"]: item for item in all_items}
    if ids is None:
        targets = all_items
    else:
        if isinstance(ids, (str, dict)):
            ids = [ids]
        if not isinstance(ids, (list, tuple)):
            raise _bad("ids 必须是 ID 列表。")
        if len(ids) > 50000:
            raise _bad("ids 数量过多。")
        targets = []
        seen: set[str] = set()
        for raw in ids:
            target = None
            if isinstance(raw, str):
                target = by_id.get(raw)
            elif isinstance(raw, dict):
                raw_id = raw.get("id")
                if isinstance(raw_id, str) and raw_id in by_id:
                    target = by_id[raw_id]
                elif isinstance(raw.get("root_id"), str) and isinstance(raw.get("rel"), str):
                    target = by_id.get(_item_id(raw["root_id"], raw["rel"]))
            else:
                raise _bad("ids 项必须是模型 ID。")
            if target is not None and target["id"] not in seen:
                seen.add(target["id"])
                targets.append(target)
    return _hash_items(targets, handle=handle)


def find_duplicates(*, handle=None) -> dict:
    """计算（复用缓存）哈希后按 SHA-256 分组；返回 {groups, duplicates, ...}。"""
    _roots, items, _errors = _collect_items(parse_metadata=False, shared=True)
    hashes = _hash_items(items, handle=handle)
    groups: dict[str, dict] = {}
    for item in items:
        digest = hashes.get(item["id"])
        if not digest:
            continue
        group = groups.get(digest)
        if group is None:
            group = {"sha256": digest, "ids": [], "names": [], "paths": [], "size": int(item["size"])}
            groups[digest] = group
        group["ids"].append(item["id"])
        group["names"].append(item["name"])
        group["paths"].append(f"{item['root_id']}:{item['rel']}")
    dup = [g for g in groups.values() if len(g["ids"]) > 1]
    dup.sort(key=lambda g: (-int(g["size"]), g["sha256"]))
    return {
        "groups": dup,
        "duplicates": dup,
        "group_count": len(dup),
        "total_files": sum(len(g["ids"]) for g in dup),
        "wasted_bytes": sum(int(g["size"]) * (len(g["ids"]) - 1) for g in dup),
    }


# ---------------------------------------------------------------------------
# 路径与写入校验
# ---------------------------------------------------------------------------

def safe_filename(name) -> str:
    if not isinstance(name, str):
        raise _bad("文件名必须是字符串。")
    text = name.strip()
    if not text or len(text) > 180 or "/" in text or "\\" in text or text in (".", ".."):
        raise _bad("文件名不合法（不能包含路径分隔符或非法字符）。")
    if _BAD_SEGMENT.search(text) or text.endswith((" ", ".")):
        raise _bad("文件名不合法（不能包含路径分隔符或非法字符）。")
    stem = text.split(".", 1)[0].strip().casefold()
    if stem in _RESERVED_NAMES or re.match(r"^(com|lpt)[1-9]$", stem):
        raise _bad("文件名是系统保留名。")
    if text.startswith("."):
        raise _bad("文件名不能以点开头。")
    return text


def _normalize_rel(rel) -> list[str]:
    if not isinstance(rel, str) or not rel or len(rel) > 1024 or "\x00" in rel:
        raise _bad("相对路径不合法。")
    if rel.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", rel):
        raise _bad("相对路径不合法。")
    parts = rel.replace("\\", "/").split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise _bad("相对路径不能包含空段或 ..。")
    for part in parts:
        if len(part) > 255 or _BAD_SEGMENT.search(part) or part.endswith((" ", ".")):
            raise _bad("相对路径包含非法字符。")
    return parts


def _safe_child_path(root, rel, *, must_exist: bool = False) -> Path:
    parts = _normalize_rel(rel)
    try:
        root_path = Path(os.path.realpath(str(root)))
    except (OSError, ValueError):
        raise _bad("模型根目录不合法。") from None
    cur = root_path
    for part in parts:
        cur = cur / part
        try:
            info = cur.lstat()
        except OSError:
            if must_exist:
                raise CliError("not_found", f"模型文件不存在：{rel}") from None
            continue
        if _is_link_info(info):
            raise CliError("forbidden", f"不允许操作符号链接或联接点：{part}")
    try:
        resolved = Path(os.path.realpath(str(cur)))
    except (OSError, ValueError):
        raise _bad("路径无法解析。") from None
    if not pathsafe.is_within(root_path, resolved):
        raise CliError("forbidden", "路径越界：只允许操作当前模型目录内的文件。")
    return resolved


def _ensure_dir_no_links(root, rel_parts: list[str], *, create: bool = False) -> Path:
    try:
        root_path = Path(os.path.realpath(str(root)))
    except (OSError, ValueError):
        raise _bad("目标根目录不合法。") from None
    if root_path.exists():
        try:
            info = root_path.lstat()
        except OSError:
            info = None
        if info is not None and _is_link_info(info):
            raise CliError("forbidden", "模型根目录不能是符号链接或联接点。")
    cur = root_path
    for part in rel_parts:
        cur = cur / part
        info = None
        try:
            info = cur.lstat()
        except OSError:
            if create:
                try:
                    cur.mkdir()
                except OSError as exc:
                    raise CliError("io_error", f"无法创建目录：{cur}（{type(exc).__name__}）") from None
                info = None
            else:
                break
        if info is not None:
            if _is_link_info(info):
                raise CliError("forbidden", f"目标目录包含符号链接或联接点：{part}")
            if not stat.S_ISDIR(info.st_mode):
                raise _bad(f"目标路径中的 {part} 不是目录。")
    try:
        resolved = Path(os.path.realpath(str(cur)))
    except (OSError, ValueError):
        raise _bad("目标路径无法解析。") from None
    if not pathsafe.is_within(root_path, resolved):
        raise CliError("forbidden", "目标路径越界。")
    return resolved


def validate_target_subdir(raw) -> str:
    if not isinstance(raw, str):
        raise _bad("target_subdir 必须是相对路径字符串。")
    text = raw.strip()
    if not text or len(text) > 120 or any(ord(c) < 32 for c in text):
        raise _bad("target_subdir 不能为空且长度不超过 120。")
    if text.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", text):
        raise _bad("target_subdir 必须是相对路径。")
    parts = text.replace("\\", "/").split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise _bad("target_subdir 不能包含空段或 ..。")
    for part in parts:
        if len(part) > 120 or _BAD_SEGMENT.search(part) or part.endswith((" ", ".")) or part.startswith("."):
            raise _bad("target_subdir 包含非法目录名。")
        stem = part.split(".", 1)[0].strip().casefold()
        if stem in _RESERVED_NAMES or re.match(r"^(com|lpt)[1-9]$", stem):
            raise _bad("target_subdir 包含系统保留名。")
    return "/".join(parts)


def _models_root() -> Path:
    comfy = config.path("comfy_dir")
    if comfy is None:
        raise _bad("尚未配置 comfy_dir，无法定位当前实例 models 目录。")
    root = Path(os.path.realpath(str(comfy / "models")))
    if _is_bad_root(root):
        raise _bad("comfy_dir/models 不是合法的模型根目录。")
    return root


def _check_facade_write(facade, paths: list) -> None:
    if facade is None:
        return
    has = getattr(facade, "has", None)
    if callable(has):
        try:
            allowed = has("fs", "write")
        except Exception:
            allowed = False
        if not allowed:
            raise CliError("forbidden", "插件未声明模型目录写入权限（fs:write）。")
    write_roots = getattr(facade, "write_roots", None)
    if not callable(write_roots):
        return
    try:
        roots = [Path(r) for r in write_roots()]
    except Exception:
        roots = []
    for raw in paths:
        try:
            target = Path(os.path.realpath(str(raw)))
        except (OSError, ValueError):
            raise CliError("forbidden", "路径无法解析，拒绝写入。") from None
        if not any(pathsafe.is_within(root, target) for root in roots):
            raise CliError("forbidden", f"路径不在允许写入范围内：{Path(str(raw)).name}")


def _normalize_items(items) -> list[dict]:
    if not isinstance(items, (list, tuple)):
        raise _bad("items 必须是模型项列表。")
    if not items or len(items) > 1000:
        raise _bad("items 数量必须在 1..1000 之间。")
    entries: list[dict] = []
    lookup_ids: list[str] = []
    for raw in items:
        if not isinstance(raw, dict):
            raise _bad("items 项必须是对象。")
        raw_id = raw.get("id")
        root_id = raw.get("root_id")
        rel = raw.get("rel")
        if raw_id is not None and (not isinstance(raw_id, str) or len(raw_id) > 64):
            raise _bad("模型 id 不合法。")
        if root_id is not None and (not isinstance(root_id, str) or len(root_id) > 64):
            raise _bad("root_id 不合法。")
        if rel is not None and (not isinstance(rel, str) or len(rel) > 1024):
            raise _bad("rel 不合法。")
        if isinstance(root_id, str) and root_id and isinstance(rel, str) and rel:
            entry = {
                "id": raw_id if raw_id else _item_id(root_id, rel),
                "root_id": root_id,
                "rel": rel,
            }
            entries.append(entry)
        elif isinstance(raw_id, str) and raw_id:
            entry = {"id": raw_id, "root_id": None, "rel": None}
            entries.append(entry)
            lookup_ids.append(raw_id)
        else:
            raise _bad("每一项需要 id 或 root_id + rel。")
    if lookup_ids:
        _r, found, _e = _collect_items(parse_metadata=False, shared=True)
        by_id = {item["id"]: item for item in found}
        wanted = set(lookup_ids)
        for entry in entries:
            if entry["root_id"] is not None:
                continue
            item = by_id.get(entry["id"])
            if item is None:
                entry["missing"] = True
            else:
                entry["root_id"] = item["root_id"]
                entry["rel"] = item["rel"]
    return entries


def _entry_row(entry: dict) -> dict:
    row = {"id": entry.get("id") or "", "root_id": entry.get("root_id") or "", "rel": entry.get("rel") or ""}
    if entry.get("missing"):
        row["code"] = "not_found"
        row["error"] = "模型不存在或已被移动。"
    return row


# ---------------------------------------------------------------------------
# 整理：移动 / 回收站 / 恢复
# ---------------------------------------------------------------------------

def organize_move(items: list[dict], target_subdir: str, *, confirm: bool = False,
                  facade=None) -> dict:
    """把可写且非共享的模型移动到当前实例 models/<target_subdir>；不覆盖同名文件。"""
    if confirm is not True:
        raise _bad("移动模型需要 confirm: true。")
    subdir = validate_target_subdir(target_subdir)
    entries = _normalize_items(items)
    models_root = _models_root()
    sub_parts = subdir.split("/")
    target_planned = models_root.joinpath(*sub_parts)
    moved: list[dict] = []
    failed: list[dict] = []

    prepared: list[tuple[dict, dict, Path]] = []
    for entry in entries:
        if entry.get("missing"):
            failed.append(_entry_row(entry))
            continue
        try:
            _normalize_rel(entry["rel"])
        except CliError as exc:
            row = _entry_row(entry)
            row.update({"code": exc.code, "error": exc.message})
            failed.append(row)
            continue
        prepared.append((entry, {}, Path("")))

    roots = {r["id"]: r for r in model_roots(include_shared=True)}
    valid: list[tuple[dict, dict, Path]] = []
    for entry, _unused, _p in prepared:
        root = roots.get(entry["root_id"])
        if root is None:
            row = _entry_row(entry)
            row.update({"code": "root_not_found", "error": "模型根目录不存在。"})
            failed.append(row)
            continue
        if root.get("shared") or not root.get("writable"):
            row = _entry_row(entry)
            row.update({"code": "read_only", "error": "只读/共享模型目录不允许移动或删除。"})
            failed.append(row)
            continue
        try:
            src = _safe_child_path(root["root"], entry["rel"], must_exist=True)
            if not src.is_file():
                raise CliError("not_found", f"模型文件不存在：{entry['rel']}")
        except CliError as exc:
            row = _entry_row(entry)
            row.update({"code": exc.code, "error": exc.message})
            failed.append(row)
            continue
        valid.append((entry, root, src))

    if valid:
        _check_facade_write(facade, [target_planned] + [src for _e, _r, src in valid])
        try:
            if not models_root.exists():
                models_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CliError("io_error", f"无法创建模型目录：{models_root}（{type(exc).__name__}）") from None
        target_dir = _ensure_dir_no_links(models_root, sub_parts, create=True)
        for entry, _root, src in valid:
            name = src.name
            dst = target_dir / name
            if _path_key(src) == _path_key(dst):
                row = _entry_row(entry)
                row.update({"code": "same_path", "error": f"模型已在目标目录：{subdir}"})
                failed.append(row)
                continue
            if dst.exists() or dst.is_symlink():
                row = _entry_row(entry)
                row.update({"code": "file_exists", "error": f"目标位置已存在同名文件：{name}"})
                failed.append(row)
                continue
            try:
                shutil.move(str(src), str(dst))
            except OSError as exc:
                row = _entry_row(entry)
                row.update({"code": "io_error", "error": f"移动失败：{type(exc).__name__}: {exc}"})
                failed.append(row)
                continue
            moved.append({
                "id": entry["id"],
                "root_id": entry["root_id"],
                "rel": entry["rel"],
                "source_root_id": entry["root_id"],
                "source_rel": entry["rel"],
                "target_root_id": "models",
                "target_rel": f"{subdir}/{name}",
                "name": name,
            })
    else:
        target_dir = target_planned

    return {
        "moved": moved,
        "failed": failed,
        "target_subdir": subdir,
        "target_dir": str(target_dir),
        "counts": {"moved": len(moved), "failed": len(failed)},
    }


_trash_lock = threading.RLock()


def _trash_root() -> Path:
    return Path(os.path.realpath(str(config.state_dir("model_trash"))))


def _trash_token(batch: str, root_id: str, rel: str) -> str:
    return hashlib.sha1(f"{batch}\0{root_id}\0{rel}".encode("utf-8", "replace")).hexdigest()[:24]


def _new_trash_batch(trash_root: Path) -> str:
    base = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    with _trash_lock:
        batch = base
        index = 1
        while (trash_root / batch).exists():
            index += 1
            batch = f"{base}-{index}"
        return batch


def trash_models(items: list[dict], *, confirm: bool = False, facade=None) -> dict:
    """把可写且非共享的模型移入 `.state/model_trash/<batch>/<root_id>/<rel>`。"""
    if confirm is not True:
        raise _bad("移入回收站需要 confirm: true。")
    entries = _normalize_items(items)
    trash_root = _trash_root()
    batch = _new_trash_batch(trash_root)
    trashed: list[dict] = []
    failed: list[dict] = []
    roots = {r["id"]: r for r in model_roots(include_shared=True)}

    valid: list[tuple[dict, dict, Path]] = []
    for entry in entries:
        if entry.get("missing"):
            failed.append(_entry_row(entry))
            continue
        root = roots.get(entry["root_id"])
        if root is None:
            row = _entry_row(entry)
            row.update({"code": "root_not_found", "error": "模型根目录不存在。"})
            failed.append(row)
            continue
        if root.get("shared") or not root.get("writable"):
            row = _entry_row(entry)
            row.update({"code": "read_only", "error": "只读/共享模型目录不允许移动或删除。"})
            failed.append(row)
            continue
        if not _ROOT_ID_RE.match(entry["root_id"]):
            row = _entry_row(entry)
            row.update({"code": "bad_param", "error": "root_id 不合法。"})
            failed.append(row)
            continue
        try:
            src = _safe_child_path(root["root"], entry["rel"], must_exist=True)
            if not src.is_file():
                raise CliError("not_found", f"模型文件不存在：{entry['rel']}")
        except CliError as exc:
            row = _entry_row(entry)
            row.update({"code": exc.code, "error": exc.message})
            failed.append(row)
            continue
        valid.append((entry, root, src))

    if valid:
        planned = [trash_root / batch / e["root_id"] for e, _r, _s in valid]
        planned += [src for _e, _r, src in valid] + [trash_root]
        _check_facade_write(facade, planned)

        for entry, _root, src in valid:
            rel_parts = _normalize_rel(entry["rel"])
            trash_rel = f"{batch}/{entry['root_id']}/{entry['rel']}"
            try:
                dest = _safe_child_path(trash_root, trash_rel)
                _ensure_dir_no_links(trash_root, [batch, entry["root_id"]] + rel_parts[:-1], create=True)
            except CliError as exc:
                row = _entry_row(entry)
                row.update({"code": exc.code, "error": exc.message})
                failed.append(row)
                continue
            if dest.exists() or dest.is_symlink():
                row = _entry_row(entry)
                row.update({"code": "file_exists", "error": f"回收站中已存在同名文件：{dest.name}"})
                failed.append(row)
                continue
            try:
                size = src.stat().st_size
                shutil.move(str(src), str(dest))
            except OSError as exc:
                row = _entry_row(entry)
                row.update({"code": "io_error", "error": f"移入回收站失败：{type(exc).__name__}: {exc}"})
                failed.append(row)
                continue
            trashed.append({
                "id": _trash_token(batch, entry["root_id"], entry["rel"]),
                "model_id": entry["id"],
                "root_id": entry["root_id"],
                "rel": entry["rel"],
                "name": src.name,
                "size": int(size),
                "batch": batch,
                "trash_rel": trash_rel,
            })

    return {
        "trashed": trashed,
        "failed": failed,
        "batch": batch if trashed else None,
        "counts": {"trashed": len(trashed), "failed": len(failed)},
    }


def list_trash() -> dict:
    """列出回收站条目（按批次倒序）。"""
    trash_root = _trash_root()
    items: list[dict] = []
    batches: set[str] = set()
    if trash_root.is_dir():
        try:
            with os.scandir(trash_root) as it:
                batch_entries = sorted(it, key=lambda e: e.name, reverse=True)
        except OSError:
            batch_entries = []
        for batch_entry in batch_entries:
            try:
                batch_info = batch_entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if (not batch_entry.is_dir(follow_symlinks=False) or _is_link_info(batch_info)
                    or _is_hidden(batch_entry.name, batch_info)):
                continue
            batch = batch_entry.name
            try:
                with os.scandir(batch_entry.path) as it:
                    root_entries = sorted(it, key=lambda e: e.name)
            except OSError:
                continue
            for root_entry in root_entries:
                try:
                    root_info = root_entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if (not root_entry.is_dir(follow_symlinks=False) or _is_link_info(root_info)
                        or _is_hidden(root_entry.name, root_info) or not _ROOT_ID_RE.match(root_entry.name)):
                    continue
                root_id = root_entry.name
                stack = [(Path(root_entry.path), ())]
                while stack:
                    cur, rel_parts = stack.pop()
                    try:
                        with os.scandir(cur) as it:
                            entries = sorted(it, key=lambda e: e.name)
                    except OSError:
                        continue
                    for entry in entries:
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if _is_link_info(info) or _is_hidden(entry.name, info):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if len(rel_parts) + 1 > MAX_DEPTH:
                                continue
                            stack.append((Path(entry.path), rel_parts + (entry.name,)))
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        rel = "/".join(rel_parts + (entry.name,))
                        items.append({
                            "id": _trash_token(batch, root_id, rel),
                            "batch": batch,
                            "root_id": root_id,
                            "rel": rel,
                            "name": entry.name,
                            "size": int(info.st_size),
                            "mtime": int(info.st_mtime),
                        })
                        batches.add(batch)
    items.sort(key=lambda x: (x["batch"], x["root_id"], x["rel"]), reverse=True)
    return {"items": items, "total": len(items), "batches": sorted(batches, reverse=True)}


def _lookup_trash_entry(entry) -> dict:
    if isinstance(entry, str):
        token = entry.strip()
        if not token or len(token) > 128:
            raise _bad("回收站条目 ID 不合法。")
        for row in list_trash()["items"]:
            if row["id"] == token:
                return row
        raise CliError("not_found", f"回收站条目不存在：{token}")
    if not isinstance(entry, dict):
        raise _bad("回收站条目必须是对象或条目 ID。")
    batch = entry.get("batch")
    root_id = entry.get("root_id")
    rel = entry.get("rel")
    if not isinstance(batch, str) or not isinstance(root_id, str) or not isinstance(rel, str):
        token = entry.get("id")
        if isinstance(token, str):
            return _lookup_trash_entry(token)
        raise _bad("回收站条目缺少 batch / root_id / rel。")
    return {
        "id": _trash_token(batch, root_id, rel),
        "batch": batch,
        "root_id": root_id,
        "rel": rel,
        "name": posixpath.basename(rel),
    }


def restore_trash(entry=None, *, confirm: bool = False, facade=None) -> dict:
    """从回收站恢复到原模型根（仅可写且非共享根），不覆盖现有文件。"""
    if confirm is not True:
        raise _bad("恢复回收站条目需要 confirm: true。")
    if entry is None:
        raise _bad("缺少要恢复的回收站条目。")
    raw_entries = entry if isinstance(entry, list) else [entry]
    if not raw_entries or len(raw_entries) > 1000:
        raise _bad("恢复条目数量必须在 1..1000 之间。")
    trash_root = _trash_root()
    roots = {r["id"]: r for r in model_roots(include_shared=True)}
    restored: list[dict] = []
    failed: list[dict] = []
    prepared: list[tuple[dict, dict, Path, Path]] = []

    for raw in raw_entries:
        row = None
        try:
            row = _lookup_trash_entry(raw)
            batch = row["batch"]
            root_id = row["root_id"]
            rel = row["rel"]
            if (not _ROOT_ID_RE.match(root_id) or not batch or "/" in batch or "\\" in batch
                    or batch in (".", "..")):
                raise _bad("回收站条目路径不合法。")
            trash_path = _safe_child_path(trash_root, f"{batch}/{root_id}/{rel}", must_exist=True)
            if not trash_path.is_file():
                raise CliError("not_found", f"回收站文件不存在：{rel}")
            root = roots.get(root_id)
            if root is None:
                raise CliError("root_not_found", "原模型根目录不存在。")
            if root.get("shared") or not root.get("writable"):
                raise CliError("read_only", "只读/共享模型目录不允许恢复写入。")
            target = _safe_child_path(root["root"], rel)
            if target.exists() or target.is_symlink():
                raise CliError("file_exists", f"原位置已存在同名文件：{posixpath.basename(rel)}")
        except CliError as exc:
            out = {"id": row.get("id", "") if isinstance(row, dict) else "",
                   "code": exc.code, "error": exc.message}
            failed.append(out)
            continue
        prepared.append((row, root, trash_path, target))

    if prepared:
        _check_facade_write(facade, [p[2] for p in prepared] + [p[3] for p in prepared] + [trash_root])
        for row, root, trash_path, target in prepared:
            try:
                rel_parts = _normalize_rel(row["rel"])
                _ensure_dir_no_links(root["root"], rel_parts[:-1], create=True)
                if target.exists() or target.is_symlink():
                    raise CliError("file_exists", f"原位置已存在同名文件：{posixpath.basename(row['rel'])}")
                shutil.move(str(trash_path), str(target))
            except CliError as exc:
                failed.append({"id": row["id"], "code": exc.code, "error": exc.message})
                continue
            except OSError as exc:
                failed.append({"id": row["id"], "code": "io_error",
                               "error": f"恢复失败：{type(exc).__name__}: {exc}"})
                continue
            restored.append({
                "id": row["id"],
                "batch": row["batch"],
                "root_id": row["root_id"],
                "rel": row["rel"],
                "name": row["name"],
            })
            # 尽力清理空的回收站目录
            for parent in (trash_path.parent, trash_path.parent.parent):
                try:
                    parent.rmdir()
                except OSError:
                    break
    return {"restored": restored, "failed": failed,
            "counts": {"restored": len(restored), "failed": len(failed)}}


# ---------------------------------------------------------------------------
# 门面 HTTP（Civitai / HuggingFace）
# ---------------------------------------------------------------------------

class _FacadeHTTPError(Exception):
    def __init__(self, status: int = 0, code: str = ""):
        self.status = int(status or 0)
        self.code = str(code or "")
        super().__init__(f"http_{self.status}" if self.status else (self.code or "network"))


def _mapped_status_from_cli(exc: CliError) -> int | None:
    data = exc.data if isinstance(exc.data, dict) else {}
    status = data.get("status")
    if isinstance(status, int) and not isinstance(status, bool) and status > 0:
        return status
    code = str(exc.code or "")
    mapping = {
        "not_found": 404, "missing": 404,
        "unauthorized": 401, "invalid_key": 401,
        "forbidden": 403,
        "rate_limited": 429, "too_many_requests": 429,
        "too_large": 413, "response_too_large": 413,
        "http_404": 404, "http_401": 401, "http_403": 403, "http_429": 429,
    }
    return mapping.get(code)


def _facade_get_json(facade, url: str, *, headers: dict | None = None,
                     timeout: float = 15.0, max_bytes: int = MAX_JSON_BYTES):
    if facade is None:
        raise CliError("not_supported", "缺少网络门面，无法访问模型市场。")
    getter = getattr(facade, "http_get_json", None)
    requester = getattr(facade, "http_request", None)
    if not callable(getter) and not callable(requester):
        raise CliError("not_supported", "网络门面缺少 JSON 请求接口。")
    try:
        if callable(getter):
            return getter(url, headers=headers, timeout=timeout, max_bytes=max_bytes)
        res = requester(url, method="GET", headers=headers, timeout=timeout, max_bytes=max_bytes)
        status = int((res or {}).get("status") or 200)
        if not 200 <= status < 300:
            raise _FacadeHTTPError(status=status)
        body = (res or {}).get("body")
        if isinstance(body, (bytes, bytearray)):
            body = body.decode("utf-8")
        return json.loads(body)
    except _FacadeHTTPError:
        raise
    except CliError as exc:
        if exc.code == "permission_denied":
            raise CliError("forbidden", "插件缺少访问模型市场的权限或来源不在白名单。") from None
        if exc.code == "bad_param":
            raise
        status = _mapped_status_from_cli(exc)
        if status is not None:
            raise _FacadeHTTPError(status=status, code=exc.code) from None
        if exc.code in ("bad_response",):
            raise _FacadeHTTPError(status=0, code="bad_response") from None
        raise _FacadeHTTPError(status=0, code=exc.code or "network") from None
    except Exception as exc:  # noqa: BLE001 - FakeFacade / 传输异常统一映射
        status = getattr(exc, "status", None)
        if isinstance(status, int) and not isinstance(status, bool) and status > 0:
            raise _FacadeHTTPError(status=status, code=type(exc).__name__) from None
        code = getattr(exc, "code", None)
        if isinstance(code, int) and not isinstance(code, bool):
            raise _FacadeHTTPError(status=code) from None
        if isinstance(code, str) and code.isdigit():
            raise _FacadeHTTPError(status=int(code), code=type(exc).__name__) from None
        raise _FacadeHTTPError(status=0, code=type(exc).__name__) from None


def _civitai_error(exc: _FacadeHTTPError, *, token_used: bool = False) -> CliError:
    status = exc.status
    if status == 401:
        msg = "Civitai 令牌无效或缺少权限（401）。" if token_used else "该操作需要 Civitai 令牌（401）。"
        return CliError("unauthorized", msg, hint="检查 API Key 或改用公开模型。")
    if status == 403:
        return CliError("forbidden", "Civitai 拒绝访问（403）。", hint="稍后重试或确认模型可见性。")
    if status == 429:
        return CliError("rate_limited", "Civitai 请求过于频繁（429）。", hint="稍后重试。")
    if status == 413:
        return CliError("too_large", "Civitai 响应超过大小上限。")
    if status == 404:
        return CliError("not_found", "Civitai 资源不存在（404）。")
    if status >= 500:
        return CliError("http_failed", f"Civitai 服务暂时不可用（{status}）。", hint="稍后重试。")
    if status == 0 and exc.code == "bad_response":
        return CliError("bad_response", "Civitai 返回的数据格式不正确。")
    return CliError("http_failed", "Civitai 网络请求失败，请检查网络或代理。",
                    hint="确认可以访问 civitai.com / civitai.red 后重试。")


def _hf_error(exc: _FacadeHTTPError, *, repo: str = "", revision: str = "") -> CliError:
    status = exc.status
    if status == 404:
        target = f"{repo}@{revision}" if repo else "请求的资源"
        return CliError("not_found", f"HuggingFace 资源不存在（404）：{target}",
                        hint="确认仓库名、revision 或文件路径。")
    if status == 401:
        return CliError("unauthorized", "HuggingFace 需要登录或令牌（401）。")
    if status == 403:
        return CliError("forbidden", "HuggingFace 拒绝访问（403）。")
    if status == 429:
        return CliError("rate_limited", "HuggingFace 请求过于频繁（429）。", hint="稍后重试。")
    if status == 413:
        return CliError("too_large", "HuggingFace 响应超过大小上限。")
    if status >= 500:
        return CliError("http_failed", f"HuggingFace 服务暂时不可用（{status}）。")
    if status == 0 and exc.code == "bad_response":
        return CliError("bad_response", "HuggingFace 返回的数据格式不正确。")
    return CliError("http_failed", "HuggingFace 网络请求失败，请检查网络或启用镜像。",
                    hint="可在插件设置开启 hf_mirror 或稍后重试。")


def _validate_token(token) -> str | None:
    if token is None or token == "":
        return None
    if (not isinstance(token, str) or len(token) > 1024
            or any(ord(c) < 33 or ord(c) > 126 for c in token)):
        raise _bad("令牌格式不合法。")
    return token


# ---------------------------------------------------------------------------
# Civitai
# ---------------------------------------------------------------------------

def _safe_int(value, *, max_value: int = 2 ** 53 - 1, min_value: int = 0) -> int | None:
    if type(value) is int and min_value <= value <= max_value:
        return value
    return None


def _safe_text(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = "".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in value)
    return " ".join(text.split()).strip()[:limit]


def _safe_bool(value) -> bool:
    return value is True


def _valid_https_origin(url: str, hosts: tuple[str, ...], *, allow_subdomains: tuple[str, ...] = ()) -> bool:
    if not isinstance(url, str) or not url or len(url) > 2048 or any(c.isspace() or ord(c) < 32 for c in url):
        return False
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname:
            return False
        if parsed.username is not None or parsed.password is not None:
            return False
        host = parsed.hostname.lower()
        if host in hosts:
            return True
        for suffix in allow_subdomains:
            if host == suffix or host.endswith("." + suffix):
                return True
        return False
    except ValueError:
        return False


def _valid_civitai_url(url: str) -> bool:
    return _valid_https_origin(url, ("civitai.com", "civitai.red"), allow_subdomains=("civitai.com",))


def _project_civitai_file(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    fid = _safe_int(raw.get("id"), min_value=1)
    if fid is None:
        return None
    size_kb = raw.get("sizeKB")
    if isinstance(size_kb, (int, float)) and not isinstance(size_kb, bool) and size_kb >= 0 and size_kb < 1e9:
        size_kb = round(float(size_kb), 2)
    else:
        size_kb = None
    hashes_out: dict = {}
    hashes = raw.get("hashes")
    if isinstance(hashes, dict):
        for key in ("SHA256", "sha256", "Sha256"):
            value = hashes.get(key)
            if isinstance(value, str) and _SHA_RE.match(value.lower()):
                hashes_out["SHA256"] = value.lower()
                break
    row = {
        "id": fid,
        "name": _safe_text(raw.get("name"), 200),
        "sizeKB": size_kb,
        "type": _safe_text(raw.get("type"), 32),
        "hashes": hashes_out,
    }
    download_url = raw.get("downloadUrl")
    if isinstance(download_url, str) and _valid_civitai_url(download_url):
        row["downloadUrl"] = download_url
    return row


def _project_civitai_version(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    vid = _safe_int(raw.get("id"), min_value=1)
    if vid is None:
        return None
    files = []
    raw_files = raw.get("files")
    if isinstance(raw_files, list):
        for item in raw_files[:10]:
            projected = _project_civitai_file(item)
            if projected is not None:
                files.append(projected)
    return {
        "id": vid,
        "name": _safe_text(raw.get("name"), 120),
        "baseModel": _safe_text(raw.get("baseModel"), 60),
        "files": files,
    }


def _project_creator(raw) -> str:
    if isinstance(raw, dict):
        return _safe_text(raw.get("username"), 64)
    return _safe_text(raw, 64)


def _project_stats(raw) -> dict:
    out: dict = {}
    if isinstance(raw, dict):
        for key in ("downloadCount", "thumbsUpCount", "thumbsDownCount", "commentCount",
                    "favoriteCount", "ratingCount"):
            value = _safe_int(raw.get(key))
            if value is not None:
                out[key] = value
    return out


def _project_civitai_model(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    mid = _safe_int(raw.get("id"), min_value=1)
    if mid is None:
        return None
    versions = []
    raw_versions = raw.get("versions")
    if isinstance(raw_versions, list):
        for item in raw_versions[:20]:
            projected = _project_civitai_version(item)
            if projected is not None:
                versions.append(projected)
    return {
        "id": mid,
        "name": _safe_text(raw.get("name"), 200),
        "type": _safe_text(raw.get("type"), 40),
        "nsfw": _safe_bool(raw.get("nsfw")),
        "creator": _project_creator(raw.get("creator")),
        "stats": _project_stats(raw.get("stats")),
        "versions": versions,
    }


def _validate_civitai_search_args(query, limit, cursor, types, sort, period) -> tuple[str, int, str | None, list[str], str, str]:
    if not isinstance(query, str) or len(query) > 120 or any(ord(c) < 32 for c in query):
        raise _bad("query 必须是不超过 120 字的文本。")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise _bad("limit 必须是 1..100 的整数。")
    if cursor is not None and cursor != "":
        if (not isinstance(cursor, str) or len(cursor) > 512
                or any(ord(c) < 33 or ord(c) > 126 for c in cursor)):
            raise _bad("cursor 不合法。")
        cursor_value = cursor
    else:
        cursor_value = None
    if types is None:
        type_list: list[str] = []
    elif isinstance(types, str):
        type_list = [t.strip() for t in types.split(",") if t.strip()]
    elif isinstance(types, (list, tuple)):
        if any(not isinstance(t, str) for t in types):
            raise _bad("types 必须是字符串列表。")
        type_list = [t.strip() for t in types if t.strip()]
    else:
        raise _bad("types 必须是字符串或列表。")
    if any(t not in CIVITAI_TYPES for t in type_list):
        raise _bad("types 包含不支持的模型类型。")
    if len(type_list) > len(CIVITAI_TYPES):
        raise _bad("types 数量过多。")
    type_list = list(dict.fromkeys(type_list))
    if sort is None:
        sort = "Most Downloaded"
    if sort not in CIVITAI_SORTS:
        raise _bad("sort 不合法。")
    if period is None:
        period = "AllTime"
    if period not in CIVITAI_PERIODS:
        raise _bad("period 不合法。")
    return query.strip(), limit, cursor_value, type_list, sort, period


def civitai_search(facade, query, *, limit: int = 20, cursor=None, types=None,
                   sort: str = "Most Downloaded", period: str = "AllTime") -> dict:
    text, limit, cursor_value, type_list, sort, period = _validate_civitai_search_args(
        query, limit, cursor, types, sort, period)
    params: list[tuple[str, str]] = [("limit", str(limit)), ("sort", sort), ("period", period)]
    if text:
        params.append(("query", text))
    if cursor_value:
        params.append(("cursor", cursor_value))
    for item in type_list:
        params.append(("types", item))
    qs = urlencode(params)
    data = None
    last_exc: _FacadeHTTPError | None = None
    for base in ("https://civitai.com", "https://civitai.red"):
        url = f"{base}/api/v1/models?{qs}"
        try:
            data = _facade_get_json(facade, url, headers={"Accept": "application/json"},
                                    timeout=15.0, max_bytes=MAX_JSON_BYTES)
            break
        except _FacadeHTTPError as exc:
            last_exc = exc
            if base == "https://civitai.com" and (exc.status in (0, 403, 429) or exc.status >= 500):
                continue
            raise _civitai_error(exc) from None
    if data is None:
        raise _civitai_error(last_exc or _FacadeHTTPError(0, "network"))
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise CliError("bad_response", "Civitai 搜索返回格式不正确。")
    items = []
    for row in data["items"]:
        projected = _project_civitai_model(row)
        if projected is not None:
            items.append(projected)
        if len(items) >= limit:
            break
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    next_cursor = meta.get("nextCursor")
    if isinstance(next_cursor, str) and next_cursor and len(next_cursor) <= 512:
        next_cursor = "".join(ch for ch in next_cursor if 32 <= ord(ch) < 127) or None
    else:
        next_cursor = None
    return {"items": items, "nextCursor": next_cursor, "source": "civitai"}


def _civitai_headers(token) -> dict:
    headers = {"Accept": "application/json"}
    clean = _validate_token(token)
    if clean:
        headers["Authorization"] = f"Bearer {clean}"
    return headers


def _project_match_version(raw: dict, model_id: int | None) -> dict:
    vid = _safe_int(raw.get("id"), min_value=1)
    if vid is None:
        raise CliError("bad_response", "Civitai 匹配返回缺少版本 ID。")
    files = []
    raw_files = raw.get("files")
    if isinstance(raw_files, list):
        for item in raw_files[:10]:
            projected = _project_civitai_file(item)
            if projected is not None:
                files.append(projected)
    triggers: list[str] = []
    raw_triggers = raw.get("triggerWords")
    if isinstance(raw_triggers, list):
        for word in raw_triggers[:30]:
            text = _safe_text(word, 80)
            if text and text not in triggers:
                triggers.append(text)
    version = {
        "id": vid,
        "name": _safe_text(raw.get("name"), 120),
        "baseModel": _safe_text(raw.get("baseModel"), 60),
        "modelId": _safe_int(raw.get("modelId"), min_value=1) or model_id,
        "files": files,
    }
    if triggers:
        version["triggerWords"] = triggers[:30]
    return version


def civitai_match_by_hash(facade, sha256, *, token=None) -> dict:
    if not isinstance(sha256, str) or not _SHA_RE.match(sha256.strip().lower()):
        raise _bad("sha256 必须是 64 位十六进制。")
    digest = sha256.strip().lower()
    headers = _civitai_headers(token)
    url = f"https://civitai.com/api/v1/model-versions/by-hash/{digest}"
    try:
        data = _facade_get_json(facade, url, headers=headers, timeout=15.0, max_bytes=MAX_JSON_BYTES)
    except _FacadeHTTPError as exc:
        if exc.status == 404:
            return {"found": False, "status": 404}
        raise _civitai_error(exc, token_used=bool(_validate_token(token))) from None
    if isinstance(data, dict) and data.get("found") is False and data.get("status") == 404:
        return {"found": False, "status": 404}
    if not isinstance(data, dict):
        raise CliError("bad_response", "Civitai 匹配返回格式不正确。")
    model_raw = data.get("model") if isinstance(data.get("model"), dict) else {}
    model_id = _safe_int(model_raw.get("id"), min_value=1)
    version = _project_match_version(data, model_id)
    model = {
        "id": model_id or version.get("modelId") or 0,
        "name": _safe_text(model_raw.get("name"), 200),
        "type": _safe_text(model_raw.get("type"), 40),
    }
    return {"found": True, "status": 200, "model": model, "version": version}


def civitai_model_detail(facade, model_id, *, token=None) -> dict:
    if isinstance(model_id, str) and model_id.isdigit() and len(model_id) <= 18:
        mid = int(model_id)
    elif type(model_id) is int:
        mid = model_id
    else:
        raise _bad("model_id 必须是正整数。")
    if mid <= 0 or mid > 2 ** 53 - 1:
        raise _bad("model_id 超出范围。")
    headers = _civitai_headers(token)
    url = f"https://civitai.com/api/v1/models/{mid}"
    try:
        data = _facade_get_json(facade, url, headers=headers, timeout=15.0, max_bytes=MAX_JSON_BYTES)
    except _FacadeHTTPError as exc:
        if exc.status == 404:
            return {"found": False, "status": 404}
        raise _civitai_error(exc, token_used=bool(_validate_token(token))) from None
    model = _project_civitai_model(data)
    if model is None:
        raise CliError("bad_response", "Civitai 模型详情格式不正确。")
    return {"found": True, "status": 200, "model": model}


# ---------------------------------------------------------------------------
# HuggingFace
# ---------------------------------------------------------------------------

def _validate_repo(repo) -> str:
    if not isinstance(repo, str) or len(repo) > 200 or not _REPO_RE.match(repo):
        raise _bad("repo 格式必须是 owner/name。")
    if any(part in (".", "..") for part in repo.split("/")):
        raise _bad("repo 格式不合法。")
    return repo


def _validate_revision(revision) -> str:
    if not isinstance(revision, str) or not _REV_RE.match(revision) or revision in (".", ".."):
        raise _bad("revision 格式不合法。")
    return revision


def _valid_rel_path(raw) -> bool:
    if not isinstance(raw, str) or not raw or len(raw) > 512 or "\x00" in raw:
        return False
    if raw.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", raw) or "\\" in raw:
        return False
    parts = raw.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    for part in parts:
        if len(part) > 200 or _BAD_SEGMENT.search(part):
            return False
    return True


def _hf_base(mirror) -> str:
    if type(mirror) is not bool:
        raise _bad("mirror 必须是布尔值。")
    return "https://hf-mirror.com" if mirror else "https://huggingface.co"


def resolve_url(mirror, repo, revision, path) -> str:
    base = _hf_base(mirror)
    repo = _validate_repo(repo)
    revision = _validate_revision(revision)
    if not _valid_rel_path(path):
        raise _bad("文件路径不合法。")
    owner, name = repo.split("/")
    quoted = "/".join(quote(part, safe="-_.~") for part in path.split("/"))
    return (f"{base}/{quote(owner, safe='-_.~')}/{quote(name, safe='-_.~')}"
            f"/resolve/{quote(revision, safe='-_.~')}/{quoted}")


def hf_resolve_url(repo, path, *, revision: str = "main", mirror: bool = False) -> str:
    return resolve_url(mirror, repo, revision, path)


def hf_search(facade, query, *, limit: int = 20, mirror: bool = False) -> dict:
    base = _hf_base(mirror)
    if not isinstance(query, str) or len(query) > 120 or any(ord(c) < 32 for c in query):
        raise _bad("query 必须是不超过 120 字的文本。")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise _bad("limit 必须是 1..100 的整数。")
    params = [("limit", str(limit)), ("sort", "downloads"), ("direction", "-1")]
    text = query.strip()
    if text:
        params.insert(0, ("search", text))
    url = f"{base}/api/models?{urlencode(params)}"
    try:
        data = _facade_get_json(facade, url, headers={"Accept": "application/json"},
                                timeout=15.0, max_bytes=MAX_JSON_BYTES)
    except _FacadeHTTPError as exc:
        raise _hf_error(exc) from None
    if not isinstance(data, list):
        raise CliError("bad_response", "HuggingFace 搜索返回格式不正确。")
    items = []
    for row in data:
        if not isinstance(row, dict):
            continue
        model_id = row.get("id")
        if not isinstance(model_id, str) or not _REPO_RE.match(model_id) or len(model_id) > 200:
            continue
        tags = []
        raw_tags = row.get("tags")
        if isinstance(raw_tags, list):
            for tag in raw_tags[:20]:
                text_tag = _safe_text(tag, 40)
                if text_tag:
                    tags.append(text_tag)
        items.append({
            "id": model_id,
            "downloads": _safe_int(row.get("downloads")) or 0,
            "likes": _safe_int(row.get("likes")) or 0,
            "tags": tags,
            "pipeline_tag": _safe_text(row.get("pipeline_tag"), 50),
            "updated": _safe_text(row.get("updated"), 40),
        })
        if len(items) >= limit:
            break
    return {"items": items, "total": len(items), "mirror": mirror}


def hf_files(facade, repo, *, revision: str = "main", mirror: bool = False) -> dict:
    base = _hf_base(mirror)
    repo = _validate_repo(repo)
    revision = _validate_revision(revision)
    quoted_repo = "/".join(quote(part, safe="-_.~") for part in repo.split("/"))
    url = f"{base}/api/models/{quoted_repo}/tree/{quote(revision, safe='-_.~')}?recursive=true"
    try:
        data = _facade_get_json(facade, url, headers={"Accept": "application/json"},
                                timeout=15.0, max_bytes=MAX_JSON_BYTES)
    except _FacadeHTTPError as exc:
        raise _hf_error(exc, repo=repo, revision=revision) from None
    if not isinstance(data, list):
        raise CliError("bad_response", "HuggingFace 文件列表返回格式不正确。")
    files = []
    truncated = False
    for row in data:
        if not isinstance(row, dict):
            continue
        if row.get("type") not in (None, "file"):
            continue
        path = row.get("path")
        if not isinstance(path, str) or not _valid_rel_path(path):
            continue
        size = _safe_int(row.get("size"))
        if size is None:
            continue
        entry: dict = {"path": path, "size": size}
        lfs = row.get("lfs")
        if isinstance(lfs, dict):
            lfs_out: dict = {}
            oid = lfs.get("oid")
            if isinstance(oid, str) and _SHA_RE.match(oid.lower()):
                lfs_out["oid"] = oid.lower()
            lfs_size = _safe_int(lfs.get("size"))
            if lfs_size is not None:
                lfs_out["size"] = lfs_size
            if lfs_out:
                entry["lfs"] = lfs_out
        files.append(entry)
        if len(files) >= 5000:
            truncated = True
            break
    files.sort(key=lambda x: x["path"].casefold())
    return {
        "repo": repo,
        "revision": revision,
        "mirror": mirror,
        "files": files,
        "total": len(files),
        "truncated": truncated,
    }


# ---------------------------------------------------------------------------
# 下载地址构造与入队
# ---------------------------------------------------------------------------

def _validate_version_id(value) -> int:
    if type(value) is int:
        vid = value
    elif isinstance(value, str) and value.strip().isdigit() and len(value.strip()) <= 18:
        vid = int(value.strip())
    else:
        raise _bad("version_id 必须是正整数。")
    if vid <= 0 or vid > 2 ** 53 - 1:
        raise _bad("version_id 超出范围。")
    return vid


def _validate_http_url(url, *, name: str = "url") -> str:
    if not isinstance(url, str) or not url or len(url) > 2048:
        raise _bad(f"{name} 必须是 http/https 地址。")
    if any(c.isspace() or ord(c) < 32 for c in url):
        raise _bad(f"{name} 不能包含空白或控制字符。")
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise _bad(f"{name} 必须是 http/https 地址。")
        if parsed.username is not None or parsed.password is not None:
            raise _bad(f"{name} 不能内嵌凭据。")
    except ValueError:
        raise _bad(f"{name} 不合法。") from None
    return url


def build_download_request(provider, *, version_id=None, file_id=None, download_url=None,
                           filename=None, token=None, repo=None, path=None,
                           revision: str = "main", mirror: bool = False, url=None,
                           id=None, versionId=None, file=None) -> dict:
    """构造下载请求（URL / 文件名 / 可选请求头）；令牌只出现在 headers。"""
    name = str(provider or "").strip().lower()
    clean_token = _validate_token(token)
    if name == "civitai":
        if isinstance(file, dict):
            if download_url is None:
                download_url = file.get("downloadUrl")
            if filename is None:
                filename = file.get("name")
            if file_id is None:
                file_id = file.get("id")
        candidate = version_id if version_id is not None else (
            versionId if versionId is not None else id)
        vid = _validate_version_id(candidate) if candidate is not None else None
        if vid is None and download_url is None:
            raise _bad("Civitai 下载需要 version_id 或 download_url。")
        if vid is None and (not isinstance(download_url, str) or not _valid_civitai_url(download_url)):
            raise _bad("Civitai 下载地址不在允许来源内。")
        if file_id is not None:
            _validate_version_id(file_id)
        fname = safe_filename(filename) if filename is not None else ""
        if not fname:
            raise _bad("缺少下载文件名。")
        target_url = f"https://civitai.com/api/download/models/{vid}" if vid is not None else download_url
        result = {"url": target_url, "filename": fname}
        if clean_token:
            result["headers"] = {"Authorization": f"Bearer {clean_token}"}
        return result
    if name in ("hf", "huggingface"):
        if clean_token:
            raise _bad("token 仅支持 Civitai 下载。")
        repo_value = _validate_repo(repo)
        revision_value = _validate_revision(revision)
        if not _valid_rel_path(path):
            raise _bad("文件路径不合法。")
        fname = safe_filename(filename if filename is not None else posixpath.basename(path))
        return {"url": resolve_url(mirror, repo_value, revision_value, path), "filename": fname}
    if name == "direct":
        if clean_token:
            raise _bad("token 仅支持 Civitai 下载。")
        target_url = _validate_http_url(url if url is not None else download_url)
        if filename is None:
            raise _bad("缺少下载文件名。")
        return {"url": target_url, "filename": safe_filename(filename)}
    raise _bad("provider 必须是 civitai / hf / direct。")


def models_dir() -> Path:
    return _models_root()


def download_target_dir(category) -> Path:
    cat = canonical_category(category)
    if cat is None:
        raise _bad("未知模型分类。")
    root = _models_root()
    return root / cat


def _redact_url(url: str) -> str:
    try:
        parsed = urlsplit(url)
        if not parsed.query:
            return url
        pairs = []
        from urllib.parse import parse_qsl
        for key, value in parse_qsl(parsed.query, keep_blank_values=True):
            if key.lower() in ("token", "api_key", "key", "signature", "sig", "auth"):
                pairs.append((key, "<已隐藏>"))
            else:
                pairs.append((key, value))
        return parsed._replace(query=urlencode(pairs)).geturl()
    except Exception:
        return url


def _public_job(job):
    if not isinstance(job, dict):
        return job
    out = {}
    for key, value in job.items():
        text = str(key)
        if text.startswith("_") or text.lower() in ("headers", "token", "authorization"):
            continue
        if text == "url" and isinstance(value, str):
            value = _redact_url(value)
        out[key] = value
    return out


def enqueue_download(ctx=None, *, provider: str = "direct", url: str, filename: str,
                     target_dir=None, category=None, target_category=None,
                     confirm: bool = False, headers: dict | None = None,
                     expected_sha256: str | None = None, overwrite: bool = False,
                     size_limit: int | None = None) -> dict:
    """校验目标目录/文件名/请求头后通过宿主下载队列入队（不复制队列实现）。"""
    if confirm is not True:
        raise _bad("入队下载需要 confirm: true。")
    name = str(provider or "").strip().lower()
    if name not in ("civitai", "hf", "huggingface", "direct"):
        raise _bad("provider 必须是 civitai / hf / direct。")
    url = _validate_http_url(url)
    if name == "civitai":
        if not _valid_civitai_url(url):
            raise _bad("Civitai 下载地址不在允许来源内。")
    elif name in ("hf", "huggingface"):
        if not _valid_https_origin(url, ("huggingface.co", "hf-mirror.com")):
            raise _bad("HuggingFace 下载地址不在允许来源内。")
    filename = safe_filename(filename)

    cat_raw = category if category is not None else target_category
    cat = canonical_category(cat_raw) if cat_raw is not None else None
    if cat_raw is not None and cat is None:
        raise _bad("category 必须是已知模型分类。")
    models_root = _models_root()
    if target_dir is not None:
        try:
            planned = Path(os.path.realpath(str(target_dir)))
        except (OSError, ValueError):
            raise _bad("target_dir 不合法。") from None
        if not pathsafe.is_within(models_root, planned):
            raise CliError("forbidden", "下载目录必须在当前实例 comfy_dir/models 内。")
        rel_parts = planned.relative_to(models_root).parts
        if not rel_parts:
            raise _bad("下载目录必须是 models 下的分类目录。")
        first_cat = canonical_category(rel_parts[0])
        if first_cat is None:
            raise _bad("下载目录必须位于已知分类目录下。")
        if cat is None:
            cat = first_cat
        elif first_cat != cat:
            raise CliError("forbidden", "下载目录与目标分类不一致。")
        target = planned
        check_parts = list(rel_parts)
    else:
        if cat is None:
            raise _bad("category 必须是已知模型分类。")
        target = models_root / cat
        check_parts = [cat]
    _ensure_dir_no_links(models_root, check_parts, create=False)

    clean_headers: dict[str, str] = {}
    if headers:
        if not isinstance(headers, dict):
            raise _bad("headers 必须是对象。")
        for key, value in headers.items():
            lowered = str(key).lower()
            if lowered not in ("authorization", "accept", "user-agent"):
                raise _bad("不支持的请求头。")
            if lowered == "authorization" and name != "civitai":
                raise _bad("Authorization 仅支持 Civitai 下载。")
            text = str(value)
            if "\r" in text or "\n" in text or len(text) > 4096:
                raise _bad("请求头不合法。")
            clean_headers[str(key)] = text

    sha = None
    if expected_sha256 not in (None, ""):
        if not isinstance(expected_sha256, str):
            raise _bad("expected_sha256 必须是 64 位十六进制。")
        sha = expected_sha256.strip().lower()
        if not _SHA_RE.match(sha):
            raise _bad("expected_sha256 必须是 64 位十六进制。")
    if size_limit is not None:
        if type(size_limit) is not int or not 1 <= size_limit <= 200 * 1024 ** 3:
            raise _bad("size_limit 不合法。")
    if not isinstance(overwrite, bool):
        raise _bad("overwrite 必须是布尔值。")

    enqueue_fn = getattr(ctx, "enqueue_download", None) if ctx is not None else None
    if callable(enqueue_fn):
        job = enqueue_fn(url, str(target), filename, expected_sha256=sha,
                         headers=clean_headers or None, size_limit=size_limit,
                         overwrite=overwrite)
    else:
        job = downloads.enqueue(url, str(target), filename, expected_sha256=sha,
                                headers=clean_headers or None, size_limit=size_limit,
                                overwrite=overwrite)
    return _public_job(job)
