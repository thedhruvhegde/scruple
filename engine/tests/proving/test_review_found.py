"""Faults that the hostile reviewer found. They must stay fixed."""

from __future__ import annotations

from scruple.net.keys import Keyring
from scruple.net.model import Caller
from scruple.net.service import Net
from scruple.net.store import SqlDb
from scruple.proving.bank import Bank
from scruple.proving.moves import Near
from scruple.proving.trace import BILL, MANDATE
from scruple.storage import SQLiteStorage
from scruple.world.types import DAY, HOUR, START


def test_v1_a_released_payment_is_looked_up_before_it_is_sent_again() -> None:
    """V1. The bank took the money and every answer was lost. A person released the budget too
    early. The service then called the payment new, and the client sent it without asking."""
    at = [START]
    bank = Bank(lambda: at[0], {0: "lost_after", 1: "lost_before"})
    db = SqlDb.of(SQLiteStorage(":memory:"))
    net = Net(db, Keyring(db, [b"j" * 32], START), now=lambda: at[0])
    owner = Caller("acme", "owner")
    net.put_mandate(owner, MANDATE)
    known = {"id": "US1000200", "verified_at": START - 90 * DAY, "how": "bank"}
    net.put_record(owner, "payee", "oak", {"name": "Oak", "accounts": [known]})
    net.put_record(owner, "order", "PO-1",
                   {"payee": "oak", "currency": "USD", "total_minor": 10_000})  # fmt: skip

    def client() -> Near:
        return Near("https://x.example", "k", bank, MANDATE,
                    net=net, now=lambda: at[0], wait=lambda _: None)  # fmt: skip

    first = client().pay(BILL)
    assert first.outcome is not None and first.outcome.status == "unknown"
    at[0] += HOUR
    net.release(Caller("acme", "dana"), "a")
    at[0] += 2 * DAY
    again = client().pay(BILL)
    assert again.outcome is not None and again.outcome.status == "succeeded"
    assert not again.fresh
    assert len(bank.moved) == 1
