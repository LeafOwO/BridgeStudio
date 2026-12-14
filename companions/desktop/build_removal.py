"""Build the standalone maintenance tool after all other portable inputs are frozen."""
import hashlib
import json
import os
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
EXE = '卸载 Bridge Studio.exe'


def build(root, work, version, runtime, hashes):
    if EXE in hashes or (root / EXE).exists():
        raise FileExistsError(EXE)
    portable = {'version': version, 'profile': 'portable-win', 'runtime': runtime,
                'files': {**hashes, EXE: '#' * 64}}
    resource = work / 'removal-template.json'
    with resource.open('xb') as out:
        out.write(json.dumps(portable, sort_keys=True, indent=2).encode('ascii'))
    csc = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    refs = ['System', 'System.Core', 'System.Security', 'System.Drawing', 'System.Windows.Forms', 'System.Web.Extensions']
    subprocess.run([str(csc), '/nologo', '/target:winexe', '/platform:x64', '/optimize+', '/debug-', '/codepage:65001',
                    '/out:' + str(root / EXE), '/win32manifest:' + str(HERE / 'app.manifest'),
                    '/win32icon:' + str(work / 'desktop-build/Studio.ico'),
                    '/resource:' + str(resource) + ',BridgeRemoval.Map',
                    *('/reference:' + lib + '.dll' for lib in refs),
                    *(str(HERE / name) for name in ('Removal.cs', 'RemovalFiles.cs', 'RemovalPlan.cs'))],
                   cwd=HERE, check=True)
    image = (root / EXE).read_bytes()
    if not image.startswith(b'MZ') or image.count(resource.read_bytes()) != 1:
        raise ValueError('Invalid maintenance tool identity')
    return {EXE: hashlib.sha256(image).hexdigest()}
