"""Coverage ingest: parsing, path matching, evidence, and the invariant.

The single most important test here is
:func:`test_coverage_does_not_change_the_decision`: coverage is evidence, never a
decision input, so the report must be byte-identical with and without a coverage
file. Everything else protects the two ways this feature could start lying --
reporting *unknown* as *not executed*, and silently resolving an ambiguous match.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from core.engine import Engine
from rest.app import EXIT_ERROR, EXIT_FINDINGS, EXIT_OK, evidence_payload, lint_payload
from rest.coverage import (
    COBERTURA,
    SONAR_GENERIC,
    CoverageError,
    CoverageMap,
    FileCoverage,
    parse_coverage_file,
    parse_coverage_text,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"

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


def _write(root: Path, source: str = BAD_DISPATCH) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    target = root / "app.py"
    target.write_text(textwrap.dedent(source), encoding="utf-8")
    return target


def _map(*files: FileCoverage, fmt: str = COBERTURA, digest: str = "0" * 16) -> CoverageMap:
    return CoverageMap(fmt=fmt, digest=digest, files=tuple(sorted(files, key=lambda f: f.path)))


def _file(path: str, covered: list[int], total: list[int] | None = None) -> FileCoverage:
    lines = set(total if total is not None else covered)
    return FileCoverage(
        path=path, covered_lines=frozenset(covered), total_lines=frozenset(lines)
    )


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
def test_sonar_generic_parses_to_the_expected_map():
    coverage = parse_coverage_file(FIXTURES / "sonar-coverage.xml")

    assert coverage.fmt == SONAR_GENERIC
    assert [f.path for f in coverage.files] == [
        "src/refunds/core.py",
        "src/refunds/portal.py",
    ]
    core = coverage.files[0]
    assert core.covered_lines == frozenset({12, 14})
    assert core.total_lines == frozenset({12, 13, 14})
    assert core.lines_total == 3
    assert core.lines_covered == 2
    assert core.percent == 66


def test_cobertura_parses_like_the_sonar_report():
    coverage = parse_coverage_file(FIXTURES / "cobertura.xml")

    assert coverage.fmt == COBERTURA
    core = coverage.files[0]
    assert core.path == "src/refunds/core.py"
    assert core.covered_lines == frozenset({12, 14})
    assert core.total_lines == frozenset({12, 13, 14})
    assert core.lines_covered == 2
    assert core.lines_total == 3
    assert core.percent == 66


def test_both_formats_describe_the_same_coverage():
    sonar = parse_coverage_file(FIXTURES / "sonar-coverage.xml")
    cob = parse_coverage_file(FIXTURES / "cobertura.xml")

    assert sonar.files == cob.files
    assert sonar.fmt != cob.fmt
    assert sonar.digest != cob.digest


def test_malformed_xml_raises_coverage_error_not_parse_error():
    with pytest.raises(CoverageError) as excinfo:
        parse_coverage_file(FIXTURES / "malformed.xml")

    assert "well-formed" in str(excinfo.value)


def test_report_without_files_is_an_error():
    with pytest.raises(CoverageError) as excinfo:
        parse_coverage_file(FIXTURES / "empty.xml")

    assert "no <file> elements" in str(excinfo.value)


def test_missing_required_attribute_is_an_error():
    xml = '<coverage version="1"><file><lineToCover lineNumber="1" covered="true"/></file></coverage>'

    with pytest.raises(CoverageError) as excinfo:
        parse_coverage_text(xml)

    assert "'path'" in str(excinfo.value)


def test_digest_is_stable_and_format_specific():
    first = parse_coverage_file(FIXTURES / "cobertura.xml")
    second = parse_coverage_file(FIXTURES / "cobertura.xml")

    assert first.digest == second.digest
    assert len(first.digest) == 16
    assert first.digest != parse_coverage_file(FIXTURES / "sonar-coverage.xml").digest


def test_percent_is_an_integer_and_survives_an_empty_file():
    assert _file("a.py", [1], [1, 2, 3]).percent == 33
    assert _file("a.py", [], []).percent == 0
    assert isinstance(_file("a.py", [1], [1, 2]).percent, int)


# --------------------------------------------------------------------------- #
# Path matching
# --------------------------------------------------------------------------- #
def test_suffix_match_works_at_a_path_boundary():
    coverage = _map(_file("src/refunds/core.py", [12]))

    match, note = coverage.find("core.py")
    assert match is not None
    assert match.path == "src/refunds/core.py"
    assert note is None


def test_a_similar_filename_does_not_match():
    coverage = _map(_file("pkg/y.py", [1]))

    match, note = coverage.find("dy.py")
    assert (match, note) == (None, None)


def test_longest_match_wins():
    coverage = _map(
        _file("core.py", [1]),
        _file("src/refunds/core.py", [2]),
    )

    match, note = coverage.find("src/refunds/core.py")
    assert match is not None
    assert match.path == "src/refunds/core.py"
    assert note is None


def test_equal_length_ambiguity_is_reported_not_resolved():
    coverage = _map(
        _file("a/core.py", [1]),
        _file("b/core.py", [2]),
    )

    match, note = coverage.find("core.py")

    assert match is None
    assert note
    assert "a/core.py" in note and "b/core.py" in note


def test_absolute_and_relative_paths_meet():
    coverage = _map(_file("/abs/path/src/refunds/core.py", [12]))

    match, _ = coverage.find("src/refunds/core.py")
    assert match is not None


# --------------------------------------------------------------------------- #
# Evidence
# --------------------------------------------------------------------------- #
def _evidence_for(tmp_path: Path, coverage_xml: str) -> dict:
    root = tmp_path / "src"
    _write(root)
    code, document = evidence_payload(
        {"path": str(root), "coverage": coverage_xml}
    )
    assert code in (EXIT_OK, EXIT_FINDINGS)
    return document


def _finding_line(root: Path) -> int:
    """The line the engine reports for the bad fixture, rather than a guess."""
    report = Engine().scan(root)
    return report.findings[0].line


def test_covered_line_is_reported_as_covered(tmp_path):
    root = tmp_path / "src"
    _write(root)
    line = _finding_line(root)

    document = _evidence_for(
        tmp_path,
        '<coverage version="1"><file path="app.py">'
        f'<lineToCover lineNumber="{line}" covered="true"/></file></coverage>',
    )

    finding = document["coverage"]["findings"][0]
    assert finding["path"] == "app.py"
    assert finding["line"] == line
    assert finding["line_covered"] is True


def test_line_absent_from_the_report_is_null_not_false(tmp_path):
    """The bug this catches: coercing unknown to 'not executed'."""
    document = _evidence_for(
        tmp_path,
        '<coverage version="1"><file path="app.py">'
        '<lineToCover lineNumber="1" covered="true"/></file></coverage>',
    )

    finding = document["coverage"]["findings"][0]
    assert finding["line"] != 1
    assert finding["line_covered"] is None
    assert finding["note"]


def test_unmatched_file_is_null_not_false(tmp_path):
    document = _evidence_for(
        tmp_path,
        '<coverage version="1"><file path="somewhere/else.py">'
        '<lineToCover lineNumber="9" covered="true"/></file></coverage>',
    )

    assert document["coverage"]["findings"][0]["line_covered"] is None
    assert document["coverage"]["summary"]["findings_with_unknown_coverage"] == 1


def test_unparsable_fix_site_yields_null_with_a_note():
    from rest.evidence import _split_fix_site

    assert _split_fix_site("nonsense") is None
    assert _split_fix_site("") is None
    assert _split_fix_site("app.py:9 dispatch()") == ("app.py", 9)


def test_files_lists_only_referenced_files_sorted():
    """`files` is a shortlist of what the findings touch, not the whole report."""
    from core.findings import Finding, Report
    from rest.evidence import evidence_to_dict

    coverage = _map(
        _file("z/used.py", [1]),
        _file("a/used.py", [1]),
        _file("never/mentioned.py", [1]),
    )
    finding = Finding(
        rule_id=RULE_ID,
        severity="error",
        message="m",
        path="z/used.py",
        line=1,
        unit="u",
        language="python",
        confidence="exact",
        fix_site="a/used.py:1 u()",
    )

    document = evidence_to_dict(Report(findings=[finding]), coverage)

    assert [f["path"] for f in document["coverage"]["files"]] == [
        "a/used.py",
        "z/used.py",
    ]


def test_does_not_discriminate_only_when_every_fix_site_was_covered():
    from core.findings import Finding, Report
    from rest.evidence import evidence_to_dict

    def finding(fix_site: str) -> Finding:
        return Finding(
            rule_id=RULE_ID,
            severity="error",
            message="m",
            path="app.py",
            line=9,
            unit="u",
            language="python",
            confidence="exact",
            fix_site=fix_site,
        )

    covered = _map(_file("app.py", [9, 1]))
    uncovered = _map(_file("app.py", [9], total=[9, 1]))

    all_covered = evidence_to_dict(Report(findings=[finding("app.py:1 u()")]), covered)
    assert all_covered["coverage"]["summary"]["does_not_discriminate"] is True

    some_uncovered = evidence_to_dict(
        Report(findings=[finding("app.py:1 u()")]), uncovered
    )
    assert some_uncovered["coverage"]["summary"]["does_not_discriminate"] is False


# --------------------------------------------------------------------------- #
# The invariant: coverage must not move the decision
# --------------------------------------------------------------------------- #
def test_coverage_does_not_change_the_decision(tmp_path):
    """Same scan, with and without coverage: identical report and exit code."""
    root = tmp_path / "src"
    _write(root)
    coverage_path = tmp_path / "coverage.xml"
    coverage_path.write_text(
        '<coverage version="1"><file path="app.py">'
        '<lineToCover lineNumber="9" covered="true"/></file></coverage>',
        encoding="utf-8",
    )

    plain_code, plain = lint_payload({"path": str(root)})
    ev_code, evidence = evidence_payload(
        {"path": str(root), "coverage_path": str(coverage_path)}
    )

    assert plain_code == ev_code == EXIT_FINDINGS
    assert json.dumps(evidence["report"], sort_keys=True) == json.dumps(
        plain, sort_keys=True
    )
    assert evidence["report"]["schema"] == plain["schema"]
    assert evidence["report"]["summary"]["fix_sites"] == plain["summary"]["fix_sites"]


def test_coverage_cannot_turn_a_violation_green(tmp_path):
    """A fully-covered violation is still a violation."""
    root = tmp_path / "src"
    _write(root)
    lines = "".join(
        f'<lineToCover lineNumber="{n}" covered="true"/>' for n in range(1, 30)
    )

    code, document = evidence_payload(
        {"path": str(root), "coverage": f'<coverage version="1"><file path="app.py">{lines}</file></coverage>'}
    )

    assert code == EXIT_FINDINGS
    assert document["report"]["summary"]["failed"] is True
    assert document["coverage"]["findings"][0]["line_covered"] is True
    assert document["coverage"]["summary"]["does_not_discriminate"] is True


def test_coverage_cannot_turn_a_clean_tree_red(tmp_path):
    clean = """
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
    root = tmp_path / "src"
    _write(root, clean)

    code, document = evidence_payload(
        {"path": str(root), "coverage": '<coverage version="1"><file path="app.py">'
         '<lineToCover lineNumber="1" covered="false"/></file></coverage>'}
    )

    assert code == EXIT_OK
    assert document["report"]["findings"] == []


# --------------------------------------------------------------------------- #
# Determinism
# --------------------------------------------------------------------------- #
def test_two_identical_calls_produce_identical_bytes(tmp_path):
    root = tmp_path / "src"
    _write(root)
    payload = {
        "path": str(root),
        "coverage_path": str(FIXTURES / "sonar-coverage.xml"),
    }

    _, first = evidence_payload(payload)
    _, second = evidence_payload(payload)

    assert json.dumps(first, indent=2, sort_keys=True) == json.dumps(
        second, indent=2, sort_keys=True
    )


def test_evidence_carries_no_floats_or_timestamps(tmp_path):
    root = tmp_path / "src"
    _write(root)

    _, document = evidence_payload(
        {"path": str(root), "coverage_path": str(FIXTURES / "cobertura.xml")}
    )

    def walk(node):
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        else:
            assert not isinstance(node, float), f"float in evidence: {node!r}"

    walk(document)
    assert "timestamp" not in json.dumps(document)


# --------------------------------------------------------------------------- #
# Endpoint request validation
# --------------------------------------------------------------------------- #
def test_both_coverage_sources_is_a_400(tmp_path):
    root = tmp_path / "src"
    _write(root)

    code, document = evidence_payload(
        {"path": str(root), "coverage": "<coverage/>", "coverage_path": "x.xml"}
    )

    assert code == EXIT_ERROR
    assert "not both" in document["error"]


def test_no_coverage_source_is_a_400(tmp_path):
    root = tmp_path / "src"
    _write(root)

    code, document = evidence_payload({"path": str(root)})

    assert code == EXIT_ERROR
    assert "coverage_path" in document["error"]


def test_missing_coverage_file_names_the_path(tmp_path):
    root = tmp_path / "src"
    _write(root)
    missing = tmp_path / "absent.xml"

    code, document = evidence_payload(
        {"path": str(root), "coverage_path": str(missing)}
    )

    assert code == EXIT_ERROR
    assert str(missing) in document["error"]


def test_malformed_coverage_is_a_400_not_a_traceback(tmp_path):
    root = tmp_path / "src"
    _write(root)

    code, document = evidence_payload(
        {"path": str(root), "coverage_path": str(FIXTURES / "malformed.xml")}
    )

    assert code == EXIT_ERROR
    assert document["schema"] == "greenci.error/1"
    assert "well-formed" in document["error"]


def test_evidence_still_validates_the_scan_payload(tmp_path):
    """The scan half must behave exactly like /lint."""
    code, document = evidence_payload(
        {"coverage": '<coverage version="1"><file path="a.py">'
         '<lineToCover lineNumber="1" covered="true"/></file></coverage>'}
    )  # no 'path'

    assert code == EXIT_ERROR
    assert "path" in document["error"]


def test_inline_coverage_parses_like_a_file(tmp_path):
    root = tmp_path / "src"
    _write(root)
    inline = (FIXTURES / "sonar-coverage.xml").read_text(encoding="utf-8")

    from_file = evidence_payload(
        {"path": str(root), "coverage_path": str(FIXTURES / "sonar-coverage.xml")}
    )
    from_text = evidence_payload({"path": str(root), "coverage": inline})

    assert from_file == from_text
