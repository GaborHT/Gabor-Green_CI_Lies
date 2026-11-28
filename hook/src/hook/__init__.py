"""The ``hook`` package: the greenci quality gate wired into the agent loop.

The import is guarded on purpose. The harness treats a non-zero ``preToolUse``
exit as *deny*, so a checkout whose dependencies are missing (``pyyaml`` not
installed, ``uv sync`` never run) must still start and answer "no decision"
rather than crash and lock the agent out of every tool.
"""

from __future__ import annotations

import json
import sys

try:
    from .hook import main, run
except Exception as _exc:  # noqa: BLE001 - a missing dependency must not fail closed
    _IMPORT_ERROR: Exception | None = _exc

    def _report() -> None:
        print(
            f"greenci hook: dependencies are not installed ({_IMPORT_ERROR}). "
            "Run `uv sync` in hook/ to enable the quality gate.",
            file=sys.stderr,
        )

    def main() -> int:
        _report()
        return 0

    def run() -> int:
        """Stand-in that answers "no decision" so the tool call proceeds."""
        _report()
        print(json.dumps({"systemMessage": f"greenci hook unavailable: {_IMPORT_ERROR}"}))
        return 0

else:
    _IMPORT_ERROR = None

__all__ = ["main", "run"]
