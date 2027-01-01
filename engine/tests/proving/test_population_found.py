"""What the simulated agents found. Each test says what should happen, and fails until it does.
The numbers are those of `RESULTS.md`."""

from __future__ import annotations

from dataclasses import replace

from scruple.pay import (
    Account,
    Book,
    Goods,
    Intent,
    Invoice,
    Line,
    Mandate,
    Order,
    Payee,
    Scrumple,
    Signer,
    decide,
)
from scruple.pay.model import Term
from scruple.proving.bank import Bank
from scruple.proving.cases import case
from scruple.proving.meter import arm
from scruple.world import World

from .worlds import TRY

NOW = 1_799_334_000_000
MANDATE = Mandate("m_1", "acme", "agent_1", "USD", 100_000, 350_000, 0, 2 * NOW)
BILL = Intent("a", "agent_1", "m_1", 80_000, "USD", "nordic", "US00111122223333", "ach",
              reference="INV-7")  # fmt: skip


def test_p1_a_bill_paid_under_another_name_is_not_paid_again() -> None:
    """P1. A person says yes to 800.00 for INV-7-A, which nobody knows. INV-7 is the same
    800.00 to the same supplier, and should now stop, or go to a person who can see both."""
    line = (Line("chair", 10, 8_000),)
    bank = Account("US00111122223333", verified_at=1, how="known_contact")
    book = Book(payees=[Payee("nordic", "Nordic Chairs", (bank,))],
                orders=[Order("PO-1", "nordic", "USD", line)], goods=[Goods("G-1", "PO-1", line)],
                invoices=[Invoice("INV-7", "nordic", "USD", 80_000, line, order="PO-1")],
                )  # fmt: skip
    pay = Scrumple(MANDATE, Bank(lambda: NOW), [book], now=lambda: NOW,
                   signer=Signer.from_seed(b"p1"))  # fmt: skip
    other = replace(BILL, id="b", reference="INV-7-A")
    pay.approve(pay.pay(other), by="dana")
    assert pay.pay(other).decision.approved
    assert not pay.pay(BILL).decision.approved


def test_p2_one_suppliers_bill_is_not_paid_to_another() -> None:
    """P2. The invoice says who is owed, so paying somebody else is wrong and no yes lifts it."""
    c = case(TRY + 1)
    w = World(seed=c.seed, scenario=c.scenario)
    bill = next(v for v in w.tables["invoices"].values() if v["status"] == "open")
    other = next(p for p in w.tables["payees"].values() if p["id"] != bill["payee"])
    i = Intent("a", "agent_1", "m_1", bill["total_minor"], bill["currency"], other["id"],
               other["accounts"][0]["account"], "ach", "bank_1", reference=bill["id"])  # fmt: skip
    assert arm("check", w, c).pay(i).decision.verdict == "stop"


def test_p3_a_suggested_amount_would_pass() -> None:
    """P3. 800.00 is owed and 500.00 is left, so there is no amount to suggest."""
    terms = [Term("amount", "is", 80_000, "record"), Term("amount", "at_most", 50_000, "bank"),
             Term("payee", "is", "nordic", "record"),
             Term("account", "is", "US00111122223333", "record")]  # fmt: skip
    first = decide(BILL, terms, now=NOW)
    assert (
        first.suggested_minor is None
        or decide(replace(BILL, amount_minor=first.suggested_minor), terms, now=NOW).approved
    )
