"""intake 目录域：多库管理、画风/提示词/去重、md 编辑、图库列举与文件读取。"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import socket
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote
from . import availability
from . import importer
from . import libraries as libs
from . import metadata, thumbs
from .errors import CliError, resolve_within
from . import resources

from . import api as _api

from . import resources
from .api_export import _read_limited
from .api_ingest import collect_styles

IMAGE_TYPES = _api.IMAGE_TYPES
_BOM = _api._BOM
_NOTE_LINE_RE = _api._NOTE_LINE_RE
_PIN_LINE_RE = _api._PIN_LINE_RE
_SHA1_RE = _api._SHA1_RE
_STYLE_IMAGE = _api._STYLE_IMAGE
_TITLE_LINE_RE = _api._TITLE_LINE_RE
_TRIGGER_LINE_RE = _api._TRIGGER_LINE_RE

def int_value(*args, **kwargs):
    return getattr(_api, "int_value")(*args, **kwargs)

def load_settings(*args, **kwargs):
    return getattr(_api, "load_settings")(*args, **kwargs)

def registry_path(*args, **kwargs):
    return getattr(_api, "registry_path")(*args, **kwargs)

def resolve_allowed_path(*args, **kwargs):
    return getattr(_api, "resolve_allowed_path")(*args, **kwargs)

def state_dir(*args, **kwargs):
    return getattr(_api, "state_dir")(*args, **kwargs)

def truthy(*args, **kwargs):
    return getattr(_api, "truthy")(*args, **kwargs)

def vault_of(*args, **kwargs):
    return getattr(_api, "vault_of")(*args, **kwargs)

def vault_or_none(*args, **kwargs):
    return getattr(_api, "vault_or_none")(*args, **kwargs)

def _libraries_defaults(items: list[dict]) -> dict:
    return {
        str(lib.get("type") or ""): str(lib.get("id") or "")
        for lib in items or []
        if lib.get("default") and str(lib.get("type") or "")
    }

def _library_items(state, *, vault=None, registry=None, settings=None, brief: bool):
    """解析当前注册表和展示字段，不查询导入记录。"""
    if settings is None:
        settings, _settings_file = load_settings(state)
    hint = ""
    try:
        vault = vault_of(vault, settings)
    except CliError as error:
        if error.code != "vault_not_found":
            raise
        vault = None
        hint = "vault_not_found"
    reg_path = registry_path(state, registry)
    items = (libs.load_registry(reg_path, vault) if vault is not None
             else libs.load_registry_lenient(reg_path, None))
    if brief:
        items = [
            {
                "id": str(lib.get("id") or ""),
                "name": str(lib.get("name") or ""),
                "type": str(lib.get("type") or ""),
                "enabled": lib.get("enabled") is not False,
                "default": bool(lib.get("default")),
            }
            for lib in items
            if isinstance(lib, dict)
        ]
    else:
        items = [libs.library_view(lib) for lib in items if isinstance(lib, dict)]
    return items, hint

def library_options(*, state=None, settings=None) -> list[dict]:
    """统一索引只需库选项，不依赖最近一次导入或旧库文件。"""
    items, _ = _library_items(state_dir(state), settings=settings, brief=True)
    return items

def libraries_data(*, state=None, vault=None, registry=None, settings: dict | None = None,
                   brief: bool = False) -> dict:
    """`{libraries:[...], defaults:{type:id}, last_targets:[...]}`；vault 缺失时仍列绝对路径库 + hint。

    `brief=True` 给节点/查看器：不含绝对路径；`brief=False` 给设置页：带 path 与标记。
    `last_targets` 是最近一次真正写成功的入库目标（节点默认勾选「上一次入的库」）。
    """
    state = state_dir(state)
    items, hint = _library_items(state, vault=vault, registry=registry, settings=settings, brief=brief)
    valid_ids = {
        str(lib.get("id") or "")
        for lib in items
        if isinstance(lib, dict) and lib.get("enabled") is not False and str(lib.get("id") or "")
    }
    last_targets, last_import_at = importer.last_import_targets(state, valid_ids)
    out = {
        "libraries": items,
        "defaults": _libraries_defaults(items),
        "last_targets": last_targets,
        "last_import_at": last_import_at,
    }
    if hint:
        out["hint"] = hint
    return out

def _query_value(query, key: str, default: str = "") -> str:
    values = (query or {}).get(key) if isinstance(query, dict) else None
    if isinstance(values, (list, tuple)):
        return str(values[0]) if values else default
    return str(values) if values is not None else default

def libraries(query=None, body=None) -> dict:
    """`GET /libraries` 列表；`POST /libraries {action:...}` 库管理。

    standalone 与框架共用这一条路由（HANDLERS 名字不变），action 分发到
    add / update / remove / set_default 四个写操作。
    """
    body = body if isinstance(body, dict) else {}
    action = str(body.get("action") or "").strip().lower()
    if action:
        return library_action(action, body)
    full = truthy(_query_value(query, "full"))
    return libraries_data(brief=not full)

def library_action(action: str, body: dict) -> dict:
    """库管理写操作：`add / update / remove / set_default`。

    只改注册表，不删除磁盘上的库文件。旧 settings 里的单目录库会在首次
    修改/删除前落成正式注册库（并清空旧字段），避免「设置注入库改不动」。
    """
    state = state_dir()
    raw_settings, settings_file = load_settings(state)
    try:
        vault = vault_of(None, raw_settings)
    except CliError as error:
        if error.code != "vault_not_found":
            raise
        vault = None
    reg_path = registry_path(state)
    if action in ("update", "remove", "set_default"):
        moved = libs.materialize_settings_libraries(
            reg_path, vault, raw_settings, settings_file)
        if moved:
            raw_settings, _settings_file = load_settings(state)
    if action == "add":
        lib = libs.add_library(
            reg_path, vault,
            name=body.get("name"),
            lib_type=body.get("type") or body.get("library_type"),
            path=body.get("path"),
            enabled=body.get("enabled") is not False,
            create=truthy(body.get("create", True)),
        )
    elif action == "update":
        lib = libs.update_library(
            reg_path, vault,
            lib_id=body.get("id") or body.get("library_id"),
            name=body.get("name") if "name" in body else None,
            path=body.get("path") if "path" in body else None,
            enabled=(body.get("enabled") is not False) if "enabled" in body else None,
            create=truthy(body.get("create", True)),
        )
    elif action == "remove":
        lib = libs.remove_library(
            reg_path, vault, lib_id=body.get("id") or body.get("library_id"))
    elif action == "set_default":
        lib = libs.set_default_library(
            reg_path, vault, lib_id=body.get("id") or body.get("library_id"))
    else:
        raise CliError(
            "bad_param",
            f"未知库操作：{action}",
            hint="只支持 add / update / remove / set_default。",
        )
    data = libraries_data(state=state, vault=vault, settings=raw_settings, brief=False)
    return {"ok": True, "action": action, "library": lib, **data}

def styles(q="", limit=100, token="", *, cap=500, state=None, vault=None, registry=None,
           settings: dict | None = None, with_thumbs: bool = True) -> dict:
    """`{items}`；vault 缺失返回空列表 + hint（CLI 与 HTTP 同形）。"""
    state = state_dir(state)
    if settings is None:
        settings, _settings_file = load_settings(state)
    try:
        vault = vault_of(vault, settings)
    except CliError as error:
        if error.code != "vault_not_found":
            raise
        return {"items": [], "hint": "vault_not_found"}

    items = collect_styles(vault, state, token=token or _api._DEFAULT_TOKEN, registry=registry,
                           with_thumbs=with_thumbs)
    keyword = str(q or "").strip().casefold()
    if keyword:
        items = [
            item for item in items
            if keyword in " ".join(
                str(item.get(key) or "") for key in ("file", "title", "model", "positive")
            ).casefold()
        ]
    count = max(1, int_value(limit, 100))
    if cap is not None:
        count = min(int(cap), count)
    return {"items": items[:count]}

def style_check(file="", path="", *, state=None, vault=None, registry=None, settings=None,
                local_loras=None, local_models=None) -> dict:
    """单条画风的本地资源检查。

    `local_loras` / `local_models` 为 `None` 时退回 md 的 `local` 标记；
    `available` 清单由框架层（plugin.py）或独立版（无清单）注入。
    `path`（vault 相对路径）优先于 `file`，避免两个库同名 md 选错档案。
    """
    wanted = str(file or "").strip()
    wanted_path = str(path or "").strip()
    if not wanted and not wanted_path:
        raise CliError("bad_param", "缺少画风文件名。", hint="传 ?file=<md 文件名> 或 ?path=<相对路径>")
    state_p = state_dir(state)
    if settings is None:
        settings, _settings_file = load_settings(state_p)
    try:
        vault_p = vault_of(vault, settings)
    except CliError as error:
        if error.code != "vault_not_found":
            raise
        raise CliError("not_found", f"没有这个画风档案：{wanted_path or wanted}") from None
    libraries_list = libs.load_registry(registry_path(state_p, registry), vault_p)
    lib, md_path = None, None
    if wanted_path:
        candidate = resolve_within(Path(vault_p), wanted_path)
        if candidate is not None and candidate.is_file() and candidate.suffix.lower() == '.md':
            for entry in libraries_list:
                if not isinstance(entry, dict) or str(entry.get('type') or '') != 'style-md' or entry.get('enabled') is False:
                    continue
                try:
                    lib_dir = libs._resolve_lib(entry, Path(vault_p))
                except CliError:
                    continue
                if candidate.parent.resolve() == Path(lib_dir).resolve():
                    lib, md_path = entry, candidate
                    break
        if md_path is None:
            raise CliError("not_found", f"没有这个画风档案：{wanted_path}")
    else:
        found = find_style_md(libraries_list, wanted)
        if found is not None:
            for entry in libraries_list:
                if not isinstance(entry, dict) or str(entry.get('type') or '') != 'style-md' or entry.get('enabled') is False:
                    continue
                try:
                    lib_dir = libs._resolve_lib(entry, Path(vault_p))
                except CliError:
                    continue
                if found.parent.resolve() == Path(lib_dir).resolve():
                    lib, md_path = entry, found
                    break
        if md_path is None:
            # 兼容旧行为：wanted 也可能是 vault 相对路径
            candidate = resolve_within(Path(vault_p), wanted)
            if candidate is not None and candidate.is_file() and candidate.suffix.lower() == '.md':
                for entry in libraries_list:
                    if not isinstance(entry, dict) or str(entry.get('type') or '') != 'style-md' or entry.get('enabled') is False:
                        continue
                    try:
                        lib_dir = libs._resolve_lib(entry, Path(vault_p))
                    except CliError:
                        continue
                    if candidate.parent.resolve() == Path(lib_dir).resolve():
                        lib, md_path = entry, candidate
                        break
        if md_path is None:
            raise CliError("not_found", f"没有这个画风档案：{wanted}")
    item = libs.style_item_for_path(Path(vault_p), lib, md_path, state=None, with_thumbs=False)
    if item is None:
        raise CliError("not_found", f"没有这个画风档案：{wanted_path or wanted}")
    return availability.check_style(item, local_loras=local_loras, local_models=local_models)

def dedupe(*, state=None, vault=None, registry=None, settings: dict | None = None) -> dict:
    """画风去重：按 `libraries.style_signature` 分组，只返回 count >= 2 的组。

    签名只认 LoRA 名字集合（忽略权重 / 顺序 / 启用状态；「未启用」条目也计入），
    无 LoRA 的档案计入 `skipped`，不参与分组。组内按 mtime 升序；组按 count 降序、
    同 count 按首条 mtime 降序。
    """
    state = state_dir(state)
    if settings is None:
        settings, _settings_file = load_settings(state)
    try:
        vault = vault_of(vault, settings)
    except CliError as error:
        if error.code != "vault_not_found":
            raise
        return {
            "groups": [], "total": 0, "dup_groups": 0, "dup_items": 0,
            "skipped": 0, "hint": "vault_not_found",
        }

    items = collect_styles(vault, state, token=_api._DEFAULT_TOKEN, registry=registry)
    buckets: dict[str, list[dict]] = {}
    skipped = 0
    for item in items:
        signature = libs.style_signature(item)
        if not signature:
            skipped += 1
            continue
        buckets.setdefault(signature, []).append(item)

    groups = []
    for signature, members in buckets.items():
        if len(members) < 2:
            continue
        members.sort(key=lambda it: (float(it.get("mtime") or 0.0), str(it.get("file") or "")))
        rows = []
        for item in members:
            item_groups = item.get("groups") or []
            loras_text = "\n".join(
                str(group.get("loras_text") or "").strip()
                for group in item_groups if str(group.get("loras_text") or "").strip()
            )
            loras_rows = "\n".join(
                str(group.get("loras_rows") or "").strip()
                for group in item_groups if str(group.get("loras_rows") or "").strip()
            )
            rows.append({
                "file": str(item.get("file") or ""),
                "title": str(item.get("title") or ""),
                "model": str(item.get("model") or ""),
                "library_id": str(item.get("library_id") or ""),
                "library_name": str(item.get("library_name") or ""),
                "pinned": bool(item.get("pinned")),
                "mtime": float(item.get("mtime") or 0.0),
                "loras_text": loras_text,
                "loras_rows": loras_rows,
                "positive": str(item.get("positive") or ""),
                "negative": str(item.get("negative") or ""),
                "thumb_url": str(item.get("thumb_url") or ""),
            })
        libraries = sorted({row["library_id"] for row in rows if row["library_id"]})
        groups.append({
            "signature": signature,
            "count": len(rows),
            "libraries": libraries,
            "cross_library": len(libraries) > 1,
            "items": rows,
        })

    groups.sort(key=lambda g: (-g["count"], -g["items"][0]["mtime"], g["signature"]))
    return {
        "groups": groups,
        "total": len(items),
        "dup_groups": len(groups),
        "dup_items": sum(group["count"] for group in groups),
        "skipped": skipped,
    }

def pick_prompt_lib(libraries_list: list[dict], wanted: str = "") -> dict | None:
    wanted = str(wanted or "").strip()
    if not wanted:
        wanted = _libraries_defaults(libraries_list).get('prompt-json', '')
    for lib in libraries_list or []:
        if not isinstance(lib, dict):
            continue
        if str(lib.get("type") or "") != "prompt-json":
            continue
        if lib.get("enabled") is False:
            continue
        if wanted and str(lib.get("id") or "") != wanted:
            continue
        return lib
    return None

def _prompt_image_url(lib: dict, image_rel: str) -> str:
    """把 prompt-json 条目的 `image`（相对库目录）变成可访问 URL；越界/缺失返回空。"""
    image_rel = str(image_rel or "").strip()
    if not image_rel:
        return ""
    lib_path = Path(str(lib.get("path") or ""))
    lib_dir = lib_path.parent
    try:
        image_path = (lib_dir / image_rel).resolve()
        if not image_path.is_relative_to(lib_dir.resolve()) or not image_path.is_file():
            return ""
    except (OSError, ValueError):
        return ""
    vault = None
    for parent in (lib_dir, *lib_dir.parents):
        if parent.name == "libraries":
            vault = parent.parent
            break
    if vault is None:
        return ""
    try:
        rel = image_path.relative_to(vault.resolve()).as_posix()
    except ValueError:
        return ""
    return "/api/intake/file?path=" + quote(rel)

def read_prompt_entries(lib: dict, *, with_image_url: bool = True) -> list[dict]:
    path = Path(str(lib.get("path") or ""))
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise CliError("bad_json", f"提示词库不是合法 JSON：{path}", hint=str(error)) from error
    if not isinstance(data, list):
        raise CliError("bad_json", f"提示词库结构不是数组：{path}", hint="顶层必须是 [{i,n,p}, ...]。")
    entries = []
    for index, entry in enumerate(data):
        if not isinstance(entry, dict):
            continue
        image = str(entry.get("image") or "").strip()
        item = {
            "i": str(entry.get("i", index + 1)),
            "n": str(entry.get("n") or ""),
            "p": str(entry.get("p") or ""),
        }
        if image:
            item["image"] = image
            if with_image_url:
                item["image_url"] = _prompt_image_url(lib, image)
        entries.append(item)
    return entries

def prompt_key(entry):
    text = json.dumps([entry['p'], entry['n']], ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()

def prompts(lib="", q="", limit=50, offset=0, *, cap=500, state=None, vault=None, registry=None,
            settings: dict | None = None) -> dict:
    """`{items, total}`；指定 lib 不存在时 `not_found`，未指定时返回空页。"""
    state = state_dir(state)
    if settings is None:
        settings, _settings_file = load_settings(state)
    vault = vault_of(vault, settings)
    libraries_list = libs.load_registry(registry_path(state, registry), vault)

    wanted = str(lib or "").strip()
    picked = pick_prompt_lib(libraries_list, wanted)
    if picked is None:
        if wanted:
            raise CliError("not_found", f"没有这个提示词库：{wanted}", hint="先 `intake libs` 看库 id。")
        return {"items": [], "total": 0}

    entries = read_prompt_entries(picked, with_image_url=False)
    keyword = str(q or "").strip().casefold()
    if keyword:
        entries = [
            entry for entry in entries
            if keyword in entry["p"].casefold() or keyword in entry["n"].casefold()
        ]
    total = len(entries)
    start = max(0, int_value(offset, 0))
    count = max(1, int_value(limit, 50))
    if cap is not None:
        count = min(int(cap), count)
    page = entries[start:start + count]
    for entry in page:
        if entry.get("image") and "image_url" not in entry:
            entry["image_url"] = _prompt_image_url(picked, entry["image"])
        entry.update(library_id=picked['id'], annotation_key=prompt_key(entry))
    return {"items": page, "total": total}

def make_thumb_payload(src: Path, state: Path) -> dict:
    """CLI thumb：失败抛 `thumb_failed`。"""
    made = thumbs.make_thumb(Path(src), Path(state))
    if not made.get("ok"):
        raise CliError(
            "thumb_failed",
            f"缩略图生成失败：{made.get('reason') or 'unknown'}",
            hint="缺 Pillow 时先 `pip install Pillow`，或确认源图可读。",
        )
    return {"sha1": made["sha1"], "path": made["path"], "bytes": int(made["bytes"])}

def thumb(h) -> tuple:
    """旧缓存用 SHA-1；新画风档案用原图 SHA-256 查当前库的微型预览。"""
    digest = str(h or "").strip().lower()
    if re.fullmatch(r'[0-9a-f]{64}', digest):
        return resources.style_preview(digest)
    if not _SHA1_RE.fullmatch(digest):
        raise CliError("bad_param", "h 必须是 40 或 64 位十六进制摘要。", hint="h 来自 styles 返回的 thumb_url。")
    state = state_dir()
    try:
        candidate = thumbs.thumb_path(state, digest)
    except ValueError as error:
        raise CliError("bad_param", str(error), hint="h 必须是 40 位十六进制 sha1。") from error
    resolved = resolve_within(state, candidate)
    if resolved is None or not resolved.is_file():
        # 懒缩略图：styles 列表明已被访问过时，按登记路径补编码一次。
        source = libs.style_image_for_sha1(digest)
        if source:
            made = thumbs.make_thumb(Path(source), state)
            if made.get("ok"):
                try:
                    candidate = thumbs.thumb_path(state, digest)
                    resolved = resolve_within(state, candidate)
                except ValueError:
                    resolved = None
        if resolved is None or not resolved.is_file():
            raise CliError("not_found", f"缩略图不存在：{digest}", hint="先 /scan 或 /styles 生成缩略图。")
    return 200, {"Content-Type": "image/webp", "Cache-Control": "max-age=86400"}, _read_limited(resolved)

def find_style_md(libraries_list: list[dict], name: str) -> Path | None:
    for lib in libraries_list or []:
        if not isinstance(lib, dict):
            continue
        if str(lib.get("type") or "") != "style-md" or lib.get("enabled") is False:
            continue
        lib_dir = Path(str(lib.get("path") or ""))
        candidate = resolve_within(lib_dir, name)
        if candidate is not None and candidate.is_file():
            return candidate
    return None

def _target_style_md(name: str, state: Path, settings: dict) -> Path:
    vault = vault_of(None, settings)
    libraries_list = libs.load_registry(registry_path(state), vault)
    md_path = find_style_md(libraries_list, name)
    if md_path is None:
        raise CliError("not_found", f"没有这个画风档案：{name}", hint="先 `intake styles` 看现有档案。")
    return md_path

def _style_name(body: dict) -> str:
    name = str((body or {}).get("file") or "").strip()
    if not name or Path(name).name != name or not name.lower().endswith(".md"):
        raise CliError("bad_param", "file 必须是画风 md 的文件名（不含目录）。", hint="只接受画风库里的 .md 文件名。")
    return name

def pin(body: dict) -> dict:
    """HTTP /pin：`{file, pinned}`；只改「置顶」那一行。"""
    body = body if isinstance(body, dict) else {}
    name = _style_name(body)
    pinned = truthy(body.get("pinned"))
    state = state_dir()
    settings, _settings_file = load_settings(state)
    md_path = _target_style_md(name, state, settings)
    made = libs.pin(md_path, pinned)
    return {"file": name, "pinned": bool(made.get("pinned"))}

def _one_line(value) -> str:
    return re.sub(r"[\r\n]+", " ", str(value if value is not None else "")).strip()

def _fence_flags(lines: list[str]) -> list[bool]:
    """每行是否属于 fenced code block；实现与 libraries 共用一份。"""
    return libs._fence_flags(lines)

def _header_end(lines: list[str], fences: list[bool]) -> int:
    """头部块终点：第一个一级以下的 `## ` 标题行（围栏内不算）。"""
    return libs._header_end(lines, fences)

def _apply_title(lines: list[str], line: str) -> bool:
    """标题只在头部块（首个 `## ` 之前）的首个 `# ` 行替换；没有就插到文件头。"""
    fences = _fence_flags(lines)
    end = _header_end(lines, fences)
    for index in range(end):
        if not fences[index] and _TITLE_LINE_RE.match(lines[index]):
            lines[index] = line
            return True
    lines.insert(0, line)
    return True

def _replace_or_insert_header(lines: list[str], pattern: re.Pattern, line: str) -> bool:
    """头部的 `- **xx**：` 行：只在头部块内替换/插入，围栏内不匹配。"""
    fences = _fence_flags(lines)
    end = _header_end(lines, fences)
    for index in range(end):
        if not fences[index] and pattern.match(lines[index]):
            lines[index] = line
            return True
    insert_at = 1 if lines and not fences[0] and _TITLE_LINE_RE.match(lines[0]) else 0
    for index in range(insert_at, end):
        if not fences[index] and lines[index].startswith("- "):
            insert_at = index + 1
    lines.insert(insert_at, line)
    return True

def _apply_note(lines: list[str], line: str) -> bool:
    """备注写在 `## 备注` 节内；header 里已有的旧行迁移进节里，全文只留一条。

    顺序：
    1. header 块（首个 `## ` 之前、围栏外）里的旧 `- **备注**：` 行删除——值迁移；
    2. `## 备注` 节内命中则替换，没有备注行则插到节首；
    3. 都没有该节才在文件末尾追加 `## 备注` + 行。
    """
    fences = _fence_flags(lines)
    heading, _section_end = libs._note_section(lines, fences)
    header_stop = _header_end(lines, fences)
    if heading is not None:  # `##备注` 这类无空格标题：节首也算 header 的终点
        header_stop = min(header_stop, heading)
    stale = [
        index for index in range(header_stop)
        if not fences[index] and _NOTE_LINE_RE.match(lines[index])
    ]
    for index in reversed(stale):  # 从后往前删，前面的行号不会失效
        del lines[index]

    fences = _fence_flags(lines)
    heading, section_end = libs._note_section(lines, fences)
    if heading is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("## 备注")
        lines.append(line)
        return True
    for index in range(heading + 1, section_end):
        if not fences[index] and _NOTE_LINE_RE.match(lines[index]):
            lines[index] = line
            return True
    lines.insert(heading + 1, line)
    return True

def edit(body: dict) -> dict:
    """HTTP /edit：`{file, patch:{title?,trigger?,pinned?,note?}}`。

    只改目标行：其余字节、换行风格、BOM 一律保持；写前备份
    `<md>.bak-*`，唯一 tmp + fsync + os.replace。LoRA 权重 / 提示词正文 / 图像
    像素编辑不在范围内。
    """
    body = body if isinstance(body, dict) else {}
    name = _style_name(body)
    patch = body.get("patch")
    if not isinstance(patch, dict):
        raise CliError("bad_param", "patch 必须是对象。", hint="{title?,trigger?,pinned?,note?}")
    unknown = [key for key in patch if key not in ("title", "trigger", "pinned", "note")]
    if unknown:
        raise CliError(
            "bad_param",
            f"patch 里有未知字段：{', '.join(unknown)}",
            hint="只支持 title / trigger / pinned / note。",
        )

    state = state_dir()
    settings, _settings_file = load_settings(state)
    md_path = _target_style_md(name, state, settings)

    changed: list[str] = []
    with libs._lib_lock(md_path.parent):
        raw = md_path.read_bytes()
        has_bom = raw.startswith(_BOM)
        text = raw[len(_BOM):].decode("utf-8", errors="replace") if has_bom else raw.decode("utf-8", errors="replace")
        newline = "\r\n" if "\r\n" in text else "\n"
        lines = text.split(newline)

        if "title" in patch:
            title = _one_line(patch.get("title"))
            if title:
                _apply_title(lines, f"# {title}")
                changed.append("title")

        if "trigger" in patch:
            trigger = _one_line(patch.get("trigger"))
            _replace_or_insert_header(lines, _TRIGGER_LINE_RE, f"- **触发词**：{trigger}")
            changed.append("trigger")

        if "pinned" in patch:
            flag = truthy(patch.get("pinned"))
            _replace_or_insert_header(lines, _PIN_LINE_RE, "- **置顶**：" + ("是" if flag else "否"))
            changed.append("pinned")

        if "note" in patch:
            _apply_note(lines, f"- **备注**：{_one_line(patch.get('note'))}")
            changed.append("note")

        new_text = newline.join(lines)
        if new_text != text:
            data = new_text.encode("utf-8")
            if has_bom:
                data = _BOM + data
            libs._backup(md_path)
            libs._atomic_write_bytes(md_path, data)

    return {"file": name, "changed": changed}

def _external_style_dirs(vault: Path | None, state: Path):
    if vault is None:
        return
    for lib in libs.load_registry(registry_path(state), vault):
        if (not isinstance(lib, dict) or lib.get('enabled') is False or
                lib.get('type') != 'style-md' or not lib.get('path')):
            continue
        root = Path(lib['path']).resolve()
        images = root / 'images'
        if (not root.is_relative_to(vault.resolve()) and images.is_dir()
                and images.resolve() == images):
            yield images

def _gallery_dirs(vault: Path | None, state: Path) -> list[Path]:
    dirs: list[Path] = []
    if vault is not None:
        registered = set()
        for lib in libs.load_registry(registry_path(state), vault):
            if not isinstance(lib, dict) or not lib.get('path'):
                continue
            root = Path(lib['path']).resolve()
            images = root / 'images'
            registered.add(images)
            if lib.get('enabled') is False or lib.get('type') != 'style-md':
                continue
            if images.is_dir() and images.resolve() == images:
                dirs.append(images)
        # 注册表没覆盖到的旧库目录也扫（vault/libraries/*/images）
        for images in sorted((Path(vault) / "libraries").glob("*/images")):
            if images.is_dir() and images.resolve() == images and images not in registered:
                dirs.append(images)
    uploads = Path(state) / "uploads"
    if uploads.is_dir():
        dirs.append(uploads)
    return dirs

def _file_url(raw: str, token: str) -> str:
    url = "/api/intake/file?path=" + quote(raw, safe="")
    if token:
        url += "&t=" + quote(token, safe="")
    return url

def gallery(limit=100, offset=0, token="", *, locate=None) -> dict:
    """`{items:[{path,url,...}], total}`：vault 各库 images/ + `<state>/uploads`。"""
    state = state_dir()
    settings, _settings_file = load_settings(state)
    vault = vault_or_none(None, settings)
    token = token or _api._DEFAULT_TOKEN

    entries: list[dict] = []
    seen: set[str] = set()
    uploads_dir = Path(state) / "uploads"
    for directory in _gallery_dirs(vault, state):
        is_upload = directory == uploads_dir
        external = not is_upload and vault is not None and not directory.is_relative_to(vault.resolve())
        root = directory if is_upload or external else Path(vault)
        try:
            files = [
                p for p in directory.iterdir()
                if p.is_file() and p.suffix.lower().lstrip(".") in IMAGE_TYPES
            ]
        except OSError:
            continue
        scope = resources.index_scope(root)
        for path in files:
            if path.resolve() != path:
                continue
            relative = path.relative_to(root).as_posix()
            if external:
                relative = _STYLE_IMAGE + scope + '/' + relative
            key = os.path.normcase(str(path))
            if key in seen:
                continue
            seen.add(key)
            try:
                stat = path.stat()
                size, mtime = int(stat.st_size), float(stat.st_mtime)
            except OSError:
                size, mtime = 0, 0.0
            try:
                rel_from_vault = path.relative_to(Path(vault)).as_posix() if vault is not None else None
            except ValueError:
                rel_from_vault = None
            entries.append({
                "path": relative,
                "name": path.name,
                "url": _file_url(relative, token),
                "kind": "upload" if is_upload else "vault",
                "size": size,
                "mtime": mtime,
                "vault_path": rel_from_vault,
                "scope": scope,
            })

    if locate:
        entries = [r for r in entries if (r['kind'], r['scope'], r['path']) == locate]
    entries.sort(key=lambda item: (item["mtime"], item["name"]), reverse=True)
    total = len(entries)
    start = max(0, int_value(offset, 0))
    count = max(1, int_value(limit, 100))
    return {"items": entries[start:start + count], "total": total}

def file(path) -> tuple:
    """HTTP GET /file：白名单根内的图片 → `(200, headers, bytes)`。"""
    raw = str(path or "").strip()
    if not raw:
        raise CliError("bad_param", "缺少 path。", hint="path 来自 /api/intake/gallery 的 items[].path。")
    state = state_dir()
    settings, _settings_file = load_settings(state)
    vault = vault_or_none(None, settings)
    resolved = resolve_allowed_path(raw, state, vault)
    ext = resolved.suffix.lower().lstrip(".")
    ctype = IMAGE_TYPES.get(ext)
    if ctype is None:
        raise CliError("bad_param", f"不是可预览的图片：.{ext}", hint="支持 png / jpg / jpeg / webp / gif / bmp。")
    return 200, {"Content-Type": ctype, "Cache-Control": "max-age=86400"}, _read_limited(resolved)
