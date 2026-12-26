"""Read-only local performance samples. No telemetry or persistent history."""
import ctypes
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

_lock = threading.Lock()
_last = None
_sample = {}
_updated = -10.0


def _cpu():
    global _last
    idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
    if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return None
    previous = _last
    _last = idle.value, kernel.value + user.value
    if previous is None or previous[1] >= _last[1]:
        return None
    busy = 1 - (_last[0] - previous[0]) / (_last[1] - previous[1])
    return round(min(100, max(0, busy * 100)), 1)


def _memory():
    class Memory(ctypes.Structure):
        _fields_ = [('size', ctypes.c_uint32), ('load', ctypes.c_uint32),
                    ('total', ctypes.c_ulonglong), ('available', ctypes.c_ulonglong),
                    ('other', ctypes.c_ulonglong * 5)]
    m = Memory()
    m.size = ctypes.sizeof(m)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
        return dict(used=m.total-m.available, total=m.total)


def _nvidia():
    exe = Path(os.environ['SystemRoot']) / 'System32' / 'nvidia-smi.exe'
    if not exe.is_file():
        return []
    run = subprocess.run([str(exe), '--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu',
                          '--format=csv,noheader,nounits'], stdin=subprocess.DEVNULL, capture_output=True,
                         timeout=2, creationflags=subprocess.CREATE_NO_WINDOW)
    cards = []
    for line in run.stdout.decode('utf8', 'replace').splitlines()[:16]:
        parts = [p.strip() for p in line.rsplit(',',4)]
        if len(parts) != 5:
            continue
        usage, used, total, temp = (int(x) if x.isdigit() else None for x in parts[1:])
        cards.append(dict(name=parts[0][:128], usage=usage, used=used, total=total, temp=temp))
    return cards


def read():
    global _sample, _updated
    with _lock:
        if time.monotonic() - _updated < 1.8:
            return _sample
        data = dict(cpu=None, memory=None, disk=None, gpus=[], cores=os.cpu_count())
        if os.name == 'nt':
            data.update(cpu=_cpu(), memory=_memory())
            try:
                data['gpus'] = _nvidia()
            except (OSError, subprocess.SubprocessError, KeyError):
                pass
        try:
            disk = shutil.disk_usage(Path(__file__).resolve().parent)
            data['disk'] = dict(total=disk.total, used=disk.used)
        except OSError:
            pass
        _sample, _updated = data, time.monotonic()
        return data
