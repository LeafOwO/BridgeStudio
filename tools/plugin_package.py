"""Offline, stopped-host updates for one first-party Agent Bridge plugin."""
from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import zipfile
import zlib

# -I and the portable ._pth both omit the script directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import source_release

RECEIPT = 'PLUGIN_PACKAGE.json'
FORMAT = 'agent-bridge-plugin/1'
MIN_HOST = '0.9.0'
MAX_FILES = 512
MAX_BYTES = 32 << 20


class PackageError(ValueError):
    pass


def _require(condition, message):
    if not condition:
        raise PackageError(message)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, f'duplicate JSON key: {key}')
        result[key] = value
    return result


def _json(raw):
    obj = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique)
    _require(isinstance(obj, dict), 'expected a JSON object')
    return obj


def _encode(value):
    return (json.dumps(value, sort_keys=True, indent=2) + '\n').encode()


def _hashes(files):
    return {key: hashlib.sha256(data).hexdigest() for key, data in files.items()}


def _version(value):
    _require(isinstance(value, str) and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', value),
             f'invalid version: {value!r}')
    return tuple(map(int, value.split('.')))


def _plugin_id(pid):
    _require(pid in source_release.PLUGINS and re.fullmatch('[a-z0-9][a-z0-9_-]{0,40}', pid),
             f'not a release plugin: {pid!r}')
    return pid


def _check_paths(names):
    # Check the original names, before pathlib/ZipFile can normalize aliases.
    seen = {}
    for name in names:
        parts = name.split('/')
        for n, part in enumerate(parts, 1):
            _require(re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9_.-]*', part) and not part.endswith('.')
                     and not re.fullmatch('(?i:con|prn|aux|nul|com[0-9]|lpt[0-9])', part.split('.')[0])
                     and part.lower() not in (RECEIPT.lower(), '__pycache__'), f'invalid path: {name!r}')
            path = '/'.join(parts[:n])
            entry = (path, n == len(parts))
            _require(seen.setdefault(path.lower(), entry) == entry, f'path collision: {name}')


def _describe(pid, files):
    _check_paths(files)
    # A receipt cannot expand ownership to arbitrary local files. Older
    # releases may legitimately have fewer paths than today's allowlist.
    extra = set(files) - _bundled_files(_plugin_id(pid))
    _require(not extra, f'unmanaged files: {sorted(extra)}')
    _require('manifest.json' in files and 'plugin.py' in files, 'missing manifest.json or plugin.py')
    manifest = _json(files['manifest.json'])
    _require(manifest.get('id') == pid, 'plugin id mismatch')
    _require(manifest.get('entry', 'plugin.py') == 'plugin.py', 'invalid entry')
    version = manifest.get('version')
    _version(version)
    api = manifest.get('api', 1)
    _require(type(api) is int and api >= 1, 'invalid plugin API')
    minimum = max(MIN_HOST, manifest.get('min_framework_version', MIN_HOST), key=_version)
    return {'format': FORMAT, 'id': pid, 'version': version, 'api': api,
            'min_host': minimum, 'files': _hashes(files)}


def _bundled_files(pid):
    # Sources with no top-level MANIFEST still have the release path list.
    prefix = f'plugins/{pid}/'
    allowed = {'manifest.json', 'plugin.py'}
    for folder, names in source_release.GROUPS.items():
        if (folder + '/').startswith(prefix):
            allowed.update((folder + '/')[len(prefix):] + name for name in names.split())
    return allowed


def _validate(pid, tree, *, bundled=False):
    files = dict(tree)
    receipt = files.pop(RECEIPT, None)
    meta = _describe(pid, files)
    if receipt is not None or not bundled:
        _require(receipt is not None and _encode(_json(receipt)) == _encode(meta),
                 'package metadata, file list or SHA-256 mismatch')
    for name, data in files.items():
        if name.endswith('.py'):
            compile(data.decode('utf-8-sig'), name, 'exec', dont_inherit=True)
    return meta


def _read_member(archive, member, remaining):
    """Stream member bytes with a hard actual-size budget (never trust ZIP header size)."""
    _require(member.file_size <= remaining, 'package exceeds limits')
    chunks = []
    total = 0
    with archive.open(member, 'r') as stream:
        while True:
            chunk = stream.read(min(1 << 20, remaining + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            _require(total <= member.file_size and total <= remaining,
                     f'ZIP member exceeds declared size: {member.filename}')
            chunks.append(chunk)
    _require(total == member.file_size, f'ZIP member size mismatch: {member.filename}')
    return b''.join(chunks), remaining - total


def _archive(path):
    # Build the complete inventory in memory, never extract to the target.
    _require(path.stat().st_size <= MAX_BYTES * 2, 'archive too large')
    tree = {}
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        _require(len(members) <= MAX_FILES, 'package exceeds limits')
        remaining = MAX_BYTES
        for member in members:
            name = member.orig_filename
            _require(name == member.filename and not member.is_dir()
                     and stat.S_IFMT(member.external_attr >> 16) in (0, stat.S_IFREG)
                     and not member.external_attr & (0x10 | 0x400)
                     and member.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                     and not member.flag_bits & 1, f'unsupported ZIP entry: {name!r}')
            if name != RECEIPT:
                _require(name.startswith('files/'), f'unexpected ZIP entry: {name}')
                name = name[len('files/'):]
                _check_paths([name])
            _require(name not in tree, f'duplicate ZIP entry: {name}')
            data, remaining = _read_member(archive, member, remaining)
            tree[name] = data
    _require(RECEIPT in tree, 'missing package receipt')
    pid = _json(tree[RECEIPT]).get('id')
    return _validate(pid, tree), tree


def build_plugin(pid, out, *, dry_run=False):
    prefix = f'plugins/{_plugin_id(pid)}/'
    _, selected = source_release.checked_source()
    files = {name[len(prefix):]: data for name, data in selected.items() if name.startswith(prefix)}
    meta = _describe(pid, files)
    receipt = _encode(meta)
    _require(len(files) + 1 <= MAX_FILES and len(receipt) + sum(map(len, files.values())) <= MAX_BYTES,
             'package exceeds limits')
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        for name, raw in [(RECEIPT, receipt)] + [('files/' + k, files[k]) for k in sorted(files)]:
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, raw, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    out = Path(out).absolute()
    _require(out.parent.is_dir() and not os.path.lexists(out), 'select a new path in an existing directory')
    if not dry_run:
        # Publish only a complete file, without replacing a racing writer's ZIP.
        with tempfile.TemporaryDirectory(dir=out.parent, prefix='.pack-') as work:
            tmp = Path(work) / 'package.zip'
            tmp.write_bytes(data.getbuffer())
            _archive(tmp)
            if os.name == 'nt':
                tmp.rename(out)  # Windows rename fails if the destination exists.
            else:
                os.link(tmp, out)
    return dict(action='build', dry_run=dry_run, path=str(out), id=pid, version=meta['version'],
                file_count=len(files), sha256=hashlib.sha256(data.getbuffer()).hexdigest())


def _plain(path, *, directory=True, optional=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if optional:
            return False
        raise
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    _require(valid and not getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
             f'not a plain {"directory" if directory else "file"}: {path}')
    return True


def _constants(path):
    _plain(path, directory=False)
    # Do not import the host, load configuration, discover plugins or run setup.
    result = {}
    for node in ast.parse(path.read_text(encoding='utf-8-sig')).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            key = node.targets[0].id
            if key in ('__version__', 'API_VERSION'):
                result[key] = ast.literal_eval(node.value)
    return result


def _target(target, pid):
    root = Path(target).absolute()
    _plain(root)
    _require(root.resolve() == root, 'linked or non-canonical target')
    _plain(root / 'py')
    core = root / 'py/agentbridge'
    _plain(core)
    host = _constants(core / '__init__.py')
    loader = _constants(core / 'plugins.py')
    api = loader.get('API_VERSION', host.get('API_VERSION'))
    _require(type(api) is int and api > 0 and type(host.get('API_VERSION', api)) is int,
             'cannot determine host API')
    plugins = root / 'plugins'
    if _plain(plugins, optional=True):
        _require(not any(p.name.lower() == pid and p.name != pid for p in plugins.iterdir()),
                 'plugin directory case mismatch')
    return plugins / pid, (host.get('__version__'), min(api, host.get('API_VERSION', api)))


def _compatible(meta, host):
    version, api = host
    _require(_version(version) >= _version(meta['min_host']),
             f'host {version} too old; need {meta["min_host"]}')
    _require(api >= meta['api'], f'host API {api} too old; need {meta["api"]}')


def _tree(root):
    """Read only the selected directory; reject links before descending."""
    files = {}
    size = 0

    def visit(folder):
        nonlocal size
        _plain(folder)
        for child in folder.iterdir():
            name = child.relative_to(root).as_posix()
            if stat.S_ISDIR(child.lstat().st_mode):
                before = len(files)
                visit(child)
                _require(len(files) > before, f'unmanaged empty directory: {name}')
            else:
                _plain(child, directory=False)
                size += child.stat().st_size
                _require(size <= MAX_BYTES and len(files) < MAX_FILES, 'installed tree exceeds limits')
                files[name] = child.read_bytes()
    visit(root)
    return files


def _history(live):
    pattern = re.compile(rf'\.pkg-{re.escape(live.name)}\.[0-9]{{8}}\.[a-z0-9_]+')
    return sorted((p for p in live.parent.iterdir() if pattern.fullmatch(p.name)), reverse=True)


def _swap(live, incoming, previous, *, repair=False):
    """The second rename is the commit point. Never recursively clean a saved original."""
    parent = live.parent
    created = not parent.exists()
    if created:
        parent.mkdir()
    work = None
    keep = False
    try:
        prefix = f'.repair-{live.name}.' if repair else f'.pkg-{live.name}.'
        history = _history(live)
        number = int(history[0].name.split('.')[2]) + 1 if history else 1
        work = Path(tempfile.mkdtemp(dir=parent, prefix=f'{prefix}{number:08d}.'))
        staged, original = work / 'new', work / 'old'
        staged.mkdir()
        for name, raw in incoming.items():
            path = staged / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('xb') as stream:
                stream.write(raw)
        _require(_tree(staged) == incoming, 'staged data mismatch')
        if previous is not None:
            snapshot = work / 'snapshot.json'
            snapshot.write_bytes(_encode(_hashes(previous)))
            _require(_json(snapshot.read_bytes()) == _hashes(previous), 'backup index mismatch')
            _require(_tree(live) == previous, 'installed plugin changed during staging')
            os.replace(live, original)
            keep = True
        try:
            os.replace(staged, live)
        except BaseException:
            if previous is not None:
                try:
                    os.rename(original, live)
                    keep = False
                except OSError as exc:
                    raise PackageError(f'restore failed; original preserved at {original}: {exc}') from exc
            raise
        return str(work) if keep else None
    finally:
        if work is not None and not keep:
            # Clean only our generated files, never recurse into 'old'.
            shutil.rmtree(work / 'new', ignore_errors=True)
            try:
                (work / 'snapshot.json').unlink(missing_ok=True)
                work.rmdir()
            except OSError:
                pass
        if created and not live.exists():
            try:
                parent.rmdir()
            except OSError:
                pass


def _apply(meta, tree, target, *, dry_run, rollback=False, upgrade=False):
    live, host = _target(target, meta['id'])
    _compatible(meta, host)
    current = None
    previous = None
    repair = False
    if _plain(live, optional=True):
        previous = _tree(live)
        try:
            current = _validate(live.name, previous, bundled=True)['version']
        except (ValueError, SyntaxError):
            # A matching receipt proves which paths belonged to a damaged
            # installation. Never hide extra files or roll back to broken code.
            if rollback or previous.get(RECEIPT) != tree.get(RECEIPT) or not previous.keys() <= tree.keys():
                raise
            current, repair = meta['version'], True
    version = meta['version']
    if rollback:
        _require(previous is not None, 'no installed plugin to roll back')
        action = 'rollback'
    else:
        _require(not current or _version(version) >= _version(current), 'downgrade requires rollback')
        action = 'install' if current is None else ('reinstall' if current == version else 'upgrade')
        _require(not upgrade or action == 'upgrade', 'upgrade requires an installed, older version')
    result = dict(action=action, dry_run=dry_run, id=live.name, from_version=current,
                  to_version=version, files=meta['files'], repair=repair)
    if not dry_run:
        result['backup'] = _swap(live, tree, previous, repair=repair)
    return result


def install_package(package, target, *, dry_run=False, upgrade=False):
    return _apply(*_archive(Path(package)), target, dry_run=dry_run, upgrade=upgrade)


def rollback_plugin(pid, target, *, dry_run=False, to_version=None):
    live, _ = _target(target, _plugin_id(pid))
    _plain(live)
    for backup in _history(live):
        _plain(backup)
        snapshot = backup / 'snapshot.json'
        _plain(snapshot, directory=False)
        tree = _tree(backup / 'old')
        _require(_json(snapshot.read_bytes()) == _hashes(tree), 'backup SHA-256 mismatch')
        meta = _validate(pid, tree, bundled=True)
        if to_version is None or to_version == meta['version']:
            return _apply(meta, tree, target, dry_run=dry_run, rollback=True)
    raise PackageError('no matching backup')


def verify_installed(pid, target):
    live, host = _target(target, _plugin_id(pid))
    meta = _validate(pid, _tree(live))
    _compatible(meta, host)
    return meta


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('build', 'install', 'upgrade', 'rollback', 'verify'):
        cmd = sub.add_parser(name)
        if name != 'verify':
            cmd.add_argument('--dry-run', action='store_true')
        if name == 'verify':
            group = cmd.add_mutually_exclusive_group(required=True)
            group.add_argument('--package', type=Path)
            group.add_argument('--plugin')
        elif name in ('install', 'upgrade'):
            cmd.add_argument('--package', type=Path, required=True)
        else:
            cmd.add_argument('--plugin', required=True)
        if name == 'build':
            cmd.add_argument('--out', required=True, type=Path)
        else:
            cmd.add_argument('--target', required=name != 'verify', type=Path)
        if name == 'rollback':
            cmd.add_argument('--to-version')
    args = parser.parse_args(argv)
    try:
        if args.command == 'build':
            result = build_plugin(args.plugin, args.out, dry_run=args.dry_run)
        elif args.command == 'rollback':
            result = rollback_plugin(args.plugin, args.target, dry_run=args.dry_run, to_version=args.to_version)
        elif args.command == 'verify':
            if args.package:
                result, _ = _archive(args.package)
                if args.target:
                    _compatible(result, _target(args.target, result['id'])[1])
            else:
                _require(args.target, 'verify --plugin requires --target')
                result = verify_installed(args.plugin, args.target)
        else:
            result = install_package(args.package, args.target, dry_run=args.dry_run, upgrade=args.command == 'upgrade')
        print(json.dumps(dict(ok=True, **result), sort_keys=True))
        return 0
    except (OSError, ValueError, SyntaxError, RecursionError, EOFError, zipfile.BadZipFile, zlib.error) as exc:
        print(json.dumps(dict(ok=False, error=str(exc))), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
