"""Held payments: who may answer, how many, for how long, and what a yes is worth."""

from __future__ import annotations

from typing import Any

import pytest

from scruple.integrations.signing import LinkSigner
from scruple.net.model import Caller
from scruple.net.service import Net

from .test_service import refused
from .world import ANA, BEN, DAY, ERP, MINUTE, OWNER, World, line, why


def test_a_yes_lets_the_agent_pay_once(w: World) -> None:
    hold = w.held()
    shown = w.net.hold(ANA, hold)
    assert shown["payee_name"] == "Oak Furniture"
    assert shown["intent"]["account"] == "****6789"
    assert shown["needed"] == 1
    assert w.ask(amount=30_000)["replayed"]  # asking again does not bother anybody twice
    assert w.net.holds(ANA)["items"] == [shown]

    answered = w.net.approve(ANA, hold, note="Checked with Oak")
    assert answered["state"] == "approved"
    assert answered["votes"][0]["by"] == "ana"
    answer = w.ask(amount=30_000)
    assert (answer["status"], answer["fresh"]) == ("approved", True)
    assert answer["receipt"]["body"]["approved_by"] == "ana"
    assert not w.ask(amount=30_000)["fresh"]
    assert w.events() == ["authorization.held", "hold.resolved", "authorization.approved"]


def test_whoever_asked_cannot_answer_however_they_spell_it(w: World) -> None:
    hold = w.held()
    for name in ("buyer", " Buyer "):
        with refused("self_approval"):
            w.net.approve(Caller("acme", name), hold)
        with refused("self_approval"):
            w.net.link(OWNER, hold, name)
    with refused("bad_input"):
        w.net.link(OWNER, hold, " ")


def test_a_large_payment_needs_two_different_people(w: World) -> None:
    hold = w.held(amount=45_000)
    first = w.net.approve(ANA, hold)
    assert (first["state"], first["needed"], len(first["votes"])) == ("open", 2, 1)
    assert w.ask(amount=45_000)["status"] == "held"
    with refused("already_answered"):
        w.net.approve(Caller("acme", "ANA"), hold)
    assert w.net.approve(BEN, hold)["state"] == "approved"
    assert w.ask(amount=45_000)["receipt"]["body"]["approved_by"] == "ana and ben"


def test_a_no_is_final_and_signed(w: World) -> None:
    hold = w.held()
    assert w.net.reject(ANA, hold, "Not ours")["state"] == "rejected"
    with refused("hold_closed"):
        w.net.approve(BEN, hold)
    answer = w.ask(amount=30_000)
    assert answer["status"] == "stopped"
    assert "ana turned this payment down: Not ours" in why(answer)


def test_a_hold_nobody_answered_expires(w: World) -> None:
    hold = w.held()
    w.at += DAY
    assert w.net.hold(ANA, hold)["state"] == "expired"
    assert w.net.holds(ANA)["items"] == []
    with refused("hold_expired"):
        w.net.approve(ANA, hold)
    assert w.net.tick("acme") == 1
    assert w.net.tick("acme") == 0
    assert w.events()[-1] == "hold.resolved"
    assert w.held() != hold  # asking again opens a new one


def test_a_yes_does_not_cover_what_went_wrong_since(w: World) -> None:
    hold = w.held()
    w.payee(account="GB11NEW00000000012345")
    answered = w.net.approve(ANA, hold)
    assert answered["state"] == "overtaken"
    assert w.ask(amount=30_000)["status"] == "stopped"


def test_a_yes_to_one_problem_leaves_the_other(w: World) -> None:
    w.net.put_record(ERP, "invoice", "INV-other", {"payee": "s1", "currency": "USD",
                     "total_minor": 1})  # fmt: skip
    hold = w.held()  # over the limit for asking, and for an invoice nobody knows
    with refused("bad_facts"):
        w.net.approve(ANA, hold, ["amount"])
    with refused("bad_facts"):
        w.net.approve(ANA, hold, [])
    assert w.net.approve(ANA, hold, ["approval"])["state"] == "overtaken"
    answer = w.ask(amount=30_000)
    assert answer["status"] == "held"
    assert w.net.approve(BEN, answer["hold"]["id"])["state"] == "approved"


def test_a_record_that_arrives_clears_the_hold_without_a_person(w: World) -> None:
    answer = w.ask(payee="s2", reference=None)
    assert answer["status"] == "held"
    w.payee("s2", "Birch Paper", "GB22")
    assert w.ask(payee="s2", reference=None)["status"] == "stopped"  # not their account
    w.net.put_record(ERP, "payee", "s3", {"name": "Elm", "accounts": []})
    hold = w.ask("p3", payee="s3", account="GB33", reference=None)["hold"]["id"]
    w.payee("s3", "Elm", "GB33")
    cleared = w.ask("p3", payee="s3", account="GB33", reference=None)
    assert (cleared["status"], cleared["fresh"]) == ("approved", True)
    assert w.net.hold(ANA, hold)["state"] == "cleared"


def test_an_approval_may_be_used_after_ten_minutes_if_all_is_still_well(w: World) -> None:
    w.net.approve(ANA, w.held())
    w.at += 30 * MINUTE
    answer = w.ask(amount=30_000)
    assert (answer["status"], answer["fresh"]) == ("approved", True)


# --- links --------------------------------------------------------------------------------


def test_a_link_answers_for_one_person_once(w: World) -> None:
    hold = w.held(amount=45_000)
    token = w.net.link(OWNER, hold, "ana")
    page = w.net.open_link(token)
    assert (page["tenant"], page["approver"], page["id"]) == ("acme", "ana", hold)
    vote = w.net.use_link(token, "approve")["votes"][0]
    assert (vote["by"], vote["link_made_by"]) == ("ana", "owner")
    with refused("link_used"):
        w.net.use_link(token, "approve")
    with refused("already_answered"):  # one person with two links is still one person
        w.net.link(OWNER, hold, "ana")
    late = w.net.link(OWNER, hold, "cho")
    assert w.net.use_link(w.net.link(OWNER, hold, "ben"), "reject")["state"] == "rejected"
    with refused("hold_closed"):
        w.net.open_link(late)


def test_a_link_that_failed_was_not_used(w: World) -> None:
    hold = w.held()
    token = w.net.link(OWNER, hold, "ana")
    w.net.approve(BEN, hold)
    for _ in range(2):
        with refused("hold_closed"):
            w.net.use_link(token, "approve")


def test_forged_and_foreign_links_are_refused(w: World) -> None:
    token = w.net.link(OWNER, w.held(), "ana")
    other = LinkSigner({"k": b"l" * 32}, "k").mint({"tenant": "acme"})
    for bad in (token[:-2] + "xx", "v1.k.x", other):
        with refused("bad_link"):
            w.net.open_link(bad)
    plain = Net(w.db, w.net.keys)
    for call in (lambda: plain.open_link(token), lambda: plain.link(OWNER, "h", "ana")):
        with refused("links_off"):
            call()


def test_lists_come_in_pages(w: World) -> None:
    ids = [w.held(f"p{n}", 20_001 + n) for n in range(5)]
    got: list[str] = []
    after: Any = 0
    while after is not None:
        page = w.net.holds(ANA, after=after, limit=2)
        got, after = got + [h["id"] for h in page["items"]], page["next"]
    assert got == ids


def test_a_yes_that_comes_after_the_money_never_sends_it_twice(w: World) -> None:
    w.ask("p1", 30_000)
    w.paid("p1", 30_000)  # the agent paid without waiting, and says so
    assert w.differences() == ["not_approved"]
    w.net.approve(ANA, w.net.holds(ANA)["items"][0]["id"])
    answer = w.ask("p1", 30_000)
    assert (answer["status"], answer["fresh"]) == ("approved", False)
    assert answer["outcome"]["status"] == "succeeded"

    hold = w.held("p2")
    w.bank(line("b1", 30_000, intent="p2"))  # and this one only the bank tells us about
    assert w.net.approve(ANA, hold)["state"] == "overtaken"
    assert w.ask("p2", 30_000)["status"] == "stopped"


def test_a_yes_is_worth_nothing_once_the_mandate_is_revoked(w: World) -> None:
    w.net.approve(ANA, w.held())
    w.net.revoke(OWNER, "m1")
    answer = w.ask(amount=30_000)
    assert (answer["status"], answer["fresh"]) == ("stopped", False)


@pytest.mark.parametrize("change", ["account", "closed", "limit"])
def test_a_yes_the_agent_has_not_heard_is_checked_again(w: World, change: str) -> None:
    w.net.approve(ANA, w.held())
    w.at += MINUTE
    if change == "account":
        w.payee(account="GB11NEW00000000012345")
    elif change == "closed":
        w.net.put_record(ERP, "payee", "s1", {"name": "Oak Furniture", "active": False})
    else:
        w.mandate(per_payment_minor=100, ask_over_minor=None, two_over=None)
    answer = w.ask(amount=30_000)
    assert (answer["status"], answer["fresh"]) == ("stopped", False)


def test_a_yes_that_still_holds_is_signed_once(w: World) -> None:
    w.net.approve(ANA, w.held())
    signed = w.net.authorization(ANA, "p1")["receipt"]
    answer = w.ask(amount=30_000)
    assert (answer["receipt"], answer["fresh"]) == (signed, True)


def test_a_yes_lasts_a_day_and_ends_with_a_release(w: World) -> None:
    w.net.approve(ANA, w.held())
    w.at += DAY
    assert w.ask(amount=30_000)["status"] == "held"
    w.net.approve(ANA, w.net.holds(ANA)["items"][0]["id"])
    assert w.ask(amount=30_000)["fresh"]
    w.at += 11 * MINUTE
    w.net.release(BEN, "p1", "Cancelled, do not pay")
    assert w.ask(amount=30_000)["status"] == "held"


def test_two_people_have_to_accept_the_same_problem(w: World) -> None:
    w.net.put_record(ERP, "invoice", "INV-other", {"payee": "s1", "currency": "USD",
                     "total_minor": 1})  # fmt: skip
    hold = w.held(amount=45_000)
    w.net.approve(ANA, hold, ["approval"])
    with refused("bad_facts"):
        w.net.approve(BEN, hold, ["reference"])
    assert w.net.approve(BEN, hold)["state"] == "overtaken"  # nobody else accepted the reference


def test_a_second_id_shows_what_was_turned_down_before(w: World) -> None:
    w.net.reject(ANA, w.held("p1", reference="INV-5"), "fraud")
    again = w.net.hold(BEN, w.held("p2", reference="inv 5"))
    assert again["turned_down"] == ["p1: ana turned this payment down: fraud"]
    assert w.net.hold(BEN, w.held("p3"))["turned_down"] == []


def test_a_hold_that_ran_out_is_listed_as_expired_at_once(w: World) -> None:
    hold = w.held()
    w.at += DAY
    assert [h["id"] for h in w.net.holds(ANA, state="expired")["items"]] == [hold]


def test_a_name_too_long_for_a_link_is_refused_when_the_link_is_made(w: World) -> None:
    hold = w.held()
    assert w.net.open_link(w.net.link(OWNER, hold, "a" * 200))["id"] == hold
    with refused("bad_input"):
        w.net.link(OWNER, hold, "a" * 201)
    with refused("self_approval"):
        w.net.release(Caller("acme", " Buyer "), "p1")
