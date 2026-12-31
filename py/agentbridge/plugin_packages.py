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
import zipfile
from contextlib import contextmanager
from pathlib import Path

from . import __version__, config, permissions, plugin_settings, plugins
from .filelock import FileLock, atomic_write_json
from .output import CliError

MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_FILES = 2000
MAX_PATH_LEN = 240
_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", re.I)
_BAD_CHARS = re.compile(r'[\x00-\x1f<>:"|?*]')
_VERSION = re.compile(r"\d+\.\d+\.\d+([.-][0-9A-Za-z.-]+)?")


def _bad(msg: str, hint: str = "") -> CliError:
    return CliError("bad_param", msg, hint=hint)


def _registry_path() -> Path:
    return config.global_state_root() / "plugin_registry.json"


def _registry_load() -> dict:
    try:
        data = json.loads(_registry_path().read_text(encoding="utf-8-sig"))
        packages = data["packages"]
        if not isinstance(packages, dict):
            raise ValueError()
        for pid, record in packages.items():
            if not plugins._PLUGIN_ID.fullmatch(pid) or not _VERSION.fullmatch(record["version"]):
                raise ValueError()
            history = record["previous"]
            if not isinstance(history, list):
                raise ValueError()
            for item in history:
                if not _VERSION.fullmatch(item["version"]) or not isinstance(item["backup"], str) or not item["backup"]:
                    raise ValueError()
        return data
    except FileNotFoundError:
        return {"packages": {}}
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        raise CliError("plugin_error", f"插件登记读取失败：{type(exc).__name__}") from exc


def _registry_save(data: dict) -> None:
    atomic_write_json(_registry_path(), data)


def registry_snapshot() -> dict:
    with plugins._discover_lock:
        return {"packages": _registry_load()["packages"]}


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


def _extract_zip(data: bytes, staging: Path) -> int:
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
        names = {_validate_entry(info, names_seen) for info in infos}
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
        actual_total = 0
        staging_real = os.path.realpath(str(staging))
        for info in infos:
            src_name = info.filename
            rel = src_name[len(prefix):] if prefix and src_name.startswith(prefix) else src_name
            if not rel:
                continue
            dest = Path(staging_real, rel)
            if not _within(staging_real, dest) or dest.is_symlink():
                raise _bad("压缩包条目越界")
            if info.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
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
            if rel.endswith(".py"):
                try:
                    compile(dest.read_bytes().decode("utf-8-sig"), rel, "exec")
                except (SyntaxError, UnicodeDecodeError) as exc:
                    skipped.append(f"{rel}: {type(exc).__name__}")
        if skipped:
            raise _bad("插件包内 Python 文件语法错误：" + "; ".join(skipped[:3]))
        if not (staging_real and (Path(staging_real) / "manifest.json").is_file()):
            raise _bad("压缩包缺少 manifest.json")
    return len(infos)


def _within(root: str, target: Path) -> bool:
    try:
        real = os.path.realpath(str(target))
        return real == root or real.startswith(root + os.sep)
    except (OSError, ValueError):
        return False


def _validate_package_manifest(staging: Path) -> dict:
    try:
        manifest = plugins._manifest_info(staging)
    except ValueError as exc:
        raise _bad(str(exc)) from exc
    pid = manifest.get("id")
    if not isinstance(pid, str) or not plugins._PLUGIN_ID.fullmatch(pid):
        raise _bad("manifest.id 不合法（小写字母/数字/下划线/连字符）")
    version = manifest.get("version")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise _bad("manifest.version 必须是 major.minor.patch 形式")
    api = manifest.get("api")
    if type(api) is not int or not 1 <= api <= plugins.API_VERSION:
        raise _bad("manifest.api 必须是 1 或 2")
    minver = manifest.get("min_framework_version")
    if minver is not None:
        if not isinstance(minver, str):
            raise _bad("min_framework_version 必须是字符串")
        if plugins._version_tuple(minver) > plugins._version_tuple(__version__):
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
        plugins._validate_manifest_ui(manifest, pid)
    except (permissions.ManifestError, plugin_settings.SettingsSchemaError) as exc:
        raise _bad(f"插件清单校验失败：{exc}") from None
    return manifest


def install_local(data: bytes, *, confirm: bool = False, upgrade: bool = False, activate: bool = False) -> dict:
    if confirm is not True:
        raise _bad("安装本地插件包需要 confirm: true")
    if not isinstance(data, (bytes, bytearray)):
        raise _bad("缺少压缩包数据")
    if not data or len(data) > MAX_ARCHIVE_BYTES:
        raise _bad(f"压缩包大小必须在 1 字节到 {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB 之间")
    return _change(activate, data=data, upgrade=upgrade)


def rollback_local(plugin_id: str, *, confirm: bool = False, activate: bool = False) -> dict:
    if confirm is not True:
        raise _bad("回滚插件需要 confirm: true")
    if not isinstance(plugin_id, str) or not plugins._PLUGIN_ID.fullmatch(plugin_id):
        raise _bad("插件 ID 不合法")
    return _change(activate, pid=plugin_id)


@contextmanager
def _registry_change():
    try:
        with FileLock(_registry_path().with_suffix(".lock"), timeout=3, required=True):
            yield _registry_load()
    except (OSError, zipfile.BadZipFile) as exc:
        raise CliError("plugin_error", f"插件包处理失败：{type(exc).__name__}") from exc


def _change(activate, *, data=None, upgrade=False, pid=None):
    with plugins.request_context(None, None), plugins._management(scan=activate), _registry_change() as registry:
        return _stage_package(data, pid, upgrade, activate, registry)


def _stage_package(data, pid, upgrade, activate, registry):
    state, root = plugins._plugins_root_state()
    if state != "ok":
        raise CliError("plugin_error", "插件根目录不可用")
    warnings = []
    incoming = Path(tempfile.mkdtemp(prefix=".install-", dir=root))
    try:
        if pid is None:
            result = {"installed": True, "files": _extract_zip(data, incoming)}
        else:
            history = registry["packages"].get(pid, {}).get("previous")
            if not history:
                raise CliError("not_found", f"插件 {pid} 没有可回滚的历史版本")
            backup = Path(history[-1]["backup"]).resolve()
            folder = config.global_state_root() / "plugin_backups" / pid
            if not backup.is_dir() or backup.parent != folder.resolve():
                raise CliError("not_found", "历史版本备份目录不可用")
            plugins._check_tree_no_links(backup)
            shutil.copytree(backup, incoming, dirs_exist_ok=True)
            result = {"rolled_back": True}
        manifest = _validate_package_manifest(incoming)
        if pid is not None and (manifest["id"] != pid or manifest["version"] != history[-1]["version"]):
            raise _bad("备份清单与登记不一致")
        if manifest.get("permissions") is None:
            warnings.append("未声明 permissions：门面能力按最严格处理（高风险能力会被拒绝）")
        result.update(id=manifest["id"], version=manifest["version"], warnings=warnings)
        _switch(registry, incoming, manifest, result, upgrade, activate)
        return result
    finally:
        if not plugins._remove_tree(incoming):
            warnings.append("leftover_staging")


def _switch(registry, incoming, manifest, result, upgrade, activate):
    pid = manifest["id"]
    if pid == "viewer" or permissions.is_trusted(pid):
        raise CliError("forbidden", f"内置插件 {pid} 不能通过本地包安装或替换。")
    target = incoming.parent / pid
    packages = registry["packages"]
    record = packages.get(pid)
    rollback = result.get("rolled_back", False)
    exists = os.path.lexists(target)
    if exists:
        if not record:
            raise CliError("forbidden", f"插件 {pid} 不受本工具托管，拒绝覆盖。")
        if not rollback and not upgrade:
            raise CliError("already_exists", f"插件 {pid} 已安装。", hint="升级本地插件包请带 upgrade: true。")
        plugins._plugin_dir_path(pid)
        plugins._check_tree_no_links(target)
    elif rollback:
        raise CliError("not_found", f"当前插件目录不存在：{pid}")

    old = None
    if activate:
        old = next((ctx for ctx in plugins.discover() if ctx.plugin_id == pid), None)
    enabled = activate and pid not in plugins._disabled_ids()
    previous = record["previous"] if exists else []
    backup = swap = None
    now = time.time()
    if exists:
        folder = config.global_state_dir("plugin_backups") / pid
        folder.mkdir(exist_ok=True)
        name = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now)) + "-" + incoming.name.removeprefix(".install-")
        backup = folder / plugins._unique_name(folder, name)
        swap = backup if plugins._same_volume(target, folder) else target.with_name(".previous-" + name)
        if not rollback:
            previous = [*previous, {"version": record["version"], "backup": str(backup), "archived_at": now}]
    result["backup"] = str(backup) if backup else ""
    if rollback:
        new = dict(record, version=manifest["version"], previous=previous[:-1], rolled_back_at=now)
    else:
        result["upgraded"] = exists
        new = dict(version=manifest["version"], installed_at=now, previous=previous[-3:])

    # 在正式位置试载。登记写入及候选准备成功后才替换活动上下文。
    moved_old = moved_new = saved = False
    candidate = None
    try:
        if exists:
            if swap != backup:
                shutil.copytree(target, backup)
                if plugins._tree_digest(target) != plugins._tree_digest(backup):
                    raise CliError("plugin_error", "跨卷备份校验失败")
            os.replace(target, swap)
            moved_old = True
        os.replace(incoming, target)
        moved_new = True
        if enabled:
            candidate, error = plugins._activate_context(target, manifest=manifest, publish=False)
            if candidate is None:
                raise CliError("plugin_error", "插件加载失败：" + plugins._public_error(error["error"]))
        _registry_save(dict(registry, packages={**packages, pid: new}))
        saved = True
        if old is not None:
            plugins._retire_before_change(old, candidate)
        elif candidate is not None and candidate._worker is None:
            plugins._publish_package(candidate)
        if activate:
            plugins._publish_change(pid, candidate)
    except BaseException as primary:
        cleanup_error = ""
        if candidate is not None and not saved and plugins._retire_context(candidate):
            cleanup_error = "，候选插件退役失败，已加入重试队列"
        try:
            if moved_new:
                os.replace(target, incoming)
            if moved_old:
                os.replace(swap, target)
            if saved:
                _registry_save(registry)
        except OSError as recovery:
            raise CliError("plugin_error", f"版本切换失败且还原失败：{type(recovery).__name__}，请核对备份和登记。" + cleanup_error) from primary
        if swap != backup and not plugins._remove_tree(backup):
            cleanup_error += "，临时备份清理失败"
        if isinstance(primary, (CliError, OSError)):
            reason = primary.message if isinstance(primary, CliError) else type(primary).__name__
            raise CliError("plugin_error", f"已撤销插件切换：{reason}{cleanup_error}") from primary
        raise
    if swap != backup and not plugins._remove_tree(swap):
        result["warnings"].append("leftover_staging")
    if activate and rollback:
        result["load"] = {"id": pid, "enabled": True, "loaded": True, "fallback": False} if enabled else {}
    elif activate:
        result["loaded"] = enabled
