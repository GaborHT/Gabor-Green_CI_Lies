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
    cli.py        parser, subcommands, renderers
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
