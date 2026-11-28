"""core - the deterministic linting engine behind the greenci quality gate.

Same code + same rules + same engine version  =>  same decision.

This package owns the engine, the language extractors, the declarative rule
loader and the report model. It has no command-line or HTTP surface; those live
in the ``cli`` and ``rest`` packages, which depend on this one.
"""

from __future__ import annotations

from ._meta import ENGINE_NAME, ENGINE_VERSION, __version__
from .engine import CallGraph, Engine, scan
from .findings import Finding, Report, ScanMeta
from .reporting import REPORT_SCHEMA, report_to_dict, report_to_json
from .rules import RULES_DIR, Rule, RuleError, load_rules, ruleset_digest

__all__ = [
    "__version__",
    "ENGINE_NAME",
    "ENGINE_VERSION",
    "CallGraph",
    "Engine",
    "Finding",
    "REPORT_SCHEMA",
    "RULES_DIR",
    "Report",
    "Rule",
    "RuleError",
    "ScanMeta",
    "load_rules",
    "report_to_dict",
    "report_to_json",
    "ruleset_digest",
    "scan",
]
