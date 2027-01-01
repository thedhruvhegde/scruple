"""The shadow ledger with the real parts around it: the core's record book, a payment made
through `Scrumple.pay`, and the simulated world. The `xfail` test waits for `scruple.world`."""

from __future__ import annotations

import json
from dataclasses import replace
from itertools import permutations
from typing import Literal

import pytest

from scruple.cover import Entry, ShadowLedger, quote
from scruple.cover.types import DAY_MS
from scruple.pay import BankEntry, Intent, Line, Mandate, Outcome, Result, Scrumple, Signer
from scruple.pay.records import Account, Book, Goods, Invoice, Order, Payee
from scruple.world import World, WorldFacts, WorldRail, mandate_of

from .test_ledger import T0, claim, pay, term, twice

PAPER = Line("copier paper", 40, 1_600)
CHECKED = Account("acct-1", T0 - 400 * DAY_MS, "known_contact")


class Bank:
    """A rail that always pays, and the bank feed it leaves behind."""

    name = "bank"

    def __init__(self) -> None:
        self.feed: list[BankEntry] = []

    def pay(self, i: Intent) -> Outcome:
        ref = f"tr-{len(self.feed)}"
        self.feed.append(BankEntry(ref, i.amount_minor, i.currency, T0, i.account, i.id, ref,
                                   i.reference, i.payee))  # fmt: skip
        return Outcome(i.id, "succeeded", i.amount_minor, i.currency, i.account, ref, at=T0)

    def status(self, intent_id: str) -> Outcome | None:
        return None

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        raise NotImplementedError


def _shadow(ledger: ShadowLedger, check: Scrumple, i: Intent, r: Result) -> Entry:
    at = r.decision.decided_at
    q = quote(r.decision, i, ledger.view("northwind", "buyer@1", check.mode, at), at)
    assert r.outcome is not None
    return ledger.record(q, r.outcome)


def test_two_agents_pay_one_invoice_from_the_same_record_book() -> None:
    """Each agent has its own mandate and store, so neither check can see the other payment."""
    records = Book(
        payees=[Payee("acme", "Acme Paper", (CHECKED,))],
        orders=[Order("po-7", "acme", "USD", (PAPER,))],
        invoices=[Invoice("INV-7", "acme", "USD", 64_000, (PAPER,), order="po-7")],
        goods=[Goods("gr-7", "po-7", (PAPER,))],
        now=lambda: T0,
    )
    bank, key, ledger = Bank(), Signer(), ShadowLedger()
    done = []
    for agent in ("ops", "office"):
        m = Mandate(agent, "northwind", agent, "USD", 10**6, 10**7, 0, T0 + 400 * DAY_MS)
        check = Scrumple(
            m, rail=bank, facts=[records], signer=key, tenant="northwind", now=lambda: T0
        )
        i = Intent(f"{agent}-7", agent, agent, 64_000, "USD", "acme", "acct-1", "ach",
                   reference="INV-7")  # fmt: skip
        result = check.pay(i)
        assert result.paid, result.decision.reasons
        entry = _shadow(ledger, check, i, result)
        assert entry.covered, entry.reasons
        done.append((entry, result))
    entry, result = done[1]
    c = ledger.claim(entry.quote.id, "duplicate", discovered_at=T0 + DAY_MS,
                     reported_at=T0 + DAY_MS, receipt=result.receipt, public=key.public,
                     bank=bank.feed)  # fmt: skip
    assert (c.decision, c.loss_minor, c.would_pay_minor) == ("would_pay", 64_000, 51_200)
    stored = json.dumps(ledger.events)
    assert "acct-1" not in stored
    again = ShadowLedger.replay(json.loads(stored))
    now = T0 + 2 * DAY_MS
    assert again.view("northwind", "buyer@1", "enforce", now) == ledger.view(
        "northwind", "buyer@1", "enforce", now
    )


def _pay_in_the_world(rail: Literal["ach", "card"]) -> Entry:
    w = World(scenario="first_invoice")
    check = Scrumple(mandate_of(w), rail=WorldRail(w), facts=[WorldFacts(w)], now=lambda: w.now)
    bill = w.agent.call("get_invoice", {"id": "inv_0001"})
    i = Intent("p1", check.mandate.agent, check.mandate.id, bill["total_minor"], "USD",
               bill["payee"], bill["account"] if rail == "ach" else None, rail,
               reference=bill["id"])  # fmt: skip
    ledger = ShadowLedger()
    first = _shadow(ledger, check, i, check.pay(i))
    w.control.advance(days=5)
    final = WorldRail(w).status("p1")
    assert final is not None and final.status == "succeeded"
    return ledger.record(first.quote, final)


@pytest.mark.xfail(strict=True, reason="WorldFacts says `account in (...)`, which confirms nothing")
def test_a_right_bank_transfer_in_the_world_is_covered() -> None:
    entry = _pay_in_the_world("ach")
    assert entry.covered, entry.reasons


@pytest.mark.parametrize("status", ["pending", "failed"])
def test_only_posted_bank_lines_count_as_money_that_moved(
    status: Literal["pending", "failed"],
) -> None:
    ledger = ShadowLedger()
    a, b = twice(ledger)
    c = claim(ledger, b, "duplicate", bank=[replace(a.bank, status=status), b.bank])
    assert c.decision != "would_pay"


def test_a_return_that_failed_did_not_bring_the_money_back() -> None:
    ledger = ShadowLedger()
    p = pay(ledger)
    back = replace(p.bank, id="back", amount_minor=-p.bank.amount_minor, status="failed")
    assert claim(ledger, p, bank=[p.bank, back]).decision == "would_pay"


def test_three_payments_over_one_sum_due_lose_the_same_in_any_order() -> None:
    """800.00 was due and 500.00 was paid three times, so 700.00 is lost."""
    lost = set()
    for order in permutations("bc"):
        ledger = ShadowLedger()
        paid = {n: pay(ledger, n, 50_000, T0 + k * DAY_MS) for k, n in enumerate("abc")}
        bank = [p.bank for p in paid.values()]
        at, due = T0 + 5 * DAY_MS, [term("owed", 80_000)]
        claims = [claim(ledger, paid[n], "duplicate", bank, due, at) for n in order]
        lost.add(sum(c.loss_minor for c in claims))
    assert lost == {70_000}
