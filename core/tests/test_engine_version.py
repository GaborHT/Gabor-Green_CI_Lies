"""Freeze the engine's detection semantics behind ``ENGINE_VERSION``.

The project's central claim is:

    same code + same rules + same engine version  =>  same decision

``core/src/core/_meta.py`` says *bump ``ENGINE_VERSION`` whenever detection
semantics change*, but nothing checked it. A refactor could change which
findings are produced while leaving the version alone, and two byte-different
decisions would then carry identical provenance -- the exact failure this
project exists to prevent, committed by the project itself.

These tests close that hole. Each fixture's normalised report is recorded in
``core/tests/golden/<fixture>.json``. A passing run means the frozen surface --
findings, traces, fix sites, severities, counts and the rule-set digest -- is
unchanged.

**Regenerating the snapshots**

Run this only when the change in decisions is intended and explained::

    GREENCI_REGENERATE_GOLDEN=1 uv run --project core pytest core/tests/test_engine_version.py

The environment variable must be exactly ``GREENCI_REGENERATE_GOLDEN=1``. In
that mode each snapshot is rewritten and the test skips, reporting the new
digest. Afterwards re-run without the variable to confirm a clean pass::

    uv run --project core pytest core/tests/test_engine_version.py -q
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from core import (
    ENGINE_NAME,
    ENGINE_VERSION,
    Engine,
    load_rules,
    report_to_dict,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
GOLDEN_DIR = Path(__file__).resolve().parent / "golden"

#: Env-var switch that rewrites the snapshots instead of comparing them.
REGENERATE_ENV = "GREENCI_REGENERATE_GOLDEN"

#: Removed before comparing. Both are provenance prose or packaging noise:
#: they move for reasons that do not change a single finding.
#: ``rules_digest`` is deliberately *kept* -- a silent rule edit is a decision
#: change and must trip this test.
DROPPED_PATHS: tuple[tuple[str, str], ...] = (
    ("tool", "version"),
    ("reproducibility", "note"),
)

#: Hard cap on the diff appended to a failure, so the message stays readable.
DIFF_LIMIT = 60


@dataclass(frozen=True)
class Fixture:
    """A tree whose decision is frozen, plus the rule set it is judged by."""

    name: str
    path: str
    #: ``None`` means the shipped rule set; otherwise a repo-relative directory.
    rules: str | None = None

    @property
    def rules_label(self) -> str:
        return "default" if self.rules is None else self.rules


# ``multilang`` is included on purpose: it is the only tree that exercises the
# heuristic brace-tracking extractor, so a change to ``confidence: heuristic``
# detection is frozen too, not just the exact Python path.
FIXTURES: tuple[Fixture, ...] = (
    Fixture("patch-a", "examples/patch-a/src"),
    Fixture("patch-b", "examples/patch-b/src"),
    Fixture("patch-b0-unguarded", "examples/patch-b0-unguarded/src"),
    Fixture("patch-c-fake-fix", "examples/patch-c-fake-fix/src"),
    Fixture("minimal", "examples/minimal"),
    Fixture("multilang", "examples/multilang"),
    Fixture("refunds-default-rules", "demo/project/src"),
    Fixture("refunds-demo-rule", "demo/project/src", rules="demo/rules"),
)


# --------------------------------------------------------------------------- #
# Helpers -- intentionally *not* prefixed with ``test`` so pytest ignores them
# --------------------------------------------------------------------------- #
def _normalize(payload: dict) -> dict:
    """Drop the fields that carry no detection meaning."""
    normalized = json.loads(json.dumps(payload))  # deep copy, JSON-safe
    for section, key in DROPPED_PATHS:
        block = normalized.get(section)
        if isinstance(block, dict):
            block.pop(key, None)
    return normalized


def _render(payload: dict) -> str:
    """Canonical rendering: stable order, stable spacing, trailing newline."""
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def _digest(payload: dict) -> str:
    """Short fingerprint of a normalised payload, for humans reading the file."""
    raw = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _scan(fixture: Fixture) -> dict:
    """Scan ``fixture`` and return its normalised report document."""
    root = REPO_ROOT / fixture.path
    if not root.is_dir():
        # A vanished fixture would silently shrink the frozen surface, which is
        # worse than a red build.
        pytest.fail(
            f"Fixture {fixture.name!r} points at {fixture.path!r}, which does not "
            f"exist under {REPO_ROOT}. Restore the tree or remove the fixture "
            f"from FIXTURES -- do not let the frozen surface shrink quietly."
        )

    rules_path = None if fixture.rules is None else REPO_ROOT / fixture.rules
    rules = load_rules(rules_path)
    report = Engine(rules=rules).scan(root)
    return _normalize(report_to_dict(report))


def _snapshot_path(name: str) -> Path:
    return GOLDEN_DIR / f"{name}.json"


def _write_golden(path: Path, fixture: Fixture, payload: dict) -> None:
    document = {
        "fixture": fixture.path,
        "rules": fixture.rules_label,
        "engine_name": ENGINE_NAME,
        "engine_version": ENGINE_VERSION,
        "digest": _digest(payload),
        "payload": payload,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_render(document), encoding="utf-8")


def _diff(recorded: dict, current: dict) -> str:
    """Unified diff of the two documents, truncated so the message stays usable."""
    lines = list(
        difflib.unified_diff(
            _render(recorded).splitlines(),
            _render(current).splitlines(),
            fromfile="golden snapshot",
            tofile="current engine output",
            n=2,
            lineterm="",
        )
    )
    if len(lines) > DIFF_LIMIT:
        lines = lines[:DIFF_LIMIT] + ["... (diff truncated)"]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("fixture", FIXTURES, ids=[f.name for f in FIXTURES])
def test_engine_version(fixture: Fixture) -> None:
    """The decision for ``fixture`` must match the snapshot under ENGINE_VERSION."""
    current = _scan(fixture)
    path = _snapshot_path(fixture.name)

    if os.environ.get(REGENERATE_ENV) == "1":
        _write_golden(path, fixture, current)
        pytest.skip(f"regenerated {path.name} at digest {_digest(current)}")

    if not path.is_file():
        pytest.fail(
            f"No golden snapshot for {fixture.name!r} at {path}. Generate it with:\n"
            f"  {REGENERATE_ENV}=1 uv run --project core pytest "
            f"core/tests/test_engine_version.py"
        )

    snapshot = json.loads(path.read_text(encoding="utf-8"))
    recorded = snapshot.get("payload")
    if recorded == current:
        return

    recorded_version = snapshot.get("engine_version")
    if recorded_version == ENGINE_VERSION:
        header = (
            f"Detection semantics changed for {fixture.name!r} but ENGINE_VERSION "
            f"is still {ENGINE_VERSION!r}. Two different decisions now claim the "
            f"same provenance.\n\n"
            f"Either revert the behaviour change, or -- if the new decision is "
            f"intended -- bump ENGINE_VERSION in core/src/core/_meta.py and then "
            f"regenerate:\n"
            f"  {REGENERATE_ENV}=1 uv run --project core pytest "
            f"core/tests/test_engine_version.py"
        )
    else:
        header = (
            f"Snapshot recorded under ENGINE_VERSION {recorded_version!r}; the "
            f"engine is now {ENGINE_VERSION!r}. The bump is fine -- regenerate so "
            f"the semantic diff is reviewed in this PR:\n"
            f"  {REGENERATE_ENV}=1 uv run --project core pytest "
            f"core/tests/test_engine_version.py"
        )

    pytest.fail(
        f"{header}\n\n"
        f"recorded digest: {snapshot.get('digest')}  current digest: {_digest(current)}\n\n"
        f"{_diff(recorded, current)}",
        pytrace=False,
    )


def test_no_orphan_snapshots() -> None:
    """Every snapshot on disk must belong to a known fixture.

    Catches a rename that leaves a stale decision behind: without this, the old
    file would keep asserting a surface nothing scans any more.
    """
    known = {fixture.name for fixture in FIXTURES}
    orphans = sorted(p.stem for p in GOLDEN_DIR.glob("*.json") if p.stem not in known)
    assert not orphans, (
        "Golden snapshots with no matching fixture: "
        + ", ".join(orphans)
        + ". A snapshot nobody scans still asserts an old decision. Delete the "
        "file or restore the fixture in FIXTURES."
    )
