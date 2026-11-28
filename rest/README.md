# Rest API

A runnable HTTP wrapper around the core linting library. All analysis lives in
`../core`; this package owns the request/response translation and nothing else.
It uses only the standard library, so it installs without a web framework.

## Layout

```
rest/
  src/rest/
    __init__.py   re-exports the app surface
    __main__.py   `python -m rest`
    app.py        request handler, status mapping, `lint_payload`
  tests/          HTTP contract tests (status codes, body shape, health)
```

## Install

```bash
uv sync
```

`core` is installed from `../core` as an editable path dependency, so engine
changes are picked up without reinstalling — but each package still gets its own
`.venv`, and `uv sync` here never writes to `../core/.venv`.

## Run

From `rest/`:

```bash
uv run rest --host 127.0.0.1 --port 8000
# or
uv run python -m rest --port 8000
```

From the repository root:

```bash
uv run --project rest python -m rest --port 8000
```

## Endpoints

### `GET /health`

Liveness plus the engine and rule provenance a caller needs to know which engine
would answer:

```json
{
  "status": "ok",
  "tool": "greenci",
  "version": "0.1.0",
  "engine": "greenci-ast",
  "engine_version": "1.0.0",
  "rules_digest": "2be20bfadf3ef280",
  "rule_ids": ["S001_SHIPPING_LABEL", "S002_SINGLE_DISPATCH_SOURCE", "S003_NO_DIRECT_DISPATCH_BYPASS"]
}
```

### `POST /lint`

Body — `path` is required; the rest mirror the CLI flags:

```json
{
  "path": "examples/patch-b/src",
  "include": [],
  "exclude": ["generated"],
  "entry_points": []
}
```

The response body is the same `greenci.report/1` document the CLI prints for
`--format json` (it is produced by `core.reporting`, so the two surfaces cannot
drift apart).

| status | exit code | meaning                                              |
| ------ | --------- | ---------------------------------------------------- |
| `200`  | `0`       | clean — no finding at or above `error`               |
| `422`  | `1`       | findings — the body still carries the full report    |
| `400`  | `2`       | bad request, missing path, or the gate could not run |
| `404`  | —         | unknown route                                        |

`422` is deliberate: a failing gate is a *decision*, not a transport failure,
and the body is complete either way.

```bash
curl -s http://127.0.0.1:8000/lint \
  -H 'Content-Type: application/json' \
  -d '{"path": "examples/patch-b/src"}'
```

## Test

```bash
uv run pytest
```

The tests exercise `lint_payload` directly and start a real server on an
ephemeral port for the routing and status-code checks.

