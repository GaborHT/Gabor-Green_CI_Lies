"""Declarative rule loading and validation.

Rules live in ``greenci/rules/*.yaml``. They are data, not code: a reviewer can
read a rule, predict the finding and check the output by hand. Every rule file
is validated on load so a typo fails loudly instead of silently passing code.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

RULES_DIR = Path(__file__).resolve().parent / "rules"

SUPPORTED_KINDS = {
    # A guarded operation must be reachable-protected from every entry point.
    "guard_reachability",
    # The same implementation must not be copy-pasted into several units.
    "single_source",
    # Certain calls are forbidden (e.g. bypassing the core library).
    "forbidden_call",
}

SUPPORTED_SEVERITIES = {"error", "warning", "info"}


class RuleError(Exception):
    """Raised when a rule file is malformed. Never downgraded to a warning."""


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    kind: str
    severity: str
    languages: tuple[str, ...]
    message: str
    remediation: str
    #: The operation that must be protected, or the call that is forbidden.
    target: tuple[str, ...] = ()
    #: Calls that satisfy the rule when reachable from an entry point.
    guards: tuple[str, ...] = ()
    #: Literal substrings that mark the side effect being protected. The guard
    #: must appear *before* the first of these, so a guard placed after the
    #: release does not count as protection.
    action_markers: tuple[str, ...] = ()
    #: How many call-graph hops to follow when looking for a guard.
    max_depth: int = 4
    #: Extra human-readable hint shown with a finding.
    evidence_hint: str = ""
    source_file: str = ""
    raw: dict[str, Any] = field(default_factory=dict, compare=False)

    def applies_to(self, language: str) -> bool:
        return "*" in self.languages or language in self.languages


def _as_str_tuple(value: Any, field_name: str, rule_id: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, Iterable):
        items = tuple(str(v) for v in value)
        if not items:
            raise RuleError(f"rule {rule_id!r}: '{field_name}' must not be empty")
        return items
    raise RuleError(f"rule {rule_id!r}: '{field_name}' must be a string or list")


def parse_rule(data: dict[str, Any], source_file: str) -> Rule:
    rule_id = str(data.get("id", "")).strip()
    if not rule_id:
        raise RuleError(f"{source_file}: rule is missing 'id'")

    kind = str(data.get("kind", "")).strip()
    if kind not in SUPPORTED_KINDS:
        raise RuleError(
            f"rule {rule_id!r}: unknown kind {kind!r}; expected one of {sorted(SUPPORTED_KINDS)}"
        )

    severity = str(data.get("severity", "error")).strip().lower()
    if severity not in SUPPORTED_SEVERITIES:
        raise RuleError(
            f"rule {rule_id!r}: unknown severity {severity!r}; expected one of "
            f"{sorted(SUPPORTED_SEVERITIES)}"
        )

    target = _as_str_tuple(data.get("target"), "target", rule_id)
    guards = _as_str_tuple(data.get("guards"), "guards", rule_id)
    action_markers = _as_str_tuple(data.get("action_markers"), "action_markers", rule_id)
    if kind == "guard_reachability" and not target:
        raise RuleError(f"rule {rule_id!r}: 'target' is required for guard_reachability")
    if kind == "guard_reachability" and not guards:
        raise RuleError(f"rule {rule_id!r}: 'guards' is required for guard_reachability")
    if kind == "forbidden_call" and not target:
        raise RuleError(f"rule {rule_id!r}: 'target' is required for forbidden_call")

    try:
        max_depth = int(data.get("max_depth", 4))
    except (TypeError, ValueError) as exc:
        raise RuleError(f"rule {rule_id!r}: 'max_depth' must be an integer") from exc
    if max_depth < 0:
        raise RuleError(f"rule {rule_id!r}: 'max_depth' must be >= 0")

    languages = _as_str_tuple(data.get("languages", "*"), "languages", rule_id)
    languages = tuple(lang.lower() for lang in languages)

    message = str(data.get("message", "")).strip()
    if not message:
        raise RuleError(f"rule {rule_id!r}: 'message' is required")

    return Rule(
        id=rule_id,
        title=str(data.get("title", rule_id)).strip(),
        kind=kind,
        severity=severity,
        languages=languages,
        message=message,
        remediation=str(data.get("remediation", "")).strip(),
        target=target,
        guards=guards,
        action_markers=action_markers,
        max_depth=max_depth,
        evidence_hint=str(data.get("evidence_hint", "")).strip(),
        source_file=source_file,
        raw=dict(data),
    )


def load_rule_file(path: Path) -> list[Rule]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuleError(f"cannot read rule file {path}: {exc}") from exc
    try:
        payload = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise RuleError(f"{path}: invalid YAML: {exc}") from exc

    if not isinstance(payload, dict):
        raise RuleError(f"{path}: top level must be a mapping with a 'rules' list")
    entries = payload.get("rules")
    if not isinstance(entries, list) or not entries:
        raise RuleError(f"{path}: expected a non-empty 'rules' list")

    rules: list[Rule] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise RuleError(f"{path}: every entry in 'rules' must be a mapping")
        rules.append(parse_rule(entry, path.name))
    return rules


def load_rules(rules_dir: Path | None = None) -> list[Rule]:
    """Load every ``*.yaml`` rule file from ``rules_dir``, sorted by path."""
    directory = Path(rules_dir) if rules_dir else RULES_DIR
    if not directory.is_dir():
        raise RuleError(f"rules directory not found: {directory}")

    files = sorted(directory.glob("*.yaml"))
    if not files:
        raise RuleError(f"no rule files (*.yaml) found in {directory}")

    rules: list[Rule] = []
    seen: dict[str, str] = {}
    for path in files:
        for rule in load_rule_file(path):
            if rule.id in seen:
                raise RuleError(
                    f"duplicate rule id {rule.id!r} in {path.name} (already defined in {seen[rule.id]})"
                )
            seen[rule.id] = path.name
            rules.append(rule)

    rules.sort(key=lambda r: r.id)
    return rules


def ruleset_digest(rules: Iterable[Rule]) -> str:
    """Stable fingerprint of the rule set, for reproducibility reporting."""
    parts = []
    for rule in sorted(rules, key=lambda r: r.id):
        parts.append(
            "|".join(
                [
                    rule.id,
                    rule.kind,
                    rule.severity,
                    ",".join(rule.languages),
                    ",".join(rule.target),
                    ",".join(rule.action_markers),
                    ",".join(rule.guards),
                    str(rule.max_depth),
                ]
            )
        )
    blob = "\n".join(parts).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]
