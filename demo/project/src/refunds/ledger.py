"""The money ledger.

Appending here is the irreversible part of a refund, so the validation lives
next to it: an invalid or repeated refund must never reach the ledger.
"""

from __future__ import annotations

LEDGER: list[dict] = []


def record(payment: dict) -> dict:
    """Move the money for ``payment`` and return the ledger entry."""
    amount = payment.get("amount")
    if not isinstance(amount, int) or amount <= 0:
        raise ValueError("refund amount must be a positive integer")
    if payment.get("status") == "refunded":
        raise ValueError(f"payment {payment.get('id')} is already refunded")
    entry = {"id": payment.get("id"), "amount": amount, "actor": payment.get("actor")}
    LEDGER.append(entry)
    return entry


def reset() -> None:
    """Drop the in-memory ledger (tests only; production writes to storage)."""
    LEDGER.clear()
