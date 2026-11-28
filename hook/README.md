# Hook

The greenci quality gate wired into the agent loop. It answers one question for
every file edit an agent attempts: **does this edit introduce a rule violation
that was not already there?** If it does, the edit is paused for the user to
decide (or, after the write, reported back to the agent).

The gate itself lives in the sibling `core` (engine) and `cli` (command line)
packages; this package is only the VS Code hook adapter around them.

## Layout

```
hook/
  src/hook/
    __init__.py      re-exports: main, run (guarded: never fails closed)
    hook.py          the hook: payload parsing, gate invocation, verdicts
    _bootstrap.py    stdlib-only launcher: finds an interpreter, always exits 0
    __main__.py      `python -m hook`
  tests/             hook contract tests (payload dialects, baseline, pause/allow)
```

## Install

```bash
uv sync
```

## Test

```bash
uv run pytest
```

## Run

The hook reads a JSON payload on stdin and writes a JSON verdict on stdout:

```bash
echo '{"hook_event_name":"SessionStart"}' | uv run python -m hook
uv run greenci-hook < payload.json
```

In the agent loop it is invoked by the manifest at
`.github/hooks/greenci.json`:

```json
{
  "version": 1,
  "hooks": {
    "preToolUse": [
      {
        "type": "command",
        "bash": "sh .github/hooks/greenci.sh",
        "powershell": "powershell.exe -NoProfile -ExecutionPolicy Bypass -File .github/hooks/greenci.ps1",
        "cwd": ".",
        "timeoutSec": 120
      }
    ]
  }
}
```

(`postToolUse` and `sessionStart` use the same two commands.) The manifest sets
no environment of its own, so the wrappers locate the repository, the interpreter
and the package `src` trees themselves.


## Behaviour

- **Exit `0` always.** A verdict is payload, not a failure: a non-zero exit makes
  the harness discard stdout, which would lose the rule id. Only findings from
  the gate ever block.
- **Fail open.** Any internal error (gate timeout, unreadable payload, crash)
  allows the tool call and says so. A hook that wedges the agent is worse than no
  hook. This matters more than it sounds: the harness reads a non-zero
  `preToolUse` exit as **deny**, so a missing interpreter would block *every*
  tool, including the ones needed to fix the problem.
- **Pre-write pauses.** `preToolUse` compares the *proposed* file against the
  tree on disk, so asking is stateless — a denied edit writes nothing and the
  next identical attempt pauses again.
- **Post-write backstops.** `postToolUse` compares against a per-project baseline
  (`.greenci-hook-baseline.json`) and blocks only findings the edit introduced.
  Pre-existing findings never block, otherwise an agent could not work in a
  repository that already fails the gate.

## Dependencies in the hook path

The hook runs on every tool call on machines the repository does not control, so
the launcher is built to outlive a broken setup:

| Situation | What happens |
| --- | --- |
| `uv sync` has been run | `hook/.venv` is used; the gate runs normally. |
| No `.venv`, but Python on `PATH` | That interpreter is used. |
| No interpreter at all | `{}` on stdout, a note on stderr, exit `0`: the edit is neither paused nor blocked. |
| `pyyaml` missing | The gate cannot load rules, so it reports the error and allows the edit. |
| `python3` is the Microsoft Store alias | Rejected by path; the search continues. |

`_bootstrap.py` is deliberately standard-library-only and written for any
Python 3.9+, because it is the one file that has to start before anything else
works. The shell wrappers never call `python3` for the same reason.

## Notes on the package layout

`hook.py` locates the repository root relative to itself
(`hook/src/hook/hook.py` → three levels up) so `python -m cli` and
`import core.engine` resolve even when nothing is installed. When the package is
installed as a wheel there are no sibling checkouts, so it falls back to the
working directory and uses the installed distributions instead.

`_bootstrap.py` does not rely on that depth: it walks up until it finds a
directory containing both `core/` and `cli/`, so moving the package inside the
repository cannot silently point it at the wrong tree.

