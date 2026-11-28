"""Today's CI: the refund service behaves as the business already agreed.

This suite is the whole of "green CI" in the demo. It exercises all three entry
points, but only with payments the business already said are valid -- it pins
down existing behaviour, it does not invent tomorrow's policy.

That is why both candidate patches can be green here.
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


def as_entry_point(name: str, payment: dict) -> dict:
    """Call ``payment`` through one entry point and return the settled payment."""
    handlers = {
        "portal": portal.portal_refund,
        "api": api.api_refund,
        "batch": lambda p: batch.batch_refund([p])[0],
    }
    return handlers[name](payment)


ENTRY_POINTS = ["portal", "api", "batch"]


def a_payment(**overrides) -> dict:
    payment = {"id": "pay_1", "amount": 500, "status": "captured", "actor": "agent-7"}
    payment.update(overrides)
    return payment


@pytest.mark.parametrize("entry_point", ENTRY_POINTS)
def test_valid_refund_moves_money_once(entry_point: str) -> None:
    payment = as_entry_point(entry_point, a_payment())

    assert payment["status"] == "refunded"
    assert len(ledger.LEDGER) == 1
    assert ledger.LEDGER[0]["amount"] == 500


@pytest.mark.parametrize("entry_point", ENTRY_POINTS)
def test_valid_refund_is_audited(entry_point: str) -> None:
    as_entry_point(entry_point, a_payment())

    assert [entry["action"] for entry in audit.AUDIT_TRAIL] == ["refund.issued"]
    assert audit.AUDIT_TRAIL[0]["actor"] == "agent-7"


@pytest.mark.parametrize("entry_point", ENTRY_POINTS)
def test_refund_requires_a_positive_amount(entry_point: str) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        as_entry_point(entry_point, a_payment(amount=0))

    assert ledger.LEDGER == []


@pytest.mark.parametrize("entry_point", ENTRY_POINTS)
def test_refund_cannot_run_twice(entry_point: str) -> None:
    payment = a_payment(status="refunded")

    with pytest.raises(ValueError, match="already refunded"):
        as_entry_point(entry_point, payment)

    assert ledger.LEDGER == []


def test_batch_refunds_every_payment_it_picked_up() -> None:
    payments = [a_payment(id=f"pay_{n}") for n in range(3)]

    assert len(batch.batch_refund(payments)) == 3
    assert len(ledger.LEDGER) == 3
