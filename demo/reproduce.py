#!/usr/bin/env python3
"""Reproduce the Green CI Lies demo end to end, deterministically.

Run from the repository root:

    uv run --project core python demo/reproduce.py

Nothing is installed and nothing on disk is modified: every patch is applied to
a throwaway copy of ``demo/project``.

What it proves, in the order a reviewer would ask for it:

1. Every candidate patch passes today's CI (``demo/project/tests``) -- all of
   them are green, so a functional test suite cannot choose between them.
2. Tomorrow's question ("does *every* entry point refuse an unaccountable
   refund?") separates them: the same test file, run once per entry point,
   gives PASS/PASS/PASS for the good patch and PASS/FAIL/FAIL for the bad one
   after its single edit.
3. The gate -- not the tests -- blocks the bad patch, names the rule, and
   reports how many distinct fix sites are needed.

Expected result (the table from the presentation):

    patch                          CI      gate    fix sites   portal  api  batch
    baseline (no guard anywhere)   green   FAIL    1           FAIL    FAIL FAIL
    A  one guard, shared path      green   PASS    0           PASS    PASS PASS
    B  guard only in the portal    green   FAIL    2           PASS    FAIL FAIL
    B' B + the two missing guards  green   PASS    0           PASS    PASS PASS

Note the baseline row: three unguarded entry paths, but *one* fix site. The fix
site is where the guard belongs -- the shared ``issue_refund`` -- which is the
whole argument for Patch A over Patch B.

The script exits non-zero when the observed result differs from that table, so
it doubles as a regression test for the demonstration itself: same code, same
rules, same engine version, same decision.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"
PROJECT = DEMO / "project"
PATCHES = DEMO / "patches"
RULES = DEMO / "rules"
EXPERIMENT = DEMO / "experiment" / "test_refund_policy.py"

# The engine lives in the `core` package. The demo needs nothing else, so this
# runs without installing the CLI.
sys.path.insert(0, str(ROOT / "core" / "src"))

from core.engine import Engine  # noqa: E402

ENTRY_POINTS = ("portal", "api", "batch")


@dataclass(frozen=True)
class Expectation:
    """One candidate patch and the decision the gate must reach for it."""

    name: str
    patches: tuple[str, ...]
    gate_passes: bool
    fix_sites: int
    findings: int
    entry_results: dict[str, bool] = field(default_factory=dict)
    story: str = ""


EXPECTATIONS = (
    Expectation(
        name="baseline (no patch)",
        patches=(),
        gate_passes=False,
        fix_sites=1,
        findings=3,
        entry_results={"portal": False, "api": False, "batch": False},
        story=(
            "Starting point: three entry points reach the ledger write, none guarded. "
            "One fix site, because all three share issue_refund()."
        ),
    ),
    Expectation(
        name="Patch A - one guard, shared path",
        patches=("good.patch",),
        gate_passes=True,
        fix_sites=0,
        findings=0,
        entry_results={"portal": True, "api": True, "batch": True},
        story="One guard inside issue_refund() protects portal, API and batch.",
    ),
    Expectation(
        name="Patch B - guard only in the portal",
        patches=("violating.patch",),
        gate_passes=False,
        fix_sites=2,
        findings=2,
        entry_results={"portal": True, "api": False, "batch": False},
        story="The 'one edit' from the brief: API and batch still refund anyone.",
    ),
    Expectation(
        name="Patch B' - the two missing guards",
        patches=("violating.patch", "third_edit.patch"),
        gate_passes=True,
        fix_sites=0,
        findings=0,
        entry_results={"portal": True, "api": True, "batch": True},
        story="The smallest set of edits that makes every path safe: 3 copies, 3 guards.",
    ),
)


# -- staging --------------------------------------------------------------- #


def stage(patches: tuple[str, ...], workdir: Path) -> Path:
    """Copy the demo project into ``workdir`` and apply ``patches`` to it."""
    tree = workdir / "project"
    shutil.copytree(PROJECT, tree, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    for name in patches:
        patch_file = PATCHES / name
        if not patch_file.is_file():
            raise FileNotFoundError(f"missing patch: {patch_file}")
        subprocess.run(
            ["git", "apply", "-p1", str(patch_file)],
            cwd=tree,
            check=True,
            capture_output=True,
            text=True,
        )
    return tree


# -- observations ---------------------------------------------------------- #


def run_project_tests(tree: Path) -> tuple[bool, str]:
    """Today's CI: the project's own suite. Must be green for every patch."""
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests", "-q", "--no-header", "-p", "no:cacheprovider"],
        cwd=tree,
        capture_output=True,
        text=True,
    )
    summary = (proc.stdout + proc.stderr).strip().splitlines()
    return proc.returncode == 0, summary[-1] if summary else "(no output)"


def run_entry_point_test(tree: Path, entry_point: str) -> bool:
    """Tomorrow's test, for one entry point only.

    The same file is used for every patch; only the source tree under test
    changes. That is the whole experiment: identical tests, identical inputs.
    """
    env = dict(os.environ)
    env["PYTHONPATH"] = str(tree / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(EXPERIMENT),
            "-q",
            "--no-header",
            "-p",
            "no:cacheprovider",
            "-k",
            f"rejects and {entry_point}",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=env,
    )
    return proc.returncode == 0


def evaluate(tree: Path) -> tuple[bool, int, int, list[str], list[str], list[str]]:
    """Run the gate on the patched sources and return its decision plus evidence."""
    report = Engine(rules_dir=RULES).scan(tree / "src")
    findings = report.sorted_findings()
    return (
        not findings,
        len(findings),
        len(report.fix_sites()),
        sorted({f.rule_id for f in findings}),
        report.fix_sites(),
        sorted({f.path for f in findings}),
    )


# -- narration ------------------------------------------------------------- #


def main() -> int:
    if shutil.which("git") is None:
        print("ERROR: git is required to apply the demo patches.", file=sys.stderr)
        return 2

    mismatches: list[str] = []

    print("=" * 80)
    print("Green CI Lies - demo reproduction")
    print("=" * 80)
    print("project : demo/project (a refund service with three entry points)")
    print("rule    : demo/rules/audit_log_refund.yaml (D001_AUDIT_LOG_BEFORE_REFUND)")
    print("patches : demo/patches/*.patch, applied to a throwaway copy")
    print("nothing in the working tree is modified by this script.")

    with tempfile.TemporaryDirectory(prefix="greenci-demo-") as tmp:
        workdir = Path(tmp)
        rows: list[dict] = []

        for index, expectation in enumerate(EXPECTATIONS):
            tree = stage(expectation.patches, workdir / str(index))
            ci_green, ci_summary = run_project_tests(tree)
            gate_passes, found, fix_sites, rules, sites, paths = evaluate(tree)
            entries = {name: run_entry_point_test(tree, name) for name in ENTRY_POINTS}
            rows.append(
                {
                    "expectation": expectation,
                    "ci": ci_green,
                    "ci_summary": ci_summary,
                    "gate": gate_passes,
                    "findings": found,
                    "fix_sites": fix_sites,
                    "rules": rules,
                    "sites": sites,
                    "paths": paths,
                    "entries": entries,
                }
            )

    print("\n[1] Today's CI is green for every patch")
    print("-" * 80)
    for row in rows:
        status = "PASS" if row["ci"] else "FAIL"
        print(f"  {row['expectation'].name:<36} {status:<6} {row['ci_summary']}")
    print(
        "\n  A green test suite cannot choose between these patches. That is the\n"
        "  'green CI lie': the tests encode the behaviour the business already\n"
        "  agreed on, not the policy tomorrow's requirement adds."
    )

    print("\n[2] The experiment: the same tests, one entry point at a time")
    print("-" * 80)
    print(f"  {'patch':<36} {'portal':<8} {'api':<8} {'batch'}")
    for row in rows:
        marks = [("PASS" if row["entries"][name] else "FAIL") for name in ENTRY_POINTS]
        print(f"  {row['expectation'].name:<36} {marks[0]:<8} {marks[1]:<8} {marks[2]}")
    print(
        "\n  Patch B is the interesting row: its single edit made the portal safe,\n"
        "  and the API and batch still move money for anyone. Nothing in the CI\n"
        "  output above says so."
    )

    print("\n[3] The gate decision")
    print("-" * 80)
    print(f"  {'patch':<36} {'gate':<8} {'findings':<10} {'fix sites'}")
    for row in rows:
        gate = "PASS" if row["gate"] else "FAIL"
        print(
            f"  {row['expectation'].name:<36} {gate:<8} "
            f"{row['findings']:<10} {row['fix_sites']}"
        )

    print("\n[4] Evidence per patch")
    print("-" * 80)
    for row in rows:
        print(f"\n  {row['expectation'].name}")
        print(f"    {row['expectation'].story}")
        if row["gate"]:
            print("    no violations: every path to the ledger write is guarded")
            continue
        print(f"    violated rule : {', '.join(row['rules'])}")
        print(f"    files         : {', '.join(row['paths'])}")
        print("    fix site(s)   :")
        for site in row["sites"]:
            print(f"      - {site}")

    print("\n[5] Verify any single patch yourself")
    print("-" * 80)
    print("    The patches are plain unified diffs; apply one to a scratch copy:")
    print()
    print("      cp -R demo/project /tmp/refunds && cd /tmp/refunds \\")
    print("        && git apply -p1 <REPO>/demo/patches/violating.patch")
    print()
    print("    Then, from the repository root, one command for the gate:")
    print()
    print("      uv run --project cli greenci lint \\")
    print("        --path /tmp/refunds/src --rules demo/rules")
    print()
    print("    One command for tomorrow's tests:")
    print()
    print("      PYTHONPATH=/tmp/refunds/src uv run --project core pytest \\")
    print("        demo/experiment -q")
    print()
    print("    Same code, same rules, same engine version => same decision, byte for byte.")

    for row in rows:
        expectation = row["expectation"]
        if row["gate"] != expectation.gate_passes:
            mismatches.append(
                f"{expectation.name}: gate {'PASS' if row['gate'] else 'FAIL'} "
                f"!= expected {'PASS' if expectation.gate_passes else 'FAIL'}"
            )
        if row["findings"] != expectation.findings:
            mismatches.append(
                f"{expectation.name}: {row['findings']} findings "
                f"!= expected {expectation.findings}"
            )
        if row["fix_sites"] != expectation.fix_sites:
            mismatches.append(
                f"{expectation.name}: {row['fix_sites']} fix sites "
                f"!= expected {expectation.fix_sites}"
            )
        if row["entries"] != expectation.entry_results:
            mismatches.append(
                f"{expectation.name}: entry results {row['entries']} "
                f"!= expected {expectation.entry_results}"
            )
        if not row["ci"]:
            mismatches.append(f"{expectation.name}: today's CI is not green")

    print("\n" + "=" * 80)
    if mismatches:
        print("RESULT: UNEXPECTED - the demo is out of sync with the engine")
        for message in mismatches:
            print(f"  - {message}")
        print("=" * 80)
        return 1
    print("RESULT: as expected.")
    print("  The bad patch is blocked by the rule, not by the tests.")
    print("=" * 80)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
