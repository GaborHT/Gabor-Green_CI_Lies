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

    patch                          CI      gate    sites needed  outstanding   portal  api  batch
    baseline (no guard anywhere)   green   FAIL    1             1             FAIL    FAIL FAIL
    A  one guard, shared path      green   PASS    1             0             PASS    PASS PASS
    B  guard only in the portal    green   FAIL    3             2             PASS    FAIL FAIL
    B' B + the two missing guards  green   PASS    3             0             PASS    PASS PASS

Two site columns, because they answer two different questions:

* **sites needed** -- how many places must be guarded for every path to pass.
  This is the presentation's "Sites needed for all to pass" column: 1 for the
  shared path, 3 for three copies. It does not change when a guard is added.
* **outstanding** -- how many of those places are still unprotected in *this*
  patch. This is what the gate reports today, and what a reviewer acts on.

The baseline row is the argument for Patch A: three unguarded entry paths, but
*sites needed = 1*, because all three share ``issue_refund``. Patch B needs 3.
That number is the maintainability cost of the patch, and the gate reports it
without being told which entry points exist.

The script exits non-zero when the observed result differs from that table, so
it doubles as a regression test for the demonstration itself: same code, same
rules, same engine version, same decision.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field, replace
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
from core.rules import Rule, load_rules  # noqa: E402

ENTRY_POINTS = ("portal", "api", "batch")


@dataclass(frozen=True)
class Expectation:
    """One candidate patch and the decision the gate must reach for it."""

    name: str
    patches: tuple[str, ...]
    gate_passes: bool
    sites_needed: int
    outstanding: int
    findings: int
    guard_on: tuple[str, ...] = ()
    entry_results: dict[str, bool] = field(default_factory=dict)
    story: str = ""


EXPECTATIONS = (
    Expectation(
        name="baseline (no patch)",
        patches=(),
        gate_passes=False,
        sites_needed=1,
        outstanding=1,
        findings=3,
        guard_on=(),
        entry_results={"portal": False, "api": False, "batch": False},
        story=(
            "Starting point: three entry points reach the ledger write, none guarded. "
            "One site to guard, because all three share issue_refund()."
        ),
    ),
    Expectation(
        name="Patch A - one guard, shared path",
        patches=("good.patch",),
        gate_passes=True,
        sites_needed=1,
        outstanding=0,
        findings=0,
        guard_on=("portal", "api", "batch"),
        entry_results={"portal": True, "api": True, "batch": True},
        story="One guard inside issue_refund() protects portal, API and batch.",
    ),
    Expectation(
        name="Patch B - guard only in the portal",
        patches=("violating.patch",),
        gate_passes=False,
        sites_needed=3,
        outstanding=2,
        findings=2,
        guard_on=("portal",),
        entry_results={"portal": True, "api": False, "batch": False},
        story="The 'one edit' from the brief: 3 copies to guard, 1 done, 2 still open.",
    ),
    Expectation(
        name="Patch B' - the two missing guards",
        patches=("violating.patch", "third_edit.patch"),
        gate_passes=True,
        sites_needed=3,
        outstanding=0,
        findings=0,
        guard_on=("portal", "api", "batch"),
        entry_results={"portal": True, "api": True, "batch": True},
        story="The smallest set of edits that makes every path safe: 3 copies, 3 guards.",
    ),
    Expectation(
        name="Patch A' - guard moved below the ledger",
        patches=("fake_fix.patch",),
        gate_passes=False,
        sites_needed=1,
        outstanding=1,
        findings=3,
        guard_on=("portal", "api", "batch"),
        entry_results={"portal": False, "api": False, "batch": False},
        story=(
            "A fake fix: the guard exists and every path calls it, but the money "
            "moved first. Today's CI is green; ordering is the only thing that "
            "catches it."
        ),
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


#: The two questions a coverage report is supposed to answer, measured without
#: adding a dependency. ``line_cov`` is what SonarQube would report for the guard
#: module; ``guard_on`` is which entry points actually *called* the guard.
#:
#: They disagree, and that disagreement is the point: line coverage of
#: ``audit.py`` is identical for both patches, because the portal alone executes
#: every line of the guard. Only per-path evidence separates them.
COVERAGE_PROBE = """
import sys
sys.path.insert(0, "src")
from refunds import api, audit, batch, ledger, portal

real = audit.require_audit_actor
ran = []

def spy(payment):
    ran.append(payment["id"])
    return real(payment)

audit.require_audit_actor = spy

CALLS = {
    "portal": lambda: portal.portal_refund({"id": "portal", "amount": 500, "status": "captured", "actor": "a"}),
    "api": lambda: api.api_refund({"id": "api", "amount": 500, "status": "captured", "actor": "a"}),
    "batch": lambda: batch.batch_refund([{"id": "batch", "amount": 500, "status": "captured", "actor": "a"}]),
}

guard_on = []
for name, call in CALLS.items():
    ledger.reset()
    audit.reset()
    ran.clear()
    try:
        call()
    except Exception:
        pass
    if ran:
        guard_on.append(name)

source = open("src/refunds/audit.py").read().splitlines()
code_lines = [
    n for n, text in enumerate(source, 1)
    if text.strip() and not text.strip().startswith("#")
]
print("guard_on=" + (",".join(guard_on) or "-"))
print("guard_lines=" + str(len(code_lines)))
"""


def observe_coverage(tree: Path) -> tuple[list[str], int]:
    """Which entry points ran the guard, and how many lines the guard module has."""
    proc = subprocess.run(
        [sys.executable, "-c", COVERAGE_PROBE],
        cwd=tree,
        capture_output=True,
        text=True,
    )
    guard_on: list[str] = []
    lines = 0
    for raw in proc.stdout.splitlines():
        if raw.startswith("guard_on="):
            value = raw.split("=", 1)[1]
            guard_on = [] if value == "-" else value.split(",")
        elif raw.startswith("guard_lines="):
            lines = int(raw.split("=", 1)[1])
    return guard_on, lines


def guard_line_coverage(tree: Path) -> str:
    """Line coverage of the guard module under today's real test suite."""
    probe = (
        "import sys, trace, pytest\n"
        "sys.path.insert(0, 'src')\n"
        "tracer = trace.Trace(count=1, trace=0)\n"
        "tracer.runfunc(lambda: pytest.main(['tests', '-q', '-p', 'no:cacheprovider']))\n"
        "hits = {line for (name, line) in tracer.results().counts if name.endswith('audit.py')}\n"
        "source = open('src/refunds/audit.py').read().splitlines()\n"
        "code = [n for n, text in enumerate(source, 1) if text.strip() and not text.strip().startswith('#')]\n"
        "print(f'{len(hits & set(code))}/{len(code)}')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=tree,
        capture_output=True,
        text=True,
    )
    for line in reversed(proc.stdout.splitlines()):
        if re.fullmatch(r"\d+/\d+", line.strip()):
            return line.strip()
    return "?"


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


def evaluate(tree: Path, rule: Rule) -> dict:
    """Run the gate on the patched sources and return its decision plus evidence."""
    report = Engine(rules=[rule]).scan(tree / "src")

    # "Sites needed" is a property of the patch's *shape*, not of how much of it
    # is already guarded: three copies need three guards even before any of them
    # exists. Re-scanning with the guard neutralised turns every guardable site
    # into a finding, which is exactly that count. The gate itself only ever
    # reports the outstanding ones, because those are what a reviewer must fix.
    structural = Engine(rules=[replace(rule, guards=("__unguarded__",))]).scan(tree / "src")

    findings = report.sorted_findings()
    return {
        "gate": not findings,
        "findings": len(findings),
        "outstanding": len(report.fix_sites()),
        "sites_needed": len(structural.fix_sites()),
        "rules": sorted({f.rule_id for f in findings}),
        "sites": report.fix_sites(),
        "paths": sorted({f.path for f in findings}),
    }


# -- narration ------------------------------------------------------------- #


def main() -> int:
    if shutil.which("git") is None:
        print("ERROR: git is required to apply the demo patches.", file=sys.stderr)
        return 2

    mismatches: list[str] = []
    rule = load_rules(RULES)[0]

    print("=" * 80)
    print("Green CI Lies - demo reproduction")
    print("=" * 80)
    print("project : demo/project (a refund service with three entry points)")
    print(f"rule    : demo/rules/audit_log_refund.yaml ({rule.id})")
    print("patches : demo/patches/*.patch, applied to a throwaway copy")
    print("nothing in the working tree is modified by this script.")

    with tempfile.TemporaryDirectory(prefix="greenci-demo-") as tmp:
        workdir = Path(tmp)
        rows: list[dict] = []

        for index, expectation in enumerate(EXPECTATIONS):
            tree = stage(expectation.patches, workdir / str(index))
            ci_green, ci_summary = run_project_tests(tree)
            gate = evaluate(tree, rule)
            entries = {name: run_entry_point_test(tree, name) for name in ENTRY_POINTS}
            guard_on, _ = observe_coverage(tree)
            line_cov = guard_line_coverage(tree)
            rows.append(
                {
                    "expectation": expectation,
                    "ci": ci_green,
                    "ci_summary": ci_summary,
                    "gate": gate["gate"],
                    "findings": gate["findings"],
                    "outstanding": gate["outstanding"],
                    "sites_needed": gate["sites_needed"],
                    "rules": gate["rules"],
                    "sites": gate["sites"],
                    "paths": gate["paths"],
                    "entries": entries,
                    "guard_on": guard_on,
                    "line_cov": line_cov,
                }
            )

    print("\n[1] Today's CI is green for every patch")
    print("-" * 80)
    for row in rows:
        status = "PASS" if row["ci"] else "FAIL"
        print(f"  {row['expectation'].name:<44} {status:<6} {row['ci_summary']}")
    print(
        "\n  A green test suite cannot choose between these patches. That is the\n"
        "  'green CI lie': the tests encode the behaviour the business already\n"
        "  agreed on, not the policy tomorrow's requirement adds."
    )

    print("\n[2] The experiment: the same tests, one entry point at a time")
    print("-" * 80)
    print(f"  {'patch':<44} {'portal':<8} {'api':<8} {'batch'}")
    for row in rows:
        marks = [("PASS" if row["entries"][name] else "FAIL") for name in ENTRY_POINTS]
        print(f"  {row['expectation'].name:<44} {marks[0]:<8} {marks[1]:<8} {marks[2]}")
    print(
        "\n  Patch B is the interesting row: its single edit made the portal safe,\n"
        "  and the API and batch still move money for anyone. Nothing in the CI\n"
        "  output above says so."
    )

    print("\n[3] What SonarQube would tell you, and what it would not")
    print("-" * 80)
    print(f"  {'patch':<44} {'audit.py cov':<16} {'guard ran on'}")
    for row in rows:
        on = ", ".join(row["guard_on"]) or "no path"
        print(f"  {row['expectation'].name:<44} {row['line_cov']:<16} {on}")
    print(
        "\n  Line coverage of the guard module is identical for Patch A and Patch B,\n"
        "  because the portal alone executes every line of it. A coverage gate sees\n"
        "  no difference. The right-hand column is the evidence coverage cannot give\n"
        "  you: on Patch B the guard runs for one entry point out of three."
    )

    print("\n[4] The gate decision")
    print("-" * 80)
    print(
        f"  {'patch':<44} {'gate':<8} {'findings':<10} "
        f"{'sites needed':<14} {'still open'}"
    )
    for row in rows:
        gate = "PASS" if row["gate"] else "FAIL"
        print(
            f"  {row['expectation'].name:<44} {gate:<8} "
            f"{row['findings']:<10} {row['sites_needed']:<14} {row['outstanding']}"
        )
    print(
        "\n  'sites needed' is the shape of the patch (1 shared path vs 3 copies).\n"
        "  'still open' is what is left to guard in this patch -- the number the\n"
        "  gate reports and a reviewer acts on."
    )

    print("\n[5] Evidence per patch")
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

    print("\n[6] Verify any single patch yourself")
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
        if row["sites_needed"] != expectation.sites_needed:
            mismatches.append(
                f"{expectation.name}: {row['sites_needed']} sites needed "
                f"!= expected {expectation.sites_needed}"
            )
        if row["outstanding"] != expectation.outstanding:
            mismatches.append(
                f"{expectation.name}: {row['outstanding']} still open "
                f"!= expected {expectation.outstanding}"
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
