"""Patch B: three dispatch copies, guard in one.

Each entry surface has its own copy of the dispatch body. The shipping-label
guard was added to the portal only, which is exactly the patch that turns CI
green while leaving the API and batch paths unprotected.

Expected gate result: one finding per unprotected entry point (API, batch)
after the portal-only edit; zero findings only when all three are guarded.
"""

from __future__ import annotations


def require_shipping_label(order: dict) -> None:
    """Guard: refuse an order that has no shipping label."""
    if not order.get("shipping_label"):
        raise ValueError(f"order {order.get('id')} has no shipping label")


def portal_dispatch(order: dict) -> dict:
    """Entry point: web portal -- the only guarded copy."""
    require_shipping_label(order)
    order["status"] = "dispatched"
    order["source"] = "portal"
    return order


def api_dispatch(order: dict) -> dict:
    """Entry point: REST API -- guard missing."""
    order["status"] = "dispatched"
    order["source"] = "api"
    return order


def batch_dispatch(orders: list[dict]) -> list[dict]:
    """Entry point: nightly batch job -- guard missing."""
    results = []
    for order in orders:
        order["status"] = "dispatched"
        order["source"] = "batch"
        results.append(order)
    return results
