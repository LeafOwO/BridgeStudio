"""导入编排：源解析 → 元数据 → 缩略图 → 各目标库写入。

职责边界：本模块不解析图片（`metadata`）、不生成缩略图（`thumbs`）、也不写库
（`libraries`）；它只把三者串成一条链，并把链上每个目标的失败收敛成
`results` 里的 error 字符串——一个目标失败不影响其它目标。

向上抛的只有参数 / 配置类错误（`CliError('bad_param')`、`'vault_not_found'`、
`'bad_json'`），交给 plugin.py 转 HTTP 4xx 与 CLI rc=1。
"""

from __future__ import annotations

import ast
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

# CliError 与 resolve_within 都从 `.errors` 取：框架模式用框架实现，独立模式用
# 本地等价实现。这里**不**改 sys.path——否则 standalone 会被悄悄切回框架默认值。
from .errors import CliError, resolve_within

from . import libraries, metadata, thumbs

__all__ = ["resolve_source", "import_image", "backfill", "last_import_targets"]

UPLOAD_DIRNAME = "uploads"
UPLOAD_EXTS = ("png", "jpg", "jpeg", "webp")
PROMPT_LIB_TYPE = "prompt-json"
STYLE_LIB_TYPE = "style-md"
LEGACY_SCRIPT = "build-style-gallery.py"
LEGACY_TIMEOUT = 180


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #

def _resolve_within(root: Path, raw) -> Path | None:
    """`raw` 解析成绝对路径；落点不在 `root` 内返回 None（不抛）。

    统一走 `.errors.resolve_within`：框架模式是 `agentbridge.pathsafe`，
    独立模式是逐字同语义的本地实现。
    """
    return resolve_within(root, raw)


def _error_text(error: BaseException) -> str:
    """results.error 的唯一形状：`code: message`（无 code 时退回异常文本）。"""
    code = str(getattr(error, "code", "") or "")
    message = str(getattr(error, "message", "") or error)
    if code and message and message != code:
        return f"{code}: {message}"
    return code or message or type(error).__name__


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() not in ("", "0", "false", "no", "off", "否")


def _opt_path(opts: dict, key: str) -> Path | None:
    value = (opts or {}).get(key)
    if value is None or not str(value).strip():
        return None
    return Path(value)


def _normalize_targets(targets) -> list[str]:
    if isinstance(targets, str):
        items = targets.replace("，", ",").split(",")
    elif isinstance(targets, (list, tuple, set)):
        items = list(targets)
    else:
        items = []
    wanted: list[str] = []
    for item in items:
        name = str(item or "").strip().lower()
        if name and name not in wanted:
            wanted.append(name)
    return wanted


def _rel_for(path: Path, lib_dir: Path, style_dirs: list[Path]) -> str:
    """索引里的 image 值：相对所属库目录（找不到再退到别的样式库，最后只留文件名）。"""
    for base in (Path(lib_dir), *style_dirs):
        try:
            return Path(path).relative_to(base).as_posix()
        except ValueError:
            continue
    return Path(path).name


def _norm_rel(value: str) -> str:
    """比较用归一：反斜杠/引号/大小写都不算差异（Windows 语义）。"""
    text = str(value or "").strip().strip("`'\"“”").replace("\\", "/")
    parts = [part for part in text.split("/") if part not in ("", ".")]
    return "/".join(parts).lower()


# --------------------------------------------------------------------------- #
# 源解析
# --------------------------------------------------------------------------- #

def resolve_source(path: Path | None, upload: str | None, state: Path) -> Path:
    """决定这次导入读哪个文件：`upload` 优先，其次 `path`。

    `upload` 只接受 `<state>/uploads/` 内的落盘副本（`/scan` 的返回值），
    越界一律 bad_param；两者都没给也是 bad_param。
    """
    state_dir = libraries.state_root(state)
    uploads = Path(state_dir) / UPLOAD_DIRNAME

    name = str(upload or "").strip()
    if name:
        resolved = _resolve_within(uploads, name)
        if resolved is None:
            raise CliError(
                "bad_param",
                f"upload 越出上传目录：{name}",
                hint="只接受 /scan 返回的 upload 名（<sha1>.<ext>）。",
            )
        if not resolved.is_file():
            raise CliError(
                "bad_param",
                f"upload 不存在：{resolved}",
                hint="先用 /scan 把图片落盘，再按返回的 upload 导入。",
            )
        return resolved

    if path is not None and str(path).strip():
        src = Path(path)
        if not src.is_file():
            raise CliError(
                "bad_param",
                f"源文件不存在：{src}",
                hint="确认路径拼写，或改用 upload。",
            )
        return src

    raise CliError("bad_param", "缺少 path / upload。", hint="两个参数给任意一个。")


# --------------------------------------------------------------------------- #
# 配置解析（settings / registry 路径）
# --------------------------------------------------------------------------- #

def _settings(opts: dict, state: Path) -> dict:
    """settings 来源：opts['settings']（dict 或路径）→ INTAKE_SETTINGS → <state>/settings.json。"""
    raw = (opts or {}).get("settings")
    if isinstance(raw, dict):
        return raw
    if raw is not None and str(raw).strip():
        path = Path(raw)
    else:
        env = os.environ.get("INTAKE_SETTINGS", "").strip()
        path = Path(env) if env else Path(state) / "settings.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _registry_path(opts: dict, state: Path) -> Path:
    """注册表来源：opts['registry'] → INTAKE_REGISTRY → <state>/library-registry.json。"""
    raw = (opts or {}).get("registry")
    if raw is not None and str(raw).strip():
        return Path(raw)
    env = os.environ.get("INTAKE_REGISTRY", "").strip()
    if env:
        return Path(env)
    return Path(state) / "library-registry.json"


def _pick_library(registry: list[dict], lib_type: str) -> dict | None:
    enabled = []
    for lib in registry or []:
        if not isinstance(lib, dict):
            continue
        if str(lib.get("type") or "") != lib_type:
            continue
        if lib.get("enabled") is False:
            continue
        enabled.append(lib)
    # 注册表 v2：优先用户设的默认库；没有默认标记时退回第一个启用库
    for lib in enabled:
        if lib.get("default"):
            return lib
    return enabled[0] if enabled else None


def _library_by_id(registry: list[dict], target: str) -> dict | None:
    """按注册表库 id 找库（F3：`--to moss-719` 这类未来新库）。"""
    key = str(target or "").strip().lower()
    if not key:
        return None
    for lib in registry or []:
        if isinstance(lib, dict) and str(lib.get("id") or "").strip().lower() == key:
            return lib
    return None


def _append_import_log(state: Path | None, record: dict) -> None:
    """`<state>/imports.jsonl` 原子追加一行（O_APPEND + flush + fsync）。

    日志是审计旁路：写失败只吞掉，绝不让导入本身失败。
    """
    if state is None:
        return
    try:
        state_dir = Path(libraries.state_root(state))
        state_dir.mkdir(parents=True, exist_ok=True)
        line = json.dumps(
            {"ts": datetime.now().astimezone().isoformat(timespec="seconds"), **record},
            ensure_ascii=False,
        ) + "\n"
        with open(state_dir / "imports.jsonl", "a", encoding="utf-8", newline="") as handle:
            handle.write(line)
            handle.flush()
            with contextlib.suppress(OSError):
                os.fsync(handle.fileno())
    except (OSError, ValueError, TypeError):
        pass


def last_import_targets(state: Path | None, valid_ids: set[str] | None = None,
                        max_bytes: int = 4 * 1024 * 1024) -> tuple[list[str], str]:
    """最近一次**真的写成功**的入库目标（给节点默认勾选「上一次入的库」）。

    判定口径：
    - 从 `imports.jsonl` 末尾倒着找，第一条「至少有一个 target 的 ok=true」的记录；
      部分成功也算（失败的目标不返回）；
    - `targets` 里不在本轮 `valid_ids`（已删除 / 停用的库）的 id 会被过滤；
      若最近一条成功记录的目标全被过滤，直接返回空——不拿更早的历史冒充「上一次」；
    - `*` / `legacy` 是导入结果里的伪目标，不算库。

    返回 `(targets, ts)`；没有历史或读不到日志时返回 `([], "")`。
    """
    if state is None:
        return [], ""
    path = Path(state) / "imports.jsonl"
    try:
        size = path.stat().st_size
    except OSError:
        return [], ""
    if size <= 0:
        return [], ""
    try:
        with open(path, "rb") as handle:
            if size > max_bytes:
                handle.seek(size - max_bytes)
                handle.readline()  # 丢掉截断的半行，保证下面每行都是完整 JSON
            raw = handle.read()
    except OSError:
        return [], ""

    for line in reversed(raw.splitlines()):
        if not line.strip():
            continue
        try:
            record = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        ok_targets = {
            str(item.get("library_id") or item.get("target") or "").strip()
            for item in record.get("results") or []
            if isinstance(item, dict) and (item.get("indexed") or item.get("ok"))
        }
        ok_targets.discard("")
        ok_targets.discard("*")
        ok_targets.discard("legacy")
        if not ok_targets:
            continue
        ordered: list[str] = []
        for item in record.get("targets") or []:
            target = str(item or "").strip()
            if target in ok_targets:
                ok_targets.discard(target)
                ordered.append(target)
        ordered.extend(sorted(ok_targets))  # results 里有、targets 里没写的目标也保留
        if valid_ids is not None:
            ordered = [target for target in ordered if target in valid_ids]
        if not ordered:
            return [], ""
        return ordered, str(record.get("ts") or "")
    return [], ""


def _make_thumb_safe(src: Path, state: Path) -> dict:
    """缩略图失败不阻断导入：任何异常都折成 ok=False 的结果字典。"""
    try:
        made = thumbs.make_thumb(src, Path(state))
    except Exception as error:  # noqa: BLE001 - 契约要求这里绝不外抛
        return {
            "ok": False,
            "sha1": "",
            "path": "",
            "bytes": 0,
            "reason": "thumb_failed:%s" % type(error).__name__,
        }
    if not isinstance(made, dict):
        return {"ok": False, "sha1": "", "path": "", "bytes": 0, "reason": "thumb_failed:shape"}
    return made


def _thumb_source(src: Path, state: Path, thumb: dict) -> str:
    """style-md 的样图来源：优先 uploads 里的副本，没有就用 src 本身。"""
    digest = str((thumb or {}).get("sha1") or "")
    if not digest:
        try:
            digest = thumbs.sha1_file(src)
        except ValueError:
            digest = ""
    if digest:
        uploads = Path(state) / UPLOAD_DIRNAME
        for ext in UPLOAD_EXTS:
            candidate = uploads / f"{digest}.{ext}"
            if candidate.is_file():
                return str(candidate)
    return str(src)


# --------------------------------------------------------------------------- #
# 单目标导入
# --------------------------------------------------------------------------- #

def _ok_result(target: str, made: dict) -> dict:
    return {
        "target": target,
        "ok": True,
        "path": str(made.get("path") or ""),
        "skipped": bool(made.get("skipped")),
        "updated": bool(made.get("updated")),
        "image": str(made.get("image") or ""),
        "duplicate": bool(made.get("duplicate")),
        "duplicate_of": str(made.get("duplicate_of") or ""),
        "duplicate_library": made.get("duplicate_library") if isinstance(made.get("duplicate_library"), dict) else None,
        "message": str(made.get("message") or ""),
        "matched": made.get("matched") if isinstance(made.get("matched"), dict) else None,
    }


def _import_prompt_lib(target: str, lib: dict, src: Path, positive: str,
                       image_src: str = "", slug: str = "", opts: dict | None = None) -> dict:
    opts = opts or {}
    try:
        made = libraries.import_prompt(
            lib,
            {"name": src.name, "text": positive},
            image_src=image_src or None,
            slug=slug or src.stem,
            cross_libs=opts.get("cross_libs"),
            allow_cross=bool(opts.get("allow_cross")),
        )
    except Exception as error:  # noqa: BLE001 - 单目标失败只进 results
        return {"target": target, "ok": False, "error": _error_text(error)}
    return _ok_result(target, made)


def _import_style_lib(target: str, lib: dict, src: Path, meta: dict, opts: dict,
                      state: Path, thumb: dict) -> dict:
    model = meta.get("model") if isinstance(meta.get("model"), dict) else {}
    source = str(meta.get("source") or "")
    payload = {
        # slug 缺省用文件名去掉扩展名；library 侧还会再做一次 sanitize
        "slug": str(opts.get("slug") or "").strip() or src.stem,
        "model": str(model.get("unet") or ""),
        "source": "" if source == "none" else source,
        "positive": str(meta.get("positive") or ""),
        "negative": str(meta.get("negative") or ""),
        "groups": meta.get("groups") or [],
        "sampler": meta.get("sampler") if isinstance(meta.get("sampler"), dict) else {},
        "asset_sha256": opts.get("asset_sha256"),
        "thumb_src": "" if opts.get("indexed") else _thumb_source(src, state, thumb),
    }
    try:
        made = libraries.import_style(
            lib, payload,
            cross_libs=opts.get("cross_libs"),
            allow_cross=bool(opts.get("allow_cross")),
        )
    except Exception as error:  # noqa: BLE001
        return {"target": target, "ok": False, "error": _error_text(error)}
    return _ok_result(target, made)


# --------------------------------------------------------------------------- #
# 编排入口
# --------------------------------------------------------------------------- #

def _dispatch(registry: list[dict], target: str, src: Path, meta: dict, opts: dict,
              state: Path, thumb: dict) -> dict:
    """单个 target：`prompt` / `style` 走默认库，其余按注册表库 id 的 type 分派。"""
    slug = str(opts.get("slug") or "").strip() or src.stem
    prompt_image = "" if opts.get("indexed") else _thumb_source(src, state, thumb)
    if target == "prompt":
        lib = _pick_library(registry, PROMPT_LIB_TYPE)
        if lib is None:
            return {"target": target, "ok": False, "error": "library_not_found"}
        return _import_prompt_lib(target, lib, src, str(meta.get("positive") or ""),
                                  prompt_image, slug, opts)
    if target == "style":
        lib = _pick_library(registry, STYLE_LIB_TYPE)
        if lib is None:
            return {"target": target, "ok": False, "error": "library_not_found"}
        return _import_style_lib(target, lib, src, meta, opts, state, thumb)

    lib = _library_by_id(registry, target)
    if lib is None:
        return {"target": target, "ok": False, "error": "unknown_target"}
    if lib.get("enabled") is False:
        return {"target": target, "ok": False, "error": "library_disabled"}
    lib_type = str(lib.get("type") or "")
    if lib_type == PROMPT_LIB_TYPE:
        return _import_prompt_lib(target, lib, src, str(meta.get("positive") or ""),
                                  prompt_image, slug, opts)
    if lib_type == STYLE_LIB_TYPE:
        return _import_style_lib(target, lib, src, meta, opts, state, thumb)
    return {"target": target, "ok": False, "error": f"unsupported_library_type: {lib_type or 'unknown'}"}



def _original_dir(settings: dict, state: Path) -> Path:
    raw = str((settings or {}).get("original_image_dir") or "").strip()
    if raw:
        path = Path(os.path.expandvars(os.path.expanduser(raw)))
        if not path.is_absolute():
            path = Path(state) / path
        return path
    return Path(state) / "originals"


def _save_original(src: Path, state: Path, settings: dict) -> dict:
    """Copy the source image into the configured original-image directory."""
    try:
        digest = thumbs.sha1_file(src)
        ext = src.suffix.lower() or ".png"
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", src.stem).strip("._")[:60] or "image"
        target_dir = _original_dir(settings, state)
        target_dir.mkdir(parents=True, exist_ok=True)
        dest = target_dir / f"{stem}-{digest[:8]}{ext}"
        if dest.is_file() and dest.stat().st_size == src.stat().st_size:
            return {"ok": True, "path": str(dest), "skipped": True}
        fd, tmp = tempfile.mkstemp(prefix=dest.name + ".", suffix=".tmp", dir=str(target_dir))
        os.close(fd)
        try:
            shutil.copyfile(str(src), tmp)
            os.replace(tmp, dest)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return {"ok": True, "path": str(dest), "skipped": False}
    except Exception as error:  # noqa: BLE001 - archive failure must not block library writes
        return {"ok": False, "error": _error_text(error)}

def _import_image(src: Path, wanted: list[str], opts: dict) -> dict:
    if not wanted:
        return {"results": [{"target": "*", "ok": False, "error": "no_target"}]}

    from . import inspect_media
    try:
        clean = inspect_media.validate_image_file(src)
    except Exception:  # noqa: BLE001 - 坏文件/超限统一按无元数据拒绝
        return {"results": [{"target": "*", "ok": False, "error": "no_metadata"}]}
    meta = metadata.parse_bytes(clean)
    if not meta.get("ok"):
        return {"results": [{"target": "*", "ok": False, "error": "no_metadata"}]}

    state = libraries.state_root(opts.get("state"))
    thumb = {}

    # vault / 注册表是配置类错误，交给 plugin.py 转 4xx（不做 per-target 降级）
    vault = libraries.vault_root(_opt_path(opts, "vault"), _settings(opts, state))
    registry = libraries.load_registry(_registry_path(opts, state), vault)

    from .resources import archive
    settings = opts.get('settings') if isinstance(opts.get('settings'), dict) else _settings(opts, state)
    kinds = {'prompt': PROMPT_LIB_TYPE, 'style': STYLE_LIB_TYPE}
    selected = {}
    for target in wanted:
        lib = _pick_library(registry, kinds[target]) if target in kinds else _library_by_id(registry, target)
        if lib and lib.get('enabled') is not False and lib.get('type') in kinds.values():
            selected[target] = lib
    if not selected:
        return {'results': [{'target': t, 'ok': False, 'error': 'library_not_found'} for t in wanted]}
    asset, original = archive(src, state, settings, meta, list(selected.values()),
                              str(opts.get('slug') or src.stem), opts.get('tags') or [])
    results = []
    for target in wanted:
        if target not in selected:
            results.append({'target': target, 'ok': False, 'error': 'library_not_found'})
        else:
            # 保留旧客户端的 ok/error 语义；统一库已提交，不因后续兼容写入失败回滚。
            if settings.get('legacy_write', True):
                entry = _dispatch(registry, target, src, meta, dict(opts, indexed=True, asset_sha256=asset['sha256']), state, thumb)
                status = 'failed' if not entry['ok'] else ('skipped' if entry.get('skipped') else 'written')
            else:
                entry = {'target': target, 'ok': True}
                status = 'disabled'
            results.append(dict(entry, indexed=True, asset_id=asset['id'],
                                library_id=selected[target]['id'], legacy_status=status))

    if _truthy(opts.get("register_legacy")):
        results.append(_run_legacy(vault))
    return {"results": results, "original": original, "asset": asset}


def import_image(src: Path, targets: list[str], opts: dict) -> dict:
    """解析 → 缩略图 → 逐目标导入；返回 `{'results': [...]}`。

    - 解析失败（`metadata.ok=False`）只有一个 `target="*"` 的 `no_metadata` 结果，
      因为后续写入没有可用正文。
    - 缩略图失败只丢样图，不影响 md / json 写入。
    - 每个 target 的结果键：`{target, ok, path?, skipped?, error?}`。
    - target 除 `prompt` / `style` 外还可以是注册表里的库 id（按库的 `type` 分派）。
    - `opts` 认 `vault/registry/state/settings/slug/register_legacy`；
      `register_legacy` 为真时追加一条 `target="legacy"` 的结果（重跑旧总览脚本）。
    - 每次调用都往 `<state>/imports.jsonl` 追加一行（成功与失败各一行，F4）。
    """
    src = Path(src)
    opts = dict(opts or {})
    wanted = _normalize_targets(targets)
    try:
        log_state = libraries.state_root(opts.get("state"))
    except Exception:  # noqa: BLE001 - 日志落点算不出来时只丢日志
        log_state = None

    try:
        result = _import_image(src, wanted, opts)
    except Exception as error:
        _append_import_log(log_state, {
            "source": str(src),
            "targets": wanted,
            "ok": False,
            "error": _error_text(error),
            "results": [],
        })
        raise

    results = result.get("results") or []
    record = {
        "source": str(src),
        "targets": wanted,
        "ok": bool(results) and all(bool(item.get("ok")) for item in results),
        "asset_id": (result.get("asset") or {}).get("id"),
        "results": results,
    }
    if not record["ok"]:
        record["error"] = next(
            (str(item.get("error")) for item in results if item.get("error")),
            "import_failed",
        )
    _append_import_log(log_state, record)
    return result


# --------------------------------------------------------------------------- #
# 旧总览脚本（可选）
# --------------------------------------------------------------------------- #

def _script_candidates(vault: Path) -> list[Path]:
    """只允许固定脚本名的 legacy 总览脚本，不扫描任意 *.py 执行。"""
    vault = Path(vault)
    ordered: list[Path] = [vault / LEGACY_SCRIPT, vault.parent / LEGACY_SCRIPT]
    unique: list[Path] = []
    seen: set[str] = set()
    for path in ordered:
        key = str(path).lower()
        if key in seen:
            continue
        seen.add(key)
        if path.is_file() and not path.is_symlink():
            unique.append(path)
    return unique


def _parse_images_dict(path: Path) -> dict[str, str]:
    """用 ast 只读地取旧脚本里的 `IMAGES = {...}` 字面量（绝不执行该脚本）。"""
    try:
        source = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return {}
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        if not any(isinstance(item, ast.Name) and item.id == "IMAGES" for item in targets):
            continue
        try:
            literal = ast.literal_eval(value)
        except (ValueError, SyntaxError, TypeError):
            continue
        if not isinstance(literal, dict):
            continue
        mapping = {
            key: item.strip()
            for key, item in literal.items()
            if isinstance(key, str) and isinstance(item, str) and item.strip()
        }
        if mapping:
            return mapping
    return {}


def _load_images_map(vault: Path) -> tuple[dict[str, str], Path | None]:
    for candidate in _script_candidates(vault):
        mapping = _parse_images_dict(candidate)
        if mapping:
            return mapping, candidate
    return {}, None


def _run_legacy(vault: Path) -> dict:
    """`register_legacy` 显式打开时重跑旧总览脚本；失败只记在结果里。"""
    _mapping, script = _load_images_map(vault)
    if script is None:
        return {"target": "legacy", "ok": False, "error": "script_not_found"}
    creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    try:
        done = subprocess.run(
            [sys.executable, str(script)],
            cwd=str(script.parent),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=LEGACY_TIMEOUT,
            creationflags=creationflags,
        )
    except subprocess.TimeoutExpired:
        return {"target": "legacy", "ok": False, "error": "legacy_timeout"}
    except OSError as error:
        return {"target": "legacy", "ok": False, "error": "legacy_failed:%s" % type(error).__name__}
    if done.returncode != 0:
        return {"target": "legacy", "ok": False, "error": f"legacy_failed:rc={done.returncode}"}
    return {"target": "legacy", "ok": True, "path": str(script)}


# --------------------------------------------------------------------------- #
# backfill：旧 IMAGES → <state>/style-index.json
# --------------------------------------------------------------------------- #

def _style_dirs(vault: Path) -> list[Path]:
    """样式库目录：优先 libraries/styles，再收其余含 *.md 的 libraries 子目录。"""
    root = Path(vault) / "libraries"
    if not root.is_dir():
        return []
    dirs: list[Path] = []
    primary = root / "styles"
    if primary.is_dir():
        dirs.append(primary)
    try:
        children = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        children = []
    for child in children:
        if not child.is_dir() or child.name == "styles":
            continue
        try:
            has_md = any(child.glob("*.md"))
        except OSError:
            has_md = False
        if has_md:
            dirs.append(child)
    return dirs


def _resolve_image(lib_dir: Path, relative: str, style_dirs: list[Path]) -> Path | None:
    """`image` 字段解析成真实文件：先在所属库目录内找，再退到其它样式库目录。"""
    for base in (Path(lib_dir), *style_dirs):
        candidate = _resolve_within(base, relative)
        if candidate is not None and candidate.is_file():
            return candidate
    return None


_DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-")


def _images_by_stem(style_dirs: list[Path]) -> dict[str, Path]:
    """扫 `<样式库>/images/`：文件名去扩展名小写 → 图片路径（先出现的胜）。"""
    found: dict[str, Path] = {}
    for lib_dir in style_dirs:
        images = Path(lib_dir) / "images"
        if not images.is_dir():
            continue
        try:
            files = [
                p for p in images.iterdir()
                if p.is_file() and p.suffix.lower().lstrip(".") in UPLOAD_EXTS
            ]
        except OSError:
            continue
        for path in sorted(files, key=lambda p: p.name.lower()):
            found.setdefault(path.stem.lower(), path)
    return found


def _match_image_stem(md_path: Path, images: dict[str, Path]) -> Path | None:
    """无 IMAGES、无 `示例图` 时，用 md 文件名与图片名对齐（允许去掉日期前缀）。"""
    stem = md_path.stem.lower()
    hit = images.get(stem)
    if hit is not None:
        return hit
    return images.get(_DATE_PREFIX_RE.sub("", stem))


def backfill(vault: Path, state: Path) -> dict:
    """把旧总览脚本的 `IMAGES`（或 md 的 `示例图` 行）映射落成 style-index.json。

    索引形状：`{"<md 文件名>": {"image": "<相对库目录>", "sha1": "<40hex>"}}`。
    冲突口径：同一 md 在 `IMAGES` 与 `示例图` 行指向不同图时以
    `IMAGES` 为准，`conflicts` +1。只读 vault，除 `<state>/style-index.json` 外不写
    任何文件，也不碰任何 md。
    """
    vault_path = Path(vault)
    if not vault_path.is_dir():
        raise CliError(
            "vault_not_found",
            f"vault 不存在：{vault_path}",
            hint="用 --vault 指定，或设置 INTAKE_VAULT。",
        )
    state_dir = libraries.state_root(state)

    images_map, _script = _load_images_map(vault_path)
    style_dirs = _style_dirs(vault_path)
    stem_images = _images_by_stem(style_dirs)

    md_files: list[tuple[Path, Path]] = []
    for lib_dir in style_dirs:
        try:
            entries = sorted(lib_dir.glob("*.md"), key=lambda p: p.name.lower())
        except OSError:
            entries = []
        for md_path in entries:
            if md_path.name in libraries.SKIP_MD:
                continue
            md_files.append((lib_dir, md_path))

    index: dict[str, dict] = {}
    converted = 0
    skipped = 0
    conflicts = 0
    seen_names: set[str] = set()

    for lib_dir, md_path in md_files:
        name = md_path.name
        seen_names.add(name)
        try:
            md_image = str(libraries.read_md(md_path).get("image") or "")
        except Exception:  # noqa: BLE001 - 单份档案读不了只跳过
            md_image = ""

        mapped = images_map.get(name, "")
        if mapped and md_image and _norm_rel(mapped) != _norm_rel(md_image):
            conflicts += 1  # 两处指向不同图：按契约 IMAGES 胜出
        chosen = mapped or md_image

        image_path = _resolve_image(lib_dir, chosen, style_dirs) if chosen else None
        if image_path is None and mapped and md_image:
            # IMAGES 指到不存在的图时退回 md 自己的示例图行
            image_path = _resolve_image(lib_dir, md_image, style_dirs)
        if image_path is None and not chosen:
            # 无旧脚本、md 也没写示例图：退化为扫 images/ 按文件名对齐
            image_path = _match_image_stem(md_path, stem_images)
        if image_path is None:
            skipped += 1
            continue

        try:
            digest = thumbs.sha1_file(image_path)
        except ValueError:
            skipped += 1
            continue

        if name in index:
            conflicts += 1  # 同名 md 跨样式库：保留先出现的，冲突计数
        index[name] = {"image": _rel_for(image_path, lib_dir, style_dirs), "sha1": digest}
        converted += 1

    # IMAGES 里有、但对应 md 已不存在的条目：无处可挂，计 skipped
    skipped += sum(1 for key in images_map if key not in seen_names)

    libraries.save_style_index(state_dir, index)
    return {"converted": converted, "skipped": skipped, "conflicts": conflicts}
