"""Cards we issue: reading the card network's question and answering it in time."""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any

import pytest

from scruple.connect import Ask, ConnectError, Reading, issuing
from scruple.pay import Intent, Mandate, MemoryStore, Outcome, Scrumple, Term
from tests.connect.purchase import ASK, MANDATE, NOW, edited

READING = issuing.read_stripe(issuing.EXAMPLE, ASK)


class Slow:
    """A record that answers only when told to."""

    def __init__(self) -> None:
        self.asked, self.go = threading.Event(), threading.Event()

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        self.asked.set()
        assert self.go.wait(30)
        return ()


def scrumple(mandate: Mandate = MANDATE, **kwargs: Any) -> Scrumple:
    return Scrumple(mandate, now=lambda: NOW, **kwargs)


def settle() -> None:
    """Wait for the background checks to finish, without a clock."""
    for t in threading.enumerate():
        if t.name.startswith("scrumple-issuing"):
            t.join(30)


@pytest.mark.parametrize(
    ("path", "value", "code"),
    [
        ("type", "issuing_authorization.created", "wrong_event"),
        ("data.object.pending_request", None, "bad_field"),
        # more on an authorization we said yes to: same id, same extra amount, more money
        ("data.object.amount", 4200, "incremental"),
        ("data.object.amount", None, "incremental"),
        ("data.object.amount", False, "incremental"),
        ("data.object.pending_request.amount", 0, "amount"),
        ("data.object.pending_request.currency", "isk", "currency"),
        ("data.object.merchant_data.network_id", "", "bad_field"),
        ("data.object.merchant_data.category_code", "57", "bad_field"),
        ("data.object.merchant_data.name", 7, "bad_field"),
        ("data.object.card.id", "4242424242424242", "card_number"),
    ],
)  # fmt: skip
def test_refusals(path: str, value: Any, code: str) -> None:
    with pytest.raises(ConnectError) as e:
        issuing.read_stripe(edited(issuing.EXAMPLE, path, value), ASK)
    assert e.value.code == code


def test_the_printed_name_never_decides_who_is_paid() -> None:
    msg = edited(issuing.EXAMPLE, "data.object.merchant_data.network_id", "555")
    assert issuing.read_stripe(msg, ASK).intent.payee == "mid555"


def test_a_yes_carries_its_receipt() -> None:
    pay = scrumple()
    said = issuing.answer(pay, READING)
    assert said["approved"] is True
    assert said["metadata"]["scrumple_receipt"] == pay.store.receipts(READING.intent.id)[0].digest


def test_a_stop_a_hold_and_an_error_are_all_a_no(caplog: pytest.LogCaptureFixture) -> None:
    no = {"approved": False}
    assert issuing.answer(scrumple(replace(MANDATE, per_payment_minor=100)), READING) == no
    assert issuing.answer(scrumple(replace(MANDATE, ask_over_minor=100)), READING) == no

    class Broken(MemoryStore):
        def reserve(self, *a: Any, **k: Any) -> Any:
            raise OSError("disk")

    assert issuing.answer(scrumple(store=Broken()), READING) == no
    assert "not decided: OSError" in caplog.text


def test_the_same_debt_is_not_approved_on_a_second_authorization() -> None:
    pay = scrumple(replace(MANDATE, max_payments=5))
    again = issuing.read_stripe(edited(issuing.EXAMPLE, "data.object.id", "iauth_8"), ASK)
    assert issuing.answer(pay, READING)["approved"]
    assert issuing.answer(pay, READING)["approved"]  # Stripe asks again with the same id
    assert issuing.answer(pay, again) == {"approved": False}


def event(id: str, ask: Ask = ASK) -> Reading:
    return issuing.read_stripe(edited(issuing.EXAMPLE, "data.object.id", id), ask)


def test_a_persons_yes_works_for_one_later_try() -> None:
    pay = scrumple(replace(MANDATE, ask_over_minor=100, max_payments=5))
    assert not issuing.answer(pay, event("iauth_1"))["approved"]
    pay.approve(pay.authorize(event("iauth_1").intent), by="Dana")
    more = edited(issuing.EXAMPLE, "data.object.pending_request.amount", 4300)
    other = issuing.read_stripe(more, replace(ASK, lines=()))
    assert not issuing.answer(pay, other)["approved"]  # the yes was for another amount
    assert issuing.answer(pay, event("iauth_2"))["approved"]
    assert not issuing.answer(pay, event("iauth_3"))["approved"]


def test_a_voided_payment_can_be_tried_again_and_settled_under_the_id_given() -> None:
    pay = scrumple(replace(MANDATE, max_payments=5))
    pay.void(issuing.answer(pay, event("iauth_1"))["metadata"]["scrumple_payment"])
    again = issuing.answer(pay, event("iauth_2"))
    name = again["metadata"]["scrumple_payment"]
    assert name == event("iauth_2").intent.id + ".2"
    pay.settle(Outcome(name, "succeeded", 4200, "USD"))
    assert not issuing.answer(pay, event("iauth_3"))["approved"]
    spends = [pay.store.get(event("x").intent.id + end) for end in ("", ".2", ".3")]
    assert [s and s.net_minor for s in spends] == [0, 4200, None]


def test_a_late_yes_gives_its_budget_back() -> None:
    slow = Slow()
    pay = scrumple(facts=[slow])
    assert issuing.answer(pay, READING, deadline_ms=0) == {"approved": False}
    slow.go.set()
    settle()
    past = pay.store.get(READING.intent.id)
    assert past is None or past.state == "released"


def test_a_late_repeat_does_not_take_back_a_yes_already_given() -> None:
    slow = Slow()
    pay = scrumple(facts=[slow])
    slow.go.set()
    assert issuing.answer(pay, READING)["approved"]
    slow.go.clear()
    issuing.answer(pay, READING, deadline_ms=0)
    slow.go.set()
    settle()
    past = pay.store.get(READING.intent.id)
    assert past is not None
    assert past.state != "released"


def test_watch_mode_always_says_yes() -> None:
    low = replace(MANDATE, per_payment_minor=100)
    assert issuing.answer(scrumple(low, mode="watch"), READING)["approved"]
    slow = Slow()
    assert issuing.answer(scrumple(mode="watch", facts=[slow]), READING, deadline_ms=0) == {
        "approved": True}  # fmt: skip
    slow.go.set()
    settle()


def test_too_many_slow_checks_are_a_no_for_that_payer_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    slow = Slow()
    pay = scrumple(facts=[slow])
    for _ in range(issuing.MAX_WAITING):
        issuing.answer(pay, READING, deadline_ms=0)
    assert issuing.answer(pay, READING) == {"approved": False}
    assert "32 slow checks are waiting" in caplog.text
    assert issuing.answer(scrumple(), READING)["approved"]  # another payer
    slow.go.set()
    settle()
    assert issuing.answer(pay, READING)["approved"]
