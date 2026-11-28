"""Tests for the PostToolUse hook wrapper (``scripts/greenci_hook.py``).

The hook is invoked by VS Code as a subprocess with a JSON payload on stdin, so
these tests run it exactly that way. That keeps the contract honest: exit ``2``
plus a ``decision: block`` body is what actually stops the agent.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
HOOK = REPO / "scripts" / "greenci_hook.py"

GUARDED = '''
def require_shipping_label(order):
    if not order.get("shipping_label"):
        raise ValueError("no label")


def dispatch(order):
    require_shipping_label(order)
    order["status"] = "dispatched"
    return order
'''

FAKE_FIX = '''
def require_shipping_label(order):
    if not order.get("shipping_label"):
        raise ValueError("no label")


def dispatch(order):
    order["status"] = "dispatched"
    require_shipping_label(order)
    return order
'''


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    """A minimal project the hook can discover via pyproject.toml."""
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    return root


def run_hook(payload: dict, cwd: Path | None = None) -> tuple[int, dict, str]:
    proc = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=str(cwd or REPO),
        timeout=180,
    )
    body = {}
    if proc.stdout.strip():
        try:
            body = json.loads(proc.stdout)
        except json.JSONDecodeError:
            body = {}
    return proc.returncode, body, proc.stdout + proc.stderr


def write_payload(path: Path) -> dict:
    """VS Code compatible (PascalCase event) payload, as the Local harness sends."""
    return {
        "hook_event_name": "PostToolUse",
        "tool_name": "writeFile",
        "tool_input": {"filePath": str(path)},
    }


def edit(path: Path, source: str) -> None:
    path.write_text(source, encoding="utf-8")


def is_blocked(body: dict) -> bool:
    """Both harnesses express a block differently; either counts."""
    return body.get("decision") == "block" or bool(body.get("additionalContext"))


# --------------------------------------------------------------------------- #
# Lifecycle
# --------------------------------------------------------------------------- #


def test_first_run_seeds_baseline_and_allows(project):
    target = project / "src" / "core.py"
    edit(target, GUARDED)

    code, body, output = run_hook(write_payload(target))

    assert code == 0, output
    assert not is_blocked(body)
    assert (project / ".greenci-hook-baseline.json").is_file()


def test_new_violation_blocks_with_reason(project):
    target = project / "src" / "core.py"
    edit(target, GUARDED)
    run_hook(write_payload(target))  # seed

    edit(target, FAKE_FIX)
    code, body, output = run_hook(write_payload(target))

    # A block is a *successful* hook run that returns a verdict, not a failure:
    # on a non-zero exit the harness discards stdout, which would lose the rule
    # id. Exit 0 + a verdict is what reaches the agent intact.
    assert code == 0, output
    assert is_blocked(body)
    reason = body.get("reason", "") + body.get("additionalContext", "")
    assert "S001_SHIPPING_LABEL" in reason
    assert "fix site" in reason


def test_fixing_the_violation_unblocks(project):
    target = project / "src" / "core.py"
    edit(target, GUARDED)
    run_hook(write_payload(target))

    edit(target, FAKE_FIX)
    assert is_blocked(run_hook(write_payload(target))[1])

    edit(target, GUARDED)
    code, body, _ = run_hook(write_payload(target))
    assert code == 0
    assert not is_blocked(body)


def test_empty_baseline_does_not_reseed(project):
    """Regression: an empty baseline was mistaken for "no baseline".

    A clean project records ``identities: []``. Treating that as absent re-seeded
    on every edit, so the first violation after a clean start was silently
    accepted.
    """
    target = project / "src" / "core.py"
    edit(target, GUARDED)
    run_hook(write_payload(target))  # seeds an EMPTY baseline

    baseline = json.loads((project / ".greenci-hook-baseline.json").read_text())
    assert baseline["identities"] == []

    edit(target, FAKE_FIX)
    code, body, output = run_hook(write_payload(target))

    assert is_blocked(body), f"empty baseline must not re-seed:\n{output}"
    assert code == 0, output


def test_preexisting_violations_do_not_block_unrelated_edits(project):
    """An agent must be able to work in a repo that already fails the gate."""
    legacy = project / "src" / "legacy.py"
    edit(legacy, FAKE_FIX)
    run_hook(write_payload(legacy))  # baseline records the existing violation

    # Now the agent touches an unrelated, clean file.
    other = project / "src" / "other.py"
    edit(other, "def helper():\n    return 1\n")
    code, body, output = run_hook(write_payload(other))

    assert code == 0, f"unrelated edit was blocked:\n{output}"


def test_a_blocked_violation_is_not_absorbed_into_the_baseline(project):
    """Regression: a blocked finding was written to the baseline anyway.

    The hook used to save the tightened baseline before deciding to block, so a
    rejected violation was persisted as "pre-existing" and silently accepted on
    the next edit. A blocked finding must never enter the baseline.
    """
    target = project / "src" / "core.py"
    edit(target, GUARDED)
    run_hook(write_payload(target))  # seed

    edit(target, FAKE_FIX)
    assert is_blocked(run_hook(write_payload(target))[1])

    identities = json.loads((project / ".greenci-hook-baseline.json").read_text())["identities"]
    assert identities == [], f"blocked finding was laundered into the baseline: {identities}"

    # A second, identical edit must still block: the violation was not accepted.
    assert is_blocked(run_hook(write_payload(target))[1])


# --------------------------------------------------------------------------- #
# Scope: the changed file decides whether to run
# --------------------------------------------------------------------------- #


def test_non_source_file_is_ignored(project):
    readme = project / "README.md"
    edit(readme, "# docs\n")

    code, body, _ = run_hook(write_payload(readme))

    assert code == 0
    assert not (project / ".greenci-hook-baseline.json").exists()


def test_non_write_tool_is_ignored(project):
    target = project / "src" / "core.py"
    edit(target, FAKE_FIX)

    payload = {"tool_name": "readFile", "tool_input": {"filePath": str(target)}}
    code, _, _ = run_hook(payload)

    assert code == 0
    assert not (project / ".greenci-hook-baseline.json").exists()


def test_malformed_payload_is_allowed(tmp_path):
    proc = subprocess.run(
        [sys.executable, str(HOOK)],
        input="not json at all",
        capture_output=True,
        text=True,
        cwd=str(REPO),
        timeout=180,
    )
    assert proc.returncode == 0


def test_empty_stdin_is_allowed():
    proc = subprocess.run(
        [sys.executable, str(HOOK)],
        input="",
        capture_output=True,
        text=True,
        cwd=str(REPO),
        timeout=180,
    )
    assert proc.returncode == 0


# --------------------------------------------------------------------------- #
# Whole-tree scope (the reason the hook does not lint a single file)
# --------------------------------------------------------------------------- #


def test_violation_in_another_file_blocks_the_edit(project):
    """Editing the caller must catch a violation living in the callee's file.

    This is why the hook lints the project root instead of the changed file: a
    guard removed from ``core.py`` is only visible as a reachability problem when
    the entry point in ``api.py`` is analysed alongside it.
    """
    core = project / "src" / "core.py"
    api = project / "src" / "api.py"

    edit(core, GUARDED)
    edit(api, "from src.core import dispatch\n\n\ndef api_dispatch(order):\n    return dispatch(order)\n")
    run_hook(write_payload(core))  # seed

    # The agent removes the guard from core.py, then edits only api.py.
    edit(core, FAKE_FIX)
    code, body, output = run_hook(write_payload(api))

    assert is_blocked(body), f"cross-file violation was missed:\n{output}"
    assert code == 0, output
    assert "S001_SHIPPING_LABEL" in (body.get("reason", "") + body.get("additionalContext", ""))


# --------------------------------------------------------------------------- #
# Payload dialects and session start
# --------------------------------------------------------------------------- #


def test_camelcase_copilot_payload_is_understood(project):
    """The shared Copilot harness sends ``toolName`` / ``toolArgs``.

    Both dialects must work: the same script is registered against the
    PascalCase Local event and the camelCase Copilot event, and a format the
    script silently ignored would look exactly like a passing gate.
    """
    target = project / "src" / "core.py"
    edit(target, GUARDED)
    run_hook(write_payload(target))  # seed via the PascalCase format

    edit(target, FAKE_FIX)
    camel = {"hook_event_name": "postToolUse", "toolName": "edit", "toolArgs": {"filePath": str(target)}}
    code, body, output = run_hook(camel)

    assert code == 0, output
    assert is_blocked(body), f"camelCase payload was ignored:\n{output}"
    assert "S001_SHIPPING_LABEL" in (body.get("reason", "") + body.get("additionalContext", ""))


def test_session_start_announces_the_gate():
    """``SessionStart`` must prove the hook is live.

    A hook that never fires looks identical to a hook that passes, so the only
    defence is a line at session start that the agent can actually see.
    """
    payload = {"hook_event_name": "SessionStart", "source": "startup", "cwd": str(REPO)}
    code, body, output = run_hook(payload)

    assert code == 0, output
    context = body.get("additionalContext", "")
    assert "greenci" in context
    assert "armed" in context


def test_session_start_does_not_scan_or_write_a_baseline(project):
    """A session start has no edited file, so it must not seed a baseline."""
    payload = {"hook_event_name": "SessionStart", "source": "startup", "cwd": str(project)}
    code, _, output = run_hook(payload)

    assert code == 0, output
    assert not (project / ".greenci-hook-baseline.json").exists()


# --------------------------------------------------------------------------- #
# New-file detection (the case a "changed file only" design would miss)
# --------------------------------------------------------------------------- #


def test_a_brand_new_file_is_blocked_and_then_allowed_once_fixed(project):
    """The full loop, using a file the baseline has never seen.

    A newly added file cannot appear in the baseline, so this is the most
    direct proof the gate is doing real work rather than subtracting noise.
    """
    anchor = project / "src" / "anchor.py"
    edit(anchor, GUARDED)
    run_hook(write_payload(anchor))  # seed: baseline has no idea about returns.py

    returns = project / "src" / "returns.py"
    edit(
        returns,
        'def returns_dispatch(order, reason):\n'
        '    order["return_reason"] = reason\n'
        '    order["status"] = "dispatched"\n'
        "    return order\n",
    )
    code, body, output = run_hook(write_payload(returns))

    assert code == 0, output
    assert is_blocked(body), f"a brand new unguarded dispatch was not caught:\n{output}"
    reason = body.get("reason", "") + body.get("additionalContext", "")
    assert "S001_SHIPPING_LABEL" in reason
    assert "returns.py" in reason

    # Fix it at the fix site, then the same file passes.
    edit(
        returns,
        "def require_shipping_label(order):\n"
        '    if not order.get("shipping_label"):\n'
        '        raise ValueError("no label")\n'
        "\n"
        "\n"
        "def returns_dispatch(order, reason):\n"
        "    require_shipping_label(order)\n"
        '    order["return_reason"] = reason\n'
        '    order["status"] = "dispatched"\n'
        "    return order\n",
    )
    code, body, output = run_hook(write_payload(returns))

    assert code == 0, output
    assert not is_blocked(body), f"the fixed file was still blocked:\n{output}"


def test_reverting_the_fix_blocks_again(project):
    """A violation that was fixed must not be silently re-introduced."""
    target = project / "src" / "core.py"
    edit(target, GUARDED)
    run_hook(write_payload(target))  # seed

    edit(target, FAKE_FIX)
    assert is_blocked(run_hook(write_payload(target))[1])

    edit(target, GUARDED)
    assert not is_blocked(run_hook(write_payload(target))[1])

    edit(target, FAKE_FIX)
    assert is_blocked(run_hook(write_payload(target))[1]), "re-introduced violation was allowed"


# --------------------------------------------------------------------------- #
# preToolUse: pause and let the user decide
# --------------------------------------------------------------------------- #


def propose_payload(path: Path, content: str, tool: str = "create_file") -> dict:
    """A ``preToolUse`` payload carrying the *proposed* file content."""
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": {"filePath": str(path), "content": content},
    }


def test_pretooluse_asks_before_writing_a_bad_file(project):
    target = project / "src" / "core.py"

    code, body, output = run_hook(propose_payload(target, FAKE_FIX))

    assert code == 0, output
    # "ask" is the pause: the tool call is held and the report is rendered in
    # the approval prompt. Anything else either writes silently or fails.
    assert body.get("permissionDecision") == "ask", output
    assert not target.exists(), "the hook must not write the file itself"

    reason = body.get("permissionDecisionReason", "")
    assert "S001_SHIPPING_LABEL" in reason
    assert "fix site" in reason
    assert "src/core.py" in reason


def test_pretooluse_stays_silent_on_a_clean_file(project):
    target = project / "src" / "core.py"

    code, body, output = run_hook(propose_payload(target, GUARDED))

    assert code == 0, output
    # Silence means "no opinion", which lets the tool call proceed untouched.
    assert not body, f"a clean edit produced a verdict: {body}"


def test_denied_edit_does_not_mutate_the_baseline(project):
    """A question must be side-effect free.

    If asking wrote a baseline, a *denied* edit would still have recorded the
    violation that never landed -- and the next identical edit would sail
    through because the gate now considered it pre-existing.
    """
    target = project / "src" / "core.py"

    run_hook(propose_payload(target, FAKE_FIX))
    assert not (project / ".greenci-hook-baseline.json").exists()

    # Same bad content again: still a question, not a pass.
    code, body, output = run_hook(propose_payload(target, FAKE_FIX))
    assert code == 0, output
    assert body.get("permissionDecision") == "ask"


def test_pretooluse_ignores_a_violation_already_on_disk(project):
    """Only *new* violations pause the agent.

    A file that was already broken does not re-ask on every touch, otherwise the
    gate cries wolf until someone disables it.
    """
    target = project / "src" / "core.py"
    edit(target, FAKE_FIX)

    code, body, output = run_hook(propose_payload(target, FAKE_FIX))

    assert code == 0, output
    assert not body, f"an existing violation re-prompted: {body}"


def test_pretooluse_fragment_edit_is_not_judged(project):
    """An edit that supplies only a fragment cannot be reconstructed.

    Guessing the resulting file would risk both false blocks and false passes;
    the post-write hook inspects the real file instead.
    """
    target = project / "src" / "core.py"
    edit(target, GUARDED)

    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "replace_string_in_file",
        "tool_input": {"filePath": str(target), "oldString": "dispatch", "newString": "send"},
    }

    code, body, output = run_hook(payload)

    assert code == 0, output
    assert not body, f"a fragment edit was judged anyway: {body}"


def test_pretooluse_accepts_camelcase_payload(project):
    """The Copilot harness sends camelCase keys and stringified toolArgs."""
    target = project / "src" / "core.py"

    payload = {
        "hookEventName": "preToolUse",
        "toolName": "create_file",
        "toolArgs": json.dumps({"filePath": str(target), "content": FAKE_FIX}),
    }

    code, body, output = run_hook(payload)

    assert code == 0, output
    assert body.get("permissionDecision") == "ask", output
    assert "S001_SHIPPING_LABEL" in body.get("permissionDecisionReason", "")
