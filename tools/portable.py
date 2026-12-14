"""Build a fresh Windows runtime from an explicitly selected Python installation and wheel tree."""
from __future__ import annotations

import argparse
from pathlib import Path
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import source_release


def copy_file(source, dest):
    if source.is_symlink() or source.resolve() != source or not source.is_file():
        raise ValueError('Not a regular input: ' + str(source))
    dest.parent.mkdir(parents=True, exist_ok=True)
    with source.open('rb') as src, dest.open('xb') as out:
        shutil.copyfileobj(src, out)


def runtime(home, packages, dest):
    """Copy only the reviewed Windows build; a dependency update needs a new lock."""
    lock = json.loads((ROOT / 'tools/runtime-win64.json').read_text(encoding='utf-8'))
    if lock['python'] != sys.version.split()[0] or sys.maxsize <= 2**32:
        raise ValueError('Build with the pinned 64-bit Python version')
    pth = f'python{sys.version_info.major}{sys.version_info.minor}._pth'
    for name, digest in lock['files'].items():
        rel = Path(name)
        if rel.anchor or '..' in rel.parts or rel.as_posix() != name:
            raise ValueError('Invalid runtime path: ' + name)
        target = dest / rel
        if name == pth:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as out:
                out.write(b'.\r\nLib\r\nDLLs\r\npackages\r\n')
        else:
            source = packages.joinpath(*rel.parts[1:]) if rel.parts[0] == 'packages' else home / rel
            copy_file(source, target)
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise ValueError('Unexpected runtime input: ' + name)
    return {'runtime/' + k: v for k, v in lock['files'].items()}


def stage_desktop(root, work, sdk):
    # The build runs from the checked source snapshot. No copied SDK files outside PAYLOAD.
    script = root / 'companions' / 'desktop' / 'build.py'
    spec = importlib.util.spec_from_file_location('desktop_builder', script)
    companion = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    spec.loader.exec_module(companion)
    staging = work / 'desktop-build'
    companion.build(sdk, staging)
    companion.install(staging, root)
    expected = json.loads((staging / 'desktop-manifest.json').read_bytes())
    if set(expected) != set(companion.PAYLOAD):
        raise ValueError('Unexpected desktop file set')
    return expected


def member(z, name, data):
    info = ZipInfo(name)
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    z.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=6)


def build(home, packages, output, sdk):
    if sys.platform != 'win32' or output.exists() or output.suffix != '.zip':
        raise ValueError('Use Windows and select a new .zip file')
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix='build-') as work:
        version, files = source_release.checked_source()
        work = Path(work)
        root = work / 'BridgeStudio'
        for name, data in files.items():
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        expected = runtime(home, packages, root / 'runtime')
        expected.update({k: hashlib.sha256(v).hexdigest() for k, v in files.items()})
        expected.update(stage_desktop(root, work, sdk))
        spec = importlib.util.spec_from_file_location('build_removal', root / 'companions/desktop/build_removal.py')
        removal = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(removal)
        expected.update(removal.build(root, work, version, sys.version.split()[0], expected))
        python = root / 'runtime/python.exe'
        check = ('import sys, pathlib, sqlite3, ssl, requests, urllib3, certifi, json, logging.config; '
                 'from PIL import Image,features; assert features.check("webp"); '
                 'assert all(pathlib.Path(p).is_relative_to(sys.prefix) for p in sys.path); '
                 'print("runtime",sys.version.split()[0],"Pillow",Image.__version__,"requests",requests.__version__)')
        for args in (['-c', check], [str(root / 'py/main.py'), '--version'],
                     [str(root / 'tests/test_rebuild.py'), '-q']):
            subprocess.run([str(python), '-I', '-B', '-X', 'utf8', *args], check=True, timeout=90)
        staged = work / 'checked.zip'
        hashes = {}
        with ZipFile(staged, 'x', ZIP_DEFLATED, compresslevel=6) as z:
            for file in sorted(root.rglob('*')):
                if not file.is_file():
                    continue
                rel = file.relative_to(root)
                if rel.as_posix() not in expected or file.resolve() != file:
                    raise ValueError('Unlisted file: ' + str(rel))
                if (set(rel.parts) & {'.state', '__pycache__', 'site-packages'} or file.name == 'config.json'
                        or file.suffix.lower() in {'.sqlite', '.sqlite3', '.db', '.log', '.pyc', '.jsonl'}):
                    raise ValueError('Unexpected generated data: ' + file.name)
                data = file.read_bytes()
                hashes[rel.as_posix()] = hashlib.sha256(data).hexdigest()
                if hashes[rel.as_posix()] != expected[rel.as_posix()]:
                    raise ValueError('Staged file changed: ' + str(rel))
                member(z, file.relative_to(work).as_posix(), data)
            if hashes != expected:
                raise ValueError('Incomplete portable payload')
            manifest = dict(version=version, profile='portable-win', runtime=sys.version.split()[0], files=hashes)
            member(z, 'BridgeStudio/MANIFEST.json', json.dumps(manifest, sort_keys=True, indent=2))
        with ZipFile(staged) as z:
            if z.testzip() is not None:
                raise ValueError('CRC check failed')
            print('portable', version, 'files', len(z.namelist()), 'bytes', staged.stat().st_size)
        staged.rename(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--python-home', type=Path, required=True)
    parser.add_argument('--packages', type=Path, required=True)
    parser.add_argument('--webview-sdk', type=Path, required=True, help='Verified flat WebView2 SDK directory')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    build(args.python_home.resolve(), args.packages.resolve(), args.out.resolve(), args.webview_sdk.resolve())
