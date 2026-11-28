"""The shared refund path.

Every entry point (portal, REST API, nightly batch) calls ``issue_refund``, so a
policy stated here holds everywhere -- one guard, three entry points, one place
to change.

Both demo patches implement the same requirement ("a refund must reject payments
nobody is accountable for"). Patch A keeps this single path; Patch B stops using
it and re-implements refunds per channel. Today's tests cannot tell them apart.
"""

from __future__ import annotations

from . import audit, ledger


def issue_refund(payment: dict) -> dict:
    """Refund ``payment``: the one place in the service where money moves."""
    ledger.record(payment)
    payment["status"] = "refunded"
    audit.write_audit_log(payment, "refund.issued")
    return payment
