"""The engine must not grow a dependency on a UI package.

The repository is four uv packages that depend one way: ``cli``, ``rest`` and
``hook`` wrap ``core``. If ``core`` ever imports one of them the boundary
collapses, the engine can no longer be tested or embedded on its own, and the
packages stop being separable. These assertions are cheap and they fail at the
moment the boundary is crossed, not months later.
"""

from __future__ import annotations

import ast
from pathlib import Path

import core

SOURCE = Path(core.__file__).resolve().parent
UI_PACKAGES = {"cli", "rest", "hook"}


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found


def test_engine_does_not_import_a_ui_package():
    offenders = {
        path.relative_to(SOURCE).as_posix(): UI_PACKAGES & _imported_modules(path)
        for path in SOURCE.rglob("*.py")
        if UI_PACKAGES & _imported_modules(path)
    }
    assert offenders == {}, f"core must not import a UI package: {offenders}"


def test_engine_modules_sit_directly_under_src_core():
    """``core/src/core`` is the package; nothing may nest a second level."""
    assert (SOURCE / "engine.py").is_file()
    assert (SOURCE / "rules" / "shipping_label.yaml").is_file()
    assert not any(child.is_dir() and (child / "__init__.py").is_file() for child in SOURCE.iterdir())


def test_no_ui_package_is_installed_alongside_the_engine():
    """The engine's environment holds the engine and nothing else.

    A ``cli`` or ``rest`` distribution in this environment means the two packages
    started sharing a ``.venv``, which is exactly the overlap the split exists to
    prevent.
    """
    from importlib.metadata import PackageNotFoundError, version

    installed = []
    for name in sorted(UI_PACKAGES):
        try:
            version(name)
        except PackageNotFoundError:
            continue
        installed.append(name)

    assert installed == [], f"installed in the core environment: {installed}"
