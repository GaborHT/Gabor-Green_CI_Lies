"""Entry point: the nightly batch job."""

from __future__ import annotations

from .core import issue_refund


def batch_refund(payments: list[dict]) -> list[dict]:
    """Refund every payment the nightly job picked up."""
    return [issue_refund(payment) for payment in payments]
