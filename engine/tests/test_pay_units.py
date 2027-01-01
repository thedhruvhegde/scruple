"""Amounts in other units than the rail's, and payments no record explains."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from scruple.pay import (
    Account,
    Book,
    Intent,
    Invoice,
    Line,
    Mandate,
    MemoryStore,
    Order,
    Outcome,
    Payee,
    PayError,
    Scrumple,
    SqliteStore,
    Store,
    Term,
)

NOW = 1_800_000_000_000
FINE = Mandate("m1", "acme", "buyer", "USD", 10**7, 10**8, 0, 2 * NOW, scale=4)


class Cents:
    """A bank that reads cents and has never heard of `scale`."""

    name = "cents"

    def __init__(self) -> None:
        self.sent: list[Intent] = []
        self.back: list[int] = []

    def pay(self, i: Intent) -> Outcome:
        self.sent.append(i)
        return Outcome(i.id, "succeeded", i.amount_minor, i.currency)

    def status(self, intent_id: str) -> Outcome | None:
        found = [i for i in self.sent if i.id == intent_id]
        return Outcome(intent_id, "succeeded", found[0].amount_minor, "USD") if found else None

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        self.back.append(amount_minor)
        return Outcome(intent_id, "refunded", sum(self.back), "USD")


class Shop:
    def terms(self, intent: Intent) -> tuple[Term, ...]:
        return (Term("payee", "is", "shop", "record"),)


def buy(id: str, amount: int, scale: int | None = 4) -> Intent:
    return Intent(id, "buyer", "m1", amount, "USD", "shop", scale=scale,
                  lines=(Line("tea", 1, amount),))  # fmt: skip


def test_a_rail_that_reads_cents_gets_cents() -> None:
    bank = Cents()
    pay = Scrumple(FINE, bank, [Shop()], now=lambda: NOW)
    r = pay.pay(buy("a", 125_000))  # 12.50
    assert (bank.sent[0].amount_minor, bank.sent[0].scale) == (1_250, None)
    assert r.outcome is not None and r.outcome.amount_minor == 125_000
    assert r.differences == ()
    assert pay.pay(buy("a", 125_000)).differences == ()  # asked of the rail this time
    pay.refund("a", 25_000)
    spend = pay.store.get("a")
    assert bank.back == [250] and spend is not None and spend.net_minor == 100_000
    with pytest.raises(PayError, match="cannot refund a part this small"):
        pay.refund("a", 1)


def test_a_part_of_a_cent_is_refused_before_anything_is_set_aside() -> None:
    bank = Cents()
    pay = Scrumple(FINE, bank, [Shop()], now=lambda: NOW)
    with pytest.raises(PayError) as e:
        pay.pay(buy("a", 125_001))
    assert e.value.code == "amount_too_fine"
    assert bank.sent == [] and pay.store.get("a") is None


def test_coarser_units_are_written_out_in_full() -> None:
    bank = Cents()
    pay = Scrumple(replace(FINE, scale=0), bank, [Shop()], now=lambda: NOW)
    r = pay.pay(buy("a", 12, 0))
    assert bank.sent[0].amount_minor == 1_200
    assert r.outcome is not None and r.outcome.amount_minor == 12


# --- what a person let through --------------------------------------------------------------

PLAIN = Mandate("m1", "acme", "buyer", "USD", 10**6, 10**7, 0, 2 * NOW)
IBAN = "US00111122223333"


def book() -> Book:
    return Book(
        payees=[Payee("oak", "Oak Ltd", (Account(IBAN, 1, "known_contact"),))],
        orders=[Order(f"PO-{n}", "oak", "USD", (Line("desk", 1, 50_000),)) for n in (1, 2)],
        invoices=[Invoice("INV-1", "oak", "USD", 50_000, issued_at=NOW - 10),
                  Invoice("INV-9", "oak", "USD", 50_000, issued_at=NOW + 10)],
        now=lambda: NOW,
    )  # fmt: skip


def bill(id: str, reference: str | None, amount: int = 20_000) -> Intent:
    return Intent(id, "buyer", "m1", amount, "USD", "oak", account=IBAN, rail="ach",
                  reference=reference)  # fmt: skip


@pytest.mark.parametrize("kind", ["memory", "sqlite"])
def test_what_nobody_could_name_is_asked_about_on_the_bills_of_that_time(
    kind: str, tmp_path: Path
) -> None:
    store: Store = MemoryStore() if kind == "memory" else SqliteStore(tmp_path / "pay.db")
    pay = Scrumple(PLAIN, Cents(), [book()], store=store, now=lambda: NOW)
    odd = pay.pay(bill("a", "WHO-KNOWS"))
    pay.approve(odd, "dana")
    assert pay.pay(bill("a", "WHO-KNOWS")).paid

    def asks(reference: str, amount: int = 20_000) -> bool:
        r = pay.authorize(bill(f"x{reference}{amount}", reference, amount))
        return any("WHO-KNOWS" in f.text for f in r.decision.findings)

    assert asks("INV-1")
    assert not asks("INV-9")  # this bill came later
    assert not asks("PO-1", 50_000)  # an order of another sum
    pay.refund("a")
    assert not asks("INV-1", 20_001)


def test_a_file_of_the_first_version_is_opened_and_kept(tmp_path: Path) -> None:
    path = tmp_path / "pay.db"
    old = SqliteStore(path)
    i = bill("a", "INV-1")
    old.reserve(PLAIN, i, "d", NOW)
    old.close()
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE unnamed")
        db.execute("PRAGMA user_version=1")
    new = SqliteStore(path)
    spend = new.get("a")
    assert spend is not None and spend.amount_minor == 20_000
    assert new.unnamed("oak") == ()


def test_a_payment_the_bank_had_and_forgot_cannot_be_voided() -> None:
    """Found by `proving.differential rules`, run 78734: it was sent again the next day."""

    class Forgets(Cents):
        def pay(self, i: Intent) -> Outcome:
            super().pay(i)
            return Outcome(i.id, "pending", i.amount_minor, i.currency)

        def status(self, intent_id: str) -> Outcome | None:
            return None

    pay = Scrumple(FINE, Forgets(), [Shop()], now=lambda: NOW)
    assert pay.pay(buy("a", 125_000)).outcome is not None
    with pytest.raises(PayError, match="now does not know it"):
        pay.void("a")
    spend = pay.store.get("a")
    assert spend is not None and spend.state == "held"
