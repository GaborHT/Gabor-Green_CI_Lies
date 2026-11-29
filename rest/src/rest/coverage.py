"""Parse coverage reports into one internal model.

**Coverage is evidence. It is never a decision input.**

The gate's decision -- findings, ``summary.failed``, fix sites, exit code --
must be byte-identical whether or not a coverage report is supplied. A coverage
file may never turn a failing patch green, nor a passing patch red. A
coverage-aware gate that can pass a violating patch would be a new flavour of the
exact lie this project exists to catch: a green build that says nothing about the
property under review.

Two formats are supported, both read with the standard library:

* **SonarQube generic test coverage** (``sonar.coverageReportPaths``), which uses
  ``<lineToCover lineNumber="N" covered="true|false"/>``;
* **Cobertura**, as emitted by ``coverage xml`` and many CI tools, which uses
  ``<line number="N" hits="K"/>``.

A line counts as covered when ``covered="true"`` or ``hits > 0``.

What this module deliberately refuses to do
-------------------------------------------
It never guesses. When a finding's line is absent from the report, or the file
cannot be matched unambiguously, the answer is ``None`` -- *unknown* -- and never
``False``. "Not executed" and "we do not know" are different claims, and
collapsing them is how a coverage number becomes a false statement.

Ambiguous matches are reported, not resolved. Two coverage entries with equal
claim to a finding's path produce ``(None, note)``; silently picking one is how
"the guard is covered" becomes a lie.
"""

from __future__ import annotations

import hashlib
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from pathlib import Path

#: Paths are compared component-wise, so they must use one separator.
SEPARATOR = "/"

SONAR_GENERIC = "sonar-generic"
COBERTURA = "cobertura"


class CoverageError(Exception):
    """The coverage report could not be read. Never downgraded to a warning."""


def normalise_path(raw: str) -> str:
    """Normalise a coverage path for comparison.

    Separators become ``/`` and a leading ``./`` is dropped. Nothing else: an
    absolute prefix is kept so suffix matching can still find it.
    """
    text = raw.strip().replace("\\", SEPARATOR)
    while text.startswith("./"):
        text = text[2:]
    return text


def _components(path: str) -> tuple[str, ...]:
    return tuple(part for part in path.split(SEPARATOR) if part not in ("", "."))


def _is_suffix(candidate: tuple[str, ...], target: tuple[str, ...]) -> bool:
    """True when ``candidate`` ends with ``target`` at a component boundary.

    Comparing on components, not string ``endswith``, is what stops ``dy.py``
    from matching ``y.py``.
    """
    if len(target) > len(candidate):
        return False
    return candidate[len(candidate) - len(target) :] == target


@dataclass(frozen=True)
class FileCoverage:
    """Line coverage for one file, as the report wrote it."""

    path: str
    covered_lines: frozenset[int]
    total_lines: frozenset[int]

    @property
    def lines_total(self) -> int:
        return len(self.total_lines)

    @property
    def lines_covered(self) -> int:
        return len(self.covered_lines & self.total_lines)

    @property
    def percent(self) -> int:
        """Floor of covered/total, as an integer.

        Floats serialise unpredictably and would break byte-stability, which is
        why this is never a float.
        """
        total = self.lines_total
        if total == 0:
            return 0
        return (self.lines_covered * 100) // total


@dataclass(frozen=True)
class CoverageMap:
    """Every file a coverage report mentions."""

    fmt: str
    digest: str
    files: tuple[FileCoverage, ...]

    def find(self, path: str) -> tuple[FileCoverage | None, str | None]:
        """Match ``path`` against the report.

        Returns ``(match, note)``. ``(None, None)`` means the report simply has
        nothing for this path; ``(None, note)`` means the report has *too much*
        and resolving it would require a guess.
        """
        wanted = _components(normalise_path(path))
        if not wanted:
            return None, "empty path"

        candidates = [
            file
            for file in self.files
            if _is_suffix(_components(file.path), wanted)
            or _is_suffix(wanted, _components(file.path))
        ]
        if not candidates:
            return None, None

        # Longest match wins: the most specific statement about this path.
        longest = max(len(_components(file.path)) for file in candidates)
        top = [file for file in candidates if len(_components(file.path)) == longest]
        if len(top) == 1:
            return top[0], None

        paths = ", ".join(sorted(file.path for file in top))
        return None, (
            f"ambiguous coverage match for {path!r}: {paths} are equally "
            f"specific, so choosing one would invent an answer"
        )

    @property
    def lines_total(self) -> int:
        return sum(file.lines_total for file in self.files)

    @property
    def lines_covered(self) -> int:
        return sum(file.lines_covered for file in self.files)


def _text(element: ElementTree.Element, attribute: str) -> str:
    value = element.get(attribute)
    if value is None:
        raise CoverageError(
            f"<{element.tag}> is missing required attribute {attribute!r}"
        )
    return value


def _integer(element: ElementTree.Element, attribute: str) -> int:
    raw = _text(element, attribute)
    try:
        return int(raw)
    except ValueError as exc:
        raise CoverageError(
            f"<{element.tag}> has non-integer {attribute}={raw!r}"
        ) from exc


def _detect_format(root: ElementTree.Element) -> str:
    """Decide the format by structure, never by filename."""
    if root.tag != "coverage":
        raise CoverageError(
            f"unexpected root element <{root.tag}>; expected <coverage>"
        )

    # A report with no entries is unusable regardless of format. Say that
    # plainly: "I cannot tell the format" would misdescribe an empty document as
    # a confusing one. ``any(...)`` would test each Element's truthiness, which is
    # deprecated and about to change meaning; compare against ``None`` instead.
    has_files = len(root.findall("file")) > 0 or any(
        element is not None for element in root.iter("class")
    )
    if not has_files:
        raise CoverageError(
            "coverage report contains no <file> elements; there is nothing to "
            "attach to a finding"
        )

    # Look at what the files actually contain before trusting the root tag: a
    # Cobertura report and a Sonar generic report share the root name.
    for element in root.iter():
        if element.tag == "lineToCover":
            return SONAR_GENERIC
        if element.tag == "line":
            return COBERTURA
    raise CoverageError(
        "cannot tell the coverage format: no <lineToCover> (SonarQube generic) "
        "or <line> (Cobertura) elements anywhere in the document"
    )


def _parse_sonar(root: ElementTree.Element) -> dict[str, FileCoverage]:
    files: dict[str, FileCoverage] = {}
    for element in root.findall("file"):
        path = normalise_path(_text(element, "path"))
        covered: set[int] = set()
        total: set[int] = set()
        for line in element.findall("lineToCover"):
            number = _integer(line, "lineNumber")
            total.add(number)
            value = _text(line, "covered").strip().lower()
            if value not in ("true", "false"):
                raise CoverageError(
                    f"{path}: lineToCover covered={value!r} must be 'true' or 'false'"
                )
            if value == "true":
                covered.add(number)
        files[path] = FileCoverage(
            path=path, covered_lines=frozenset(covered), total_lines=frozenset(total)
        )
    return files


def _parse_cobertura(root: ElementTree.Element) -> dict[str, FileCoverage]:
    files: dict[str, FileCoverage] = {}
    for element in root.iter("class"):
        path = normalise_path(_text(element, "filename"))
        covered: set[int] = set()
        total: set[int] = set()
        for line in element.iter("line"):
            number = _integer(line, "number")
            hits = _integer(line, "hits")
            total.add(number)
            if hits > 0:
                covered.add(number)
        if path in files:
            # Cobertura can split one file across several <class> elements (nested
            # classes, methods). Merge rather than overwrite.
            previous = files[path]
            covered |= previous.covered_lines
            total |= previous.total_lines
        files[path] = FileCoverage(
            path=path, covered_lines=frozenset(covered), total_lines=frozenset(total)
        )
    return files


def _parse_bytes(raw: bytes) -> tuple[str, dict[str, FileCoverage]]:
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError as exc:
        # Re-raise as our own type: callers map precisely one exception to 400,
        # and a parse error must never escape as a traceback.
        raise CoverageError(f"coverage report is not well-formed XML: {exc}") from exc

    fmt = _detect_format(root)
    files = _parse_sonar(root) if fmt == SONAR_GENERIC else _parse_cobertura(root)
    if not files:
        raise CoverageError(
            "coverage report contains no <file> elements; there is nothing to "
            "attach to a finding"
        )
    return fmt, files

def parse_coverage_text(text: str) -> CoverageMap:
    """Parse inline coverage XML."""
    return _build(text.encode("utf-8"))


def parse_coverage_file(path: Path | str) -> CoverageMap:
    """Parse a coverage report from disk.

    ``OSError`` is left alone: the endpoint must be able to name the path it
    could not read, which a wrapped message would obscure.
    """
    source = Path(path)
    return _build(source.read_bytes())


def _build(raw: bytes) -> CoverageMap:
    fmt, files = _parse_bytes(raw)
    return CoverageMap(
        fmt=fmt,
        digest=hashlib.sha256(raw).hexdigest()[:16],
        files=tuple(files[key] for key in sorted(files)),
    )


__all__ = [
    "COBERTURA",
    "SONAR_GENERIC",
    "CoverageError",
    "CoverageMap",
    "FileCoverage",
    "normalise_path",
    "parse_coverage_file",
    "parse_coverage_text",
]
