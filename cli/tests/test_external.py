"""Tests for the external scanner adapter and the composition layer.

Three classes of claim are checked here, and they map one-to-one onto the
invariants in :mod:`cli.external`:

1. **A missing or broken tool is never a pass.** Absent binary, timeout, unknown
   exit code, partial payload, unparseable JSON -- every one must exit ``2``.
2. **External findings can only add, never subtract.** The engine report inside
   the combined document must be byte-identical to the engine report produced
   without ``--external``, and the engine's fix-site count must not move.
3. **Deterministic or not at all.** The same payload hashes to the same digest,
   and the combined document is stable across runs.

The tests never invoke the real Semgrep. Every run goes through a fake binary
written into ``tmp_path`` and passed in explicitly, so the suite does not depend
on what is installed, or on a network, and cannot silently pass because a real
scanner happened to agree.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from cli import external
from cli.adapters import semgrep
from cli.cli import EXIT_ERROR, EXIT_FINDINGS, EXIT_OK, main
from cli.external import ExternalToolError

BAD_DISPATCH = """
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


def api_dispatch(order):
    return dispatch(order)
"""


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #


def _fake_tool(
    directory: Path,
    *,
    payload: dict | None = None,
    version: str = "1.187.0",
    exit_code: int = 0,
    sleep: float = 0.0,
    stderr: str = "",
    raw_stdout: str | None = None,
) -> Path:
    """Write an executable that imitates ``semgrep`` closely enough to test.

    ``--version`` prints ``version``; anything else prints ``payload`` as JSON on
    a chosen ``exit_code``. The fake is a real subprocess, not a mock, because
    the adapter's job *is* subprocess handling -- exit codes, timeouts and
    unreadable stdout are exactly what must be tested.

    ``raw_stdout`` bypasses JSON encoding entirely, for the malformed-output case.
    """
    directory.mkdir(parents=True, exist_ok=True)
    body = payload if payload is not None else {"results": [], "errors": []}
    emitted = raw_stdout if raw_stdout is not None else json.dumps(body)
    script = directory / "semgrep"
    script.write_text(
        f"""#!{sys.executable}
import sys, time
if "--version" in sys.argv:
    print({version!r})
    raise SystemExit(0)
if {sleep!r}:
    time.sleep({sleep!r})
sys.stderr.write({stderr!r})
sys.stdout.write({emitted!r})
raise SystemExit({exit_code!r})
""",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return directory


def _finding_payload(*, severity: str = "WARNING", message: str = "boom") -> dict:
    return {
        "results": [
            {
                "check_id": "test-rule",
                "path": "app.py",
                "start": {"line": 3, "col": 5},
                "extra": {
                    "message": message,
                    "severity": severity,
                    "metadata": {"category": "correctness"},
                },
            }
        ],
        "errors": [],
    }


@pytest.fixture(autouse=True)
def _isolated_environment(tmp_path: Path, monkeypatch):
    """Make the fake bin directory the *only* place a tool can be found.

    Two leaks had to be closed. The version cache is keyed by binary name, so it
    would answer a second fake with the first fake's version. More importantly, a
    real ``semgrep`` installed on this machine would be picked up ahead of the
    fake whenever a test forgot to put the fake on ``PATH`` -- and then the suite
    would be asserting against whatever version happens to be installed. The
    fake's shebang is an absolute interpreter path, so it needs nothing from
    ``PATH`` itself.
    """
    semgrep.reset_version_cache()
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    yield
    semgrep.reset_version_cache()


def _write(path: Path, source: str) -> Path:
    path = path / "app.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


@pytest.fixture
def rules_file(tmp_path: Path) -> Path:
    """A config path that exists; the fake scanner ignores its contents."""
    path = tmp_path / "rules" / "rule.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("rules: []\n", encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# 1. A missing or broken tool is never a pass
# --------------------------------------------------------------------------- #


def test_missing_binary_is_an_error_not_a_skip():
    """An absent scanner is a blind spot. It must never read as success."""
    with pytest.raises(ExternalToolError) as excinfo:
        semgrep.resolve_binary("definitely-not-a-real-tool-xyz")
    assert "not found on PATH" in str(excinfo.value)


def test_missing_binary_exits_two(tmp_path: Path, capsys):
    """End to end: the CLI reports exit 2, not 0 and not 1."""
    root = tmp_path / "src"
    _write(root, GOOD_DISPATCH)
    code = main(
        [
            "lint",
            "--path",
            str(root),
            "--external",
            "semgrep",
            "--external-config",
            str(tmp_path / "rules.yaml"),
        ]
    )
    assert code == EXIT_ERROR
    assert "not found on PATH" in capsys.readouterr().err


def test_version_mismatch_exits_two_naming_both_versions(tmp_path: Path, capsys, rules_file):
    fake = _fake_tool(tmp_path / "bin", version="1.187.0")
    root = tmp_path / "src"
    _write(root, GOOD_DISPATCH)
    code = main(
        [
            "lint",
            "--path",
            str(root),
            "--external",
            "semgrep",
            "--external-config",
            str(rules_file),
            "--expect-external-version",
            "semgrep==9.9.9",
        ]
    )
    assert code == EXIT_ERROR
    error = capsys.readouterr().err
    assert "9.9.9" in error and "1.187.0" in error
    assert fake  # the fake existed; the mismatch is genuine


def test_unknown_exit_code_is_an_error(tmp_path: Path, rules_file):
    """Semgrep 1.187.0 was observed to exit 0/1/2/7. Anything else is unknown."""
    _fake_tool(tmp_path / "bin", exit_code=42)
    paths = semgrep.paths(binary="semgrep", cwd=tmp_path.resolve(), target=".")
    with pytest.raises(ExternalToolError) as excinfo:
        semgrep.run([rules_file], paths)
    assert "exit 42" in str(excinfo.value)


def test_timeout_is_an_error(tmp_path: Path, rules_file):
    _fake_tool(tmp_path / "bin", sleep=5.0)
    paths = semgrep.paths(binary="semgrep", cwd=tmp_path.resolve(), target=".")
    with pytest.raises(ExternalToolError) as excinfo:
        semgrep.run([rules_file], paths, timeout=0.2)
    assert "did not finish" in str(excinfo.value)


def test_invalid_json_is_an_error(tmp_path: Path, rules_file):
    _fake_tool(tmp_path / "bin", raw_stdout="not json at all")
    paths = semgrep.paths(binary="semgrep", cwd=tmp_path.resolve(), target=".")
    with pytest.raises(ExternalToolError) as excinfo:
        semgrep.run([rules_file], paths)
    assert "invalid JSON" in str(excinfo.value)


def test_partial_payload_is_rejected_even_with_results(tmp_path: Path):
    """Vision of a blind spot: results *and* errors means the results are partial."""
    payload = _finding_payload()
    payload["errors"] = [{"message": "could not parse two files"}]
    with pytest.raises(ExternalToolError) as excinfo:
        semgrep.parse_payload(payload, tool_version="1.187.0")
    assert "blind spot" in str(excinfo.value)


def test_external_without_config_is_refused(tmp_path: Path, capsys):
    """No registry fallback: an unpinned remote rule set cannot be reproduced."""
    root = tmp_path / "src"
    _write(root, GOOD_DISPATCH)
    code = main(["lint", "--path", str(root), "--external", "semgrep"])
    assert code == EXIT_ERROR
    assert "external-config" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# 2. External findings can only add, never subtract
# --------------------------------------------------------------------------- #


def _run_with(tmp_path: Path, payload: dict, *, extra: list[str] | None = None):
    _fake_tool(tmp_path / "bin", payload=payload)
    root = tmp_path / "src"
    _write(root, BAD_DISPATCH)
    return root, extra or []


def test_engine_report_unaffected_by_external_findings(tmp_path: Path, capsys, rules_file):
    """The load-bearing test. Adding a scanner must not move the engine's verdict."""
    payload = _finding_payload()
    root, _ = _run_with(tmp_path, payload)

    main(["lint", "--path", str(root), "--format", "json"])
    alone = json.loads(capsys.readouterr().out)

    main(
        [
            "lint",
            "--path",
            str(root),
            "--format",
            "json",
            "--external",
            "semgrep",
            "--external-config",
            str(rules_file),
        ]
    )
    combined = json.loads(capsys.readouterr().out)

    assert combined["engine_report"] == alone
    # Same fix sites: an external finding is not a fix site.
    assert (
        combined["engine_report"]["summary"]["fix_sites"]
        == alone["summary"]["fix_sites"]
    )


def test_external_finding_cannot_clear_engine_failure(tmp_path: Path, capsys, rules_file):
    """A clean external run must not turn a failing engine verdict into a pass."""
    _fake_tool(tmp_path / "bin", payload={"results": [], "errors": []})
    root = tmp_path / "src"
    _write(root, BAD_DISPATCH)

    code = main(
        [
            "lint",
            "--path",
            str(root),
            "--format",
            "json",
            "--external",
            "semgrep",
            "--external-config",
            str(rules_file),
        ]
    )
    assert code == EXIT_FINDINGS
    document = json.loads(capsys.readouterr().out)
    # ``fix_sites`` is the list of locations needing a fix, not a count.
    assert document["engine_report"]["summary"]["fix_sites"]
    assert document["decision"]["decided_by"] == ["engine"]
    assert document["decision"]["external_failed"] is False


def test_external_can_add_a_failure_engine_would_miss(tmp_path: Path, capsys, rules_file):
    """Breadth: a tree the engine passes can still be failed by the scanner."""
    _fake_tool(tmp_path / "bin", payload=_finding_payload())
    root = tmp_path / "src"
    _write(root, GOOD_DISPATCH)

    clean = main(["lint", "--path", str(root), "--format", "json"])
    assert clean == EXIT_OK
    capsys.readouterr()

    code = main(
        [
            "lint",
            "--path",
            str(root),
            "--format",
            "json",
            "--external",
            "semgrep",
            "--external-config",
            str(rules_file),
            "--fail-on",
            "warning",
        ]
    )
    assert code == EXIT_FINDINGS
    document = json.loads(capsys.readouterr().out)
    assert document["decision"]["decided_by"] == ["external"]
    assert document["decision"]["engine_failed"] is False


def test_external_findings_carry_no_trace_or_fix_site(tmp_path: Path, capsys, rules_file):
    """The visible asymmetry: no call graph means no reachability claim."""
    _fake_tool(tmp_path / "bin", payload=_finding_payload())
    root = tmp_path / "src"
    _write(root, BAD_DISPATCH)

    main(
        [
            "lint",
            "--path",
            str(root),
            "--format",
            "json",
            "--external",
            "semgrep",
            "--external-config",
            str(rules_file),
        ]
    )
    document = json.loads(capsys.readouterr().out)
    finding = document["external"]["findings"][0]
    assert "trace" not in finding
    assert "fix_site" not in finding
    assert finding["tool"] == "semgrep"
    assert finding["rule_id"].startswith("semgrep:")


def test_sarif_marks_external_results(tmp_path: Path, capsys, rules_file):
    _fake_tool(tmp_path / "bin", payload=_finding_payload())
    root = tmp_path / "src"
    _write(root, BAD_DISPATCH)

    main(
        [
            "lint",
            "--path",
            str(root),
            "--external",
            "semgrep",
            "--external-config",
            str(rules_file),
            "--format",
            "sarif",
        ]
    )
    sarif = json.loads(capsys.readouterr().out)
    results = sarif["runs"][0]["results"]
    external_results = [r for r in results if r.get("properties", {}).get("evidence") == "external"]
    assert external_results, "external findings must be visible in SARIF"
    assert all(r["properties"]["tool_version"] == "1.187.0" for r in external_results)
    # One driver, both sources -- the upload target expects a single run.
    assert len(sarif["runs"]) == 1


def test_text_output_always_shows_the_external_section(tmp_path: Path, capsys, rules_file):
    """'Ran and found nothing' must not look like 'never ran'."""
    _fake_tool(tmp_path / "bin", payload={"results": [], "errors": []})
    root = tmp_path / "src"
    _write(root, GOOD_DISPATCH)

    main(
        [
            "lint",
            "--path",
            str(root),
            "--external",
            "semgrep",
            "--external-config",
            str(rules_file),
        ]
    )
    out = capsys.readouterr().out
    assert "external:" in out
    assert "no external findings" in out


def test_output_without_external_is_unchanged(tmp_path: Path, capsys):
    """The compatibility guarantee, in miniature.

    Without ``--external`` the adapter must not even be imported, so output is
    exactly what it was before the option existed.
    """
    root = tmp_path / "src"
    _write(root, BAD_DISPATCH)

    main(["lint", "--path", str(root), "--format", "json"])
    plain = capsys.readouterr().out

    assert "external" not in plain
    assert "engine_report" not in plain


# --------------------------------------------------------------------------- #
# 3. Deterministic or not at all
# --------------------------------------------------------------------------- #


def test_digest_ignores_wall_clock_blocks():
    """Observed: two identical Semgrep runs differ only in ``time``.

    Hashing the raw bytes would make every run look different, so the digest is
    of the canonical payload with the volatile keys removed.
    """
    base = _finding_payload()
    first = {**base, "time": {"start": "2026-01-01T00:00:00", "duration": 1.2}}
    second = {**base, "time": {"start": "2026-06-01T00:00:00", "duration": 9.9}}
    assert external.payload_digest(first) == external.payload_digest(second)


def test_digest_changes_when_findings_change():
    """Stability must not come at the cost of sensitivity."""
    one = _finding_payload()
    two = _finding_payload(message="different")
    assert external.payload_digest(one) != external.payload_digest(two)


def test_combined_document_is_stable_across_runs(tmp_path: Path, capsys, rules_file):
    _fake_tool(tmp_path / "bin", payload=_finding_payload())
    root = tmp_path / "src"
    _write(root, BAD_DISPATCH)

    def run() -> str:
        main(
            [
                "lint",
                "--path",
                str(root),
                "--format",
                "json",
                "--external",
                "semgrep",
                "--external-config",
                str(rules_file),
            ]
        )
        return capsys.readouterr().out

    assert run() == run()


def test_findings_are_sorted_canonically(tmp_path: Path):
    """Input order must not reach the output."""
    payload = {
        "results": [
            {"check_id": "z", "path": "b.py", "start": {"line": 2},
             "extra": {"message": "z", "severity": "WARNING"}},
            {"check_id": "a", "path": "b.py", "start": {"line": 9},
             "extra": {"message": "a", "severity": "WARNING"}},
            {"check_id": "m", "path": "a.py", "start": {"line": 1},
             "extra": {"message": "m", "severity": "WARNING"}},
        ],
        "errors": [],
    }
    findings = semgrep.parse_payload(payload, tool_version="1.187.0")
    assert [(f.path, f.line) for f in findings] == [("a.py", 1), ("b.py", 2), ("b.py", 9)]


def test_unpinned_version_is_not_reported_as_verified(tmp_path: Path, capsys, rules_file):
    """``null`` means "never checked", which is not the same as ``true``.

    Claiming a version was verified when no ``--expect-external-version`` was
    given would be exactly the kind of unfounded green signal this gate exists to
    catch.
    """
    _fake_tool(tmp_path / "bin", payload={"results": [], "errors": []})
    root = tmp_path / "src"
    _write(root, GOOD_DISPATCH)

    main(
        [
            "lint",
            "--path",
            str(root),
            "--format",
            "json",
            "--external",
            "semgrep",
            "--external-config",
            str(rules_file),
        ]
    )
    document = json.loads(capsys.readouterr().out)
    assert document["external"]["tools"][0]["version_pin_ok"] is None

    capsys.readouterr()
    main(
        [
            "lint",
            "--path",
            str(root),
            "--format",
            "json",
            "--external",
            "semgrep",
            "--external-config",
            str(rules_file),
            "--expect-external-version",
            "semgrep==1.187.0",
        ]
    )
    pinned = json.loads(capsys.readouterr().out)
    assert pinned["external"]["tools"][0]["version_pin_ok"] is True


def test_text_output_distinguishes_pinned_from_unpinned(tmp_path: Path, capsys, rules_file):
    _fake_tool(tmp_path / "bin", payload={"results": [], "errors": []})
    root = tmp_path / "src"
    _write(root, GOOD_DISPATCH)

    base = [
        "lint", "--path", str(root),
        "--external", "semgrep", "--external-config", str(rules_file),
    ]
    main(base)
    assert "version not pinned" in capsys.readouterr().out

    main(base + ["--expect-external-version", "semgrep==1.187.0"])
    assert "version pinned" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# Adapter details that are easy to get wrong
# --------------------------------------------------------------------------- #


def test_accepted_exit_code_zero_is_not_clean():
    """Observed: without ``--error`` Semgrep exits 0 whether or not it found bugs.

    So ``0`` may never be read as "no findings" -- findings always come from
    ``results[]``. This test pins that reading, because treating ``0`` as clean
    would silently drop every finding.
    """
    assert 0 in semgrep.ACCEPTED_EXIT_CODES
    payload = _finding_payload()
    findings = semgrep.parse_payload(payload, tool_version="1.187.0")
    assert len(findings) == 1


def test_severity_mapping_is_total_and_loud():
    """Every severity a scanner emits maps somewhere; an unknown one raises."""
    assert external.normalise_severity("CRITICAL", "semgrep") == "error"
    assert external.normalise_severity("LOW", "semgrep") == "warning"
    assert external.normalise_severity("INFO", "semgrep") == "info"
    with pytest.raises(ExternalToolError):
        external.normalise_severity("catastrophic", "semgrep")


def test_path_escaping_the_scan_root_is_rejected(tmp_path: Path):
    """A finding outside the scanned tree has no meaning in a fix-site report."""
    with pytest.raises(ExternalToolError):
        external.normalise_path("../../etc/passwd", str(tmp_path))


def test_config_path_resolves_from_the_scan_root(tmp_path: Path):
    """Regression: the scanner runs in the scan root, not the caller's cwd.

    Expressing the config relative to the caller's directory was observed to make
    Semgrep exit 7 ("config does not exist"). Every form returned here must
    resolve from ``cwd``.
    """
    root = tmp_path / "root"
    elsewhere = tmp_path / "elsewhere"
    root.mkdir()
    elsewhere.mkdir()
    config = elsewhere / "rule.yaml"
    config.write_text("rules: []\n", encoding="utf-8")

    argument = semgrep._config_argument(config, root)

    assert not Path(argument).is_absolute()
    assert (root / argument).resolve() == config.resolve()
