"""环境快照与回滚（K-07）：ComfyUI 核心 / 自定义节点 / Python 包三维元数据。

只记录版本元数据，不复制模型与权重。读取与写入都尽量走受控门面；对非 git
目录、无 remote、浅克隆与权限错误逐项容错，不把裸异常抛给调用方。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import stat
import tempfile
import time
import urllib.parse
from pathlib import Path

from . import config, env_ops, gitmirror, pathsafe, plugin_logs
from .output import CliError
from .tasks import CancelledError as TaskCancelled

SNAPSHOT_SCHEMA = 1
SNAPSHOT_KIND = "bridge-env-snapshot"
_SID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{5,79}$")
_NODE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$")
_COMMIT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _clean_note(note) -> str:
    if not isinstance(note, str):
        return ""
    text = "".join(ch for ch in note if ord(ch) >= 32 and ord(ch) != 127)
    return text.strip()[:200]


def _validate_sid(snapshot_id) -> str:
    sid = str(snapshot_id or "").strip()
    if not _SID_RE.match(sid):
        raise CliError(
            "bad_param",
            "快照 ID 不合法：只允许字母、数字、下划线和连字符（6..80 位）。",
            hint="从快照列表中复制完整 ID 后重试。",
        )
    return sid


def _snapshots_dir() -> Path:
    return config.state_dir("env_snapshots")


def _snapshot_path(snapshot_id: str) -> Path:
    return _snapshots_dir() / f"{_validate_sid(snapshot_id)}.json"


def _write_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _require_fs_write(facade) -> None:
    if facade is None:
        return
    checker = getattr(facade, "has", None)
    if not callable(checker):
        return
    try:
        allowed = checker("fs", "write")
    except Exception:  # noqa: BLE001
        return
    if not allowed:
        deny = getattr(facade, "deny", None)
        if callable(deny):
            deny("fs.write", "插件未声明 fs:write 权限")
        raise CliError("permission_denied", "插件未声明 fs:write 权限")


def _safe_node_name(name) -> bool:
    if not isinstance(name, str):
        return False
    if not _NODE_RE.match(name) or name.endswith("."):
        return False
    if name.split(".", 1)[0].upper() in _RESERVED_NAMES:
        return False
    return True


def _is_real_dir(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if pathsafe.is_reparse_info(info) or not stat.S_ISDIR(info.st_mode):
        return False
    return True


def _safe_child(root: Path, name: str) -> Path | None:
    if not _safe_node_name(name):
        return None
    try:
        root_exists = root.exists()
    except OSError:
        return None
    if root_exists:
        resolved = pathsafe.resolve_within(root, name)
        if resolved is None:
            return None
        candidate = root / name
        try:
            if candidate.is_symlink():
                return None
            info = candidate.lstat()
            if pathsafe.is_reparse_info(info):
                return None
        except FileNotFoundError:
            pass
        except OSError:
            return None
        return candidate
    return root / name


def _safe_remote(raw) -> str:
    text = str(raw or "").strip()
    if not text or len(text) > 500 or any(ch.isspace() or ord(ch) < 32 for ch in text):
        return ""
    if re.match(r"^git@[A-Za-z0-9_.-]+:[A-Za-z0-9_./-]+$", text):
        return text
    if "://" not in text:
        return ""
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    if parsed.username is not None or parsed.password is not None:
        return ""
    host = parsed.hostname.lower()
    netloc = host + (f":{parsed.port}" if parsed.port else "")
    path = parsed.path or ""
    return f"{parsed.scheme}://{netloc}{path}"[:500]


def _git_cmd(facade, args: list[str], cwd, *, handle=None, timeout: float = 30.0) -> dict:
    """执行只读/本地 git 命令；权限错误编码在结果里，取消异常继续上抛。"""
    cwd_text = str(cwd)
    if facade is not None and hasattr(facade, "git"):
        try:
            res = facade.git(list(args), cwd=cwd_text, timeout=timeout, handle=handle)
        except CliError as exc:
            if exc.code == "permission_denied":
                return {"rc": -2, "stdout": "", "stderr": exc.message, "permission": True}
            return {"rc": -1, "stdout": "", "stderr": exc.message}
        except TaskCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            return {"rc": -1, "stdout": "", "stderr": f"{type(exc).__name__}"}
        return res if isinstance(res, dict) else {"rc": -1, "stdout": "", "stderr": "git 返回格式不正确"}
    try:
        return gitmirror.git_run(cwd_text, list(args), timeout=timeout, handle=handle)
    except TaskCancelled:
        raise
    except CliError as exc:
        if exc.code == "permission_denied":
            return {"rc": -2, "stdout": "", "stderr": exc.message, "permission": True}
        return {"rc": -1, "stdout": "", "stderr": exc.message}
    except Exception as exc:  # noqa: BLE001
        return {"rc": -1, "stdout": "", "stderr": f"{type(exc).__name__}"}


def _same_commit(left, right) -> bool:
    a = str(left or "").strip().lower()
    b = str(right or "").strip().lower()
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) >= 7 and b.startswith(a):
        return True
    if len(b) >= 7 and a.startswith(b):
        return True
    return False


def _same_path(left, right) -> bool:
    try:
        left_path = Path(str(left)).resolve(strict=False)
        right_path = Path(str(right)).resolve(strict=False)
    except (OSError, ValueError):
        return False
    return os.path.normcase(str(left_path)) == os.path.normcase(str(right_path))


def _valid_commit_text(value) -> str:
    text = str(value or "").strip()
    if not text or ".." in text or text.endswith(".") or not _COMMIT_RE.match(text):
        return ""
    return text


def _git_info(facade, directory, *, handle=None) -> dict:
    out = {
        "is_git": False, "commit": "", "remote": "", "branch": "",
        "dirty": False, "shallow": False, "error": "",
    }
    try:
        path = Path(directory)
    except (TypeError, ValueError):
        out["error"] = "目录路径不合法"
        return out
    try:
        if not path.is_dir():
            return out
    except OSError:
        out["error"] = "目录不存在或无法读取"
        return out
    try:
        has_marker = (path / ".git").exists()
    except OSError:
        out["error"] = "权限不足，无法读取目录"
        return out
    commit_hint = ""
    if not has_marker:
        # 兼容非工作区根的目录（例如位于父仓库里的 custom_nodes 子目录）：
        # 只有 --show-toplevel 指向本目录才视为独立 git 仓库。
        top_res = _git_cmd(facade, ["rev-parse", "--show-toplevel"], path, handle=handle, timeout=15.0)
        if top_res.get("permission"):
            out["error"] = "权限不足，无法读取 git 信息"
            return out
        decided = False
        if top_res.get("rc") == 0:
            lines = [line.strip() for line in str(top_res.get("stdout") or "").splitlines() if line.strip()]
            top = lines[0] if lines else ""
            if top:
                looks_path = top.startswith(("/", "\\")) or ":" in top or (len(top) > 1 and top[1] == ":")
                if looks_path:
                    if not _same_path(top, path):
                        return out
                    decided = True
                else:
                    # 模拟门面可能返回非路径占位：继续用 HEAD 判断
                    pass
        if not decided:
            head_res = _git_cmd(facade, ["rev-parse", "HEAD"], path, handle=handle, timeout=15.0)
            if head_res.get("permission"):
                out["error"] = "权限不足，无法读取 git 信息"
                return out
            if head_res.get("rc") == 0:
                lines = [line.strip() for line in str(head_res.get("stdout") or "").splitlines() if line.strip()]
                if lines:
                    commit_hint = lines[0]
                else:
                    return out
            else:
                return out
    out["is_git"] = True
    for key, args in (
        ("commit", ["rev-parse", "HEAD"]),
        ("branch", ["rev-parse", "--abbrev-ref", "HEAD"]),
        ("remote", ["remote", "get-url", "origin"]),
    ):
        if key == "commit" and commit_hint:
            out["commit"] = _valid_commit_text(commit_hint)
            continue
        res = _git_cmd(facade, args, path, handle=handle, timeout=20.0)
        if res.get("permission"):
            out["error"] = "权限不足，无法读取 git 信息"
            continue
        if res.get("rc") == 0:
            value = str(res.get("stdout") or "").strip().splitlines()
            value = value[0].strip() if value else ""
            if key == "remote":
                out[key] = _safe_remote(value)
            elif key == "branch":
                out[key] = value if value and value.upper() != "HEAD" else ""
            else:
                out[key] = _valid_commit_text(value)
        elif key == "commit" and not out["error"]:
            out["error"] = "仓库没有可读取的提交记录"
    dirty_res = _git_cmd(facade, ["status", "--porcelain"], path, handle=handle, timeout=20.0)
    if dirty_res.get("permission"):
        out["error"] = out["error"] or "权限不足，无法读取工作区状态"
    elif dirty_res.get("rc") == 0:
        out["dirty"] = bool(str(dirty_res.get("stdout") or "").strip())
    shallow_res = _git_cmd(facade, ["rev-parse", "--is-shallow-repository"], path, handle=handle, timeout=15.0)
    if shallow_res.get("rc") == 0:
        out["shallow"] = str(shallow_res.get("stdout") or "").strip().lower() == "true"
    return out


def _scan_custom_nodes(facade, comfy_path: Path | None, *, handle=None) -> tuple[list[dict], str]:
    nodes: list[dict] = []
    if comfy_path is None:
        return nodes, "未配置 ComfyUI 目录，未采集节点清单"
    root = comfy_path / "custom_nodes"
    try:
        if not root.exists():
            return nodes, "未找到 custom_nodes，未采集节点清单"
        if root.is_symlink():
            return nodes, "custom_nodes 是符号链接，已跳过扫描"
        info = root.lstat()
        if pathsafe.is_reparse_info(info) or not stat.S_ISDIR(info.st_mode):
            return nodes, "custom_nodes 不是普通目录，已跳过扫描"
        with os.scandir(root) as iterator:
            entries = sorted(list(iterator), key=lambda item: item.name)
    except OSError as exc:
        return nodes, f"无法读取 custom_nodes 目录：{type(exc).__name__}"
    for entry in entries:
        name = entry.name
        if name.startswith(".") or not _safe_node_name(name):
            continue
        path = Path(entry.path)
        if not _is_real_dir(path):
            continue
        info = _git_info(facade, path, handle=handle)
        row = {
            "name": name,
            "commit": info.get("commit", ""),
            "remote": info.get("remote", ""),
            "branch": info.get("branch", ""),
            "dirty": bool(info.get("dirty")),
            "is_git": bool(info.get("is_git")),
            "shallow": bool(info.get("shallow")),
        }
        if info.get("error"):
            row["error"] = str(info["error"])[:300]
        nodes.append(row)
    return nodes, ""


def _collect_environment(facade, handle=None, *, include_packages: bool = True) -> dict:
    cfg = config.load()
    comfy_raw = str(cfg.get("comfy_dir") or "").strip()
    comfy_path = None
    if comfy_raw:
        try:
            comfy_path = Path(os.path.expanduser(comfy_raw))
        except (OSError, ValueError):
            comfy_path = None
    comfy = {
        "is_git": False, "commit": "", "remote": "", "branch": "",
        "dirty": False, "shallow": False, "error": "",
    }
    if comfy_path is not None:
        comfy = _git_info(facade, comfy_path, handle=handle)
    elif not comfy_raw:
        comfy["error"] = "未配置 comfy_dir"
    if handle is not None:
        handle.check_cancel()
        handle.update(detail="扫描自定义节点…", progress=30)
    nodes, nodes_error = _scan_custom_nodes(facade, comfy_path, handle=handle)
    packages = {
        "python_path": "", "python_version": "", "items": [],
        "count": 0, "error": "",
    }
    if include_packages:
        if handle is not None:
            handle.update(detail="读取 Python 依赖列表…", progress=60)
        if facade is not None:
            py = env_ops.detect_python(facade, cfg)
            packages["python_path"] = str(py.get("path") or "")
            if py.get("ok"):
                packages["python_version"] = str(py.get("version") or "")
                pv = env_ops.package_versions(facade, py["path"], handle=handle)
                if pv.get("ok"):
                    packages["items"] = pv.get("items") or []
                    packages["count"] = int(pv.get("count") or len(packages["items"]))
                else:
                    packages["error"] = str(pv.get("error") or "读取已安装包失败")
            else:
                packages["error"] = str(py.get("error") or "未找到可用的 Python 解释器")
        else:
            raw_python = str(cfg.get("comfy_python") or "").strip()
            packages["python_path"] = raw_python
            packages["error"] = "未提供执行门面，无法读取已安装包"
    result = {
        "instance_id": str(cfg.get("active_instance") or "default"),
        "comfy": comfy,
        "custom_nodes": nodes,
        "node_count": len(nodes),
        "packages": packages,
        "package_count": int(packages.get("count") or 0),
    }
    if nodes_error:
        result["custom_nodes_error"] = nodes_error
    return result


def create_snapshot(*, facade=None, note="", auto=False, handle=None) -> dict:
    """采集当前环境元数据并写入 `.state/env_snapshots/<id>.json`（原子写）。"""
    if handle is not None:
        handle.check_cancel()
        handle.update(detail="采集 ComfyUI 核心版本…", progress=10)
    _require_fs_write(facade)
    env = _collect_environment(facade, handle, include_packages=True)
    snapshot_id = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + secrets.token_hex(4)
    now = time.time()
    snapshot = {
        "schema": SNAPSHOT_SCHEMA,
        "kind": SNAPSHOT_KIND,
        "id": snapshot_id,
        "note": _clean_note(note),
        "auto": bool(auto),
        "created_at": now,
        "created_at_text": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "instance_id": env["instance_id"],
        "comfy": env["comfy"],
        "comfy_commit": env["comfy"].get("commit", ""),
        "comfy_dirty": bool(env["comfy"].get("dirty")),
        "custom_nodes": env["custom_nodes"],
        "node_count": env["node_count"],
        "packages": env["packages"],
        "package_count": env["package_count"],
    }
    if env.get("custom_nodes_error"):
        snapshot["custom_nodes_error"] = env["custom_nodes_error"]
    if handle is not None:
        handle.check_cancel()
        handle.update(detail="写入快照元数据…", progress=88)
    try:
        _write_json_atomic(_snapshot_path(snapshot_id), snapshot)
    except OSError as exc:
        raise CliError(
            "write_failed",
            f"写入环境快照失败：{type(exc).__name__}（数据目录不可写或空间不足）。",
            hint="检查 .state 目录的写入权限与磁盘剩余空间后重试。",
        ) from None
    if handle is not None:
        handle.update(detail="快照已保存", progress=100)
    return snapshot


def list_snapshots() -> list[dict]:
    """列出快照摘要（按创建时间倒序；损坏文件跳过）。"""
    try:
        folder = _snapshots_dir()
        files = sorted(folder.glob("*.json"))
    except OSError:
        return []
    rows: list[dict] = []
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:  # noqa: BLE001 - 损坏快照不拖垮列表
            continue
        if not isinstance(data, dict):
            continue
        sid = data.get("id")
        if not isinstance(sid, str) or not _SID_RE.match(sid):
            sid = path.stem
        try:
            created = float(data.get("created_at") or 0)
        except (TypeError, ValueError):
            created = 0.0
        try:
            node_count = int(data.get("node_count") or 0)
        except (TypeError, ValueError):
            node_count = 0
        try:
            package_count = int(data.get("package_count") or 0)
        except (TypeError, ValueError):
            package_count = 0
        rows.append({
            "id": sid,
            "note": str(data.get("note") or "")[:200],
            "auto": bool(data.get("auto")),
            "created_at": created,
            "instance_id": str(data.get("instance_id") or "default"),
            "comfy_commit": str(data.get("comfy_commit") or ""),
            "node_count": node_count,
            "package_count": package_count,
        })
    rows.sort(key=lambda row: (row.get("created_at") or 0, row.get("id") or ""), reverse=True)
    return rows


def get_snapshot(snapshot_id) -> dict:
    sid = _validate_sid(snapshot_id)
    path = _snapshots_dir() / f"{sid}.json"
    try:
        if not path.is_file():
            raise CliError(
                "not_found",
                f"快照不存在：{sid}",
                hint="先用快照列表确认可用快照 ID。",
            )
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except CliError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CliError(
            "bad_snapshot",
            f"快照文件损坏，无法读取：{sid}（{type(exc).__name__}）",
            hint="删除损坏快照后重新创建。",
        ) from None
    if not isinstance(data, dict):
        raise CliError("bad_snapshot", f"快照文件格式不正确：{sid}")
    data.setdefault("id", sid)
    return data


def _package_map(packages: dict) -> tuple[dict[str, dict], dict[str, dict]]:
    versions: dict[str, dict] = {}
    items = packages.get("items") if isinstance(packages, dict) else None
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            version = item.get("version")
            if isinstance(name, str) and name.strip() and isinstance(version, str):
                norm = env_ops.normalize_name(name)
                versions[norm] = {"name": name.strip(), "version": version.strip()}
    return versions, {}


def compare_snapshot(snapshot_id, *, facade=None) -> dict:
    """对比快照与当前环境：核心提交、节点增删改、包版本变化。"""
    snap = get_snapshot(snapshot_id)
    current = _collect_environment(facade, None, include_packages=True)

    snap_comfy = snap.get("comfy") if isinstance(snap.get("comfy"), dict) else {}
    before_commit = str(snap_comfy.get("commit") or snap.get("comfy_commit") or "")
    after_commit = str((current.get("comfy") or {}).get("commit") or "")
    comfy_changed = before_commit != after_commit

    before_nodes: dict[str, dict] = {}
    for item in snap.get("custom_nodes") or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            before_nodes[item["name"]] = item
    after_nodes: dict[str, dict] = {}
    for item in current.get("custom_nodes") or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            after_nodes[item["name"]] = item
    nodes_error = str(snap.get("custom_nodes_error") or current.get("custom_nodes_error") or "")
    if nodes_error:
        before_nodes.clear()
        after_nodes.clear()
    nodes_added = sorted(set(after_nodes) - set(before_nodes))
    nodes_removed = sorted(set(before_nodes) - set(after_nodes))
    nodes_changed = []
    for name in sorted(set(before_nodes) & set(after_nodes)):
        before_commit_node = str(before_nodes[name].get("commit") or "")
        after_commit_node = str(after_nodes[name].get("commit") or "")
        if before_commit_node != after_commit_node:
            nodes_changed.append({
                "name": name, "from": before_commit_node, "to": after_commit_node,
            })

    before_pkgs, _ = _package_map(snap.get("packages") if isinstance(snap.get("packages"), dict) else {})
    after_pkgs, _ = _package_map(current.get("packages") if isinstance(current.get("packages"), dict) else {})
    packages_error = str((snap.get("packages") or {}).get("error") or (current.get("packages") or {}).get("error") or "")
    if packages_error:
        before_pkgs.clear()
        after_pkgs.clear()
    pkgs_added = sorted(
        (after_pkgs[key]["name"] for key in set(after_pkgs) - set(before_pkgs)),
        key=str.casefold,
    )
    pkgs_removed = sorted(
        (before_pkgs[key]["name"] for key in set(before_pkgs) - set(after_pkgs)),
        key=str.casefold,
    )
    pkgs_changed = []
    for key in sorted(set(before_pkgs) & set(after_pkgs)):
        before_version = before_pkgs[key]["version"]
        after_version = after_pkgs[key]["version"]
        if before_version != after_version:
            pkgs_changed.append({
                "name": after_pkgs[key]["name"], "from": before_version, "to": after_version,
            })
    return {
        "snapshot_id": str(snap.get("id") or snapshot_id),
        "comfy": {
            "before": before_commit, "after": after_commit, "changed": comfy_changed,
        },
        "nodes": {
            "added": nodes_added, "removed": nodes_removed, "changed": nodes_changed, "error": nodes_error,
        },
        "packages": {
            "added": pkgs_added, "removed": pkgs_removed, "changed": pkgs_changed,
            "error": packages_error,
        },
        "has_changes": bool(comfy_changed or nodes_added or nodes_removed
                            or nodes_changed or pkgs_added or pkgs_removed or pkgs_changed),
    }


def _checkout_commit(facade, repo: Path, commit: str, handle=None) -> tuple[bool, str]:
    res = _git_cmd(facade, ["checkout", commit], repo, handle=handle, timeout=120.0)
    if res.get("rc") == 0:
        return True, ""
    err = gitmirror._scrub(str(res.get("stderr") or res.get("stdout") or "")[-300:])
    return False, err.strip() or "git checkout 失败"


def _write_restore_log(snapshot_id: str, payload: dict) -> str:
    try:
        folder = _snapshots_dir() / "restore_log"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + secrets.token_hex(3)
        path = folder / f"{snapshot_id}-{stamp}.json"
        _write_json_atomic(path, payload)
        return str(path)
    except OSError:
        return ""


def _node_inventory(snapshot: dict) -> dict:
    rows = snapshot.get("custom_nodes")
    if (snapshot.get("custom_nodes_error") or not isinstance(rows, list)
            or snapshot.get("node_count") != len(rows)):
        raise CliError("bad_snapshot", "节点清单不完整，已中止节点恢复。请重新采集快照。")
    nodes = {}
    for item in rows:
        if not isinstance(item, dict) or not _safe_node_name(item.get("name")) or item["name"] in nodes:
            raise CliError("bad_snapshot", "节点清单含无效或重复目录，已中止节点恢复。")
        nodes[item["name"]] = item
    return nodes


def restore_snapshot(snapshot_id, *, confirm=False, facade=None, handle=None, scope="all") -> dict:
    """按快照恢复核心/节点/包版本：需 confirm、ComfyUI 离线、并先自动备份。"""
    if confirm is not True:
        raise CliError(
            "bad_param",
            "恢复环境快照需要 confirm: true",
            hint="确认已停止 ComfyUI 并了解会改写核心/节点/依赖版本后，再带 confirm: true 调用。",
        )
    if scope not in ("all", "comfy", "nodes", "packages"):
        raise CliError("bad_param", "无效的快照恢复范围")
    sid = _validate_sid(snapshot_id)
    snap = get_snapshot(sid)
    cfg = config.load()
    active_instance = str(cfg.get("active_instance") or "default")
    snap_instance = str(snap.get("instance_id") or "default")
    if snap_instance != active_instance:
        raise CliError(
            "instance_mismatch",
            f"快照属于实例 {snap_instance}，与当前实例 {active_instance} 不一致，拒绝恢复。",
            hint="先切换到对应实例（顶栏实例下拉或设置页），再恢复该快照。",
        )
    probe = env_ops.probe_comfy(cfg, timeout=1.5)
    if probe.get("online"):
        raise CliError(
            "comfy_running",
            "请先停止 ComfyUI 再恢复环境",
            hint="关闭正在运行的 ComfyUI 进程后重试；恢复前会自动创建当前环境的安全快照。",
        )
    _require_fs_write(facade)
    restore_nodes = scope in ("all", "nodes")
    snap_by_name = _node_inventory(snap) if restore_nodes else {}
    started = time.time()
    if handle is not None:
        handle.check_cancel()
        handle.update(detail="创建恢复前安全快照…", progress=5)
    try:
        safety = create_snapshot(
            facade=facade, note=f"恢复快照 {sid} 前自动备份", auto=True, handle=handle,
        )
        if safety.get("instance_id") != active_instance:
            raise CliError("instance_changed", "备份期间活动实例已变化")
        if restore_nodes:
            _node_inventory(safety)
    except TaskCancelled:
        raise
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, CliError):
            message, hint = exc.message, exc.hint
        else:
            message, hint = f"{type(exc).__name__}: {exc}", ""
        raise CliError(
            "safety_snapshot_failed",
            f"创建恢复前安全快照失败，已中止恢复：{message}",
            hint=hint or "检查数据目录写入权限与磁盘空间后重试。",
        ) from None

    warnings: list[str] = []
    comfy_raw = str(cfg.get("comfy_dir") or "").strip()
    comfy_dir: Path | None = None
    if comfy_raw:
        try:
            comfy_dir = Path(os.path.expanduser(comfy_raw))
        except (OSError, ValueError):
            comfy_dir = None
    comfy_result = {
        "from": "", "to": "", "changed": False, "ok": True,
        "skipped": False, "message": "",
    }
    snap_comfy = snap.get("comfy") if isinstance(snap.get("comfy"), dict) else {}
    target_commit = str(snap_comfy.get("commit") or snap.get("comfy_commit") or "").strip()
    comfy_result["to"] = target_commit
    if scope not in ("all", "comfy"):
        comfy_result.update(skipped=True, message="本次不恢复核心")
    elif comfy_dir is None or not comfy_dir.is_dir():
        comfy_result["skipped"] = True
        comfy_result["message"] = "未配置或找不到 ComfyUI 目录，跳过核心版本回退"
        warnings.append(comfy_result["message"])
    else:
        current_info = _git_info(facade, comfy_dir, handle=handle)
        comfy_result["from"] = current_info.get("commit", "")
        if not target_commit:
            comfy_result["skipped"] = True
            comfy_result["message"] = "快照未记录 ComfyUI 提交，跳过核心版本回退"
        elif not current_info.get("is_git"):
            comfy_result["skipped"] = True
            comfy_result["message"] = "ComfyUI 目录不是 git 仓库，跳过核心版本回退"
            warnings.append(comfy_result["message"])
        elif _same_commit(current_info.get("commit", ""), target_commit):
            comfy_result["skipped"] = True
            comfy_result["message"] = "ComfyUI 核心已在快照提交"
        elif current_info.get("dirty"):
            comfy_result["ok"] = False
            comfy_result["skipped"] = True
            comfy_result["message"] = "ComfyUI 工作区有本地改动，未强制切换提交"
            warnings.append(comfy_result["message"])
        else:
            if handle is not None:
                handle.check_cancel()
                handle.update(detail="回退 ComfyUI 核心版本…", progress=22)
            ok, err = _checkout_commit(facade, comfy_dir, target_commit, handle=handle)
            if ok:
                comfy_result["changed"] = True
                comfy_result["message"] = f"ComfyUI 核心已切换到 {target_commit[:12]}"
            else:
                comfy_result["ok"] = False
                comfy_result["message"] = f"ComfyUI 核心切换失败：{err}"
                warnings.append(comfy_result["message"])

    nodes_result = {
        "checked_out": [], "missing": [], "moved": [], "skipped": [],
        "failed": [], "restore_dir": "",
    }
    if restore_nodes and (comfy_dir is None or not comfy_dir.is_dir()):
        nodes_result["failed"].append({"name": "custom_nodes", "message": "找不到 ComfyUI 目录"})
        warnings.append("未配置或找不到 ComfyUI 目录，跳过自定义节点恢复")
    elif restore_nodes:
        custom_root = comfy_dir / "custom_nodes"
        if handle is not None:
            handle.check_cancel()
            handle.update(detail="恢复自定义节点版本…", progress=35)
        root_problem = ""
        try:
            if custom_root.exists():
                if custom_root.is_symlink():
                    root_problem = "custom_nodes 是符号链接，跳过节点恢复"
                else:
                    info = custom_root.lstat()
                    if pathsafe.is_reparse_info(info) or not stat.S_ISDIR(info.st_mode):
                        root_problem = "custom_nodes 不是普通目录，跳过节点恢复"
        except OSError:
            root_problem = "无法读取 custom_nodes，跳过节点恢复"
        if root_problem:
            warnings.append(root_problem)
            nodes_result["failed"].append({"name": "custom_nodes", "message": root_problem})
        else:
            current_names: list[str] = []
            if custom_root.is_dir():
                try:
                    with os.scandir(custom_root) as iterator:
                        current_names = sorted(
                            entry.name for entry in iterator
                            if _safe_node_name(entry.name) and _is_real_dir(Path(entry.path))
                        )
                except OSError:
                    nodes_result["failed"].append({"name": "custom_nodes", "message": "无法列出目录"})
                    warnings.append("无法列出 custom_nodes 目录")
            for name in sorted(snap_by_name):
                if handle is not None:
                    handle.check_cancel()
                item = snap_by_name[name]
                target = _safe_child(custom_root, name)
                if target is None:
                    nodes_result["skipped"].append({"name": name, "reason": "目录名不合法或为链接"})
                    continue
                if not target.exists():
                    nodes_result["missing"].append({
                        "name": name,
                        "commit": str(item.get("commit") or ""),
                        "reason": "当前 custom_nodes 中不存在该节点目录",
                    })
                    continue
                if not _is_real_dir(target):
                    nodes_result["skipped"].append({"name": name, "reason": "不是普通目录"})
                    continue
                target_commit_node = str(item.get("commit") or "").strip()
                if not target_commit_node:
                    nodes_result["skipped"].append({"name": name, "reason": "快照未记录提交"})
                    continue
                current_node = _git_info(facade, target, handle=handle)
                if not current_node.get("is_git"):
                    nodes_result["skipped"].append({"name": name, "reason": "不是 git 仓库"})
                    warnings.append(f"节点 {name} 不是 git 仓库，跳过版本回退")
                    continue
                if _same_commit(current_node.get("commit", ""), target_commit_node):
                    nodes_result["skipped"].append({"name": name, "reason": "已在快照提交"})
                    continue
                if current_node.get("dirty"):
                    nodes_result["skipped"].append({"name": name, "reason": "工作区有本地改动"})
                    warnings.append(f"节点 {name} 有本地改动，未强制切换提交")
                    continue
                ok, err = _checkout_commit(facade, target, target_commit_node, handle=handle)
                if ok:
                    nodes_result["checked_out"].append({
                        "name": name,
                        "from": current_node.get("commit", ""),
                        "to": target_commit_node,
                    })
                else:
                    nodes_result["failed"].append({"name": name, "message": err})
                    warnings.append(f"节点 {name} 切换失败：{err}")
            # 分项重试只修版本，不再次移走用户在两次操作之间添加的目录。
            expected = {os.path.normcase(name) for name in snap_by_name}
            extras = [name for name in current_names if scope == "all" and os.path.normcase(name) not in expected]
            if extras:
                stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + secrets.token_hex(3)
                try:
                    restore_dir = config.state_dir("restore-" + stamp)
                except OSError:
                    restore_dir = None
                if restore_dir is None:
                    nodes_result["failed"].append({
                        "name": "*", "message": "无法创建恢复目录，多余节点未移动",
                    })
                    warnings.append("无法创建恢复目录，多余节点目录保持原位")
                else:
                    nodes_result["restore_dir"] = str(restore_dir)
                    for name in extras:
                        if handle is not None:
                            handle.check_cancel()
                        source = _safe_child(custom_root, name)
                        if source is None or not _is_real_dir(source):
                            nodes_result["skipped"].append({
                                "name": name, "reason": "链接或特殊目录，未移动",
                            })
                            continue
                        destination = restore_dir / name
                        if destination.exists():
                            destination = restore_dir / f"{name}-{secrets.token_hex(2)}"
                        try:
                            shutil.move(str(source), str(destination))
                            nodes_result["moved"].append({
                                "name": name, "to": str(destination),
                            })
                        except OSError as exc:
                            nodes_result["failed"].append({
                                "name": name,
                                "message": f"移动到恢复目录失败：{type(exc).__name__}",
                            })
                            warnings.append(f"节点 {name} 移动到恢复目录失败：{type(exc).__name__}")
    if nodes_result["missing"]:
        warnings.append(f"有 {len(nodes_result['missing'])} 个快照中的节点当前不存在，无法自动恢复")

    packages_result = {
        "installed": [], "skipped": [], "downgraded": [], "failed": [],
        "ok": True, "message": "",
    }
    snap_packages = snap.get("packages") if isinstance(snap.get("packages"), dict) else {}
    snap_items = snap_packages.get("items") if isinstance(snap_packages.get("items"), list) else []
    restore_packages = scope in ("all", "packages")
    if not restore_packages:
        snap_items = []
    elif handle is not None:
        handle.check_cancel()
        handle.update(detail="恢复 Python 依赖版本…", progress=58)
    specs: list[str] = []
    invalid = 0
    for item in snap_items:
        if not isinstance(item, dict):
            continue
        name, version = item.get("name"), item.get("version")
        if not isinstance(name, str) or not isinstance(version, str):
            continue
        try:
            parsed = env_ops.parse_package_spec(f"{name.strip()}=={version.strip()}")
        except CliError:
            invalid += 1
            continue
        specs.append(f"{parsed['name']}=={version.strip()}")
    if invalid:
        warnings.append(f"快照中有 {invalid} 个包条目格式不合法，已跳过")
    if not restore_packages:
        packages_result["message"] = "本次不恢复依赖"
    elif snap_packages.get("error") or (safety["packages"].get("error") and specs):
        packages_result["ok"] = False
        packages_result["message"] = "快照或安全备份的包清单读取失败，未执行安装"
        packages_result["failed"].append({"reason": packages_result["message"]})
        warnings.append(packages_result["message"])
    elif not specs:
        packages_result["skipped"].append({"reason": "快照没有可恢复的包版本"})
        packages_result["message"] = "快照没有包版本记录"
    elif facade is None:
        packages_result["ok"] = False
        packages_result["failed"].append({"reason": "缺少执行门面"})
        packages_result["message"] = "缺少执行门面，无法恢复包版本"
        warnings.append(packages_result["message"])
    else:
        py = env_ops.detect_python(facade, cfg)
        if not py.get("ok"):
            packages_result["ok"] = False
            packages_result["failed"].append({
                "reason": str(py.get("error") or "未找到可用的 Python 解释器"),
            })
            packages_result["message"] = "未找到可用的 Python，跳过包版本恢复"
            warnings.append(packages_result["message"])
        else:
            current_pkgs = env_ops.package_versions(facade, py["path"], handle=handle)
            if not current_pkgs.get("ok"):
                packages_result["ok"] = False
                packages_result["failed"].append({"reason": str(current_pkgs.get("error") or "读取当前包列表失败")})
                packages_result["message"] = "读取当前已安装包失败，跳过包版本恢复"
                warnings.append(packages_result["message"])
            else:
                current_versions = current_pkgs.get("versions") or {}
                need: list[dict] = []
                for spec in specs:
                    parsed = env_ops.parse_package_spec(spec)
                    current_version = current_versions.get(parsed["normalized"], "")
                    target_version = parsed["constraints"][0]["version"]
                    if not current_version:
                        need.append({
                            "name": parsed["name"], "spec": spec,
                            "from": "", "to": target_version, "action": "install",
                        })
                        continue
                    cmp = env_ops.compare_versions(current_version, target_version)
                    if env_ops.satisfies_spec(current_version, parsed):
                        packages_result["skipped"].append({
                            "name": parsed["name"], "version": current_version,
                            "reason": "已是快照版本",
                        })
                    else:
                        need.append({
                            "name": parsed["name"], "spec": spec,
                            "from": current_version, "to": target_version,
                            "action": "downgrade" if cmp > 0 else "upgrade" if cmp < 0 else "change",
                        })
                if need:
                    if handle is not None:
                        handle.update(detail=f"安装 {len(need)} 个快照版本包…", progress=68)
                    try:
                        install_res = env_ops.sync_packages(
                            facade, py["path"], [item["spec"] for item in need],
                            allow_downgrade=True, handle=handle,
                        )
                    except TaskCancelled:
                        raise
                    except CliError as exc:
                        packages_result["ok"] = False
                        packages_result["failed"].append({"reason": exc.message[:300]})
                        packages_result["message"] = f"包版本恢复失败：{exc.message[:300]}"
                        warnings.append(packages_result["message"])
                    else:
                        changes = install_res.get("changes") or []
                        packages_result["installed"] = [
                            {
                                "name": change.get("name", ""),
                                "action": change.get("action", ""),
                                "from": change.get("from", ""),
                                "to": change.get("to", ""),
                            }
                            for change in changes
                            if isinstance(change, dict)
                            and change.get("action") in ("install", "upgrade", "downgrade", "reinstall")
                        ]
                        packages_result["downgraded"] = install_res.get("downgraded") or []
                        packages_result["message"] = f"已同步 {len(need)} 个包版本"
                else:
                    packages_result["message"] = "所有包已是快照版本"
    if handle is not None:
        handle.update(detail="整理恢复结果…", progress=90)

    ok = bool(
        comfy_result.get("ok") is not False
        and not nodes_result["failed"]
        and not packages_result["failed"]
        and packages_result.get("ok") is not False
    )
    missing_nodes = list(nodes_result["missing"])
    retry = []
    if not comfy_result["ok"] or (scope in ("all", "comfy") and target_commit and not comfy_result["from"]):
        retry.append("comfy")
    if (nodes_result["failed"] or missing_nodes or any(
            row["reason"] not in ("已在快照提交", "快照未记录提交") for row in nodes_result["skipped"])):
        retry.append("nodes")
    if not packages_result["ok"]:
        retry.append("packages")
    partial = bool(retry or warnings or not ok)
    result = {
        "scope": scope, "partial": partial, "retry_scopes": retry,
        "ok": ok,
        "snapshot_id": sid,
        "started_at": started,
        "finished_at": time.time(),
        "safety_snapshot": {
            "id": safety.get("id"),
            "created_at": safety.get("created_at"),
            "node_count": safety.get("node_count"),
            "package_count": safety.get("package_count"),
        },
        "comfy": comfy_result,
        "nodes": nodes_result,
        "packages": packages_result,
        "downgraded": packages_result["downgraded"],
        "missing_nodes": missing_nodes,
        "restore_dir": nodes_result["restore_dir"],
        "warnings": warnings,
        "log_path": "",
    }
    log_payload = {
        "scope": scope, "partial": partial, "retry_scopes": retry,
        "snapshot_id": sid,
        "restored_at": result["finished_at"],
        "ok": ok,
        "safety_snapshot": result["safety_snapshot"],
        "comfy": comfy_result,
        "nodes": nodes_result,
        "packages": packages_result,
        "missing_nodes": missing_nodes,
        "warnings": warnings,
    }
    result["log_path"] = _write_restore_log(sid, log_payload)
    if handle is not None:
        handle.update(detail="部分恢复，需检查结果" if partial else "恢复完成", progress=100)
    return result


def snapshot_for_auto(facade, note, handle=None) -> dict | None:
    """写操作前自动快照；失败只记 warning 并返回 None，不阻塞主流程。"""
    try:
        return create_snapshot(facade=facade, note=note, auto=True, handle=handle)
    except TaskCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - 自动快照失败不阻塞主流程
        try:
            plugin_logs.log(
                "env_manager", "warning",
                f"自动快照失败：{type(exc).__name__}: {exc}",
                category="snapshot",
            )
        except Exception:  # noqa: BLE001
            pass
        return None


def delete_snapshot(snapshot_id, *, confirm=False) -> dict:
    """把快照移入 `.state/env_snapshots/trash/`（可恢复，不彻底删除）。"""
    if confirm is not True:
        raise CliError(
            "bad_param",
            "删除快照需要 confirm: true",
            hint="删除只移入回收目录，可恢复；请带 confirm: true 确认。",
        )
    sid = _validate_sid(snapshot_id)
    source = _snapshots_dir() / f"{sid}.json"
    if not source.is_file():
        raise CliError(
            "not_found",
            f"快照不存在：{sid}",
            hint="先用快照列表确认可用快照 ID。",
        )
    trash = _snapshots_dir() / "trash"
    try:
        trash.mkdir(parents=True, exist_ok=True)
        destination = trash / f"{sid}.json"
        if destination.exists():
            destination = trash / f"{sid}-{int(time.time())}.json"
        shutil.move(str(source), str(destination))
    except OSError as exc:
        raise CliError(
            "delete_failed",
            f"删除快照失败：{type(exc).__name__}",
            hint="检查数据目录 .state 的写入权限后重试。",
        ) from None
    return {
        "id": sid,
        "deleted": True,
        "trashed": True,
        "trash_name": destination.name,
    }
