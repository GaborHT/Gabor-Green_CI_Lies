# Gábor--Green-CI-Lies

Static analysis tool

## Layout

A uv workspace with three member packages, each an independent project under
`src/`:

| package | purpose                                  |
| ------- | ---------------------------------------- |
| `cli`   | command-line entry point                 |
| `core`  | the analysis engine (`core.greenci`)     |
| `rest`  | HTTP API                                 |

## Getting started

Requires [uv](https://docs.astral.sh/uv/). One sync at the repository root
installs every member and creates a single `.venv`:

```bash
uv sync
```

## Running

The whole workspace can be driven from the repository root:

```bash
uv run pytest                     # all member test suites
uv run greenci version            # the analysis gate
uv run core                       # core package entry point
uv run python core/experiments/reproduce.py   # end-to-end demonstration
```

Each member still works on its own, which is useful when iterating on one
package:

```bash
cd core
uv run pytest
uv run greenci lint --path examples/patch-b/src
```

## Dependencies

`uv.lock` at the repository root is the single lockfile for the workspace.
Add a dependency to one member by running `uv add` inside that package; `uv`
records it in the root lock.

