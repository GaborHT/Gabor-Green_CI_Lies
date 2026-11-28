# Gábor--Green-CI-Lies

Static analysis tool

## Layout

Three standalone uv projects. Each one has its own `pyproject.toml`,
`uv.lock`, and `.venv`, and can be developed, tested, and published entirely
on its own:

| package | purpose                                  |
| ------- | ---------------------------------------- |
| `cli`   | command-line entry point                 |
| `core`  | the analysis engine (`core.greenci`)     |
| `rest`  | HTTP API                                 |

There is deliberately **no** root `pyproject.toml`: the packages share no
dependencies and nothing depends on another package, so keeping them separate
avoids a coupling that isn't real. That means every `uv` command is run from
inside the package you are working on — there is no repository-wide `uv sync`.

## Getting started

Requires [uv](https://docs.astral.sh/uv/). Pick a package and sync it:

```bash
cd core
uv sync
```

`uv sync` creates that package's own `.venv` and installs the package itself in
editable mode, so `uv run` sees your working copy.

## Running

Every command is scoped to one package:

```bash
cd core
uv run pytest                                  # core test suite
uv run core                                    # entry point
uv run greenci version                         # the analysis gate
uv run python experiments/reproduce.py         # end-to-end demonstration
```

The other two packages follow the same pattern:

```bash
cd cli   && uv sync && uv run pytest && uv run cli
cd rest  && uv sync && uv run pytest && uv run rest
```

To run every suite in one go, loop over the packages:

```bash
for pkg in cli core rest; do (cd "$pkg" && uv run pytest) || exit 1; done
```

## Dependencies

Each package owns its lockfile (`cli/uv.lock`, `core/uv.lock`,
`rest/uv.lock`). Add a dependency from inside the package you want it in:

```bash
cd core
uv add some-library
```

That updates `core/pyproject.toml` and `core/uv.lock` only, leaving the other
packages untouched. Since the projects are not a workspace, a dependency added
to one is not visible to the others.

