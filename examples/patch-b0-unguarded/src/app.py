"""Patch B0: three copies, zero guards.

The starting point before any edit. Included so the experiment can show the
*delta* a single edit produces.

Expected gate result: FAIL with 3 distinct fix sites.
"""

from __future__ import annotations


def require_shipping_label(order: dict) -> None:
    if not order.get("shipping_label"):
        raise ValueError(f"order {order.get('id')} has no shipping label")


def portal_dispatch(order: dict) -> dict:
    order["status"] = "dispatched"
    order["source"] = "portal"
    return order


def api_dispatch(order: dict) -> dict:
    order["status"] = "dispatched"
    order["source"] = "api"
    return order


def batch_dispatch(orders: list[dict]) -> list[dict]:
    results = []
    for order in orders:
        order["status"] = "dispatched"
        order["source"] = "batch"
        results.append(order)
    return results
