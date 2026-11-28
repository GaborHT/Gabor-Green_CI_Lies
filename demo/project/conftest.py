"""Make ``src/`` importable so the demo project needs no install step.

The demo is deliberately not a fifth uv package: it is a plain directory the
patches are applied to, which keeps it copy-pasteable into a standalone repo.
"""

from __future__ import annotations

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
