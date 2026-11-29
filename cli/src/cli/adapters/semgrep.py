"""Semgrep adapter.

Runs ``semgrep --json`` and turns the payload into :class:`ExternalFinding`
values. Nothing here decides whether the gate fails; it only reports what Semgrep
said.

Exit codes, as observed
-----------------------
These were measured against Semgrep **1.187.0**, not assumed:

===========  ==========================================================
exit         meaning
===========  ==========================================================
``0``        ran to completion. **Findings or not** -- without ``--error``
             Semgrep does not fail on findings, so this is *not* "clean".
``1``        ran to completion and found something, with ``--error``.
``2``        a fatal error (for example a nonexistent target path).
``7``        configuration error (for example a missing ``--config``).
===========  ==========================================================

Anything outside that set is treated as :class:`ExternalToolError`; in
particular an unknown code is never read as "clean".

Because ``0`` covers both "found nothing" and "found something", findings are
always read from ``results[]``. The exit code is only used to detect failure.

The tool can also report results *and* errors in the same payload (``errors[]``
non-empty). That is treated as a hard error: partial output means a blind spot,
and a gate that ignores a blind spot is the thing this project exists to catch.

We deliberately do **not** pass ``--error``: the adapter decides, by mapping
severity through ``fail_on``, and letting the tool also decide would create two
verdicts that could disagree.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from ..external import (
    ExternalFinding,
    ExternalRun,
    ExternalToolError,
    normalise_path,
    normalise_severity,
    payload_digest,
)

TOOL = "semgrep"

#: Exit codes observed from Semgrep 1.187.0. ``0`` is success regardless of
#: findings; the others are real failures.
ACCEPTED_EXIT_CODES = frozenset({0})

#: Default cap so a hung scanner cannot hang CI forever.
DEFAULT_TIMEOUT_SECONDS = 300.0

#: Extra severity detail mirrored from Semgrep's metadata when present.
DETAIL_KEYS = ("category", "confidence", "likelihood", "impact", "subcategory")


@dataclass(frozen=True)
class SemgrepPaths:
    """The two paths a run needs.

    The tool path is separate from the scan root so a test can point at a fake
    binary. ``command`` records what was executed; the tool is named, never
    located, so the output carries no absolute interpreter path.
    """

    binary: str = TOOL
    #: Directory the scanner runs in. Result paths come back relative to it.
    cwd: Path | None = None
    #: The target to scan, as written on the command line (``src/``, ``.`` ...).
    target: str = "."


def paths(
    binary: str = TOOL,
    cwd: Path | None = None,
    target: str = ".",
) -> SemgrepPaths:
    """Build a :class:`SemgrepPaths`, so callers need not import the type."""
    return SemgrepPaths(binary=binary, cwd=cwd, target=target)


def resolve_binary(binary: str = TOOL) -> str:
    """Find the executable, or explain how to get it.

    A missing scanner is a failure, never a silent skip: an absent scanner is a
    blind spot, and a blind spot is not a pass.
    """
    found = shutil.which(binary)
    if found is None:
        raise ExternalToolError(
            f"external tool {binary!r} was not found on PATH. Install it (for "
            f"example `uv tool install semgrep`) and pin the version in CI so a "
            f"silent upgrade cannot change the decision."
        )
    return found


def _run(
    argv: Sequence[str],
    *,
    cwd: Path | None,
    timeout: float,
    tool: str,
) -> subprocess.CompletedProcess:
    """Execute the tool, converting every failure mode into ExternalToolError."""
    try:
        return subprocess.run(
            list(argv),
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            # The exit code is inspected explicitly below: Semgrep exits 0 whether
            # or not it found anything, so "non-zero means failure" is not a rule
            # this adapter may assume.
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ExternalToolError(
            f"{tool} did not finish within {timeout:g}s and was killed. A hung "
            f"scanner is a blind spot, not a pass."
        ) from exc
    except OSError as exc:
        raise ExternalToolError(f"could not run {tool}: {exc}") from exc


def read_version(
    binary: str = TOOL,
    *,
    timeout: float = 30.0,
    resolve: Callable[[str], str] = resolve_binary,
) -> str:
    """Ask the tool for its version. Cached per process by the caller."""
    executable = resolve(binary)
    proc = _run([binary, "--version"], cwd=None, timeout=timeout, tool=TOOL)
    if proc.returncode != 0:
        raise ExternalToolError(
            f"{TOOL} --version failed with exit {proc.returncode}: "
            f"{(proc.stderr or proc.stdout).strip()[:400]}"
        )
    version = proc.stdout.strip().splitlines()[0].strip() if proc.stdout.strip() else ""
    if not version:
        raise ExternalToolError(f"{TOOL} --version produced no version string")
    del executable  # only needed to prove the binary resolves
    return version


_VERSION_CACHE: dict[str, str] = {}


def cached_version(
    binary: str = TOOL,
    *,
    resolve: Callable[[str], str] = resolve_binary,
    timeout: float = 30.0,
) -> str:
    """Version lookup that shells out at most once per process.

    Calling the tool per file would make the runtime depend on the number of
    files, and would put a subprocess in the middle of the reproducible path.
    """
    key = f"{binary}:{id(resolve)}"
    if key not in _VERSION_CACHE:
        _VERSION_CACHE[key] = read_version(binary, resolve=resolve, timeout=timeout)
    return _VERSION_CACHE[key]


def reset_version_cache() -> None:
    """Drop the cached version string.

    Exposed because the cache key includes the binary *name*, so a test that puts
    a second fake ``semgrep`` on ``PATH`` would otherwise be answered with the
    first fake's version. In production one process sees one binary, so the cache
    never needs clearing there.
    """
    _VERSION_CACHE.clear()


def _detail(extra: dict) -> tuple[str, ...]:
    """Keep the metadata strings a reviewer would want, and nothing else."""
    details: list[str] = []
    metadata = extra.get("metadata")
    source = metadata if isinstance(metadata, dict) else {}
    for key in DETAIL_KEYS:
        value = source.get(key)
        if isinstance(value, str) and value:
            details.append(f"{key}={value}")
    return tuple(details)


def parse_payload(
    payload: dict,
    *,
    tool_version: str,
    root: Path | None = None,
) -> tuple[ExternalFinding, ...]:
    """Turn a Semgrep payload into canonically sorted findings.

    Raises when the payload cannot be trusted. ``errors[]`` is checked first: a
    payload that carries both results and errors has an unknown blind spot, so
    the results are not used at all.
    """
    errors = payload.get("errors")
    if isinstance(errors, list) and errors:
        messages = "; ".join(
            str(error.get("message", error)) if isinstance(error, dict) else str(error)
            for error in errors
        )
        raise ExternalToolError(
            f"{TOOL} reported {len(errors)} error(s): {messages[:800]}. Partial "
            f"output is a blind spot, so no findings are accepted from this run."
        )

    results = payload.get("results")
    if results is None:
        raise ExternalToolError(f"{TOOL} payload has no 'results' key")
    if not isinstance(results, list):
        raise ExternalToolError(f"{TOOL} payload 'results' is not a list")

    findings: list[ExternalFinding] = []
    for result in results:
        if not isinstance(result, dict):
            raise ExternalToolError(f"{TOOL} result entry is not an object: {result!r}")
        check_id = result.get("check_id")
        path = result.get("path")
        start = result.get("start")
        extra = result.get("extra")
        if not isinstance(check_id, str) or not check_id:
            raise ExternalToolError(f"{TOOL} result is missing 'check_id': {result!r}")
        if not isinstance(path, str) or not path:
            raise ExternalToolError(f"{TOOL} result {check_id!r} is missing 'path'")
        if not isinstance(start, dict) or not isinstance(start.get("line"), int):
            raise ExternalToolError(
                f"{TOOL} result {check_id!r} has no integer start.line"
            )
        if not isinstance(extra, dict):
            raise ExternalToolError(f"{TOOL} result {check_id!r} has no 'extra' object")

        findings.append(
            ExternalFinding(
                tool=TOOL,
                tool_version=tool_version,
                # Namespaced so an external id can never collide with an engine
                # rule id, and a reviewer can tell the two apart at a glance.
                rule_id=f"{TOOL}:{check_id}",
                severity=normalise_severity(extra.get("severity", ""), TOOL),
                message=str(extra.get("message", "")),
                path=normalise_path(path, str(root) if root is not None else None),
                line=max(1, int(start["line"])),
                detail=_detail(extra),
            )
        )

    return tuple(sorted(findings, key=lambda f: f.sort_key))


def run(
    configs: Sequence[Path],
    paths: SemgrepPaths | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    resolve: Callable[[str], str] = resolve_binary,
    version: str | None = None,
    version_pin_ok: bool | None = None,
) -> ExternalRun:
    """Scan with Semgrep and return a deterministic :class:`ExternalRun`.

    ``configs`` is the external rule set. It is separate from the engine's
    ``--rules`` on purpose: the two toolchains have different rule formats, and
    falling back to Semgrep's default registry would mean "whatever the registry
    contains today" -- the opposite of reproducible.
    """
    if not configs:
        raise ExternalToolError(
            f"{TOOL} needs at least one --external-config; refusing to fall back "
            f"to the default registry, whose contents change without notice."
        )

    settings = paths or SemgrepPaths()
    resolve(settings.binary)
    tool_version = version or cached_version(settings.binary, resolve=resolve)

    argv = [settings.binary, "--json", "--quiet"]
    for config in configs:
        argv.extend(["--config", _config_argument(config, settings.cwd)])
    argv.append(settings.target)

    proc = _run(argv, cwd=settings.cwd, timeout=timeout, tool=TOOL)
    if proc.returncode not in ACCEPTED_EXIT_CODES:
        raise ExternalToolError(
            f"{TOOL} failed with exit {proc.returncode}: "
            f"{(proc.stderr or proc.stdout).strip()[:800]}"
        )

    raw = proc.stdout.strip()
    if not raw:
        raise ExternalToolError(f"{TOOL} produced no JSON on stdout")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ExternalToolError(f"{TOOL} produced invalid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ExternalToolError(f"{TOOL} payload is not a JSON object")

    findings = parse_payload(payload, tool_version=tool_version, root=settings.cwd)

    return ExternalRun(
        tool=TOOL,
        tool_version=tool_version,
        # The tool is named, not located: recording an absolute interpreter path
        # would leak the machine into the decision.
        command=tuple(argv),
        findings=findings,
        digest=payload_digest(payload),
        version_pin_ok=version_pin_ok,
    )


def _config_argument(config: Path, cwd: Path | None) -> str:
    """Express the config path so the scanner can find it from its own ``cwd``.

    The scanner runs with ``cwd`` set to the scan root, so a path typed relative
    to the caller's directory would be resolved against the wrong directory and
    fail to load -- observed as Semgrep exit ``7`` ("config does not exist").
    Every form returned here is therefore relative to ``cwd``, which keeps the
    recorded ``command`` free of absolute paths while still resolving.
    """
    path = Path(config)
    if cwd is None:
        return str(path)
    root = Path(cwd).resolve()
    absolute = path.resolve()
    try:
        return absolute.relative_to(root).as_posix()
    except ValueError:
        # Outside the scan root (a shared rules directory, say). Reach it with an
        # explicit relative path rather than an absolute one: same resolution,
        # no machine-specific prefix in the evidence.
        try:
            return Path(os.path.relpath(absolute, root)).as_posix()
        except ValueError:
            # No relative route exists (different drive). Correctness wins.
            return str(absolute)


__all__ = [
    "ACCEPTED_EXIT_CODES",
    "DEFAULT_TIMEOUT_SECONDS",
    "TOOL",
    "SemgrepPaths",
    "cached_version",
    "parse_payload",
    "read_version",
    "resolve_binary",
    "run",
]
