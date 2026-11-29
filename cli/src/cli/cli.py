"""Command-line surface for greenci.

Exit codes are stable API:

* ``0`` - no finding at or above the ``--fail-on`` severity.
* ``1`` - at least one finding at or above ``--fail-on``.
* ``2`` - usage / configuration / internal error (never "code is clean").

``--format json`` emits a self-describing document with the engine version,
rules digest and file manifest, so a reviewer can reproduce the decision.

This module is also where the decision is *composed*: with ``--external`` the
engine's verdict and a third-party scanner's are combined into a single
``greenci.combined/1`` document. Composition lives here because the exit code
does -- the engine stays unaware that other tools exist, and an external finding
can only ever add a failure, never clear one.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from core import ENGINE_NAME, ENGINE_VERSION, __version__, report_to_json
from core.engine import Engine
from core.findings import Finding, Report
from core.rules import RULES_DIR, Rule, RuleError, load_rules, ruleset_digest

from .external import (
    SUPPORTED_TOOLS,
    ExternalRun,
    ExternalToolError,
    build_combined_document,
    load_adapter,
    parse_version_pins,
    render_combined_json,
)

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_ERROR = 2

_SEVERITY_ICON = {"error": "ERROR", "warning": "WARN ", "info": "INFO "}


def _non_negative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return parsed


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
            "  greenci lint --path src/ --external semgrep --external-config ext-rules/\n"
            "  greenci lint --path src/ --external semgrep --external-config ext-rules/ \\\n"
            "      --expect-external-version semgrep==1.187.0\n"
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
    lint.add_argument("--max-findings", type=_non_negative_int, default=0, metavar="N", help="truncate listing after N findings (0 = all); the exit code is unaffected")
    lint.add_argument(
        "--external",
        action="append",
        default=[],
        choices=SUPPORTED_TOOLS,
        metavar="TOOL",
        help=f"also run an external scanner and merge its findings (repeatable; choices: {', '.join(SUPPORTED_TOOLS)})",
    )
    lint.add_argument(
        "--external-config",
        action="append",
        default=[],
        type=Path,
        metavar="PATH",
        help="rule set for the external tool (repeatable; separate from --rules)",
    )
    lint.add_argument(
        "--expect-external-version",
        action="append",
        default=[],
        metavar="TOOL==VERSION",
        help="fail with exit 2 if a tool's version differs (repeatable); how CI pins determinism",
    )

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
    """Render the shared ``greenci.report/1`` document.

    The serialiser lives in ``core`` so the REST wrapper returns the identical
    document instead of a second implementation of the same schema.
    """
    return report_to_json(report)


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


def _run_external(args: argparse.Namespace) -> list[ExternalRun]:
    """Run every requested external scanner, or raise :class:`ExternalToolError`.

    Every failure mode -- absent tool, timeout, garbage payload, unknown exit
    code, version mismatch -- ends here as an exception, which ``cmd_lint`` turns
    into exit ``2``. A scanner that did not run is a blind spot, and a blind spot
    is never a pass.
    """
    if not args.external:
        return []

    if not args.external_config:
        # Falling back to a registry would mean "whatever it holds today", which
        # is the opposite of a reproducible decision.
        raise ExternalToolError(
            "--external needs at least one --external-config PATH; refusing to "
            "fall back to a remote rule registry whose contents change without "
            "notice."
        )

    pins = parse_version_pins(args.expect_external_version)
    runs: list[ExternalRun] = []
    for tool in args.external:
        adapter = load_adapter(tool)
        # Each adapter owns its own path type; the composition layer only needs
        # to hand it a working directory and the target it will be scanned from.
        paths = adapter.paths(
            binary=tool,
            cwd=Path(args.path).resolve(),
            target=".",
        )
        tool_version = adapter.cached_version(tool)
        pinned = pins.get(tool)
        if pinned is not None and pinned != tool_version:
            raise ExternalToolError(
                f"{tool} version mismatch: expected {pinned!r} from "
                f"--expect-external-version, found {tool_version!r}. Two "
                f"different tool versions can produce two different decisions."
            )
        runs.append(
            adapter.run(
                args.external_config,
                paths,
                version=tool_version,
                # ``None`` when no pin was requested -- distinct from ``False``,
                # which would claim a check ran and failed.
                version_pin_ok=True if pinned is not None else None,
            )
        )
    return runs


def _render_external_text(runs: list[ExternalRun], decided_by: list[str]) -> str:
    """The ``external`` section appended to text output.

    It always prints, even with zero findings: "the scanner ran and found
    nothing" has to be distinguishable from "the scanner never ran", and an empty
    section is the only way to show that.
    """
    findings = sorted(
        (finding for run in runs for finding in run.findings),
        key=lambda f: f.sort_key,
    )
    lines = ["", "external:", ""]
    for run in runs:
        # Three states, not two: verified, mismatched, and never checked. Printing
        # nothing for "never checked" would read as "verified".
        if run.version_pin_ok is None:
            pin = "  (version not pinned)"
        elif run.version_pin_ok:
            pin = "  (version pinned)"
        else:
            pin = "  (version pin MISMATCH)"
        lines.append(
            f"  {run.tool} {run.tool_version} | payload {run.digest} | "
            f"{len(run.findings)} finding(s){pin}"
        )
        lines.append(f"  command: {' '.join(run.command)}")

    if not findings:
        lines.append("")
        lines.append("  no external findings")
    else:
        lines.append("")
        for index, finding in enumerate(findings, start=1):
            lines.append(
                f"  [{index}/{len(findings)}] {_SEVERITY_ICON.get(finding.severity, finding.severity.upper())} "
                f"{finding.rule_id}  {finding.path}:{finding.line}"
            )
            lines.append(f"        {finding.message}")
            for detail in finding.detail:
                lines.append(f"        {detail}")

    lines.append("")
    lines.append(
        "  evidence: external only - no trace, no fix site. This scanner has no "
        "call graph, so it cannot say which entry points reach the code."
    )
    lines.append(f"  decided by: {', '.join(decided_by) if decided_by else 'nothing'}")
    return "\n".join(lines)


def _render_sarif_with_external(report: Report, runs: list[ExternalRun]) -> str:
    """Merge external findings into the same SARIF run.

    SARIF is what gets uploaded to code scanning, so a reviewer must see both
    sources there. There is still one driver; external rules are listed beside the
    engine's, and every external result is marked ``evidence: external``.
    """
    payload = json.loads(render_sarif(report))
    run = payload["runs"][0]
    results = run["results"]

    for external in sorted(
        (finding for r in runs for finding in r.findings),
        key=lambda f: f.sort_key,
    ):
        results.append(
            {
                "ruleId": external.rule_id,
                "level": {"error": "error", "warning": "warning", "info": "note"}.get(
                    external.severity, "error"
                ),
                "message": {"text": external.message},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": external.path},
                            "region": {"startLine": max(1, external.line)},
                        }
                    }
                ],
                "properties": {
                    # The marker that keeps an external finding from being read
                    # as if it had reachability evidence.
                    "evidence": "external",
                    "tool_version": external.tool_version,
                    "tool": external.tool,
                },
            }
        )

    existing = {rule["id"] for rule in run["tool"]["driver"]["rules"]}
    for external in sorted(
        (f for r in runs for f in r.findings), key=lambda f: f.sort_key
    ):
        if external.rule_id not in existing:
            run["tool"]["driver"]["rules"].append(
                {"id": external.rule_id, "name": external.rule_id}
            )
            existing.add(external.rule_id)

    return json.dumps(payload, indent=2, sort_keys=True)


def cmd_lint(args: argparse.Namespace) -> int:
    rules = _load(args.rules)
    engine = Engine(rules=rules)
    report = engine.scan(
        args.path,
        include=args.include,
        exclude=args.exclude,
        entry_points=args.entry_point,
    )

    engine_failed = report.failed(args.fail_on)
    engine_exit = EXIT_FINDINGS if engine_failed else EXIT_OK

    try:
        runs = _run_external(args)
    except ExternalToolError as exc:
        # Exit 2, never 1 or 0: the gate could not reach a decision, which is a
        # different statement from "the code is clean".
        print(f"greenci: external scanner error: {exc}", file=sys.stderr)
        return EXIT_ERROR

    if not runs:
        # Compatibility guarantee: without --external the output is byte-identical
        # to what this command produced before the option existed.
        if args.format == "json":
            output = render_json(report)
        elif args.format == "sarif":
            output = render_sarif(report)
        else:
            output = render_text(report, max_findings=args.max_findings, quiet=args.quiet)
        _emit(output, args)
        return engine_exit

    external_failed = any(
        run.failed(args.fail_on) for run in runs
    )
    decided_by = sorted(
        name
        for name, failed in (("engine", engine_failed), ("external", external_failed))
        if failed
    )
    exit_code = EXIT_FINDINGS if decided_by else EXIT_OK

    combined = build_combined_document(
        json.loads(render_json(report)),
        runs,
        fail_on=args.fail_on,
        engine_failed=engine_failed,
        exit_code=exit_code,
    )

    if args.format == "json":
        output = render_combined_json(combined)
    elif args.format == "sarif":
        output = _render_sarif_with_external(report, runs)
    else:
        output = render_text(report, max_findings=args.max_findings, quiet=args.quiet)
        output += "\n" + _render_external_text(runs, decided_by)

    _emit(output, args)
    return exit_code


def _emit(output: str, args: argparse.Namespace) -> None:
    """Write the report, to a file or stdout."""
    if not output:
        return
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(output + "\n", encoding="utf-8")
        if not args.quiet:
            print(f"report written to {args.output}", file=sys.stderr)
    else:
        print(output)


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
    except ExternalToolError as exc:
        # Backstop: cmd_lint already reports these itself, so reaching here means
        # a path we did not anticipate. Still exit 2 -- never 0 or 1.
        print(f"greenci: external scanner error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except FileNotFoundError as exc:
        print(f"greenci: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except OSError as exc:
        print(f"greenci: I/O error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
