"""Entry point: the customer-support portal."""

from __future__ import annotations

from .core import issue_refund


def portal_refund(payment: dict) -> dict:
    """Refund a payment because an agent asked for it in the portal."""
    return issue_refund(payment)
