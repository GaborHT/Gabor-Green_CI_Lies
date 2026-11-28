# Green CI Lies — a deterministic quality gate

Two AI-generated patches can solve the same task and both pass CI. One stays
easy to change; the other quietly triples the cost of the next requirement. This
repository is a **quality gate that tells them apart before merge**, and shows
the evidence behind the decision.

The gate is not a coverage report and not a style linter. It answers:

> Given this patch, is there exactly one place to change when the next
> requirement lands?

```bash
cd cli && uv sync
uv run greenci lint --path ../core/src
```

Exit `0` = clean, `1` = rule violated, `2` = the gate itself could not run.
Code `2` is a separate code on purpose: a broken gate must never look like a
clean codebase.

---

## The risk, made reproducible

**Risk:** a shipping-label check gets added to one dispatch path; the other two
still release unlabelled orders. Functional tests pass, so CI is green.

Run the whole experiment with one command:

```bash
uv run --project core python experiments/reproduce.py
```

It runs the same behavioural tests against every patch, then asks the gate for a
decision, and fails if the observed table differs from this:

```
                               gate    errors   fix sites
Patch A  (shared dispatch)     PASS       0          0
Patch B0 (three copies)        FAIL       3          3
Patch B  (portal-only edit)    FAIL       2          2
Patch C  (guard after release) FAIL       1          1
```

`fix sites` is the number of distinct places a fix must be applied. Three
unprotected paths with **one** fix site is a one-line change. Three paths with
**three** fix sites is three chances to miss one next time.

### Evidence, per the brief

- Several findings can share **one** fix site. That collapse is the signal: it
  is what Patch A has and Patch B does not.
- A guard placed _after_ `order["status"] = "dispatched"` is reported, because
  ordering is part of the rule. Patch C raises the expected exception, so a test
  that only checks "it raised" passes — and the order was already released.
- The finding prints the ordered `trace` from entry point to the unprotected
  action, the `fix site`, the `code`, and a `reproduce:` line.

### Relevant code, and the exact finding

```bash
uv run --project cli greenci lint --path examples/patch-b/src
```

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

result: FAIL (2 distinct fix site(s) required) - 2 error(s), 0 warning(s), 0 info
```

Compare with Patch A, where one guard in `dispatch()` protects portal, API and
batch:

```bash
uv run --project cli greenci lint --path examples/patch-a/src
# result: PASS - 0 error(s), 0 warning(s), 0 info
```

### One command, same result

```bash
uv run --project cli greenci lint --path examples/patch-b/src --format json
```

The JSON report carries `rules_digest`, the engine version and every file
scanned. Re-run it on the same tree with the same `greenci` version and the
output is byte-identical — that is what "reproducible" means here, and there is a
test asserting it (`test_json_report_identical_across_runs`).

---

## Running the examples

The fixtures under `examples/` are inputs to the gate, not scripts you install.
There are two ways to point the CLI at them.

### From the repository root

`uv run --project cli` runs the CLI inside `cli/.venv`, so this works from the
root without activating anything:

```bash
# the two smallest fixtures: one clean file, one violation
uv run --project cli greenci lint --path examples/minimal/good.py   # exit 0
uv run --project cli greenci lint --path examples/minimal/bad.py    # exit 1

# the four experiment patches
uv run --project cli greenci lint --path examples/patch-a/src           # PASS
uv run --project cli greenci lint --path examples/patch-b0-unguarded/src # FAIL, 3 fix sites
uv run --project cli greenci lint --path examples/patch-b/src           # FAIL, 2 fix sites
uv run --project cli greenci lint --path examples/patch-c-fake-fix/src  # FAIL, 1 fix site

# the brace-tracked languages (heuristic confidence, not exact)
uv run --project cli greenci lint --path examples/multilang             # FAIL, 4 fix sites
```

Add `--no-sync` to skip the lock check once everything is installed:
`uv run --project cli --no-sync greenci ...`.

### From inside `cli/`

Paths are then relative to `cli/`, hence the `../`:

```bash
cd cli
uv run greenci lint --path ../examples/patch-b/src
```

### What you should see

| fixture | exit | result |
| ------- | ---- | ------ |
| `examples/minimal/good.py` | `0` | PASS — 3 units, no findings |
| `examples/minimal/bad.py` | `1` | FAIL — 1 finding, 1 fix site |
| `examples/patch-a/src` | `0` | PASS — one shared guard covers all entry points |
| `examples/patch-b0-unguarded/src` | `1` | FAIL — 3 findings, 3 fix sites |
| `examples/patch-b/src` | `1` | FAIL — 2 findings, 2 fix sites |
| `examples/patch-c-fake-fix/src` | `1` | FAIL — 1 finding, the guard runs too late |
| `examples/multilang` | `1` | FAIL — 4 findings across Java and TypeScript |

Exit `1` is the expected outcome for a failing patch. That is the gate doing its
job, not a broken command — CI is what turns `1` into a blocked merge.

`examples/patch-*/src` are also imported by the behaviour tests in
`core/tests/test_example_behaviour.py`, and the whole table is asserted by
`experiments/reproduce.py`:

```bash
uv run --project core python experiments/reproduce.py
```

### Interactive exploration

```bash
cd cli
uv run greenci explain --rule S001_SHIPPING_LABEL --path ../examples/patch-b/src
uv run greenci lint --path ../examples/patch-b/src --format json > report.json
```

---

## Why this is deterministic

| Input            | Recorded in                                |
| ---------------- | ------------------------------------------ |
| source tree      | `reproducibility.files_scanned`            |
| rule set         | `rules_digest` — stable hash of every rule |
| engine semantics | `engine` + `engine_version`                |
| CLI version      | `tool.version`                             |

The gate does not execute project code, does not touch the network, and does not
shell out to another scanner. Nothing outside those four inputs can change the
answer, so a reviewer gets the same decision you did.

`confidence` distinguishes `exact` (Python, stdlib `ast`) from `heuristic`
(brace-tracked Java/TypeScript/JavaScript/PHP). The value is printed so a
reviewer knows how far to trust the line number — never the finding itself.

---

## Commands

Run the CLI from its own package, so it uses `cli/.venv` and never the engine's:

```bash
cd cli && uv run greenci <command>
```

| command                                                  | purpose                                       |
| -------------------------------------------------------- | --------------------------------------------- |
| `greenci lint --path src/`                               | scan and fail on violations                   |
| `greenci lint --path src/ --format json`                 | machine-readable report with provenance       |
| `greenci lint --path src/ --format sarif`                | SARIF 2.1.0 for code scanning                 |
| `greenci explain --rule S001_SHIPPING_LABEL --path src/` | the rule, its findings, the reproduce command |
| `greenci list-rules`                                     | rule ids, kinds, severities, languages        |
| `greenci version`                                        | CLI, engine and rule-set digest               |

Useful flags: `--fail-on {info,warning,error}`, `--include PREFIX`,
`--exclude NAME`, `--entry-point GLOB`, `--output FILE`, `--quiet`,
`--max-findings N`.

---

## Running inside the coding loop

CI catches a lie at push time. The same gate also runs while an AI agent is
still editing: `.github/hooks/greenci.json` registers VS Code hooks that run the
`hook` package (`python -m hook`) and stop a bad edit before it lands.

The `preToolUse` entry is the real gate. When an edit would introduce a new
violation, the hook returns `permissionDecision: "ask"` — the write is **paused**,
the rule ID, location, fix site and offending lines are shown, and you choose
whether to allow it or send it back to be fixed. A clean edit gets no verdict and
proceeds untouched.

Nothing to install — repository hooks load automatically in a trusted
workspace. A `sessionStart` entry injects the engine version and rule digest
into the session, so a hook that failed to load is visible instead of being
mistaken for a hook that keeps passing.

The manifest calls a small launcher (`.github/hooks/greenci.sh` and `greenci.ps1`)
rather than `uv run`, because a hook that fails to start is read as a **denial of
every tool** — that is not a hypothetical, it is what a bare `python3` did on
Windows by resolving to the Microsoft Store alias stub. The launcher finds the
package venv, falls back to any real interpreter, and always exits `0`, emitting
`{}` ("no decision") when the gate cannot run. A degraded environment skips the
check and says so; it never wedges the session. Run `cd hook && uv sync` to give
the gate an interpreter it can actually use.

The scope split is deliberate. **The changed file decides whether to run** (a
docs or fixture edit must not spawn a scan); **the whole project decides the
verdict**, because `S001` is a reachability property — a guard deleted in
`core.py` is only visible when the entry point in `api.py` is analysed too.

Two properties keep the pause honest. The verdict compares the **proposed** file
against the tree that is currently on disk, so asking is stateless — a denied
edit writes nothing, and the next identical attempt pauses again instead of being
quietly treated as pre-existing. And only *new* violations pause: a file that was
already broken does not re-prompt on every touch.

`postToolUse` stays as a backstop for edits the pause cannot judge — a
search/replace fragment carries no complete file to analyse — and fails open (a
broken hook must not wedge the agent). The CI job remains the non-negotiable
gate. Details in `docs/ONBOARDING.md`.

---

## Rules

| id                               | kind                 | severity | question                                                     |
| -------------------------------- | -------------------- | -------- | ------------------------------------------------------------ |
| `S001_SHIPPING_LABEL`            | `guard_reachability` | error    | does every path to a dispatch cross the label guard _first_? |
| `S002_SINGLE_DISPATCH_SOURCE`    | `single_source`      | warning  | is this body duplicated, so one copy will be missed?         |
| `S003_NO_DIRECT_DISPATCH_BYPASS` | `forbidden_call`     | warning  | does an entry point bypass the shared library?               |
| `GATE000_PARSE_ERROR`            | engine               | error    | a file could not be parsed, so rules are blind there         |
| `GATE001_NO_SOURCES`             | engine               | error    | nothing was scanned, so the pass would be vacuous            |

The two `GATE*` findings are emitted by the engine itself. A gate that cannot see
must never report success, so an unparseable file or an empty source tree fails
the run instead of passing quietly.

Rules are YAML in `core/src/core/rules/`, validated on load. A malformed rule
exits `2`; it never silently passes code. See `docs/ONBOARDING.md` to add one.

---

## The demo: two green patches, one blocked

`examples/` proves the engine works on fixtures. `demo/` is the version of the
same story a reviewer can actually run: a small refund service, a rule about it,
and two AI-generated patches that both pass the test suite.

```bash
uv run --project core python demo/reproduce.py   # narrated, exits non-zero on drift
uv run --project cli python demo/check_demo.py   # the single assertion CI enforces
```

The ticket is "a refund must reject payments nobody is accountable for". Patch A
adds one guard to the shared refund path. Patch B deletes that path, copies the
flow into the portal, the API and the batch job, and guards only the portal —
because that is the one the ticket mentioned.

```
patch                             today's CI   portal   api    batch   gate    sites needed   still open
baseline (no patch)               green        FAIL     FAIL   FAIL    FAIL    1              1
A  one guard on the shared path   green        PASS     PASS   PASS    PASS    1              0
B  guard only in the portal       green        PASS     FAIL   FAIL    FAIL    3              2
B' B + the two missing guards     green        PASS     PASS     PASS    PASS    3              0
A' the guard, after the ledger    green        FAIL     FAIL   FAIL    FAIL    1              1
```

`sites needed` matches the presentation's column of the same name: Patch A needs
one guard, Patch B needs three. `still open` is what the gate reports today,
because that is what a reviewer has to fix.

The last row is the trap a plausible fix walks into. A' has the same one-line
guard as A, on the same function — just below `ledger.record()`. Its tests are
green, every path calls the guard and its coverage is identical to A. Only the
ordering of the rule's action markers separates them, which is why the earliest
marker is the ledger write and not the status line after it.

Both candidate patches are green on `demo/project/tests`, which is the entire
point: the leak exists only for questions those tests do not ask. The demo asks
them, one entry point at a time (`demo/experiment`), and then shows that the rule
did not need to be told which entry points exist.

Note the baseline row too: three unprotected paths but `sites needed = 1`. That
is the whole argument for A over B, and the gate reports it without being asked.
See [demo/README.md](demo/README.md) for the one-command reproduction of any
single cell in that table.

---

## Where SonarQube fits

SonarQube gives a baseline for coverage and duplication. That baseline is
necessary and not sufficient: coverage on Patch B is _high_, because all three
copies execute. The gate adds the evidence coverage cannot — which paths reach the
protected action without crossing the guard, and how many distinct places a fix
requires.

The demo measures that gap rather than asserting it. Under the same test suite,
Patch A and Patch B have **identical line coverage of the guard module** (11/19)
— the portal alone touches every line of it. Coverage counts lines executed, not
entry points protected, so it cannot separate the two patches on the one axis
that matters here.

What differs is which entry points actually reach the guard: 3 of 3 for A, 1 of
3 for B. The gate reports that, plus how many distinct places a fix requires.
Run `uv run --project core python demo/reproduce.py` and read section [3].

---

## Layout

Four independent uv packages. Each has its own `pyproject.toml`, its own
`.python-version` and its own `.venv`; nothing is installed twice and nothing is
shared, so `uv sync` in one directory never changes another.

```
core/         the engine: analysis, language extractors, rule loader, rule YAML
  src/core/     engine.py, findings.py, languages.py, rules.py, rules/*.yaml
  tests/        engine, determinism, rule-validation and fixture behaviour tests
cli/          the command line: argparse surface, exit codes, renderers
  src/cli/      cli.py, __main__.py
  tests/        CLI contract tests (exit codes, text/json/sarif output)
rest/         the HTTP wrapper: `POST /lint`, `GET /health`, same report schema
hook/         the VS Code agent hook: `preToolUse` pause, `postToolUse` backstop
  src/hook/     hook.py, _bootstrap.py (stdlib-only launcher), __main__.py
  tests/        hook contract tests (payload dialects, baseline, pause/allow)
examples/     Patch A, B0, B, C from the experiment, plus Java and TypeScript
experiments/  reproduce.py — the end-to-end demonstration and its assertions
demo/         a runnable demo: refund service, demo rule, patches, narration
docs/         ONBOARDING.md, PROJECT_OVERVIEW.md
```

The dependency direction is one-way: `cli`, `rest` and `hook` depend on `core`,
and `core` depends on neither. That is what keeps the engine testable and
reusable without a UI.

### REST surface

The same engine is served over HTTP with only the standard library:

```bash
uv run --project rest python -m rest --port 8000
curl -s localhost:8000/health
curl -s localhost:8000/lint -H 'Content-Type: application/json' \
  -d '{"path": "examples/patch-b/src"}'
```

`POST /lint` returns the identical `greenci.report/1` document as
`--format json`, with `200` for clean, `422` for findings and `400` when the gate
cannot run. See [rest/README.md](rest/README.md).

The hook manifest lives at `.github/hooks/greenci.json` — see
"Running inside the coding loop" below and `docs/ONBOARDING.md` for where the
file is actually discovered from, which is the workspace folder rather than the
repository root.

### Working on one package

```bash
cd core && uv sync && uv run pytest     # engine only
cd cli  && uv sync && uv run pytest     # CLI only
cd rest && uv sync && uv run pytest     # REST only
cd hook && uv sync && uv run pytest     # hook contracts only
```

`cli`, `rest` and `hook` install `core` from `../core` as an editable path
dependency, so an engine edit is visible immediately without reinstalling —
while each package keeps its own `.venv`.

Further reading: `docs/PROJECT_OVERVIEW.md` (architecture and metric rationale),
`docs/ONBOARDING.md` (install, commands, how to read a finding).
