# Cli

The command-line wrapper around the engine. All of the argparse surface, the
exit-code contract and the `text` / `json` / `sarif` renderers live here; all of
the analysis lives in `../core`.

## Layout

```
cli/
  src/cli/
    __init__.py   re-exports main and the exit codes
    __main__.py   `python -m cli`
    cli.py        parser, subcommands, renderers, external orchestration
    external.py   the combined document, digests, severity/path normalisation
    adapters/     one module per external scanner; imported lazily
  tests/          CLI contract tests (exit codes, output formats)
```

## Install

```bash
uv sync
```

`core` is installed from `../core` as an editable path dependency, so engine
changes are picked up without reinstalling — but each package still gets its
own `.venv`, and `uv sync` here never writes to `../core/.venv`.

## Run

```bash
uv run greenci lint --path ../examples/patch-b/src
uv run greenci list-rules
uv run greenci explain --rule S001_SHIPPING_LABEL --path ../examples/patch-b/src
uv run greenci version
```

Or without the console script:

```bash
uv run python -m cli lint --path ../examples/patch-b/src
```

## Test

```bash
uv run pytest
```

## Exit codes

| code | meaning |
| ---- | ------- |
| `0`  | no finding at or above `--fail-on` |
| `1`  | at least one finding at or above `--fail-on` |
| `2`  | usage / configuration / internal error — never "the code is clean" |

## External scanners

The engine walks a call graph, which is why it can say "the portal, the API and
the batch job all reach this call". A third-party scanner cannot: it has no call
graph, so it can only recognise a pattern that is wrong wherever it appears.
That is real value — breadth, from mature rule sets — but it is a *different*
kind of evidence.

The `--external` flag composes one into the same gate decision, and the design
goal is that the difference stays visible:

```bash
uv run greenci lint \
  --path ../examples/patch-b/src \
  --external semgrep \
  --external-config ../demo/external-rules/no-bare-status-string.yaml \
  --expect-external-version semgrep==1.187.0
```

| flag | meaning |
| ---- | ------- |
| `--external TOOL` | run this scanner too; repeatable |
| `--external-config PATH` | the rule set the scanner uses; repeatable, and **required** |
| `--expect-external-version TOOL==VERSION` | fail with `2` if the scanner's version differs |

### Four invariants, each with a test

1. **A missing or broken tool is never a pass.** Absent binary, timeout, unknown
exit code, unparseable JSON, or a payload carrying `errors[]` alongside
`results[]` — every one exits `2` with a message naming the cause. A gate that
quietly skips an absent scanner is a green CI lie with extra steps.
2. **External findings can only add, never subtract.** The engine report is
embedded verbatim under `engine_report`; only `decision` accounts for both
sources. An external finding is not a fix site and never clears one.
3. **Deterministic or not at all.** Canonical sort order, recorded tool version,
no timestamps, no floats, no absolute paths.
4. **No `--external` ⇒ byte-identical output.** The adapter is imported lazily, so
without the flag the old code path is the only code path.

### Which sources decided

With `--external` the JSON document is `greenci.combined/1`:

```jsonc
{
  "schema": "greenci.combined/1",
  "engine_report": { /* verbatim greenci.report/1 */ },
  "external": { "findings": [ /* no trace, no fix_site */ ] },
  "decision": {
    "fail_on": "error",
    "engine_failed": true,
    "external_failed": false,
    "decided_by": ["engine"],
    "exit_code": 1,
    "note": "External findings only. They carry no call-graph evidence: ..."
  }
}
```

`decided_by` is the field to read: it names which sources actually failed the
gate. In text output the `external:` section always prints, even with zero
findings, so "the scanner ran and found nothing" cannot be mistaken for "the
scanner never ran". In SARIF every external result carries
`properties.evidence = "external"` and `properties.tool_version`, in the same
single run as the engine's results.

### Why the config is mandatory

There is no fallback to a remote rule registry. "Whatever the registry contains
today" is the opposite of a reproducible decision, so `--external` without
`--external-config` is a usage error, not a default.

### Observed Semgrep behaviour (1.187.0)

| exit | meaning |
| ---- | ------- |
| `0` | ran to completion — **with or without findings** |
| `1` | findings found, only when `--error` is passed |
| `2` | fatal error (e.g. a target that does not exist) |
| `7` | invalid configuration |

`0` is *not* "clean". That is why the adapter always reads findings from
`results[]` and never from the exit code, and why `--error` is deliberately not
passed: it would make the exit code a second, redundant signal that can disagree
with the payload. Any code outside the observed set is treated as unknown and
fails the run.

The recorded `command` also shows how the config path is expressed. The scanner
runs with `cwd` set to the scan root, so the config is passed relative to *that*
directory; expressing it relative to the caller's directory was observed to make
Semgrep exit `7` with "config does not exist".

### Digest stability

Raw scanner JSON is not stable: Semgrep emits a `time` block with wall-clock
timings, so two identical runs differ in their bytes. Observed directly —
hashing the raw payload gave `035bd39c2bd4a77b` then `818e512e73f80d9e` for the
same input. The digest is therefore taken over the canonical payload with the
volatile keys (`time`, `profiling_results`, `stats`) removed, and is documented
as a digest of *that*, not of the byte stream.

### Adding another scanner

`cli/external.py` holds the parts that are tool-agnostic: the severity ladder,
path containment, the digest, the combined document. `cli/adapters/<tool>.py`
holds only translation. An adapter needs a `run()`, a `cached_version()`, a
`paths()` factory and to raise `ExternalToolError` on anything it cannot trust;
it must never make the gate decision itself. Register the name in
`SUPPORTED_TOOLS` and it becomes available to `--external`.
