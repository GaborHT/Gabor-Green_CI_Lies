from __future__ import annotations

import sys

# ``hook`` (the package) re-exports ``run`` and guards the import, so a checkout
# with missing dependencies answers "no decision" instead of exiting non-zero —
# which the harness would read as a denial of every tool call.
from . import run

if __name__ == "__main__":
    sys.exit(run())
