"""插件元数据清理和面板目录视图。"""
from __future__ import annotations

import re
import urllib.parse
from pathlib import Path

from . import permissions

_CONTROLS = re.compile(r"[\x00-\x1f\x7f]")


def _clean_text(value, limit, fallback="", *, scrub=False):
    if not isinstance(value, str):
        return fallback
    text = _CONTROLS.sub("", " ".join(value.split())).strip()
    if scrub:
        text = _scrub_paths(text)
    if limit and len(text) > limit:
        text = text[:limit]
    return text


def _short_text(value, limit=80):
    return _ellipsize(_clean_text(value, 0, scrub=True), limit)


def _ellipsize(text, limit):
    if limit and len(text) > limit:
        text = text[:max(0, limit - 1)] + "\u2026"
    return text


_PROTECT_URL = re.compile(r"https?://[^\s\"']+")
_PATH_PATTERNS = (
    re.compile(r"(?i)file://[^\s\"']*"),
    re.compile(r"(?i)(?<![A-Za-z0-9_])[a-z]:[\\/][^\s\"']*"),
    re.compile(r"\\\\[^\s\"']+"),
    re.compile(r"\\(?!\\)[^\s\"']+"),
    re.compile(r"(?<![A-Za-z0-9_:/])/(?![/])[^\s\"']+"),
)


def _scrub_paths(text):
    if not isinstance(text, str):
        return ""
    if "/" not in text and "\\" not in text:
        return text
    saved = []

    def stash(match):
        saved.append(match.group(0))
        return "\x00URL%d\x00" % (len(saved) - 1)

    out = _PROTECT_URL.sub(stash, text)
    for pattern in _PATH_PATTERNS:
        out = pattern.sub("<路径>", out)
    for index, url in enumerate(saved):
        out = out.replace("\x00URL%d\x00" % index, url)
    return out


def _safe_homepage(raw):
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text or len(text) > 300:
        return ""
    if re.search(r"[\x00-\x20\x7f\\<>\"'`]", text):
        return ""
    try:
        parsed = urllib.parse.urlsplit(text)
        _ = parsed.hostname
        _ = parsed.port
    except (ValueError, TypeError, UnicodeError):
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        return ""
    if parsed.username is not None or parsed.password is not None:
        return ""
    return text


def _public_error(text):
    if not isinstance(text, str):
        return "插件加载失败"
    value = re.sub(r"\s+", " ", _scrub_paths(text)).strip()
    return value[:200] if value else "插件加载失败"


def _plugin_group(manifest):
    return "core" if isinstance(manifest, dict) and manifest.get("group") == "core" else "extension"


def _safe_int(value, default=1, lo=0, hi=9999):
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value if lo <= value <= hi else default


def _metadata(pid, manifest):
    name = manifest.get("name")
    if not isinstance(name, str) or not name.strip():
        name = pid
    return {
        "id": pid,
        "name": _short_text(name),
        "version": _clean_text(manifest.get("version"), 32, scrub=True),
        "api": _safe_int(manifest.get("api")),
        "description": _clean_text(manifest.get("description"), 300, scrub=True),
        "group": _plugin_group(manifest),
    }


def _build_summary(loaded, catalog=()):
    rows = {row["id"]: row for row in catalog}
    out = []
    for ctx in loaded:
        row = rows.get(ctx.plugin_id)
        if row is None:
            meta = ctx.manifest if isinstance(ctx.manifest, dict) else {}
            item = _metadata(ctx.plugin_id, meta)
        else:
            item = {key: row[key] for key in ("id", "name", "version", "api", "description", "group")}
        item.update({
            "commands": len(ctx._commands),
            "routes": len(ctx._routes),
            "panels": [dict(p) for p in ctx._panels],
            "hooks": {k: len(v) for k, v in ctx._hooks.items()},
        })
        if ctx._worker is not None:
            item["execution"] = "process"
            item["worker"] = dict(row["worker"]) if row is not None else ctx._worker.status()
        out.append(item)
    return out


def _build_panels(loaded):
    out = []
    for ctx in loaded:
        for panel in ctx._panels:
            out.append({"plugin_id": ctx.plugin_id, **panel})
    out.sort(key=lambda p: (int(p.get("order", 100)), p.get("plugin_id", ""), p.get("id", "")))
    return out


def _dependencies(pid, uses, provided, valid_id, valid_capability):
    """可选的功能提示。忽略无效条目，绝不改变插件激活或能力调用规则。"""
    if not isinstance(uses, list):
        return []
    rows = []
    seen = set()
    for use in uses[:64]:
        if not isinstance(use, dict):
            continue
        provider = use.get("provider")
        if not isinstance(provider, str) or not valid_id(provider) or provider == pid:
            continue
        cap = use.get("capability", "")
        if "capability" in use and (not isinstance(cap, str) or len(cap) > 128 or not valid_capability(cap)):
            continue
        operation = _short_text(use.get("operation"), 80)
        if re.search(r"[\ud800-\udfff]", operation):
            continue
        key = (provider, cap, operation)
        if not operation or key in seen:
            continue
        seen.add(key)
        available = provider in provided and (not cap or cap in provided[provider])
        rows.append(dict(provider=provider, operation=operation, capability=cap, available=available))
    return rows


def build_catalog(directories, loaded, errors, disabled, *, valid_id, valid_capability, read_manifest):
    loaded_map = {ctx.plugin_id: ctx for ctx in loaded}
    provided = {pid: {cap["name"] for cap in ctx._capabilities} for pid, ctx in loaded_map.items()}
    impacts = {pid: [] for pid in loaded_map}
    errs = {}
    for item in errors:
        if isinstance(item, dict) and isinstance(item.get("dir"), str):
            errs[item["dir"]] = item
    out = []
    for pid, directory in sorted(directories.items()):
        ctx = loaded_map.get(pid)
        manifest = None
        manifest_err = ""
        # 已加载插件以当前生效版本为准，包括重载失败时保留的版本。
        if ctx is None:
            try:
                manifest = read_manifest(Path(directory))
            except ValueError:
                manifest_err = "manifest.json 无法读取"
            if manifest is not None:
                mid = manifest.get("id")
                if not isinstance(mid, str) or mid != pid:
                    manifest_err = "插件 id 与目录名不一致"
        err_entry = errs.get(pid)
        kind = err_entry.get("kind") if isinstance(err_entry, dict) else ""
        if pid in disabled and ctx is None:
            status = "disabled"
            fallback = False
            close_failed = False
            error_text = ""
        elif ctx is not None:
            status = "loaded"
            fallback = kind == "reload_fallback"
            close_failed = kind == "close_failed"
            error_text = _public_error(err_entry.get("error")) if fallback or close_failed else ""
        else:
            status = "error"
            fallback = False
            close_failed = False
            if manifest_err:
                error_text = manifest_err
            elif isinstance(err_entry, dict):
                error_text = _public_error(err_entry.get("error"))
            else:
                error_text = "插件尚未加载，请刷新"
        meta = ctx.manifest if ctx is not None else manifest
        if not isinstance(meta, dict):
            meta = {}
        panels = []
        if ctx is not None:
            for p in ctx._panels:
                panels.append({"id": _clean_text(p.get("id"), 64, "", scrub=True),
                               "title": _clean_text(p.get("title"), 40, "", scrub=True)})
        trusted = permissions.is_trusted(pid)
        if ctx is not None:
            perm_info = permissions.summary(ctx.permissions, trusted)
            settings_count = len(ctx.settings_schema or [])
            ui_slots = len(ctx._ui_slots)
            drops = len(ctx._drops)
        else:
            raw_perms = meta.get("permissions")
            perm_info = {"declared": isinstance(raw_perms, dict), "trusted": trusted, "permissions": {}}
            raw_settings = meta.get("settings")
            settings_count = len(raw_settings) if isinstance(raw_settings, list) else 0
            ui_slots = 0
            drops = 0
        item = _metadata(pid, meta)
        item.update({
            "summary": _ellipsize(item["description"], 80),
            "author": _short_text(meta.get("author")),
            "homepage": _safe_homepage(meta.get("homepage")),
            "min_framework_version": _clean_text(meta.get("min_framework_version"), 24, "", scrub=True),
            "execution": "process" if meta.get("execution") == "process" else "inprocess",
            "status": status,
            "enabled": status != "disabled",
            "loaded": ctx is not None,
            "fallback": fallback,
            "close_failed": close_failed,
            "error": error_text,
            "commands": len(ctx._commands) if ctx is not None else 0,
            "routes": len(ctx._routes) if ctx is not None else 0,
            "capabilities": len(ctx._capabilities) if ctx is not None else 0,
            "hooks": sum(len(v) for v in ctx._hooks.values()) if ctx is not None else 0,
            "panels": panels,
            "worker": ctx._worker.status() if ctx is not None and ctx._worker is not None else None,
            "permissions": perm_info,
            "permission_warning": ("" if trusted or perm_info["declared"] else
                                   "未声明 permissions，高风险能力门面按最严格处理"),
            "settings_count": settings_count,
            "ui_slots": ui_slots,
            "drops": drops,
            "impacts": impacts.get(pid, []),
            "dependencies": [],
        })
        if ctx is not None:
            item["dependencies"] = _dependencies(pid, meta.get("uses"), provided, valid_id, valid_capability)
            for dep in item["dependencies"]:
                if dep["available"]:
                    impacts[dep["provider"]].append(dict(plugin=pid, name=item["name"],
                                                         operation=dep["operation"], capability=dep["capability"]))
        out.append(item)
    return out
