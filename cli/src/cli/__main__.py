from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    # Exit codes are the contract CI reads: 0 clean, 1 findings, 2 error.
    sys.exit(main())
