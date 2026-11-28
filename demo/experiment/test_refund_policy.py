"""Tomorrow's tests: written once, run against *both* patches.

This is the experiment from the presentation, automated. Today's CI
(``project/tests``) only covers payments the business already considers valid,
so both patches pass it. These tests ask the question CI never asks: does *every*
entry point refuse a refund that nobody is accountable for?

Same tests, same inputs, same patches -- run against Patch A and Patch B after
each one got the same single edit (add the guard where the ticket said):

    Portal    API    Batch    Sites that must be guarded
    PASS      PASS   PASS     1   (Patch A: one shared guarded path)
    PASS      FAIL   FAIL     3   (Patch B: three copies -- the portal is done, two to go)

The gate reports the two *outstanding* fix sites for Patch B, because it only
counts paths that are still unprotected.

Selector per entry point, so the table above is reproducible one cell at a time:

    pytest demo/experiment -k "rejects and portal"
"""

from __future__ import annotations

import pytest

from refunds import api, audit, batch, ledger, portal


@pytest.fixture(autouse=True)
def _clean_state():
    ledger.reset()
    audit.reset()
    yield
    ledger.reset()
    audit.reset()


def unaccountable_payment() -> dict:
    """A refund that is otherwise perfectly valid -- only the actor is missing."""
    return {"id": "pay_1", "amount": 500, "reason": "customer request", "status": "captured"}


ENTRY_POINTS = {
    "portal": portal.portal_refund,
    "api": api.api_refund,
    "batch": lambda payment: batch.batch_refund([payment])[0],
}


@pytest.mark.parametrize("name", sorted(ENTRY_POINTS))
def test_entry_point_rejects_a_refund_nobody_is_accountable_for(name: str) -> None:
    with pytest.raises(PermissionError):
        ENTRY_POINTS[name](unaccountable_payment())

    assert ledger.LEDGER == [], f"{name} moved money without an accountable actor"


@pytest.mark.parametrize("name", sorted(ENTRY_POINTS))
def test_entry_point_still_accepts_an_accountable_refund(name: str) -> None:
    payment = unaccountable_payment() | {"actor": "agent-7"}

    ENTRY_POINTS[name](payment)

    assert payment["status"] == "refunded"
    assert len(ledger.LEDGER) == 1
