# Rest API

A runnable wrapper around the core linting library. The HTTP surface is still a
skeleton — `main()` only prints — but the package boundary is already the final
one: `rest` depends on `core` from `../core` and owns its own `.venv`.

## Layout

```
rest/
  src/rest/__init__.py   entry point (skeleton)
  tests/
```

## Install

```bash
uv sync
```

## Test

```bash
uv run pytest
```

