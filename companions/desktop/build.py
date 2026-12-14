"""Build the separate Windows desktop companion into a new directory, never the running app."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess

HERE = Path(__file__).resolve().parent
SDK = {
    'LICENSE.txt': '0af8f1b807512aae39c2ac1aa4d0cae65cabecb6fd554b8439a5162a0d6eca55',
    'NOTICE.txt': '106423785c5b7eba0a8e61d1837f2132e9c828e20ad530f565d981c1df60dd90',
    'Microsoft.Web.WebView2.Core.dll': '43319abb99f77a74cc7e05c987e8e3dc9029bfd95bb2bbb9eef61c4976998313',
    'Microsoft.Web.WebView2.WinForms.dll': 'ad7fa76950f997368c17e8cc83cbaa2e75f8f9b4e66ad793ced7db82cb66caec',
    'WebView2Loader.dll': '37996d81f0f3a13e93549f74f722fce25d70b00e93e4a470c34b75d7231bfd1d',
}
EXE = 'Bridge Studio.exe'
PAYLOAD = [EXE, EXE + '.config', 'desktop/desktop_host.py', *('desktop/' + k for k in SDK)]


def icon(path):
    from PIL import Image, ImageDraw
    img = Image.new('RGBA', (512, 512))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((12, 12, 500, 500), 114, fill='#16203A')
    draw.rounded_rectangle((80, 121, 149, 390), 31, fill='#77E1CE')
    draw.rounded_rectangle((363, 121, 432, 390), 31, fill='#91ACFF')
    draw.rounded_rectangle((59, 199, 453, 255), 28, fill='#EFF7FF')
    draw.arc((121, 232, 391, 515), 180, 360, fill='#EFF7FF', width=47)
    draw.ellipse((221, 83, 291, 153), fill='#77E1CE')
    img.save(path, sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def add(path, data):
    with path.open('xb') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def build(sdk, out):
    for name, expected in SDK.items():
        if digest(sdk / name) != expected:
            raise ValueError('Unexpected SDK file: ' + name)
    csc = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    out.mkdir(exist_ok=False)
    payload = out / 'app'
    lib = payload / 'desktop'
    lib.mkdir(parents=True)
    for name in SDK:
        add(lib / name, (sdk / name).read_bytes())
    add(lib / 'desktop_host.py', (HERE / 'desktop_host.py').read_bytes())
    add(payload / (EXE + '.config'), (HERE / 'app.config').read_bytes())
    ico = out / 'Studio.ico'
    icon(ico)
    refs = ['System.dll', 'System.Core.dll', 'System.Windows.Forms.dll', 'System.Drawing.dll',
            *(str(lib / k) for k in SDK if k.startswith('Microsoft.') and k.endswith('.dll'))]
    subprocess.run([str(csc), '/nologo', '/target:winexe', '/platform:x64', '/optimize+', '/debug-', '/codepage:65001',
                    '/out:' + str(payload / EXE), '/win32manifest:' + str(HERE / 'app.manifest'),
                    '/win32icon:' + str(ico), *('/reference:' + x for x in refs),
                    str(HERE / 'Desktop.cs'), str(HERE / 'Service.cs')], cwd=HERE, check=True)
    pe = (payload / EXE).read_bytes()
    offset = struct.unpack_from('<I', pe, 0x3c)[0]
    if struct.unpack_from('<H', pe, offset + 24 + 68)[0] != 2:
        raise ValueError('Expected a GUI subsystem binary')
    files = {k: digest(payload / k) for k in PAYLOAD}
    add(out / 'desktop-manifest.json', json.dumps(files, indent=2).encode('ascii'))
    print('Windows x64 GUI:', payload, 'files:', len(files))


def install(build_root, target):
    source = build_root / 'app'
    hashes = json.loads((build_root / 'desktop-manifest.json').read_bytes())
    if set(hashes) != set(PAYLOAD) or any(digest(source / k) != hashes[k] for k in PAYLOAD):
        raise ValueError('Desktop file set or hash mismatch')
    for k, expected in SDK.items():
        if hashes['desktop/' + k] != expected:
            raise ValueError('SDK hash mismatch')
    if target.resolve(strict=True) != target or not (target / 'runtime/python.exe').is_file():
        raise ValueError('An existing portable root is required')
    if any(os.path.lexists(target / k) for k in ('desktop', EXE, EXE + '.config')):
        raise FileExistsError('Target already has desktop components; no overwrite')
    (target / 'desktop').mkdir()
    for k in reversed(PAYLOAD):  # Activation last, only after all other files are ready.
        add(target / k, (source / k).read_bytes())
        if digest(target / k) != hashes[k]:
            raise ValueError('Copy mismatch: ' + k)
    print('Installed and verified:', len(PAYLOAD), 'new files in', target)


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('operation', choices=['build', 'install'])
    p.add_argument('source', type=Path)
    p.add_argument('destination', type=Path)
    args = p.parse_args()
    fn = build if args.operation == 'build' else install
    fn(args.source.absolute(), args.destination.absolute())
