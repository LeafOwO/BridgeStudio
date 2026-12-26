"""Detached stdout/stderr reader, shared by the CLI and the status panel."""
import os
import re
import subprocess
import sys
import time
from pathlib import Path


def redact(line):
    line = re.sub(r'\x1b\[[\d;]*m', '', line)
    line = re.sub(r'(?i)(?:bearer\s+\S+|(?:api[-_ ]?key|token|secret|password|authorization|cookie)\b["\x27\s:=]+.*|sk-[A-Za-z0-9_-]+)', '[凭据]', line)
    line = re.sub(r'(?i)(?:[A-Z]:[\\/]|\\\\|(?<!\w)/(?:home|users|root|mnt|tmp|var|opt)/)[^\r\n]*', '[本地路径]', line)
    line = re.sub(r'(?i)(?:data:image/|[a-z0-9+/=_-]{80,}).*', '[已省略]', line)
    return line.strip()[:1800]


def start(script):
    from agentbridge import config
    folder = config.state_dir('logs')
    name = time.strftime('comfy_run_%Y%m%d_%H%M%S') + f'_{time.time_ns()%1000000:06d}.log'
    log = folder / name
    proc = subprocess.Popen([sys.executable, '-I', '-B', '-X', 'utf8', str(Path(__file__).resolve()),
                             str(script), str(log)], cwd=str(script.parent), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0) |
                                          getattr(subprocess,'CREATE_NEW_PROCESS_GROUP',0))
    return proc, log


def batches(root):
    return sorted((p for p in root.glob('comfy_run_*.log')
                   if re.fullmatch(r'comfy_run_\d{8}_\d{6}_\d{6}\.log', p.name)
                   and p.resolve() == p and p.is_file() and p.stat().st_nlink == 1), reverse=True)


def read(root, body):
    files = batches(root)[:10]
    current = next((p for p in files if p.name == body.get('name')), files[0] if files else None)
    if current is None:
        return dict(batches=[], text='', name='')
    if body.get('clear') is True and current.name == body.get('name'):
        with current.open('r+b') as stream:
            stream.truncate(0)
    with current.open('rb') as stream:
        stream.seek(max(0, current.stat().st_size-96000))
        rows = stream.read(96000).decode('utf8', 'replace').splitlines()
    return dict(batches=[p.name for p in files], name=current.name, text='\n'.join(map(redact,rows)))


def capture(script, log):
    for old in batches(log.parent)[9:]:
        try:
            old.unlink()
        except OSError:
            pass
    with log.open('xb') as stream:
        def write(line):
            if stream.tell() > 2*1024*1024:
                stream.seek(0)
                stream.truncate()
            stream.write((time.strftime('%H:%M:%S ') + redact(line) + '\n').encode('utf8','replace'))
            stream.flush()
        write('开始启动 ComfyUI')
        cmd = Path(os.environ['SystemRoot']) / 'System32' / 'cmd.exe'
        try:
            with subprocess.Popen(f'"{cmd}" /d /v:off /s /c ""{script}""', executable=str(cmd),
                                  cwd=str(script.parent), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW,
                                  env={**os.environ, 'PYTHONUNBUFFERED':'1','PYTHONIOENCODING':'utf-8'}) as proc:
                for raw in iter(lambda: proc.stdout.readline(16384), b''):
                    if not raw.endswith(b'\n') and len(raw) == 16384:
                        while raw and not raw.endswith(b'\n'):
                            raw = proc.stdout.readline(16384)
                        write('[已省略超长行]')
                    else:
                        write(raw.decode('utf8','replace'))
                code = proc.wait()
        except OSError:
            write('启动失败，请检查批处理脚本路径及权限')
            return 1
        write(f'启动脚本已退出，返回码 {code}')
        return code


if __name__ == '__main__':
    raise SystemExit(capture(Path(sys.argv[1]), Path(sys.argv[2])))
