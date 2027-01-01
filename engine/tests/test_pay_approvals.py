"""A person's yes: it lifts the problems they saw on one exact payment, and nothing that
came up since. Every other check runs again when the payment is made."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import pytest

from scruple.pay import Intent, Mandate, Outcome, PayError, Policy, Scrumple, Term, verify_chain

NOW = 1_800_000_000_000
M = Mandate("m1", "acme", "buyer", "USD", 50_000, 100_000, NOW - 1, NOW + 10**9,
            ask_over_minor=5_000)  # fmt: skip
BUY = Intent("p1", "buyer", "m1", 10_000, "USD", "s1", account="US1", rail="ach")
PAYEE = Term("payee", "is", "s1", "record", "vendor master")
ACCOUNT = Term("account", "is", "US1", "record", "vendor master")
CHANGED = Term("account_change", "deny", True, "record", "s1", "New account since 4 March")


class Rail:
    name = "fake"

    def pay(self, i: Intent) -> Outcome:
        return Outcome(i.id, "succeeded", i.amount_minor, i.currency)

    def status(self, intent_id: str) -> Outcome | None:
        return None

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        raise NotImplementedError


class Shelf:
    """Records that can change between the question and the answer."""

    def __init__(self, *terms: Term) -> None:
        self.now = list(terms)

    def terms(self, _: Intent) -> tuple[Term, ...]:
        return tuple(self.now)


def client(shelf: Shelf, m: Mandate = M) -> Scrumple:
    hold_on = (*Policy().hold_on, "account_change")
    return Scrumple(m, Rail(), [shelf], Policy(hold_on=hold_on), now=lambda: NOW)


def test_a_yes_pays_this_payment_and_the_receipt_names_the_person() -> None:
    c = client(Shelf(PAYEE, ACCOUNT, CHANGED))
    r = c.pay(BUY)
    assert r.decision.verdict == "hold" and len(r.decision.reasons) == 2
    c.approve(r, "dana")
    paid = c.pay(BUY)
    assert paid.paid and paid.receipt.body["approved_by"] == "dana"
    waived = {f.about for f in paid.decision.findings if f.result == "waived"}
    assert waived == {"approval", "account_change"} and not waived & set(paid.decision.covered)
    assert verify_chain(c.receipts, c.signer.public) is None


Edit = Callable[[Shelf, Scrumple], None]


def _swap(old: Term, new: Term) -> Edit:
    def edit(shelf: Shelf, _: Scrumple) -> None:
        shelf.now[shelf.now.index(old)] = new

    return edit


def _add(t: Term) -> Edit:
    return lambda shelf, _: shelf.now.append(t)


def _mandate(**k: object) -> Edit:
    def edit(_: Shelf, c: Scrumple) -> None:
        c.mandate = replace(c.mandate, **k)  # type: ignore[arg-type]

    return edit


@pytest.mark.parametrize(
    ("edit", "verdict"),
    [
        # the same fact, with something else wrong
        (_swap(CHANGED, replace(CHANGED, text="New account since 9 March")), "hold"),
        (_swap(CHANGED, replace(CHANGED, ref="s1 second change")), "hold"),
        (_add(replace(CHANGED, text="This account also belongs to s7")), "hold"),
        (_add(replace(ACCOUNT, value="US2", ref="bank letter")), "hold"),
        (_mandate(ask_over_minor=2_000, version=2), "hold"),
        # a wrong payment stays wrong whoever said yes
        (_swap(ACCOUNT, replace(ACCOUNT, value="US2")), "stop"),
        (_mandate(per_payment_minor=9_999), "stop"),
        (_mandate(total_minor=9_999), "stop"),
        (_mandate(valid_until=NOW), "stop"),
        (_mandate(blocked_payees=("s1",)), "stop"),
    ],
)
def test_a_yes_does_not_cover_what_changed_after_it(edit: Edit, verdict: str) -> None:
    shelf = Shelf(PAYEE, ACCOUNT, CHANGED)
    c = client(shelf)
    c.approve(c.pay(BUY), "dana")
    edit(shelf, c)
    r = c.pay(BUY)
    assert r.decision.verdict == verdict and not r.paid


def test_a_problem_that_went_away_needs_no_yes() -> None:
    shelf = Shelf(PAYEE, ACCOUNT, CHANGED)
    c = client(shelf)
    c.approve(c.pay(BUY), "dana")
    shelf.now.remove(CHANGED)
    assert c.pay(BUY).paid


def test_a_silence_that_was_accepted_does_not_accept_a_contradiction() -> None:
    shelf = Shelf(PAYEE)
    c = client(shelf)
    r = c.pay(BUY)
    assert "No trusted source confirms the account" in r.decision.reasons
    c.approve(r, "dana")
    shelf.now.append(replace(ACCOUNT, value="US2"))
    assert c.pay(BUY).decision.verdict == "stop"
    shelf.now.pop()
    assert c.pay(BUY).paid


def test_a_disagreement_is_accepted_between_the_two_who_disagreed() -> None:
    shelf = Shelf(PAYEE, ACCOUNT, Term("payee", "is", "s2", "bank"))
    c = client(shelf)
    c.approve(c.pay(BUY), "dana")
    shelf.now[2] = Term("payee", "is", "s3", "bank")
    assert c.pay(BUY).decision.verdict == "hold"
    shelf.now[2] = Term("payee", "is", "s2", "bank")
    assert c.pay(BUY).paid


@pytest.mark.parametrize(
    "change",
    [{"id": "p2"}, {"amount_minor": 10_001}, {"account": "US2"}, {"payee": "s2"},
     {"rail": "wire"}, {"reference": "INV-1"}, {"method": "card 2"}, {"facts": {"site": "B"}}],
)  # fmt: skip
def test_a_yes_is_for_one_exact_payment(change: dict[str, object]) -> None:
    c = client(Shelf(PAYEE, ACCOUNT))
    c.approve(c.pay(BUY), "dana")
    assert not c.pay(replace(BUY, **change)).paid  # type: ignore[arg-type]
    assert c.pay(replace(BUY, purpose="asked again", made_at=NOW)).paid


def test_accepting_one_problem_leaves_the_other() -> None:
    c = client(Shelf(PAYEE, ACCOUNT, CHANGED))
    c.approve(c.pay(BUY), "dana", ["approval"])
    r = c.pay(BUY)
    assert r.decision.verdict == "hold" and r.decision.reasons == (CHANGED.text,)
    c.approve(r, "lee", ["account_change"])  # adds to what was accepted before
    assert c.pay(BUY).paid


def test_a_yes_needs_a_name_a_problem_and_somebody_else() -> None:
    c = client(Shelf(PAYEE, ACCOUNT))
    r = c.pay(BUY)
    for by, facts, code in (
        ("buyer", None, "self_approval"),
        (" buyer ", None, "self_approval"),
        ("Buyer", None, "self_approval"),
        ("", None, "no_approver"),
        ("  ", None, "no_approver"),
        ("dana", ["aproval"], "nothing_approved"),
        ("dana", ["amount"], "nothing_approved"),  # nothing is wrong with the amount
        ("dana", [], "nothing_approved"),
    ):
        with pytest.raises(PayError) as e:
            c.approve(r, by, facts)
        assert e.value.code == code, (by, facts)
    assert c.pay(BUY).decision.verdict == "hold"


def test_a_stopped_payment_cannot_be_approved_even_if_it_was_held_before() -> None:
    shelf = Shelf(PAYEE, ACCOUNT)
    c = client(shelf)
    held = c.pay(BUY)
    shelf.now[1] = replace(ACCOUNT, value="US2")
    with pytest.raises(PayError, match="Only a held payment"):
        c.approve(c.pay(BUY), "dana")
    c.approve(held, "dana")  # an old question, answered late
    assert c.pay(BUY).decision.verdict == "stop"
