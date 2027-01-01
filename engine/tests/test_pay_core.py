"""The payment core: the one rule, budgets under retries and overlap, receipts."""

from __future__ import annotations

import threading
from dataclasses import replace

import pytest

from scruple.pay import (
    Intent,
    Mandate,
    Outcome,
    PayError,
    Scrumple,
    Signer,
    Term,
    decide,
    digest,
    verify,
    verify_chain,
)

NOW = 1_800_000_000_000
M = Mandate("m1", "acme", "buyer", "USD", 50_000, 100_000, NOW - 1, NOW + 10**9)
PAYEE = Term("payee", "is", "s1", "record", "vendor master")
ACCOUNT = Term("account", "is", "US1", "record", "vendor master", "Not the verified account")


def intent(i: str = "p1", amount: int = 10_000, **k: object) -> Intent:
    return replace(Intent(i, "buyer", "m1", amount, "USD", "s1", account="US1", rail="ach"), **k)  # type: ignore[arg-type]


class Book:
    def __init__(self, *terms: Term) -> None:
        self.t = terms

    def terms(self, _: Intent) -> tuple[Term, ...]:
        return self.t


class FakeRail:
    name = "fake"

    def __init__(self, timeout: bool = False, takes: int = 0) -> None:
        self.paid: dict[str, Outcome] = {}
        self.timeout, self.takes, self.calls = timeout, takes, 0

    def pay(self, i: Intent) -> Outcome:
        self.calls += 1
        o = Outcome(i.id, "succeeded", i.amount_minor + self.takes, i.currency, i.account)
        self.paid.setdefault(i.id, o)
        if self.timeout:
            raise TimeoutError
        return o

    def status(self, intent_id: str) -> Outcome | None:
        return None if self.timeout else self.paid.get(intent_id)

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        raise NotImplementedError


def client(rail: FakeRail | None = None, m: Mandate = M, **k: object) -> Scrumple:
    return Scrumple(m, rail=rail or FakeRail(), facts=[Book(PAYEE, ACCOUNT)],
                    signer=Signer.from_seed(b"t"), now=lambda: NOW, **k)  # type: ignore[arg-type]  # fmt: skip


def test_a_payment_everyone_entitled_agrees_with_is_approved() -> None:
    r = client().pay(intent())
    assert r.paid and r.decision.approved and not r.differences
    assert {"amount", "payee", "account"} <= set(r.decision.covered)


def test_an_invoice_cannot_change_where_money_goes() -> None:
    claim = Term("account", "is", "EVIL", "payee", "invoice 9")
    d = decide(intent(account="EVIL"), [PAYEE, claim, ACCOUNT], now=NOW)
    assert d.verdict == "stop" and "Not the verified account" in d.reasons
    assert any(f.result == "ignored" for f in d.findings)


def test_silence_and_disagreement_hold() -> None:
    assert decide(intent(), [PAYEE], now=NOW).verdict == "hold"
    other = Term("payee", "is", "s2", "bank")
    d = decide(intent(), [PAYEE, other, ACCOUNT, Term("amount", "at_most", 10**6, "policy")],
               now=NOW)  # fmt: skip
    assert d.verdict == "hold" and "disagree" in d.reasons[0]


def test_too_much_suggests_what_would_pass() -> None:
    d = client().authorize(intent(amount=60_000)).decision
    assert d.verdict == "stop" and d.suggested_minor == 50_000


def test_expired_mandate_and_wrong_agent_stop() -> None:
    assert client(m=replace(M, valid_until=NOW)).pay(intent()).decision.verdict == "stop"
    assert client().pay(intent(agent="other")).decision.verdict == "stop"


def test_a_person_can_lift_a_hold_for_that_payment_only() -> None:
    c = client(m=replace(M, ask_over_minor=5_000))
    r = c.pay(intent())
    assert r.decision.verdict == "hold" and not r.paid
    with pytest.raises(PayError, match="own payment"):
        c.approve(r, "buyer")
    c.approve(r, "dana")
    assert c.pay(intent(made_at=5, purpose="said differently")).paid  # the same payment
    assert c.pay(intent("p2", 10_001)).decision.verdict == "hold"
    with pytest.raises(PayError):
        c.approve(c.authorize(intent("p3", 60_000)), "dana")


def test_retry_pays_once_and_an_id_cannot_be_reused() -> None:
    rail = FakeRail()
    c = client(rail)
    assert c.pay(intent()).paid and c.pay(intent()).paid
    assert len(rail.paid) == 1
    with pytest.raises(PayError, match="different payment"):
        c.pay(intent(amount=9))


def test_same_invoice_under_a_new_id_is_stopped() -> None:
    c = client()
    assert c.pay(intent(reference="INV-1")).paid
    d = c.pay(intent("p2", reference="INV-1")).decision
    assert d.verdict == "stop" and "already been paid" in d.reasons[0]


def test_an_unknown_outcome_keeps_its_budget() -> None:
    c = client(FakeRail(timeout=True), replace(M, total_minor=15_000))
    r = c.pay(intent())
    assert r.outcome is not None and r.outcome.status == "unknown"
    assert c.authorize(intent("p2")).decision.verdict == "stop"
    c.settle(Outcome("p1", "failed"))
    assert c.authorize(intent("p2")).decision.approved


def test_overlapping_payments_cannot_overspend() -> None:
    c = client()
    errors: list[str] = []

    def one(n: int) -> None:
        try:
            c.pay(intent(f"q{n}", 30_000))
        except PayError as e:
            errors.append(e.code)

    ts = [threading.Thread(target=one, args=(n,)) for n in range(20)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(c.rail.paid) == 3  # type: ignore[union-attr]


def test_watch_mode_records_but_never_blocks() -> None:
    c = client(mode="watch")
    r = c.pay(intent(amount=60_000))
    assert r.paid and r.decision.verdict == "stop" and r.receipt.body["mode"] == "watch"


def test_the_rail_taking_more_is_reported() -> None:
    r = client(FakeRail(takes=500)).pay(intent())
    assert r.differences and "105.00" in r.differences[0]


def test_receipts_chain_and_show_edits() -> None:
    c = client()
    for n in range(4):
        c.pay(intent(f"p{n}", 1_000))
    pub = c.signer.public
    assert verify_chain(c.receipts, pub) is None
    assert verify_chain(c.receipts[1:], pub) == 0
    bad = c.receipts[2].to_dict()
    bad["body"] = {**bad["body"], "mode": "watch"}
    assert not verify(bad, pub)
    assert not verify(c.receipts[2], Signer.from_seed(b"x").public)


def test_same_inputs_same_decision_and_digest() -> None:
    a = decide(intent(), [PAYEE, ACCOUNT], now=NOW)
    assert a == decide(intent(), [PAYEE, ACCOUNT], now=NOW)
    assert digest(intent()) == digest(intent()) != digest(intent(amount=1))


def test_owner_terms_cannot_be_passed_with_a_payment() -> None:
    with pytest.raises(PayError):
        client().authorize(intent(), [Term("amount", "at_most", 10**9, "policy")])


def test_an_agent_cannot_state_its_own_way_past_a_refusal() -> None:
    claims = {"mandate_valid": True, "already_paid": False, "payments": "ok", "approval": True}
    old = client(m=replace(M, valid_until=NOW))
    assert old.pay(intent(facts=claims)).decision.verdict == "stop"
    c = client(m=replace(M, max_payments=1))
    assert c.pay(intent(reference="I1")).paid
    again = c.pay(intent("p2", reference="I1", facts=claims)).decision
    assert again.verdict == "stop" and {"already_paid", "payments"} <= {
        f.about for f in again.findings if f.result == "fail"
    }


def test_two_held_payments_cannot_both_be_approved_past_the_total() -> None:
    c = client(m=replace(M, ask_over_minor=5_000, total_minor=50_000))
    a, b = c.pay(intent("a", 30_000)), c.pay(intent("b", 30_000))
    assert a.decision.verdict == b.decision.verdict == "hold"
    c.approve(a, "dana")
    c.approve(b, "dana")
    assert c.pay(a.intent).paid
    assert c.pay(b.intent).decision.verdict == "stop"


def test_an_open_reservation_outlives_the_budget_period() -> None:
    at = [NOW]
    c = Scrumple(replace(M, period_ms=1_000, total_minor=15_000), FakeRail(timeout=True),
                 [Book(PAYEE, ACCOUNT)], now=lambda: at[0])  # fmt: skip
    c.pay(intent())
    at[0] += 5_000
    assert c.authorize(intent("p2")).decision.verdict == "stop"


def test_a_retry_asks_the_rail_before_paying_again() -> None:
    rail = FakeRail()
    c = client(rail)
    c.pay(intent())
    c.pay(intent())
    assert rail.calls == 1


def test_receipts_hide_the_account_and_say_what_was_confirmed() -> None:
    r = client().pay(intent(account="US1"))
    assert "US1" not in str(r.receipt.to_dict()["body"]["intent"])
    assert set(r.decision.confirmed) >= {"payee", "account"}
    assert "amount" not in r.decision.confirmed  # only limited, never stated by a record
