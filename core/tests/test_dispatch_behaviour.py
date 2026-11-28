"""The tests the brief asks for: identical for every patch.

Step 1 of the experiment is "write the same tests for both patches". These tests
assert *behaviour*, not implementation: an otherwise valid order is accepted
with a shipping label and rejected without one, on the portal, the API and the
batch path.

Patch A passes all six. Patch B/C fail them, which is why the AI patch's green CI
was a lie -- but note that an AI could also write a weaker test that passes.
That gap is exactly why the static gate exists.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def _load_patch(name: str):
    """Import a fixture module under a unique name, bypassing package layout."""
    path = EXAMPLES / name / "src" / "app.py"
    module_name = f"patch_{name.replace('-', '_')}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _valid_order(**overrides) -> dict:
    order = {"id": "A-1001", "customer": "acme", "items": ["sku-1"], "shipping_label": "LABEL-1"}
    order.update(overrides)
    return order


def _unlabelled_order() -> dict:
    return _valid_order(shipping_label=None)


ENTRY_POINTS = ["portal_dispatch", "api_dispatch", "batch_dispatch"]


def _invoke(module, entry: str, order: dict):
    fn = getattr(module, entry)
    if entry == "batch_dispatch":
        return fn([order])
    return fn(order)


# --------------------------------------------------------------------------- #
# Patch A: the shared implementation.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_patch_a_accepts_labelled_order(entry):
    module = _load_patch("patch-a")
    _invoke(module, entry, _valid_order())  # must not raise


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_patch_a_rejects_unlabelled_order(entry):
    module = _load_patch("patch-a")
    with pytest.raises(ValueError, match="no shipping label"):
        _invoke(module, entry, _unlabelled_order())


# --------------------------------------------------------------------------- #
# Patch B: the portal-only guard. Two of three paths must fail.
# --------------------------------------------------------------------------- #


def test_patch_b_portal_accepts_labelled_order():
    module = _load_patch("patch-b")
    _invoke(module, "portal_dispatch", _valid_order())


def test_patch_b_portal_rejects_unlabelled_order():
    module = _load_patch("patch-b")
    with pytest.raises(ValueError, match="no shipping label"):
        _invoke(module, "portal_dispatch", _unlabelled_order())


@pytest.mark.xfail(
    strict=True,
    reason="Known defect: the portal-only edit left the API path unguarded.",
)
def test_patch_b_api_rejects_unlabelled_order():
    module = _load_patch("patch-b")
    with pytest.raises(ValueError, match="no shipping label"):
        _invoke(module, "api_dispatch", _unlabelled_order())


@pytest.mark.xfail(
    strict=True,
    reason="Known defect: the portal-only edit left the batch path unguarded.",
)
def test_patch_b_batch_rejects_unlabelled_order():
    module = _load_patch("patch-b")
    with pytest.raises(ValueError, match="no shipping label"):
        _invoke(module, "batch_dispatch", _unlabelled_order())


# --------------------------------------------------------------------------- #
# Patch C: the fake fix. The guard runs, but too late.
#
# A test that only asserts "it raised" passes here, which is precisely how a
# green CI lies. The assertion that actually catches it is about the side
# effect: the order must not have been released before the rejection.
# --------------------------------------------------------------------------- #


def test_patch_c_raises_but_only_after_release():
    """Documents the trap: the exception alone is not proof of a correct order."""
    module = _load_patch("patch-c-fake-fix")
    order = _unlabelled_order()

    with pytest.raises(ValueError, match="no shipping label"):
        _invoke(module, "api_dispatch", order)

    # The guard fired, yet the damage was already done.
    assert order["status"] == "dispatched", "fixture no longer models the fake fix"


@pytest.mark.xfail(
    strict=True,
    reason="Known defect: the guard runs after the order is already released.",
)
def test_patch_c_does_not_release_before_rejecting():
    module = _load_patch("patch-c-fake-fix")
    order = _unlabelled_order()

    try:
        _invoke(module, "api_dispatch", order)
    except ValueError:
        pass

    assert order.get("status") != "dispatched", "order was released before the guard ran"
