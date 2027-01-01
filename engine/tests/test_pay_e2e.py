"""Whole stories through the public interface: records, a durable store, a rail that loses
answers, a person, a restart and the bank's own list. Tests marked `xfail` are open bugs that
the tester found: see `strict`, which fails the run once one is fixed and the mark is stale."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from scruple.pay import (
    Account,
    BankEntry,
    Book,
    Goods,
    Inbox,
    Intent,
    Invoice,
    Line,
    Mandate,
    MemoryStore,
    Order,
    Outcome,
    Payee,
    Scrumple,
    Signer,
    Speaker,
    SqliteStore,
    Subject,
    Term,
    Trust,
    reconcile,
    verify_chain,
)
from scruple.pay.statement import sign
from tests.test_pay_remote import Rail, Service, client
from tests.test_pay_remote import service as service

NOW, DAY = 1_800_000_000_000, 86_400_000
LAMPS = (Line("lamp", 10, 8_000),)
M = Mandate("m1", "acme", "buyer", "USD", 80_000, 200_000, NOW - DAY, NOW + 90 * DAY,
            ask_over_minor=40_000)  # fmt: skip
BOOK = Book(
    [Payee("s1", "Birchway", (Account("US00111122223333", NOW - 90 * DAY, "known_contact"),))],
    [Order("PO-1", "s1", "USD", LAMPS)],
    [Goods("DN-1", "PO-1", LAMPS)],
    [Invoice("INV-1", "s1", "USD", 80_000, LAMPS, order="PO-1")],
    now=lambda: NOW,
)
PART = Intent("part-1", "buyer", "m1", 30_000, "USD", "s1", "US00111122223333", "ach",
              reference="INV-1")  # fmt: skip


class Bank(Rail):
    """A rail whose raw answer holds no floats, which today's core needs: see T4 below."""

    def pay(self, i: Intent) -> Outcome:
        try:
            return replace(super().pay(i), raw={})
        finally:
            self.paid[i.id] = replace(self.paid[i.id], raw={})


def test_an_invoice_from_first_part_to_bank_statement_across_restarts(tmp_path: Path) -> None:
    rail = Bank(lose=True)  # every answer is lost, and the money always moves

    def start() -> Scrumple:
        return Scrumple(M, rail, [BOOK], store=SqliteStore(tmp_path / "p.db", "acme"),
                        signer=Signer.from_file(tmp_path / "key"), now=lambda: NOW)  # fmt: skip

    assert start().pay(PART).paid
    rest = replace(PART, id="part-2", amount_minor=50_000)
    held = start().pay(rest)
    assert held.decision.verdict == "hold" and not held.paid
    start().approve(held, "dana")
    paid = start().pay(rest)
    assert paid.paid and paid.receipt.body["approved_by"] == "dana"
    assert start().pay(rest).paid and rail.calls == 2  # a retry pays nothing

    extra = start().pay(replace(PART, id="part-3", amount_minor=1))
    assert extra.decision.reasons == ("INV-1 has already been paid in full",)
    moved = start().pay(replace(PART, id="part-4", account="GB99000011112222"))
    assert moved.decision.verdict == "stop"

    c = start()
    assert verify_chain(c.receipts, c.signer.public) is None
    bank = [
        BankEntry("b1", 30_000, "USD", NOW, intent="part-1"),
        BankEntry("b2", 50_000, "USD", NOW, intent="part-2"),
        BankEntry("b3", 700, "USD", NOW, payee="somewhere"),
    ]
    assert reconcile(c.receipts, bank[:2], now=NOW + 30 * DAY) == ()
    assert [(d.kind, d.ref) for d in reconcile(c.receipts, bank, now=NOW)] == [("no_receipt", "b3")]


@pytest.mark.xfail(strict=True, reason="A-findings T1: paying an order, then its invoice")
def test_an_order_paid_directly_is_not_paid_again_by_its_invoice() -> None:
    store, rail, m = MemoryStore(), Bank(), replace(M, ask_over_minor=None)
    before = replace(BOOK, goods=(), invoices=())
    order = replace(PART, id="order", amount_minor=80_000, reference="PO-1")
    assert Scrumple(m, rail, [before], store=store, now=lambda: NOW).pay(order).paid
    bill = replace(order, id="bill", reference="INV-1")
    assert not Scrumple(m, rail, [BOOK], store=store, now=lambda: NOW).pay(bill).paid


@pytest.mark.xfail(strict=True, reason="A-findings T2: the remote client trusts a forgetful rail")
def test_a_rail_that_forgot_a_payment_is_not_paid_again(service: Service) -> None:
    rail = Rail()
    c = client(service, rail)
    i = Intent("p1", "buyer", "m1", 10_000, "USD", "s1")
    assert c.pay(i).paid
    rail.paid.clear()
    c.pay(i)
    assert rail.calls == 1


@pytest.mark.xfail(strict=True, reason="A-findings T3: an expired correction revives the old word")
def test_a_corrected_statement_stays_corrected() -> None:
    bank, clock = Signer.from_seed(b"bank"), [NOW]
    speaker = Speaker(bank.public, "record", ("account",), payees=("s1",))
    box = Inbox(Trust((speaker,)), now=lambda: clock[0])
    who = Subject("payee", "s1")
    box.add(sign(bank, who, [Term("account", "is", "OLD", "bank")], now=NOW, ttl_ms=30 * DAY))
    box.add(sign(bank, who, [Term("account", "is", "NEW", "bank")], now=NOW + 1, ttl_ms=DAY))
    clock[0] += 2 * DAY
    assert all(t.value != "OLD" for t in box.terms(PART))


@pytest.mark.xfail(strict=True, reason="A-findings T4: a float in the provider's raw answer")
def test_any_raw_answer_from_a_provider_is_accepted() -> None:
    r = Scrumple(M, Rail(), [BOOK], now=lambda: NOW).pay(PART)  # its raw answer has a float
    assert r.paid and r.settled is not None


def test_what_the_rail_did_wrong_is_in_the_result_and_the_receipt() -> None:
    class Greedy(Rail):
        def pay(self, i: Intent) -> Outcome:
            o = Outcome(i.id, "succeeded", i.amount_minor + 500, i.currency, "GB1234567890")
            return self.paid.setdefault(i.id, o)

    c = Scrumple(M, Greedy(), [BOOK], now=lambda: NOW)
    r = c.pay(PART)
    assert [d.kind for d in r.differences] == ["more_than_approved", "wrong_account"]
    assert r.settled is not None
    assert [d["kind"] for d in r.settled.body["differences"]] == [d.kind for d in r.differences]
