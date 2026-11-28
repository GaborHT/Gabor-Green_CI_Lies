"""Entry point: the public REST API."""

from __future__ import annotations

from .core import issue_refund


def api_refund(payment: dict) -> dict:
    """Refund a payment because a client called the public API."""
    return issue_refund(payment)
