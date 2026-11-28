"""Identity and version constants for the engine.

Kept in a leaf module so :mod:`core.engine` can read them without importing the
package ``__init__`` (which re-exports the engine).
"""

from __future__ import annotations

__version__ = "0.1.0"

#: Name of the bundled, hermetic scanner. Reported by ``greenci version`` so a
#: reviewer can tell which engine produced a decision.
ENGINE_NAME = "greenci-ast"

#: Bump whenever detection semantics change. Findings are only comparable
#: between runs that share this value.
ENGINE_VERSION = "1.0.0"
