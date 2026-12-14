"""Run one Python test suite with a network guard in the test process."""
import runpy
from pathlib import Path
import sys


def local_only(event, args):
    if event in ('socket.connect', 'socket.bind'):
        addr = args[1]
        if isinstance(addr, tuple):
            host, port = addr[:2]
            if host not in ('127.0.0.1', '::1', 'localhost') or port in {8188, 8196}:
                raise PermissionError('Only isolated loopback services are allowed in tests')
    if event == 'socket.getaddrinfo' and args[0] not in ('localhost', '127.0.0.1', '::1', None):
        raise PermissionError('External name resolution is disabled in tests')


if __name__ == '__main__':
    sys.addaudithook(local_only)
    sys.argv.pop(0)
    sys.argv[0] = str(Path(sys.argv[0]).resolve())
    runpy.run_path(sys.argv[0], run_name='__main__')
