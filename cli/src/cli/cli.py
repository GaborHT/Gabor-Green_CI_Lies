"""Command-line surface for greenci.

Exit codes are stable API:

* ``0`` - no finding at or above the ``--fail-on`` severity.
* ``1`` - at least one finding at or above ``--fail-on``.
* ``2`` - usage / configuration / internal error (never "code is clean").

``--format json`` emits a self-describing document with the engine version,
rules digest and file manifest, so a reviewer can reproduce the decision.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from core import ENGINE_NAME, ENGINE_VERSION, __version__
from core.engine import Engine
from core.findings import Finding, Report
from core.rules import RULES_DIR, Rule, RuleError, load_rules, ruleset_digest

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_ERROR = 2

_SEVERITY_ICON = {"error": "ERROR", "warning": "WARN ", "info": "INFO "}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="greenci",
        description=(
            "Deterministic quality gate for AI-generated code. "
            "Same code + same rules + same engine version = same decision."
        ),
        epilog=(
            "examples:\n"
            "  greenci lint --path src/\n"
            "  greenci lint --path src/ --format json --output report.json\n"
            "  greenci lint --path src/ --fail-on warning\n"
            "  greenci explain --rule S001_SHIPPING_LABEL --path src/\n"
            "  greenci list-rules\n"
            "  greenci version\n\n"
            "exit codes: 0 clean, 1 findings, 2 error"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    lint = sub.add_parser("lint", help="scan a source tree and fail on rule violations")
    lint.add_argument("--path", required=True, type=Path, help="file or directory to scan")
    lint.add_argument("--rules", type=Path, default=None, help=f"rule directory (default: {RULES_DIR})")
    lint.add_argument("--include", action="append", default=[], metavar="PREFIX", help="only scan paths with this prefix (repeatable)")
    lint.add_argument("--exclude", action="append", default=[], metavar="NAME", help="skip directories with this name (repeatable)")
    lint.add_argument("--entry-point", action="append", default=[], metavar="GLOB", help="treat matching functions as entry points (repeatable)")
    lint.add_argument("--fail-on", choices=("info", "warning", "error"), default="error", help="minimum severity that fails the run (default: error)")
    lint.add_argument("--format", choices=("text", "json", "sarif"), default="text", help="output format (default: text)")
    lint.add_argument("--output", type=Path, default=None, help="write the report to a file instead of stdout")
    lint.add_argument("--quiet", action="store_true", help="print nothing on success; findings are still reported")
    lint.add_argument("--max-findings", type=int, default=0, metavar="N", help="truncate listing after N findings (0 = all); the exit code is unaffected")

    explain = sub.add_parser("explain", help="show one rule and every finding it produced")
    explain.add_argument("--rule", required=True, help="rule id, e.g. S001_SHIPPING_LABEL")
    explain.add_argument("--path", required=True, type=Path, help="file or directory to scan")
    explain.add_argument("--rules", type=Path, default=None, help="rule directory")
    explain.add_argument("--entry-point", action="append", default=[], metavar="GLOB", help="treat matching functions as entry points (repeatable)")

    list_rules = sub.add_parser("list-rules", help="print all rule ids, descriptions and languages")
    list_rules.add_argument("--rules", type=Path, default=None, help="rule directory")
    list_rules.add_argument("--format", choices=("text", "json"), default="text", help="output format (default: text)")

    sub.add_parser("version", help="print CLI, engine and rule-set versions")

    # ``greenci help`` mirrors ``greenci --help``; the brief lists both.
    sub.add_parser("help", help="show full help with options and examples")

    return parser


# --------------------------------------------------------------------------- #
# Report rendering
# --------------------------------------------------------------------------- #


def _finding_block(finding: Finding, index: int, total: int) -> list[str]:
    lines = [
        f"[{index}/{total}] {_SEVERITY_ICON.get(finding.severity, finding.severity.upper())} "
        f"{finding.rule_id}  {finding.location()}  ({finding.language}, {finding.confidence})",
        f"        {finding.message}",
    ]
    if finding.unit:
        lines.append(f"        unit: {finding.unit}()")
    if finding.trace:
        lines.append("        trace:")
        for hop in finding.trace:
            lines.append(f"          - {hop}")
    if finding.fix_site:
        lines.append(f"        fix site: {finding.fix_site}")
    if finding.snippet:
        lines.append("        code:")
        for snippet_line in finding.snippet:
            lines.append(f"          | {snippet_line}")
    if finding.remediation:
        lines.append(f"        fix: {finding.remediation}")
    return lines


def render_text(report: Report, *, max_findings: int = 0, quiet: bool = False) -> str:
    findings = report.sorted_findings()
    if not findings and quiet:
        return ""

    lines: list[str] = []
    shown = findings if not max_findings else findings[:max_findings]
    if shown:
        lines.append("")
        for index, finding in enumerate(shown, start=1):
            lines.extend(_finding_block(finding, index, len(findings)))
            lines.append("")
        if max_findings and len(findings) > max_findings:
            lines.append(f"... {len(findings) - max_findings} more finding(s) not shown")
            lines.append("")

    counts = report.severity_counts()
    meta = report.meta
    status = "PASS" if not report.failed("info") and not counts["error"] else "FAIL"
    fix_sites = report.fix_sites()
    if fix_sites:
        # The metric that separates "one guard in the core" from "three copies".
        status += f" ({len(fix_sites)} distinct fix site(s) required)"

    if meta:
        lines.append(
            f"greenci {meta.greenci_version} | engine {meta.engine_name} {meta.engine_version} "
            f"| rules {meta.rules_digest} ({len(meta.rule_ids)} rules)"
        )
        lines.append(
            f"scanned {len(meta.files_scanned)} file(s), {meta.units_analyzed} unit(s)"
            + (f", skipped {len(meta.files_skipped)} unreadable file(s)" if meta.files_skipped else "")
            + (f", {len(meta.parse_errors)} parse error(s)" if meta.parse_errors else "")
        )
        for error in meta.parse_errors:
            lines.append(f"  ! parse error: {error}")

    lines.append(
        f"result: {status} - {counts['error']} error(s), {counts['warning']} warning(s), {counts['info']} info"
    )
    return "\n".join(lines).strip("\n")


def render_json(report: Report) -> str:
    meta = report.meta
    payload = {
        "schema": "greenci.report/1",
        "tool": {
            "name": "greenci",
            "version": meta.greenci_version if meta else __version__,
            "engine": ENGINE_NAME,
            "engine_version": meta.engine_version if meta else ENGINE_VERSION,
        },
        "reproducibility": {
            "rules_digest": meta.rules_digest if meta else "",
            "rule_ids": list(meta.rule_ids) if meta else [],
            "files_scanned": list(meta.files_scanned) if meta else [],
            "files_skipped": list(meta.files_skipped) if meta else [],
            "parse_errors": list(meta.parse_errors) if meta else [],
            "units_analyzed": meta.units_analyzed if meta else 0,
            "note": (
                "Re-run with the same source tree, rule set and greenci version to "
                "obtain an identical findings list."
            ),
        },
        "summary": {
            "failed": report.failed("info") or bool(report.severity_counts()["error"]),
            "counts": report.severity_counts(),
            "fix_sites": report.fix_sites(),
        },
        "findings": [
            {
                "rule_id": f.rule_id,
                "severity": f.severity,
                "message": f.message,
                "path": f.path,
                "line": f.line,
                "unit": f.unit,
                "language": f.language,
                "confidence": f.confidence,
                "trace": list(f.trace),
                "snippet": list(f.snippet),
                "remediation": f.remediation,
                "fix_site": f.fix_site,
            }
            for f in report.sorted_findings()
        ],
    }
    return json.dumps(payload, indent=2, sort_keys=True)


def render_sarif(report: Report) -> str:
    """Minimal SARIF 2.1.0 so findings also appear in a code-scanning UI."""
    findings = report.sorted_findings()
    results = []
    for finding in findings:
        results.append(
            {
                "ruleId": finding.rule_id,
                "level": {"error": "error", "warning": "warning", "info": "note"}.get(
                    finding.severity, "error"
                ),
                "message": {"text": finding.message},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": finding.path.replace("\\", "/")},
                            "region": {"startLine": max(1, finding.line)},
                        }
                    }
                ],
                "properties": {
                    "unit": finding.unit,
                    "confidence": finding.confidence,
                    "trace": list(finding.trace),
                },
            }
        )
    rule_ids = sorted({f.rule_id for f in findings}) or (list(report.meta.rule_ids) if report.meta else [])
    payload = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "greenci",
                        "version": report.meta.greenci_version if report.meta else __version__,
                        "informationUri": "https://example.invalid/greenci",
                        "rules": [{"id": rid, "name": rid} for rid in rule_ids],
                    }
                },
                "columnKind": "utf16CodeUnits",
                "results": results,
            }
        ],
    }
    return json.dumps(payload, indent=2, sort_keys=True)


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #


def _load(rules: Path | None) -> list[Rule]:
    return load_rules(rules)


def cmd_lint(args: argparse.Namespace) -> int:
    rules = _load(args.rules)
    engine = Engine(rules=rules)
    report = engine.scan(
        args.path,
        include=args.include,
        exclude=args.exclude,
        entry_points=args.entry_point,
    )

    if args.format == "json":
        output = render_json(report)
    elif args.format == "sarif":
        output = render_sarif(report)
    else:
        output = render_text(report, max_findings=args.max_findings, quiet=args.quiet)

    if output:
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(output + "\n", encoding="utf-8")
            if not args.quiet:
                print(f"report written to {args.output}", file=sys.stderr)
        else:
            print(output)

    return EXIT_FINDINGS if report.failed(args.fail_on) else EXIT_OK


def cmd_explain(args: argparse.Namespace) -> int:
    rules = _load(args.rules)
    matching = [rule for rule in rules if rule.id == args.rule]
    if not matching:
        available = ", ".join(r.id for r in rules)
        print(f"error: unknown rule {args.rule!r}. available: {available}", file=sys.stderr)
        return EXIT_ERROR
    rule = matching[0]

    report = Engine(rules=[rule]).scan(args.path, entry_points=args.entry_point)
    findings = report.sorted_findings()

    print(f"{rule.id} - {rule.title}")
    print(f"  kind:        {rule.kind}")
    print(f"  severity:    {rule.severity}")
    print(f"  languages:   {', '.join(rule.languages)}")
    print(f"  target:      {', '.join(rule.target) or '-'}")
    print(f"  guards:      {', '.join(rule.guards) or '-'}")
    print(f"  max_depth:   {rule.max_depth}")
    print(f"  source file: {rule.source_file}")
    print(f"  message:     {rule.message}")
    if rule.remediation:
        print(f"  remediation: {rule.remediation}")
    if rule.evidence_hint:
        print(f"  evidence:    {rule.evidence_hint}")
    print()
    print(f"findings: {len(findings)}")
    if findings:
        print()
        for index, finding in enumerate(findings, start=1):
            print("\n".join(_finding_block(finding, index, len(findings))))
            print()
        reproduce = f"greenci lint --path {args.path}"
        if args.entry_point:
            reproduce += " " + " ".join(f"--entry-point {ep}" for ep in args.entry_point)
        print(f"reproduce: {reproduce}")
    return EXIT_FINDINGS if findings else EXIT_OK


def cmd_list_rules(args: argparse.Namespace) -> int:
    rules = _load(args.rules)
    rules = sorted(rules, key=lambda r: r.id)
    if args.format == "json":
        payload = {
            "rules_digest": ruleset_digest(rules),
            "rules": [
                {
                    "id": rule.id,
                    "title": rule.title,
                    "kind": rule.kind,
                    "severity": rule.severity,
                    "languages": list(rule.languages),
                    "message": rule.message,
                    "source_file": rule.source_file,
                }
                for rule in rules
            ],
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
        return EXIT_OK

    id_width = max(len(r.id) for r in rules)
    kind_width = max(len(r.kind) for r in rules)
    print(f"{'ID'.ljust(id_width)}  {'KIND'.ljust(kind_width)}  SEVERITY  LANGUAGES  TITLE")
    print(f"{'-' * id_width}  {'-' * kind_width}  --------  ---------  -----")
    for rule in rules:
        print(
            f"{rule.id.ljust(id_width)}  {rule.kind.ljust(kind_width)}  "
            f"{rule.severity.ljust(8)}  {','.join(rule.languages):<9}  {rule.title}"
        )
    print()
    print(f"{len(rules)} rule(s), digest {ruleset_digest(rules)}")
    return EXIT_OK


def cmd_version(args: argparse.Namespace) -> int:
    print(f"greenci {__version__}")
    print(f"engine  {ENGINE_NAME} {ENGINE_VERSION}")
    try:
        rules = load_rules()
    except RuleError as exc:
        print(f"rules   unavailable: {exc}")
        return EXIT_ERROR
    print(f"rules   {len(rules)} rule(s), digest {ruleset_digest(rules)}")
    return EXIT_OK


HANDLERS = {
    "lint": cmd_lint,
    "explain": cmd_explain,
    "list-rules": cmd_list_rules,
    "version": cmd_version,
}


def cmd_help(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    parser.print_help()
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return EXIT_ERROR

    if args.command == "help":
        return cmd_help(args, parser)

    handler = HANDLERS[args.command]
    try:
        return handler(args)
    except RuleError as exc:
        print(f"greenci: rule error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except FileNotFoundError as exc:
        print(f"greenci: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except OSError as exc:
        print(f"greenci: I/O error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
