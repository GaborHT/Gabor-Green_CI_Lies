"""Fixtures shared by the REST test modules.

This exists because the gate said so, and the gate was right. The dispatch
fixtures and the file-writing helper were byte-identical in ``test_rest.py`` and
``test_coverage.py``, and ``greenci lint`` reported it as
``S002_SINGLE_DISPATCH_SOURCE``: "Dispatch logic is duplicated; a future rule
change will be missed in at least one copy."

That finding is about the product, but it applies just as well to the tests that
describe the product. A patch fixture duplicated across two files drifts the
moment one of them is edited -- and then one module is quietly asserting against
a tree the other no longer uses. There is one copy of each now, and both test
modules import it.

A note on the helper's name. It was briefly called ``write_dispatch``, which made
the gate report ``S001_SHIPPING_LABEL`` against it nineteen times: the rule's
target set includes the glob ``*_dispatch``, and this function has "dispatch" in
its name while doing nothing but writing a file. The finding was a false
positive, and the honest fix was a name that describes the function rather than a
suppression.

``support.py`` deliberately does not match ``test_*.py``, so pytest never tries
to collect it as a test module.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

RULE_ID = "S001_SHIPPING_LABEL"

#: A dispatch tree with no guard: the gate must report ``S001_SHIPPING_LABEL``.
BAD_DISPATCH = """
def require_shipping_label(order):
    if not order.get("shipping_label"):
        raise ValueError("no shipping label")


def dispatch(order):
    order["status"] = "dispatched"
    return order


def api_dispatch(order):
    return dispatch(order)
"""

#: The same tree with the guard in the shared path: the gate must pass.
GOOD_DISPATCH = """
def require_shipping_label(order):
    if not order.get("shipping_label"):
        raise ValueError("no shipping label")


def dispatch(order):
    require_shipping_label(order)
    order["status"] = "dispatched"
    return order


def api_dispatch(order):
    return dispatch(order)
"""


def write_fixture(root: Path, source: str = BAD_DISPATCH) -> Path:
    """Write a dispatch fixture to ``root/app.py`` and return the file path."""
    root.mkdir(parents=True, exist_ok=True)
    target = root / "app.py"
    target.write_text(textwrap.dedent(source), encoding="utf-8")
    return target
