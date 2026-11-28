# Core

The linting engine. It owns the analysis pipeline, the language extractors, the
declarative YAML rules and the report model — and nothing else.

It has no command-line or HTTP surface: those live in the sibling `cli` and
`rest` packages, which depend on this one. That direction is deliberate, so the
engine can be reused and tested without dragging a UI along with it.

## Layout

```
core/
  src/core/
    __init__.py      re-exports: Engine, scan, Report, rules, versions
    _meta.py         __version__, ENGINE_NAME, ENGINE_VERSION
    engine.py        file discovery, call graph, rule evaluation
    findings.py      Finding / Report / ScanMeta data model
    languages.py     Python + JS/TS extractors
    rules.py         YAML rule loading and validation
    reporting.py     the shared greenci.report/1 document (CLI + REST)
    rules/*.yaml     the rules themselves (data, not code)
  tests/             engine tests
```

## Install

```bash
uv sync
```

## Test

```bash
uv run pytest
```

## Use

```python
from core import Engine

report = Engine().scan("path/to/src")
for finding in report.sorted_findings():
    print(finding.location(), finding.rule_id, finding.message)
```

`report.meta` carries the engine version, the rules digest and the file
manifest, which is what makes a decision reproducible.
