# CLI

This package is a runnable wrapper around the core linting library.

It is a standalone uv project with its own `uv.lock` and `.venv`, independent of
`core` and `rest`.

# Getting started

```bash
uv sync     # creates cli/.venv
uv run cli
```

# Testing

You can run tests using

```bash
uv run pytest
```
