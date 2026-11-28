"""HTTP surface over :mod:`core`.

Two endpoints, both read-only:

``GET /health``
    Liveness plus engine/rule provenance, so a caller can check which engine and
    rule set would answer before sending source at it.

``POST /lint``
    Body: ``{"path": "...", "include": [...], "exclude": [...], "entry_points": [...]}``.
    Returns the ``greenci.report/1`` document with HTTP ``200`` when the patch is
    clean and ``422`` when it is not. The decision is in the body either way, so
    a caller never has to parse prose, and Kubernetes/CI tooling can still treat
    a non-2xx as "gate failed".

The exit-code contract is the same one the CLI publishes (``0`` clean, ``1``
findings, ``2`` the gate could not run); the HTTP statuses are derived from it
rather than inventing a second vocabulary.
"""

from __future__ import annotations

import argparse
import json
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping, Sequence

from core import (
    ENGINE_NAME,
    ENGINE_VERSION,
    Engine,
    Rule,
    RuleError,
    __version__,
    load_rules,
    report_to_dict,
    ruleset_digest,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_ERROR = 2

#: A findings response still carries a complete report: 422 is a decision, not a
#: transport failure, and it keeps "gate failed" distinguishable from "bad request".
STATUS_BY_EXIT = {
    EXIT_OK: HTTPStatus.OK,
    EXIT_FINDINGS: HTTPStatus.UNPROCESSABLE_ENTITY,
    EXIT_ERROR: HTTPStatus.BAD_REQUEST,
}


def _error(message: str) -> dict:
    return {"schema": "greenci.error/1", "error": message}


def _str_list(value: Any) -> list[str] | None:
    """Accept a list of strings, or ``None`` for "not supplied"."""
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return None
    return list(value)


def lint_payload(payload: Mapping[str, Any], rules: Sequence[Rule] | None = None) -> tuple[int, dict]:
    """Run the engine for one request body and return ``(exit_code, document)``.

    Separated from the handler so it can be exercised without a socket.
    """
    raw_path = payload.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return EXIT_ERROR, _error("request body must contain a non-empty 'path' string")

    include = _str_list(payload.get("include"))
    exclude = _str_list(payload.get("exclude"))
    entry_points = _str_list(payload.get("entry_points"))
    if include is None or exclude is None or entry_points is None:
        return EXIT_ERROR, _error("'include', 'exclude' and 'entry_points' must be lists of strings")

    try:
        report = Engine(rules=rules).scan(
            Path(raw_path),
            include=include,
            exclude=exclude,
            entry_points=entry_points,
        )
    except FileNotFoundError as exc:
        return EXIT_ERROR, _error(str(exc))
    except RuleError as exc:
        return EXIT_ERROR, _error(f"rule error: {exc}")
    except OSError as exc:
        return EXIT_ERROR, _error(f"I/O error: {exc}")

    code = EXIT_FINDINGS if report.failed("error") else EXIT_OK
    return code, report_to_dict(report)


def provenance(rules: Sequence[Rule] | None = None) -> dict:
    """Which engine and rule set a request would be evaluated with."""
    rule_list = list(rules) if rules is not None else load_rules()
    return {
        "tool": "greenci",
        "version": __version__,
        "engine": ENGINE_NAME,
        "engine_version": ENGINE_VERSION,
        "rules_digest": ruleset_digest(rule_list),
        "rule_ids": sorted(rule.id for rule in rule_list),
    }


def create_handler(rules: Sequence[Rule] | None = None) -> type[BaseHTTPRequestHandler]:
    """Build a request handler bound to a (possibly pre-loaded) rule set."""

    class GreenciHandler(BaseHTTPRequestHandler):
        server_version = "greenci-rest/1"

        def do_GET(self) -> None:  # noqa: N802 - name fixed by BaseHTTPRequestHandler
            if self.path.rstrip("/") != "/health":
                self._send(HTTPStatus.NOT_FOUND, _error("unknown route"))
                return
            try:
                body = {"status": "ok", **provenance(rules)}
            except RuleError as exc:
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, _error(f"rule error: {exc}"))
                return
            self._send(HTTPStatus.OK, body)

        def do_POST(self) -> None:  # noqa: N802 - name fixed by BaseHTTPRequestHandler
            if self.path.rstrip("/") != "/lint":
                self._send(HTTPStatus.NOT_FOUND, _error("unknown route"))
                return
            try:
                payload = self._read_json()
            except ValueError as exc:
                self._send(HTTPStatus.BAD_REQUEST, _error(f"invalid JSON body: {exc}"))
                return
            exit_code, document = lint_payload(payload, rules)
            self._send(STATUS_BY_EXIT[exit_code], document)

        def _read_json(self) -> Mapping[str, Any]:
            raw = self.rfile.read(self._content_length())
            try:
                payload = json.loads(raw or b"{}")
            except json.JSONDecodeError as exc:
                raise ValueError(str(exc)) from exc
            if not isinstance(payload, dict):
                raise ValueError("body must be a JSON object")
            return payload

        def _content_length(self) -> int:
            try:
                return max(0, int(self.headers.get("Content-Length") or 0))
            except ValueError as exc:
                raise ValueError("invalid Content-Length header") from exc

        def _send(self, status: HTTPStatus, body: Mapping[str, Any]) -> None:
            encoded = json.dumps(body, indent=2, sort_keys=True).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Access logs go to stderr so stdout stays a clean, machine-readable
            # stream when the server is launched by a supervisor or a test.
            sys.stderr.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), format % args))

    return GreenciHandler


def run_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    rules: Sequence[Rule] | None = None,
) -> None:
    """Serve until interrupted."""
    server = ThreadingHTTPServer((host, port), create_handler(rules))
    try:
        server.serve_forever()
    finally:
        server.server_close()


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point: ``rest [--host HOST] [--port PORT]``."""
    parser = argparse.ArgumentParser(
        prog="rest",
        description="HTTP wrapper around the greenci linting engine.",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"bind address (default: {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port (default: {DEFAULT_PORT})")
    args = parser.parse_args(argv)

    try:
        rules = load_rules()
    except RuleError as exc:
        print(f"rest: rule error: {exc}", file=sys.stderr)
        return EXIT_ERROR

    print(f"greenci rest listening on http://{args.host}:{args.port} ({len(rules)} rule(s))", file=sys.stderr)
    try:
        run_server(args.host, args.port, rules)
    except KeyboardInterrupt:
        return EXIT_OK
    except OSError as exc:
        print(f"rest: cannot serve: {exc}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK
