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
import threading
import time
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

SAMPLERS = ("KSampler", "KSamplerAdvanced")
TEXT_ENCODERS = ("CLIPTextEncode", "CLIPTextEncodeSDXL", "BNK_CLIPTextEncodeAdvanced")
LATENTS = ("EmptyLatentImage", "EmptySD3LatentImage", "EmptyFlux2LatentImage")
LORA_LOADERS = ("Lora Loader (LoraManager)", "LoraLoader", "LoraLoaderModelOnly")
UNET_LOADERS = ("UNETLoader", "CheckpointLoaderSimple")

# 规模与并发上限（2026-11 性能修复）：设置向导会 rglob + 逐个解析 JSON。
# 大目录（用户把整个模型盘当 workflows）以前能一次扫几万个文件把面板拖死。
SCAN_MAX_FILES = 2000
SCAN_MAX_BYTES = 32 * 1024 * 1024   # 单次扫描最多读 32 MB 工作流 JSON
SCAN_CACHE_TTL = 45.0                # 结果缓存 45s；目录 mtime 变了立即失效
SCAN_CONCURRENCY = 3                 # 同时最多 3 个扫描
MAX_IMPORT_ITEMS = 200               # 一次保存/导入最多 200 个工作流
IMPORT_CONCURRENCY = 2               # 同时最多 2 个 UI→API 子进程
LOADER_CACHE_TTL = 60.0              # detect_lora_loaders 正常缓存 60s
LOADER_MISS_TTL = 15.0               # ComfyUI 离线/没装节点时 15s 后重试

_scan_slots = threading.BoundedSemaphore(SCAN_CONCURRENCY)
_import_slots = threading.BoundedSemaphore(IMPORT_CONCURRENCY)
_scan_cache_lock = threading.Lock()
_scan_cache: dict[tuple, tuple[float, dict]] = {}
_loader_cache_lock = threading.Lock()
_loader_cache: tuple[float, list[dict]] | None = None


class ScanBusy(RuntimeError):
    """扫描槽已满且没有可用的旧结果。"""



def _looks_like_comfy(p: Path) -> bool:
    return (p / "main.py").exists() and (p / "comfy").is_dir()


def detect_comfy() -> list[dict]:
    """在常见位置找 ComfyUI（含 main.py + comfy/ 的目录）。整体限时 4 秒。"""
    found: list[dict] = []

    def add(p: Path, source: str) -> None:
        try:
            rp = p.resolve()
        except OSError:
            return
        if not _looks_like_comfy(rp):
            return
        if any(x["path"] == str(rp) for x in found):
            return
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
    if os.name == "nt":
        for drive in "CDEFGH":
            if time.time() - start > 4:
                break
            root = Path(f"{drive}:/")
            if not root.exists():
                continue
            try:
                for child in root.iterdir():
                    if time.time() - start > 4:
                        break
                    if not child.is_dir():
                        continue
                    if "comfy" in child.name.lower():
                        add(child, "磁盘扫描")
                        inner = child / "ComfyUI"
                        if inner.is_dir():
                            add(inner, "磁盘扫描")
            except (PermissionError, OSError):
                continue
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


def _scan_cache_key(base: Path, max_files: int, max_bytes: int) -> tuple:
    """基目录 + 各工作流根目录 mtime：目录变了缓存立即失效。"""
    sig = []
    for label, root in _workflow_roots(base):
        try:
            mtime = root.stat().st_mtime_ns
        except OSError:
            mtime = 0
        sig.append((label, str(root), mtime))
    return (str(base), int(max_files), int(max_bytes), tuple(sig))


def scan_workflows_report(
    comfy_dir: str | None = None,
    *,
    max_files: int = SCAN_MAX_FILES,
    max_bytes: int = SCAN_MAX_BYTES,
) -> dict:
    """扫描工作流，带文件数/字节预算、45s 缓存和 3 路并发上限。

    返回 `truncated=True` 表示这次只看了前 N 个文件 / 前 32MB；调用方要把这个
    字段透出去，别让用户以为「目录里就这么多」。
    """
    base = config.path("comfy_dir")
    if comfy_dir:
        base = Path(comfy_dir)
    if not base:
        return {
            "items": [], "truncated": False, "scanned": 0, "read_bytes": 0,
            "limit": max_files, "cached": False,
        }

    try:
        key = _scan_cache_key(base, max_files, max_bytes)
    except OSError:
        key = (str(base), int(max_files), int(max_bytes), ())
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
        registered = {s["id"] for s in registry.load_all().values()}
        out: list[dict] = []
        seen: set[str] = set()
        scanned = 0
        read_bytes = 0
        truncated = False
        for label, root in _workflow_roots(base):
            try:
                files = root.rglob("*.json")
            except OSError:
                continue
            while True:
                try:
                    p = next(files)
                except StopIteration:
                    break
                except OSError:
                    break
                if scanned >= max_files:
                    truncated = True
                    break
                if p.name.endswith(".api.json"):
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                try:
                    key_name = str(p.resolve()).lower()
                except OSError:
                    key_name = str(p).lower()
                if key_name in seen:
                    continue
                seen.add(key_name)
                scanned += 1
                if st.st_size > 20 * 1024 * 1024:
                    continue
                if read_bytes + st.st_size > max_bytes:
                    truncated = True
                    break
                read_bytes += st.st_size
                try:
                    data = json.loads(p.read_text(encoding="utf-8-sig"))
                except Exception:
                    continue
                if not isinstance(data, dict) or "nodes" not in data:
                    continue
                try:
                    rel = str(p.parent.relative_to(root)).replace("\\", "/")
                except ValueError:
                    rel = ""
                folder = label if rel in ("", ".") else f"{label}/{rel}"
                out.append(
                    {
                        "path": str(p),
                        "name": p.stem,
                        "id": p.stem,
                        "folder": folder,
                        "nodes": len(data.get("nodes") or []),
                        "mtime": int(st.st_mtime),
                        "registered": p.stem in registered,
                    }
                )
            if truncated:
                break
        out.sort(key=lambda x: ((x.get("folder") or "").lower(), (x.get("name") or "").lower()))
        result = {
            "items": out,
            "truncated": truncated,
            "scanned": scanned,
            "read_bytes": read_bytes,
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
    if sampler:
        nid, node = sampler
        ins = node.get("inputs") or {}
        for slot, target in (("positive", "pos"), ("negative", "neg")):
            ref = ins.get(slot)
            if isinstance(ref, list) and ref and str(ref[0]) in graph:
                target_node = graph[str(ref[0])]
                if target_node.get("class_type") in TEXT_ENCODERS:
                    if target == "pos":
                        positive_id = str(ref[0])
                    else:
                        negative_id = str(ref[0])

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
    else:
        notes.append("没找到接在 sampler.positive 上的 CLIPTextEncode，需要手工指定 prompt_slot")
    if negative_id:
        add("negative", "反向提示词", negative_id, "text", "textarea")

    latent = next(((nid, n) for nid, n in graph.items() if n.get("class_type") in LATENTS), None)
    if latent:
        nid, node = latent
        ins = node.get("inputs") or {}
        linked = _linked_inputs(node)
        for key, label in (("width", "宽"), ("height", "高"), ("batch", "每批张数")):
            inp = "batch_size" if key == "batch" else key
            if inp in ins and inp not in linked:
                add(key, label, nid, inp, "int", min=64, max=2048, step=16)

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

    slot = "positive" if positive_id else None
    defaults = {}
    return {"prompt_slot": slot, "fields": fields, "defaults": defaults, "notes": notes}


def import_one(ui_json: str | Path, wf_id: str | None = None, name: str | None = None,
               lora_loader: str | None = None, overwrite: bool = False,
               comfy_python: str | None = None, allow_external: bool = False) -> dict:
    """导入一个 UI 格式工作流：转 API graph、补缺省值、推断字段、注册。

    `allow_external=False` 时源文件必须落在 ComfyUI 的 workflows 目录里；
    CLI / toolflow 可以显式传 True（调用方负责 loopback+admin）。
    转换先写临时文件，成功后经 `workflow_store` 事务写入，不再先写 workflows/。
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
        if src.stat().st_size > 20 * 1024 * 1024:
            raise CliError(E_BAD_PARAM, "工作流文件超过 20MB")
    else:
        src = validate_workflow_source(ui_json, config.path("comfy_dir"))
    del comfy_python  # 历史参数：保留签名兼容，但不再允许调用方指定解释器

    conv = Path(config.load()["_root"]) / "tools" / "ui2api.py"
    if not conv.exists():
        raise CliError(E_NOT_FOUND, "找不到 tools/ui2api.py")

    if wf_id is not None and str(wf_id).strip():
        raw_id = str(wf_id).strip()
        if not registry.valid_id(raw_id):
            raise CliError(
                E_BAD_PARAM,
                f"工作流 id 不合法：{raw_id!r}",
                hint="id 可用中文，但不能含路径分隔符/控制字符，最长 80 位，不能以 . 或 _ 开头",
            )
    else:
        raw_id = re.sub(r"[^A-Za-z0-9._-]+", "_", src.stem).strip("._-")[:64]
        if not raw_id or not re.match(r"^[A-Za-z0-9]", raw_id):
            raw_id = f"wf_{raw_id}"[:64] if raw_id else "wf_imported"

    tmp_dir = config.state_dir("workflow_store") / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    api_out = tmp_dir / f"{raw_id}.api.json"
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
        raise CliError("convert_failed", "UI → API 转换失败", hint=(proc.stderr or proc.stdout or "")[-800:])

    try:
        graph = json.loads(api_out.read_text(encoding="utf-8-sig"))
    finally:
        with contextlib.suppress(OSError):
            api_out.unlink()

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
    spec = {
        "id": raw_id,
        "name": name or src.stem,
        "description": f"从 {src.name} 自动导入",
        "api_file": f"{raw_id}.api.json",
        "prompt_slot": auto["prompt_slot"],
        "checkpoint_hint": "；".join(auto["notes"]) if auto["notes"] else "",
        "fields": auto["fields"],
        "defaults": auto["defaults"],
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
        "path": str(src),
        "spec_file": str(fp),
        "api_file": api_file,
        "fields": [f["key"] for f in auto["fields"]],
        "prompt_slot": auto["prompt_slot"],
        "notes": warnings,
        "nodes": len(graph),
    }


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
    """
    comfy_dir = (payload.get("comfy_dir") or "").strip()
    if not comfy_dir:
        raise CliError(E_BAD_PARAM, "缺少 comfy_dir（ComfyUI 代码目录）")
    base = Path(comfy_dir)
    if not _looks_like_comfy(base):
        raise CliError(E_BAD_PARAM, f"{comfy_dir} 不像 ComfyUI 目录（要有 main.py 和 comfy/）")

    cfg = config.load()
    raw = {k: v for k, v in cfg.items() if not k.startswith("_")}
    raw["comfy_dir"] = str(base.resolve())
    if payload.get("lora_dir"):
        raw["comfy_lora_dir"] = str(Path(payload["lora_dir"]).resolve())
    if payload.get("lora_loader"):
        raw["default_lora_loader"] = payload["lora_loader"]

    default_requested = "default_workflow" in payload
    default_req = str(payload.get("default_workflow") or "").strip()
    # 先落 ComfyUI / LoRA 路径，避免导入耗时或失败时连目录都没保存
    saved = config.save(raw)

    wanted = payload.get("workflows") or []
    if not isinstance(wanted, list):
        raise CliError(E_BAD_PARAM, "workflows 必须是数组")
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
        if item.get("skip"):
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
    if default_requested:
        if not default_req:
            raw["default_workflow"] = ""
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
                raw["default_workflow"] = default_id
            else:
                default_error = f"默认工作流 {default_id} 没注册，未设置"
                raw["default_workflow"] = ""
        elif default_error:
            raw["default_workflow"] = ""

    # 指定了要导入却全部失败时，不标记 setup_done，让用户下次还能进向导重试
    if not wanted or ok:
        raw["setup_done"] = True
    config.save(raw)

    return {
        "config": str(saved),
        "comfy_dir": raw["comfy_dir"],
        "imported": imported,
        "default_workflow": raw.get("default_workflow") or "",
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
