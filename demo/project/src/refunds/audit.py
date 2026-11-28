"""Audit trail for money-moving operations.

The refund service is allowed to move money only when somebody is accountable
for it. That is a policy statement, not a code statement -- which is why the
gate has a rule for it and the tests have a blind spot.
"""

from __future__ import annotations

AUDIT_TRAIL: list[dict] = []


def require_audit_actor(payment: dict) -> None:
    """Guard: refuse to move money when nobody is accountable for it."""
    if not str(payment.get("actor", "")).strip():
        raise PermissionError(f"refund of {payment.get('id')} has no audit actor")


def write_audit_log(payment: dict, action: str) -> dict:
    """Append one immutable audit entry for a completed operation."""
    entry = {"id": payment.get("id"), "action": action, "actor": payment.get("actor")}
    AUDIT_TRAIL.append(entry)
    return entry


def reset() -> None:
    """Drop the in-memory trail (tests only; production writes to storage)."""
    AUDIT_TRAIL.clear()
