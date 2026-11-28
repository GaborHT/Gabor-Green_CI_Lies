# Rest API

This package is a runnable wrapper around the core linting library.

It is a standalone uv project with its own `uv.lock` and `.venv`, independent of
`cli` and `core`.

# Getting started

```bash
uv sync     # creates rest/.venv
uv run rest
```

# Testing

You can run tests using

```bash
uv run pytest
```
