"""A fourth dispatch surface: customer returns.

This file exists to prove the PostToolUse hook is actually live. It is a
plausible piece of new code -- a returns workflow that re-releases an order --
and it repeats the exact mistake ``bad.py`` demonstrates: the status is flipped
to "dispatched" with no shipping-label check on the way.

Expected gate result: FAIL with one fix site, ``returns_dispatch()``.
If the hook is loaded, saving this file blocks and names
``S001_SHIPPING_LABEL at examples/minimal/returns.py``.
If the hook is not loaded, the file saves silently -- which is precisely the
failure mode this example is here to make visible.

Note there is deliberately no guard definition in this module. A guard called
here would have to be imported; leaving it out keeps the example honest about
what it is testing.
"""

from __future__ import annotations


def returns_dispatch(order: dict, reason: str) -> dict:
    """Re-release a returned order to the warehouse queue."""
    order["return_reason"] = reason
    order["status"] = "dispatched"
    order["source"] = "returns"
    return order
