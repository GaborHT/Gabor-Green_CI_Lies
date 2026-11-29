"""Tests for the ``rest`` package: the HTTP contract over the engine.

The analysis is tested in ``core``; what belongs here is the translation layer —
request parsing, the status-code mapping and the fact that the response body is
the same ``greenci.report/1`` document the CLI emits.
"""

from __future__ import annotations

import json
import textwrap
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from core import REPORT_SCHEMA, report_to_json
from core.engine import Engine
from rest.app import (
    EXIT_ERROR,
    EXIT_FINDINGS,
    EXIT_OK,
    STATUS_BY_EXIT,
    create_handler,
    lint_payload,
)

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


def api_dispatch(order):
    return dispatch(order)
"""


def _write(root: Path, source: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    target = root / "app.py"
    target.write_text(textwrap.dedent(source), encoding="utf-8")
    return target


# --------------------------------------------------------------------------- #
# lint_payload: the request -> decision translation, without a socket
# --------------------------------------------------------------------------- #


def test_clean_tree_is_a_pass(tmp_path):
    root = tmp_path / "src"
    _write(root, GOOD_DISPATCH)

    code, document = lint_payload({"path": str(root)})

    assert code == EXIT_OK
    assert document["schema"] == REPORT_SCHEMA
    assert document["summary"]["failed"] is False
    assert document["findings"] == []


def test_violation_is_a_decision_not_a_transport_error(tmp_path):
    root = tmp_path / "src"
    _write(root, BAD_DISPATCH)

    code, document = lint_payload({"path": str(root)})

    assert code == EXIT_FINDINGS
    assert document["summary"]["failed"] is True
    assert [f["rule_id"] for f in document["findings"]] == [RULE_ID]
    assert document["summary"]["fix_sites"]


def test_body_matches_the_cli_json_contract(tmp_path):
    """One schema, one serialiser: the two wrappers must not drift apart."""
    root = tmp_path / "src"
    _write(root, BAD_DISPATCH)

    _, document = lint_payload({"path": str(root)})
    expected = json.loads(report_to_json(Engine().scan(root)))

    assert document == expected


def test_missing_path_key_is_rejected(tmp_path):
    code, document = lint_payload({})

    assert code == EXIT_ERROR
    assert document["schema"] == "greenci.error/1"
    assert "path" in document["error"]


def test_unknown_path_is_an_error_not_a_pass(tmp_path):
    code, document = lint_payload({"path": str(tmp_path / "nope")})

    assert code == EXIT_ERROR
    assert "not found" in document["error"]


def test_wrong_option_types_are_rejected(tmp_path):
    root = tmp_path / "src"
    _write(root, GOOD_DISPATCH)

    for option in ("include", "exclude", "entry_points"):
        code, document = lint_payload({"path": str(root), option: "not-a-list"})

        assert code == EXIT_ERROR
        assert "lists of strings" in document["error"]


def test_empty_tree_fails_closed(tmp_path):
    """An empty source tree must not masquerade as a clean patch."""
    root = tmp_path / "src"
    root.mkdir()

    code, document = lint_payload({"path": str(root)})

    assert code == EXIT_FINDINGS
    assert "GATE001_NO_SOURCES" in [f["rule_id"] for f in document["findings"]]


def test_status_codes_are_derived_from_the_exit_contract():
    assert {key: int(value) for key, value in STATUS_BY_EXIT.items()} == {
        EXIT_OK: 200,
        EXIT_FINDINGS: 422,
        EXIT_ERROR: 400,
    }


# --------------------------------------------------------------------------- #
# The real HTTP surface
# --------------------------------------------------------------------------- #


@pytest.fixture
def server():
    from http.server import ThreadingHTTPServer

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), create_handler())
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _request(url: str, *, payload: dict | None = None) -> tuple[int, dict]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_health_reports_engine_provenance(server):
    status, body = _request(f"{server}/health")

    assert status == 200
    assert body["status"] == "ok"
    assert body["engine"]
    assert body["rules_digest"]
    assert RULE_ID in body["rule_ids"]


def test_lint_endpoint_passes_a_clean_tree(server, tmp_path):
    root = tmp_path / "src"
    _write(root, GOOD_DISPATCH)

    status, body = _request(f"{server}/lint", payload={"path": str(root)})

    assert status == 200
    assert body["schema"] == REPORT_SCHEMA
    assert body["summary"]["failed"] is False


def test_lint_endpoint_returns_422_for_findings(server, tmp_path):
    root = tmp_path / "src"
    _write(root, BAD_DISPATCH)

    status, body = _request(f"{server}/lint", payload={"path": str(root)})

    assert status == 422
    assert [f["rule_id"] for f in body["findings"]] == [RULE_ID]


def test_unknown_routes_are_404(server):
    assert _request(f"{server}/nope")[0] == 404


def test_invalid_json_is_a_400(server, tmp_path):
    request = urllib.request.Request(
        f"{server}/lint",
        data=b"{not json",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        urllib.request.urlopen(request, timeout=10)
    except urllib.error.HTTPError as exc:
        assert exc.code == 400
        assert "invalid JSON" in json.loads(exc.read())["error"]
    else:  # pragma: no cover - the request must fail
        pytest.fail("a malformed body must not be accepted")


def test_json_array_is_a_400_not_a_lint_request(server):
    request = urllib.request.Request(
        f"{server}/lint",
        data=b'["not", "an", "object"]',
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        urllib.request.urlopen(request, timeout=10)
    except urllib.error.HTTPError as exc:
        assert exc.code == 400
        assert "JSON object" in json.loads(exc.read())["error"]
    else:  # pragma: no cover - the request must fail
        pytest.fail("a JSON array must not be accepted as a lint request")
