"""Tests for the linting engine (``core``).

These exercise the engine directly. Anything asserting CLI behaviour (exit
codes, rendered output, argument parsing) belongs in ``cli/tests``.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from core.engine import Engine
from core.rules import Rule, RuleError, load_rules, ruleset_digest

RULE_ID = "S001_SHIPPING_LABEL"

BAD_DISPATCH = """
def require_shipping_label(order):
    if not order.get("shipping_label"):
        raise ValueError("no shipping label")


def dispatch(order):
    order["status"] = "dispatched"
    return order


def api_dispatch(order):
    return dispatch(order)
"""

GOOD_DISPATCH = """
def require_shipping_label(order):
    if not order.get("shipping_label"):
        raise ValueError("no shipping label")


def dispatch(order):
    require_shipping_label(order)
    order["status"] = "dispatched"
    return order


def portal_dispatch(order):
    return dispatch(order)


def api_dispatch(order):
    return dispatch(order)


def batch_dispatch(orders):
    return [dispatch(o) for o in orders]
"""

FAKE_FIX = """
def require_shipping_label(order):
    if not order.get("shipping_label"):
        raise ValueError("no shipping label")


def dispatch(order):
    order["status"] = "dispatched"
    require_shipping_label(order)
    return order
"""


def _write(path: Path, source: str) -> Path:
    """Write ``source`` to ``path``.

    A directory is accepted for convenience and receives ``app.py``; explicit
    file paths are used as-is. Parent directories are created as needed.
    """
    if path.suffix == "":
        path = path / "app.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# The rule the gate exists for
# --------------------------------------------------------------------------- #


def test_unguarded_dispatch_is_reported(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    _write(root, BAD_DISPATCH)

    report = Engine().scan(root)
    ids = [f.rule_id for f in report.findings]

    assert RULE_ID in ids, "a deliberately bad dispatch must be reported"
    assert report.failed()


def test_guarded_dispatch_passes(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    _write(root, GOOD_DISPATCH)

    report = Engine().scan(root)

    assert report.findings == []
    assert not report.failed()


def test_guard_after_dispatch_is_still_reported(tmp_path):
    """A guard placed after the release is not protection."""
    root = tmp_path / "src"
    root.mkdir()
    _write(root, FAKE_FIX)

    report = Engine().scan(root)

    assert RULE_ID in [f.rule_id for f in report.findings]


def test_guard_on_intermediate_hop_protects_the_dispatch(tmp_path):
    """A guard in a wrapper protects paths that pass through that wrapper."""
    root = tmp_path / "src"
    root.mkdir()
    _write(
        root,
        """
        def require_shipping_label(order):
            if not order.get("shipping_label"):
                raise ValueError("no shipping label")


        def dispatch(order):
            order["status"] = "dispatched"
            return order


        def portal_dispatch(order):
            require_shipping_label(order)
            return dispatch(order)


        def api_dispatch(order):
            return portal_dispatch(order)
        """,
    )

    report = Engine().scan(root)

    assert report.findings == []
    assert not report.failed()


# --------------------------------------------------------------------------- #
# Determinism
# --------------------------------------------------------------------------- #


def test_scan_is_deterministic(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    _write(root, BAD_DISPATCH)
    _write(tmp_path / "src" / "other.py", GOOD_DISPATCH)

    first = Engine().scan(root)
    second = Engine().scan(root)

    assert [f.sort_key for f in first.sorted_findings()] == [
        f.sort_key for f in second.sorted_findings()
    ]
    assert first.meta.files_scanned == second.meta.files_scanned
    assert first.meta.rules_digest == second.meta.rules_digest


def test_rules_digest_is_stable():
    assert ruleset_digest(load_rules()) == ruleset_digest(load_rules())


# --------------------------------------------------------------------------- #
# Action markers: one action, many spellings
# --------------------------------------------------------------------------- #

MARKER_RULE = Rule(
    id="T900_MARKER",
    title="Refund marker probe",
    kind="guard_reachability",
    severity="error",
    languages=("python",),
    message="probe",
    remediation="probe",
    target=("issue_refund",),
    guards=("require_audit_actor",),
    action_markers=('status = "refunded"',),
)


@pytest.mark.parametrize(
    "write",
    [
        'status = "refunded"',
        'payment.status = "refunded"',
        'payment["status"] = "refunded"',
        'self.ledger["status"] = "refunded"',
    ],
)
def test_generic_marker_matches_every_spelling(tmp_path, write):
    """``status = "refunded"`` must see ``payment["status"] = "refunded"``.

    A bare ``\\w+`` stood in for each identifier in the marker, so it matched
    ``payment.status`` but not the subscript form. A marker that misses the real
    write under-reports the action, and a gate that misses an action reports
    success for code that performs it - the false negative this exists to stop.
    """
    root = tmp_path / "src"
    root.mkdir()
    _write(
        root,
        f"""
        def issue_refund(payment):
            {write}
            return payment
        """,
    )

    report = Engine(rules=[MARKER_RULE]).scan(root)

    assert [f.rule_id for f in report.findings] == ["T900_MARKER"]


def test_generic_marker_does_not_match_another_value(tmp_path):
    """Widening the receiver must not widen the value."""
    root = tmp_path / "src"
    root.mkdir()
    _write(
        root,
        """
        def issue_refund(payment):
            payment["status"] = "queued"
            return payment
        """,
    )

    report = Engine(rules=[MARKER_RULE]).scan(root)

    assert report.findings == []


def test_specific_marker_still_requires_its_subscript(tmp_path):
    """A marker that names a subscript keeps demanding one."""
    rule = Rule(
        id="T901_MARKER",
        title="Subscript marker probe",
        kind="guard_reachability",
        severity="error",
        languages=("python",),
        message="probe",
        remediation="probe",
        target=("issue_refund",),
        guards=("require_audit_actor",),
        action_markers=('payment["status"] = "refunded"',),
    )
    root = tmp_path / "src"
    root.mkdir()
    _write(
        root,
        """
        def issue_refund(entry):
            entry["state"] = "refunded"
            return entry
        """,
    )

    report = Engine(rules=[rule]).scan(root)

    assert report.findings == []


# --------------------------------------------------------------------------- #
# Fix-site accounting (the Patch A vs Patch B signal)
# --------------------------------------------------------------------------- #


def test_one_shared_guard_reports_one_fix_site(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    _write(root, BAD_DISPATCH)
    report = Engine().scan(root)

    # api_dispatch delegates and dispatch performs the action: one place to fix.
    assert len(report.fix_sites()) == 1


def test_three_copies_report_three_fix_sites(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    _write(
        root,
        """
        def portal_dispatch(order):
            order["status"] = "dispatched"
            return order


        def api_dispatch(order):
            order["status"] = "dispatched"
            return order


        def batch_dispatch(orders):
            out = []
            for o in orders:
                o["status"] = "dispatched"
                out.append(o)
            return out
        """,
    )
    report = Engine().scan(root)
    assert len(report.fix_sites()) == 3


def test_duplicated_bodies_are_reported(tmp_path):
    """S002: identical logic under different names is the drift the gate catches."""
    root = tmp_path / "src"
    root.mkdir()
    _write(
        root,
        """
        def portal_release(order):
            label = order.get("shipping_label")
            if not label:
                raise ValueError("no label")
            order["status"] = "released"
            order["trace"] = "portal"
            return order


        def api_release(order):
            label = order.get("shipping_label")
            if not label:
                raise ValueError("no label")
            order["status"] = "released"
            order["trace"] = "portal"
            return order
        """,
    )
    report = Engine().scan(root)
    dup_findings = [f for f in report.findings if f.rule_id == "S002_SINGLE_DISPATCH_SOURCE"]

    assert len(dup_findings) == 1, "the two identical bodies must be paired"
    assert "[canonical]" in dup_findings[0].trace[0]
    assert "[copy]" in dup_findings[0].trace[1]


def test_distinct_bodies_are_not_duplicates(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    _write(
        root,
        """
        def portal_release(order):
            label = order.get("shipping_label")
            if not label:
                raise ValueError("no label")
            order["status"] = "released"
            return order


        def audit_release(order):
            if order.get("status") != "released":
                raise ValueError("wrong state")
            order["audited"] = True
            return order
        """,
    )
    report = Engine().scan(root)
    assert not [f for f in report.findings if f.rule_id == "S002_SINGLE_DISPATCH_SOURCE"]


# --------------------------------------------------------------------------- #
# Rule validation fails loudly
# --------------------------------------------------------------------------- #


def test_bad_rule_file_is_rejected(tmp_path):
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "bad.yaml").write_text("rules:\n  - id: X\n    kind: nope\n    message: m\n")

    with pytest.raises(RuleError, match="unknown kind"):
        load_rules(rules)


def test_duplicate_rule_id_is_rejected(tmp_path):
    rules = tmp_path / "rules"
    rules.mkdir()
    body = "rules:\n  - id: DUP\n    kind: single_source\n    message: m\n"
    (rules / "a.yaml").write_text(body)
    (rules / "b.yaml").write_text(body)

    with pytest.raises(RuleError, match="duplicate rule id"):
        load_rules(rules)


def test_empty_rules_dir_is_an_error(tmp_path):
    rules = tmp_path / "rules"
    rules.mkdir()
    with pytest.raises(RuleError, match="no rule files"):
        load_rules(rules)


# --------------------------------------------------------------------------- #
# Fail closed: a gate that cannot see must not report success
# --------------------------------------------------------------------------- #


def test_unparseable_file_reports_a_gate_finding(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    (root / "broken.py").write_text("def oops(:\n    pass\n", encoding="utf-8")

    report = Engine().scan(root)

    assert "GATE000_PARSE_ERROR" in [f.rule_id for f in report.findings]
    assert report.failed()


def test_empty_tree_reports_a_gate_finding(tmp_path):
    root = tmp_path / "src"
    root.mkdir()

    report = Engine().scan(root)

    assert "GATE001_NO_SOURCES" in [f.rule_id for f in report.findings]
    assert report.failed()


def test_generated_code_can_be_explicitly_excluded(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    _write(root, BAD_DISPATCH)
    (root / "generated.py").write_text("def oops(:\n", encoding="utf-8")

    # Without the exclusion, the broken file is reported.
    assert "GATE000_PARSE_ERROR" in [f.rule_id for f in Engine().scan(root).findings]

    # Excluding it explicitly is the documented escape hatch.
    report = Engine().scan(root, exclude=("generated.py",))
    assert "GATE000_PARSE_ERROR" not in [f.rule_id for f in report.findings]
    assert RULE_ID in [f.rule_id for f in report.findings]
