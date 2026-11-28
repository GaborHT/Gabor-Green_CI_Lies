"""Patch A: one shared dispatch path.

All three entry surfaces (portal, REST API, batch job) call ``core.dispatch``.
The shipping-label rule lives in exactly one place, so a guard added once
protects every entry point.

Expected gate result: PASS once ``require_shipping_label`` is called inside
``dispatch``, and a single finding when it is missing.
"""

from __future__ import annotations


def require_shipping_label(order: dict) -> None:
    """Guard: refuse an order that has no shipping label."""
    if not order.get("shipping_label"):
        raise ValueError(f"order {order.get('id')} has no shipping label")


def dispatch(order: dict) -> dict:
    require_shipping_label(order)  # the single source of truth
    order["status"] = "dispatched"
    return order


def portal_dispatch(order: dict) -> dict:
    """Entry point: web portal."""
    return dispatch(order)


def api_dispatch(order: dict) -> dict:
    """Entry point: REST API."""
    return dispatch(order)


def batch_dispatch(orders: list[dict]) -> list[dict]:
    """Entry point: nightly batch job."""
    return [dispatch(order) for order in orders]
