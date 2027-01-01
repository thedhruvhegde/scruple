"""Cards we issue: reading the card network's question and answering it in time."""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any

import pytest

from scruple.connect import ConnectError, issuing
from scruple.pay import Intent, Mandate, MemoryStore, Scrumple, Term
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


def test_our_own_shape_knows_its_fields() -> None:
    small = {
        k: v for k, v in issuing.CARD_EXAMPLE.items() if k not in ("category", "merchant_name")
    }
    assert issuing.read_card(small, ASK).intent.category is None
    with pytest.raises(ConnectError) as e:
        issuing.read_card({**small, "pan": "x"}, ASK)
    assert e.value.code == "unknown_field"


def test_the_printed_name_never_decides_who_is_paid() -> None:
    msg = edited(issuing.EXAMPLE, "data.object.merchant_data.network_id", "555")
    assert issuing.read_stripe(msg, ASK).intent.payee == "mid555"


def test_a_yes_carries_its_receipt() -> None:
    pay = scrumple()
    said = issuing.answer(pay, READING)
    assert said["approved"] is True
    assert said["metadata"]["scrumple_receipt"] == pay.store.receipts(READING.intent.id)[0].digest


def test_a_stop_a_hold_and_an_error_are_all_a_no() -> None:
    no = {"approved": False}
    assert issuing.answer(scrumple(replace(MANDATE, per_payment_minor=100)), READING) == no
    assert issuing.answer(scrumple(replace(MANDATE, ask_over_minor=100)), READING) == no

    class Broken(MemoryStore):
        def reserve(self, *a: Any, **k: Any) -> Any:
            raise OSError("disk")

    assert issuing.answer(scrumple(store=Broken()), READING) == no


def test_the_same_debt_is_not_approved_on_a_second_authorization() -> None:
    pay = scrumple(replace(MANDATE, max_payments=5))
    again = issuing.read_stripe(edited(issuing.EXAMPLE, "data.object.id", "iauth_8"), ASK)
    assert issuing.answer(pay, READING)["approved"]
    assert issuing.answer(pay, READING)["approved"]  # Stripe asks again with the same id
    assert issuing.answer(pay, again) == {"approved": False}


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


def test_too_many_slow_checks_are_a_no_and_not_a_queue() -> None:
    slow = Slow()
    for _ in range(issuing.MAX_WAITING):
        issuing.answer(scrumple(facts=[slow]), READING, deadline_ms=0)
    assert issuing.answer(scrumple(), READING) == {"approved": False}
    slow.go.set()
    settle()
    assert issuing.answer(scrumple(), READING)["approved"]
