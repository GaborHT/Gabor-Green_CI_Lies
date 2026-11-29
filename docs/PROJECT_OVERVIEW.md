# Project overview

`greenci` is a deterministic quality gate for AI-generated code. It answers one
question the test suite cannot: _given this patch, is there exactly one place to
change when the next requirement lands?_

```
┌─────────────────────┐      ┌─────────────────────┐
│   API (REST)        │      │   Batch Jobs        │
└─────────┬───────────┘      └──────────┬──────────┘
          │                             │
          └──────────────┬──────────────┘
                         ▼
              ┌─────────────────────┐
              │   Core Library      │   ← shared dispatch logic
              └─────────┬───────────┘
                        ▲
                        │  static analysis, no execution
              ┌─────────┴───────────┐
              │   greenci CLI       │   ← deterministic quality gate
              │  lint · explain     │
              │  list-rules·version │
              └─────────────────────┘
```

The CLI and the core library are the only boxes. There is no "Portal" box because
the portal is one of the entry points _into_ the core library, not a separate
column of logic — modelling it as a peer is what lets a portal-only fix look
complete.

## What "deterministic" means here

| Input            | Where it is recorded                               |
| ---------------- | -------------------------------------------------- |
| source tree      | `reproducibility.files_scanned` in the JSON report |
| rule set         | `rules_digest` (stable hash of every rule)         |
| engine semantics | `engine` + `engine_version`                        |
| CLI version      | `tool.version`                                     |

Same four inputs ⇒ same findings list, byte for byte. The gate never executes
project code, never calls the network and never shells out to another scanner,
so there is nothing outside those four inputs that can change the answer.

## The failure mode this gate catches

A patch that adds a shipping-label check to the wrong place still passes
functional CI. The gate models the fix as a **guard-reachability** property:

- find every unit that performs the dispatch action (a configured side-effect
  marker, or a non-guard call),
- walk the call graph from every detected entry point to each such unit,
- fail when a path reaches the action without crossing a guard **before** it.

Ordering is part of the rule. A guard that runs after `order["status"] =
"dispatched"` is reported, because it is a fake fix: it makes a naive test green
while the order has already left.

## Metrics a reviewer can compare

`report.fix_sites()` is the number of distinct places a fix must be applied. It
is the single most useful number for choosing between two green patches:

```
                              gate   errors   fix sites
Patch A (shared dispatch)     PASS      0          0
Patch B0 (three copies)       FAIL      3          3
Patch B  (portal-only edit)   FAIL      2          2
Patch C  (guard after release) FAIL     1          1
```

Three unprotected paths with **one** fix site is a one-line change. Three paths
with **three** fix sites is three future opportunities to miss one. Both patch A
and patch B are plausible outputs of the same prompt; only one of them stays easy
to change.

## Rule kinds

| kind                 | question it answers                                              |
| -------------------- | ---------------------------------------------------------------- |
| `guard_reachability` | does every path to a protected action cross the guard, first?    |
| `single_source`      | is this body duplicated, so a change will be missed in one copy? |
| `forbidden_call`     | does an entry point bypass the shared library?                   |

Two built-in findings are emitted by the engine itself, not by a rule file:

| id                    | when                                                        |
| --------------------- | ----------------------------------------------------------- |
| `GATE000_PARSE_ERROR` | a source file could not be parsed, so rules are blind there |
| `GATE001_NO_SOURCES`  | nothing was scanned, so the pass would be vacuous           |

Both are `error` severity. A gate that cannot see must never report success.

Rules are YAML, validated on load. A malformed rule exits `2`; it never
degrades into a silent pass.

## Repository layout

Four independent uv packages, each with its own `.venv`. Dependencies point one
way only: `core` ← `cli`, `core` ← `rest`, `core` ← `hook`.

```
core/
  src/core/
    __init__.py     public surface: Engine, scan, Report, rules, versions
    _meta.py        __version__, ENGINE_NAME, ENGINE_VERSION
    engine.py       call graph + rule evaluation + fix-site accounting
    languages.py    exact Python (ast) and heuristic brace-tracked extractors
    rules.py        YAML loading, validation, rule-set digest
    findings.py     Finding/Report model
    reporting.py    the greenci.report/1 document, shared by CLI and REST
    rules/          declarative rules (shipping_label.yaml, structure.yaml)
  tests/            engine, determinism, rule validation, fixture behaviour
cli/
  src/cli/
    cli.py          argparse surface, exit codes, text/json/sarif renderers
    external.py     the combined document: composition without loss of evidence
    adapters/       one module per external scanner, imported lazily
    __main__.py     `python -m cli`
  tests/            CLI contract: exit codes, output formats, argument handling
  tests/            CLI contract: exit codes, output formats, argument handling
rest/
  src/rest/
    app.py          HTTP request/response translation over the engine
    __main__.py     `python -m rest`
  tests/            HTTP contract: status codes, body shape, /health
hook/
  src/hook/
    hook.py         the VS Code agent hook: payload dialects, baseline, verdicts
    _bootstrap.py   stdlib-only launcher: finds an interpreter, always exits 0
    __main__.py     `python -m hook`
  tests/            hook contract: pause/allow, baseline deltas, both dialects
examples/           the four patches from the experiment + Java/TypeScript
experiments/        reproduce.py — the end-to-end demonstration
docs/               onboarding, this overview
```

The split is what keeps the engine reusable: `core` imports neither `cli` nor
`rest`, so the analysis can be tested, embedded or served without a command
line. The renderers and the exit-code contract live with the CLI that owns them.

`cli` is also the **composition layer**: it is the only package that can combine
the engine's verdict with a third-party scanner's (`--external`), because it owns
the exit code. Composing lives there for the same reason the analysis does not:
the engine stays ignorant of other tools, and the combined decision is asserted
against a contract (`greenci.combined/1`) rather than emerging from wherever the
last `if` happened to sit.

## Where coverage tools fit

SonarQube answers "which lines ran?". This gate answers "which _paths_ are
protected, and how many places must change next time?". They are complementary:
coverage on Patch B is high because all three copies execute; that is exactly why
coverage alone does not surface the problem.
