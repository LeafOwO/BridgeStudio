"""本地插件包安装与版本回滚（K-21）。

只接受本机管理员上传的 zip，严格安全解包（拒绝路径遍历、符号链接/特殊文件、
重复名、越界/超限/加密条目），校验 manifest 后安装到 plugins/<id>/；
已有非本工具托管的插件（预装/内置）一律拒绝覆盖。旧版本归档到
`.state/plugin_backups/<id>/`，可按记录回滚。
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import stat
import tempfile
import time
import uuid
import zipfile
from pathlib import Path

from . import __version__, config, permissions, plugin_settings
from .output import CliError

MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_FILES = 2000
MAX_PATH_LEN = 240
_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", re.I)
_BAD_CHARS = re.compile(r'[\x00-\x1f<>:"|?*]')


def _bad(msg: str, hint: str = "") -> CliError:
    return CliError("bad_param", msg, hint=hint)


def _state_root() -> Path:
    # 插件注册表/备份/暂存属于全局插件根，不随当前实例切换（K-21）。
    return config.global_state_dir()


def _registry_path() -> Path:
    return _state_root() / "plugin_registry.json"


def _registry_load() -> dict:
    path = _registry_path()
    if not path.exists():
        return {"packages": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {"packages": {}}
    if not isinstance(data, dict) or not isinstance(data.get("packages"), dict):
        return {"packages": {}}
    return data


def _registry_save(data: dict) -> None:
    path = _registry_path()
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


def _plugins_root() -> Path:
    return Path(config.load()["_root"]) / "plugins"


def _validate_entry(info: zipfile.ZipInfo, names_seen: set[str]) -> str:
    name = info.filename
    if not isinstance(name, str) or not name or "\x00" in name:
        raise _bad("压缩包包含非法文件名")
    if "\\" in name:
        raise _bad(f"压缩包条目路径含反斜杠：{name[:80]}")
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name) or name.startswith("//"):
        raise _bad(f"压缩包条目为绝对路径：{name[:80]}")
    encrypted = bool(info.flag_bits & 0x1)
    if encrypted:
        raise _bad("不支持加密的压缩包条目")
    mode = (info.external_attr >> 16) & 0xFFFF
    file_type = stat.S_IFMT(mode) if mode else 0
    if file_type in (stat.S_IFLNK, stat.S_IFCHR, stat.S_IFBLK, stat.S_IFIFO, stat.S_IFSOCK):
        raise _bad(f"压缩包包含链接或特殊文件：{name[:80]}")
    is_dir = name.endswith("/")
    normalized = name.rstrip("/") if is_dir else name
    if is_dir and file_type not in (0, stat.S_IFDIR):
        raise _bad(f"目录条目类型不合法：{name[:80]}")
    if not is_dir and file_type not in (0, stat.S_IFREG):
        raise _bad(f"条目不是普通文件：{name[:80]}")
    if not normalized:
        raise _bad(f"压缩包条目路径不合法：{name[:80]}")
    parts = normalized.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise _bad(f"压缩包条目路径越界：{name[:80]}")
        if _BAD_CHARS.search(part) or part.endswith((" ", ".")):
            raise _bad(f"压缩包条目含非法字符：{name[:80]}")
        if _RESERVED.match(part):
            raise _bad(f"压缩包条目使用系统保留名：{name[:80]}")
    if len(normalized) > MAX_PATH_LEN:
        raise _bad("压缩包条目路径过长")
    key = normalized.casefold()
    if key in names_seen:
        raise _bad(f"压缩包包含重复条目：{name[:80]}")
    names_seen.add(key)
    if not is_dir and info.file_size > MAX_TOTAL_BYTES:
        raise _bad(f"条目过大：{name[:80]}")
    return normalized


def _extract_zip(data: bytes, staging: Path) -> tuple[str, list[str]]:
    names_seen: set[str] = set()
    skipped = []
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError):
        raise _bad("不是有效的 zip 压缩包") from None
    with zf:
        infos = zf.infolist()
        if not infos:
            raise _bad("压缩包为空")
        if len(infos) > MAX_FILES:
            raise _bad(f"压缩包文件数超过上限 {MAX_FILES}")
        total = sum(max(0, i.file_size) for i in infos)
        if total > MAX_TOTAL_BYTES:
            raise _bad(f"压缩包解压后超过上限 {MAX_TOTAL_BYTES // (1024 * 1024)} MB")
        entries = []
        for info in infos:
            normalized = _validate_entry(info, names_seen)
            entries.append((info, normalized))
        names = {n for _, n in entries}
        # 支持 zip 内多一层顶级目录（且只有一层）
        prefix = ""
        if "manifest.json" not in names:
            tops = {n.split("/", 1)[0] for n in names}
            if len(tops) == 1:
                top = next(iter(tops))
                if f"{top}/manifest.json" in names:
                    prefix = top + "/"
            if not prefix:
                raise _bad("压缩包根目录缺少 manifest.json")
        written = 0
        actual_total = 0
        staging_real = os.path.realpath(str(staging))
        for info, normalized in entries:
            src_name = info.filename
            rel = src_name[len(prefix):] if prefix and src_name.startswith(prefix) else src_name
            if not rel:
                continue
            if src_name.endswith("/"):
                dest = Path(staging_real, rel)
                if not _within(staging_real, dest):
                    raise _bad("压缩包条目越界")
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest = Path(staging_real, rel)
            if not _within(staging_real, dest) or dest.is_symlink():
                raise _bad("压缩包条目越界")
            dest.parent.mkdir(parents=True, exist_ok=True)
            parent_real = os.path.realpath(str(dest.parent))
            if not _within(staging_real, parent_real):
                raise _bad("压缩包条目父目录越界")
            with zf.open(info) as src, open(dest, "wb") as dst:
                while True:
                    chunk = src.read(64 * 1024)
                    if not chunk:
                        break
                    actual_total += len(chunk)
                    if actual_total > MAX_TOTAL_BYTES:
                        raise _bad("压缩包实际解压大小超限")
                    dst.write(chunk)
            written += 1
            if rel.endswith(".py"):
                try:
                    compile(dest.read_bytes().decode("utf-8-sig"), rel, "exec")
                except (SyntaxError, UnicodeDecodeError) as exc:
                    skipped.append(f"{rel}: {type(exc).__name__}")
        if skipped:
            raise _bad("插件包内 Python 文件语法错误：" + "; ".join(skipped[:3]))
        if not (staging_real and (Path(staging_real) / "manifest.json").is_file()):
            raise _bad("压缩包缺少 manifest.json")
    return prefix, [n for _, n in entries]


def _within(root: str, target: Path) -> bool:
    try:
        real = os.path.realpath(str(target))
        return real == root or real.startswith(root + os.sep)
    except (OSError, ValueError):
        return False


def _validate_package_manifest(staging: Path) -> dict:
    manifest_path = staging / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file() or manifest_path.stat().st_size > 64 * 1024:
        raise _bad("manifest.json 不可用")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except Exception:
        raise _bad("manifest.json 不是合法 JSON") from None
    if not isinstance(manifest, dict):
        raise _bad("manifest.json 必须是对象")
    pid = manifest.get("id")
    if not isinstance(pid, str) or not re.match(r"^[a-z0-9][a-z0-9_-]{0,40}\Z", pid):
        raise _bad("manifest.id 不合法（小写字母/数字/下划线/连字符）")
    if manifest_path.parent.name != staging.name:
        pass
    version = manifest.get("version")
    if not isinstance(version, str) or not re.match(r"^\d+\.\d+\.\d+([.-][0-9A-Za-z.-]+)?$", version):
        raise _bad("manifest.version 必须是 major.minor.patch 形式")
    api = manifest.get("api")
    if type(api) is not int or not 1 <= api <= 2:
        raise _bad("manifest.api 必须是 1 或 2")
    minver = manifest.get("min_framework_version")
    if minver is not None:
        if not isinstance(minver, str):
            raise _bad("min_framework_version 必须是字符串")
        from .plugins import _version_tuple
        if _version_tuple(minver) > _version_tuple(__version__):
            raise _bad(f"插件要求框架 >= {minver}，当前 {__version__}")
    mode = manifest.get("execution", "inprocess")
    if mode not in ("inprocess", "process"):
        raise _bad("manifest.execution 只能是 inprocess 或 process")
    entry = manifest.get("entry") or "plugin.py"
    if not isinstance(entry, str) or not entry or entry.startswith(("/", "\\")) or ".." in entry:
        raise _bad("manifest.entry 不合法")
    entry_path = staging / entry
    if entry_path.is_symlink() or not entry_path.is_file() or not _within(os.path.realpath(str(staging)), entry_path):
        raise _bad(f"入口文件不存在：{entry}")
    # 清单扩展字段按宿主规则校验（失败即拒绝安装）
    try:
        permissions.validate_permissions(manifest.get("permissions"))
        plugin_settings.validate_schema(manifest.get("settings"))
    except (permissions.ManifestError, plugin_settings.SettingsSchemaError) as exc:
        raise _bad(f"插件清单校验失败：{exc}") from None
    return manifest


def install_local(data: bytes, *, confirm: bool = False, upgrade: bool = False) -> dict:
    if confirm is not True:
        raise _bad("安装本地插件包需要 confirm: true")
    if not isinstance(data, (bytes, bytearray)):
        raise _bad("缺少压缩包数据")
    if not data or len(data) > MAX_ARCHIVE_BYTES:
        raise _bad(f"压缩包大小必须在 1 字节到 {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB 之间")
    staging_root = _state_root() / "plugin-staging"
    staging_root.mkdir(parents=True, exist_ok=True)
    staging = staging_root / uuid.uuid4().hex[:12]
    staging.mkdir(parents=True, exist_ok=False)
    try:
        _prefix, names = _extract_zip(bytes(data), staging)
        manifest = _validate_package_manifest(staging)
        pid = manifest["id"]
        if permissions.is_trusted(pid):
            raise CliError("forbidden",
                           f"插件 {pid} 是内置插件 id，不能通过本地包安装或替换。",
                           hint="内置插件即使已卸载也保留可信身份，请使用新的插件 id。")
        target = _plugins_root() / pid
        registry = _registry_load()
        managed = registry["packages"].get(pid) if isinstance(registry["packages"].get(pid), dict) else None
        warnings = []
        if manifest.get("permissions") is None:
            warnings.append("未声明 permissions：门面能力按最严格处理（高风险能力会被拒绝）")
        if target.exists():
            if not managed:
                raise CliError("forbidden",
                               f"插件 {pid} 是预装/内置插件或不受本工具托管，拒绝覆盖。",
                               hint="第三方插件请使用新的插件 id。")
            if not upgrade:
                raise CliError("already_exists", f"插件 {pid} 已安装。",
                               hint="升级本地插件包请带 upgrade: true。")
        if not _within(os.path.realpath(str(_plugins_root())), target):
            raise _bad("插件目录越界")
        backup_rel = ""
        version_old = None
        if target.exists():
            version_old = str(managed.get("version") or "")
            backups = _state_root() / "plugin_backups" / pid
            backups.mkdir(parents=True, exist_ok=True)
            bname = f"{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{version_old or 'unknown'}-{uuid.uuid4().hex[:4]}"
            bdir = backups / bname
            from .plugins import _check_tree_no_links
            _check_tree_no_links(target)
            shutil.copytree(target, bdir, symlinks=False)
            backup_rel = str(bdir)
        # 移动到 plugins/<id>；升级时先移走旧目录，失败再还原
        old_swap = None
        if target.exists():
            old_swap = target.with_name(target.name + ".installing-" + uuid.uuid4().hex[:6])
            os.replace(target, old_swap)
        try:
            shutil.move(str(staging), str(target))
        except Exception:
            if old_swap is not None and old_swap.exists() and not target.exists():
                os.replace(old_swap, target)
            raise
        if old_swap is not None:
            shutil.rmtree(old_swap, ignore_errors=True)
        previous = managed.get("previous") if isinstance(managed, dict) and isinstance(managed.get("previous"), list) else []
        if backup_rel:
            previous.append({"version": version_old or "", "backup": backup_rel,
                             "archived_at": time.time()})
        registry["packages"][pid] = {
            "version": manifest["version"],
            "installed_at": time.time(),
            "previous": previous[-3:],
        }
        _registry_save(registry)
        return {"id": pid, "version": manifest["version"], "installed": True,
                "upgraded": bool(backup_rel), "backup": backup_rel, "files": len(names),
                "warnings": warnings}
    except CliError:
        raise
    except OSError as exc:
        raise CliError("plugin_error", f"安装失败：{type(exc).__name__}: {exc}") from None
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def rollback_local(plugin_id: str, *, confirm: bool = False) -> dict:
    if confirm is not True:
        raise _bad("回滚插件需要 confirm: true")
    if not isinstance(plugin_id, str) or not re.match(r"^[a-z0-9][a-z0-9_-]{0,40}\Z", plugin_id):
        raise _bad("插件 ID 不合法")
    registry = _registry_load()
    record = registry["packages"].get(plugin_id)
    if not isinstance(record, dict) or not record.get("previous"):
        raise CliError("not_found", f"插件 {plugin_id} 没有可回滚的历史版本")
    prev = record["previous"][-1]
    backup = Path(str(prev.get("backup") or ""))
    state_root = _state_root().resolve()
    try:
        backup_real = Path(os.path.realpath(str(backup)))
    except (OSError, ValueError):
        raise CliError("not_found", "历史版本备份目录不存在")
    if not backup_real.is_dir() or not (backup_real == state_root or state_root in backup_real.parents):
        raise CliError("not_found", "历史版本备份目录不存在或不在状态目录内")
    target = _plugins_root() / plugin_id
    if not target.exists():
        raise CliError("not_found", f"当前插件目录不存在：{plugin_id}")
    from .plugins import _check_tree_no_links
    if not _within(os.path.realpath(str(_plugins_root())), target):
        raise _bad("插件目录越界")
    _check_tree_no_links(target)
    _check_tree_no_links(backup_real)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    current_backup = _state_root() / "plugin_backups" / plugin_id / f"{stamp}-rollback-{uuid.uuid4().hex[:4]}"
    current_backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(target, current_backup, symlinks=False)
    swap = target.with_name(target.name + ".rolling-" + uuid.uuid4().hex[:6])
    os.replace(target, swap)
    try:
        shutil.copytree(backup_real, target, symlinks=False)
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        os.replace(swap, target)
        raise
    shutil.rmtree(swap, ignore_errors=True)
    previous = list(record.get("previous") or [])
    previous.pop()
    record["version"] = str(prev.get("version") or "")
    record["previous"] = previous
    record["rolled_back_at"] = time.time()
    registry["packages"][plugin_id] = record
    _registry_save(registry)
    return {"id": plugin_id, "version": record["version"], "rolled_back": True,
            "backup": str(current_backup)}


def registry_snapshot() -> dict:
    registry = _registry_load()
    return {"packages": registry.get("packages") or {}}


def discard_install(plugin_id: str) -> dict:
    """撤销刚装入但加载失败的新插件：删除目录与注册记录（仅当无历史版本）。"""
    registry = _registry_load()
    record = registry["packages"].get(plugin_id)
    if not isinstance(record, dict):
        return {"id": plugin_id, "discarded": False}
    if record.get("previous"):
        return {"id": plugin_id, "discarded": False, "reason": "has_previous"}
    target = _plugins_root() / plugin_id
    if target.is_dir():
        shutil.rmtree(target, ignore_errors=True)
    registry["packages"].pop(plugin_id, None)
    _registry_save(registry)
    return {"id": plugin_id, "discarded": True}


def discard_registry_previous(plugin_id: str) -> dict:
    """升级失败已回滚后，清掉刚写入的上一版本记录（避免重复回滚）。"""
    registry = _registry_load()
    record = registry["packages"].get(plugin_id)
    if not isinstance(record, dict):
        return {"id": plugin_id, "cleaned": False}
    prev = list(record.get("previous") or [])
    if prev:
        prev.pop()
        record["previous"] = prev
        registry["packages"][plugin_id] = record
        _registry_save(registry)
    return {"id": plugin_id, "cleaned": True}
