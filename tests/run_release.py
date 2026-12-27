"""Run the public test profile in fresh, separate installations. Requires Node.js for UI checks."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import source_release

DESKTOP = 'tests/test_desktop_lifecycle.py'


def check(cmd, cwd, env, timeout=150):
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, encoding='utf8', errors='replace', timeout=timeout)
    output = proc.stdout + proc.stderr
    if proc.returncode or 'ResourceWarning:' in output:
        raise RuntimeError(f'{cmd[-1]} (exit {proc.returncode})\n{output[-2200:]}')
    return output


def main():
    version, files = source_release.checked_source()
    if DESKTOP not in files:
        raise SystemExit('Missing desktop test suite in the release profile')
    # Reuse the standalone suite's input checks. Never silently downgrade a partial setup.
    try:
        desktop = runpy.run_path(str(ROOT / DESKTOP))['desktop_inputs']()
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    desktop_count = 12 if desktop else 2
    profile = 'windows-full' if desktop else 'standard'
    print(f'Profile: {profile}; desktop tests: {desktop_count}', flush=True)
    node = shutil.which('node')
    if not node:
        raise SystemExit('Full checks require Node.js. It is not required to launch the panel.')
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(
        ('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_', 'COMFY', 'PYTHON', 'NODE_', 'BRIDGE_DESKTOP_', 'PM_TEST_'))}
    env['NO_PROXY'] = '127.0.0.1,localhost'
    suites = sorted(p for p in files if (p.startswith('tests/test_') or '/tests/test_' in p) and p.endswith('.py'))
    scripts = sorted(p for p in files if p.endswith('.js'))
    js_suites = sorted(p for p in files if p.startswith('tests/') and p.endswith('.test.cjs'))

    def run(suite):
        # 避免深层检出目录叠加测试副本和对象摘要，超出 Windows 清理工具的路径限制。
        with tempfile.TemporaryDirectory(prefix='bridge-qa-') as directory:
            # Windows runners can expose TEMP via an 8.3 alias. Use the same
            # canonical root for the checkout and every child fixture path.
            tmp = str(Path(directory).resolve())
            app = Path(tmp) / 'app'
            for name, contents in files.items():
                dest = app / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(contents)
            isolated = dict(env, TMP=tmp, TEMP=tmp, TMPDIR=tmp, HOME=tmp, USERPROFILE=tmp,
                            APPDATA=tmp, LOCALAPPDATA=tmp, NETRC=os.devnull)
            if suite.endswith('.cjs'):
                if suite == js_suites[0]:
                    for path in scripts:
                        check([node, '--check', path], app, isolated)
                out = check([node, '--test', '--test-reporter=tap', suite], app, isolated)
                count = re.search(r'(?m)^# pass (\d+)', out)
                if not count or not re.search(r'(?m)^# skipped 0$', out) or re.search(r'(?m)^# todo [1-9]', out):
                    raise RuntimeError(out[-1000:])
            else:
                if suite == DESKTOP:
                    isolated.update(desktop)
                cmd = [sys.executable, '-I', '-B', '-X', 'utf8', '-W', 'error::ResourceWarning', 'tests/offline.py', suite]
                out = check(cmd, app, isolated, timeout=420 if suite == DESKTOP and desktop else 150)
                count = re.search(r'Ran (\d+) tests?', out)
                if not count or not re.search(r'(?m)^OK$', out) or re.search(r'(?m)^OK \(.*skipped=', out):
                    raise RuntimeError(out[-1000:])
            n = int(count[1])
            if suite == DESKTOP and n != desktop_count:
                raise RuntimeError(f'{suite}: {profile} expected {desktop_count} tests, got {n}')
            if not n:
                raise RuntimeError('No tests: ' + suite)
            print(f'{suite}: {n} OK', flush=True)
            return n

    with ThreadPoolExecutor(max_workers=3) as pool:
        counts = list(pool.map(run, [*suites, *js_suites]))
    print(f'v{version}: Python {sum(counts[:len(suites)])}, JS {sum(counts[len(suites):])}, syntax {len(scripts)}; no skips; profile {profile}')


if __name__ == '__main__':
    main()
