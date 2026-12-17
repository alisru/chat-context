"""Zero-terminal-window Windows launcher for the Chat Context system tray."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from ctx.tray import main

if __name__ == "__main__":
    raise SystemExit(main())
