"""
PyInstaller entrypoint for the PrintGuard Pro Standalone macOS application.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ["PRINTGUARD_STANDALONE"] = "1"

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server  # noqa: E402


if __name__ == "__main__":
    server.run_server()
