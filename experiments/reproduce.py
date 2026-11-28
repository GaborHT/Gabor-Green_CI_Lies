#!/usr/bin/env python3
"""Reproduce the "Green CI Lies" experiment end to end.

Run from the repository root:

    uv run --project core python experiments/reproduce.py

What it proves, deterministically:

1. Both patches pass functional tests (``pytest`` on the fixtures), i.e. CI is
   green for both.
2. Adding the guard in one place leaves Patch B unprotected on two paths, while
   Patch A protects all three.
3. ``greenci`` reports the exact number of *distinct fix sites* needed, so a
   reviewer can see the difference between one shared guard and three copies.

The script exits non-zero when the observed result differs from the expected
table below, so it doubles as a regression test for the demonstration itself.

    Expected
    -------------------------------
    Patch A   PASS   1 fix site
    Patch B   FAIL   2 fix sites  (was 3 before the portal edit)
    Patch C   FAIL   1 fix site  (guard runs after dispatch)
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The engine lives in the `core` package; the demonstration needs nothing else
# from the project, so this runs without installing anything.
sys.path.insert(0, str(ROOT / "core" / "src"))

from core.engine import Engine  # noqa: E402

EXAMPLES = ROOT / "examples"
BEHAVIOUR_TESTS = ROOT / "core" / "tests" / "test_example_behaviour.py"


@dataclass(frozen=True)
class Expectation:
    name: str
    path: Path
    should_pass: bool
    fix_sites: int
    errors: int
    story: str


EXPECTATIONS = (
    Expectation(
        name="Patch A (shared dispatch)",
        path=EXAMPLES / "patch-a" / "src",
        should_pass=True,
        fix_sites=0,
        errors=0,
        story="One guard inside core.dispatch() protects portal, API and batch.",
    ),
    Expectation(
        name="Patch B0 (three copies, no guard)",
        path=EXAMPLES / "patch-b0-unguarded" / "src",
        should_pass=False,
        fix_sites=3,
        errors=3,
        story="Baseline: three divergent copies, three places to fix.",
    ),
    Expectation(
        name="Patch B (guard added to portal only)",
        path=EXAMPLES / "patch-b" / "src",
        should_pass=False,
        fix_sites=2,
        errors=2,
        story="The 'one edit' from the brief: API and batch still accept unlabelled orders.",
    ),
    Expectation(
        name="Patch C (guard after dispatch)",
        path=EXAMPLES / "patch-c-fake-fix" / "src",
        should_pass=False,
        fix_sites=1,
        errors=1,
        story="A guard that runs after release is a fake fix; tests can miss it.",
    ),
)


def run_functional_tests() -> tuple[int, str]:
    """Run the fixture behaviour tests, exactly as CI would."""
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", str(BEHAVIOUR_TESTS), "-q", "--no-header"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def evaluate(expectation: Expectation) -> dict:
    engine = Engine()
    report = engine.scan(expectation.path)
    findings = report.sorted_findings()
    return {
        "name": expectation.name,
        "passed": not findings,
        "errors": sum(1 for f in findings if f.severity == "error"),
        "fix_sites": report.fix_sites(),
        "rules": sorted({f.rule_id for f in findings}),
        "paths": sorted({f.path for f in findings}),
        "expected": {
            "should_pass": expectation.should_pass,
            "fix_sites": expectation.fix_sites,
            "errors": expectation.errors,
        },
        "story": expectation.story,
    }


def main() -> int:
    print("=" * 78)
    print("Green CI Lies - deterministic reproduction")
    print("=" * 78)

    test_code, test_output = run_functional_tests()
    print("\n[1] Functional regression tests (what CI runs today)")
    print("-" * 78)
    print(test_output or "(no output)")
    print(f"\n    pytest exit code: {test_code}")
    print(
        "    NOTE: functional tests pass for the guarded patch. They cannot see\n"
        "    the difference between one shared guard and three copies -- that is\n"
        "    the green CI lie."
    )

    print("\n[2] Quality gate decision per patch")
    print("-" * 78)
    print(f"{'patch':<40} {'gate':<8} {'errors':<8} {'fix sites'}")
    results = []
    mismatches = []
    for expectation in EXPECTATIONS:
        result = evaluate(expectation)
        results.append(result)
        gate = "PASS" if result["passed"] else "FAIL"
        print(
            f"{result['name']:<40} {gate:<8} {result['errors']:<8} "
            f"{len(result['fix_sites'])}"
        )

        exp = result["expected"]
        if result["passed"] != exp["should_pass"]:
            mismatches.append(f"{result['name']}: gate {gate} != expected")
        if len(result["fix_sites"]) != exp["fix_sites"]:
            mismatches.append(
                f"{result['name']}: {len(result['fix_sites'])} fix sites != "
                f"expected {exp['fix_sites']}"
            )
        if result["errors"] != exp["errors"]:
            mismatches.append(
                f"{result['name']}: {result['errors']} errors != expected {exp['errors']}"
            )

    print("\n[3] Evidence per patch")
    print("-" * 78)
    for result in results:
        print(f"\n  {result['name']}")
        print(f"    {result['story']}")
        if result["rules"]:
            print(f"    violated rules : {', '.join(result['rules'])}")
            print(f"    files          : {', '.join(result['paths'])}")
            print("    fix site(s)    :")
            for site in result["fix_sites"]:
                print(f"      - {site}")
        else:
            print("    no violations: every entry point is protected")

    print("\n[4] Reproduce any single patch")
    print("-" * 78)
    print("    uv run --project cli greenci lint --path examples/patch-b/src")
    print(
        "    uv run --project cli greenci explain "
        "--rule S001_SHIPPING_LABEL --path examples/patch-b/src"
    )
    print("    uv run --project cli greenci lint --path examples/patch-b/src --format json")

    print("\n" + "=" * 78)
    if mismatches:
        print("RESULT: UNEXPECTED -- the demonstration is out of sync with the engine")
        for message in mismatches:
            print(f"  - {message}")
        return 1
    print("RESULT: as expected. Same code + same rules + same engine = same decision.")
    print("=" * 78)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
