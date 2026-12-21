"""图库：列表 / 最新 / 详情 / 收藏 / 回收站。

所有按路径操作的命令都只允许 ComfyUI **输出目录内**的文件（`pathsafe` 校验），
避免 `gallery rm` 变成"移动任意磁盘文件"。收藏用集合存 `.state/fav.json`。
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path

from .. import config, pathsafe
from ..output import CliError, E_NOT_FOUND, E_PATH_DENIED, emit_ok

IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
VIDEO_EXT = {".mp4", ".webm", ".mkv", ".mov"}
MEDIA_EXT = IMG_EXT | VIDEO_EXT


def register(sub, root):
    p = sub.add_parser("gallery", help="图库：list / latest / info / fav / unfav / rm / trash")
    sp = p.add_subparsers(dest="gallery_action", required=True)

    a = sp.add_parser("list", help="列出图片（新→旧）")
    a.add_argument("--limit", type=int, default=20)
    a.add_argument("--offset", type=int, default=0)
    a.add_argument("--fav", action="store_true", help="只看收藏")
    a.add_argument("--grep", help="按文件名过滤")
    a.set_defaults(handler=run_list)

    b = sp.add_parser("latest", help="取最新 N 张")
    b.add_argument("--n", type=int, default=1)
    b.set_defaults(handler=run_latest)

    c = sp.add_parser("info", help="图片详情（尺寸 / 字节 / 时间 / 是否收藏）")
    c.add_argument("path")
    c.set_defaults(handler=run_info)

    for name, fn, hlp in (("fav", run_fav, "加入收藏"), ("unfav", run_unfav, "取消收藏")):
        d = sp.add_parser(name, help=hlp)
        d.add_argument("path")
        d.set_defaults(handler=fn)

    e = sp.add_parser("rm", help="移到回收站（不真删）")
    e.add_argument("path")
    e.add_argument("--dry-run", action="store_true", help="只打印会移动到哪里，不动文件")
    e.set_defaults(handler=run_rm)

    t = sp.add_parser("trash", help="回收站：list / restore / purge")
    tsp = t.add_subparsers(dest="trash_action", required=True)
    tl = tsp.add_parser("list", help="列出回收站里的文件")
    tl.set_defaults(handler=run_trash_list)
    tr = tsp.add_parser("restore", help="把文件挪回输出目录")
    tr.add_argument("name")
    tr.set_defaults(handler=run_trash_restore)
    tp = tsp.add_parser("purge", help="清空回收站")
    tp.add_argument("--yes", action="store_true", help="确认删除")
    tp.set_defaults(handler=run_trash_purge)


# ---------- internal ----------

def _img_root() -> Path:
    d = config.output_dir()
    if not d.exists():
        raise CliError(E_NOT_FOUND, f"输出目录不存在：{d}", hint="检查 config.json 的 output_dir，或先让 ComfyUI 出图。")
    return d


def _fav_file() -> Path:
    return config.state_dir() / "fav.json"


def load_fav() -> set[str]:
    f = _fav_file()
    if not f.exists():
        return set()
    try:
        return {str(x) for x in json.loads(f.read_text(encoding="utf-8"))}
    except Exception:
        return set()


def save_fav(items: set[str]) -> None:
    f = _fav_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    import os
    import tempfile

    fd, tmp_name = tempfile.mkstemp(prefix=f".{f.stem}-", suffix=".tmp", dir=str(f.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(sorted(items), ensure_ascii=False, indent=2))
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp, f)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def png_size(p: Path) -> tuple[int | None, int | None]:
    try:
        with p.open("rb") as fh:
            head = fh.read(24)
        if head[:8] != b"\x89PNG\r\n\x1a\n":
            return None, None
        return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    except Exception:
        return None, None


def _item(p: Path, root: Path, fav: set[str]) -> dict:
    rel = p.relative_to(root)
    sub = str(rel.parent).replace("\\", "/")
    if sub == ".":
        sub = ""
    st = p.stat()
    from urllib.parse import urlencode

    qs = urlencode({"filename": p.name, "subfolder": sub, "type": "output"})
    w, h = png_size(p)
    return {
        "path": str(p),
        "filename": p.name,
        "kind": "video" if p.suffix.lower() in VIDEO_EXT else "image",
        "subfolder": sub,
        "size": st.st_size,
        "mtime": int(st.st_mtime),
        "w": w,
        "h": h,
        "fav": str(p) in fav,
        "url": f"{config.load()['comfy_url'].rstrip('/')}/view?{qs}",
    }


def _scan(root: Path, limit: int, offset: int = 0, grep: str | None = None, fav_only: bool = False) -> list[dict]:
    files = [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in MEDIA_EXT]
    if grep:
        g = grep.lower()
        files = [p for p in files if g in p.name.lower()]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    fav = load_fav()
    if fav_only:
        files = [p for p in files if str(p) in fav]
    files = files[offset : offset + limit]
    return [_item(p, root, fav) for p in files]


def _resolve(raw: str) -> Path:
    """只接受输出目录内的图片；越界抛 path_denied。

    这里**不要求输出目录已存在** —— 目录不存在时任何相对路径都不可能落在里面，
    仍然应该报 path_denied，而不是"目录不存在"。
    """
    root = config.output_dir()
    target = pathsafe.resolve_within(root, raw)
    if target is None:
        raise CliError(
            E_PATH_DENIED,
            f"拒绝操作输出目录之外的文件：{raw}",
            hint=f"只允许 {root} 内的文件。",
        )
    if not target.exists():
        raise CliError(E_NOT_FOUND, f"文件不存在：{target}")
    return target


# ---------- commands ----------

def run_list(args) -> int:
    root = _img_root()
    items = _scan(root, max(1, args.limit), max(0, args.offset), args.grep, args.fav)

    def line(i: dict) -> str:
        size = f"{i['w']}x{i['h']}" if i.get("w") else (i.get("kind") or "")
        return f"{'★' if i['fav'] else ' '} {i['filename']}  {size}"

    human = "\n".join(line(i) for i in items) or "（空）"
    emit_ok({"count": len(items), "items": items, "root": str(root)}, human=human, as_json=not args.human)
    return 0


def run_latest(args) -> int:
    items = _scan(_img_root(), max(1, args.n))
    emit_ok({"count": len(items), "items": items}, human="\n".join(i["path"] for i in items), as_json=not args.human)
    return 0


def run_info(args) -> int:
    p = _resolve(args.path)
    d = _item(p, _img_root(), load_fav())
    human = f"{d['filename']}\n{d['w']}x{d['h']}  {d['size']/1024:.0f} KB  {time.strftime('%Y-%m-%d %H:%M', time.localtime(d['mtime']))}\n{d['path']}"
    emit_ok(d, human=human, as_json=not args.human)
    return 0


_favorites_lock = threading.Lock()


def set_favorite(raw, enabled):
    path = _resolve(raw)
    if not path.is_file() or path.suffix.lower() not in MEDIA_EXT:
        raise CliError('bad_param', '请选择输出目录内的媒体文件')
    with _favorites_lock:
        items = load_fav()
        (items.add if enabled else items.discard)(str(path))
        save_fav(items)
    return {'fav': enabled, 'path': str(path)}


def run_fav(args) -> int:
    data = set_favorite(args.path, True)
    emit_ok(data, human='已收藏 ' + Path(data['path']).name, as_json=not args.human)
    return 0


def run_unfav(args) -> int:
    data = set_favorite(args.path, False)
    emit_ok(data, human='已取消收藏 ' + Path(data['path']).name, as_json=not args.human)
    return 0


def _trash_dir() -> Path:
    return config.state_dir("trash")


def run_rm(args) -> int:
    p = _resolve(args.path)
    root = config.output_dir()
    try:
        if (not p.is_file() or p.suffix.lower() not in MEDIA_EXT
                or os.path.normcase(str(p.resolve())) == os.path.normcase(str(root.resolve()))
                or not pathsafe.is_within(root, p)):
            raise CliError('bad_param', '只允许移入回收站输出目录内的真实媒体文件')
    except OSError:
        raise CliError('bad_param', '只允许移入回收站输出目录内的真实媒体文件') from None
    trash = _trash_dir()
    dest = trash / p.name
    if dest.exists():
        dest = trash / f"{p.stem}_{int(time.time())}{p.suffix}"
    if getattr(args, "dry_run", False):
        emit_ok({"dry_run": True, "from": str(p), "trash": str(dest)},
                human=f"[dry-run] 会移动到：{dest}", as_json=not args.human)
        return 0
    shutil.move(str(p), str(dest))
    emit_ok(
        {"removed": str(p), "trash": str(dest)},
        human=f"已移到回收站：{dest}",
        as_json=not args.human,
    )
    return 0


def run_trash_list(args) -> int:
    trash = _trash_dir()
    files = sorted(trash.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True) if trash.exists() else []
    items = [
        {"name": p.name, "size": p.stat().st_size, "mtime": int(p.stat().st_mtime)}
        for p in files
        if p.is_file()
    ]
    human = "\n".join(f"{i['name']}  {i['size']/1024:.0f} KB" for i in items) or "（回收站是空的）"
    emit_ok({"count": len(items), "items": items, "root": str(trash)}, human=human, as_json=not args.human)
    return 0


def run_trash_restore(args) -> int:
    trash = _trash_dir()
    src = pathsafe.resolve_within(trash, args.name)
    if src is None or not src.is_file():
        raise CliError(E_NOT_FOUND, f"回收站里没有 {args.name}")
    root = _img_root()
    dest = root / src.name
    if dest.exists():
        dest = root / f"{src.stem}_{int(time.time())}{src.suffix}"
    shutil.move(str(src), str(dest))
    emit_ok({"restored": str(dest)}, human=f"已恢复：{dest}", as_json=not args.human)
    return 0


def run_trash_purge(args) -> int:
    if not args.yes:
        raise CliError("bad_param", "清空回收站需要 --yes 确认")
    trash = _trash_dir()
    removed = 0
    if trash.exists():
        for p in trash.glob("*"):
            if p.is_file():
                p.unlink(missing_ok=True)
                removed += 1
    emit_ok({"removed": removed}, human=f"已清空回收站（{removed} 个文件）", as_json=not args.human)
    return 0


def recent(limit: int = 12) -> dict:
    """能力用：最近输出，去掉本机绝对路径。"""
    items = _scan(_img_root(), max(1, int(limit)))
    rows = []
    for it in items:
        rows.append({k: it.get(k) for k in
                     ("filename", "subfolder", "kind", "size", "mtime", "w", "h", "fav", "url")})
    return {"items": rows}
