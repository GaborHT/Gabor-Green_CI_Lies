"""Serialisation of a :class:`~core.findings.Report` into a stable document.

The ``greenci.report/1`` schema is a contract shared by every surface: the CLI
emits it for ``--format json`` and the REST wrapper returns it as a response
body. Keeping the document here, next to the data model, means the two wrappers
cannot drift apart and neither has to import the other.
"""

from __future__ import annotations

import json

from ._meta import ENGINE_NAME, ENGINE_VERSION, __version__
from .findings import Report

#: Versioned schema identifier carried by every JSON report.
REPORT_SCHEMA = "greenci.report/1"


def report_to_dict(report: Report) -> dict:
    """Build the JSON-ready report document, including its provenance.

    Everything a reviewer needs to reproduce the decision is recorded:
    the engine and tool versions, the rule-set digest and the file manifest.
    """
    meta = report.meta
    counts = report.severity_counts()
    return {
        "schema": REPORT_SCHEMA,
        "tool": {
            "name": "greenci",
            "version": meta.greenci_version if meta else __version__,
            "engine": ENGINE_NAME,
            "engine_version": meta.engine_version if meta else ENGINE_VERSION,
        },
        "reproducibility": {
            "rules_digest": meta.rules_digest if meta else "",
            "rule_ids": list(meta.rule_ids) if meta else [],
            "files_scanned": list(meta.files_scanned) if meta else [],
            "files_skipped": list(meta.files_skipped) if meta else [],
            "parse_errors": list(meta.parse_errors) if meta else [],
            "units_analyzed": meta.units_analyzed if meta else 0,
            "note": (
                "Re-run with the same source tree, rule set and greenci version to "
                "obtain an identical findings list."
            ),
        },
        "summary": {
            "failed": report.failed("info") or bool(counts["error"]),
            "counts": counts,
            "fix_sites": report.fix_sites(),
        },
        "findings": [
            {
                "rule_id": f.rule_id,
                "severity": f.severity,
                "message": f.message,
                "path": f.path,
                "line": f.line,
                "unit": f.unit,
                "language": f.language,
                "confidence": f.confidence,
                "trace": list(f.trace),
                "snippet": list(f.snippet),
                "remediation": f.remediation,
                "fix_site": f.fix_site,
            }
            for f in report.sorted_findings()
        ],
    }


def report_to_json(report: Report) -> str:
    """Render the report deterministically: same tree + rules + version = same bytes."""
    return json.dumps(report_to_dict(report), indent=2, sort_keys=True)


__all__ = ["REPORT_SCHEMA", "report_to_dict", "report_to_json"]
