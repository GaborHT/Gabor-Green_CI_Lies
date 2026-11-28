"""greenci - a deterministic quality gate for AI-generated patches.

Same code + same rules + same engine version  =>  same decision.
"""

from __future__ import annotations

__all__ = ["__version__", "ENGINE_NAME", "ENGINE_VERSION"]

__version__ = "0.1.0"

#: Name of the bundled, hermetic scanner. Reported by ``greenci version`` so a
#: reviewer can tell which engine produced a decision.
ENGINE_NAME = "greenci-ast"

#: Bump whenever detection semantics change. Findings are only comparable
#: between runs that share this value.
ENGINE_VERSION = "1.0.0"
