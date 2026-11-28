from __future__ import annotations

import sys

from .app import main

if __name__ == "__main__":
    # Mirrors the CLI contract: 0 clean, 1 findings, 2 the gate could not run.
    sys.exit(main())
