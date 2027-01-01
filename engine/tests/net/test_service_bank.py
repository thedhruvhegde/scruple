"""After the payment: the agent's word, the bank's lines, and what nobody can explain."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from scruple.pay import Outcome, Spend

from .test_service import refused
from .world import ACCOUNT, AGENT, ANA, DAY, ERP, FEED, MINUTE, NOW, World, intent, line, why


def spend(w: World, id: str = "p1") -> Spend:
    with w.db.begin("acme", write=False) as tx:
        s = tx.get(id)
    assert s is not None
    return s


def test_an_agent_can_use_budget_up_and_never_give_it_back(w: World) -> None:
    w.ask()
    for status in ("failed", "voided"):
        answer = w.net.outcome(AGENT, "p1", Outcome("p1", status))
        assert answer["budget"] == "held"
    w.paid(amount=1)  # paid one cent, it says
    assert spend(w).net_minor == 10_000
    w.net.outcome(AGENT, "p1", Outcome("p1", "refunded", 10_000, "USD"))
    assert spend(w).net_minor == 10_000
    w.paid(amount=12_000)
    assert spend(w).net_minor == 12_000
    assert "more_than_approved" in w.differences()


def test_hearing_the_same_outcome_again_changes_nothing(w: World) -> None:
    w.ask()
    first = w.paid(rail_ref="ch_1")
    w.at += MINUTE
    assert w.paid(rail_ref="ch_1") == first
    assert first["settled"]["body"]["decision"]
    assert w.events().count("outcome.recorded") == 1


def test_only_the_agent_that_asked_may_report(w: World) -> None:
    w.ask()
    with refused("wrong_agent"):
        w.net.outcome(ANA, "p1", Outcome("p1", "succeeded", 10_000, "USD"))
    with refused("id_mismatch"):
        w.net.outcome(AGENT, "p1", Outcome("p2", "succeeded", 10_000, "USD"))
    with refused("bad_input"):
        w.net.outcome(AGENT, "p1", Outcome("p1", "refunded", -1, "USD"))


def test_the_rails_raw_answer_is_never_kept(w: World) -> None:
    w.ask()
    o = Outcome("p1", "succeeded", 10_000, "USD", ACCOUNT, raw={"secret": ACCOUNT})
    w.net.outcome(AGENT, "p1", o)
    with w.db.begin("acme", write=False) as tx:
        doc = tx.doc("authorization", "p1")
    assert doc is not None
    assert "secret" not in str(doc.body)
    assert doc.body["outcome"]["account"] == "****6789"


def test_a_person_gives_the_budget_back_once_the_approval_is_dead(w: World) -> None:
    w.ask()
    w.net.void(AGENT, "p1")
    with refused("self_approval"):
        w.net.release(AGENT, "p1")
    with refused("still_valid"):
        w.net.release(ANA, "p1")
    w.at += 11 * MINUTE
    released = w.net.release(ANA, "p1", "The bank has no such payment")
    assert (released["status"], released["budget"]) == ("voided", "released")
    assert released["settled"]["body"]["said_by"] == "principal"
    with refused("nothing_held"):
        w.net.release(ANA, "p1")
    again = w.ask()  # the same payment may now be tried again
    assert (again["status"], again["fresh"], again["budget"]) == ("approved", True, "held")


def test_money_that_moved_cannot_be_released(w: World) -> None:
    w.ask()
    w.paid()
    w.at += 11 * MINUTE
    with refused("already_settled"):
        w.net.release(ANA, "p1")


def test_money_that_moves_after_a_release_counts_again(w: World) -> None:
    w.ask()
    w.at += 11 * MINUTE
    w.net.release(ANA, "p1")
    w.bank(line("b1", 10_000, intent="p1"))
    assert spend(w).net_minor == 10_000
    assert w.differences() == ["not_approved"]


def test_the_bank_shows_an_overcharge(w: World) -> None:
    w.ask()
    w.paid(rail_ref="ch_1")
    assert w.bank(line("b1", 13_000, rail_ref="ch_1"))["differences"] == 1
    assert w.differences() == ["more_than_approved"]
    assert spend(w).net_minor == 13_000
    w.bank(line("b2", -3_000, rail_ref="ch_1"))
    assert spend(w).net_minor == 10_000


def test_a_small_line_cannot_shrink_a_large_payment(w: World) -> None:
    w.ask(amount=20_000)
    w.paid(amount=20_000)
    w.at += 9 * DAY
    w.bank(line("b1", 1, intent="p1", at=NOW + 9 * DAY))
    assert spend(w).net_minor == 20_000
    assert w.differences() == ["less_than_approved"]


def test_a_return_gives_budget_back_only_for_money_that_left(w: World) -> None:
    w.ask()
    w.bank(line("b1", -10_000, intent="p1"))
    assert spend(w).net_minor == 10_000
    w.bank(line("b2", 10_000, intent="p1"))
    assert spend(w).net_minor == 0


def test_money_nobody_asked_for(w: World) -> None:
    w.bank(line("b1", 5_000, payee="mars", reference="X-1", account="GB99OTHER00099887766"))
    (found,) = w.net.differences(ANA)["items"]
    assert (found["kind"], found["amount_minor"]) == ("no_receipt", 5_000)
    assert "GB99" not in str(found)
    assert w.events() == ["difference.found"]


def test_the_bank_may_speak_before_the_agent(w: World) -> None:
    w.ask(reference=None)
    w.bank(line("b1", 10_000, rail_ref="ch_1"))
    assert w.differences() == ["no_receipt"]
    w.paid(rail_ref="ch_1")
    assert w.differences() == []
    assert spend(w).state == "spent"


def test_a_line_finds_its_payment_by_the_invoice(w: World) -> None:
    w.ask("p1", 10_000, reference="INV-7")
    w.ask("p2", 30_000, reference="INV-8")
    assert w.bank(line("b1", 10_000, reference="inv 7"))["payments"] == ["p1"]
    assert w.bank(line("b2", 30_000, reference="INV-8"))["payments"] == ["p2"]
    assert w.differences() == ["not_approved"]  # p2 was still waiting for a person


def test_a_line_counts_once_and_cannot_be_rewritten(w: World) -> None:
    w.ask()
    paid = line("b1", 10_000, intent="p1", status="pending")
    assert w.bank(paid)["new"] == 1
    assert spend(w).state == "held"  # pending is not paid
    paid["status"] = "posted"
    assert w.bank(paid, paid)["new"] == 1
    assert w.bank(paid)["known"] == 1
    assert spend(w).net_minor == 10_000
    with refused("entry_changed"):
        w.bank({**paid, "amount_minor": 1})


def test_a_reported_payment_the_bank_never_shows(w: World) -> None:
    w.ask()
    w.paid()
    w.at += 30 * DAY
    assert w.net.tick("acme") == 0  # no bank feed, so nothing can be said
    w.bank(line("x", 1, payee="mars", at=NOW + 2 * DAY))
    w.net.tick("acme")
    assert "not_charged" not in w.differences()  # the feed has not come far enough
    w.bank(line("y", 1, payee="mars", at=NOW + 9 * DAY))
    assert w.net.tick("acme") == 1
    assert "not_charged" in w.differences()
    assert w.net.tick("acme") == 0
    w.bank(line("z", 10_000, intent="p1", at=NOW + 10 * DAY))
    assert "not_charged" not in w.differences()


def test_an_agent_cannot_hide_a_payment_with_a_date_in_the_future(w: World) -> None:
    w.ask()
    w.net.outcome(AGENT, "p1", Outcome("p1", "succeeded", 10_000, "USD", at=NOW + 900 * DAY))
    w.at += 9 * DAY
    w.bank(line("y", 1, payee="mars", at=NOW + 9 * DAY))
    w.net.tick("acme")
    assert "not_charged" in w.differences()


def test_amounts_finer_than_the_banks(w: World) -> None:
    w.mandate("m4", scale=4, two_over=None)
    i = replace(intent(amount=12_345), mandate="m4", scale=4)  # 1.2345 dollars
    assert w.net.authorize(AGENT, i)["status"] == "approved"
    w.net.bank_entries(FEED, [line("b1", 124, intent="p1")])
    assert spend(w).net_minor == 12_400


# --- money that left without a yes ----------------------------------------------------------


@pytest.mark.parametrize("named", [{"intent": "p1"}, {"reference": "INV-9"}])
def test_an_invoice_paid_around_us_is_not_paid_again(w: World, named: dict[str, Any]) -> None:
    assert w.ask("p1", reference="INV-9", account="GB11WRONG")["status"] == "stopped"
    w.bank(line("b1", 10_000, **named))
    again = w.ask("p2", reference="INV-9")
    assert again["status"] == "stopped"
    assert any("already been paid" in t for t in why(again))


def test_a_bill_paid_by_hand_after_the_agent_named_the_wrong_supplier(w: World) -> None:
    w.payee("s2", "Birch Paper", "GB22BIRCH0000054321")
    w.net.put_record(ERP, "order", "INV-9", {"payee": "s1", "currency": "USD", "lines": [],
                                             "total_minor": 10_000})  # fmt: skip
    wrong = w.ask("p1", payee="s2", account="GB22BIRCH0000054321", reference="INV-9")
    assert wrong["status"] == "stopped"
    w.bank(line("b1", 10_000, reference="INV-9"))
    assert w.ask("p2", reference="INV-9")["status"] == "stopped"


def test_money_that_left_without_approval_uses_up_the_mandate(w: World) -> None:
    w.held("h3", 20_001)
    for n in range(3):
        w.held(f"h{n}", 30_000)
    for n in range(3):
        w.bank(line(f"b{n}", 30_000, intent=f"h{n}"))
    w.paid("h3", 20_001)  # here only the agent says so
    assert w.ask("q")["status"] == "stopped"
    assert w.differences() == ["not_approved"] * 4
    # a person's yes that comes too late still sends nothing
    for h in w.net.holds(ANA)["items"]:
        w.net.approve(ANA, h["id"])
    assert not any(w.ask(f"h{n}", 30_000)["fresh"] for n in range(3))
    assert not w.ask("h3", 20_001)["fresh"]


def test_a_stopped_payment_in_another_currency_still_counts_as_paid(w: World) -> None:
    euros = replace(intent("p1", reference="INV-9"), currency="EUR")
    assert w.net.authorize(AGENT, euros)["status"] == "stopped"
    w.bank({**line("b1", 10_000, intent="p1"), "currency": "EUR"})
    w.net.put_record(ERP, "order", "INV-9", {"payee": "s1", "currency": "USD", "lines": [],
                                             "total_minor": 10_000})  # fmt: skip
    assert any("in another currency" in t for t in why(w.ask("p2", reference="INV-9")))


# --- money back -----------------------------------------------------------------------------


def test_a_customers_credit_does_not_refund_a_supplier(w: World) -> None:
    w.ask(reference="1001")
    w.bank(line("b1", 10_000, intent="p1"))
    assert w.bank(line("c1", -10_000, reference="1001"))["differences"] == 1
    assert w.differences() == ["no_receipt"]
    assert spend(w).net_minor == 10_000
    assert w.ask("p2", reference="1001")["status"] == "stopped"
    w.bank(line("b2", -10_000, reference="1001", payee="s1"))  # the supplier sent it back
    assert w.ask("p3", reference="1001")["status"] == "approved"


def test_an_agent_cannot_claim_a_strangers_credit(w: World) -> None:
    w.ask()
    w.bank(line("b1", 10_000, intent="p1"), line("c1", -10_000, rail_ref="tr_9", payee="cust"))
    w.paid(rail_ref="tr_9")
    assert spend(w).net_minor == 10_000
    assert w.differences() == ["no_receipt"]


def test_a_refund_may_come_before_its_charge(w: World) -> None:
    w.ask(reference=None)
    w.bank(line("b2", -4_000, rail_ref="ch_1"))
    w.bank(line("b1", 10_000, intent="p1", rail_ref="ch_1"))
    assert spend(w).net_minor == 6_000
    assert "no_receipt" not in w.differences()


# --- a feed with mistakes in it -------------------------------------------------------------


def test_a_line_with_a_wrong_date_does_not_move_the_feed(w: World) -> None:
    w.ask()
    w.paid()
    w.bank(line("b1", 5, payee="mars", at=NOW + 400 * DAY))
    w.net.tick("acme")
    assert w.differences() == ["no_receipt"]
    with refused("bad_input"):
        w.bank(line("b2", 5, at=-5))


def test_an_amount_no_database_can_hold(w: World) -> None:
    w.mandate("m2", None, currency="USDC", scale=18, ask_over_minor=None)
    i = replace(intent(), mandate="m2", currency="USDC", scale=18, rail="stablecoin")
    w.net.authorize(AGENT, i)
    w.bank({**line("b1", 10_000_000, intent="p1"), "currency": "USDC"})
    assert spend(w).net_minor == 2**53 - 1


def test_a_void_does_not_hide_a_payment_the_bank_shows(w: World) -> None:
    w.ask()
    w.bank(line("b1", 10_000, intent="p1"))
    answer = w.net.void(AGENT, "p1")
    assert (answer["status"], answer["budget"]) == ("approved", "spent")
    assert w.differences() == ["not_approved"]


def test_a_difference_without_a_payment_says_so(w: World) -> None:
    w.bank(line("b1", 5, payee="mars"))
    assert w.net.differences(ANA)["items"][0]["intent"] is None


def test_housekeeping_holds_the_lock_for_a_page_at_a_time(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w.mandate(total_minor=10**9)
    for n in range(7):
        w.ask(f"p{n}", 100)
        w.paid(f"p{n}", 100)
    compared, real = list[str](), w.net._compare
    writes, begin = list[bool](), w.db.begin

    def compare(tx: Any, id: str, now: int) -> Any:
        compared.append(id)
        return real(tx, id, now)

    def begun(tenant: str, *, write: bool = True) -> Any:
        writes.append(write)
        return begin(tenant, write=write)

    monkeypatch.setattr("scruple.net.bank.PAGE", 3)
    monkeypatch.setattr(w.net, "_compare", compare)
    monkeypatch.setattr(w.db, "begin", begun)
    w.at += 30 * DAY
    assert w.net.tick("acme") == 0
    assert (compared, writes) == ([], [False])  # no bank feed: nothing to look at, no lock
    w.bank(line("y", 1, payee="mars", at=NOW + 9 * DAY))
    writes.clear()
    assert w.net.tick("acme") == 7
    assert writes == [False, True, True, True]
    w.bank(line("z", 1, payee="mars", at=NOW + 20 * DAY))
    assert w.net.tick("acme") == 0
    assert len(compared) == 7  # each of them is looked at once
