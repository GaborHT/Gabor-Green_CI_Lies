# Running the CLI locally

The project is three independent uv packages. `cli` wraps `core` (and `rest` is
a skeleton that will wrap it the same way). Each has its own `pyproject.toml`
and its own `.venv`, so syncing one never disturbs the others.

The gate uses no network access at scan time, so a local result matches CI
exactly.

## Install

```bash
cd core && uv sync       # the engine (PyYAML is its only runtime dependency)
cd ../cli && uv sync     # the console script; installs core from ../core
```

`uv sync` in `cli/` reads `[project.scripts] greenci = "cli:main"` from
`cli/pyproject.toml` and creates `cli/.venv/`, so the `greenci` command is
available through `uv run` in that directory. `uv run python -m cli` works too.

There is deliberately no repository-root environment. If you find yourself
needing one, something is importing across the package boundary that should go
through `core`'s public API instead.

## First run

```bash
cd cli
uv run greenci version            # CLI + engine + rule-set digest
uv run greenci list-rules         # every rule id, kind, severity and language
uv run greenci lint --path ../core  # the gate itself
```

Exit codes are the contract CI reads:

| code | meaning                                      |
| ---- | -------------------------------------------- |
| `0`  | no finding at or above `--fail-on`           |
| `1`  | at least one finding at or above `--fail-on` |
| `2`  | usage, configuration or internal error       |

Code `2` is deliberately distinct: a broken gate must never look like a clean
codebase.

## Everyday commands

Run these from inside `cli/` (the `greenci` script lives in `cli/.venv`):

```bash
# Fail on warnings too, and write a machine-readable report.
uv run greenci lint --path ../core --fail-on warning --format json --output greenci.json

# Explain why one rule fired, with the trace and the reproduce command.
uv run greenci explain --rule S001_SHIPPING_LABEL --path ../examples/patch-b/src

# Treat handler-shaped functions as entry points when the call graph cannot
# infer them (for example a framework that calls handlers by reflection).
uv run greenci lint --path ../core --entry-point 'handle*' --entry-point main
```

## Reading a finding

```
[1/2] ERROR S001_SHIPPING_LABEL  app.py:28  (python, exact)
        Order dispatched without verifying a shipping label exists.
        Unprotected path from api entry api_dispatch(): api_dispatch.
        unit: api_dispatch()
        trace:
          - app.py:28 api_dispatch()
        fix site: app.py:28 api_dispatch()
        code:
          | def api_dispatch(order: dict) -> dict:
          |     order["status"] = "dispatched"
        fix: Call a shipping-label guard before dispatch ...
```

- `path:line` is where the reviewer should look.
- `trace` is the ordered route from an entry point to the unprotected action.
- `fix site` is where a fix belongs. Several findings can share one fix site;
  the summary reports how many distinct fix sites a patch needs. That number is
  the difference between one shared guard and three copies.
- `confidence` is `exact` for Python (stdlib AST) and `heuristic` for the
  brace-tracked languages. The word is there so a reviewer knows how much to
  trust the line number, not the finding itself.

| rule id                          | kind                 | severity | question                                                |
| -------------------------------- | -------------------- | -------- | ------------------------------------------------------- |
| `S001_SHIPPING_LABEL`            | `guard_reachability` | error    | every path to a dispatch crosses the label guard first? |
| `S002_SINGLE_DISPATCH_SOURCE`    | `single_source`      | warning  | is this body duplicated in several copies?              |
| `S003_NO_DIRECT_DISPATCH_BYPASS` | `forbidden_call`     | warning  | does an entry point bypass the shared library?          |
| `GATE000_PARSE_ERROR`            | engine               | error    | a file could not be parsed, so rules are blind there    |
| `GATE001_NO_SOURCES`             | engine               | error    | nothing was scanned, so a pass would be vacuous         |

The `GATE*` findings are emitted by the engine, not by a rule file. They exist so
a gate that cannot see never reports success. To scan a tree that contains
generated code with syntax the extractor does not support, pass `--exclude`. Do
not silence them globally.

## Reproducing a decision

A decision is reproducible when three inputs match:

1. the source tree (the JSON report lists every file scanned),
2. the rule set (`rules_digest` in the JSON report and in `greenci version`),
3. the engine version (`greenci version`).

```bash
cd cli
uv run greenci lint --path ../core --format json > run1.json
uv run greenci lint --path ../core --format json > run2.json
diff run1.json run2.json          # must be empty
```

## Running the demonstration

```bash
uv run --project core python experiments/reproduce.py
```

The script confirms the expected table: Patch A passes with one fix site,
Patch B fails with two, and Patch C (a guard placed after the dispatch) fails
even though its exception-based test passes. It exits non-zero if the observed
result diverges, so it doubles as a regression test for the demonstration.

## Trying it on the example fixtures

`examples/` holds inputs, not runnable apps: point the CLI at them. From the
repository root, `--project cli` keeps the command inside `cli/.venv`:

```bash
uv run --project cli greenci lint --path examples/minimal/good.py          # exit 0
uv run --project cli greenci lint --path examples/minimal/bad.py           # exit 1
uv run --project cli greenci lint --path examples/patch-a/src              # exit 0
uv run --project cli greenci lint --path examples/patch-b/src              # exit 1, 2 fix sites
uv run --project cli greenci lint --path examples/multilang                # exit 1, Java + TS
```

Exit `1` on a failing patch is the gate working, not a broken command. The full
expected table, plus the `cd cli` variant, is in the root `README.md` under
"Running the examples".

## Adding a rule

1. Add an entry to a `*.yaml` file under `core/src/core/rules/`.
2. Run `uv run greenci list-rules` from `cli/` — a malformed rule raises
   `RuleError` and exits `2` rather than silently passing code.
3. Add a fixture under `core/tests/` that must fail, and one that must pass.
4. Bump `ENGINE_VERSION` in `core/src/core/_meta.py` if detection semantics
   changed, so old and new findings are never compared as if identical.

## Where does new code go?

| you are adding                          | it belongs in                |
| --------------------------------------- | ---------------------------- |
| a rule kind, extractor, graph algorithm | `core/src/core/`             |
| a flag, subcommand, output format       | `cli/src/cli/`               |
| an HTTP route or request model          | `rest/src/rest/`             |

The arrow only points one way. `core` must never import `cli` or `rest`, and if
it needs to, the shared piece is missing from `core`'s public API.

