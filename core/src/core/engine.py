"""The deterministic analysis engine.

Pipeline (no I/O beyond reading source files, no network, no subprocess):

1. Discover source files (sorted, so the order never varies).
2. Extract function units and call sites.
3. Build a name-indexed call graph.
4. Evaluate each rule and emit findings with an ordered trace.

The engine is intentionally conservative: when it cannot be sure (unparseable
file, ambiguous call), it reports the gap instead of assuming the code is fine.
A gate that guesses "ok" is how green CI lies.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from ._meta import ENGINE_NAME, ENGINE_VERSION, __version__
from .findings import Finding, Report, ScanMeta
from .languages import (
    CallSite,
    Unit,
    decode,
    extract,
    iter_source_files,
    language_of,
    language_of_text,
)
from .rules import Rule, RuleError, load_rules, ruleset_digest

#: Safety caps. They are constants, not configuration, so two runs always agree.
MAX_PATHS_PER_SITE = 24
SNIPPET_CONTEXT = 2

#: Comment syntax per language. Kept language-aware on purpose: a single regex
#: that accepts every comment prefix would swallow string literals. ``--path``
#: inside a Python call is not a comment, and ``#`` inside a Java annotation is
#: not either. Note the absence of ``re.DOTALL`` - ``.`` must never cross a
#: newline, or one ``#`` erases the remainder of the function.
_COMMENT_PATTERNS = {
    "python": re.compile(r"#[^\n]*"),
    "php": re.compile(r"//[^\n]*|#[^\n]*|/\*[\s\S]*?\*/"),
    "java": re.compile(r"//[^\n]*|/\*[\s\S]*?\*/"),
    "typescript": re.compile(r"//[^\n]*|/\*[\s\S]*?\*/"),
    "javascript": re.compile(r"//[^\n]*|/\*[\s\S]*?\*/"),
}
_DEFAULT_COMMENT_RE = re.compile(r"//[^\n]*|/\*[\s\S]*?\*/")

#: What one identifier in a marker may stand for in the source.
#:
#: ``\w+`` alone is not enough: the marker ``status = "refunded"`` describes the
#: same action whether the code writes ``status``, ``payment.status`` or
#: ``payment["status"]``. A bare ``\w+`` matched the first two and missed the
#: subscript, so a generic marker silently under-reported - a false negative,
#: the one failure mode a gate must not have. The suffix is bounded (``{0,4}``)
#: so matching stays linear, and it may not cross a newline.
_IDENTIFIER_IN_MARKER = r"\w+(?:\s*(?:\.\s*\w+|\[\s*(?:\"[^\"\n]*\"|'[^'\n]*'|\w+)\s*\])){0,4}"


def _strip_comments(source: str, language: str) -> str:
    """Remove comments using ``language``'s syntax, leaving literals intact."""
    pattern = _COMMENT_PATTERNS.get(language, _DEFAULT_COMMENT_RE)
    return pattern.sub("", source)


def _marker_pattern(marker: str) -> re.Pattern[str]:
    """Compile an action marker into a receiver-agnostic regex.

    Markers are written as they appear in one sample file
    (``order["status"] = "dispatched"``), but the same action shows up with a
    different variable name in a loop (``o["status"] = "dispatched"``) or on
    another object (``this.status = DISPATCHED``). Matching the literal text
    would silently under-report - a false negative in a gate is worse than a
    false positive, because the gate is what is supposed to catch the lie.

    So identifiers outside string literals become ``_IDENTIFIER_IN_MARKER`` (an
    identifier plus an optional accessor suffix) and runs of whitespace become
    ``\\s*``. Literals are preserved exactly, so ``"dispatched"`` still has to be
    the actual value.
    """
    parts: list[str] = []
    index = 0
    length = len(marker)
    while index < length:
        char = marker[index]
        if char in "\"'":
            end = marker.find(char, index + 1)
            if end < 0:
                end = length - 1
            parts.append(re.escape(marker[index : end + 1]))
            index = end + 1
        elif char.isalnum() or char == "_":
            end = index
            while end < length and (marker[end].isalnum() or marker[end] == "_"):
                end += 1
            parts.append(_IDENTIFIER_IN_MARKER)
            index = end
        elif char.isspace():
            while index < length and marker[index].isspace():
                index += 1
            parts.append(r"\s*")
        else:
            parts.append(re.escape(char))
            index += 1
    return re.compile("".join(parts))


def _marker_offsets(source: str, markers: Sequence[str]) -> list[int]:
    """Offsets at which any action marker matches in ``source``."""
    offsets: list[int] = []
    for marker in markers:
        match = _marker_pattern(marker).search(source)
        if match is not None:
            offsets.append(match.start())
    return offsets


@dataclass(frozen=True)
class PathHop:
    unit: Unit
    call: CallSite | None


class CallGraph:
    """Name-indexed call graph over the extracted units.

    Calls are resolved to *concrete* units rather than to bare names. With only
    a name index, two files that each define ``dispatch`` share a single node, so
    a guard in one file appears to protect the other. That false union was the
    source of a real false positive; resolution now scores candidates by module
    affinity and breaks ties deterministically by file path.
    """

    def __init__(self, units: Sequence[Unit]) -> None:
        self.units = list(units)
        self.by_qualname: dict[str, Unit] = {}
        self.by_name: dict[str, list[Unit]] = defaultdict(list)
        for unit in self.units:
            self.by_qualname.setdefault(f"{unit.rel_path}::{unit.qualname}", unit)
            self.by_name[unit.name].append(unit)

        # concrete edge: caller unit key -> list of callee units
        self.edges: dict[str, list[Unit]] = defaultdict(list)
        # callee unit key -> units that call it
        self.callers: dict[str, list[Unit]] = defaultdict(list)

        for unit in self.units:
            seen: set[str] = set()
            for call in unit.calls:
                for callee in self._resolve_call(unit, call):
                    callee_key = self.key(callee)
                    if callee_key in seen or callee_key == self.key(unit):
                        continue
                    seen.add(callee_key)
                    self.edges[self.key(unit)].append(callee)
                    self.callers[callee_key].append(unit)

        self.entry_points = self._find_entry_points()

    @staticmethod
    def key(unit: Unit) -> str:
        return f"{unit.rel_path}::{unit.qualname}"

    def _resolve_call(self, caller: Unit, call: CallSite) -> list[Unit]:
        """Map a call site to the units it can actually reach.

        Scoring, highest first:

        1. the callee is defined in the caller's own file (local definition),
        2. the callee's module equals or is a suffix of the called dotted path
           (``core.dispatch.dispatch`` from ``module=core.dispatch``),
        3. the called dotted path contains the callee's module,
        4. no signal at all -> every same-named unit (conservative fallback).

        Ties are broken by ``(rel_path, start_line)`` so the graph is identical
        on every run and on every machine.
        """
        simple = call.dotted.split(".")[-1]
        candidates = self.by_name.get(simple, [])
        if not candidates:
            return []

        caller_module = caller.module
        scored: list[tuple[int, tuple, Unit]] = []
        for candidate in candidates:
            score = 0
            if candidate.rel_path == caller.rel_path:
                score = 100
            elif candidate.module and candidate.module == caller_module:
                score = 80
            elif candidate.module and call.dotted.startswith(candidate.module + "."):
                score = 60
            elif candidate.module and f".{candidate.module}." in f".{call.dotted}.":
                score = 40
            elif "." not in call.dotted:
                # Bare call resolved by name: keep it, lowest priority.
                score = 10
            if score:
                scored.append((score, (candidate.rel_path, candidate.start_line), candidate))

        if not scored:
            return []

        best = max(score for score, _, _ in scored)
        top = [c for score, _, c in sorted(scored, key=lambda s: (-s[0], s[1])) if score == best]
        return top

    def called_by_anyone(self, unit: Unit) -> bool:
        """True when another unit references ``unit`` (i.e. it is not an entry point)."""
        return bool([u for u in self.callers.get(self.key(unit), ()) if self.key(u) != self.key(unit)])

    def _find_entry_points(self) -> list[Unit]:
        entries: list[Unit] = []
        for unit in self.units:
            callers = [u for u in self.callers.get(self.key(unit), ()) if self.key(u) != self.key(unit)]
            if not callers:
                entries.append(unit)
        entries.sort(key=lambda u: (u.rel_path, u.start_line, u.qualname))
        return entries

    def find_units(self, *patterns: str) -> list[Unit]:
        """Units whose name or qualified name matches any pattern (glob-ish)."""
        wanted = [p.strip() for p in patterns if p and p.strip()]
        if not wanted:
            return []
        found: dict[str, Unit] = {}
        for pattern in wanted:
            candidate = re.compile(_glob_to_regex(pattern))
            for unit in self.units:
                if candidate.fullmatch(unit.name) or candidate.fullmatch(unit.qualname) or candidate.fullmatch(
                    f"{unit.rel_path}::{unit.qualname}"
                ):
                    found[self.key(unit)] = unit
        return sorted(found.values(), key=lambda u: (u.rel_path, u.start_line, u.qualname))

    def paths_to(self, target: Unit, max_depth: int) -> list[list[PathHop]]:
        """All bounded simple paths from an entry point down to ``target``.

        Traversal follows resolved edges, so a same-named function in another
        file is a different node. Results are ordered deterministically and
        capped at :data:`MAX_PATHS_PER_SITE`.
        """
        target_key = self.key(target)
        results: list[list[PathHop]] = []

        for entry in self.entry_points:
            if self.key(entry) == target_key:
                results.append([PathHop(entry, None)])
                continue
            queue: deque[list[PathHop]] = deque([[PathHop(entry, None)]])
            while queue:
                path = queue.popleft()
                if len(path) > max_depth:
                    continue
                current = path[-1].unit
                for nxt in self.edges.get(self.key(current), ()):
                    if self.key(nxt) in {self.key(hop.unit) for hop in path}:
                        continue
                    call = next((c for c in current.calls if c.name == nxt.name), None)
                    new_path = path + [PathHop(nxt, call)]
                    if self.key(nxt) == target_key:
                        results.append(new_path)
                    elif len(new_path) <= max_depth:
                        queue.append(new_path)
                if len(results) >= MAX_PATHS_PER_SITE:
                    break
            if len(results) >= MAX_PATHS_PER_SITE:
                break

        results.sort(key=lambda p: [(h.unit.rel_path, h.unit.start_line) for h in p])
        return results[:MAX_PATHS_PER_SITE]


def _glob_to_regex(pattern: str) -> str:
    out = []
    for char in pattern:
        if char == "*":
            out.append(".*")
        elif char == "?":
            out.append(".")
        else:
            out.append(re.escape(char))
    return "".join(out)


def _normalize_body(unit: Unit) -> str:
    """Comment-free, whitespace-free, name-agnostic body for duplication hashing.

    The declaration signature is stripped first: two copies of the same logic
    differ in their function name and therefore in the ``def``/signature line,
    which is not a difference in behaviour. Ignoring it is what makes a copy
    recognisable as a copy.
    """
    body = _strip_comments(unit.source, unit.language)
    lines = [line for line in body.splitlines() if line.strip()]
    if lines:
        # Drop the declaration line (``def foo(``, ``public Order foo(``).
        head = lines[0]
        stripped = head.strip()
        if (
            stripped.startswith(("def ", "async def ", "function ", "export ", "public ", "private ",
                                 "protected ", "static ", "const ", "let ", "var ", "fun "))
            or re.search(r"\b\w+\s*\([^)]*\)\s*(?::\s*[^{]+)?\{?\s*$", stripped)
        ):
            lines = lines[1:]
    return re.sub(r"\s+", "", "\n".join(lines))


def _fingerprint(unit: Unit) -> tuple[str, int]:
    normalized = _normalize_body(unit)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return digest, normalized.count("{")


def _snippet(unit: Unit, call: CallSite | None) -> tuple[str, ...]:
    lines = unit.source.splitlines()
    if call is None:
        index = 0
    else:
        index = max(0, call.line - unit.start_line)
    low = max(0, index - SNIPPET_CONTEXT)
    high = min(len(lines), index + SNIPPET_CONTEXT + 1)
    return tuple(lines[low:high])


def _trace(path: Sequence[PathHop], extra: str = "") -> tuple[str, ...]:
    hops = []
    last = len(path) - 1
    for index, hop in enumerate(path):
        text = f"{hop.unit.rel_path}:{hop.unit.start_line} {hop.unit.qualname}()"
        # Attach the dispatched operation to the final hop, without repeating
        # the hop's own name when the target *is* the entry point.
        if extra and index == last and extra != f"{hop.unit.qualname}()":
            text += f" -> {extra}"
        hops.append(text)
    return tuple(hops)


#: Names that mark a unit as an external boundary (HTTP handler, job runner).
ENTRY_NAME_HINTS = (
    "route", "handler", "endpoint", "controller", "view", "job", "task",
    "worker", "consumer", "listener", "main", "cli", "command",
)


def _entry_label(unit: Unit) -> str:
    """Human label for which entry surface a path starts from.

    Purely cosmetic, derived from the unit's name and path so it is stable
    across runs. It never affects the decision.
    """
    haystack = f"{unit.rel_path}/{unit.name}".lower()
    for hint in ENTRY_NAME_HINTS:
        if hint in haystack:
            return f"{hint} {unit.name}"
    return unit.name


class Engine:
    def __init__(self, rules: Sequence[Rule] | None = None, rules_dir: Path | None = None) -> None:
        self.rules = list(rules) if rules is not None else load_rules(rules_dir)

    # -- scanning ---------------------------------------------------------- #

    def scan(
        self,
        path: Path,
        *,
        include: Sequence[str] = (),
        exclude: Sequence[str] = (),
        entry_points: Sequence[str] = (),
        overrides: Mapping[str, str] | None = None,
    ) -> Report:
        """Scan ``path`` and return a :class:`Report`.

        ``overrides`` maps a path (absolute, or relative to ``path``) to the
        source text that should be used *instead of* what is on disk. It exists
        so a gate can judge proposed content before it is written: a review that
        only sees committed bytes can only report, never prevent.

        An override for a file that does not exist yet is added to the scan, so
        a brand new file is analysed exactly as it will be after the write.
        """
        root = Path(path).resolve()
        if not root.exists():
            raise FileNotFoundError(f"path not found: {root}")

        override_rel: dict[str, str] = {}
        for raw_path, text in (overrides or {}).items():
            candidate = Path(raw_path)
            if not candidate.is_absolute():
                candidate = root / candidate
            try:
                override_rel[candidate.resolve().relative_to(root).as_posix()] = text
            except ValueError:
                # Outside the scanned root: not part of this graph.
                continue

        default_excludes = ("node_modules", ".git", "__pycache__", "venv", ".venv", "dist", "build")
        files = iter_source_files(root, (*default_excludes, *exclude))

        # Apply overrides to files that are on disk. A brand new file is appended
        # later, from the override map itself.

        units: list[Unit] = []
        scanned: list[str] = []
        skipped: list[str] = []
        parse_errors: list[str] = []
        findings: list[Finding] = []
        considered: list[str] = []

        include_set = [p for p in include if p]

        for file_path in files:
            rel = _rel(file_path, root)
            if include_set and not any(rel.startswith(p) or rel == p for p in include_set):
                continue
            language = language_of(file_path)
            if language is None:
                continue
            text = override_rel.get(rel) or decode(file_path)
            considered.append(rel)
            if text is None:
                skipped.append(rel)
                continue
            try:
                file_units = extract(rel, text, language)
            except (SyntaxError, ValueError) as exc:
                detail = f"{rel}: {type(exc).__name__}: {exc}"
                parse_errors.append(detail)
                # A file the gate cannot read is a blind spot, not a pass. Report
                # it as an error so a violation cannot hide inside a file that
                # happens not to parse.
                findings.append(
                    Finding(
                        rule_id="GATE000_PARSE_ERROR",
                        severity="error",
                        message=(
                            f"Cannot parse {rel}; rules could not be evaluated for "
                            "this file, so it is not evidence of a clean patch."
                        ),
                        path=rel,
                        line=getattr(exc, "lineno", None) or 1,
                        unit="",
                        language=language,
                        confidence="exact",
                        remediation=(
                            "Fix the syntax error, or exclude the file explicitly with "
                            "--exclude if it is generated code."
                        ),
                        trace=(detail,),
                    )
                )
                continue
            scanned.append(rel)
            units.extend(file_units)

        # Files that exist only as an override: the write has not happened yet,
        # but the verdict must already account for them. Treating a new file as
        # absent and judging only what was committed is precisely the blind spot
        # a pre-write gate exists to close.
        disk_rel = {_rel(p, root) for p in files}
        for rel in sorted(override_rel):
            if rel in disk_rel:
                continue
            if include_set and not any(rel.startswith(p) or rel == p for p in include_set):
                continue
            language = language_of_text(rel)
            if language is None:
                continue
            considered.append(rel)
            try:
                file_units = extract(rel, override_rel[rel], language)
            except (SyntaxError, ValueError) as exc:
                detail = f"{rel}: {type(exc).__name__}: {exc}"
                parse_errors.append(detail)
                findings.append(
                    Finding(
                        rule_id="GATE000_PARSE_ERROR",
                        severity="error",
                        message=(
                            f"Cannot parse the proposed version of {rel}; the edit would "
                            "introduce a syntax error, so no rule could be evaluated."
                        ),
                        path=rel,
                        line=getattr(exc, "lineno", None) or 1,
                        unit="",
                        language=language,
                        confidence="exact",
                        remediation="Fix the syntax error before writing this file.",
                        trace=(detail,),
                    )
                )
                continue
            scanned.append(rel)
            units.extend(file_units)

        graph = CallGraph(units)
        if entry_points:
            graph.entry_points = graph.find_units(*entry_points) or graph.entry_points

        for rule in self.rules:
            if rule.kind == "guard_reachability":
                findings.extend(self._check_guard_reachability(rule, graph))
            elif rule.kind == "single_source":
                findings.extend(self._check_single_source(rule, graph))
            elif rule.kind == "forbidden_call":
                findings.extend(self._check_forbidden_call(rule, graph))

        if not considered:
            # Scanning nothing is not the same as finding nothing. Make the
            # distinction explicit so an empty path cannot masquerade as a pass.
            findings.append(
                Finding(
                    rule_id="GATE001_NO_SOURCES",
                    severity="error",
                    message=(
                        "No source files were scanned, so no rule was evaluated. "
                        "Check --path and --include/--exclude."
                    ),
                    path=str(root),
                    line=1,
                    unit="",
                    language="*",
                    confidence="exact",
                    remediation="Point --path at the source tree the patch actually changes.",
                    trace=(f"candidates found: {len(files)}",),
                )
            )

        findings.sort(key=lambda f: f.sort_key)
        meta = ScanMeta(
            engine_name=ENGINE_NAME,
            engine_version=ENGINE_VERSION,
            greenci_version=__version__,
            rules_digest=ruleset_digest(self.rules),
            rule_ids=tuple(sorted(r.id for r in self.rules)),
            files_scanned=tuple(scanned),
            files_skipped=tuple(skipped),
            parse_errors=tuple(parse_errors),
            units_analyzed=len(units),
        )
        return Report(findings=findings, meta=meta)

    # -- rule implementations ---------------------------------------------- #

    def _calls_any(self, unit: Unit, names: Iterable[str]) -> CallSite | None:
        wanted = {n.split(".")[-1] for n in names}
        for call in unit.calls:
            if call.name in wanted:
                return call
        return None

    @staticmethod
    def _first_call(unit: Unit, names: set[str], *, exclude: bool) -> CallSite | None:
        for call in sorted(unit.calls, key=lambda c: c.offset):
            if (call.name in names) is not exclude:
                return call
        return None

    def _guard_before(self, unit: Unit, guard_names: set[str], boundary: int | None) -> CallSite | None:
        """Earliest guard call in ``unit`` that runs before ``boundary``.

        ``boundary`` is the offset of the call that hands control onwards (an
        outgoing call, or the first real work inside the dispatch unit). A guard
        placed *after* that boundary is too late and must not count.
        """
        guard = self._first_call(unit, guard_names, exclude=False)
        if guard is None:
            return None
        if boundary is not None and guard.offset > boundary:
            return None
        return guard

    def _action_offset(self, unit: Unit, markers: Sequence[str], guard_names: set[str]) -> int | None:
        """Offset of the first protected side effect inside ``unit``.

        Resolution order:

        1. The earliest declaration action marker (``order["status"] = ...``).
        2. Else the earliest non-guard call (the work this unit delegates to).

        Returns ``None`` when the unit does nothing detectable, in which case the
        unit is not treated as a dispatch site at all.
        """
        if markers:
            offsets = _marker_offsets(unit.source, markers)
            if offsets:
                return min(offsets)
        call = self._first_call(unit, guard_names, exclude=True)
        return call.offset if call else None

    def _is_action_unit(self, unit: Unit, markers: Sequence[str], guard_names: set[str],
                        graph: CallGraph, target_keys: set[str]) -> bool:
        """True when ``unit`` performs the protected action itself.

        A unit qualifies only if it contains a declared action marker, or it
        hands control to *another dispatch target*. Merely calling some function
        is not enough: ``test_login_flow`` calls ``client.get`` and is named
        nothing like a dispatch, but a loose "calls anything" test would accuse
        every helper on the path. Requiring a marker or a hop to a real target
        keeps the heuristic anchored to the rule's stated evidence.

        ``target_keys`` excludes ``unit`` itself, so a target that calls a
        sibling target is not credited with its own call.
        """
        if _marker_offsets(unit.source, markers):
            return True
        for callee in graph.edges.get(CallGraph.key(unit), ()):
            if CallGraph.key(callee) in target_keys:
                return True
        return False

    def _check_guard_reachability(self, rule: Rule, graph: CallGraph) -> list[Finding]:
        """Every entry point that can dispatch must be guarded on its way there.

        The dispatch action lives inside a target unit (e.g. ``dispatch``).
        A path is protected when either:

        * the target unit runs a guard before its first non-guard call, or
        * some hop on the path runs a guard before handing control onwards.

        Ordering is enforced: a guard called *after* the dispatch does not count.
        This is what separates a real fix from an edit that merely makes the
        test green.

        Targets are collapsed first: a unit that only delegates to another
        target (``portal_dispatch`` -> ``dispatch``) is not checked on its own,
        otherwise a correct shared implementation would be reported once per
        wrapper.
        """
        findings: list[Finding] = []
        guard_names = {g.split(".")[-1] for g in rule.guards}
        markers = tuple(rule.action_markers)
        reported: set[tuple[str, int, str]] = set()

        raw_targets = [t for t in graph.find_units(*rule.target) if rule.applies_to(t.language)]
        target_names = {t.split(".")[-1] for t in rule.target if "*" not in t and "?" not in t}

        # A target must actually perform the action. Wrappers that only forward
        # to another target are collapsed into it so that one shared
        # implementation is reported once, not once per caller.
        raw_keys = {CallGraph.key(t) for t in raw_targets}
        acting = [
            t
            for t in raw_targets
            if self._is_action_unit(t, markers, guard_names, graph, raw_keys - {CallGraph.key(t)})
        ]
        target_units = self._minimal_targets(acting, graph, target_names)
        target_keys = {CallGraph.key(u) for u in target_units}

        for target in target_units:
            boundary = self._action_offset(target, markers, guard_names)
            target_guard = self._guard_before(target, guard_names, boundary)

            # If the unit guards before it acts, every path is protected.
            if target_guard is not None:
                continue

            paths = graph.paths_to(target, rule.max_depth)
            if not paths:
                # No detected entry point reaches the dispatch unit. We cannot
                # prove it is protected, so we say so instead of passing silently.
                key = (target.rel_path, target.start_line, target.qualname)
                if key not in reported:
                    reported.add(key)
                    findings.append(
                        Finding(
                            rule_id=rule.id,
                            severity=rule.severity,
                            message=(
                                f"{rule.message} No entry point reaches {target.qualname}(); "
                                "protection cannot be verified (declare entry points with "
                                "--entry-point)."
                            ),
                            path=target.rel_path,
                            line=target.start_line,
                            unit=target.qualname,
                            language=target.language,
                            confidence=target.confidence,
                            remediation=rule.remediation,
                            trace=_trace([PathHop(target, None)]),
                            snippet=_snippet(target, None),
                            fix_site=f"{target.rel_path}:{target.start_line} {target.qualname}()",
                        )
                    )
                continue

            for path in paths:
                if self._path_is_guarded(path, guard_names, markers):
                    continue

                entry = path[0].unit
                key = (target.rel_path, target.start_line, CallGraph.key(entry))
                if key in reported:
                    continue
                reported.add(key)

                # Point the reviewer at the entry point: that is where the
                # missing guard belongs (or where it must delegate correctly).
                if len(path) > 1 and path[1].call is not None:
                    report_path = entry.rel_path
                    report_line = path[1].call.line
                    report_unit = entry.qualname
                    snippet = _snippet(entry, path[1].call)
                else:
                    report_path = target.rel_path
                    report_line = target.start_line
                    report_unit = target.qualname
                    snippet = _snippet(target, None)

                entry_names = " -> ".join(hop.unit.qualname for hop in path)
                fix_site = f"{target.rel_path}:{target.start_line} {target.qualname}()"
                findings.append(
                    Finding(
                        rule_id=rule.id,
                        severity=rule.severity,
                        message=(
                            f"{rule.message} Unprotected path from "
                            f"{_entry_label(entry)}(): {entry_names}."
                        ),
                        path=report_path,
                        line=report_line,
                        unit=report_unit,
                        language=entry.language,
                        confidence=entry.confidence,
                        remediation=rule.remediation,
                        trace=_trace(path, f"{target.qualname}()"),
                        snippet=snippet,
                        fix_site=fix_site,
                    )
                )
        return findings

    @staticmethod
    def _minimal_targets(
        targets: Sequence[Unit], graph: CallGraph, explicit_names: set[str]
    ) -> list[Unit]:
        """Drop units that only forward to another target unit.

        ``portal_dispatch()`` that only calls ``dispatch()`` should not be
        checked separately: the real implementation is ``dispatch`` and a guard
        there covers the wrapper. Units that perform the action themselves are
        always kept, even if they also call another target.
        """
        kept: list[Unit] = []
        for unit in targets:
            delegates = False
            for call in unit.calls:
                if call.name == unit.name:
                    continue  # recursion is not delegation
                if call.name in explicit_names:
                    delegates = True
                    break
                if any(other is not unit and call.name == other.name for other in targets):
                    delegates = True
                    break
            if not delegates:
                kept.append(unit)
        # If collapsing removed everything (mutual recursion), fall back to all.
        return kept or list(targets)

    def _path_is_guarded(
        self, path: Sequence[PathHop], guard_names: set[str], markers: Sequence[str]
    ) -> bool:
        """A guard anywhere before the action on the path protects it."""
        for index, hop in enumerate(path):
            if index + 1 < len(path):
                # An intermediate hop hands off to the next unit: the guard must
                # run before that hand-off.
                outgoing = path[index + 1].call
                boundary = outgoing.offset if outgoing is not None else None
            else:
                # Final hop: the boundary is the protected side effect itself.
                boundary = self._action_offset(hop.unit, markers, guard_names)
            if self._guard_before(hop.unit, guard_names, boundary) is not None:
                return True
        return False

    def _check_single_source(self, rule: Rule, graph: CallGraph) -> list[Finding]:
        """The same implementation (normalized, name-agnostic) must not repeat."""
        min_lines = int(rule.raw.get("min_lines", 4))
        target_names = {t.split(".")[-1] for t in rule.target}
        groups: dict[tuple[str, str], list[Unit]] = defaultdict(list)

        for unit in graph.units:
            if not rule.applies_to(unit.language):
                continue
            if (unit.end_line - unit.start_line + 1) < min_lines:
                continue
            # ``target`` is optional here: when present it narrows the rule to
            # the named units, otherwise every sufficiently large body is hashed.
            if target_names and unit.name not in target_names:
                continue
            normalized = _normalize_body(unit)
            if len(normalized) < 32:  # trivially small bodies are not duplication
                continue
            digest, _ = _fingerprint(unit)
            groups[(digest, unit.language)].append(unit)

        findings: list[Finding] = []
        for (digest, _language), members in sorted(groups.items()):
            # Collapse repeated occurrences of the same definition, then keep
            # only groups where one body exists in two distinct places.
            unique = sorted(
                {(u.rel_path, u.qualname): u for u in members}.values(),
                key=lambda u: (u.rel_path, u.start_line),
            )
            if len(unique) < 2:
                continue
            first = unique[0]
            for dup in unique[1:]:
                findings.append(
                    Finding(
                        rule_id=rule.id,
                        severity=rule.severity,
                        message=(
                            f"{rule.message} Duplicate of {first.rel_path}:{first.start_line} "
                            f"{first.qualname}() (fingerprint {digest})."
                        ),
                        path=dup.rel_path,
                        line=dup.start_line,
                        unit=dup.qualname,
                        language=dup.language,
                        confidence=dup.confidence,
                        remediation=rule.remediation,
                        trace=(
                            f"{first.rel_path}:{first.start_line} {first.qualname}() [canonical]",
                            f"{dup.rel_path}:{dup.start_line} {dup.qualname}() [copy]",
                        ),
                        snippet=_snippet(dup, None),
                        fix_site=f"{first.rel_path}:{first.start_line} {first.qualname}()",
                    )
                )
        return findings

    def _check_forbidden_call(self, rule: Rule, graph: CallGraph) -> list[Finding]:
        findings: list[Finding] = []
        targets = set(rule.target)
        allowed = set(rule.raw.get("allow_in", ()) or ())
        for unit in graph.units:
            if not rule.applies_to(unit.language):
                continue
            if unit.name in allowed or unit.qualname in allowed:
                continue
            for call in unit.calls:
                if call.dotted in targets or call.name in {t.split(".")[-1] for t in targets}:
                    findings.append(
                        Finding(
                            rule_id=rule.id,
                            severity=rule.severity,
                            message=f"{rule.message} Found call to {call.dotted}().",
                            path=unit.rel_path,
                            line=call.line,
                            unit=unit.qualname,
                            language=unit.language,
                            confidence=unit.confidence,
                            remediation=rule.remediation,
                            trace=_trace([PathHop(unit, call)], f"{call.dotted}()"),
                            snippet=_snippet(unit, call),
                            fix_site=f"{unit.rel_path}:{call.line} {unit.qualname}()",
                        )
                    )
        return findings


def _rel(path: Path, root: Path) -> str:
    if root.is_file():
        return path.name
    try:
        rel = path.relative_to(root)
    except ValueError:
        return path.as_posix()
    # Posix form, matching the keys the override map builds a few lines above.
    # Mixing the two spellings makes the "already on disk" check miss on Windows,
    # which scans the overridden file twice and reports its findings as new.
    return rel.as_posix()


def scan(
    path: Path,
    *,
    rules_dir: Path | None = None,
    include: Sequence[str] = (),
    exclude: Sequence[str] = (),
    entry_points: Sequence[str] = (),
) -> Report:
    """Convenience wrapper around :class:`Engine`."""
    return Engine(rules_dir=rules_dir).scan(
        path, include=include, exclude=exclude, entry_points=entry_points
    )


__all__ = ["Engine", "CallGraph", "RuleError", "scan"]
