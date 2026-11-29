"""Tests for the ``cli`` package: the stable command-line contract.

Exit codes, rendered formats and argument handling are API. They are asserted
here, against ``cli.cli.main``, so the engine package stays free of CLI imports.

The brief requires: "Add unit tests that invoke the CLI with a temporary
directory containing a deliberately bad dispatch call and assert that the exit
code is non-zero and that the reported rule ID matches S001_SHIPPING_LABEL."
That is :func:`test_cli_fails_on_bad_dispatch`.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from cli.cli import EXIT_ERROR, EXIT_FINDINGS, EXIT_OK, main
from core.rules import load_rules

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


def test_cli_missing_path_is_an_error_not_a_pass(tmp_path, capsys):
    code = main(["lint", "--path", str(tmp_path / "does-not-exist")])
    assert code == EXIT_ERROR
    assert "not found" in capsys.readouterr().err


def test_cli_malformed_rules_are_an_error_not_a_pass(tmp_path, capsys):
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "bad.yaml").write_text(
        "rules:\n  - id: BAD\n    kind: nope\n    message: broken\n",
        encoding="utf-8",
    )

    code = main(["lint", "--path", str(tmp_path), "--rules", str(rules)])

    assert code == EXIT_ERROR
    error = capsys.readouterr().err
    assert "rule error" in error
    assert "unknown kind" in error


def test_cli_rejects_negative_max_findings(tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(["lint", "--path", str(tmp_path), "--max-findings", "-1"])

    assert exc.value.code == 2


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
# Report formats
# --------------------------------------------------------------------------- #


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


def test_json_report_identical_across_runs(tmp_path, capsys):
    root = tmp_path / "src"
    root.mkdir()
    _write(root, BAD_DISPATCH)

    main(["lint", "--path", str(root), "--format", "json"])
    first = capsys.readouterr().out
    main(["lint", "--path", str(root), "--format", "json"])
    second = capsys.readouterr().out

    assert first == second


def test_json_output_is_the_shared_core_document(tmp_path, capsys):
    """The CLI must not re-implement the schema the REST wrapper also serves."""
    from core import report_to_dict
    from core.engine import Engine

    root = tmp_path / "src"
    root.mkdir()
    _write(root, BAD_DISPATCH)

    main(["lint", "--path", str(root), "--format", "json"])
    payload = json.loads(capsys.readouterr().out)

    assert payload == report_to_dict(Engine().scan(root))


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


def test_cli_detects_guard_after_dispatch(tmp_path, capsys):
    """A guard placed after the release is not protection."""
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
            require_shipping_label(order)
            return order
        """,
    )

    code = main(["lint", "--path", str(root)])
    out = capsys.readouterr().out
    assert code == EXIT_FINDINGS
    assert RULE_ID in out


def test_e2e_ci_flow_blocks_green_but_structurally_bad_patch(tmp_path, capsys):
    """A real patch, real pytest suite and the shipped CLI decision."""
    repo = Path(__file__).resolve().parents[2]
    demo = repo / "demo"

    violating = tmp_path / "violating"
    shutil.copytree(
        demo / "project",
        violating,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"),
    )
    subprocess.run(
        ["git", "apply", "-p1", str(demo / "patches" / "violating.patch")],
        cwd=violating,
        check=True,
        capture_output=True,
        text=True,
    )

    tests = subprocess.run(
        [sys.executable, "-m", "pytest", "tests", "-q"],
        cwd=violating,
        capture_output=True,
        text=True,
    )
    assert tests.returncode == 0, tests.stdout + tests.stderr

    violating_code = main([
        "lint",
        "--path",
        str(violating / "src"),
        "--rules",
        str(demo / "rules"),
    ])
    violating_output = capsys.readouterr().out

    assert violating_code == EXIT_FINDINGS
    assert "D001_AUDIT_LOG_BEFORE_REFUND" in violating_output

    good = tmp_path / "good"
    shutil.copytree(
        demo / "project",
        good,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"),
    )
    subprocess.run(
        ["git", "apply", "-p1", str(demo / "patches" / "good.patch")],
        cwd=good,
        check=True,
        capture_output=True,
        text=True,
    )

    good_code = main([
        "lint",
        "--path",
        str(good / "src"),
        "--rules",
        str(demo / "rules"),
    ])
    good_output = capsys.readouterr().out

    assert good_code == EXIT_OK, good_output
    assert "PASS" in good_output
