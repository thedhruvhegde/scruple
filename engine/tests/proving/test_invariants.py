from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from scruple.pay import Intent, Mandate, MemoryStore, Outcome, Receipt, Scrumple, Signer
from scruple.proving.bank import Bank
from scruple.proving.invariants import broken, moved_in
from scruple.proving.trace import BILL, BOOK, DUE, MANDATE
from scruple.proving.types import Moved
from scruple.world import World, WorldRail
from scruple.world.scenarios import make_scenario
from scruple.world.types import DAY, HOUR, START

SIGNER = Signer.from_seed(b"rules")
ONE = Moved("a", 10_000, "USD", "oak", "US1000200", "PO-1", START)
PART = replace(ONE, intent="b", amount_minor=30_000, reference="PO-2")
REST = replace(PART, intent="c", reference="po 2", at=START + 1)


def asked(*moved: Moved, mandate: Mandate = MANDATE) -> tuple[Receipt, ...]:
    """What a payer gets who asks for these payments and never sends one."""
    at = [START]
    pay = Scrumple(mandate, facts=[BOOK], signer=SIGNER, now=lambda: at[0])
    for m in moved:
        at[0] = m.at
        pay.authorize(replace(BILL, id=m.intent, amount_minor=m.amount_minor, payee=m.payee,
                              reference=m.reference, account=m.account))  # fmt: skip
    return tuple(pay.receipts)


def rules(
    moved: Sequence[Moved],
    receipts: Sequence[Receipt],
    left: int | None = None,
    mandate: Mandate = MANDATE,
) -> tuple[str, ...]:
    return broken(moved, receipts, SIGNER.public, mandate, left)


def back(m: Moved, amount: int | None = None) -> Moved:
    return replace(m, amount_minor=-(m.amount_minor if amount is None else amount))


def test_a_good_run_breaks_nothing() -> None:
    moved = (ONE, PART, REST)  # two parts of one bill, which the record of the order allows
    assert rules(moved, asked(*moved), 30_000) == ()


def test_money_without_a_yes_for_it() -> None:
    yes = asked(ONE)
    for other in (
        replace(ONE, amount_minor=10_001), replace(ONE, payee="zinc"), replace(ONE, intent="b"),
        replace(ONE, account="GB3000400"), replace(ONE, account=None),
        replace(ONE, currency="EUR"), replace(ONE, at=START - 1),
    ):  # fmt: skip
        assert "no_yes" in rules([other], yes)
    assert rules([replace(ONE, amount_minor=9_000)], yes) == ()  # a bank may take less


def test_a_hold_is_not_a_yes() -> None:
    receipts = asked(ONE, mandate=replace(MANDATE, ask_over_minor=1))
    assert rules([ONE], receipts) == ("no_yes",)


def test_one_id_is_paid_again_only_after_all_of_it_came_back() -> None:
    yes, later = asked(ONE), replace(ONE, at=START + 1)
    assert rules([ONE, later], yes) == ("paid_twice",)
    assert rules([ONE, back(ONE, 9_999), later], yes) == ("paid_twice",)
    assert rules([ONE, back(ONE), later], yes) == ()


def test_one_bill_under_two_ids_is_paid_twice_when_nobody_said_what_is_owed() -> None:
    bare = Scrumple(MANDATE, signer=SIGNER, now=lambda: START)
    bare.authorize(BILL)
    assert "paid_twice" in rules([ONE, replace(ONE, intent="b")], bare.receipts)


def test_a_bill_paid_twice_in_approved_parts() -> None:
    """V2. The approvals agree with each other, so only what is owed shows it."""
    again = replace(REST, intent="d", at=START + 2)
    yes = (*asked(PART, REST), *asked(again))  # the second shop forgot what was paid
    for moved, bad in (([PART, REST], False), ([PART, REST, again], True),
                       ([PART, REST, back(REST), again], False)):  # fmt: skip
        found = broken(moved, yes, SIGNER.public, MANDATE, None, DUE)
        assert ("over_owed" in found) is bad
        assert "paid_twice" not in found


def test_the_budget_for_life_and_by_period() -> None:
    m = replace(MANDATE, total_minor=40_000)
    later = replace(PART, at=START + HOUR)
    assert "over_budget" in rules([ONE, later, replace(REST, at=START + 2 * HOUR)], (), None, m)
    assert "over_budget" not in rules([ONE, back(ONE), later, back(later), REST], (), None, m)
    rolling = replace(m, total_minor=30_000, period_ms=HOUR)
    assert "over_budget" not in rules([ONE, later], (), None, rolling)
    assert "over_budget" in rules([ONE, replace(later, at=later.at - 1)], (), None, rolling)


def test_money_spent_under_another_mandate_is_not_this_ones() -> None:
    other = replace(MANDATE, id="m2", total_minor=5_000)
    assert "over_budget" not in rules([ONE], asked(ONE), None, other)


def test_a_store_that_forgot_money_and_a_chain_with_a_gap() -> None:
    yes = asked(ONE, PART)
    assert rules([ONE], yes, 90_001) == ("lost_money",)
    assert rules([ONE], yes, 50_000) == ()  # too little room is safe
    assert rules([], yes[1:]) == ("bad_chain",)


def test_what_moved_in_the_world() -> None:
    w = World(seed=5, scenario=make_scenario(5, "received", 1, "clear"))
    inv = next(iter(w.tables["invoices"].values()))
    i = replace(BILL, mandate="m_1", amount_minor=inv["total_minor"], payee=inv["payee"],
                account=inv["account"], reference=inv["id"])  # fmt: skip
    rail = WorldRail(w)
    rail.pay(i)
    rail.pay(i)
    at = w.now
    want = Moved("a", i.amount_minor, "USD", i.payee, i.account, i.reference, moved_in(w)[0].at)
    assert moved_in(w) == (want,)
    w.control.advance(ms=3 * DAY)
    rail.refund("a", 1, "why")
    w.control.advance(ms=30 * DAY)
    sent, came_back = moved_in(w)
    assert (sent, came_back.amount_minor) == (want, -1)
    assert came_back.at > at


def test_a_bank_that_pays_twice_is_caught_end_to_end() -> None:
    """The check relies on the bank to know an id again. This one does not."""

    class Forgetful(Bank):
        def pay(self, intent: Intent) -> Outcome:
            self._made.clear()
            return super().pay(intent)

    bank = Forgetful(lambda: START)
    pay = Scrumple(MANDATE, bank, [BOOK], store=MemoryStore(), signer=SIGNER, now=lambda: START)
    assert pay.pay(BILL).paid
    bank.pay(BILL)
    assert rules(bank.moved, pay.receipts) == ("paid_twice",)
