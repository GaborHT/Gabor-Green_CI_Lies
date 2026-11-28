#!/usr/bin/env python3
"""Assert the one thing the demo exists to show.

``demo/reproduce.py`` narrates the whole experiment. This file is the part CI
should shout about: apply the patch that only guards the portal, confirm its
functional tests are *green*, and the gate must still refuse it -- naming the
two sites the tests cannot see.

Both halves are asserted, so the "green CI" claim is earned rather than stated.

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


def run_tests(tree: Path) -> subprocess.CompletedProcess[str]:
    """Today's CI, run exactly as the project itself would run it."""
    return subprocess.run(
        [sys.executable, "-m", "pytest", "tests", "-q"],
        cwd=tree,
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

    findings = report.sorted_findings()
    sites = report.fix_sites()
    sites_needed = structural.fix_sites()
    rules = sorted({f.rule_id for f in findings})
    tests_green = tests.returncode == 0
    summary = tests.stdout.strip().splitlines()[-1] if tests.stdout.strip() else "no output"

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
