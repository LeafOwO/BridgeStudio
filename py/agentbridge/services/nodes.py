"""内置 ComfyUI 节点包：list / info / install / uninstall / status。

包本体在 `plugins/comfy_nodes/packages/<id>/files/`；安装时整目录复制到
`<comfy_dir>/custom_nodes/<source_dir>`，并写 `.agent-bridge.json` 标记，
卸载只删带标记的目录（不碰别人的插件）。
"""

from __future__ import annotations

import json
import ntpath
import shutil
import stat
from pathlib import Path, PureWindowsPath

from .. import config, pathsafe, registry
from ..comfy import ComfyClient
from ..output import CliError, E_BAD_PARAM, E_NOT_FOUND, emit_ok

MARKER = ".agent-bridge.json"


E_PKG_NOT_FOUND = "node_package_not_found"
E_NOT_INSTALLED = "node_not_installed"


def packages_dir() -> Path:
    return Path(config.load()["_root"]) / "plugins" / "comfy_nodes" / "packages"


def list_packages() -> list[dict]:
    base = packages_dir()
    if not base.exists():
        return []
    out = []
    for d in sorted(base.iterdir()):
        meta_file = d / "package.json"
        if not d.is_dir() or not meta_file.exists():
            continue
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        meta["_dir"] = str(d)
        out.append(meta)
    return out


def get_package(pid: str) -> tuple[Path, dict]:
    for meta in list_packages():
        if meta.get("id") == pid:
            return Path(meta["_dir"]), meta
    raise CliError(E_PKG_NOT_FOUND, f"no node package {pid}", data={"available": [m["id"] for m in list_packages()]})


def custom_nodes_dir() -> Path:
    base = config.path("comfy_dir")
    if not base:
        raise CliError(
            "comfy_dir_missing",
            "没有配置 comfy_dir，找不到 custom_nodes",
            hint="在 config.json 填 ComfyUI 代码目录（main.py 那层），或用 --target 直接指定 custom_nodes。",
        )
    target = base / "custom_nodes"
    if not target.exists():
        raise CliError(E_NOT_FOUND, f"custom_nodes 目录不存在：{target}")
    return target


def _resolve_target(target: str | None) -> Path:
    return Path(target).expanduser().resolve() if target else custom_nodes_dir().resolve()


def _reserved_name(name: str) -> bool:
    if hasattr(ntpath, 'isreserved'):
        return ntpath.isreserved(name)
    return PureWindowsPath(name).is_reserved()  # Python 3.10–3.12


def _linked(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
    )


def _destination(root: Path, meta: dict) -> Path:
    # 包只管理 custom_nodes 下的一个直接子目录，不能命名根目录或借链接指向别处。
    name = meta.get('source_dir', f"agent_{meta['id']}")
    if (not isinstance(name, str) or not name or name in ('.', '..')
            or name.endswith((' ', '.')) or any(c in name for c in '/\\:<>"|?*')
            or any(ord(c) < 32 for c in name) or _reserved_name(name)):
        raise CliError(E_BAD_PARAM, '节点包目录必须是单个有效的目录名')
    dst = root / name
    if (_linked(dst) or not pathsafe.is_within(root, dst) or dst.resolve() != dst
            or dst.resolve().parent != root or (dst.exists() and not dst.is_dir())):
        raise CliError(E_BAD_PARAM, '目标不是 custom_nodes 内的普通子目录')
    return dst


def _managed(dst: Path, pid: str) -> bool:
    marker = dst / MARKER
    try:
        if _linked(marker) or not marker.is_file():
            return False
        data = json.loads(marker.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get('package') == pid


def install(pid: str, force: bool = False, target: str | None = None) -> dict:
    src_dir, meta = get_package(pid)
    files = src_dir / "files"
    if not files.exists():
        raise CliError(E_NOT_FOUND, f"节点包 {pid} 缺少 files/ 目录，先用 tools/pack_nodes.py 打包")

    root = _resolve_target(target)
    dst = _destination(root, meta)
    if _linked(files) or not files.is_dir() or any(_linked(p) for p in files.rglob('*')):
        raise CliError(E_BAD_PARAM, '节点包内容不能包含链接或联接点')

    existed = dst.exists()
    if existed and not _managed(dst, pid):
        # 不是本工具装的目录，哪怕 --force 也不删（可能是别人的插件）
        raise CliError(
            "not_managed",
            f"目标目录已存在且不是本工具安装的：{dst}",
            hint="先确认里面没有你要保留的东西，手动删掉或改 --target。",
        )
    if existed and not force:
        raise CliError(
            "already_installed",
            f"目标已存在：{dst}",
            hint="想覆盖就加 --force；想清干净先用 `nodes uninstall`。",
        )
    if existed:
        shutil.rmtree(dst)

    shutil.copytree(files, dst)

    registry.atomic_write_json(dst / MARKER, {
        'package': pid, 'version': meta.get('version'), 'name': meta.get('name'),
    })

    return {
        "package": pid,
        "installed_to": str(dst),
        "overwritten": existed,
        "files": sum(1 for _ in dst.rglob("*") if _.is_file()),
        "data_note": meta.get("data_note", ""),
        "next": "重启 ComfyUI 后才生效，然后用 `comfyctl nodes status` 确认加载。",
    }


def uninstall(pid: str, target: str | None = None) -> dict:
    _src, meta = get_package(pid)
    root = _resolve_target(target)
    dst = _destination(root, meta)

    if not dst.exists():
        raise CliError(E_NOT_INSTALLED, f"没有安装：{dst}")
    if not _managed(dst, pid):
        raise CliError(
            "not_managed",
            f"{dst} 缺少匹配的 {MARKER} 安装标记，拒绝删除",
            hint="请核对包 ID、安装目录与标记文件。",
        )

    shutil.rmtree(dst)
    return {"package": pid, "removed": str(dst), "next": "重启 ComfyUI 生效。"}


def status(pid: str | None = None) -> list[dict]:
    """检查每个包装没装、节点有没有出现在 /object_info 里。"""
    metas = list_packages()
    if pid:
        metas = [m for m in metas if m.get("id") == pid]
        if not metas:
            raise CliError(E_PKG_NOT_FOUND, f"没有名为 {pid} 的节点包")

    try:
        root = custom_nodes_dir()
    except CliError:
        root = None

    client = ComfyClient(timeout=6)
    online = client.alive()
    info: dict = {}
    if online:
        try:
            wanted = [c for m in metas for c in (m.get("node_classes") or [])]
            info = client.object_info_for(wanted) if wanted else {}
        except Exception:
            info = {}

    out = []
    for meta in metas:
        src_dir = Path(meta["_dir"])
        dst = _destination(root.resolve(), meta) if root else None
        installed = bool(dst and dst.exists())
        classes = meta.get("node_classes") or []
        loaded = [c for c in classes if c in info] if info else []
        out.append(
            {
                "id": meta["id"],
                "name": meta.get("name"),
                "version": meta.get("version"),
                "installed": installed,
                "installed_to": str(dst) if installed else None,
                "managed": bool(dst and installed and _managed(dst, meta["id"])),
                "node_classes": classes,
                "loaded_nodes": loaded,
                "loaded": bool(classes) and len(loaded) == len(classes),
                "has_source": (src_dir / "files").exists(),
                "data_note": meta.get("data_note", ""),
                "comfy_online": online,
            }
        )
    return out


# ---------------- CLI ----------------

def register(sub, root):
    p = sub.add_parser("nodes", help="内置 ComfyUI 节点包：list / info / install / uninstall / status")
    sp = p.add_subparsers(dest="nodes_action", required=True)

    a = sp.add_parser("list", help="列出内置节点包")
    a.set_defaults(handler=run_list)

    b = sp.add_parser("info", help="包详情和安装说明")
    b.add_argument("id")
    b.set_defaults(handler=run_info)

    c = sp.add_parser("install", help="装进 ComfyUI 的 custom_nodes")
    c.add_argument("id")
    c.add_argument("--force", action="store_true", help="目标已存在时覆盖")
    c.add_argument("--target", help="自定义 custom_nodes 路径（默认从 comfy_dir 派生）")
    c.set_defaults(handler=run_install)

    d = sp.add_parser("uninstall", help="卸载（只删带本工具标记的目录）")
    d.add_argument("id")
    d.add_argument("--target")
    d.set_defaults(handler=run_uninstall)

    e = sp.add_parser("status", help="检查装没装、节点有没有真的加载")
    e.add_argument("id", nargs="?")
    e.set_defaults(handler=run_status)


def _human_status(items: list[dict]) -> str:
    lines = []
    for i in items:
        mark = "✓" if i["loaded"] else ("◐" if i["installed"] else "·")
        state = "" if i["loaded"] else ("已装·未加载" if i["installed"] else "")
        lines.append(f"{mark} {i['id']:<22} v{i.get('version','')}  {state}")
        if i["installed"] and not i["managed"]:
            lines.append("  （目录存在但不是本工具装的，卸载会被拒绝）")
        if i["data_note"]:
            lines.append(f"  {i['data_note']}")
    if items and not items[0].get("comfy_online"):
        lines.append("\nComfyUI 没在跑，看不到节点加载状态")
    return "\n".join(lines) or "（没有节点包）"


def run_list(args) -> int:
    metas = list_packages()
    human = "\n".join(
        f"{m['id']:<22} v{m.get('version',''):<8} {len(m.get('node_classes') or [])} nodes  {m.get('name')}"
        for m in metas
    ) or "(no node packages)"
    emit_ok({"count": len(metas), "packages": metas}, human=human, as_json=not args.human)
    return 0


def run_info(args) -> int:
    d, meta = get_package(args.id)
    doc = d / "install.md"
    out = dict(meta)
    out["install_doc"] = doc.read_text(encoding="utf-8") if doc.exists() else ""
    human = f"{meta['id']} · {meta.get('name')} v{meta.get('version')}\n\n{out['install_doc']}"
    emit_ok(out, human=human.strip(), as_json=not args.human)
    return 0


def run_install(args) -> int:
    res = install(args.id, force=args.force, target=args.target)
    human = f"已安装 {res['package']} → {res['installed_to']}（{res['files']} 个文件）"
    if res.get("data_note"):
        human += f"\n: {res['data_note']}"
    human += f"\n{res['next']}"
    emit_ok(res, human=human, as_json=not args.human)
    return 0


def run_uninstall(args) -> int:
    res = uninstall(args.id, target=args.target)
    emit_ok(res, human=f"uninstalled → {res['removed']}\n{res['next']}", as_json=not args.human)
    return 0


def run_status(args) -> int:
    items = status(args.id)
    emit_ok({"node_packages": items}, human=_human_status(items), as_json=not args.human)
    return 0
