"""Verify both ZIPs against this trusted source checkout, without running archive code."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import source_release


REMOVAL = '卸载 Bridge Studio.exe'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


MAX_MEMBER_BYTES = 64 * 1024 * 1024


def _read_member(arc, member, limit=MAX_MEMBER_BYTES):
    """按实际读取字节计数，防止伪造 ZIP 头 file_size 的压缩炸弹。"""
    require(member.file_size <= limit, 'Unexpected member metadata: ' + member.filename)
    chunks = []
    total = 0
    with arc.open(member) as stream:
        while True:
            chunk = stream.read(min(1 << 20, limit + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            require(total <= member.file_size and total <= limit, 'ZIP member size mismatch: ' + member.filename)
            chunks.append(chunk)
    require(total == member.file_size, 'ZIP member size mismatch: ' + member.filename)
    return b''.join(chunks)


def check(path, profile, version, expected, runtime=None):
    prefix = 'agent-bridge/' if profile == 'source' else 'BridgeStudio/'
    with zipfile.ZipFile(path) as arc:
        infos = arc.infolist()
        names = {prefix + k for k in expected} | {prefix + 'MANIFEST.json'}
        require(not arc.comment and len(infos) == len(names) and set(arc.namelist()) == names,
                'Unexpected, duplicate or missing member')
        require(len({k.casefold() for k in names}) == len(names), 'Name collision')
        by_name = {}
        for i in infos:
            require(i.orig_filename == i.filename and i.external_attr >> 16 == 0o100644 and
                    not i.extra and not i.comment and not i.flag_bits & 1 and
                    i.file_size < MAX_MEMBER_BYTES and i.date_time == (1980, 1, 1, 0, 0, 0),
                    'Unexpected member metadata: ' + i.filename)
            by_name[i.filename] = i
        manifest_raw = _read_member(arc, by_name[prefix + 'MANIFEST.json'])
        manifest = json.loads(manifest_raw)
        actual = {}
        for key, known in expected.items():
            payload = _read_member(arc, by_name[prefix + key])
            actual[key] = sha(payload)
            if known is not None:
                require(actual[key] == known, 'Input hash mismatch: ' + key)
            else:
                require(key in ('Bridge Studio.exe', REMOVAL) and payload.startswith(b'MZ'), 'Invalid application')
                if key == REMOVAL:
                    template = dict(manifest, files={**manifest['files'], REMOVAL: '#' * 64})
                    marker = json.dumps(template, sort_keys=True, indent=2).encode('ascii')
                    require(payload.count(marker) == 1, 'Invalid maintenance identity')
        wanted = dict(profile=profile, version=version, files=actual)
        if runtime:
            wanted['runtime'] = runtime
        require(manifest == wanted and manifest_raw ==
                json.dumps(wanted, sort_keys=True, indent=2).encode(), 'Manifest mismatch')
        print(profile, version, len(actual), 'files + manifest;', sha(path.read_bytes()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('windows', nargs='?', type=Path, help='optional Windows portable package')
    args = parser.parse_args()
    version, files = source_release.checked_source()
    expected = {k: sha(b) for k, b in files.items()}
    check(args.source, 'source', version, expected)
    if args.windows is None:
        print('Source only. Compare the ZIP hash to a trusted release before use.')
        return
    lock = json.loads(files['tools/runtime-win64.json'])
    expected.update({'runtime/' + k: v for k, v in lock['files'].items()})
    tree = ast.parse(files['companions/desktop/build.py'])
    sdk = next(ast.literal_eval(a.value) for a in tree.body if isinstance(a, ast.Assign)
               and isinstance(a.targets[0], ast.Name) and a.targets[0].id == 'SDK')
    expected.update({'desktop/' + k: v for k, v in sdk.items()})
    expected['desktop/desktop_host.py'] = expected['companions/desktop/desktop_host.py']
    expected['Bridge Studio.exe.config'] = expected['companions/desktop/app.config']
    # The compiler emits a new MVID. Authenticate the whole ZIP independently.
    expected['Bridge Studio.exe'] = None
    expected[REMOVAL] = None
    check(args.windows, 'portable-win', version, expected, lock['python'])
    print('Integrity only. Compare the ZIP hashes to a trusted release before use.')


if __name__ == '__main__':
    main()
