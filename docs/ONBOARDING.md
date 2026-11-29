# Running the CLI locally

The project is four independent uv packages. `cli`, `rest` and `hook` all wrap
`core`; each has its own `pyproject.toml` and its own `.venv`, so syncing one
never disturbs the others.

The gate uses no network access at scan time, so a local result matches CI
exactly.

## Install

```bash
cd core && uv sync       # the engine (PyYAML is its only runtime dependency)
cd ../cli && uv sync     # the console script; installs core from ../core
```

`uv sync` in `cli/` reads `[project.scripts] greenci = "cli:main"` from
`cli/pyproject.toml` and creates `cli/.venv/`, so the `greenci` command is
available through `uv run` in that directory. `uv run python -m cli` works too.

There is deliberately no repository-root environment. If you find yourself
needing one, something is importing across the package boundary that should go
through `core`'s public API instead.

## First run

```bash
cd cli
uv run greenci version            # CLI + engine + rule-set digest
uv run greenci list-rules         # every rule id, kind, severity and language
uv run greenci lint --path ../core  # the gate itself
```

Exit codes are the contract CI reads:

| code | meaning                                      |
| ---- | -------------------------------------------- |
| `0`  | no finding at or above `--fail-on`           |
| `1`  | at least one finding at or above `--fail-on` |
| `2`  | usage, configuration or internal error       |

Code `2` is deliberately distinct: a broken gate must never look like a clean
codebase.

## Everyday commands

Run these from inside `cli/` (the `greenci` script lives in `cli/.venv`):

```bash
# Fail on warnings too, and write a machine-readable report.
uv run greenci lint --path ../core --fail-on warning --format json --output greenci.json

# Explain why one rule fired, with the trace and the reproduce command.
uv run greenci explain --rule S001_SHIPPING_LABEL --path ../examples/patch-b/src

# Treat handler-shaped functions as entry points when the call graph cannot
# infer them (for example a framework that calls handlers by reflection).
uv run greenci lint --path ../core --entry-point 'handle*' --entry-point main
```

## Reading a finding

```
[1/2] ERROR S001_SHIPPING_LABEL  app.py:28  (python, exact)
        Order dispatched without verifying a shipping label exists.
        Unprotected path from api entry api_dispatch(): api_dispatch.
        unit: api_dispatch()
        trace:
          - app.py:28 api_dispatch()
        fix site: app.py:28 api_dispatch()
        code:
          | def api_dispatch(order: dict) -> dict:
          |     order["status"] = "dispatched"
        fix: Call a shipping-label guard before dispatch ...
```

- `path:line` is where the reviewer should look.
- `trace` is the ordered route from an entry point to the unprotected action.
- `fix site` is where a fix belongs. Several findings can share one fix site;
  the summary reports how many distinct fix sites a patch needs. That number is
  the difference between one shared guard and three copies.
- `confidence` is `exact` for Python (stdlib AST) and `heuristic` for the
  brace-tracked languages. The word is there so a reviewer knows how much to
  trust the line number, not the finding itself.

| rule id                          | kind                 | severity | question                                                |
| -------------------------------- | -------------------- | -------- | ------------------------------------------------------- |
| `S001_SHIPPING_LABEL`            | `guard_reachability` | error    | every path to a dispatch crosses the label guard first? |
| `S002_SINGLE_DISPATCH_SOURCE`    | `single_source`      | warning  | is this body duplicated in several copies?              |
| `S003_NO_DIRECT_DISPATCH_BYPASS` | `forbidden_call`     | warning  | does an entry point bypass the shared library?          |
| `GATE000_PARSE_ERROR`            | engine               | error    | a file could not be parsed, so rules are blind there    |
| `GATE001_NO_SOURCES`             | engine               | error    | nothing was scanned, so a pass would be vacuous         |

The `GATE*` findings are emitted by the engine, not by a rule file. They exist so
a gate that cannot see never reports success. To scan a tree that contains
generated code with syntax the extractor does not support, pass `--exclude`. Do
not silence them globally.

## Reproducing a decision

A decision is reproducible when three inputs match:

1. the source tree (the JSON report lists every file scanned),
2. the rule set (`rules_digest` in the JSON report and in `greenci version`),
3. the engine version (`greenci version`).

```bash
cd cli
uv run greenci lint --path ../core --format json > run1.json
uv run greenci lint --path ../core --format json > run2.json
diff run1.json run2.json          # must be empty
```

## Running the demonstration

```bash
uv run --project core python experiments/reproduce.py
```

The script confirms the expected table: Patch A passes with one fix site,
Patch B fails with two, and Patch C (a guard placed after the dispatch) fails
even though its exception-based test passes. It exits non-zero if the observed
result diverges, so it doubles as a regression test for the demonstration.

## The runnable demo

`experiments/` narrates the idea on fixtures. `demo/` is the same argument as a
project a reviewer can open: a small refund service, a demo-specific rule, and
two real patches that both pass `pytest`.

```bash
uv run --project core python demo/reproduce.py   # narrated table + evidence
uv run --project cli python demo/check_demo.py   # the one assertion CI enforces
```

Start at [demo/README.md](../demo/README.md). The short version: Patch A guards
the shared refund path once; Patch B copies the flow into each entry point and
guards only the portal. Both are green on `demo/project/tests`. The gate blocks
B and names the two entry points whose tests cannot see the difference.

### Making the block real

The gate returns exit `1`; whether that stops a merge is a repository setting,
not something the tool can assert about itself. On GitHub the `cli` and `demo`
jobs must be **required status checks** on the protected branch, otherwise a
red run is only a red run:

```
Settings -> Rules -> your ruleset -> Require status checks to pass
  require: cli, demo (green CI lies)
```

The names are the jobs' `name:` values from
[.github/workflows/ci.yml](../.github/workflows/ci.yml), verbatim. They are what
the Actions tab and the branch-protection picker show, so do not invent a label
such as `cli (quality gate)` — a required check that matches no job is silently
ignored, and the branch is then unprotected in practice while looking configured.
`cli` is the one that matters: it runs `uv run greenci lint` over `core/src`,
`cli/src`, `rest/src` and `hook/src`. `demo (green CI lies)` is the one that
proves the seam from the shipped command.

Without that, "the violating patch cannot be merged" is a claim about the tool,
not about the repository. With it, the exit code and the merge button are the
same fact.

## Trying it on the example fixtures

`examples/` holds inputs, not runnable apps: point the CLI at them. From the
repository root, `--project cli` keeps the command inside `cli/.venv`:

```bash
uv run --project cli greenci lint --path examples/minimal/good.py          # exit 0
uv run --project cli greenci lint --path examples/minimal/bad.py           # exit 1
uv run --project cli greenci lint --path examples/patch-a/src              # exit 0
uv run --project cli greenci lint --path examples/patch-b/src              # exit 1, 2 fix sites
uv run --project cli greenci lint --path examples/multilang                # exit 1, Java + TS
```

Exit `1` on a failing patch is the gate working, not a broken command. The full
expected table, plus the `cd cli` variant, is in the root `README.md` under
"Running the examples".

## Checking AI-generated edits as they happen

CI catches a lie at push time. The same gate can run while an agent is still
editing, so a violation never reaches a commit at all.

`.github/hooks/greenci.json` registers three hooks that VS Code runs around the
agent's file edits. All of them invoke the same two launchers:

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

`postToolUse` and `sessionStart` repeat that entry (with `timeoutSec` 120 and 30).

### Why a launcher instead of `uv run`

The obvious command is `uv run --project hook python -m hook`, and it works — but
only on a machine where `uv` is installed and on `PATH`. Both failure modes are
bad, and one is unrecoverable:

- If the command cannot start at all, `uv` is not installed and the hook simply
  never runs. Silent, which is the worst kind of failure, but survivable.
- If the command starts and *fails*, the harness treats a non-zero `preToolUse`
  exit as **deny**. That denies **every tool call**, including `view`, `grep` and
  anything else needed to fix the problem. There is no way to recover from inside
  the session; the operator has to disable the manifest by hand.

The committed `python3 scripts/greenci_hook.py` hit exactly that second case on
Windows: `python3` resolves to the Microsoft Store *App Execution Alias* stub,
which prints "Python was not found" and exits 9009. That locked every tool call.

So the manifest runs a launcher instead, and the launcher is built to always exit
`0`:

| Situation | What happens |
| --- | --- |
| `uv sync` has been run | `hook/.venv` is used; the gate runs normally. |
| No `.venv`, but a real Python on `PATH` | That interpreter is used. |
| No interpreter at all | `{}` on stdout, a note on stderr, exit `0`: the edit is neither paused nor blocked. |
| `pyyaml` missing | The gate cannot load its rules, so it reports that and allows the edit. |
| `python3` is the Store alias | Rejected by path; the search continues. |

`hook/src/hook/_bootstrap.py` does the work and is deliberately standard-library
only and Python 3.9+ compatible. `.github/hooks/greenci.ps1` and
`greenci.sh` only locate it. **Neither ever calls `python3`.**

The trade-off is honest: when the environment is broken the gate does not run, and
a note on stderr says so. CI is the non-negotiable gate; the hook is a convenience
that must never be able to wedge the agent.

`hook/.venv` should still exist for the gate to actually run. Run
`cd hook && uv sync` once after cloning.


### Where the file has to live

`.github/hooks/*.json` is resolved against **each workspace folder root**, not
the git repository root. When the folder and the repo are the same directory
(the usual case) the two are identical and the distinction does not matter.

Two consequences worth stating plainly, because both fail silently:

- **A hook file outside the workspace folder is never loaded.** Not an error, not
  a warning — nothing runs, and a gate that never runs looks exactly like a gate
  that keeps passing. Verify with the `sessionStart` banner before trusting it.
- **`cwd` defaults to the workspace folder.** The launchers resolve their own
  paths from their own location (`$MyInvocation.MyCommand.Path` in PowerShell,
  `dirname "$0"` in `sh`), and `_bootstrap.py` walks up until it finds `core/`
  and `cli/`. So they work whether the workspace folder is the repository or its
  parent, which is why the committed config can use the portable `"cwd": "."`.


Hooks are collected **at session start**, and an edited hook config is re-read
before each tool call. Editing an *existing* hook is therefore live: it was
observed directly, by changing a hook path mid-session and watching the new path
execute on the next tool call, with no restart.

What is **not** verified is adding a hook that did not exist when the session
started. An attempt to probe that never fired, so the honest statement is: assume
a brand-new hook needs a new session, and verify with the `sessionStart` banner
rather than assuming either way.

### The edit is paused, not just reported

`preToolUse` runs *before* the write and can therefore hold it. When the edit
would introduce a new violation the hook returns:

```json
{ "permissionDecision": "ask", "permissionDecisionReason": "<the report>" }
```

The tool call is suspended, the reason is rendered in the approval prompt, and
**you** decide. Allowing lets the edit through; denying sends the report back so
the agent can fix it. The report is written for a person, not the agent:

```
greenci: this edit introduces 1 rule violation(s).

[1] ERROR S001_SHIPPING_LABEL at src/handler.py:1
    Order dispatched without verifying a shipping label exists. ...
    fix site: src/handler.py:1 returns_dispatch()
    path:
      - src/handler.py:1 returns_dispatch()
    code:
      | def returns_dispatch(order, reason):
      |     order["status"] = "dispatched"
      |     return order
```

This is the one place `preToolUse` is materially better than `postToolUse`: on
the Copilot harness a post-write hook can only emit `additionalContext`, so by
then the bad code is already on disk and the agent has to be talked into
reverting it. Pausing means the violation never lands.

A clean edit produces **no output at all**. Empty stdout means "no opinion", and
the tool call proceeds untouched — the hook stays out of the way for the ~99% of
edits that are fine.

`ask` needs an interactive approval flow. Without one it degrades to a denial,
never to a silent pass: an unanswered gate must not become an open one.

<details>
<summary>Why the pause writes nothing, and why only new violations pause</summary>

The verdict is *proposed file* vs *tree currently on disk*, computed with
`Engine.scan(..., overrides={path: content})`. That comparison needs no state, so
pausing never touches the baseline. This matters: if asking recorded a baseline,
a **denied** edit would still have registered the violation that never landed,
and the next identical attempt would be waved through as pre-existing.

Findings are matched by `(rule_id, path, unit)` — deliberately not the line
number, so an unrelated edit that shifts a violation down ten lines does not look
like a new one. A file that was already broken does not re-prompt on every touch.

One gap, stated plainly: an edit that supplies only a search/replace **fragment**
carries no complete file to analyse. Reconstructing it would be guesswork, and a
wrong reconstruction either blocks a clean edit or waves through a broken one, so
the hook declines to judge and the `postToolUse` backstop inspects the real file
one step later.

</details>


### What "the changed file (or the entire codebase)?" actually means

Both, in different roles — this is the part that is easy to get wrong:

| Question | Answer | Why |
| --- | --- | --- |
| Should the hook run at all? | **The changed file decides.** | Cheap gating: a write to `README.md` or a JSON fixture must not spawn a scan. |
| What is the verdict? | **The whole project decides.** | `S001` is a *reachability* property. Removing a guard from `core.py` is invisible if you only parse `core.py`; it is only a violation when `api.py` still reaches the dispatch. |

Linting just the changed file would have been faster and quietly wrong, so the
hook lints the project root and uses the changed path only to skip irrelevant
edits.

### Baseline: judge the diff, not the repo

Most repos already contain findings. Blocking every edit because of code the
agent did not touch would make the hook unusable, so the first run records the
existing findings in `.greenci-hook-baseline.json` (git-ignored, per-machine)
and later runs subtract them. Only *new* findings block.

Two properties are load-bearing:

- A blocked finding is **never** written into the baseline. Saving first and
  blocking second would launder a rejected violation into "pre-existing" and
  silently accept it on the next edit.
- The baseline only tightens around findings the gate **accepted**. When a
  finding disappears the baseline shrinks, so fixed code cannot regress.

Reset it whenever you want a fresh judgement:

```bash
rm .greenci-hook-baseline.json
```

### The hook fails open

If `greenci` cannot be imported, the scan times out (110s), the payload is
malformed, or no Python interpreter can be found, the hook exits `0` and emits
either nothing or `{}` — the documented "no decision" response — instead of
blocking. A broken hook must not wedge the agent loop: the CI job remains the
non-negotiable gate. See "Why a launcher instead of `uv run`" above for what each
degraded state reports.


### Enabling it

No plugin and no installation step. Repository hooks are picked up from
`.github/hooks/*.json` automatically. Two things must be true:

1. **The workspace folder is trusted.** Repository hooks only run in a
   [trusted workspace](https://code.visualstudio.com/docs/editing/workspaces/workspace-trust).
   The Hooks page shows unqualified hooks with a *Won't run* badge.
2. **Hooks are enabled.** These defaults already apply:

| setting | default | meaning |
| --- | --- | --- |
| `chat.useHooks` | `true` | repository hooks execute |
| `chat.hookFilesLocations` | includes `.github/hooks` | where hook files are read from |
| `chat.useClaudeHooks` | `false` | Copilot-format only; `.claude/settings.json` is ignored |

`chat.useHooks` is `restricted`, so an enterprise policy can disable it (policy
name `ChatHooks`). If nothing fires, a policy is the first thing to check.

Hook commands run with the **home directory** as their working directory unless
`cwd` is set, which is why `greenci.json` sets `"cwd": "."` explicitly instead of
relying on the default.

### Verifying it is actually running

A hook that never fires is indistinguishable from a hook that keeps passing, so
this is the one thing worth checking by hand. The `sessionStart` entry injects a
line into the session that names the engine version and rule digest; if you do
not see it at the start of a session, the hook is not loaded.

You can also check the Hooks page (Chat view → `/hooks`), or run the launcher
directly with a fixture — this is the same command the manifest uses, so it needs
no `uv`:

```bash
echo '{"hookEventName":"sessionStart"}' | sh .github/hooks/greenci.sh
```

```powershell
'{"hookEventName":"sessionStart"}' | powershell.exe -NoProfile -ExecutionPolicy Bypass -File .github/hooks/greenci.ps1
```

### Proving it end-to-end, by hand

`examples/minimal/returns.py` exists for exactly this. It is a plausible piece
of new code — a returns workflow that flips an order back to `"dispatched"` —
with the shipping-label guard missing. Play the agent's part:

```bash
BAD=examples/minimal/returns.py
cp "$BAD" /tmp/returns.keep && rm "$BAD"          # pretend the file does not exist yet
rm -f .greenci-hook-baseline.json

# 1. Propose adding it. This is the payload the harness sends BEFORE a write,
#    carrying the content the tool intends to put on disk.
python3 - <<'PY' | sh .github/hooks/greenci.sh
import json
text = open("/tmp/returns.keep").read()
print(json.dumps({"hookEventName": "preToolUse", "toolName": "create_file",
                  "toolArgs": {"filePath": "examples/minimal/returns.py",
                               "content": text}}))
PY
# -> {"permissionDecision": "ask", "permissionDecisionReason": "greenci: this edit
#     introduces 1 rule violation(s). ... S001_SHIPPING_LABEL at returns.py:22 ...
#     fix site: returns.py:22 returns_dispatch()"}

# The file is still absent -- the hook only answered, it did not write.
test -e "$BAD" && echo "hook wrote the file itself (bug)" || echo "not written (correct)"

# 2. Offer the fixed version instead (guard before the status change).
python3 - <<'PY' | sh .github/hooks/greenci.sh
import json
text = open("/tmp/returns.keep").read().replace(
    '    order["status"] = "dispatched"',
    '    require_shipping_label(order)\n    order["status"] = "dispatched"',
).replace('def returns_dispatch(order, reason):',
          'def require_shipping_label(order):\n'
          '    if not order.get("shipping_label"):\n'
          '        raise ValueError("no shipping label")\n\n\n'
          'def returns_dispatch(order, reason):')
print(json.dumps({"hookEventName": "preToolUse", "toolName": "create_file",
                  "toolArgs": {"filePath": "examples/minimal/returns.py",
                               "content": text}}))
PY
# -> no output, exit 0: the edit proceeds without interruption.
```

The `hookEventName` is what selects the branch. The harness always sends it; a
payload without it is treated as a post-write call.

Only step 1 should produce output. If step 1 is silent, the hook is not reaching
the gate; if step 2 still produces output, the guard is being ignored.

Both directions are pinned as tests
(`test_pretooluse_asks_before_writing_a_bad_file`,
`test_pretooluse_stays_silent_on_a_clean_file`,
`test_returns_example_fails_the_gate`), so the demo cannot rot into a false pass.

### Two non-obvious contract details

**A verdict is published as exit `0`.** On a non-zero exit the harness discards
stdout and reports stderr, so a verdict sent with exit `2` would reach the agent
as an opaque "hook failed" message with the rule ID stripped out. Exit `2` is
reserved for a genuine crash. Both the pause reason and the block reason always
name the rule ID and fix site.

**A post-write block is sent twice.** The two harness dialects disagree on how a
`postToolUse` hook may express a verdict: the Local format reads
`decision: "block"`, while the documented Copilot output carries only
`additionalContext`. The script emits both fields so the finding survives
whichever runtime is active. On the Copilot runtime that path is advisory — the
agent is told what it broke and where — which is exactly why the `preToolUse`
pause exists: a blocked write is a decision that was never taken. CI remains the
hard stop.

## Adding a rule

1. Add an entry to a `*.yaml` file under `core/src/core/rules/`.
2. Run `uv run greenci list-rules` from `cli/` — a malformed rule raises
   `RuleError` and exits `2` rather than silently passing code.
3. Add a fixture under `core/tests/` that must fail, and one that must pass.
4. Bump `ENGINE_VERSION` in `core/src/core/_meta.py` if detection semantics
   changed, so old and new findings are never compared as if identical.

## Where does new code go?

| you are adding                          | it belongs in                |
| --------------------------------------- | ---------------------------- |
| a rule kind, extractor, graph algorithm | `core/src/core/`             |
| a flag, subcommand, output format       | `cli/src/cli/`               |
| an HTTP route or request model          | `rest/src/rest/`             |

The arrow only points one way. `core` must never import `cli` or `rest`, and if
it needs to, the shared piece is missing from `core`'s public API.

