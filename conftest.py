"""Workspace-level test configuration.

Each member package (cli, core, rest) is its own uv project with a ``src``
layout, and every member has a ``tests/test_example.py``. Two things are needed
so that ``uv run pytest`` works once from the repository root:

1. the member ``src`` directories go on ``sys.path`` first, and
2. the member packages are imported here, before collection.

Without (1) and (2) the project directories ``cli/``, ``core/`` and ``rest/`` at
the repository root shadow the same-named installed packages as namespace
packages, and ``import core`` resolves to the directory instead of
``core/src/core``. ``--import-mode=importlib`` (see ``pyproject.toml``) then
keeps the three identically named test modules apart.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

for member in ("cli", "core", "rest"):
    src = str(ROOT / member / "src")
    if src not in sys.path:
        sys.path.insert(0, src)

    # Import eagerly: a module already in sys.modules cannot be shadowed by a
    # namespace package of the same name later during collection.
    __import__(member)
