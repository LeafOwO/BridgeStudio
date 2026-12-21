"""Read-only prompt-source scanner for the extractor.

Scans configured directories for prompt-library files. It never imports or writes;
the UI lists candidates and the user chooses one to import.
"""
from __future__ import annotations

import os
import stat
import time
from pathlib import Path

__all__ = ["scan_prompt_sources", "PROMPT_EXTS"]

PROMPT_EXTS = {".json", ".jsonl", ".ndjson", ".txt", ".html"}
SKIP_DIRS = {
    "backups", "images", ".git", "__pycache__", "node_modules", "dist",
    "venv", ".venv", "models", "output", "temp", "tmp",
}
SKIP_FILES = {
    "library.json", "entries.jsonl", "slots.json", "settings.json",
    "index.json", "registry.json", "favorites.json", "submissions.jsonl",
    "imports.jsonl", "manifest.json", "config.json", "package.json",
}


def _expand(raw: str) -> Path:
    text = os.path.expandvars(os.path.expanduser(str(raw).strip()))
    return Path(text)


def _link_like(info) -> bool:
    return bool(stat.S_ISLNK(getattr(info, "st_mode", 0))
                or (getattr(info, "st_file_attributes", 0) & 0x400))


def _is_link_path(path: Path) -> bool:
    try:
        return _link_like(path.lstat())
    except OSError:
        return True


def scan_prompt_sources(dirs, *, max_files: int = 500, max_depth: int = 4,
                        max_dirs: int = 2000, max_seconds: float = 5.0) -> dict:
    """Return candidate prompt files under `dirs`.

    `dirs` may be a list/tuple or a string separated by newlines/semicolons.
    Only file metadata is read; no file body is parsed.
    """
    if isinstance(dirs, str):
        raw_dirs = [p for p in dirs.replace(";", "\n").splitlines() if p.strip()]
    else:
        raw_dirs = [str(p) for p in (dirs or []) if str(p).strip()]
    seen_dirs = []
    for raw in raw_dirs:
        path = _expand(raw)
        if not path.is_absolute():
            path = Path.cwd() / path
        resolved = Path(os.path.realpath(str(path)))
        if resolved not in seen_dirs:
            seen_dirs.append(resolved)

    status = []
    files = []
    seen_files = set()
    truncated = False
    deadline = time.monotonic() + max(0.1, float(max_seconds))
    visited_dirs = 0

    for root in seen_dirs:
        item = {"path": str(root), "exists": root.is_dir(), "files": 0}
        if not root.is_dir() or _is_link_path(root):
            item["error"] = "目录不存在"
            status.append(item)
            continue
        root_depth = len(root.parts)
        try:
            for current, dirnames, filenames in os.walk(root, followlinks=False):
                if (truncated or visited_dirs >= max_dirs or time.monotonic() >= deadline):
                    truncated = True
                    break
                visited_dirs += 1
                cur = Path(current)
                depth = len(cur.parts) - root_depth
                if depth >= max_depth:
                    dirnames[:] = []
                dirnames[:] = sorted(
                    d for d in dirnames
                    if d.lower() not in SKIP_DIRS and not d.startswith((".", "_"))
                    and not _is_link_path(cur / d)
                )
                for name in sorted(filenames):
                    if truncated or time.monotonic() >= deadline:
                        truncated = True
                        break
                    ext = Path(name).suffix.lower()
                    if ext not in PROMPT_EXTS or name.lower() in SKIP_FILES:
                        continue
                    if name.startswith(".") or "backup" in name.lower() or "备份" in name:
                        continue
                    fp = cur / name
                    try:
                        st = fp.lstat()
                    except OSError:
                        continue
                    if not stat.S_ISREG(st.st_mode) or _link_like(st):
                        continue
                    try:
                        resolved = Path(os.path.realpath(str(fp)))
                    except OSError:
                        continue
                    if resolved in seen_files:
                        continue
                    seen_files.add(resolved)
                    files.append({
                        "path": str(fp),
                        "name": name,
                        "dir": str(root),
                        "kind": ext.lstrip("."),
                        "size": int(st.st_size),
                        "mtime": float(st.st_mtime),
                    })
                    item["files"] += 1
                    if len(files) >= max_files:
                        truncated = True
                        break
                if truncated:
                    break
        except OSError as exc:
            item["error"] = f"{type(exc).__name__}: {exc}"
        status.append(item)
        if truncated:
            break

    files.sort(key=lambda row: (-float(row["mtime"]), row["path"].lower()))
    return {"dirs": status, "files": files, "truncated": truncated}
