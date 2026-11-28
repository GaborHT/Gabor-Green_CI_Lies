"""The ``cli`` package: command-line surface for the greenci quality gate."""

from __future__ import annotations

from .cli import EXIT_ERROR, EXIT_FINDINGS, EXIT_OK, main

__all__ = ["EXIT_ERROR", "EXIT_FINDINGS", "EXIT_OK", "main"]
