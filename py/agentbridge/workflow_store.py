"""工作流事务写入：跨进程锁 + 同卷 staging + 快照 + 原子替换 + 回滚。

所有对 `workflows/*.json` / `*.api.json` 的写入都应走这里。
"""

from __future__ import annotations

import contextlib
import copy as _copy
import glob as _glob
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import config
from .output import CliError, E_BAD_PARAM, E_WF_INVALID, E_WF_NOT_FOUND

BACKUP_KEEP = 20
STAGING_KEEP = 20
_TS_RE = re.compile(r"^\d{8}_\d{6}_\d{6}(?:__[A-Za-z0-9_.-]+)?$")
_process_lock = threading.RLock()
_tls = threading.local()


# ------------------------------------------------------------------ 路径
def _wf_root() -> Path:
    d = Path(config.load().get("_root") or config.ROOT) / "workflows"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _backup_root() -> Path:
    d = config.state_dir("workflow_store") / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _tmp_root() -> Path:
    d = _wf_root() / ".toolflow_tmp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _prune_tmp_locked() -> None:
    """调用方须持有 lock()：只保留最近 STAGING_KEEP 个删除暂存目录。"""
    root = _tmp_root()
    try:
        dirs = sorted((d for d in root.iterdir() if d.is_dir()), key=lambda p: p.name)
    except OSError:
        return
    for d in dirs[:-STAGING_KEEP]:
        with contextlib.suppress(OSError):
            shutil.rmtree(d)


def _lock_path() -> Path:
    return _wf_root() / ".workflow_store.lock"


def _real(p: Path) -> Path:
    try:
        return Path(os.path.realpath(str(p)))
    except OSError:
        return Path(os.path.abspath(str(p)))


def safe_id(wf_id: str) -> str:
    raw = str(wf_id or "")
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_")[:40] or "wf"
    return f"{slug}_{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:10]}"


def _require_id(wf_id: str) -> str:
    """所有会拼 `workflows/<id>.json` 的入口统一校验 id。

    新 id 必须严格匹配 registry 的白名单；`../config`、绝对路径、盘符、
    反斜杠、ADS（`name:stream`）都会在进入文件操作前被拒绝。
    """
    from . import registry

    text = str(wf_id or "")
    if not registry.valid_id(text):
        raise CliError(E_BAD_PARAM, f"工作流 id 不合法：{text!r}")
    return text


def _ts() -> str:
    return time.strftime("%Y%m%d_%H%M%S") + f"_{int(time.time() * 1e6) % 1000000:06d}"


# ------------------------------------------------------------------ 文件
def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _atomic_replace(src: Path, dst: Path) -> None:
    """统一替换入口（测试 monkeypatch 这里）。

    - 同卷：os.replace；Windows 短暂占锁（errno 13 / PermissionError）短退避原地重试；
    - 跨卷（EXDEV）：独立临时文件写入 + fsync 后一次 os.replace，再删源文件；
      绝不自递归调用，避免 SameFileError 与只读句柄 fsync EBADF。
    """
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    last_error: OSError | None = None
    for attempt in range(5):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            last_error = exc
            if getattr(exc, "errno", None) == 18:  # EXDEV
                break
            if isinstance(exc, PermissionError) or getattr(exc, "errno", None) == 13:
                if attempt < 4:
                    time.sleep(0.02 * (2 ** attempt))
                    continue
            raise
    if last_error is not None and getattr(last_error, "errno", None) != 18:
        raise last_error
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".copying", dir=str(dst.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out, src.open("rb") as fin:
            shutil.copyfileobj(fin, out)
            out.flush()
            os.fsync(out.fileno())
        try:
            os.replace(tmp, dst)
        except OSError as exc:
            raise CliError(E_WF_INVALID, f"跨卷写入目标失败：{exc}") from exc
        with contextlib.suppress(OSError):
            src.unlink()
    finally:
        with contextlib.suppress(OSError):
            if tmp.exists():
                tmp.unlink()


def _sidecar_paths(*dirs: Path, wf_id: str) -> list[Path]:
    """某个工作流的旁路文件：`_src_<id>.*`、`<id>.raw.json`、`<id>.api.raw.json`。

    只按目录归属收集——custom 层的旁路在 `workflows/custom/`，根层在
    `workflows/`。不能把根目录的旁路算进 custom 层，否则删改名会顺手带走
    另一个层的文件。
    """
    out: list[Path] = []
    seen: set[str] = set()
    for base in dirs:
        base = Path(base)
        candidates = [
            *sorted(base.glob(_glob.escape(f"_src_{wf_id}.") + "*")),
            base / f"{wf_id}.raw.json",
            base / f"{wf_id}.api.raw.json",
        ]
        for path in candidates:
            if not path.is_file():
                continue
            key = os.path.normcase(str(_real(path)))
            if key in seen:
                continue
            seen.add(key)
            out.append(path)
    return out


def _analysis_path(wf_id: str) -> Path:
    return config.state_dir("toolflow") / "analysis" / f"{safe_id(wf_id)}.json"


def _within(root: Path, path: Path) -> bool:
    root_n, target = _real(Path(root)), _real(Path(path))
    try:
        return target == root_n or target.is_relative_to(root_n)
    except ValueError:
        return False


def _within_workflows(path: Path) -> bool:
    return _within(_wf_root(), path)


def _in_builtin(path: Path) -> bool:
    return _within(_wf_root() / "_builtin", path)


def _analysis_root() -> Path:
    return config.state_dir("toolflow") / "analysis"


def _backup_file(bdir: Path, rel: object) -> Path | None:
    """把备份清单中的相对路径限制在备份目录内；越界/绝对/ADS/空路径返回 None。"""
    from . import pathsafe

    raw = str(rel or "").strip()
    if not raw or "\x00" in raw or ":" in raw:
        return None
    try:
        if Path(raw).is_absolute():
            return None
    except (OSError, ValueError):
        return None
    resolved = pathsafe.resolve_within(bdir, raw)
    if resolved is None:
        return None
    try:
        if resolved.is_symlink():
            return None
    except OSError:
        return None
    return resolved


def _safe_restore_target(target: Path, *, allow_analysis: bool = False) -> bool:
    if not isinstance(target, Path) or not str(target).strip() or "\x00" in str(target):
        return False
    if _within_workflows(target) and not _in_builtin(target):
        return True
    return bool(allow_analysis and _within(_analysis_root(), target))


def _renamed_sidecar(name: str, old_id: str, new_id: str) -> str:
    prefix = f"_src_{old_id}."
    if name.startswith(prefix):
        return f"_src_{new_id}." + name[len(prefix):]
    if name == f"{old_id}.raw.json":
        return f"{new_id}.raw.json"
    if name == f"{old_id}.api.raw.json":
        return f"{new_id}.api.raw.json"
    return f"{new_id}_{name}"


def _api_target(folder: Path, api_file: str, wf_id: str) -> Path:
    """还原时把 api_file 放回同层；相对子目录保留，绝对/越界只取 basename。"""
    raw = str(api_file or "").strip()
    rel = Path(raw)
    if (
        raw
        and not rel.is_absolute()
        and not re.match(r"^[A-Za-z]:", raw)
        and ".." not in rel.parts
    ):
        target = folder / rel
        if _within(folder, target):
            return target
    return folder / (rel.name or f"{wf_id}.api.json")


def _write_json(path: Path, data: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2))
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        _atomic_replace(Path(tmp), path)
    finally:
        if os.path.exists(tmp):
            with contextlib.suppress(OSError):
                os.unlink(tmp)


# ------------------------------------------------------------------ 锁
@contextlib.contextmanager
def _file_lock():
    path = _lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+b")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            locked = True
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            locked = True
        yield
    finally:
        if locked:
            with contextlib.suppress(OSError):
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()


@contextlib.contextmanager
def lock():
    """固定顺序：registry.spec_lock → 进程锁 → 文件锁；线程内可重入。"""
    depth = getattr(_tls, "depth", 0)
    if depth:
        _tls.depth = depth + 1
        try:
            yield
        finally:
            _tls.depth = depth
        return
    from . import registry

    with registry.spec_lock():
        with _process_lock:
            with _file_lock():
                _tls.depth = 1
                try:
                    yield
                finally:
                    _tls.depth = 0


# ------------------------------------------------------------------ 源解析
def find_layers(wf_id: str) -> list[dict]:
    wf_id = _require_id(wf_id)
    root = _real(_wf_root())
    out = []
    for folder, source in (
        (root / "custom", "custom"),
        (root, "user"),
        (root / "_builtin", "builtin"),
    ):
        p = _real(folder / f"{wf_id}.json")
        if p != root and not p.is_relative_to(root):
            raise CliError(E_BAD_PARAM, f"工作流路径越界：{wf_id!r}")
        if p.is_file():
            out.append({"path": p, "source": source})
    return out


def effective(wf_id: str) -> dict:
    from . import registry

    return registry.get(str(wf_id))


def is_builtin(wf_id: str) -> bool:
    layers = find_layers(wf_id)
    return bool(layers and layers[0]["source"] == "builtin")


def resolve_spec(wf_id: str) -> Path:
    layers = find_layers(wf_id)
    if not layers:
        raise CliError(E_WF_NOT_FOUND, f"没有注册名为 {wf_id} 的工作流")
    return layers[0]["path"]


def resolve_graph(spec: dict) -> Path:
    raw = str(spec.get("api_file") or "").strip()
    if not raw:
        raise CliError(E_WF_INVALID, "spec 缺少 api_file")
    p = Path(raw)
    if not p.is_absolute():
        p = Path(str(spec.get("_file") or resolve_spec(str(spec.get("id"))))).parent / p
    p = _real(p)
    roots = [_real(_wf_root()), _real(Path(str(spec.get("_file") or "")).parent)] if spec.get("_file") else [_real(_wf_root())]
    if not any(p == r or p.is_relative_to(r) for r in roots):
        raise CliError("path_denied", f"graph 越出 workflows：{p}")
    return p


def _variant_relative_names(spec: dict, spec_path: Path, default_graph: Path,
                            new_id: str | None = None) -> dict[str, str]:
    """返回每个变体相对 spec 目录的文件名；new_id 用于重命名/复制时生成新前缀。"""
    out: dict[str, str] = {}
    old_id = str(spec.get("id") or "")
    for vid, vp in _variant_graph_paths(spec, spec_path).items():
        if vp == default_graph:
            name = f"{new_id}.api.json" if new_id else vp.name
        elif new_id:
            old_name = vp.name
            prefix = f"{old_id}."
            if old_id and old_name.startswith(prefix) and old_name.endswith(".api.json"):
                name = f"{new_id}." + old_name[len(prefix):]
            else:
                safe = re.sub(r"[^A-Za-z0-9_-]+", "_", str(vid))[:32] or "variant"
                name = f"{new_id}.{safe}.api.json"
        else:
            name = vp.name
        out[str(vid)] = name
    return out


def _variant_graph_paths(spec: dict, spec_path: Path) -> dict[str, Path]:
    raw = spec.get("api_variants")
    if not isinstance(raw, dict) or not raw:
        return {}
    base = _real(spec_path.parent)
    root = _real(_wf_root())
    out: dict[str, Path] = {}
    for vid, rel in raw.items():
        if not isinstance(rel, str) or not rel.strip():
            continue
        p = Path(rel)
        if not p.is_absolute():
            p = base / p
        rp = _real(p)
        if not (rp == base or rp.is_relative_to(base) or rp == root or rp.is_relative_to(root)):
            raise CliError("path_denied", f"变体图形越出 workflows：{rp}")
        out[str(vid)] = rp
    return out


# ------------------------------------------------------------------ 快照
def _snapshot_locked(wf_id: str, reason: str, created_by: str = "",
                     created_paths: list[Path] | None = None,
                     created_source: str = "", include_analysis: bool = False,
                     include_raw: bool = False) -> dict:
    layers = find_layers(wf_id)
    ts = _ts()
    bdir = _backup_root() / safe_id(wf_id) / f"{ts}__{re.sub(r'[^A-Za-z0-9_.-]+', '_', reason)[:30]}"
    bdir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "id": wf_id,
        "ts": bdir.name,
        "reason": reason,
        "created_by": created_by,
        "created": not bool(layers),
        "spec_path": "",
        "api_path": "",
        "api_file": "",
        "source": created_source if not layers else "",
        "spec_sha256": "",
        "api_sha256": "",
        "analysis_path": "",
        "analysis_sha256": "",
        "src_paths": [],
        "src_entries": [],
        "variant_entries": [],
    }
    if not layers and created_paths:
        manifest["spec_path"] = str(created_paths[0]) if len(created_paths) > 0 else ""
        manifest["api_path"] = str(created_paths[1]) if len(created_paths) > 1 else ""
        manifest["api_file"] = Path(manifest["api_path"]).name if manifest["api_path"] else ""
    if layers:
        spec_path = layers[0]["path"]
        spec = _read_json(spec_path)
        manifest.update(
            spec_path=str(spec_path),
            api_file=str(spec.get("api_file") or ""),
            source=layers[0]["source"],
            spec_sha256=_sha256(spec_path),
        )
        shutil.copy2(spec_path, bdir / "spec.json")
        try:
            graph_path = resolve_graph({**spec, "_file": str(spec_path)})
        except CliError:
            graph_path = None
        if graph_path and graph_path.is_file():
            manifest.update(api_path=str(graph_path), api_sha256=_sha256(graph_path))
            shutil.copy2(graph_path, bdir / "api.json")
        try:
            vpaths = _variant_graph_paths(spec, spec_path)
        except CliError:
            vpaths = {}
        for vid, vp in vpaths.items():
            if not vp.is_file() or (graph_path and vp == graph_path):
                continue
            vdir = bdir / "variants"
            vdir.mkdir(parents=True, exist_ok=True)
            backup_name = f"{len(manifest['variant_entries']):02d}__{vp.name}"
            shutil.copy2(vp, vdir / backup_name)
            manifest["variant_entries"].append({
                "variant": vid, "target": str(vp),
                "backup": f"variants/{backup_name}", "sha256": _sha256(vp),
            })
        # _src / raw 旁路：custom 与根目录都以各自目录归属收集。同名文件不能互相覆盖，
        # 备份里用 `srcs/<序号>__<名字>` 存，manifest 记录原始目标路径。
        bases: list[Path] = []
        for layer in layers:
            parent = Path(layer["path"]).parent
            if parent.name == "_builtin":
                continue
            if all(os.path.normcase(str(parent)) != os.path.normcase(str(b)) for b in bases):
                bases.append(parent)
        sidecars = _sidecar_paths(*bases, wf_id=wf_id)
        if not include_raw:
            # 普通编辑/改名的快照只带 `_src_`（回滚用不到 raw；raw 由 delete 快照收）
            sidecars = [p for p in sidecars if p.name.startswith(f"_src_{wf_id}.")]
        if sidecars:
            sdir = bdir / "srcs"
            sdir.mkdir(parents=True, exist_ok=True)
            for idx, src in enumerate(sidecars):
                backup_name = f"{idx:02d}__{src.name}"
                shutil.copy2(src, sdir / backup_name)
                manifest["src_paths"].append(str(src))
                manifest["src_entries"].append(
                    {
                        "target": str(src),
                        "backup": f"srcs/{backup_name}",
                        "existed": True,
                        "sha256": _sha256(src),
                    }
                )
        analysis = _analysis_path(wf_id)
        if include_analysis and analysis.is_file():
            manifest.update(
                analysis_path=str(analysis),
                analysis_sha256=_sha256(analysis),
            )
            shutil.copy2(analysis, bdir / "analysis.json")
    _write_json(bdir / "manifest.json", manifest)
    return {"dir": str(bdir), "ts": bdir.name, **manifest}


def _capture_paths_locked(wf_id: str, reason: str, paths: list[Path],
                          variant_targets: set[str] | None = None) -> dict:
    """给“即将被改写的具体文件”拍快照（restore 的 pre_restore）。

    跟 `_snapshot_locked` 的区别：这里按调用方给的目标路径记录，不假设
    effective 层；不存在的目标也会记录，回滚时删除新建文件。这样
    `target_layer=root` 而 effective 是 custom 时也不会回滚错层。
    """
    ts = _ts()
    bdir = _backup_root() / safe_id(wf_id) / f"{ts}__{re.sub(r'[^A-Za-z0-9_.-]+', '_', reason)[:30]}"
    bdir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "id": wf_id,
        "ts": bdir.name,
        "reason": reason,
        "created_by": "",
        "created": False,
        "spec_path": "",
        "api_path": "",
        "api_file": "",
        "source": "",
        "spec_sha256": "",
        "api_sha256": "",
        "analysis_path": "",
        "analysis_sha256": "",
        "src_paths": [],
        "src_entries": [],
        "entries": [],
        "variant_entries": [],
    }
    files_dir = bdir / "files"
    seen: set[str] = set()
    for idx, raw in enumerate(paths):
        target = Path(raw)
        key = os.path.normcase(str(target))
        if key in seen:
            continue
        seen.add(key)
        entry: dict[str, Any] = {"target": str(target), "existed": target.is_file(), "backup": ""}
        if target.is_file():
            files_dir.mkdir(parents=True, exist_ok=True)
            backup_name = f"{idx:02d}__{target.name}"
            shutil.copy2(target, files_dir / backup_name)
            entry["backup"] = f"files/{backup_name}"
            entry["sha256"] = _sha256(target)
            if idx == 0:
                manifest["spec_sha256"] = entry["sha256"]
            elif idx == 1:
                manifest["api_sha256"] = entry["sha256"]
        manifest["entries"].append(entry)
        if variant_targets and str(target) in variant_targets:
            manifest["variant_entries"].append({
                "variant": "", "target": str(target), "backup": entry.get("backup", ""),
                "existed": entry.get("existed", True), "sha256": entry.get("sha256", ""),
            })
    if len(paths) >= 1:
        manifest["spec_path"] = str(Path(paths[0]))
    if len(paths) >= 2:
        manifest["api_path"] = str(Path(paths[1]))
    _write_json(bdir / "manifest.json", manifest)
    return {"dir": str(bdir), "ts": bdir.name, **manifest}


def _rollback_capture(snap: dict) -> None:
    """把 `_capture_paths_locked` 记录的文件恢复原状；原本不存在的新建文件删除。

    单个文件失败不马上中断：先尽量恢复其余文件，最后汇总成一个 OSError。
    """
    bdir = Path(snap["dir"])
    errors: list[str] = []
    for entry in snap.get("entries") or []:
        raw_target = str(entry.get("target") or "")
        if not raw_target:
            continue
        target = Path(raw_target)
        if not _safe_restore_target(target, allow_analysis=True):
            errors.append(f"{target}: 回滚目标越界")
            continue
        backup = str(entry.get("backup") or "")
        src = _backup_file(bdir, backup) if backup else None
        try:
            if src is not None and src.is_file():
                _copy_into_place(src, target)
            elif backup:
                errors.append(f"{target}: 回滚备份源越界或缺失")
            elif not entry.get("existed", True):
                # 目标本来就不存在，且这次操作也没创建成功：无需回滚，不能掩盖原始错误。
                try:
                    target.unlink()
                except FileNotFoundError:
                    pass
        except OSError as exc:
            errors.append(f"{target}: {exc}")
    if errors:
        raise OSError("pre_restore 回滚部分失败：" + "；".join(errors))



def snapshot(wf_id: str, reason: str, created_by: str = "") -> dict:
    wf_id = _require_id(wf_id)
    with lock():
        return _snapshot_locked(wf_id, reason, created_by)


def _copy_into_place(src: Path, dst: Path) -> None:
    """把备份文件复制回目标（不消耗备份本身）。"""
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + dst.name + ".", suffix=".restore", dir=str(dst.parent))
    os.close(fd)
    try:
        shutil.copy2(src, tmp)
        _atomic_replace(Path(tmp), dst)
    finally:
        if os.path.exists(tmp):
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def _restore_files_from_snapshot(snap: dict) -> None:
    bdir = Path(snap["dir"])
    errors: list[str] = []

    def restore_one(src: Path, dst: Path, *, allow_analysis: bool = False) -> None:
        if not _safe_restore_target(dst, allow_analysis=allow_analysis):
            errors.append(f"{dst}: 快照回滚目标越界")
            return
        rel = os.path.relpath(src, bdir).replace("\\", "/")
        checked = _backup_file(bdir, rel)
        if checked is None or _real(checked) != _real(src):
            errors.append(f"{src}: 快照回滚源越界")
            return
        try:
            _copy_into_place(checked, dst)
        except OSError as exc:
            errors.append(f"{dst}: {exc}")

    spec = bdir / "spec.json"
    if spec.is_file() and snap.get("spec_path"):
        restore_one(spec, Path(snap["spec_path"]))
    api = bdir / "api.json"
    if api.is_file() and snap.get("api_path"):
        restore_one(api, Path(snap["api_path"]))
    for entry in snap.get("variant_entries") or []:
        src = _backup_file(bdir, entry.get("backup"))
        if src is not None and src.is_file() and entry.get("target"):
            restore_one(src, Path(str(entry["target"])))
    entries = snap.get("src_entries") or []
    if entries:
        for entry in entries:
            src = _backup_file(bdir, entry.get("backup"))
            if src is not None and src.is_file():
                restore_one(src, Path(str(entry.get("target") or "")))
    else:
        # 旧备份：旁路文件平铺在备份根目录
        for raw in snap.get("src_paths") or []:
            src = _backup_file(bdir, Path(str(raw)).name)
            if src is not None and src.is_file():
                restore_one(src, Path(str(raw)))
    if snap.get("analysis_path") and (bdir / "analysis.json").is_file():
        target = Path(str(snap["analysis_path"]))
        if _within(_analysis_root(), target):
            restore_one(bdir / "analysis.json", target, allow_analysis=True)
        else:
            errors.append(f"{target}: 快照回滚分析目标越界")
    if errors:
        raise OSError("快照回滚部分失败：" + "；".join(errors))


# ------------------------------------------------------------------ 写入
def _validate_graph_shape(graph: Any) -> None:
    if not isinstance(graph, dict) or not graph:
        raise CliError(E_BAD_PARAM, "graph 必须是非空对象")
    for nid, node in graph.items():
        if not isinstance(node, dict):
            raise CliError(E_BAD_PARAM, f"节点 {nid} 不是对象")
        cls = node.get("class_type")
        if not isinstance(cls, str) or not cls.strip():
            raise CliError(E_BAD_PARAM, f"节点 {nid} 缺少 class_type")
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            raise CliError(E_BAD_PARAM, f"节点 {nid} 的 inputs 不是对象")
        for name, value in inputs.items():
            if isinstance(value, (list, tuple)):
                if not (len(value) == 2 and isinstance(value[1], int) and not isinstance(value[1], bool)):
                    raise CliError(E_BAD_PARAM, f"节点 {nid}.{name} 的 link 必须是 [node, slot]")
            elif isinstance(value, dict):
                if "__value__" not in value or not isinstance(value["__value__"], list):
                    raise CliError(E_BAD_PARAM, f"节点 {nid}.{name} 的对象值只允许 __value__ 数组")


def mutate(wf_id: str, reason: str, *, mutate_spec: Callable | None = None,
           mutate_graph: Callable | None = None, mutate_variant_graphs: dict[str, Callable] | None = None,
           create: bool = False, force: bool = False, api_filename: str | None = None,
           backup: bool = True) -> dict:
    from . import registry

    wf_id = _require_id(wf_id)
    with lock():
        layers = find_layers(wf_id)
        existing = layers[0] if layers else None
        if create and existing and not force:
            raise CliError(E_WF_INVALID, f"工作流 {wf_id} 已存在，覆盖请加 --force")
        if not create and not existing:
            raise CliError(E_WF_NOT_FOUND, f"没有注册名为 {wf_id} 的工作流")

        created_paths: list[Path] = []
        if existing:
            spec_path = existing["path"]
            source = existing["source"]
            spec_data = _read_json(spec_path)
            graph_path = resolve_graph({**spec_data, "_file": str(spec_path)})
            if source == "builtin":
                custom = _wf_root() / "custom"
                custom.mkdir(parents=True, exist_ok=True)
                new_spec = custom / f"{wf_id}.json"
                new_graph = custom / Path(api_filename or graph_path.name).name
                if not new_spec.exists():
                    shutil.copy2(spec_path, new_spec)
                    created_paths.append(new_spec)
                else:
                    new_spec = spec_path
                if graph_path.is_file() and not new_graph.exists():
                    shutil.copy2(graph_path, new_graph)
                    created_paths.append(new_graph)
                raw_variants = spec_data.get("api_variants")
                if isinstance(raw_variants, dict) and raw_variants:
                    src_dir = Path(spec_path).parent
                    copied_variants = {}
                    for vid, rel in raw_variants.items():
                        if not isinstance(rel, str) or not rel.strip():
                            continue
                        rel_p = Path(rel)
                        if rel_p.is_absolute() or ":" in rel or "\x00" in rel:
                            raise CliError("path_denied", "内置变体图路径越界")
                        # src_vp 必须在 workflows 根内（允许内置目录作为源），拒绝 ../ 与绝对路径
                        cand = Path(rel)
                        if not cand.is_absolute():
                            try:
                                raw_root = Path(os.path.realpath(str(_wf_root())))
                                src_vp = Path(os.path.realpath(str(src_dir / cand)))
                                src_vp.relative_to(raw_root)
                            except (OSError, ValueError):
                                src_vp = None
                        else:
                            src_vp = None
                        if src_vp is None:
                            raise CliError("path_denied", "内置变体图路径越界")
                        name = rel_p.name
                        if not name or name in (".", ".."):
                            raise CliError("path_denied", "内置变体图文件名不合法")
                        dst_vp = custom / name
                        if src_vp.is_file() and not dst_vp.exists():
                            shutil.copy2(src_vp, dst_vp)
                            created_paths.append(dst_vp)
                        copied_variants[str(vid)] = os.path.relpath(dst_vp, custom).replace("\\", "/")
                    spec_data["api_variants"] = copied_variants
                    if new_spec.is_file():
                        disk_spec = _read_json(new_spec)
                        disk_spec["api_variants"] = copied_variants
                        _write_json(new_spec, disk_spec)
                for base in (spec_path.parent, _wf_root()):
                    for src in sorted(Path(base).glob(f"_src_{wf_id}.*")):
                        if src.is_file() and not (custom / src.name).exists():
                            shutil.copy2(src, custom / src.name)
                            created_paths.append(custom / src.name)
                spec_path, graph_path, source = new_spec, new_graph, "custom"
                spec_data["api_file"] = os.path.relpath(graph_path, spec_path.parent).replace("\\", "/")
        else:
            spec_path = _wf_root() / f"{wf_id}.json"
            graph_path = _wf_root() / Path(api_filename or f"{wf_id}.api.json").name
            spec_data = {"id": wf_id, "name": wf_id, "description": "", "api_file": graph_path.name,
                         "prompt_slot": None, "fields": [], "defaults": {}}
            source = "user"
            for p in (spec_path, graph_path):
                if not p.exists():
                    created_paths.append(p)

        snap = _snapshot_locked(
            wf_id, reason, "",
            created_paths=created_paths if not existing else None,
            created_source=source,
        ) if backup else None
        try:
            spec_data = _read_json(spec_path) if spec_path.exists() else dict(spec_data)
            graph_data = _read_json(graph_path) if graph_path.exists() else {}
            if mutate_spec:
                mutate_spec(spec_data)
            if mutate_graph:
                mutate_graph(graph_data)
            if not isinstance(spec_data, dict):
                raise CliError(E_BAD_PARAM, "spec 必须是对象")
            _validate_graph_shape(graph_data)
            spec_data["id"] = wf_id
            spec_data["api_file"] = os.path.relpath(graph_path, spec_path.parent).replace("\\", "/")
            variant_writes: dict[Path, Any] = {}
            if mutate_variant_graphs and isinstance(spec_data.get("api_variants"), dict):
                vpaths = _variant_graph_paths(spec_data, spec_path)
                for vid, fn in mutate_variant_graphs.items():
                    vp = vpaths.get(str(vid))
                    if vp is None:
                        raise CliError(E_BAD_PARAM, f"工作流没有变体：{vid!r}")
                    if vp == graph_path:
                        continue
                    vdata = _read_json(vp)
                    fn(vdata)
                    _validate_graph_shape(vdata)
                    variant_writes[vp] = vdata
            _write_json(graph_path, graph_data)
            for vp, vdata in variant_writes.items():
                _write_json(vp, vdata)
            _write_json(spec_path, spec_data)
        except Exception:
            if created_paths:
                for p in created_paths:
                    with contextlib.suppress(OSError):
                        p.unlink()
            elif snap:
                _restore_files_from_snapshot(snap)
            raise
        registry.load_all(refresh=True)
        warnings = _prune_locked(wf_id)
        return {
            "id": wf_id,
            "spec": spec_data,
            "spec_path": str(spec_path),
            "api_path": str(graph_path),
            "source": source,
            "backup": snap,
            "changed": True,
            "warnings": warnings,
        }


# ------------------------------------------------------------------ 备份/还原
def backups(wf_id: str) -> list[dict]:
    wf_id = _require_id(wf_id)
    root = _backup_root() / safe_id(wf_id)
    if not root.is_dir():
        return []
    out = []
    for d in sorted(root.iterdir(), reverse=True):
        if not d.is_dir():
            continue
        try:
            m = _read_json(d / "manifest.json")
        except Exception:
            continue
        out.append(m)
    return out


def _prune_locked(wf_id: str) -> list[str]:
    warnings = []
    root = _backup_root() / safe_id(wf_id)
    if not root.is_dir():
        return warnings
    dirs = sorted([d for d in root.iterdir() if d.is_dir()], key=lambda p: p.name)
    for d in dirs[:-BACKUP_KEEP]:
        try:
            shutil.rmtree(d)
        except OSError as exc:
            warnings.append(f"prune {d.name}: {exc}")
    return warnings


def prune(wf_id: str, keep: int = BACKUP_KEEP) -> int:
    wf_id = _require_id(wf_id)
    with lock():
        root = _backup_root() / safe_id(wf_id)
        if not root.is_dir():
            return 0
        dirs = sorted([d for d in root.iterdir() if d.is_dir()], key=lambda p: p.name)
        removed = 0
        for d in dirs[:-max(1, keep)]:
            try:
                shutil.rmtree(d)
                removed += 1
            except OSError:
                pass
        return removed


def restore(wf_id: str, ts: str, *, target_layer: str = "auto") -> dict:
    wf_id = _require_id(wf_id)
    if target_layer not in ("auto", "root", "custom"):
        raise CliError(E_BAD_PARAM, f"target_layer 不支持：{target_layer!r}")
    with lock():
        # builtin 只读：core 也拦，不能只依赖 toolflow/editor.restore。
        if is_builtin(wf_id):
            raise CliError("forbidden", "builtin 工作流是只读的，不能还原")
        ts = str(ts or "").strip()
        if not _TS_RE.match(ts) or "/" in ts or "\\" in ts or ".." in ts:
            raise CliError(E_BAD_PARAM, f"备份 ts 不合法：{ts!r}")
        items = [m for m in backups(wf_id) if m.get("ts") == ts]
        if not items:
            raise CliError(E_WF_NOT_FOUND, f"没有这个备份：{wf_id} / {ts}")
        m = items[0]
        bdir = _backup_root() / safe_id(wf_id) / Path(ts).name
        if not bdir.is_dir():
            raise CliError(E_WF_NOT_FOUND, f"备份目录不存在：{bdir.name}")
        layers = find_layers(wf_id)
        eff = layers[0] if layers else None
        if target_layer == "custom":
            layer = "custom"
        elif target_layer == "root":
            layer = "root"
        else:
            layer = "custom" if eff and eff["source"] == "custom" else "root"
        folder = _wf_root() / ("custom" if layer == "custom" else "")
        folder.mkdir(parents=True, exist_ok=True)
        spec_target = folder / f"{wf_id}.json"
        api_name = str(m.get("api_file") or f"{wf_id}.api.json")
        api_target = _api_target(folder, api_name, wf_id)

        # 先把“这次 restore 会碰到的所有目标”列出来，再按目标路径拍 pre 快照。
        # 不能只拍 effective 层：target_layer=root 而 custom 遮蔽时，旧实现回滚错层。
        writes: list[tuple[Path, Path, str]] = []  # (target, source, expected sha)
        deletes: list[Path] = []
        captured_entries = m.get("entries") or []
        if captured_entries:
            # 通用快照（restore 自己写的 pre_restore）：内容在 `files/NN__<name>`，
            # 必须按 entries 回滚。它没有 spec.json/api.json，旧逻辑会变成 no-op。
            recorded_layer = None
            requested = target_layer if target_layer in ("root", "custom") else None
            retarget: dict[str, Path] = {}
            if requested:
                # 与普通备份一致：target_layer 只决定 spec/api 落在哪层；
                # 旁路（_src/raw）与 analysis 仍按快照记录写回。
                target_folder = _wf_root() / ("custom" if requested == "custom" else "")
                if m.get("spec_path"):
                    retarget[str(m["spec_path"])] = target_folder / f"{wf_id}.json"
                if m.get("api_path"):
                    retarget[str(m["api_path"])] = target_folder / Path(str(m["api_path"])).name
                for entry in m.get("variant_entries") or []:
                    raw_target = str(entry.get("target") or "")
                    if raw_target:
                        retarget[raw_target] = target_folder / Path(raw_target).name
                layer = requested
            analysis_root = config.state_dir("toolflow") / "analysis"
            for entry in captured_entries:
                raw_target = str(entry.get("target") or "")
                if not raw_target:
                    continue
                target = retarget.get(raw_target, Path(raw_target))
                in_workflows = _within_workflows(target)
                in_analysis = _within(analysis_root, target)
                if not (in_workflows or in_analysis):
                    raise CliError("path_denied", f"pre_restore 目标越界：{target}")
                if in_workflows and _in_builtin(target):
                    raise CliError("forbidden", f"pre_restore 不能写 _builtin：{target}")
                if in_workflows and recorded_layer is None:
                    recorded_layer = "custom" if _within(_wf_root() / "custom", target) else "root"
                backup = str(entry.get("backup") or "")
                src = _backup_file(bdir, backup) if backup else None
                if entry.get("existed", True):
                    if src is None or not src.is_file():
                        raise CliError("backup_corrupt", f"pre_restore 备份缺文件：{target}")
                    writes.append((target, src, str(entry.get("sha256") or "")))
                else:
                    deletes.append(target)
            if requested is None:
                layer = recorded_layer or layer
        elif m.get("created"):
            # created=true 的语义是“撤销创建”：只删 manifest 记录的创建路径。
            # written_layer 仍表示本次 restore 选择的目标层（面板/P2 O34 口径），
            # 不代表实际删除的文件所在层；字段语义保持不变。
            created = [Path(p) for p in (m.get("spec_path"), m.get("api_path")) if p]
            created += [Path(str(e.get("target"))) for e in (m.get("variant_entries") or [])
                        if e.get("target")]
            if not created:
                created = [spec_target, api_target]
            for target in created:
                if not _within_workflows(target):
                    raise CliError("path_denied", f"备份记录的目标越出 workflows：{target}")
                if _in_builtin(target):
                    raise CliError("forbidden", f"备份记录的目标在 _builtin：{target}")
            deletes = created
        else:
            spec_src = bdir / "spec.json"
            if spec_src.is_file():
                writes.append((spec_target, spec_src, str(m.get("spec_sha256") or "")))
            api_src = bdir / "api.json"
            if api_src.is_file():
                writes.append((api_target, api_src, str(m.get("api_sha256") or "")))
            entries = m.get("src_entries") or []
            if entries:
                for entry in entries:
                    backup = str(entry.get("backup") or "")
                    src = _backup_file(bdir, backup) if backup else None
                    if backup and src is None:
                        raise CliError("path_denied", f"备份文件路径越界：{backup}")
                    if src is not None and src.is_file():
                        target = Path(str(entry.get("target")))
                        if not _within_workflows(target) or _in_builtin(target):
                            raise CliError("path_denied", f"备份旁路目标越界：{target}")
                        writes.append((target, src, str(entry.get("sha256") or "")))
            else:
                # 旧备份：旁路文件平铺在备份根目录
                for raw in m.get("src_paths") or []:
                    src = bdir / Path(raw).name
                    if src.is_file():
                        target = Path(raw)
                        if not _within_workflows(target) or _in_builtin(target):
                            raise CliError("path_denied", f"备份旁路目标越界：{target}")
                        writes.append((target, src, ""))
            for entry in m.get("variant_entries") or []:
                backup = str(entry.get("backup") or "")
                src = _backup_file(bdir, backup) if backup else None
                if backup and src is None:
                    raise CliError("path_denied", f"备份文件路径越界：{backup}")
                target = folder / Path(str(entry.get("target") or "")).name
                if src is None or not src.is_file() or not target.name:
                    continue
                if not _within_workflows(target) or _in_builtin(target):
                    raise CliError("path_denied", f"备份变体目标越界：{target}")
                if target in deletes or any(t == target for t, _s, _h in writes):
                    continue
                writes.append((target, src, str(entry.get("sha256") or "")))
            if m.get("analysis_path") and (bdir / "analysis.json").is_file():
                # 备份可能因 rename 换了 id 目录；analysis 跟着当前 wf_id 落位
                writes.append(
                    (
                        _analysis_path(wf_id),
                        bdir / "analysis.json",
                        str(m.get("analysis_sha256") or ""),
                    )
                )

        capture_targets = list(deletes) + [target for target, _src, _sha in writes]
        variant_names = {Path(str(e.get("target") or "")).name for e in (m.get("variant_entries") or [])
                         if e.get("target")}
        variant_targets = {
            str(t) for t in capture_targets
            if t.name in variant_names and t != spec_target and t != api_target
        }
        pre = _capture_paths_locked(wf_id, "pre_restore", capture_targets,
                                    variant_targets=variant_targets)
        try:
            for target in deletes:
                try:
                    target.unlink()
                except FileNotFoundError:
                    pass
            for target, src, expected in writes:
                if expected and _sha256(src) != expected:
                    raise CliError("backup_corrupt", f"备份文件哈希不匹配：{src.name}")
                _copy_into_place(src, target)
        except Exception:
            _rollback_capture(pre)
            raise
        from . import registry
        registry.load_all(refresh=True)
        eff_after = None
        try:
            eff_after = registry.get(wf_id)
        except CliError:
            pass
        warning_parts = []
        if layer == "root" and eff_after and eff_after.get("_source") == "custom":
            warning_parts.append("root 已恢复但被 custom 遮蔽")
        return {
            "id": wf_id,
            "written_layer": layer,
            "effective_source": eff_after.get("_source") if eff_after else None,
            "warning": "；".join(warning_parts),
            "backup": pre,
        }


# ------------------------------------------------------------------ 引用 / 删除 / 改名 / 复制
def _references(wf_id: str) -> list[dict]:
    out = []
    state = config.state_dir("")
    for sub in ("presets", "batches"):
        folder = state / sub
        if not folder.is_dir():
            continue
        for fp in sorted(folder.glob("*.json")):
            try:
                data = _read_json(fp)
            except Exception:
                continue
            text = json.dumps(data, ensure_ascii=False)
            if f'"{wf_id}"' in text:
                out.append({"file": str(fp), "kind": sub})
    return out


def delete(wf_id: str, *, scope: str = "effective", force_refs: bool = False) -> dict:
    wf_id = _require_id(wf_id)
    if scope not in ("effective", "all"):
        raise CliError(E_BAD_PARAM, f"scope 不支持：{scope!r}")
    with lock():
        layers = find_layers(wf_id)
        if not layers:
            raise CliError(E_WF_NOT_FOUND, f"没有注册名为 {wf_id} 的工作流")
        if layers[0]["source"] == "builtin":
            raise CliError("forbidden", "builtin 工作流不能删除")
        refs = _references(wf_id)
        if refs and not force_refs:
            return {"deleted": False, "references": refs, "id": wf_id}
        snap = _snapshot_locked(wf_id, "delete", include_analysis=True, include_raw=True)
        targets = layers if scope == "all" else layers[:1]
        targets = [x for x in targets if x["source"] != "builtin"]
        staging = _tmp_root() / _ts()
        staging.mkdir(parents=True, exist_ok=True)
        moved: list[tuple[Path, Path]] = []
        try:
            for layer in targets:
                spec = layer["path"]
                layer_dir = staging / layer["source"]
                layer_dir.mkdir(parents=True, exist_ok=True)
                try:
                    spec_data = _read_json(spec)
                    graph = resolve_graph({**spec_data, "_file": str(spec)})
                except Exception:
                    graph = None
                pairs = [(spec, layer_dir / spec.name)]
                if graph and graph.is_file():
                    pairs.append((graph, layer_dir / graph.name))
                if graph is not None:
                    try:
                        for vp in _variant_graph_paths({**spec_data, "_file": str(spec)}, spec).values():
                            if not vp.is_file() or vp == graph or _in_builtin(vp):
                                continue
                            if not _within(spec.parent, vp):
                                continue
                            pairs.append((vp, layer_dir / vp.name))
                    except CliError:
                        pass
                # 旁路只按目录归属清理：custom 层的 `_src_`/raw 只从 custom 移，
                # 根层的从根移。同一文件名在两个层各有一份时落到不同 staging 子目录，
                # 不会互相覆盖。
                for raw in _sidecar_paths(spec.parent, wf_id=wf_id):
                    pairs.append((raw, layer_dir / raw.name))
                for src, dst in pairs:
                    if src.is_file():
                        _atomic_replace(src, dst)
                        moved.append((src, dst))
            def _clear_default(cfg):
                if str(cfg.get("default_workflow") or "") == wf_id:
                    cfg["default_workflow"] = ""
            config.update(_clear_default)
        except Exception:
            for src, dst in reversed(moved):
                with contextlib.suppress(OSError):
                    _atomic_replace(dst, src)
            raise
        builtin_remains = any(x["source"] == "builtin" for x in layers)
        target_ids = {id(x) for x in targets}
        remaining = [x["source"] for x in layers if id(x) not in target_ids]
        warning = ""
        if scope == "all" and builtin_remains:
            warning = "该 id 仍会从 builtin 出现"
        elif remaining:
            warning = "shadow 层会复活：" + "、".join(remaining)
        analysis = _analysis_path(wf_id)
        # 另一层还活着时保留 analysis；只有 scope=all 或删完无剩余层才清理。
        if analysis.is_file() and (scope == "all" or not remaining):
            dest = analysis.parent / "_deleted"
            dest.mkdir(exist_ok=True)
            with contextlib.suppress(OSError):
                _atomic_replace(analysis, dest / analysis.name)
        from . import registry
        _prune_tmp_locked()
        registry.load_all(refresh=True)
        return {
            "deleted": True,
            "id": wf_id,
            "deleted_layers": [x["source"] for x in targets],
            "written_layers": [x["source"] for x in targets],
            "builtin_remains": builtin_remains,
            "warning": warning,
            "references": refs,
            "backup": snap,
        }


def rename(wf_id: str, new_id: str, *, scope: str = "effective", force_refs: bool = False) -> dict:
    from . import registry

    wf_id, new_id = _require_id(wf_id), str(new_id or "")
    if scope not in ("effective", "all"):
        raise CliError(E_BAD_PARAM, f"scope 不支持：{scope!r}")
    if not registry.valid_id(new_id):
        raise CliError(E_BAD_PARAM, f"新 id 不合法：{new_id!r}")
    with lock():
        layers = find_layers(wf_id)
        if not layers:
            raise CliError(E_WF_NOT_FOUND, f"没有注册名为 {wf_id} 的工作流")
        if find_layers(new_id):
            raise CliError(E_WF_INVALID, f"目标 id 已存在：{new_id}")
        builtin_shadow = any(x["source"] == "builtin" for x in layers)
        if builtin_shadow and (scope == "all" or len(layers) == 1):
            return {"renamed": False, "conflict": "builtin_shadow", "id": wf_id}
        refs = _references(wf_id)
        if refs and not force_refs:
            return {"renamed": False, "references": refs, "id": wf_id}
        snap = _snapshot_locked(wf_id, "rename")
        targets = layers if scope == "all" else layers[:1]
        targets = [x for x in targets if x["source"] != "builtin"]
        moved = []
        try:
            for layer in targets:
                spec = layer["path"]
                data = _read_json(spec)
                graph = resolve_graph({**data, "_file": str(spec)})
                new_spec = spec.parent / f"{new_id}.json"
                new_graph = spec.parent / f"{new_id}.api.json"
                _atomic_replace(spec, new_spec)
                moved.append((new_spec, spec))
                old_variants = _variant_graph_paths({**data, "_file": str(spec)}, spec)
                new_variant_names = _variant_relative_names({**data, "_file": str(spec)}, spec, graph, new_id) \
                    if old_variants else {}
                new_variant_paths: dict[str, Path] = {}
                for vid, old_path in old_variants.items():
                    dst = spec.parent / new_variant_names[vid]
                    new_variant_paths[vid] = dst
                    if old_path == graph:
                        continue
                    if old_path.is_file():
                        if dst.exists() and dst != old_path:
                            raise CliError(E_WF_INVALID, f"目标变体文件已存在：{dst.name}")
                        _atomic_replace(old_path, dst)
                        moved.append((dst, old_path))
                if graph.is_file():
                    _atomic_replace(graph, new_graph)
                    moved.append((new_graph, graph))
                # 旁路只迁本层目录里的；另一层的同名文件留给另一层。
                for raw in _sidecar_paths(spec.parent, wf_id=wf_id):
                    dst = spec.parent / _renamed_sidecar(raw.name, wf_id, new_id)
                    _atomic_replace(raw, dst)
                    moved.append((dst, raw))
                # spec 的内容改写放到最后：前面任何一步失败，回滚只搬文件，
                # 目标路径上的内容和原名一致；如果先改写再搬旁路，回滚会把
                # 带新 id 的 spec 搬回旧名字。
                data["id"] = new_id
                data["api_file"] = os.path.relpath(new_graph, spec.parent).replace("\\", "/")
                if old_variants:
                    data["api_variants"] = {
                        vid: os.path.relpath(new_variant_paths[vid], spec.parent).replace("\\", "/")
                        for vid in old_variants
                    }
                _write_json(new_spec, data)
            def _rename_default(cfg):
                if str(cfg.get("default_workflow") or "") == wf_id:
                    cfg["default_workflow"] = new_id
            config.update(_rename_default)
        except Exception:
            for moved_to, moved_from in reversed(moved):
                with contextlib.suppress(OSError):
                    _atomic_replace(moved_to, moved_from)
            raise
        registry.load_all(refresh=True)
        # analysis 跟随改名（失败只记 warning）
        warnings = []
        try:
            old_a = _analysis_path(wf_id)
            new_a = _analysis_path(new_id)
            if old_a.is_file():
                _atomic_replace(old_a, new_a)
        except OSError as exc:
            warnings.append(f"analysis 迁移失败：{exc}")
        # 备份目录也跟随改名（旧备份仍可从新 id 访问）
        try:
            old_b = _backup_root() / safe_id(wf_id)
            new_b = _backup_root() / safe_id(new_id)
            if old_b.is_dir():
                if new_b.exists():
                    for child in old_b.iterdir():
                        if child.is_dir():
                            shutil.copytree(child, new_b / child.name, dirs_exist_ok=True)
                    shutil.rmtree(old_b)
                else:
                    _atomic_replace(old_b, new_b)
        except OSError as exc:
            warnings.append(f"备份迁移失败：{exc}")
        target_ids = {id(x) for x in targets}
        remaining = [x["source"] for x in layers if id(x) not in target_ids]
        return {"renamed": True, "id": new_id, "from": wf_id, "backup": snap,
                "builtin_shadow": builtin_shadow,
                "warning": ("shadow 层会复活：" + "、".join(remaining)) if remaining else "",
                "warnings": warnings}


def copy(wf_id: str, new_id: str, name: str | None = None, force: bool = False) -> dict:
    from . import registry

    wf_id, new_id = _require_id(wf_id), str(new_id or "")
    if not registry.valid_id(new_id):
        raise CliError(E_BAD_PARAM, f"新 id 不合法：{new_id!r}")
    layers = find_layers(wf_id)
    if not layers:
        raise CliError(E_WF_NOT_FOUND, f"没有注册名为 {wf_id} 的工作流")
    spec = _read_json(layers[0]["path"])
    graph_path = resolve_graph({**spec, "_file": str(layers[0]["path"])})
    graph = _read_json(graph_path) if graph_path.is_file() else {}
    new_spec = _copy.deepcopy(spec)
    new_spec["id"] = new_id
    if name:
        new_spec["name"] = name
    source_variants: dict[str, Path] = {}
    variant_copies: list[tuple[Path, str]] = []
    try:
        source_variants = _variant_graph_paths({**spec, "_file": str(layers[0]["path"])}, layers[0]["path"])
    except CliError:
        source_variants = {}
    if source_variants:
        new_names = _variant_relative_names(
            {**spec, "_file": str(layers[0]["path"])}, layers[0]["path"], graph_path, new_id)
        new_spec["api_variants"] = new_names
        seen_targets = set()
        for vid, src_vp in source_variants.items():
            dst_name = new_names[vid]
            if src_vp == graph_path:
                continue
            if dst_name in seen_targets:
                raise CliError(E_WF_INVALID, f"变体目标文件名冲突：{dst_name}")
            seen_targets.add(dst_name)
            if src_vp.is_file():
                variant_copies.append((src_vp, dst_name))
    res = mutate(
        new_id,
        "copy",
        mutate_spec=lambda d: d.update(new_spec),
        mutate_graph=lambda g: g.update(_copy.deepcopy(graph)),
        create=True,
        force=force,
        api_filename=f"{new_id}.api.json",
    )
    warnings = list(res.get("warnings") or [])
    src_dir = Path(layers[0]["path"]).parent
    dst_dir = Path(res["spec_path"]).parent
    copied_variant_paths: list[Path] = []
    try:
        for src_vp, dst_name in variant_copies:
            dst_vp = dst_dir / dst_name
            _copy_into_place(src_vp, dst_vp)
            copied_variant_paths.append(dst_vp)
    except Exception:
        for p in copied_variant_paths + [Path(res["spec_path"]), Path(res["api_path"])]:
            with contextlib.suppress(OSError):
                p.unlink()
        registry.load_all(refresh=True)
        raise
    if copied_variant_paths and isinstance(res.get("backup"), dict) and res["backup"].get("dir"):
        mf = Path(str(res["backup"]["dir"])) / "manifest.json"
        if mf.is_file():
            try:
                mdata = _read_json(mf)
                ve = mdata.setdefault("variant_entries", [])
                for vp in copied_variant_paths:
                    ve.append({"variant": "", "target": str(vp), "backup": "",
                               "existed": True, "sha256": _sha256(vp)})
                _write_json(mf, mdata)
                res["backup"]["variant_entries"] = ve
            except (OSError, ValueError):
                warnings.append("复制备份未记录变体文件")
    # 源画布 / raw 旁路复制（只迁 effective 层目录；目标跟着 res.spec_path 所在层）。
    # 失败只记 warning，不回滚已提交的 copy。
    for src in _sidecar_paths(src_dir, wf_id=wf_id):
        dst = dst_dir / _renamed_sidecar(src.name, wf_id, new_id)
        try:
            _copy_into_place(src, dst)
        except OSError as exc:
            warnings.append(f"源文件复制失败：{exc}")
    try:
        old_a = _analysis_path(wf_id)
        new_a = _analysis_path(new_id)
        if old_a.is_file():
            _copy_into_place(old_a, new_a)
    except OSError as exc:
        warnings.append(f"analysis 复制失败：{exc}")
    res["warnings"] = warnings
    return res
