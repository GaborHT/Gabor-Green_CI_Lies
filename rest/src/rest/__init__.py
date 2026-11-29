"""The ``rest`` package: HTTP surface for the greenci quality gate.

A thin wrapper. All analysis lives in :mod:`core`; this package only translates
HTTP requests into :class:`core.Engine` calls and renders the same
``greenci.report/1`` document the CLI prints for ``--format json``.

The server uses only the standard library so the package stays installable
without a web framework.
"""

from __future__ import annotations

from .app import (
    EXIT_ERROR,
    EXIT_FINDINGS,
    EXIT_OK,
    STATUS_BY_EXIT,
    create_handler,
    evidence_payload,
    lint_payload,
    main,
    provenance,
    run_server,
)

__all__ = [
    "EXIT_ERROR",
    "EXIT_FINDINGS",
    "EXIT_OK",
    "STATUS_BY_EXIT",
    "create_handler",
    "evidence_payload",
    "lint_payload",
    "main",
    "provenance",
    "run_server",
]
