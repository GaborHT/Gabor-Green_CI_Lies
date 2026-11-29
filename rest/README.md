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
    coverage.py   SonarQube-generic and Cobertura parsing, path matching
    evidence.py   the `greenci.evidence/1` document
  tests/          HTTP contract tests (status codes, body shape, health)
                  plus coverage parsing, matching and the decision invariant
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

### `POST /evidence`

The same body as `/lint`, plus **exactly one** of:

| key             | value                                                        |
| --------------- | ------------------------------------------------------------ |
| `coverage_path` | a filesystem path to a SonarQube-generic or Cobertura report  |
| `coverage`      | the same XML, inline as a string                              |

Supplying both, or neither, is a `400`. So is an unreadable path and any
malformed XML. The status mapping is `/lint`'s, from the same `STATUS_BY_EXIT`.

```bash
curl -s http://127.0.0.1:8000/evidence \
  -H 'Content-Type: application/json' \
  -d '{"path": "examples/patch-b/src", "coverage_path": "coverage.xml"}'
```

The response is `greenci.evidence/1`:

```json
{
  "schema": "greenci.evidence/1",
  "coverage": {
    "source": {"format": "cobertura", "digest": "9f2c1a0b7d3e4c55",
               "lines_total": 19, "lines_covered": 11},
    "files": [{"path": "src/refunds/core.py", "lines_total": 19,
               "lines_covered": 11, "percent": 57}],
    "findings": [
      {"rule_id": "S001_SHIPPING_LABEL", "path": "src/refunds/api.py", "line": 27,
       "fix_site": "src/refunds/core.py:12 dispatch()",
       "line_covered": false, "fix_site_covered": true, "note": null}
    ],
    "summary": {
      "findings": 2,
      "findings_on_covered_lines": 1,
      "findings_with_unknown_coverage": 0,
      "files_with_findings": 2,
      "does_not_discriminate": false
    }
  },
  "report": { "... the untouched greenci.report/1 document ..." }
}
```

Three details matter:

- **`null` means unknown, never `false`.** No matching coverage file, no entry
  for that line, or an ambiguous match all yield `null` plus a `note`. Coercing
  unknown to `false` would read as "not executed" — a claim the report cannot
  support.
- **Ambiguity is reported, not resolved.** Two coverage entries with equal claim
  to a path produce `null` and a note naming both. Picking one silently is how
  "the guard is covered" becomes a lie.
- **`does_not_discriminate`** is `true` only when every fix site the report names
  was executed by the tests *and the rule still fails* — the signature of a green
  CI lie: the code ran, and it was still wrong.

## Coverage as evidence, never as a gate

**Coverage is evidence. It is never a decision input.** The `report` key is
byte-identical whether or not a coverage report is supplied, and there is a test
that asserts exactly that.

The demo in [`../demo/README.md`](../demo/README.md) measures why this
distinction is load-bearing. Section [3] of `demo/reproduce.py` reports line
coverage of the guard module under the project's real test suite:

```
patch                                audit.py cov   guard ran on
baseline (no patch)                  10/19          no path
A  one guard on the shared path      11/19          portal, api, batch
B  guard only in the portal          11/19          portal
B' B + the two missing guards        11/19          portal, api, batch
A' the guard, after ledger.record    11/19          portal, api, batch
```

Patch A and Patch B have **identical line coverage of the guard**: the portal
alone executes every line of it. A coverage threshold cannot tell them apart.

Reproduce it. The paths below were run as written from the repository root:

```bash
# identical starting point, two candidate patches
rm -rf /tmp/a /tmp/b
cp -R demo/project /tmp/a && (cd /tmp/a && git apply -p1 "$OLDPWD/demo/patches/good.patch")
cp -R demo/project /tmp/b && (cd /tmp/b && git apply -p1 "$OLDPWD/demo/patches/violating.patch")

# line coverage of the guard module is 11/19 for BOTH
for d in a b; do
  (cd /tmp/$d && python3 -c "
import sys, trace, pytest
sys.path.insert(0,'src')
t = trace.Trace(count=1, trace=0)
t.runfunc(lambda: pytest.main(['tests','-q','-p','no:cacheprovider']))
hits = {l for (n,l) in t.results().counts if n.endswith('audit.py')}
src = open('src/refunds/audit.py').read().splitlines()
code = [n for n,txt in enumerate(src,1) if txt.strip() and not txt.strip().startswith('#')]
print(f'audit.py coverage: {len(hits & set(code))}/{len(code)}')
" 2>/dev/null | tail -1)
done

# the gate separates them, using the demo's own rule
uv run --project cli greenci lint --path /tmp/a --rules demo/rules
uv run --project cli greenci lint --path /tmp/b --rules demo/rules
```

Observed:

```
audit.py coverage: 11/19     # patch A
audit.py coverage: 11/19     # patch B

patch A: result: PASS - 0 error(s), 0 warning(s), 0 info
patch B: [1/2] ERROR D001_AUDIT_LOG_BEFORE_REFUND  src/refunds/api.py:8  (python, exact)
         [2/2] ERROR D001_AUDIT_LOG_BEFORE_REFUND  src/refunds/batch.py:8  (python, exact)
         result: FAIL (2 distinct fix site(s) required) - 2 error(s), 0 warning(s), 0 info
```

Identical coverage, opposite decisions. That is the column `/evidence` adds: it
tells you, per finding, whether the line and the fix site were executed — and
`does_not_discriminate` says plainly when coverage has nothing left to say.

### What this does not prove

Coverage says a line **ran**. It does not say a guard ran on *every* path, and it
does not say the guard ran *before* the write. Patch B runs the guard — for one
entry point out of three. Patch A' runs it on all three, after the money has
already moved. Those two questions are the rule's job, not coverage's, which is
why the two are reported side by side and only one of them decides.

## Test

```bash
uv run pytest
```

The tests exercise `lint_payload` directly and start a real server on an
ephemeral port for the routing and status-code checks.

