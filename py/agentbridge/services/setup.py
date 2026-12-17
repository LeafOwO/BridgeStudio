"""首次设置：探测 ComfyUI / 扫描工作流与 LoRA / 批量导入并自动推断字段。

`setup import` 做的事：UI json → API graph（tools/ui2api.py）→ 自动补
SaveImage/Ksampler 缺省值 → 推断 fields → 注册。推断不出来的会在
`notes` 里写清楚，不做静默猜测。
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

from .. import config, pathsafe, registry
from ..comfy import ComfyClient
from ..output import CliError, E_BAD_PARAM, E_NOT_FOUND, emit_ok

COMMON_ROOTS = [
    "~/ComfyUI",
    "~/comfyui",
    "~/Documents/ComfyUI",
    "~/Desktop/ComfyUI",
]

COMFY_USER_SCAN_DEPTH = 3
COMFY_USER_SCAN_MAX_DIRS = 3000
COMFY_SCAN_TOTAL_SECONDS = 6.0
COMFY_USER_SCAN_SECONDS = 4.0
_COMFY_SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "site-packages", "windows", "program files", "program files (x86)",
    "programdata", "appdata", "$recycle.bin", "system volume information",
    ".cache", "models", "output", "outputs", "temp", "tmp",
}
MAX_WORKFLOW_BYTES = 20 * 1024 * 1024
_UPLOAD_BAD_NAME = re.compile(r'[\x00-\x1f\x7f<>:"|?*]')

SAMPLERS = ("KSampler", "KSamplerAdvanced")
TEXT_ENCODERS = ("CLIPTextEncode", "CLIPTextEncodeSDXL", "BNK_CLIPTextEncodeAdvanced")
LATENTS = ("EmptyLatentImage", "EmptySD3LatentImage", "EmptyFlux2LatentImage")
LORA_LOADERS = ("Lora Loader (LoraManager)", "LoraLoader", "LoraLoaderModelOnly")
UNET_LOADERS = ("UNETLoader", "CheckpointLoaderSimple")
VIDEO_LOADERS = (
    "LoadVideo", "VHS_LoadVideo", "VHS_LoadVideoPath",
    "VHS_LoadVideoFFmpeg", "VHS_LoadVideoFFmpegPath", "VHS_LoadImages",
)
VIDEO_OUTPUTS = ("VHS_VideoCombine", "SaveVideo", "SaveAnimatedWEBP", "SaveAnimatedPNG")
VIDEO_LOADER_FIELDS = (
    ("video", "输入视频", "text", {}),
    ("video_path", "输入视频路径", "text", {}),
    ("video_file", "输入视频文件", "text", {}),
    ("force_rate", "读取帧率", "float", {"min": 0, "max": 240, "step": 0.01}),
    ("force_size", "视频缩放模式", "text", {}),
    ("custom_width", "视频宽", "int", {"min": 64, "max": 8192, "step": 1}),
    ("custom_height", "视频高", "int", {"min": 64, "max": 8192, "step": 1}),
    ("frame_load_cap", "最多读取帧数", "int", {"min": 0, "max": 100000, "step": 1}),
    ("skip_first_frames", "跳过开头帧数", "int", {"min": 0, "max": 100000, "step": 1}),
    ("select_every_nth", "每 N 帧取 1", "int", {"min": 1, "max": 1000, "step": 1}),
)
VIDEO_OUTPUT_FIELDS = (
    ("frame_rate", "输出帧率", "float", {"min": 1, "max": 240, "step": 0.01}),
    ("format", "输出格式", "text", {}),
    ("filename_prefix", "输出文件名前缀", "text", {}),
    ("loop_count", "循环次数", "int", {"min": 0, "max": 100, "step": 1}),
    ("pingpong", "往返循环", "bool", {}),
    ("crf", "CRF 质量", "int", {"min": 0, "max": 51, "step": 1}),
)

# 规模与并发上限（2026-11 性能修复）：设置向导会 rglob + 逐个解析 JSON。
# 大目录（用户把整个模型盘当 workflows）以前能一次扫几万个文件把面板拖死。
SCAN_MAX_FILES = 2000
SCAN_MAX_BYTES = 32 * 1024 * 1024   # 单次扫描最多读 32 MB 工作流 JSON
SCAN_MAX_DIRS = 4000                 # 单次扫描最多进入 4000 个目录（防深层噪声目录）
SCAN_MAX_DEPTH = 32                  # 支持嵌套文件夹，同时限制最大深度
SCAN_TIME_BUDGET = 4.0               # 目录遍历时间预算（秒），到达预算标 truncated
SCAN_CACHE_TTL = 45.0                # 结果缓存 45s；目录 mtime 变了立即失效
SCAN_CONCURRENCY = 3                 # 同时最多 3 个扫描
FRAMEWORK_WORKFLOW_LABEL = "框架基础工作流"
_WORKFLOW_SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "site-packages", ".pytest_cache", ".cache",
}
MAX_IMPORT_ITEMS = 200               # 一次保存/导入最多 200 个工作流
IMPORT_CONCURRENCY = 2               # 同时最多 2 个 UI→API 子进程
LOADER_CACHE_TTL = 60.0              # detect_lora_loaders 正常缓存 60s
LOADER_MISS_TTL = 15.0               # ComfyUI 离线/没装节点时 15s 后重试

_scan_slots = threading.BoundedSemaphore(SCAN_CONCURRENCY)
_import_slots = threading.BoundedSemaphore(IMPORT_CONCURRENCY)
_setup_save_lock = threading.RLock()
_scan_cache_lock = threading.Lock()
_scan_cache: dict[tuple, tuple[float, dict]] = {}
_default_bases_cache: tuple[str, float, list[str]] | None = None
_default_bases_lock = threading.Lock()
_loader_cache_lock = threading.Lock()
_loader_cache: tuple[float, list[dict]] | None = None


class ScanBusy(RuntimeError):
    """扫描槽已满且没有可用的旧结果。"""



def _looks_like_comfy(p: Path) -> bool:
    try:
        return (p / "main.py").is_file() and (p / "comfy").is_dir()
    except OSError:
        return False


def _entry_is_link_or_reparse(entry: os.DirEntry) -> bool:
    """符号链接 / Windows junction 等重解析点一律不跟。"""
    try:
        if entry.is_symlink():
            return True
        if os.name == "nt":
            st = entry.stat(follow_symlinks=False)
            attrs = getattr(st, "st_file_attributes", 0)
            if attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
                return True
    except (OSError, ValueError):
        return True
    return False


def _user_scan_roots() -> list[Path]:
    """用户常见目录：Downloads / Desktop / Documents 及 OneDrive 变体。"""
    roots: list[Path] = []
    seen: set[str] = set()

    def add_root(p: Path) -> None:
        try:
            key = os.path.normcase(os.path.abspath(str(p.expanduser())))
        except (OSError, RuntimeError, ValueError):
            return
        if key in seen:
            return
        seen.add(key)
        roots.append(p.expanduser())

    try:
        home = Path.home()
    except (OSError, RuntimeError):
        home = None
    if home is not None:
        for sub in ("Downloads", "Desktop", "Documents"):
            add_root(home / sub)

    one_drives: list[Path] = []
    for key in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        raw = str(os.environ.get(key) or "").strip()
        if raw:
            one_drives.append(Path(raw))
    if home is not None:
        one_drives.append(home / "OneDrive")
    for base in one_drives:
        for sub in ("Downloads", "Desktop", "Documents"):
            add_root(base / sub)
        add_root(base)
    return roots


def _scan_user_comfy_dirs(add, deadline: float) -> None:
    """有界浅层扫描用户目录，最多 3 层 / 3000 个目录 / 到达 deadline。"""
    visited = 0
    for root in _user_scan_roots():
        if visited >= COMFY_USER_SCAN_MAX_DIRS or time.time() >= deadline:
            break
        try:
            if root.is_symlink() or not root.is_dir():
                continue
            resolved = root.resolve()
        except (OSError, RuntimeError):
            continue
        stack: list[tuple[Path, int]] = [(resolved, 0)]
        while stack and visited < COMFY_USER_SCAN_MAX_DIRS and time.time() < deadline:
            current, depth = stack.pop()
            visited += 1
            if _looks_like_comfy(current):
                add(current, "用户目录扫描")
                inner = current / "ComfyUI"
                try:
                    if inner.is_dir():
                        add(inner, "用户目录扫描")
                except OSError:
                    pass
                continue
            if depth >= COMFY_USER_SCAN_DEPTH:
                continue
            priority: list[Path] = []
            normal: list[Path] = []
            try:
                with os.scandir(current) as it:
                    for idx, entry in enumerate(it):
                        if (idx & 31) == 0 and time.time() >= deadline:
                            break
                        try:
                            low = entry.name.lower()
                            if low in _COMFY_SKIP_DIRS:
                                continue
                            if _entry_is_link_or_reparse(entry):
                                continue
                            if not entry.is_dir(follow_symlinks=False):
                                continue
                            bucket = priority if "comfy" in low else normal
                            bucket.append(Path(entry.path))
                        except (OSError, ValueError):
                            continue
            except (OSError, ValueError):
                continue
            # 栈是 LIFO：先压普通目录，再压名字含 comfy 的候选，优先探索候选。
            for child in reversed(normal):
                stack.append((child, depth + 1))
            for child in reversed(priority):
                stack.append((child, depth + 1))


def _scan_drive_comfy_dirs(add, deadline: float) -> None:
    if os.name != "nt":
        return
    for drive in "CDEFGH":
        if time.time() >= deadline:
            break
        root = Path(f"{drive}:/")
        try:
            if not root.exists():
                continue
            children = list(root.iterdir())
        except (PermissionError, OSError):
            continue
        for child in children:
            if time.time() >= deadline:
                break
            try:
                if not child.is_dir() or child.is_symlink():
                    continue
            except OSError:
                continue
            if "comfy" in child.name.lower():
                add(child, "磁盘扫描")
                inner = child / "ComfyUI"
                try:
                    if inner.is_dir():
                        add(inner, "磁盘扫描")
                except OSError:
                    pass


def detect_comfy() -> list[dict]:
    """在常见位置找 ComfyUI（含 main.py + comfy/ 的目录）。整体限时约 6 秒。"""
    found: list[dict] = []
    seen: set[str] = set()

    def add(p: Path, source: str) -> None:
        try:
            rp = Path(p).expanduser().resolve()
        except (OSError, RuntimeError):
            return
        if not _looks_like_comfy(rp):
            return
        key = os.path.normcase(str(rp))
        if key in seen:
            return
        seen.add(key)
        found.append({"path": str(rp), "source": source,
                      "loras": str(rp / "models" / "loras"),
                      "workflows": str(rp / "user" / "default" / "workflows")})

    env = os.environ.get("COMFYUI_DIR") or os.environ.get("COMFY_DIR")
    if env:
        add(Path(env), "环境变量")

    cur = config.path("comfy_dir")
    if cur:
        add(cur, "config.json")

    for raw in COMMON_ROOTS:
        add(Path(os.path.expanduser(raw)), "常见目录")

    start = time.time()
    overall_deadline = start + COMFY_SCAN_TOTAL_SECONDS
    try:
        _scan_user_comfy_dirs(add, min(start + COMFY_USER_SCAN_SECONDS, overall_deadline))
    except Exception:
        pass
    try:
        _scan_drive_comfy_dirs(add, overall_deadline)
    except Exception:
        pass
    return found


def _workflow_roots(base: Path) -> list[tuple[str, Path]]:
    """工作流可能落在默认用户目录、其它用户目录或旧版 workflows/。"""
    roots: list[tuple[str, Path]] = []
    default = base / "user" / "default" / "workflows"
    if default.is_dir():
        roots.append(("user/default/workflows", default))
    user_root = base / "user"
    if user_root.is_dir():
        try:
            profiles = sorted(user_root.iterdir())
        except OSError:
            profiles = []
        for prof in profiles:
            if not prof.is_dir() or prof.name == "default":
                continue
            wf = prof / "workflows"
            if wf.is_dir():
                roots.append((f"user/{prof.name}/workflows", wf))
    legacy = base / "workflows"
    if legacy.is_dir():
        roots.append(("旧版 workflows", legacy))
    return roots


def _framework_workflow_root() -> Path:
    """框架随包的基础工作流目录（spec + api.json）。"""
    return Path(config.ROOT) / "workflows" / "_builtin"


def _is_link_or_reparse_path(path: Path) -> bool:
    """根目录本身是符号链接 / junction / 重解析点时拒绝进入。"""
    try:
        st = os.lstat(str(path))
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _is_framework_workflow_file(raw: str | Path | None) -> bool:
    if not raw:
        return False
    try:
        return pathsafe.resolve_within(_framework_workflow_root(), Path(str(raw)).expanduser()) is not None
    except (OSError, RuntimeError, ValueError):
        return False


def _default_comfy_paths() -> list[Path]:
    """未配置 comfy_dir 时，扫描常见/默认 ComfyUI 安装位置（带 45s 缓存，单飞探测）。"""
    global _default_bases_cache
    key = "|".join((
        os.environ.get("COMFYUI_DIR", ""), os.environ.get("COMFY_DIR", ""),
        str(Path.home()), str(config.ROOT), str(id(detect_comfy)),
    ))
    now = time.time()
    with _default_bases_lock:
        hit = _default_bases_cache
        if hit and hit[0] == key and now - hit[1] < SCAN_CACHE_TTL:
            return [Path(p) for p in hit[2]]
        try:
            found = detect_comfy()
        except Exception:
            found = []
        paths: list[str] = []
        seen: set[str] = set()
        for row in found or []:
            raw = row.get("path") if isinstance(row, dict) else row
            if not raw:
                continue
            norm = _norm_path_key(raw)
            if norm in seen:
                continue
            seen.add(norm)
            paths.append(str(raw))
        _default_bases_cache = (key, time.time(), paths)
        return [Path(p) for p in paths]


def _workflow_scan_targets(comfy_dir: str | None = None,
                           bases: list[str | Path] | None = None) -> list[tuple[str, str, Path]]:
    """默认扫描地址：框架基础工作流目录 + ComfyUI 默认/配置/检测到的活动工作流目录。"""
    targets: list[tuple[str, str, Path]] = []
    seen: set[str] = set()

    def add(kind: str, label: str, root: Path) -> None:
        try:
            if not root.is_dir() or _is_link_or_reparse_path(root):
                return
            key = os.path.normcase(str(root.resolve()))
        except (OSError, RuntimeError, ValueError):
            return
        if key in seen:
            return
        seen.add(key)
        targets.append((kind, label, root))

    add("framework", FRAMEWORK_WORKFLOW_LABEL, _framework_workflow_root())
    raw = str(comfy_dir).strip() if comfy_dir else ""
    configured = config.path("comfy_dir")
    if bases is not None:
        base_list = [Path(str(b)) for b in bases if b]
    elif raw:
        base_list = [Path(raw)]
    elif configured:
        base_list = [configured]
    else:
        base_list = _default_comfy_paths()
    multi = len(base_list) > 1
    for base in base_list:
        for label, root in _workflow_roots(base):
            add("comfyui", f"{base.name}/{label}" if multi else label, root)
    return targets


def _iter_json_files(root: Path, budget: dict):
    """有界递归遍历 .json：跳过链接/重解析点与噪声目录，受深度/目录数/时间预算限制。"""
    if not root.is_dir() or _is_link_or_reparse_path(root):
        return
    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack:
        if budget["dirs"] >= SCAN_MAX_DIRS or time.time() >= budget["deadline"]:
            budget["truncated"] = True
            return
        current, depth = stack.pop()
        budget["dirs"] += 1
        files: list[Path] = []
        dirs: list[Path] = []
        try:
            with os.scandir(current) as it:
                for idx, entry in enumerate(it):
                    if (idx & 63) == 0 and time.time() >= budget["deadline"]:
                        budget["truncated"] = True
                        return
                    try:
                        if _entry_is_link_or_reparse(entry):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name.lower() in _WORKFLOW_SKIP_DIRS:
                                continue
                            if depth < SCAN_MAX_DEPTH:
                                dirs.append(Path(entry.path))
                            else:
                                budget["truncated"] = True
                        elif entry.is_file(follow_symlinks=False) and entry.name.lower().endswith(".json"):
                            files.append(Path(entry.path))
                    except (OSError, ValueError):
                        continue
        except (OSError, ValueError):
            continue
        files.sort(key=lambda p: p.name.lower())
        for path in files:
            yield path
        for child in reversed(sorted(dirs, key=lambda p: p.name.lower())):
            stack.append((child, depth + 1))


def validate_workflow_source(raw: str | Path, comfy_dir: str | Path | None = None) -> Path:
    """校验一个「要导入的工作流文件」：

    · 必须是已存在的 `.json`；
    · 解析（含符号链接）后必须落在 ComfyUI 的 user/*/workflows 或旧版 workflows 下。
    """
    base = Path(comfy_dir) if comfy_dir else config.path("comfy_dir")
    if not base:
        raise CliError(E_BAD_PARAM, "还没配置 comfy_dir，无法校验工作流路径")
    src = Path(str(raw or "")).expanduser()
    if not src.is_absolute():
        src = (Path.cwd() / src)
    if src.suffix.lower() != ".json":
        raise CliError(E_BAD_PARAM, "需要 ComfyUI 的 .json 工作流文件")
    if not src.is_file():
        raise CliError(E_NOT_FOUND, f"找不到文件：{src}")
    for _label, root in _workflow_roots(base):
        hit = pathsafe.resolve_within(root, src)
        if hit is not None:
            return hit
    raise CliError(
        E_BAD_PARAM,
        "工作流文件必须位于 ComfyUI 的 user/*/workflows 或旧版 workflows 目录下",
        hint=f"当前 ComfyUI：{base}",
    )


def _norm_path_key(raw: str | Path) -> str:
    """Windows 下稳定比较路径：resolve 后 normcase（大小写/分隔符归一）。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        return os.path.normcase(str(Path(text).expanduser().resolve()))
    except (OSError, RuntimeError, ValueError):
        try:
            return os.path.normcase(os.path.abspath(text))
        except (OSError, ValueError):
            return ""


def _tree_signature(targets: list[tuple[str, str, Path]]) -> tuple:
    """目录与 .json 文件 mtime/size 摘要：嵌套目录或文件变更也能立即失效缓存。"""
    entries: list[tuple] = []
    deadline = time.time() + min(2.0, SCAN_TIME_BUDGET)
    visited = 0
    for kind, label, root in targets:
        if not root.is_dir() or _is_link_or_reparse_path(root):
            entries.append((kind, label, str(root), "missing"))
            continue
        stack = [root]
        while stack and visited < SCAN_MAX_DIRS and time.time() < deadline:
            current = stack.pop()
            try:
                st = os.stat(str(current), follow_symlinks=False)
                entries.append((kind, label, str(current), "d", st.st_mtime_ns, st.st_size))
                visited += 1
            except OSError:
                continue
            try:
                with os.scandir(current) as it:
                    for idx, entry in enumerate(it):
                        if (idx & 63) == 0 and time.time() >= deadline:
                            break
                        try:
                            if _entry_is_link_or_reparse(entry):
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                if entry.name.lower() in _WORKFLOW_SKIP_DIRS:
                                    continue
                                stack.append(Path(entry.path))
                            elif entry.is_file(follow_symlinks=False) and entry.name.lower().endswith(".json"):
                                est = entry.stat(follow_symlinks=False)
                                entries.append((kind, label, entry.path, "f", est.st_mtime_ns, est.st_size))
                        except (OSError, ValueError):
                            continue
            except (OSError, ValueError):
                continue
    entries.sort(key=lambda x: tuple(str(v) for v in x))
    return tuple(entries)


def _scan_cache_key(targets: list[tuple[str, str, Path]], max_files: int, max_bytes: int) -> tuple:
    """扫描目标 + 递归目录/文件摘要 + 注册表来源：变化立即失效。"""
    sig = _tree_signature(targets)
    try:
        reg_sig = tuple(sorted(
            (str(s.get("id") or ""), str(s.get("source_path") or ""),
             str(s.get("_file") or ""), str(s.get("name") or ""))
            for s in registry.load_all().values()
        ))
    except Exception:
        reg_sig = ()
    return (sig, int(max_files), int(max_bytes), int(SCAN_MAX_DIRS), int(SCAN_MAX_DEPTH), reg_sig)


def _framework_workflow_item(path: Path, root: Path, label: str, data: dict, st,
                             registered_by_path: dict[str, str], budget: dict) -> dict | None:
    """只在 registry 真正加载了该框架 spec 时返回条目，节点数从对应 api 图读取。"""
    spec_id = registered_by_path.get(_norm_path_key(path))
    if not spec_id or path.stem != spec_id or str(data.get("id") or "").strip() != spec_id:
        return None
    if "api_file" not in data or "fields" not in data:
        return None
    name = str(data.get("name") or "").strip()
    nodes = 0
    graph_raw = str(data.get("api_file") or "").strip()
    if graph_raw:
        try:
            hit = pathsafe.resolve_within(root, path.parent / graph_raw)
        except (OSError, RuntimeError, ValueError):
            hit = None
        if hit is not None and hit.is_file():
            try:
                gst = hit.stat()
            except OSError:
                gst = None
            if gst is not None and gst.st_size <= 20 * 1024 * 1024:
                if budget["read_bytes"] + gst.st_size > budget["max_bytes"]:
                    budget["truncated"] = True
                elif time.time() >= budget["deadline"]:
                    budget["truncated"] = True
                else:
                    budget["read_bytes"] += gst.st_size
                    try:
                        graph = json.loads(hit.read_text(encoding="utf-8-sig"))
                        if isinstance(graph, dict):
                            nodes = len(graph)
                    except (OSError, ValueError):
                        nodes = 0
    try:
        rel = str(path.parent.relative_to(root)).replace("\\", "/")
    except ValueError:
        rel = ""
    folder = label if rel in ("", ".") else f"{label}/{rel}"
    return {
        "path": str(path), "name": name or spec_id, "id": spec_id,
        "folder": folder, "nodes": nodes, "mtime": int(st.st_mtime),
        "registered": True, "registered_id": spec_id, "source": "framework",
    }


def scan_workflows_report(
    comfy_dir: str | None = None,
    *,
    max_files: int = SCAN_MAX_FILES,
    max_bytes: int = SCAN_MAX_BYTES,
    bases: list[str | Path] | None = None,
) -> dict:
    """扫描工作流，带文件数/字节/目录数/时间预算、45s 缓存和 3 路并发上限。

    默认地址：框架 `workflows/_builtin` 基础工作流目录 + ComfyUI 的
    `user/default/workflows`（及其它 profile / 旧版 workflows）；未配置
    comfy_dir 时会扫描常见与默认 ComfyUI 安装位置。`bases` 可由调用方传入
    已探测到的多个 ComfyUI 目录，避免重复探测。支持嵌套子文件夹。
    返回 `truncated=True` 表示命中任一预算，列表可能不完整。
    """
    targets = _workflow_scan_targets(comfy_dir, bases=bases)
    if not targets:
        return {
            "items": [], "truncated": False, "scanned": 0, "read_bytes": 0,
            "limit": max_files, "cached": False,
        }

    try:
        key = _scan_cache_key(targets, max_files, max_bytes)
    except OSError:
        key = (tuple((k, l, str(r), 0) for k, l, r in targets), int(max_files), int(max_bytes), (), ())
    now = time.time()
    with _scan_cache_lock:
        hit = _scan_cache.get(key)
        if hit and now - hit[0] < SCAN_CACHE_TTL:
            return {**hit[1], "cached": True}

    if not _scan_slots.acquire(timeout=1.0):
        with _scan_cache_lock:
            hit = _scan_cache.get(key)
            if hit:
                return {**hit[1], "cached": True, "stale": True}
        raise ScanBusy("扫描任务排队中，请稍后重试")

    try:
        registered_ids: set[str] = set()
        registered_by_path: dict[str, str] = {}
        for spec in registry.load_all().values():
            spec_id = str(spec.get("id") or "")
            if not spec_id:
                continue
            registered_ids.add(spec_id)
            for raw in (spec.get("source_path"), spec.get("_file")):
                src_key = _norm_path_key(raw or "")
                if src_key:
                    registered_by_path.setdefault(src_key, spec_id)
        out: list[dict] = []
        seen: set[str] = set()
        scanned = 0
        truncated = False
        budget = {
            "dirs": 0, "deadline": time.time() + SCAN_TIME_BUDGET, "truncated": False,
            "read_bytes": 0, "max_bytes": max_bytes,
        }
        for kind, label, root in targets:
            if truncated:
                break
            for p in _iter_json_files(root, budget):
                if budget["truncated"]:
                    truncated = True
                    break
                if scanned >= max_files:
                    truncated = True
                    break
                low_name = p.name.lower()
                if kind == "framework" and (p.name.startswith("_") or ".api." in low_name or ".raw." in low_name):
                    continue
                if kind == "comfyui" and low_name.endswith(".api.json"):
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                key_name = _norm_path_key(p) or os.path.normcase(str(p))
                if key_name in seen:
                    continue
                seen.add(key_name)
                scanned += 1
                if st.st_size > 20 * 1024 * 1024:
                    continue
                if budget["read_bytes"] + st.st_size > max_bytes:
                    truncated = True
                    break
                budget["read_bytes"] += st.st_size
                if time.time() >= budget["deadline"]:
                    truncated = True
                    break
                try:
                    data = json.loads(p.read_text(encoding="utf-8-sig"))
                except Exception:
                    continue
                if not isinstance(data, dict):
                    continue
                if kind == "framework":
                    item = _framework_workflow_item(p, root, label, data, st, registered_by_path, budget)
                    if item is not None:
                        out.append(item)
                    continue
                if "nodes" not in data:
                    continue
                try:
                    rel = str(p.parent.relative_to(root)).replace("\\", "/")
                except ValueError:
                    rel = ""
                folder = label if rel in ("", ".") else f"{label}/{rel}"
                reg_id = registered_by_path.get(key_name)
                if reg_id is None and p.stem in registered_ids:
                    reg_id = p.stem
                out.append(
                    {
                        "path": str(p),
                        "name": p.stem,
                        "id": p.stem,
                        "folder": folder,
                        "nodes": len(data.get("nodes") or []),
                        "mtime": int(st.st_mtime),
                        "registered": reg_id is not None,
                        "registered_id": reg_id,
                        "source": "comfyui",
                    }
                )
            if budget["truncated"]:
                truncated = True
            if truncated:
                break
        out.sort(key=lambda x: (0 if x.get("source") == "framework" else 1,
                                (x.get("folder") or "").lower(), (x.get("name") or "").lower()))
        result = {
            "items": out,
            "truncated": truncated,
            "scanned": scanned,
            "read_bytes": budget["read_bytes"],
            "limit": max_files,
            "cached": False,
        }
        with _scan_cache_lock:
            _scan_cache[key] = (time.time(), result)
        return result
    finally:
        _scan_slots.release()


def scan_workflows(comfy_dir: str | None = None) -> list[dict]:
    """兼容旧调用：只要工作流列表（预算/缓存/并发仍生效）。"""
    return scan_workflows_report(comfy_dir)["items"]


def scan_loras(comfy_dir: str | None = None) -> dict:
    base = Path(comfy_dir) if comfy_dir else config.path("comfy_dir")
    if not base:
        return {"exists": False, "path": None, "count": 0, "dirs": []}
    root = base / "models" / "loras"
    if not root.exists():
        return {"exists": False, "path": str(root), "count": 0, "dirs": []}
    files = [p for p in root.rglob("*") if p.suffix.lower() in (".safetensors", ".ckpt", ".pt")]
    dirs = sorted({str(p.parent.relative_to(root)).replace("\\", "/") for p in files if p.parent != root})
    return {"exists": True, "path": str(root), "count": len(files), "dirs": dirs[:30]}


def detect_lora_loaders() -> list[dict]:
    """检测 ComfyUI 装了哪些 LoRA 加载节点；结果进程内缓存。

    设置向导每次刷新都会调它，以前每次都打一轮 `/object_info/<class>`；
    现在正常 60s 缓存、没检测到时 15s 重试（ComfyUI 可能刚起/刚装节点）。
    """
    global _loader_cache
    now = time.time()
    with _loader_cache_lock:
        if _loader_cache is not None:
            ts, cached = _loader_cache
            ttl = LOADER_CACHE_TTL if cached else LOADER_MISS_TTL
            if now - ts < ttl:
                return [dict(x) for x in cached]
    try:
        info = ComfyClient(timeout=2.5).object_info_for(list(LORA_LOADERS))
    except Exception:
        info = {}
    out = []
    for cls in LORA_LOADERS:
        if cls in info:
            out.append({"class_type": cls, "available": True})
    with _loader_cache_lock:
        _loader_cache = (time.time(), out)
    return [dict(x) for x in out]



def _linked_inputs(node: dict) -> set[str]:
    return {k for k, v in (node.get("inputs") or {}).items() if isinstance(v, list) and len(v) == 2}


def _resolve_text_encoder(graph: dict, ref, max_depth: int = 24) -> str | None:
    """从 sampler 的 positive/negative 链接出发，有界向上游找文本编码器。

    允许穿过 ConditioningCombine/Concat/Reroute 等条件或中继节点；多个候选
    按「距离更近、节点有文本输入、标准 CLIPTextEncode 优先」选择。
    """
    if not isinstance(ref, list) or not ref:
        return None
    root = str(ref[0])
    if root not in graph:
        return None
    visited: set[str] = set()
    queue: deque[tuple[str, int]] = deque([(root, 1)])
    candidates: list[tuple[int, int, int, int, str]] = []
    order = 0
    while queue:
        nid, depth = queue.popleft()
        if depth > max_depth or nid in visited:
            continue
        visited.add(nid)
        node = graph.get(nid)
        if not isinstance(node, dict):
            continue
        cls = node.get("class_type")
        if cls in TEXT_ENCODERS:
            inputs = node.get("inputs") or {}
            raw_text = inputs.get("text") if isinstance(inputs, dict) else None
            has_text = isinstance(raw_text, str) or (
                raw_text is not None
                and not (isinstance(raw_text, list) and len(raw_text) >= 2)
            )
            candidates.append((
                depth,
                0 if has_text else 1,
                0 if cls == "CLIPTextEncode" else 1,
                order,
                nid,
            ))
            order += 1
            continue
        if depth >= max_depth:
            continue
        inputs = node.get("inputs") or {}
        if not isinstance(inputs, dict):
            continue
        for value in inputs.values():
            if isinstance(value, list) and len(value) >= 2:
                next_id = str(value[0])
                if next_id in graph and next_id not in visited:
                    queue.append((next_id, depth + 1))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[:4])
    return candidates[0][4]


def auto_fields(graph: dict, lora_loader: str | None = None) -> dict:
    """从 graph 推断可调参数（采样器 / 提示词 / 尺寸 / LoRA / 模型）。"""
    fields: list[dict] = []
    notes: list[str] = []

    def add(key, label, nid, inp, typ, **extra):
        f = {"key": key, "label": label, "node": str(nid), "input": inp, "type": typ}
        f.update(extra)
        fields.append(f)

    sampler = next(((nid, n) for nid, n in graph.items() if n.get("class_type") in SAMPLERS), None)
    positive_id = negative_id = None
    positive_chained = negative_chained = False
    if sampler:
        nid, node = sampler
        ins = node.get("inputs") or {}
        for slot, target in (("positive", "pos"), ("negative", "neg")):
            ref = ins.get(slot)
            enc_id = _resolve_text_encoder(graph, ref)
            if enc_id:
                direct = isinstance(ref, list) and bool(ref) and str(ref[0]) == enc_id
                if target == "pos":
                    positive_id = enc_id
                    positive_chained = not direct
                else:
                    negative_id = enc_id
                    negative_chained = not direct

        for key, label, typ, extra in (
            ("steps", "步数", "int", {"min": 1, "max": 100}),
            ("cfg", "CFG", "float", {"min": 0.5, "max": 20, "step": 0.1}),
            ("seed", "随机种子", "seed", {}),
            ("sampler", "采样器", "select", {"lookup": [str(nid), "sampler_name"]}),
            ("scheduler", "调度器", "select", {"lookup": [str(nid), "scheduler"]}),
        ):
            inp = "seed" if key == "seed" else ("sampler_name" if key == "sampler" else ("scheduler" if key == "scheduler" else key))
            if inp in ins and inp not in _linked_inputs(node):
                add(key, label, nid, inp, typ, **extra)

    if positive_id:
        add("positive", "正向提示词", positive_id, "text", "textarea")
        if positive_chained:
            notes.append(f"正向提示词经上游条件/中继节点定位到编码器 {positive_id}")
    else:
        notes.append("没找到接在 sampler.positive（含上游条件/中继节点）上的 CLIPTextEncode，需要手工指定 prompt_slot")
    if negative_id:
        add("negative", "反向提示词", negative_id, "text", "textarea")
        if negative_chained:
            notes.append(f"反向提示词经上游条件/中继节点定位到编码器 {negative_id}")

    latent = next(((nid, n) for nid, n in graph.items() if n.get("class_type") in LATENTS), None)
    if latent:
        nid, node = latent
        ins = node.get("inputs") or {}
        linked = _linked_inputs(node)
        for key, label in (("width", "宽"), ("height", "高")):
            inp = key
            if inp in ins and inp not in linked:
                add(key, label, nid, inp, "int", min=64, max=2048, step=16)
        if "batch_size" in ins and "batch_size" not in linked:
            add("batch", "每批张数", nid, "batch_size", "int", min=1, max=16, step=1)

    lora = None
    if lora_loader:
        lora = next(((nid, n) for nid, n in graph.items() if n.get("class_type") == lora_loader), None)
    if lora is None:
        lora = next(((nid, n) for nid, n in graph.items() if n.get("class_type") in LORA_LOADERS), None)
    if lora:
        nid, node = lora
        if "loras" in (node.get("inputs") or {}):
            add("lora_stack", "LoRA 栈", nid, "loras", "loras")
        elif "lora_name" in (node.get("inputs") or {}):
            add("lora_stack", "LoRA 栈", nid, "lora_name", "loras")
            notes.append("这个工作流用的是原生 LoraLoader（单 LoRA 输入），栈会自动改走 chain 重建")

    unet = next(((nid, n) for nid, n in graph.items() if n.get("class_type") in UNET_LOADERS), None)
    if unet:
        nid, node = unet
        cls = node.get("class_type")
        inp = "unet_name" if cls == "UNETLoader" else "ckpt_name"
        if inp in (node.get("inputs") or {}):
            add("unet", "主模型", nid, inp, "select", lookup=[str(nid), inp])

    def add_video(key, label, nid, inp, typ, **extra):
        unique = key
        n = 2
        while any(f["key"] == unique for f in fields):
            unique = f"{key}_{n}"
            n += 1
        data = {"key": unique, "label": label, "node": str(nid), "input": inp, "type": typ}
        data.update(extra)
        fields.append(data)

    for vid, node in (graph or {}).items():
        cls = node.get("class_type")
        ins = node.get("inputs") or {}
        linked = _linked_inputs(node)
        specs = VIDEO_LOADER_FIELDS if cls in VIDEO_LOADERS else (
            VIDEO_OUTPUT_FIELDS if cls in VIDEO_OUTPUTS else ())
        for inp, label, typ, extra in specs:
            if inp not in ins or inp in linked:
                continue
            add_video(inp, label, vid, inp, typ, default=ins.get(inp), **extra)

    slot = "positive" if positive_id else None
    defaults = {}
    return {"prompt_slot": slot, "fields": fields, "defaults": defaults, "notes": notes}


def _auto_workflow_id(stem: str) -> str:
    """从文件名 stem 生成合法工作流 id（import_one / import_upload 共用）。"""
    return registry.auto_id(stem)


def _unique_workflow_id(base: str, used: set[str] | None = None) -> str:
    """自动 id 撞名时追加 _2/_3；显式指定的 id 不走这里。"""
    from .. import workflow_store

    taken = {str(k).casefold() for k in registry.load_all()}
    if used:
        taken.update(str(k).casefold() for k in used)
    candidate, n = base, 2
    while candidate.casefold() in taken or workflow_store.find_layers(candidate):
        suffix = f"_{n}"
        candidate = base[:max(1, 64 - len(suffix))].rstrip("._-") + suffix
        n += 1
    return candidate


def _safe_upload_filename(raw: str | None) -> str:
    """校验上传文件名：默认 workflow.json，只允许单文件名且必须是 .json。"""
    if raw is None:
        return "workflow.json"
    if not isinstance(raw, str):
        raise CliError(E_BAD_PARAM, "filename 必须是字符串")
    name = raw.strip()
    if not name:
        return "workflow.json"
    if _UPLOAD_BAD_NAME.search(name) or "/" in name or "\\" in name:
        raise CliError(E_BAD_PARAM, "filename 不能包含路径分隔符或非法字符")
    if name in (".", "..") or os.path.basename(name) != name:
        raise CliError(E_BAD_PARAM, "filename 必须是不带路径的文件名")
    if not name.lower().endswith(".json"):
        if "." in name:
            raise CliError(E_BAD_PARAM, "filename 必须是 .json 文件")
        name += ".json"
    if len(name) > 255 or Path(name).stem in ("", ".", ".."):
        raise CliError(E_BAD_PARAM, "filename 不合法")
    return name


def import_one(ui_json: str | Path, wf_id: str | None = None, name: str | None = None,
               lora_loader: str | None = None, overwrite: bool = False,
               comfy_python: str | None = None, allow_external: bool = False,
               source_path: str | None = None, source_name: str | None = None) -> dict:
    """导入一个 UI 格式工作流：转 API graph、补缺省值、推断字段、注册。

    `allow_external=False` 时源文件必须落在 ComfyUI 的 workflows 目录里；
    CLI / toolflow 可以显式传 True（调用方负责 loopback+admin）。
    转换先写临时文件，成功后经 `workflow_store` 事务写入，不再先写 workflows/。
    `source_path=None` 时记录 src.resolve()；上传通道传空串避免把临时路径写进 spec。
    """
    if allow_external:
        src = Path(ui_json).expanduser()
        if not src.is_absolute():
            src = (Path.cwd() / src)
        src = src.resolve()
        if not src.is_file():
            raise CliError(E_NOT_FOUND, f"找不到文件：{src}")
        if src.suffix.lower() != ".json":
            raise CliError(E_BAD_PARAM, f"只接受 .json：{src.name}")
        if src.stat().st_size > MAX_WORKFLOW_BYTES:
            raise CliError(E_BAD_PARAM, "工作流文件超过 20MB")
    else:
        src = validate_workflow_source(ui_json, config.path("comfy_dir"))
    del comfy_python  # 历史参数：保留签名兼容，但不再允许调用方指定解释器

    conv = Path(config.load()["_root"]) / "tools" / "ui2api.py"
    if not conv.exists():
        raise CliError(E_NOT_FOUND, "找不到 tools/ui2api.py")

    explicit_id = bool(wf_id is not None and str(wf_id).strip())
    if explicit_id:
        raw_id = str(wf_id).strip()
        if not registry.valid_id(raw_id):
            raise CliError(
                E_BAD_PARAM,
                f"工作流 id 不合法：{raw_id!r}",
                hint="id 可用中文，但不能含路径分隔符/控制字符，最长 80 位，不能以 . 或 _ 开头",
            )
    else:
        raw_id = _auto_workflow_id(src.stem)

    tmp_dir = config.state_dir("workflow_store") / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, api_name = tempfile.mkstemp(prefix="convert_", suffix=".api.json", dir=str(tmp_dir))
    os.close(fd)
    api_out = Path(api_name)
    env = {**os.environ, "AGENT_BRIDGE_UI_ROOTS": str(src.parent) + "," + str(tmp_dir)}
    try:
        proc = subprocess.run(
            [str(config.load().get("comfy_python") or sys.executable),
             str(conv), str(src), str(api_out)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        raise CliError("convert_failed", "UI → API 转换超时（120 秒）")
    except OSError as exc:
        raise CliError("convert_failed", f"无法启动转换进程：{exc}")
    if proc.returncode != 0 or not api_out.exists():
        with contextlib.suppress(OSError):
            api_out.unlink()
        raise CliError("convert_failed", "UI → API 转换失败", hint=(proc.stderr or proc.stdout or "")[-800:])

    try:
        graph = json.loads(api_out.read_text(encoding="utf-8-sig"))
    finally:
        with contextlib.suppress(OSError):
            api_out.unlink()

    if not explicit_id:
        raw_id = _unique_workflow_id(raw_id)

    for nid, node in graph.items():
        if node.get("class_type") == "SaveImage" and "filename_prefix" not in (node.get("inputs") or {}):
            node.setdefault("inputs", {})["filename_prefix"] = raw_id
        if node.get("class_type") in SAMPLERS:
            ins = node.setdefault("inputs", {})
            ins.setdefault("steps", 20)
            ins.setdefault("cfg", 7.0)
            ins.setdefault("sampler_name", "euler")
            ins.setdefault("scheduler", "normal")
            ins.setdefault("denoise", 1.0)
            ins.setdefault("seed", 0)

    auto = auto_fields(graph, lora_loader)
    recorded_source = str(src.resolve()) if source_path is None else str(source_path).strip()
    display_name = str(source_name).strip() if source_name else src.name
    spec = {
        "id": raw_id,
        "name": name or Path(display_name).stem,
        "description": f"从 {display_name} 自动导入",
        "api_file": f"{raw_id}.api.json",
        "prompt_slot": auto["prompt_slot"],
        "checkpoint_hint": "；".join(auto["notes"]) if auto["notes"] else "",
        "fields": auto["fields"],
        "defaults": auto["defaults"],
        "source_path": recorded_source,
    }
    fp = registry.register(spec, overwrite=overwrite, graph=graph)

    # 源画布旁路保存：失败不影响导入，只记提示
    warnings = list(auto["notes"])
    src_copy = fp.parent / f"_src_{raw_id}.ui.json"
    try:
        shutil.copy2(src, src_copy)
    except OSError as exc:
        warnings.append(f"源画布保存失败：{exc}")

    from .. import workflow_store

    try:
        api_file = str(workflow_store.resolve_graph(registry.get(raw_id)))
    except CliError:
        api_file = str(fp.parent / f"{raw_id}.api.json")
    return {
        "id": raw_id,
        "path": display_name if source_name else str(src),
        "spec_file": str(fp),
        "api_file": api_file,
        "fields": [f["key"] for f in auto["fields"]],
        "prompt_slot": auto["prompt_slot"],
        "notes": warnings,
        "nodes": len(graph),
    }


def import_upload(
    text: str,
    filename: str | None = None,
    wf_id: str | None = None,
    name: str | None = None,
    lora_loader: str | None = None,
    overwrite: bool = False,
) -> dict:
    """通过 HTTP 文本上传导入 UI 工作流（临时落盘后复用 import_one）。"""
    if not isinstance(text, str):
        raise CliError(E_BAD_PARAM, "text 必须是字符串")
    try:
        encoded = text.encode("utf-8")
    except UnicodeEncodeError:
        raise CliError(E_BAD_PARAM, "text 不是有效 UTF-8 文本")
    if len(encoded) > MAX_WORKFLOW_BYTES:
        raise CliError(E_BAD_PARAM, "工作流文本超过 20MB")

    safe_filename = _safe_upload_filename(filename)
    resolved_id = str(wf_id).strip() if wf_id is not None else ""
    if not resolved_id:
        resolved_id = _unique_workflow_id(_auto_workflow_id(Path(safe_filename).stem))
    resolved_name = str(name).strip() if name is not None else ""
    if not resolved_name:
        resolved_name = Path(safe_filename).stem

    tmp_dir = config.state_dir("workflow_store") / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="upload_", suffix=".json", dir=str(tmp_dir))
    tmp_path = Path(tmp_name)
    try:
        owned = True
        try:
            with os.fdopen(fd, "wb") as fh:
                owned = False  # fdopen 接管句柄，离开 with 自动关闭
                fh.write(encoded)
        except Exception:
            if owned:
                with contextlib.suppress(OSError):
                    os.close(fd)
            with contextlib.suppress(OSError):
                tmp_path.unlink()
            raise
        return import_one(
            tmp_path,
            wf_id=resolved_id,
            name=resolved_name,
            lora_loader=lora_loader,
            overwrite=overwrite,
            allow_external=True,
            source_path="",
            source_name=safe_filename,
        )
    finally:
        with contextlib.suppress(OSError):
            if tmp_path.exists():
                tmp_path.unlink()


def summarize_graph(graph: dict) -> dict:
    """给面板用的精简视图：模型 / LoRA / 提示词 / 采样器 / 尺寸。"""
    out = {"model": None, "loras": [], "prompts": [], "sampler": {}, "size": {}, "nodes": len(graph or {})}
    for _nid, node in (graph or {}).items():
        cls = node.get("class_type")
        ins = node.get("inputs") or {}
        if cls in UNET_LOADERS:
            out["model"] = ins.get("unet_name") or ins.get("ckpt_name")
        elif cls in LORA_LOADERS:
            raw = ins.get("loras")
            if isinstance(raw, dict) and "__value__" in raw:
                entries = raw["__value__"]
            elif isinstance(raw, list):
                entries = raw
            else:
                entries = []
            if entries:
                out["loras"] = [
                    {"name": e.get("name"), "strength": e.get("strength")}
                    for e in entries
                    if isinstance(e, dict) and e.get("active", True)
                ]
            elif "lora_name" in ins:
                out["loras"].append(
                    {"name": ins.get("lora_name"), "strength": ins.get("strength_model", 1.0)}
                )
        elif cls in TEXT_ENCODERS and isinstance(ins.get("text"), str) and ins["text"].strip():
            out["prompts"].append(ins["text"][:600])
        elif cls in SAMPLERS:
            out["sampler"] = {k: ins.get(k) for k in
                              ("steps", "cfg", "sampler_name", "scheduler", "seed", "denoise")
                              if k in ins}
        elif cls in LATENTS:
            out["size"] = {k: ins.get(k) for k in ("width", "height", "batch_size") if k in ins}
    return out


def save_setup(payload: dict) -> dict:
    """保存 ComfyUI 路径，并按选择批量导入工作流。

    `setup_done` 只在"没有指定要导入的工作流"或"至少成功导入一个"时才置位，
    否则下次启动仍会弹设置向导，避免用户卡在"没有可用工作流"里。
    整个保存在进程内串行；最终只合并本函数负责的字段，不覆盖并发写入的其他配置。
    """
    with _setup_save_lock:
        comfy_dir = str(payload.get("comfy_dir") or "").strip()
        base = None
        if comfy_dir:
            base = Path(comfy_dir)
            if not _looks_like_comfy(base):
                raise CliError(E_BAD_PARAM, f"{comfy_dir} 不像 ComfyUI 目录（要有 main.py 和 comfy/）")

        changes = {}
        if base is not None:
            changes["comfy_dir"] = str(base.resolve())
        if payload.get("lora_dir"):
            changes["comfy_lora_dir"] = str(Path(payload["lora_dir"]).resolve())
        if payload.get("lora_loader"):
            changes["default_lora_loader"] = payload["lora_loader"]
        # 先落 ComfyUI / LoRA 路径（合并最新配置），避免导入耗时或失败时连目录都没保存
        saved = config.update(lambda cfg: cfg.update(changes))
        raw = {k: v for k, v in config.load().items() if not k.startswith("_")}

        default_requested = "default_workflow" in payload
        default_req = str(payload.get("default_workflow") or "").strip()

        wanted = payload.get("workflows") or []
        if not isinstance(wanted, list):
            raise CliError(E_BAD_PARAM, "workflows 必须是数组")
        if wanted and base is None:
            raise CliError(E_BAD_PARAM, "导入 ComfyUI 工作流前需要提供 comfy_dir")
        if len(wanted) > MAX_IMPORT_ITEMS:
            raise CliError(
                E_BAD_PARAM,
                f"一次最多导入 {MAX_IMPORT_ITEMS} 个工作流（收到 {len(wanted)} 个）",
                hint="分批保存，或先把不用的工作流移出 workflows 目录。",
            )
        imported = []
        for item in wanted:
            if not isinstance(item, dict):
                imported.append({"path": None, "error": "工作流条目必须是对象"})
                continue
            if item.get("skip") or item.get("source") == "framework" or _is_framework_workflow_file(item.get("path")):
                imported.append(
                    {
                        "id": item.get("id") or Path(str(item.get("path") or "")).stem,
                        "path": item.get("path"),
                        "skipped": True,
                    }
                )
                continue
            if not _import_slots.acquire(timeout=30):
                imported.append({"path": item.get("path"), "error": "导入任务排队中，请稍后重试"})
                continue
            try:
                try:
                    safe_path = validate_workflow_source(item.get("path"), base)
                    imported.append(
                        import_one(
                            safe_path,
                            wf_id=item.get("id"),
                            name=item.get("name"),
                            lora_loader=payload.get("lora_loader"),
                            overwrite=bool(item.get("overwrite")),
                        )
                    )
                except CliError as exc:
                    imported.append({"path": item.get("path"), "error": exc.message})
            finally:
                _import_slots.release()

        ok = [x for x in imported if not x.get("error")]
        # 默认工作流必须在导入之后再解析：向导里可以先把「待导入」的 workflow 设为默认。
        default_id = ""
        default_error = ""
        resolved_default = raw.get("default_workflow") or ""
        if default_requested:
            resolved_default = ""
            if not default_req:
                resolved_default = ""
            elif default_req.startswith("path:"):
                target = default_req[5:].strip()
                hit = None
                for idx, item in enumerate(wanted):
                    src = str(item.get("path") or "")
                    try:
                        same = os.path.normcase(os.path.abspath(src)) == os.path.normcase(os.path.abspath(target))
                    except OSError:
                        same = src == target
                    if same and idx < len(imported) and not imported[idx].get("error"):
                        hit = imported[idx]
                        break
                if hit and hit.get("id"):
                    default_id = hit["id"]
                else:
                    default_error = "默认工作流导入失败，未设置；请修好该工作流后在设置页重选"
            else:
                default_id = default_req
            if default_id:
                if default_id in registry.load_all(refresh=True):
                    resolved_default = default_id
                else:
                    default_error = f"默认工作流 {default_id} 没注册，未设置"
                    resolved_default = ""
            elif default_error:
                resolved_default = ""

        mark_done = not wanted or bool(ok)

        def finalize(cfg: dict) -> None:
            if default_requested:
                cfg["default_workflow"] = resolved_default
            if mark_done:
                cfg["setup_done"] = True

        saved = config.update(finalize)
        final_cfg = config.load()
        return {
            "config": str(saved),
            "comfy_dir": final_cfg.get("comfy_dir") or "",
            "imported": imported,
            "default_workflow": final_cfg.get("default_workflow") or "",
            "default_error": default_error,
        }


def needs_setup() -> bool:
    cfg = config.load()
    if cfg.get("setup_done"):
        return False
    return not bool(config.path("comfy_dir"))


# ---------------- CLI ----------------

def register(sub, root):
    p = sub.add_parser("setup", help="首次设置：探测 ComfyUI / 导入工作流")
    sp = p.add_subparsers(dest="setup_action", required=True)

    a = sp.add_parser("scan", help="扫描 ComfyUI 目录、工作流、LoRA")
    a.add_argument("--comfy-dir", help="手动指定目录（不给就自动探测）")
    a.set_defaults(handler=run_scan)

    b = sp.add_parser("import", help="导入 UI 格式工作流并自动生成字段")
    b.add_argument("ui_json")
    b.add_argument("--id")
    b.add_argument("--name")
    b.add_argument("--lora-loader", help="LoRA 节点的 class_type")
    b.add_argument("--force", action="store_true")
    b.set_defaults(handler=run_import)

    c = sp.add_parser("save", help="保存设置（比如 comfy_dir）")
    c.add_argument("--comfy-dir", required=True)
    c.add_argument("--lora-dir")
    c.add_argument("--lora-loader")
    c.set_defaults(handler=run_save)


def run_scan(args) -> int:
    dirs = detect_comfy() if not args.comfy_dir else [{"path": args.comfy_dir, "source": "手动指定"}]
    target = args.comfy_dir or (str(config.path("comfy_dir")) if config.path("comfy_dir") else None)
    report = scan_workflows_report(target)
    wf_list = report["items"]
    loras = scan_loras(args.comfy_dir)
    loaders = detect_lora_loaders()
    out = {
        "comfy_dirs": dirs,
        "workflows": wf_list,
        "workflows_truncated": report["truncated"],
        "workflows_scanned": report["scanned"],
        "loras": loras,
        "lora_loaders": loaders,
    }
    human = "找到的 ComfyUI 目录：\n" + "\n".join(f"  {d['path']}  ({d['source']})" for d in dirs)
    if wf_list:
        human += f"\n\n工作流 {len(wf_list)} 个，已注册 {sum(1 for w in wf_list if w['registered'])} 个"
        if report["truncated"]:
            human += f"\n（已达单次扫描上限 {report['limit']} 个文件，列表可能不完整）"
    human += f"\nLoRA 目录：{loras.get('path')}（{loras.get('count')} 个）"
    human += "\n可用 LoRA 加载器：" + (", ".join(x["class_type"] for x in loaders) or "（ComfyUI 没在跑，检测不到）")
    emit_ok(out, human=human, as_json=not args.human)
    return 0


def run_import(args) -> int:
    res = import_one(args.ui_json, args.id, args.name, args.lora_loader, args.force,
                     allow_external=True)
    human = f"已导入 {res['id']}：{res['nodes']} 个节点，字段 {', '.join(res['fields']) or '（无）'}"
    if res["notes"]:
        human += "\n注意：" + "；".join(res["notes"])
    emit_ok(res, human=human, as_json=not args.human)
    return 0


def run_save(args) -> int:
    res = save_setup({"comfy_dir": args.comfy_dir, "lora_dir": args.lora_dir, "lora_loader": args.lora_loader})
    emit_ok(res, human=f"已保存到 {res['config']}\ncomfy_dir = {res['comfy_dir']}", as_json=not args.human)
    return 0
