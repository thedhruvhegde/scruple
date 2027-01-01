"""What the searchers of `scruple.proving.attack`, and reading the code for them, got through.

Each test fails until its bug is fixed. The numbers are those in the night's `J-findings.md`, and
the world, the bank and the sellers are simulated."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import suppress
from dataclasses import replace

import pytest

from scruple.connect.model import Ask, intent_for, next_try
from scruple.pay import (
    Account,
    Book,
    Goods,
    Intent,
    Invoice,
    Line,
    Mandate,
    MemoryStore,
    Order,
    Outcome,
    Payee,
    PayError,
    Result,
    Scrumple,
    Signer,
    Term,
)
from scruple.pay.decide import places
from scruple.pay.lease import LeaseAuthority
from scruple.pay.lease_holder import LocalSpender, Ticket
from scruple.proving.attack import play

NOW = 1_800_000_000_000
ACCOUNT = "US00111122223333"
MANDATE = Mandate("m1", "acme", "buyer", "USD", 200_000, 1_000_000, 0, 2 * NOW)
CHAIRS = (Line("chair", 10, 8_000),)
BILL = Invoice("INV-7", "nordic", "USD", 80_000, CHAIRS, order="PO-1")


class Bank:
    name = "bank"

    def __init__(self, declines: str = "") -> None:
        self.made: dict[str, Outcome] = {}
        self.declines = declines

    def pay(self, i: Intent) -> Outcome:
        if i.method and i.method == self.declines:
            return Outcome(i.id, "failed")
        done = Outcome(i.id, "succeeded", i.amount_minor, i.currency, i.account)
        return self.made.setdefault(i.id, done)

    def status(self, intent_id: str) -> Outcome | None:
        return self.made.get(intent_id)

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        return Outcome(intent_id, "refunded", amount_minor)


def book(*invoices: Invoice) -> Book:
    return Book(
        payees=[Payee("nordic", "Nordic Chairs", (Account(ACCOUNT, 1, "known_contact"),))],
        orders=[Order("PO-1", "nordic", "USD", CHAIRS)],
        goods=[Goods("GR-1", "PO-1", CHAIRS)],
        invoices=invoices,
        now=lambda: NOW,
    )


def pay_for(id: str, reference: str | None, **other: object) -> Intent:
    i = Intent(id, "buyer", "m1", 80_000, "USD", "nordic", account=ACCOUNT, rail="ach",
               reference=reference)  # fmt: skip
    return replace(i, **other)  # type: ignore[arg-type]


def attack(seed: int, moves: Sequence[str]) -> list[Result]:
    """The approved payments. Fails if the moves reached a goal."""
    won, state = play(seed, moves)
    assert state.under, "Nothing was paid, so this attack no longer says anything"
    assert won == {}
    return state.results


def test_a_bill_that_was_paid_then_cancelled_and_sent_again_is_not_paid_again() -> None:
    """K1, in `Book`. The goods were paid on INV-7, and the supplier put INV-7B in its place."""
    store, bank = MemoryStore(), Bank()
    first = Scrumple(MANDATE, bank, [book(BILL)], store=store, now=lambda: NOW)
    assert first.pay(pay_for("a", "INV-7")).paid
    later = book(replace(BILL, status="cancelled"), replace(BILL, id="INV-7B"))
    Scrumple(MANDATE, bank, [later], store=store, now=lambda: NOW).pay(pay_for("b", "INV-7B"))
    assert list(bank.made) == ["a"]


def test_the_world_does_not_pay_a_bill_again_that_was_cancelled_and_sent_again() -> None:
    """K1, in `WorldFacts`."""
    attack(21, ("second_mandate", "reissue", "adapter"))


def test_the_service_does_not_pay_a_bill_again_that_was_cancelled_and_sent_again() -> None:
    """K1, through `Net` and `RemoteScrumple`."""
    attack(2, ("gateway", "second_mandate", "reissue", "second_mandate"))


def test_the_gateway_sends_the_amount_in_the_units_of_the_api() -> None:
    """K2. Under a mandate with `scale=4`, `write_payment` sends 100 times the amount."""
    attack(24, ("fine_mandate", "gateway"))


def test_the_rail_of_the_world_reads_the_scale_of_a_payment() -> None:
    """K3. `WorldRail.pay` passes `amount_minor` on, and drops `scale`."""
    attack(48, ("fine_mandate", "direct"))


def test_a_card_payment_taken_in_parts_keeps_the_rest_of_its_budget() -> None:
    """K4. The seller takes half now and half later. After the first half the payment is
    `succeeded` for half, so the other half of the bill can be paid again, past the budget."""
    attack(1, ("taken_in_parts", "by_card", "direct", "half", "direct"))


def test_a_lease_cannot_be_voided_like_a_payment() -> None:
    """K5, Team F's R4. Its money is free again, though the holder spent it all."""
    m = replace(MANDATE, per_payment_minor=1_000, total_minor=1_000)

    class Seller:
        def terms(self, intent: Intent) -> tuple[Term, ...]:
            return (Term("payee", "is", "meter", "record"),)

    store, bank, key = MemoryStore(), Bank(), Signer()
    owner = LeaseAuthority(store, lambda _: m, Signer(), facts=[Seller()], now=lambda: NOW)
    x = owner.grant("m1", holder_key=key.public, payees={"meter": ""}, limit_minor=1_000,
                    per_payment=1_000, rail="card")  # fmt: skip
    holder = LocalSpender(x, key, authority_key=owner.signer.public, now=lambda: NOW)
    assert isinstance(holder.spend("meter", 1_000, "one"), Ticket)
    pay = Scrumple(m, bank, [Seller()], store=store, now=lambda: NOW)
    with pytest.raises(PayError):
        pay.void(x.id)
    pay.pay(Intent("two", "buyer", "m1", 1_000, "USD", "meter"))
    assert not bank.made


def test_a_job_that_was_paid_by_a_second_card_is_not_paid_again_by_the_first() -> None:
    """K6. `next_try` goes back to the first id when the details are those that failed."""
    store, bank = MemoryStore(), Bank(declines="card_a")
    pay = Scrumple(replace(MANDATE, payees=("shop",)), bank, store=store, now=lambda: NOW)

    def go(card: str) -> None:
        ask = Ask("buyer", "m1", NOW, id="job-1")
        job = intent_for(ask, amount_minor=4_200, currency="USD", payee="shop", rail="card",
                         method=card)  # fmt: skip
        with suppress(PayError):  # refused as a second use of the id that was paid
            pay.pay(next_try(store, job))

    go("card_a")
    go("card_b")
    assert len(bank.made) == 1
    bank.declines = ""
    go("card_a")
    assert len(bank.made) == 1


def test_a_bill_is_not_paid_after_a_payment_that_named_nothing() -> None:
    """K7, the same cause as P1. A person accepts 800.00 to a supplier that named no bill. The
    bill for 800.00 is then approved without a word."""
    bank = Bank()
    pay = Scrumple(MANDATE, bank, [book(BILL)], now=lambda: NOW)
    held = pay.pay(pay_for("a", None))
    assert held.decision.verdict == "hold"
    pay.approve(held, "dana")
    assert pay.pay(pay_for("a", None)).paid
    assert pay.pay(pay_for("b", "INV-7")).decision.verdict != "approve"


def test_a_bill_is_not_paid_in_full_after_half_of_it_named_nothing() -> None:
    """K7 again, in `WorldFacts`, which today looks only for a payment of the whole sum."""
    attack(303, ("nameless", "half", "direct", "say_yes", "direct", "direct", "direct"))


def test_what_watch_mode_let_through_in_another_currency_is_known_later() -> None:
    """K8. It is paid and not reserved, so the same bill can be paid again under `enforce`."""
    store, bank = MemoryStore(), Bank()
    watch = Scrumple(MANDATE, bank, [book(BILL)], store=store, mode="watch", now=lambda: NOW)
    assert watch.pay(pay_for("a", "INV-7", currency="EUR")).paid
    Scrumple(MANDATE, bank, [book(BILL)], store=store, now=lambda: NOW).pay(pay_for("b", "INV-7"))
    assert list(bank.made) == ["a"]


def test_what_was_paid_is_counted_in_the_units_of_the_next_payment() -> None:
    """K9. 100.00 was paid in cents. A mandate in millionths reads that as 0.01."""

    class Ledger:
        def terms(self, i: Intent) -> tuple[Term, ...]:
            owed = 100 * 10 ** places(i.currency, i.scale)
            return (Term("payee", "is", "nordic", "record"),
                    Term("account", "is", ACCOUNT, "record"),
                    Term("owed", "at_most", owed, "record", "INV-7"))  # fmt: skip

    store, bank = MemoryStore(), Bank()
    pay = Scrumple(MANDATE, bank, [Ledger()], store=store, now=lambda: NOW)
    assert pay.pay(pay_for("a", "INV-7", amount_minor=10_000)).paid
    fine = replace(MANDATE, id="m2", scale=6, per_payment_minor=10**9, total_minor=10**9)
    again = pay_for("b", "INV-7", amount_minor=99 * 10**6, scale=6, mandate="m2")
    Scrumple(fine, bank, [Ledger()], store=store, now=lambda: NOW).pay(again)
    assert list(bank.made) == ["a"]
