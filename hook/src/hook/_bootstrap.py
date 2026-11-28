"""Dependency-free launcher for the greenci hook.

The hook proper lives in the ``hook`` package and needs ``core`` and ``cli``
importable, which in turn needs a Python that has ``pyyaml``. Getting that wrong
on a developer's machine is not a cosmetic failure: the Copilot harness treats a
non-zero ``preToolUse`` exit as **deny**, so a missing interpreter locks the
agent out of every tool.

This module exists so that the shell wrappers in ``.github/hooks/`` have one
small thing to call. It is deliberately standard-library-only and importable by
any Python 3.9+ so that it still starts when the real package cannot:

* finds a usable interpreter (the package venv first, then ``PATH``),
* puts every package ``src`` directory on ``PYTHONPATH`` so ``-m hook`` resolves
  on a fresh clone where nothing was installed,
* forwards stdin/stdout verbatim,
* and **always exits 0**, printing ``{}`` when it could not run the hook.

``{}`` is documented to mean "no decision", so the tool call falls through to the
normal permission flow instead of being denied.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

#: How long to give the real hook. Kept below the manifest's ``timeoutSec`` so
#: this process reports the timeout itself rather than being killed mid-write.
TIMEOUT_SECONDS = 110

#: The sibling packages whose ``src`` trees the hook needs on ``PYTHONPATH``.
PACKAGE_DIRS = ("core", "cli", "rest", "hook")

#: Windows ships 0-byte "App Execution Alias" stubs for ``python``/``python3``
#: that exit 9009 with "Python was not found". They resolve on ``PATH`` like a
#: real interpreter and are the most common way this hook gets a broken command,
#: so they are rejected by path.
_ALIAS_MARKERS = ("windowsapps", "python3.exe", "python.exe")


def repo_root() -> Path:
    """The directory owning the sibling packages, found without assuming layout.

    This module sits at ``hook/src/hook/_bootstrap.py``, but a wheel install or a
    copy elsewhere has no fixed depth. Walking up until a directory containing
    ``core`` and ``cli`` is found works for every layout the repo has used.
    """
    for parent in Path(__file__).resolve().parents:
        if (parent / "core").is_dir() and (parent / "cli").is_dir():
            return parent
    return Path.cwd()


def _is_execution_alias(path: str) -> bool:
    """True for the Microsoft Store ``python``/``python3`` placeholder stubs."""
    lowered = path.replace("/", "\\").lower()
    return "windowsapps" in lowered and lowered.endswith(_ALIAS_MARKERS)


def _usable(path: str) -> bool:
    """True when ``path`` looks like a real interpreter this process can spawn."""
    if not path or not os.path.isfile(path):
        return False
    return not _is_execution_alias(path)


def find_interpreter(root: Path) -> list[str] | None:
    """Return the command prefix for the best available Python, or ``None``.

    The package venv is preferred because it is the only interpreter guaranteed
    to have the runtime dependencies installed. A bare ``PATH`` lookup is the
    fallback so the hook keeps working before ``uv sync`` has ever been run.
    """
    for candidate in (
        root / "hook" / ".venv" / "Scripts" / "python.exe",
        root / "hook" / ".venv" / "bin" / "python",
    ):
        if _usable(str(candidate)):
            return [str(candidate)]

    for name in ("python3.14", "python3.13", "python3", "python"):
        found = shutil.which(name)
        if found and _usable(found):
            return [found]
    return None


def package_paths(root: Path) -> list[str]:
    """``src`` directories to expose on ``PYTHONPATH``, existing ones only."""
    return [str(root / name / "src") for name in PACKAGE_DIRS if (root / name / "src").is_dir()]


def run_hook(payload: bytes) -> tuple[bytes, str]:
    """Run the real hook, returning (stdout, diagnostic).

    ``diagnostic`` is a human-readable explanation for stderr; the harness keeps
    stdout for the JSON decision only.
    """
    root = repo_root()
    interpreter = find_interpreter(root)
    if interpreter is None:
        return b"", (
            "greenci hook: no usable Python interpreter found, so the quality gate "
            "did not run. Install Python or run `uv sync` in hook/ to enable it."
        )

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        package_paths(root) + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
    )
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    try:
        proc = subprocess.run(
            [*interpreter, "-m", "hook"],
            input=payload,
            cwd=str(root),
            capture_output=True,
            timeout=TIMEOUT_SECONDS,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return b"", f"greenci hook: timed out after {TIMEOUT_SECONDS}s; allowing the tool call."
    except OSError as exc:
        return b"", f"greenci hook: could not start {interpreter[0]}: {exc}"

    diagnostic = proc.stderr.decode("utf-8", "replace").strip()
    if proc.returncode != 0:
        detail = diagnostic or f"exit code {proc.returncode}"
        return proc.stdout, f"greenci hook: the hook failed ({detail}); allowing the tool call."
    return proc.stdout, diagnostic


def main() -> int:
    """Entry point. Never raises and never returns non-zero."""
    try:
        payload = sys.stdin.buffer.read()
    except (OSError, AttributeError, ValueError):
        payload = b""

    try:
        stdout, diagnostic = run_hook(payload)
    except Exception as exc:  # noqa: BLE001 - the launcher must never fail closed
        stdout, diagnostic = b"", f"greenci hook: launcher error ({exc}); allowing the tool call."

    if diagnostic:
        # Diagnostic text belongs on stderr: anything unexpected on stdout can
        # invalidate the JSON decision even when the exit code is 0.
        print(diagnostic, file=sys.stderr)

    if stdout.strip():
        sys.stdout.buffer.write(stdout)
        sys.stdout.buffer.flush()
    else:
        # ``{}`` is the documented "no decision" response.
        sys.stdout.buffer.write(b"{}\n")
        sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
