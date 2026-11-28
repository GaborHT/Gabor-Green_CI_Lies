"""Language detection and source extraction.

Two extractors are provided:

``python``
    Uses the standard-library :mod:`ast`, so function boundaries, call sites and
    line numbers are exact. Findings from this extractor are reported with
    ``confidence: exact``.

``generic`` (java / typescript / javascript / php)
    A brace-tracking, line-oriented extractor. It understands the common
    declaration forms, finds ``identifier(...)`` call sites and computes the
    text that precedes a call. It is deterministic but textual, therefore
    findings are reported with ``confidence: heuristic``.

Nothing here executes project code and nothing touches the network, which is
what makes the gate reproducible.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

EXTENSION_LANGUAGES = {
    ".py": "python",
    ".pyi": "python",
    ".java": "java",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".php": "php",
}

#: Files larger than this are skipped and reported, never silently ignored.
MAX_FILE_BYTES = 2_000_000


@dataclass(frozen=True)
class CallSite:
    """A call expression inside a code unit."""

    name: str
    dotted: str
    line: int
    column: int
    #: Index of ``(`` inside the unit source, used to slice the "before" text.
    offset: int


@dataclass
class Unit:
    """A function or method that the detectors reason about."""

    rel_path: str
    language: str
    qualname: str
    name: str
    start_line: int
    end_line: int
    source: str
    calls: list[CallSite] = field(default_factory=list)
    confidence: str = "exact"
    #: Dotted module path derived from ``rel_path`` (``core/dispatch.py`` ->
    #: ``core.dispatch``). Used to resolve a call to the right same-named unit
    #: when several files define the same function.
    module: str = ""

    def before(self, call: CallSite) -> str:
        """Return the source text that precedes ``call`` inside this unit."""
        return self.source[: call.offset]

    def line_of(self, offset: int) -> int:
        """Translate an offset in :attr:`source` to an absolute line number."""
        return self.start_line + self.source.count("\n", 0, offset)


def language_of(path: Path) -> str | None:
    return EXTENSION_LANGUAGES.get(path.suffix.lower())


def language_of_text(rel_path: str) -> str | None:
    """Language for a path that may not exist on disk yet.

    Same lookup as :func:`language_of`, but keyed on a string path so callers can
    classify proposed content without fabricating a :class:`Path`.
    """
    return EXTENSION_LANGUAGES.get(Path(rel_path).suffix.lower())


def module_name(rel_path: str) -> str:
    """Dotted module path for a source file, used for import-aware resolution.

    ``core/dispatch.py`` -> ``core.dispatch``; ``pkg/__init__.py`` -> ``pkg``.
    The value is only a hint for scoring call targets, never a claim about how
    the project is actually packaged.
    """
    parts = [part for part in Path(rel_path).parent.parts if part not in (".", "")]
    stem = Path(rel_path).stem
    if stem != "__init__":
        parts.append(stem)
    return ".".join(parts)


def decode(path: Path) -> str | None:
    """Read a source file as text, tolerating odd encodings deterministically."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    for encoding in ("utf-8", "utf-8-sig", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def iter_source_files(root: Path, excludes: Iterable[str]) -> list[Path]:
    """Walk ``root`` deterministically (sorted, no symlink loops)."""
    excluded = set(excludes)
    results: list[Path] = []
    if root.is_file():
        return [root] if language_of(root) else []

    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in excluded for part in path.relative_to(root).parts):
            continue
        if language_of(path) is None:
            continue
        results.append(path)
    return results


# --------------------------------------------------------------------------- #
# Python (exact)
# --------------------------------------------------------------------------- #


def _dotted(node: ast.AST) -> str | None:
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
        return ".".join(reversed(parts))
    return None


def _offset_of(lines: list[str], line: int, column: int) -> int:
    """Convert a 1-based line / 0-based column pair into a source offset."""
    index = max(0, min(line - 1, len(lines) - 1))
    return sum(len(text) + 1 for text in lines[:index]) + column


def _relative_offset(lines: list[str], origin_line: int, origin_column: int,
                     line: int, column: int) -> int:
    """Offset of ``(line, column)`` relative to ``(origin_line, origin_column)``.

    ``Unit.source`` is the function body only, so every call offset must be
    expressed relative to the segment origin. Getting this wrong makes the
    guard-ordering check silently pass, which is exactly the failure mode the
    gate exists to prevent.
    """
    absolute = _offset_of(lines, line, column)
    origin = _offset_of(lines, origin_line, origin_column)
    return max(0, absolute - origin)


def extract_python(rel_path: str, text: str) -> list[Unit]:
    tree = ast.parse(text, filename=rel_path)
    lines = text.splitlines()
    units: list[Unit] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qualname = f"{prefix}{child.name}"
                calls: list[CallSite] = []
                for inner in ast.walk(child):
                    if not isinstance(inner, ast.Call):
                        continue
                    func = inner.func
                    if isinstance(func, ast.Name):
                        name, dotted = func.id, func.id
                    elif isinstance(func, ast.Attribute):
                        name, dotted = func.attr, _dotted(func) or func.attr
                    else:
                        continue
                    calls.append(
                        CallSite(
                            name=name,
                            dotted=dotted,
                            line=inner.lineno,
                            column=inner.col_offset,
                            offset=_relative_offset(
                                lines,
                                child.lineno,
                                child.col_offset,
                                inner.lineno,
                                inner.col_offset,
                            ),
                        )
                    )
                calls.sort(key=lambda c: (c.offset, c.dotted))
                end_line = getattr(child, "end_lineno", None) or child.lineno
                segment = ast.get_source_segment(text, child)
                if segment is None:
                    segment = "\n".join(lines[child.lineno - 1 : end_line])
                units.append(
                    Unit(
                        rel_path=rel_path,
                        language="python",
                        qualname=qualname,
                        name=child.name,
                        start_line=child.lineno,
                        end_line=end_line,
                        source=segment,
                        calls=calls,
                        confidence="exact",
                        module=module_name(rel_path),
                    )
                )
                visit(child, qualname + ".")
            elif isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            else:
                visit(child, prefix)

    visit(tree, "")
    units.sort(key=lambda u: (u.start_line, u.qualname))
    return units


# --------------------------------------------------------------------------- #
# Generic brace-tracked languages (heuristic)
# --------------------------------------------------------------------------- #

# Declaration heads we recognise. Each pattern yields the function name in
# group 1 (or the first non-None group).
_DECLARATION_PATTERNS = {
    "java": [
        re.compile(
            r"^[ \t]*(?:(?:public|protected|private|static|final|abstract|synchronized|native|default)\s+)*"
            r"(?:<[^>]+>\s*)?[\w$.\[\]<>, ?]+\s+(\w+)\s*\([^;{}]*\)\s*(?:throws\s+[\w$.,\s]+)?\{",
            re.MULTILINE,
        ),
    ],
    "php": [
        re.compile(
            r"^[ \t]*(?:(?:public|protected|private|static|final|abstract)\s+)*function\s+(\w+)\s*\(",
            re.MULTILINE,
        ),
    ],
    "typescript": [
        re.compile(r"^[ \t]*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+(\w+)\s*\(", re.MULTILINE),
        re.compile(r"^[ \t]*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?\(", re.MULTILINE),
        re.compile(r"^[ \t]*(?:public|private|protected|static|async|readonly|\s)*(\w+)\s*\([^;{}]*\)\s*(?::\s*[^{]+)?\{", re.MULTILINE),
    ],
}
_DECLARATION_PATTERNS["javascript"] = _DECLARATION_PATTERNS["typescript"]

_CALL_RE = re.compile(r"(?<![\w$])([A-Za-z_$][\w$]*(?:\s*\.\s*[A-Za-z_$][\w$]*)*)\s*\(")
_KEYWORDS = {
    "if", "for", "while", "switch", "catch", "return", "new", "typeof", "sizeof",
    "function", "else", "do", "try", "throw", "await", "delete", "instanceof",
    "super", "this", "print", "echo", "require", "import", "use", "match",
}


def _block_end(text: str, start: int) -> int:
    """Find the closing brace of the block that starts at/after ``start``."""
    depth = 0
    seen_open = False
    index = start
    length = len(text)
    while index < length:
        char = text[index]
        if char == "{":
            depth += 1
            seen_open = True
        elif char == "}":
            depth -= 1
            if seen_open and depth == 0:
                return index + 1
        elif char in "\"'":
            quote = char
            index += 1
            while index < length and text[index] != quote:
                if text[index] == "\\":
                    index += 1
                index += 1
        index += 1
    return length


def extract_generic(rel_path: str, text: str, language: str) -> list[Unit]:
    patterns = _DECLARATION_PATTERNS.get(language, [])
    units: list[Unit] = []
    seen: set[tuple[int, str]] = set()

    for pattern in patterns:
        for match in pattern.finditer(text):
            name = next((g for g in match.groups() if g), None)
            if not name or name in _KEYWORDS:
                continue
            brace = text.find("{", match.end() - 1)
            if brace == -1:
                continue
            # Guard against matching call sites instead of declarations.
            head = text[match.start() : brace]
            if ")" not in head:
                continue
            end = _block_end(text, brace)
            key = (match.start(), name)
            if key in seen:
                continue
            seen.add(key)

            body = text[match.start() : end]
            # The declaration head (``public Order portalDispatch(``) must not be
            # mistaken for a call site; only scan the brace-delimited body.
            head_len = brace - match.start() + 1
            calls: list[CallSite] = []
            for call in _CALL_RE.finditer(body):
                if call.start() < head_len:
                    continue
                raw = call.group(1)
                dotted = re.sub(r"\s*\.\s*", ".", raw)
                simple = dotted.split(".")[-1]
                if simple in _KEYWORDS:
                    continue
                calls.append(
                    CallSite(
                        name=simple,
                        dotted=dotted,
                        line=text.count("\n", 0, match.start() + call.start()) + 1,
                        column=0,
                        offset=call.start(),
                    )
                )
            calls.sort(key=lambda c: (c.offset, c.dotted))
            start_line = text.count("\n", 0, match.start()) + 1
            units.append(
                Unit(
                    rel_path=rel_path,
                    language=language,
                    qualname=name,
                    name=name,
                    start_line=start_line,
                    end_line=start_line + body.count("\n"),
                    source=body,
                    calls=calls,
                    confidence="heuristic",
                    module=module_name(rel_path),
                )
            )

    units.sort(key=lambda u: (u.start_line, u.qualname))
    return units


def extract(rel_path: str, text: str, language: str) -> list[Unit]:
    if language == "python":
        try:
            return extract_python(rel_path, text)
        except (SyntaxError, ValueError):
            # A file we cannot parse is a gap in the gate, never a silent pass.
            raise
    if language in ("java", "typescript", "javascript", "php"):
        return extract_generic(rel_path, text, language)
    return []
