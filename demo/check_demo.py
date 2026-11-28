#!/usr/bin/env python3
"""Assert the one thing the demo exists to show.

``demo/reproduce.py`` narrates the whole experiment. This file is the part CI
should shout about: apply the patch that only guards the portal, confirm its
functional tests are *green*, and the gate must still refuse it -- naming the
two sites the tests cannot see.

Three halves are asserted, so the "green CI" claim is earned rather than stated:

1. the violating patch is green on today's functional tests;
2. the rule reports two outstanding fix sites;
3. the *shipped command* refuses it -- ``greenci lint`` exits 1 for the
   violating patch and 0 for the good one. Checking the engine alone would
   leave the wiring between them untested, and that wiring is what a reviewer
   actually runs.

Run from the repository root:

    uv run --project core python demo/check_demo.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"
sys.path.insert(0, str(ROOT / "core" / "src"))

from core.engine import Engine  # noqa: E402
from core.rules import load_rules  # noqa: E402

RULE_ID = "D001_AUDIT_LOG_BEFORE_REFUND"
EXPECTED_SITES_NEEDED = 3
EXPECTED_OUTSTANDING = 2
GATE_EXIT_OK = 0
GATE_EXIT_FINDINGS = 1
GATE_EXIT_ERROR = 2


def run_tests(tree: Path) -> subprocess.CompletedProcess[str]:
    """Today's CI, run exactly as the project itself would run it."""
    return subprocess.run(
        [sys.executable, "-m", "pytest", "tests", "-q"],
        cwd=tree,
        capture_output=True,
        text=True,
    )


def run_gate(tree: Path) -> subprocess.CompletedProcess[str]:
    """The command a reviewer runs, not the library call underneath it."""
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "cli",
            "lint",
            "--path",
            str(tree / "src"),
            "--rules",
            str(DEMO / "rules"),
            "--quiet",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )


def main() -> int:
    if shutil.which("git") is None:
        print("ERROR: git is required to apply the demo patches.", file=sys.stderr)
        return 2

    with tempfile.TemporaryDirectory(prefix="greenci-check-") as tmp:
        tree = Path(tmp) / "project"
        shutil.copytree(
            DEMO / "project",
            tree,
            ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"),
        )
        subprocess.run(
            ["git", "apply", "-p1", str(DEMO / "patches" / "violating.patch")],
            cwd=tree,
            check=True,
            capture_output=True,
            text=True,
        )

        tests = run_tests(tree)
        rule = load_rules(DEMO / "rules")[0]
        report = Engine(rules=[rule]).scan(tree / "src")
        structural = Engine(rules=[replace(rule, guards=("__unguarded__",))]).scan(tree / "src")
        gate_violating = run_gate(tree)

        good_tree = Path(tmp) / "good"
        shutil.copytree(
            DEMO / "project",
            good_tree,
            ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"),
        )
        subprocess.run(
            ["git", "apply", "-p1", str(DEMO / "patches" / "good.patch")],
            cwd=good_tree,
            check=True,
            capture_output=True,
            text=True,
        )
        gate_good = run_gate(good_tree)

    findings = report.sorted_findings()
    sites = report.fix_sites()
    sites_needed = structural.fix_sites()
    rules = sorted({f.rule_id for f in findings})
    tests_green = tests.returncode == 0
    summary = tests.stdout.strip().splitlines()[-1] if tests.stdout.strip() else "no output"
    gate_refused = gate_violating.returncode == GATE_EXIT_FINDINGS
    gate_accepted = gate_good.returncode == GATE_EXIT_OK

    print("patch under review : demo/patches/violating.patch")
    print("rule set           : demo/rules/audit_log_refund.yaml")
    print(f"functional tests   : {'green' if tests_green else 'RED'} ({summary})")
    print(f"findings           : {len(findings)}")
    for finding in findings:
        print(f"  - {finding.path}:{finding.line} {finding.unit}()")
    print(f"sites needed       : {len(sites_needed)} (three copies -- one per entry point)")
    print(f"still unguarded    : {len(sites)}")
    for site in sites:
        print(f"  - {site}")
    print(f"greenci lint       : violating patch -> exit {gate_violating.returncode}"
          f" ({'blocked' if gate_refused else 'NOT blocked'}),"
          f" good patch -> exit {gate_good.returncode}"
          f" ({'accepted' if gate_accepted else 'NOT accepted'})")

    problems: list[str] = []
    if not tests_green:
        problems.append(
            "the violating patch is not green on today's tests, so it proves "
            "nothing -- the gate must be the *only* thing that blocks it"
        )
    if rules != [RULE_ID]:
        problems.append(f"expected only {RULE_ID}, got {rules or 'no findings'}")
    if len(sites_needed) != EXPECTED_SITES_NEEDED:
        problems.append(
            f"expected {EXPECTED_SITES_NEEDED} sites needed, got {len(sites_needed)}"
        )
    if len(sites) != EXPECTED_OUTSTANDING:
        problems.append(
            f"expected {EXPECTED_OUTSTANDING} still-unguarded sites, got {len(sites)}"
        )
    for label, result, expected, meaning in (
        ("violating", gate_violating, GATE_EXIT_FINDINGS, "1 (findings)"),
        ("good", gate_good, GATE_EXIT_OK, "0 (clean)"),
    ):
        if result.returncode == GATE_EXIT_ERROR:
            problems.append(
                f"greenci lint errored on the {label} patch (exit 2), so it did "
                f"not decide anything: {result.stderr.strip() or 'no stderr'}"
            )
        elif result.returncode != expected:
            problems.append(
                f"greenci lint must exit {meaning} on the {label} patch, "
                f"got {result.returncode}"
            )

    if problems:
        print("\nFAIL: the demo no longer demonstrates what it claims")
        for problem in problems:
            print(f"  - {problem}")
        if not tests_green:
            print(f"\n--- pytest stdout ---\n{tests.stdout}\n--- pytest stderr ---\n{tests.stderr}")
        return 1

    print(f"\nOK: the violating patch is blocked by {RULE_ID}.")
    print("    Its functional tests are green; the gate is the reason it cannot merge.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
