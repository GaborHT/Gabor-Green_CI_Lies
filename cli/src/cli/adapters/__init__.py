"""External scanner adapters.

Each module here wraps one third-party tool and returns an
:class:`cli.external.ExternalRun`. An adapter's only job is translation: run the
tool, validate what came back, and normalise it. It never decides whether the gate
fails -- that is ``cli.external.build_combined_document``'s job, so the same
``--fail-on`` threshold governs both sources.

Adapters are imported lazily by name (see ``cli.external_registry``), so adding a
tool never forces every run to import its module.
"""

from __future__ import annotations

__all__ = ["semgrep"]
