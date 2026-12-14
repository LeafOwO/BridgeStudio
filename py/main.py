"""命令行入口：把 py/ 加进 sys.path，然后转交 agentbridge.cli.main。"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from agentbridge.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
