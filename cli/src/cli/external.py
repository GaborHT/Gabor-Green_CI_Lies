"""External scanner adapter: breadth without giving up reachability evidence.

The engine in :mod:`core` answers one question: *is this business rule applied on
every path that reaches the operation?* It answers it by walking a call graph, and
it does so with no network, no subprocess and no I/O beyond reading sources --
which is why a decision is reproducible.

An external scanner answers a different question. It has no call graph, so it
cannot say "the portal, API and batch all reach this call". It brings breadth --
style, security and idiom rules that mature tools already have -- and nothing
else. That asymmetry is the whole design constraint here:

    External findings arrive visibly weaker than engine findings, never
    silently equivalent.

Concretely, an external finding carries no ``trace`` and no ``fix_site``. It is
rendered in its own section, marked ``evidence: external`` in SARIF, and it never
contributes to the engine's fix-site count.

Three invariants follow from that, and each has a test:

1. **A missing or broken tool is never a pass.** If the scanner is absent, times
   out, or emits something we cannot trust, the run exits ``2`` with a message
   naming the cause. This mirrors ``GATE000_PARSE_ERROR``: a file the gate cannot
   read is a blind spot, not a pass. A gate that quietly skips an absent scanner
   is a green CI lie with extra steps.
2. **External findings can only add, never subtract.** The engine report is
   embedded verbatim; nothing but ``decision`` is affected.
3. **Deterministic or not at all.** Canonical sort order, recorded tool version,
   no timestamps, no floats, no absolute paths.

A note on digests: the raw JSON some scanners emit contains wall-clock timings, so
hashing the raw bytes is *not* stable between runs. :func:`_stable_payload` strips
the volatile keys before hashing, and the digest is documented as a digest of the
canonical payload rather than of the byte stream.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from core.findings import severity_counts as _severity_counts

#: Combined-document schema identifier.
COMBINED_SCHEMA = "greenci.combined/1"

#: The only external tools wired up so far.
SUPPORTED_TOOLS = ("semgrep",)

#: Severities the rest of the system understands, weakest first.
SEVERITY_ORDER = {"info": 0, "warning": 1, "error": 2}

#: Keys a scanner may emit that change between identical runs. They are dropped
#: before hashing so ``payload_digest`` stays stable. ``paths`` is deliberately
#: *not* here: it is genuine evidence (which files were scanned) and was observed
#: to be byte-stable across runs.
VOLATILE_KEYS = ("time", "profiling_results", "stats")

#: The sentence every human-facing surface repeats. External findings carry no
#: call-graph evidence, and a reviewer must never have to infer that.
EVIDENCE_NOTE = (
    "External findings only. They carry no call-graph evidence: no trace, no fix "
    "site."
)


class ExternalToolError(Exception):
    """The tool could not run, or its output could not be trusted."""


@dataclass(frozen=True)
class ExternalFinding:
    """One finding produced by an external scanner."""

    tool: str
    tool_version: str
    rule_id: str
    severity: str
    message: str
    path: str
    line: int
    #: Tool-specific extras worth keeping for a reviewer. Strings only.
    detail: tuple[str, ...] = ()

    @property
    def sort_key(self) -> tuple:
        return (self.path, self.line, self.rule_id, self.message)

    def to_dict(self) -> dict:
        return {
            "tool": self.tool,
            "rule_id": self.rule_id,
            "severity": self.severity,
            "message": self.message,
            "path": self.path,
            "line": self.line,
            "tool_version": self.tool_version,
            "detail": list(self.detail),
        }


@dataclass(frozen=True)
class ExternalRun:
    """The outcome of one external scanner invocation."""

    tool: str
    tool_version: str
    #: Exactly what was executed, so a reviewer can copy and re-run it. No
    #: absolute interpreter paths: the tool is named, not located.
    command: tuple[str, ...]
    findings: tuple[ExternalFinding, ...]
    #: sha256 of the *canonical* payload (volatile keys removed), 16 hex chars.
    digest: str
    #: Whether the tool version was checked against ``--expect-external-version``.
    #: ``None`` means no pin was requested; reporting that as ``True`` would claim
    #: a check that never happened. ``False`` is unreachable on the success path,
    #: because a mismatch exits ``2`` before a run is ever built.
    version_pin_ok: bool | None = None

    def failed(self, fail_on: str) -> bool:
        threshold = SEVERITY_ORDER.get(fail_on, SEVERITY_ORDER["error"])
        return any(
            SEVERITY_ORDER.get(finding.severity, SEVERITY_ORDER["error"]) >= threshold
            for finding in self.findings
        )


# --------------------------------------------------------------------------- #
# Normalisation helpers
# --------------------------------------------------------------------------- #
def normalise_path(raw: str, root: str | None = None) -> str:
    """Express ``raw`` relative to ``root`` with ``/`` separators.

    Raises :class:`ExternalToolError` when the path escapes the scan root: keeping
    an absolute path would make the decision depend on where the repository is
    checked out, and silently rewriting it would hide that the tool reported
    something outside the tree we asked about.
    """
    text = str(raw).replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    if not root:
        return text

    base = str(root).replace("\\", "/").rstrip("/")
    if not base:
        return text
    if text == base:
        return ""
    if text.startswith(base + "/"):
        return text[len(base) + 1 :]
    if not text.startswith("/"):
        # Relative to the root -- the scanner ran with cwd=root. Still verify it
        # does not climb out with "..", which is relative but not contained.
        try:
            resolved = (Path(base) / text).resolve()
            resolved.relative_to(Path(base).resolve())
        except ValueError:
            raise ExternalToolError(
                f"result path {raw!r} is outside the scan root {root!r}; refusing "
                f"to record it, because the decision must not depend on where the "
                f"repository is checked out"
            ) from None
        return text
    raise ExternalToolError(
        f"result path {raw!r} is outside the scan root {root!r}; refusing to "
        f"record it, because the decision must not depend on where the "
        f"repository is checked out"
    )


def normalise_severity(raw: str, tool: str) -> str:
    """Map a tool's severity onto ``error`` / ``warning`` / ``info``.

    Total by construction: an unmappable value raises rather than defaulting,
    because a silent default would quietly change whether a finding fails the
    gate.
    """
    key = str(raw).strip().lower()
    mapping = {
        # Generic
        "error": "error",
        "warning": "warning",
        "warn": "warning",
        "info": "info",
        "note": "info",
        # Semgrep's ladder
        "critical": "error",
        "high": "error",
        "medium": "warning",
        "low": "warning",
        "inventory": "info",
        "experiment": "info",
    }
    if key not in mapping:
        raise ExternalToolError(
            f"{tool}: unmappable severity {raw!r}. Known values: "
            f"{', '.join(sorted(mapping))}. Refusing to guess -- the mapping is "
            f"what decides whether a finding fails the gate."
        )
    return mapping[key]


def _stable_payload(payload: Mapping) -> dict:
    """Drop the keys that differ between identical runs."""
    return {key: value for key, value in payload.items() if key not in VOLATILE_KEYS}


def payload_digest(payload: Mapping) -> str:
    """Digest of the canonical payload (volatile keys removed), 16 hex chars."""
    canonical = json.dumps(_stable_payload(payload), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def parse_version_pins(specs: Iterable[str]) -> dict[str, str]:
    """Parse ``tool==version`` specs into a mapping.

    A malformed spec is a usage error rather than something to ignore: a typo in
    a pin must not silently disable the determinism check.
    """
    pins: dict[str, str] = {}
    for spec in specs:
        tool, sep, version = str(spec).partition("==")
        tool, version = tool.strip(), version.strip()
        if not sep or not tool or not version:
            raise ExternalToolError(
                f"invalid --expect-external-version {spec!r}; expected the form "
                f"'tool==version', for example 'semgrep==1.187.0'"
            )
        pins[tool] = version
    return pins


# --------------------------------------------------------------------------- #
# Combined document
# --------------------------------------------------------------------------- #
def build_combined_document(
    engine_report: Mapping,
    runs: Sequence[ExternalRun],
    *,
    fail_on: str,
    engine_failed: bool,
    exit_code: int,
) -> dict:
    """Assemble ``greenci.combined/1``.

    ``engine_report`` is embedded untouched: not reordered, not filtered, not
    extended. The engine's own verdict stays readable in
    ``engine_report.summary.failed``; the combined decision lives in
    ``decision`` so the two never get confused.
    """
    external_findings = sorted(
        (finding for run in runs for finding in run.findings),
        key=lambda f: f.sort_key,
    )
    threshold = SEVERITY_ORDER.get(fail_on, SEVERITY_ORDER["error"])
    external_failed = any(
        SEVERITY_ORDER.get(finding.severity, SEVERITY_ORDER["error"]) >= threshold
        for finding in external_findings
    )

    decided_by = sorted(
        name
        for name, failed in (("engine", engine_failed), ("external", external_failed))
        if failed
    )

    return {
        "schema": COMBINED_SCHEMA,
        "engine_report": dict(engine_report),
        "external": {
            "tools": [
                {
                    "tool": run.tool,
                    "tool_version": run.tool_version,
                    "command": list(run.command),
                    "payload_digest": run.digest,
                    "findings": len(run.findings),
                    "version_pin_ok": run.version_pin_ok,
                }
                for run in runs
            ],
            "findings": [finding.to_dict() for finding in external_findings],
            "summary": {"counts": _severity_counts(external_findings)},
        },
        "decision": {
            "exit_code": exit_code,
            "fail_on": fail_on,
            "engine_failed": engine_failed,
            "external_failed": external_failed,
            "decided_by": decided_by,
            "note": EVIDENCE_NOTE,
        },
    }


def render_combined_json(document: Mapping) -> str:
    """Byte-stable rendering: same inputs, same bytes."""
    return json.dumps(document, indent=2, sort_keys=True)


def load_adapter(tool: str):
    """Import one adapter module by name.

    Lazy on purpose: a run without ``--external`` must not pay to import a tool
    wrapper it will never call, and the compatibility guarantee ("no
    ``--external`` means byte-identical output") is easier to keep when the code
    path is not even reachable.
    """
    if tool not in SUPPORTED_TOOLS:
        raise ExternalToolError(
            f"unsupported external tool {tool!r}; supported: "
            f"{', '.join(SUPPORTED_TOOLS)}"
        )
    from importlib import import_module

    return import_module(f".adapters.{tool}", package=__package__)


__all__ = [
    "COMBINED_SCHEMA",
    "EVIDENCE_NOTE",
    "SEVERITY_ORDER",
    "SUPPORTED_TOOLS",
    "ExternalFinding",
    "ExternalRun",
    "ExternalToolError",
    "build_combined_document",
    "load_adapter",
    "normalise_path",
    "normalise_severity",
    "parse_version_pins",
    "payload_digest",
    "render_combined_json",
]
