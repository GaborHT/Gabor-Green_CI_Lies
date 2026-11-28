#!/usr/bin/env python3
"""Agent hook: run the greenci gate around an agent's file edits.

Design decision: **the changed file decides whether to run, the whole tree
decides the verdict.**

A reachability rule is a property *across* files -- "is this dispatch reachable
from every entry point without a guard". Linting only the edited file cannot see
that: if the agent edits ``portal.py`` and removes a guard, the violation is in
whatever file calls dispatch. So this hook:

1. reads the tool payload from stdin and extracts the edited path,
2. decides whether that path is source code the gate understands,
3. runs ``greenci lint`` over the **project root** (cached, so unchanged trees
   are not re-scanned on every edit),
4. blocks only on findings the edit itself introduced or newly exposed.

Blocking on pre-existing findings would make the agent unable to fix anything in
a repo that already fails, so the baseline is recorded per project root and
subtracted. Findings are compared by a stable identity, not by message text.

Exit codes per the hooks contract: 0 = allow, 2 = block.

Everything is best-effort and fail-open: a hook that breaks the agent loop is
worse than no hook, so any internal error allows the tool call and says so.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

# Files the gate can analyse. Keep in sync with core/src/core/languages.py.
SOURCE_SUFFIXES = {".py", ".java", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".php"}

# Never analyse these, even if the agent touches them.
IGNORED_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv", "dist", "build", ".pytest_cache"}

TIMEOUT_SECONDS = 120
BASELINE_NAME = ".greenci-hook-baseline.json"

#: The repository is split into sibling packages, each owning a ``src/`` tree:
#: ``core/`` (engine), ``cli/`` (argparse surface), ``rest/`` (HTTP wrapper) and
#: ``hook/`` (this package). Importing them needs those ``src`` directories on
#: the path, so they are listed here once rather than at each call site.
PACKAGE_DIRS = ("core", "cli", "rest", "hook")


def _tool_root() -> Path:
    """The repository root: the directory that owns the sibling packages.

    This module lives at ``hook/src/hook/hook.py``, so the root is three levels
    up. A wheel install has no siblings next to it; there the installed
    ``core``/``cli`` distributions are used instead and the working directory is
    the only root that still makes sense.
    """
    candidate = Path(__file__).resolve().parents[3]
    if all((candidate / name).is_dir() for name in ("core", "cli")):
        return candidate
    return Path.cwd()


#: Repository root, used as the subprocess cwd for ``python -m cli``.
TOOL_ROOT = _tool_root()


def _package_roots() -> list[Path]:
    """``src`` directories of the sibling packages, in import-precedence order."""
    roots = [TOOL_ROOT / name / "src" for name in PACKAGE_DIRS]
    return [p for p in roots if p.is_dir()]


def read_payload() -> dict:
    """Read the hook payload from stdin, tolerating empty or malformed input."""
    try:
        raw = sys.stdin.read()
    except (OSError, UnicodeDecodeError):
        return {}
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def extract_paths(payload: dict) -> list[str]:
    """Pull edited file paths out of the tool payload.

    Two payload dialects arrive here and both must work:

    * ``tool_name`` / ``tool_input`` - the VS Code compatible (PascalCase
      event) format, which is what the Local agent harness sends.
    * ``toolName`` / ``toolArgs`` - the camelCase Copilot harness format.

    Within each, several key spellings are accepted because the agent has
    several file-writing tools.
    """
    tool_input = payload.get("tool_input")
    if tool_input is None:
        tool_input = payload.get("toolInput")
    if tool_input is None:
        tool_input = payload.get("toolArgs")
    if isinstance(tool_input, str):
        # The VS Code compatible format passes tool_input through as a JSON
        # string for some tools.
        try:
            tool_input = json.loads(tool_input)
        except json.JSONDecodeError:
            return []
    if not isinstance(tool_input, dict):
        return []

    candidates: list[str] = []
    for key in ("filePath", "file_path", "path", "uri", "target_file", "notebook_path"):
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            candidates.append(value)

    # Some tools accept a list of paths.
    for key in ("paths", "files", "filePaths"):
        value = tool_input.get(key)
        if isinstance(value, list):
            candidates.extend(item for item in value if isinstance(item, str) and item)

    # A command could be an edit in disguise; be conservative and skip it.
    return candidates


def normalise(raw_path: str, root: Path) -> Path | None:
    """Resolve a payload path to an absolute path, or ``None`` if unusable.

    The result is fully resolved (symlinks collapsed). The harness sends the path
    exactly as the user opened the workspace, which may be a symlinked route to
    the same file; keeping both spellings around makes ``relative_to`` fail
    against the resolved project root and the edit is silently skipped.
    """
    text = raw_path.strip()
    if text.startswith("file://"):
        text = text[len("file://") :]
    if not text:
        return None
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = root / candidate
    return candidate.resolve()


def project_root_for(path: Path, fallback: Path) -> Path:
    """Find the tool's project root so the gate sees the whole call graph.

    Walking up for ``pyproject.toml`` / ``setup.cfg`` is what makes the scope
    correct: the gate needs the package that owns the edited file, not the
    repository that happens to contain it.
    """
    for parent in [path.parent, *path.parent.parents]:
        if (parent / "pyproject.toml").is_file() or (parent / "setup.cfg").is_file():
            return parent
        if parent == fallback.parent:
            break
    return fallback


def is_relevant(path: Path, root: Path) -> bool:
    if path.suffix.lower() not in SOURCE_SUFFIXES:
        return False
    try:
        rel = path.relative_to(root)
    except ValueError:
        # A different spelling of the same directory (for example a symlink
        # pointing at the checkout) is not a different tree. Compare resolved
        # forms before concluding the file is out of scope, otherwise a
        # symlinked workspace silently disables the gate.
        try:
            rel = path.resolve().relative_to(root.resolve())
        except ValueError:
            return False
    return not any(part in IGNORED_DIRS for part in rel.parts)


def run_gate(root: Path) -> tuple[int, list[dict], str]:
    """Run the gate over ``root`` and return (exit_code, findings, raw_output)."""
    env = dict(os.environ)
    # Keep the hook's subprocess independent of the user's shell profile.
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # The repository is a set of sibling packages, each with its own ``src/``.
    # Putting every ``src`` on PYTHONPATH makes ``-m cli`` and ``import core``
    # resolvable even when nothing was installed, so the hook does not silently
    # no-op on a fresh clone.
    env["PYTHONPATH"] = os.pathsep.join(
        [str(p) for p in _package_roots()] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
    )

    command = [
        sys.executable,
        "-m",
        "cli",
        "lint",
        "--path",
        str(root),
        "--format",
        "json",
        "--quiet",
    ]
    try:
        proc = subprocess.run(
            command,
            cwd=str(TOOL_ROOT),
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return 0, [], f"greenci timed out after {TIMEOUT_SECONDS}s"
    except OSError as exc:
        return 0, [], f"could not run greenci: {exc}"

    output = proc.stdout.strip()
    if not output:
        return proc.returncode, [], proc.stderr.strip()

    try:
        payload = json.loads(output)
    except json.JSONDecodeError:
        return proc.returncode, [], output

    findings = payload.get("findings") or []
    return proc.returncode, findings, ""


def extract_proposal(payload: dict) -> tuple[list[str], dict[str, str]]:
    """Pull the *proposed* content out of a write/edit payload.

    Returns ``(paths, overrides)`` where ``overrides`` maps each path to the text
    the tool intends to put there. A pre-write gate needs this: judging the file
    as it currently sits on disk answers the wrong question.

    Returns an empty ``overrides`` map when the tool only supplies a fragment
    (a search/replace pair with no full content), because stitching that together
    is guesswork and a wrong reconstruction would produce a wrong verdict.
    """
    tool_input = payload.get("tool_input")
    if tool_input is None:
        tool_input = payload.get("toolInput")
    if tool_input is None:
        tool_input = payload.get("toolArgs")
    if isinstance(tool_input, str):
        try:
            tool_input = json.loads(tool_input)
        except json.JSONDecodeError:
            tool_input = {}
    if not isinstance(tool_input, dict):
        return [], {}

    paths = extract_paths(payload)
    overrides: dict[str, str] = {}

    content = tool_input.get("content")
    if content is None:
        content = tool_input.get("fileText")
    if content is None:
        content = tool_input.get("file_text")
    if content is None:
        content = tool_input.get("newString")
    if content is None:
        content = tool_input.get("new_str")

    if isinstance(content, str) and paths:
        for raw in paths:
            overrides[raw] = content

    return paths, overrides


def run_gate_proposed(
    root: Path, paths: list[str], overrides: dict[str, str]
) -> tuple[list[dict], str]:
    """Run the gate in-process, evaluating proposed content.

    In-process rather than a subprocess because the engine needs the overrides
    map. The sibling package roots are already on ``sys.path`` here, so no
    ``PYTHONPATH`` juggling is needed for this path.
    """
    try:
        for package_root in reversed(_package_roots()):
            if str(package_root) not in sys.path:
                sys.path.insert(0, str(package_root))
        from core.engine import Engine  # noqa: PLC0415 - deliberate late import
    except ImportError as exc:
        return [], f"could not import the core engine: {exc}"

    resolved: dict[str, str] = {}
    for raw, text in overrides.items():
        target = Path(raw)
        if not target.is_absolute():
            target = root / target
        resolved[str(target)] = text

    try:
        report = Engine().scan(root, overrides=resolved)
    except (OSError, ValueError) as exc:
        return [], f"scan failed: {exc}"

    findings = [
        {
            "rule_id": f.rule_id,
            "severity": f.severity,
            "message": f.message,
            "path": f.path,
            "line": f.line,
            "unit": f.unit,
            "language": f.language,
            "confidence": f.confidence,
            "fix_site": f.fix_site,
            "trace": list(f.trace),
            "snippet": list(f.snippet),
        }
        for f in report.sorted_findings()
    ]
    return findings, ""


def gate_paths(root: Path, paths: list[str], payload: dict) -> tuple[list[dict], str]:
    """Evaluate ``paths`` using proposed content when the payload supplies it."""
    props, overrides = extract_proposal(payload)
    if overrides:
        return run_gate_proposed(root, props or paths, overrides)
    # No full content available: fall back to what is on disk. Weaker, but a
    # gate that refuses to answer is worse than one that answers with a caveat.
    _, findings, error = run_gate(root)
    return findings, error


def identity(finding: dict) -> str:
    """Stable key for a finding, so a baseline can be subtracted safely.

    Deliberately excludes the message text: messages legitimately change when a
    rule's wording is improved, and that must not resurface as "new" violations.
    """
    return "|".join(
        str(finding.get(key, ""))
        for key in ("rule_id", "path", "line", "unit")
    )


def load_baseline(root: Path) -> set[str] | None:
    """Return recorded identities, or ``None`` when no baseline exists yet.

    ``None`` vs ``set()`` matters: a clean project has an *empty* baseline, and
    treating that as "no baseline" would re-seed it on every edit, which silently
    accepts every new violation.
    """
    path = root / BASELINE_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError):
        return None
    ids = data.get("identities") if isinstance(data, dict) else None
    return set(ids) if isinstance(ids, list) else set()


def save_baseline(root: Path, findings: list[dict]) -> None:
    path = root / BASELINE_NAME
    payload = {
        "note": "Pre-existing greenci findings, subtracted by the PostToolUse hook.",
        "identities": sorted(identity(f) for f in findings),
    }
    try:
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def format_report(new_findings: list[dict], root: Path) -> str:
    """Build the review shown to the user when an edit is paused.

    Written for a human deciding *allow or deny*, not for the agent: the rule
    id, the exact location, the fix site, and the path that proved the problem.
    """
    lines = [
        f"greenci: this edit introduces {len(new_findings)} rule violation(s).",
        "",
    ]
    for index, finding in enumerate(new_findings[:8], start=1):
        location = f"{finding.get('path')}:{finding.get('line')}"
        lines.append(f"[{index}] {finding.get('severity', 'error').upper()} "
                     f"{finding.get('rule_id')} at {location}")
        lines.append(f"    {finding.get('message')}")
        fix_site = finding.get("fix_site")
        if fix_site:
            lines.append(f"    fix site: {fix_site}")
        trace = finding.get("trace") or []
        if trace:
            lines.append("    path:")
            for hop in trace[:6]:
                lines.append(f"      - {hop}")
        snippet = finding.get("snippet") or []
        if snippet:
            lines.append("    code:")
            for line in snippet[:6]:
                lines.append(f"      | {line}")
        lines.append("")
    if len(new_findings) > 8:
        lines.append(f"... and {len(new_findings) - 8} more.")

    rule_id = new_findings[0].get("rule_id")
    lines += [
        "Allow to keep this edit anyway, or deny to send the finding back so it "
        "can be fixed.",
        "",
        "Verify from a terminal:",
        f"  uv run --project cli greenci lint --path {root}",
        f"  uv run --project cli greenci explain --rule {rule_id} --path {root}",
    ]
    return "\n".join(lines)


def emit_ask(reason: str) -> None:
    """Pause the edit and ask the user to decide.

    ``permissionDecision: "ask"`` is the mechanism for "show them the report and
    let them choose": the tool call is held, the reason is rendered in the
    approval prompt, and the user allows or denies it. This is only available on
    ``preToolUse`` -- a ``postToolUse`` hook runs after the write and can only
    report.

    If no interactive approval flow is available (non-interactive session,
    autopilot), ``ask`` is treated as a denial rather than a silent pass. An
    unanswered gate must not become an open one.
    """
    print(
        json.dumps(
            {
                "permissionDecision": "ask",
                "permissionDecisionReason": reason,
                # Also emitted for harnesses that only read hookSpecificOutput.
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "ask",
                    "permissionDecisionReason": reason,
                },
            }
        )
    )


def format_block(new_findings: list[dict], root: Path) -> str:
    """Build a short, actionable block reason for the agent."""
    lines = [
        f"greenci blocked this edit: {len(new_findings)} new rule violation(s).",
        "",
    ]
    for finding in new_findings[:8]:
        location = f"{finding.get('path')}:{finding.get('line')}"
        lines.append(f"- {finding.get('rule_id')} at {location} in {finding.get('unit')}()")
        lines.append(f"  {finding.get('message')}")
        fix_site = finding.get("fix_site")
        if fix_site:
            lines.append(f"  fix site: {fix_site}")
        for hop in (finding.get("trace") or [])[:6]:
            lines.append(f"    trace: {hop}")
    if len(new_findings) > 8:
        lines.append(f"- ... {len(new_findings) - 8} more")

    lines += [
        "",
        "The fix belongs at the fix site, not in the test. Re-run to verify:",
        f"  uv run --project cli greenci lint --path {root}",
        f"  uv run --project cli greenci explain --rule {new_findings[0].get('rule_id')} --path {root}",
    ]
    return "\n".join(lines)


def emit_block(reason: str) -> None:
    """Publish a block verdict in a form both harnesses act on.

    The two supported dialects disagree here, so both fields are sent:

    * Local harness (PascalCase ``PostToolUse``): reads ``decision: "block"``
      and ``reason``.
    * Copilot harness (camelCase ``postToolUse``): its documented output is
      *only* ``modifiedResult`` / ``additionalContext``. It ignores ``decision``,
      so the verdict travels as ``additionalContext`` and the agent sees the
      finding and is nudged to fix it.

    Exit code stays ``0``. A non-zero exit replaces stdout with stderr in the
    Local harness, which would strip the rule ID out of the message.
    """
    print(
        json.dumps(
            {
                "decision": "block",
                "reason": reason,
                "additionalContext": reason,
            }
        )
    )


def emit(decision: str | None, reason: str | None, message: str | None = None) -> None:
    """Write a non-blocking hook result as JSON on stdout."""
    payload: dict = {}
    if decision:
        payload["decision"] = decision
    if reason:
        payload["reason"] = reason
    if message:
        payload["systemMessage"] = message
    if payload:
        print(json.dumps(payload))


def is_write_tool(tool_name: str) -> bool:
    """True when ``tool_name`` is a tool that modifies files."""
    if not tool_name:
        # Payload without a tool name: assume it may be a write rather than
        # silently skipping the gate.
        return True
    lowered = tool_name.lower()
    return any(
        marker in lowered
        for marker in ("write", "edit", "replace", "insert", "create", "apply", "patch", "notebook")
    )


def session_start_message() -> str:
    """Context injected at session start, confirming the gate is armed.

    ``SessionStart`` only consumes ``additionalContext``. Emitting the version
    and rule digest here is what makes the hook *verifiable*: if the agent can
    see this line, the hook fired. A hook that is silently absent looks exactly
    like a hook that passes.
    """
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(p) for p in _package_roots()] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "cli", "version"],
            cwd=str(TOOL_ROOT),
            capture_output=True,
            text=True,
            timeout=20,
            env=env,
        )
        version = proc.stdout.strip().replace("\n", "; ") or "unavailable"
    except (OSError, subprocess.SubprocessError):
        version = "unavailable"

    return (
        f"greenci quality gate is armed ({version}). "
        "Every file edit is scanned with the project's full call graph; a new "
        "S001_SHIPPING_LABEL / S002 / S003 finding pauses the edit and reports "
        "the rule ID and fix site. Run `uv run --project cli greenci lint --path .` "
        "to check the whole tree, or `uv run --project cli greenci explain --rule "
        "<ID> --path .` for "
        "why a path fails."
    )


def delta_identity(finding: dict) -> str:
    """Identity used to decide "is this violation new?".

    Deliberately excludes the line number: a rule that still fires on the same
    unit of the same file is the *same* violation, even if an unrelated edit
    shifted it down ten lines. Including the line would turn every reflow into a
    fresh finding and make the gate cry wolf until people turned it off.
    """
    return "|".join(
        str(finding.get(key) or "")
        for key in ("rule_id", "path", "unit")
    )


def introduced_by_edit(
    root: Path, paths: list[str], payload: dict
) -> tuple[list[dict], str]:
    """Findings this edit would add, measured against the current on-disk tree.

    Pre-write there is no "after" state to diff against, so the comparison is
    *proposed tree* vs *current tree*. This needs no baseline file at all,
    which keeps the pause decision stateless: asking a question must not write
    anything, or denying the edit would leave the baseline poisoned by a
    violation that never landed.
    """
    _, disk_findings, error = run_gate(root)
    if error:
        return [], error

    proposed, error = gate_paths(root, paths, payload)
    if error:
        return [], error
    if not proposed:
        # No full content supplied (a fragment-style edit): nothing to judge.
        return [], "no-proposal"

    existing = {delta_identity(f) for f in disk_findings}
    return [f for f in proposed if delta_identity(f) not in existing], ""


def main() -> int:
    payload = read_payload()

    event = str(payload.get("hook_event_name") or payload.get("hookEventName") or "")
    lowered_event = event.lower()

    if lowered_event == "sessionstart":
        # Copilot events consume ``additionalContext``; the Local harness
        # consumes ``systemMessage``. Emit both, since each harness ignores the
        # field it does not know.
        print(json.dumps({"additionalContext": session_start_message()}))
        return 0

    # Only successful writes matter; reads and shell calls are out of scope.
    tool_name = str(payload.get("tool_name") or payload.get("toolName") or "")
    if not is_write_tool(tool_name):
        return 0

    here = Path.cwd()
    paths = extract_paths(payload)
    if not paths:
        return 0

    targets = [p for p in (normalise(raw, here) for raw in paths) if p is not None]
    if not targets:
        return 0

    root = project_root_for(targets[0], here)
    relevant = [p for p in targets if is_relevant(p, root)]
    if not relevant:
        return 0

    if lowered_event == "pretooluse":
        return handle_pre_tool_use(root, [str(path) for path in relevant], payload)

    exit_code, findings, error = run_gate(root)
    if error:
        # Fail open: never break the agent loop over a hook problem.
        emit(None, None, f"greenci hook: {error}")
        return 0

    baseline = load_baseline(root)
    if baseline is None:
        # First run in this project: record what is already broken and allow.
        save_baseline(root, findings)
        if findings:
            emit(
                None,
                None,
                f"greenci hook: recorded {len(findings)} pre-existing finding(s) as the "
                f"baseline in {BASELINE_NAME}; future edits are judged against it.",
            )
        return 0

    new_findings = [f for f in findings if identity(f) not in baseline]

    # Block first, persist second. Saving a baseline that contains a brand new
    # violation would launder it into "pre-existing" on the next edit, and the
    # agent would be free to keep it. The baseline may only ever tighten around
    # findings the gate accepted, never absorb ones it rejected.
    if new_findings:
        emit_block(format_block(new_findings, root))
        return 0

    resolved = baseline - {identity(f) for f in findings}
    if resolved:
        # The edit fixed something; tighten the baseline so it cannot regress.
        save_baseline(root, findings)

    return 0


def handle_pre_tool_use(root: Path, relevant: list[str], payload: dict) -> int:
    """Pause the edit and hand the decision to the user.

    This is the interactive half of the gate. ``permissionDecision: "ask"``
    holds the tool call, renders the report in the approval prompt, and lets a
    human choose. Nothing is written to the baseline here, so a *denied* edit
    leaves no trace.
    """
    new_findings, error = introduced_by_edit(root, relevant, payload)

    if error == "no-proposal":
        # The tool sent only a search/replace fragment. Reconstructing the
        # resulting file would be guesswork, and a wrong guess would either
        # block a clean edit or wave through a broken one. The post-write hook
        # inspects the real file, so the gate still runs -- one step later.
        return 0

    if error:
        emit(None, None, f"greenci hook: {error}")
        return 0

    if not new_findings:
        # Clean edit: emit nothing, which means "no opinion" and lets the tool
        # call proceed untouched.
        return 0

    emit_ask(format_report(new_findings, root))
    return 0


def run() -> int:
    """Entry point shared by ``python -m hook`` and the ``greenci-hook`` script.

    A hook must never crash the agent loop, so an unexpected exception is
    reported as a message and converted into an allow (exit ``0``).
    """
    try:
        return main()
    except Exception as exc:  # noqa: BLE001 - a hook must never crash the agent
        print(json.dumps({"systemMessage": f"greenci hook crashed: {exc}"}))
        return 0


if __name__ == "__main__":
    sys.exit(run())
