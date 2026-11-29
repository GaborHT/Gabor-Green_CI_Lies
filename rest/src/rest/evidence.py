"""Build the ``greenci.evidence/1`` document: a report plus coverage evidence.

**Coverage is evidence. It is never a decision input.**

This module *reads* the decision and *annotates* it. It never writes to the
report: the ``report`` key in the evidence document is the untouched
``greenci.report/1`` payload, produced by exactly the same call ``/lint`` makes.
Given identical inputs, the decision is byte-identical whether a coverage file is
supplied or not, and there is a test that asserts precisely that.

The point of the document is the column coverage cannot supply. ``demo/README.md``
measures it: patch A (one guard on the shared path) and patch B (the guard copied
into one of three channels) have **identical line coverage of the guard module**,
because the portal alone executes every line of it. A coverage threshold sees no
difference; the rule does. This module states that difference in machine-readable
form.

The honest field is ``does_not_discriminate``: true only when *every* fix site the
report names was executed by the tests and the rule still fails. That is the
signature of a green CI lie -- the code ran, and it was still wrong.
"""

from __future__ import annotations

from typing import Any

from core import report_to_dict
from core.findings import Report

from .coverage import CoverageMap, FileCoverage

EVIDENCE_SCHEMA = "greenci.evidence/1"


def _split_fix_site(fix_site: str) -> tuple[str, int] | None:
    """Split ``"{path}:{line} {unit}"`` into its parts, or ``None``.

    The engine writes ``path:line qualname()``; anything else is treated as
    unparsable rather than guessed at, because a wrong path here would attach a
    coverage fact to the wrong file.
    """
    text = fix_site.strip()
    if not text:
        return None
    location, _, unit = text.partition(" ")
    path, _, line = location.rpartition(":")
    if not path or not line:
        return None
    try:
        return path, int(line)
    except ValueError:
        return None


def _state_from(
    match: FileCoverage | None, line: int, note: str | None, path: str
) -> tuple[bool | None, str | None]:
    """Was ``line`` of ``path`` executed? ``None`` means *unknown*, never false."""
    if match is None:
        return None, note or f"no coverage entry matches {path!r}"
    if line not in match.total_lines:
        return None, f"line {line} is not mentioned in the coverage report for {match.path}"
    return line in match.covered_lines, None


def _fix_site_state(
    coverage: CoverageMap, fix_site: str
) -> tuple[bool | None, str | None]:
    parsed = _split_fix_site(fix_site)
    if parsed is None:
        return None, f"fix_site {fix_site!r} is not in 'path:line unit' form"
    path, line = parsed
    match, note = coverage.find(path)
    return _state_from(match, line, note, path)


def evidence_to_dict(report: Report, coverage: CoverageMap) -> dict:
    """Annotate a report with coverage evidence.

    ``report`` is only read. The returned ``report`` key is the unmodified
    ``greenci.report/1`` document, so a caller can diff it against ``/lint`` and
    find no difference.
    """
    findings = report.sorted_findings()

    annotated: list[dict[str, Any]] = []
    referenced: set[str] = set()
    unknown = 0
    on_covered = 0
    known_fix_sites = 0
    covered_fix_sites = 0

    for finding in findings:
        line_match, line_note = coverage.find(finding.path)
        line_covered, line_note = _state_from(
            line_match, finding.line, line_note, finding.path
        )
        fix_covered: bool | None = None
        fix_note: str | None = None
        if finding.fix_site:
            fix_covered, fix_note = _fix_site_state(coverage, finding.fix_site)

        note = line_note or fix_note
        if line_covered is None or (finding.fix_site and fix_covered is None):
            unknown += 1
        if line_covered:
            on_covered += 1
        if finding.fix_site and fix_covered is not None:
            known_fix_sites += 1
            if fix_covered:
                covered_fix_sites += 1

        if line_match is not None:
            referenced.add(line_match.path)
        parsed = _split_fix_site(finding.fix_site) if finding.fix_site else None
        if parsed is not None:
            fix_match, _ = coverage.find(parsed[0])
            if fix_match is not None:
                referenced.add(fix_match.path)

        annotated.append(
            {
                "rule_id": finding.rule_id,
                "path": finding.path,
                "line": finding.line,
                "fix_site": finding.fix_site or None,
                "line_covered": line_covered,
                "fix_site_covered": fix_covered,
                "note": note,
            }
        )

    by_path = {file.path: file for file in coverage.files}
    files = [
        {
            "path": path,
            "lines_total": by_path[path].lines_total,
            "lines_covered": by_path[path].lines_covered,
            "percent": by_path[path].percent,
        }
        for path in sorted(referenced)
        if path in by_path
    ]

    evidence = {
        "schema": EVIDENCE_SCHEMA,
        "coverage": {
            "source": {
                "format": coverage.fmt,
                "digest": coverage.digest,
                "lines_total": coverage.lines_total,
                "lines_covered": coverage.lines_covered,
            },
            "files": files,
            "findings": annotated,
            "summary": {
                "findings": len(annotated),
                "findings_on_covered_lines": on_covered,
                "findings_with_unknown_coverage": unknown,
                "files_with_findings": len(files),
                # True only when every fix site we could resolve was executed and
                # the rule still fails. Those findings are not test failures --
                # they are the shape tests cannot express.
                "does_not_discriminate": bool(findings)
                and known_fix_sites > 0
                and known_fix_sites == covered_fix_sites
                and unknown == 0,
            },
        },
        "report": report_to_dict(report),
    }
    return evidence


__all__ = ["EVIDENCE_SCHEMA", "evidence_to_dict"]
