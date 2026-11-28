# Core

This package is the core library responsible for linting code.

It also contains the `core.greenci` subpackage: the deterministic quality gate
prototype (a CLI, an AST/brace-tracking engine and YAML rule files). It is
self-contained — nothing in `cli` or `rest` depends on it.

`cli`, `core` and `rest` are independent uv projects — `core` shares no code
with the other two, so it has its own `uv.lock` and `.venv`. Run uv commands
from inside `core/`.

```bash
uv run greenci lint --path examples/patch-b/src   # the gate
uv run greenci list-rules                         # rule catalogue
uv run python experiments/reproduce.py            # the end-to-end demonstration
```

See [docs/PROTOTYPE.md](docs/PROTOTYPE.md),
[docs/PROJECT_OVERVIEW.md](docs/PROJECT_OVERVIEW.md) and
[docs/ONBOARDING.md](docs/ONBOARDING.md).

# Testing

You can run tests using

```bash
uv run pytest
```
