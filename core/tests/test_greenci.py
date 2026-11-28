"""Tests for the gate itself.

The brief requires: "Add unit tests that invoke the CLI with a temporary
directory containing a deliberately bad dispatch call and assert that the exit
code is non-zero and that the reported rule ID matches S001_SHIPPING_LABEL."
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from core.greenci.cli import EXIT_ERROR, EXIT_FINDINGS, EXIT_OK, main
from core.greenci.engine import Engine
from core.greenci.rules import RuleError, load_rules, ruleset_digest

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
# CLI contract (the required test)
# --------------------------------------------------------------------------- #


def test_cli_fails_on_bad_dispatch(tmp_path, capsys):
    root = tmp_path / "src"
    root.mkdir()
    _write(root, BAD_DISPATCH)

    code = main(["lint", "--path", str(root)])
    out = capsys.readouterr().out

    assert code == EXIT_FINDINGS, "a deliberately bad dispatch must fail the gate"
    assert RULE_ID in out, "the finding must name the violated rule"
    assert "FAIL" in out


def test_cli_passes_on_guarded_dispatch(tmp_path, capsys):
    root = tmp_path / "src"
    root.mkdir()
    _write(root, GOOD_DISPATCH)

    code = main(["lint", "--path", str(root)])
    out = capsys.readouterr().out

    assert code == EXIT_OK, out
    assert "PASS" in out


def test_cli_detects_guard_after_dispatch(tmp_path, capsys):
    """A guard placed after the release is not protection."""
    root = tmp_path / "src"
    root.mkdir()
    _write(root, FAKE_FIX)

    code = main(["lint", "--path", str(root)])
    out = capsys.readouterr().out

    assert code == EXIT_FINDINGS
    assert RULE_ID in out


def test_cli_json_is_machine_readable(tmp_path, capsys):
    root = tmp_path / "src"
    root.mkdir()
    _write(root, BAD_DISPATCH)

    code = main(["lint", "--path", str(root), "--format", "json"])
    payload = json.loads(capsys.readouterr().out)

    assert code == EXIT_FINDINGS
    assert payload["schema"] == "greenci.report/1"
    assert payload["tool"]["name"] == "greenci"
    ids = [f["rule_id"] for f in payload["findings"]]
    assert RULE_ID in ids
    # Reproducibility fields must always be present.
    repro = payload["reproducibility"]
    assert repro["rules_digest"]
    assert repro["engine_version"] if "engine_version" in repro else payload["tool"]["engine_version"]


def test_cli_sarif_output(tmp_path, capsys):
    root = tmp_path / "src"
    root.mkdir()
    _write(root, BAD_DISPATCH)

    code = main(["lint", "--path", str(root), "--format", "sarif"])
    payload = json.loads(capsys.readouterr().out)

    assert code == EXIT_FINDINGS
    assert payload["version"] == "2.1.0"
    results = payload["runs"][0]["results"]
    assert results and results[0]["ruleId"] == RULE_ID


def test_cli_missing_path_is_an_error_not_a_pass(tmp_path, capsys):
    code = main(["lint", "--path", str(tmp_path / "does-not-exist")])
    assert code == EXIT_ERROR
    assert "not found" in capsys.readouterr().err


def test_cli_fail_on_is_honoured(tmp_path, capsys):
    root = tmp_path / "src"
    root.mkdir()
    _write(root, BAD_DISPATCH)

    assert main(["lint", "--path", str(root), "--fail-on", "error"]) == EXIT_FINDINGS
    capsys.readouterr()


def test_cli_no_command_prints_help(capsys):
    assert main([]) == EXIT_ERROR
    assert "usage: greenci" in capsys.readouterr().out.lower()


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


def test_json_report_identical_across_runs(tmp_path, capsys):
    root = tmp_path / "src"
    root.mkdir()
    _write(root, BAD_DISPATCH)

    main(["lint", "--path", str(root), "--format", "json"])
    first = capsys.readouterr().out
    main(["lint", "--path", str(root), "--format", "json"])
    second = capsys.readouterr().out

    assert first == second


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
# explain / list-rules / version
# --------------------------------------------------------------------------- #


def test_explain_shows_evidence(tmp_path, capsys):
    root = tmp_path / "src"
    root.mkdir()
    _write(root, BAD_DISPATCH)

    code = main(["explain", "--rule", RULE_ID, "--path", str(root)])
    out = capsys.readouterr().out

    assert code == EXIT_FINDINGS
    assert "guard_reachability" in out
    assert "reproduce:" in out
    assert "fix site:" in out


def test_explain_unknown_rule(tmp_path, capsys):
    code = main(["explain", "--rule", "NOPE", "--path", str(tmp_path)])
    assert code == EXIT_ERROR
    assert "unknown rule" in capsys.readouterr().err


def test_list_rules_lists_every_id(capsys):
    assert main(["list-rules"]) == EXIT_OK
    out = capsys.readouterr().out
    for rule in load_rules():
        assert rule.id in out


def test_version_reports_engine(capsys):
    assert main(["version"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "greenci" in out
    assert "engine" in out
    assert "digest" in out


def test_help_subcommand(capsys):
    assert main(["help"]) == EXIT_OK
    out = capsys.readouterr().out.lower()
    assert "usage: greenci" in out
    assert "exit codes" in out


# --------------------------------------------------------------------------- #
# Fail closed: a gate that cannot see must not report success
# --------------------------------------------------------------------------- #


def test_unparseable_file_fails_the_gate(tmp_path, capsys):
    root = tmp_path / "src"
    root.mkdir()
    (root / "broken.py").write_text("def oops(:\n    pass\n", encoding="utf-8")

    code = main(["lint", "--path", str(root)])
    out = capsys.readouterr().out

    assert code == EXIT_FINDINGS
    assert "GATE000_PARSE_ERROR" in out


def test_empty_tree_fails_the_gate(tmp_path, capsys):
    root = tmp_path / "src"
    root.mkdir()

    code = main(["lint", "--path", str(root)])
    out = capsys.readouterr().out

    assert code == EXIT_FINDINGS
    assert "GATE001_NO_SOURCES" in out


def test_generated_code_can_be_explicitly_excluded(tmp_path, capsys):
    root = tmp_path / "src"
    root.mkdir()
    _write(root, BAD_DISPATCH)
    (root / "generated.py").write_text("def oops(:\n", encoding="utf-8")

    # Without the exclusion, the broken file fails the run.
    assert main(["lint", "--path", str(root)]) == EXIT_FINDINGS
    capsys.readouterr()

    # Excluding it explicitly is the documented escape hatch.
    assert main(["lint", "--path", str(root), "--exclude", "generated.py"]) == EXIT_FINDINGS
    out = capsys.readouterr().out
    assert "GATE000_PARSE_ERROR" not in out
    assert RULE_ID in out
