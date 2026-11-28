# Running the CLI locally

The gate is a plain Python package with one dependency (PyYAML). No network
access is used at scan time, so a local result matches CI exactly.

It lives in the `core` workspace package as the `core.greenci` subpackage, so
nothing here imports from (or affects) the `cli` and `rest` packages.

## Install

The gate lives inside the `core` package as the `core.greenci` subpackage.
`cli`, `core` and `rest` form one uv workspace, so a single sync at the
repository root installs every member (including PyYAML) into one `.venv`:

```bash
uv sync                       # from the repository root
```

`core/pyproject.toml` declares two entry points:

```toml
[project.scripts]
core    = "core:main"
greenci = "core.greenci.cli:main"
```

Both are available through `uv run` (`uv run greenci ...`, `uv run core`) from
anywhere in the workspace. `uv run python -m core.greenci ...` works with no
console script at all.

## First run

```bash
uv run greenci version            # CLI + engine + rule-set digest
uv run greenci list-rules         # every rule id, kind, severity and language
uv run greenci lint --path src/   # the gate itself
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

```bash
# Fail on warnings too, and write a machine-readable report.
uv run greenci lint --path src/ --fail-on warning --format json --output greenci.json

# Explain why one rule fired, with the trace and the reproduce command.
uv run greenci explain --rule S001_SHIPPING_LABEL --path src/

# Treat handler-shaped functions as entry points when the call graph cannot
# infer them (for example a framework that calls handlers by reflection).
uv run greenci lint --path src/ --entry-point 'handle*' --entry-point main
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
uv run greenci lint --path src/ --format json > run1.json
uv run greenci lint --path src/ --format json > run2.json
diff run1.json run2.json          # must be empty
```

## Running the demonstration

```bash
cd core
uv run python experiments/reproduce.py
```

The script confirms the expected table: Patch A passes with one fix site,
Patch B fails with two, and Patch C (a guard placed after the dispatch) fails
even though its exception-based test passes. It exits non-zero if the observed
result diverges, so it doubles as a regression test for the demonstration.

## Adding a rule

1. Add an entry to a `*.yaml` file under `src/core/greenci/rules/`.
2. Run `uv run greenci list-rules` — a malformed rule raises `RuleError` and
   exits `2` rather than silently passing code.
3. Add a fixture under `tests/` that must fail, and one that must pass.
4. Bump `ENGINE_VERSION` in `src/core/greenci/__init__.py` if detection
   semantics changed, so old and new findings are never compared as if identical.
