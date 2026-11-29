"""Finding/report data model shared by the engine, reporter and tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

SEVERITIES = ("error", "warning", "info")


def severity_counts(findings: Iterable[Finding]) -> dict[str, int]:
    """Count findings per severity, including the severities that are absent.

    The single implementation, called by :meth:`Report.severity_counts` and by the
    external-scanner summary in ``cli.external``. Duplicating this counting loop
    was caught by the gate's own ``S002_SINGLE_DISPATCH_SOURCE`` rule -- which is
    the rule working exactly as advertised: the third copy would have drifted.
    """
    counts = dict.fromkeys(SEVERITIES, 0)
    for finding in findings:
        counts[finding.severity] = counts.get(finding.severity, 0) + 1
    return counts


@dataclass(frozen=True)
class Finding:
    rule_id: str
    severity: str
    message: str
    path: str
    line: int
    unit: str
    language: str
    confidence: str
    remediation: str = ""
    #: Ordered list of ``path:line unit`` hops explaining the finding.
    trace: tuple[str, ...] = ()
    snippet: tuple[str, ...] = ()
    #: Where a fix actually belongs, as ``path:line unit``. Several findings can
    #: share one fix site; that is the whole point of the gate's report.
    fix_site: str = ""

    @property
    def sort_key(self) -> tuple:
        return (self.path, self.line, self.rule_id, self.unit)

    def location(self) -> str:
        return f"{self.path}:{self.line}"


@dataclass
class ScanMeta:
    """Everything needed to reproduce a decision byte-for-byte."""

    engine_name: str
    engine_version: str
    greenci_version: str
    rules_digest: str
    rule_ids: tuple[str, ...]
    files_scanned: tuple[str, ...] = ()
    files_skipped: tuple[str, ...] = ()
    parse_errors: tuple[str, ...] = ()
    units_analyzed: int = 0


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    meta: ScanMeta | None = None

    def severity_counts(self) -> dict[str, int]:
        return severity_counts(self.findings)

    def sorted_findings(self) -> list[Finding]:
        return sorted(self.findings, key=lambda f: f.sort_key)

    def fix_sites(self) -> list[str]:
        """Distinct places a fix must be applied.

        This is the number that separates a good patch from a bad one: three
        unprotected paths with one shared fix site is a one-line change; three
        paths with three fix sites is three chances to miss one next time.
        """
        return sorted({f.fix_site for f in self.findings if f.fix_site})

    def failed(self, fail_on: str = "error") -> bool:
        order = {"info": 0, "warning": 1, "error": 2}
        threshold = order.get(fail_on, 2)
        return any(order.get(f.severity, 2) >= threshold for f in self.findings)
