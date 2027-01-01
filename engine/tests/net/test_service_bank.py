"""After the payment: the agent's word, the bank's lines, and what nobody can explain."""

from __future__ import annotations

from dataclasses import replace

from scruple.pay import Outcome, Spend

from .test_service import refused
from .world import ACCOUNT, AGENT, ANA, DAY, FEED, MINUTE, NOW, World, intent, line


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
