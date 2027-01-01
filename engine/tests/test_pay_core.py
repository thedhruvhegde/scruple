"""The payment core: the one rule, budgets under retries and overlap, receipts."""

from __future__ import annotations

import random
import threading
from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from scruple.pay import (
    Intent,
    Line,
    Mandate,
    Outcome,
    PayError,
    Scrumple,
    Signer,
    Term,
    card_number,
    decide,
    digest,
    money,
    parse,
    plain,
    verify,
    verify_chain,
)
from scruple.pay.state import reference_key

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
    scales = True

    def __init__(self, timeout: bool = False, takes: int = 0) -> None:
        self.paid: dict[str, Outcome] = {}
        self.timeout, self.takes, self.calls = timeout, takes, 0
        self.refunds: dict[str, int] = {}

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
        was = self.refunds.setdefault(key, sum(self.refunds.values()) + amount_minor)
        return Outcome(intent_id, "refunded", was)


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
    assert r.differences and "105.00" in r.differences[0].text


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


def test_authorizing_sets_the_money_aside_and_void_gives_it_back() -> None:
    c = client(m=replace(M, total_minor=15_000))
    assert c.authorize(intent()).decision.approved
    assert c.authorize(intent("p2")).decision.verdict == "stop"
    c.void("p1")
    assert c.pay(intent("p2")).paid
    with pytest.raises(PayError, match="cannot be voided"):
        c.void("p2")


def test_money_that_moved_after_a_void_still_counts() -> None:
    c = client(m=replace(M, total_minor=15_000))
    c.authorize(intent())
    c.void("p1")
    c.settle(Outcome("p1", "succeeded", 10_000, "USD"))
    assert c.authorize(intent("p2")).decision.verdict == "stop"


def test_refunds_return_budget_and_the_same_invoice_can_be_paid_again() -> None:
    c = client(m=replace(M, total_minor=15_000))
    c.pay(intent(reference="INV-1"))
    assert c.pay(intent("p2", reference="inv 1")).decision.verdict == "stop"
    assert c.refund("p1", 4_000).amount_minor == 4_000
    assert c.refund("p1").amount_minor == 10_000
    with pytest.raises(PayError):
        c.refund("p1", 1)
    assert c.pay(intent("p2", reference="INV-1")).paid


def test_a_mixed_cart_cannot_be_described_as_one_thing() -> None:
    with pytest.raises(PayError) as e:
        intent(facts={"item": "paper"})
    assert e.value.code == "reserved_fact"
    paper = Term("item", "is", "paper", "record", "order 1")
    terms = [PAYEE, ACCOUNT, Term("amount", "at_most", 10**6, "policy"), paper]
    cart = (Line("paper"), Line("gift card"))
    assert decide(intent(lines=cart), terms, now=NOW).verdict == "stop"
    assert decide(intent(lines=(Line("paper", 2), Line("paper"))), terms, now=NOW).approved


def test_an_approval_covers_the_problem_that_was_seen_and_no_other() -> None:
    claims = [Term("payee", "is", "s2", "bank", "feed")]
    c = client()
    c.facts = [Book(PAYEE, ACCOUNT), type("F", (), {"terms": lambda _, i: tuple(claims)})()]
    r = c.pay(intent())
    assert r.decision.verdict == "hold"
    c.approve(r, "dana")
    claims[0] = replace(claims[0], value="s3")
    assert c.pay(intent()).decision.verdict == "hold"
    claims[0] = replace(claims[0], value="s2")
    paid = c.pay(intent())
    assert paid.paid and paid.receipt.body["approved_by"] == "dana"


def test_instalments_stop_at_what_is_owed() -> None:
    c = client()
    c.facts = [Book(PAYEE, ACCOUNT, Term("owed", "at_most", 25_000, "record", "INV-1"))]
    assert c.pay(intent("a", reference="INV-1")).paid
    d = c.pay(intent("b", 20_000, reference="INV-1")).decision
    assert d.verdict == "stop" and d.suggested_minor == 15_000 and "150.00" in d.reasons[0]
    assert c.pay(intent("b2", 15_000, reference="INV-1")).paid
    assert "in full" in c.pay(intent("c", 1, reference="INV-1")).decision.reasons[0]


def test_the_outcome_has_its_own_receipt_in_the_same_chain() -> None:
    c = client(FakeRail(takes=500))
    r = c.pay(intent())
    assert r.settled is not None and r.settled.body["decision"] == r.receipt.digest
    assert r.settled.body["differences"][0]["kind"] == "more_than_approved"
    assert c.settle(Outcome("p1", "succeeded", 10_500, "USD", "US1")) == r.settled
    assert [x.body["seq"] for x in c.receipts] == [0, 1]
    assert verify_chain(c.receipts, c.signer.public) is None


def test_records_that_cannot_be_read_hold_the_payment() -> None:
    c = client()
    c.facts = [*c.facts, type("Orders", (), {"terms": lambda _, i: 1 // 0})()]
    d = c.pay(intent()).decision
    assert d.verdict == "hold" and "could not read Orders" in d.reasons[0]


def test_a_count_limit_a_person_lifted_is_lifted_when_reserving_too() -> None:
    c = client(m=replace(M, max_payments=1))
    c.pay(intent())
    r = c.pay(intent("p2"))
    assert r.decision.verdict == "hold"
    c.approve(r, "dana")
    assert c.pay(intent("p2")).paid


def test_input_from_outside_is_read_strictly() -> None:
    i = intent(lines=(Line("paper", 2, 50),), extras=("gift",), facts={"site": "A"})
    assert parse(Intent, plain(i)) == i
    for change in ({"x": 1}, {"amount_minor": True}, {"amount_minor": 2**60}, {"plan": None}):
        with pytest.raises(PayError) as e:
            parse(Intent, {**plain(i), **change})
        assert e.value.code == "bad_input"
    with pytest.raises(PayError, match="card number"):
        client().authorize(intent(purpose="card 4242 4242 4242 4242"))


def test_units_must_match_the_mandate_and_are_shown_as_they_are() -> None:
    d = client().pay(intent(scale=6)).decision
    assert d.verdict == "stop" and "different units" in " ".join(d.reasons)
    tiny = client(m=replace(M, scale=6)).pay(intent(amount=1_200, scale=6))
    assert tiny.paid
    shown = [money(1_234, "KWD"), money(500, "ISK"), money(42_000_000, "USDC"), money(-5, "USD")]
    assert shown == ["1.234 KWD", "500 ISK", "42.000000 USDC", "-0.05 USD"]


def test_a_second_word_from_the_rail_cannot_free_budget() -> None:
    c = client(m=replace(M, total_minor=15_000))
    c.pay(intent())
    with pytest.raises(PayError, match="cannot go down"):
        c.settle(Outcome("p1", "succeeded", 1, "USD"))
    assert c.authorize(intent("p2")).decision.verdict == "stop"


def test_a_late_settlement_counts_from_when_the_money_moved() -> None:
    at = [NOW]
    c = Scrumple(replace(M, period_ms=1_000, total_minor=15_000), FakeRail(),
                 [Book(PAYEE, ACCOUNT)], now=lambda: at[0])  # fmt: skip
    c.authorize(intent())
    at[0] += 900
    c.settle(Outcome("p1", "succeeded", 10_000, "USD"))
    at[0] += 500
    assert c.authorize(intent("p2")).decision.verdict == "stop"
    at[0] += 600
    assert c.authorize(intent("p2")).decision.approved


def test_a_block_list_says_nothing_about_who_is_not_on_it() -> None:
    bare = Scrumple(replace(M, blocked_payees=("evil",)), now=lambda: NOW)
    card = intent(rail="card", account=None)
    d = bare.authorize(card).decision
    assert d.verdict == "hold" and "payee" not in d.covered
    assert bare.authorize(replace(card, id="p2", payee="evil")).decision.verdict == "stop"


def test_the_agent_cannot_pick_a_rail_that_asks_no_questions() -> None:
    for rail in ("ach", "ACH", "bank_transfer", "card"):
        d = decide(intent(rail=rail), [PAYEE, AMOUNT], now=NOW)
        assert d.reasons == ("No trusted source confirms the account",), rail
    assert decide(intent(rail="card", account=None), [PAYEE, AMOUNT], now=NOW).approved
    assert not decide(intent(rail="ACH", account=None), [PAYEE, AMOUNT], now=NOW).approved


AMOUNT = Term("amount", "at_most", 50_000, "policy")
_TERMS = st.builds(
    Term,
    st.sampled_from(["amount", "payee", "account", "owed", "reference"]),
    st.sampled_from(["is", "is_not", "in", "not_in", "at_most", "deny"]),
    st.sampled_from([10_000, 5_000, "s1", "US1", "x", True, ("s1", "US1")]),
    st.sampled_from(["principal", "record", "bank", "payee"]),
)


@given(st.lists(_TERMS, max_size=7), st.randoms(use_true_random=False))
def test_the_order_of_the_terms_changes_nothing(terms: list[Term], r: random.Random) -> None:
    a = decide(intent(), terms, now=NOW)
    r.shuffle(terms)
    b = decide(intent(), terms, now=NOW)
    assert (a.verdict, a.covered, a.confirmed, a.suggested_minor) == (
        b.verdict, b.covered, b.confirmed, b.suggested_minor)  # fmt: skip


def test_records_that_disagree_hold_only_if_one_of_them_fits() -> None:
    said = [Term("amount", "is", n, "record", f"INV-{n}") for n in (8_000, 5_000)]
    for order in (said, said[::-1]):
        d = decide(intent(amount=8_000), [PAYEE, ACCOUNT, *order], now=NOW)
        assert d.verdict == "hold" and "INV-5000" in d.reasons[0] and "INV-8000" in d.reasons[0]
        assert decide(intent(amount=9_000), [PAYEE, ACCOUNT, *order], now=NOW).verdict == "stop"


def test_what_is_not_owed_suggests_no_amount() -> None:
    no = Term("owed", "deny", True, "record", text="Nothing is owed")
    d = decide(intent(), [PAYEE, ACCOUNT, AMOUNT, no], now=NOW)
    assert d.verdict == "stop" and d.suggested_minor is None


def test_reasons_and_receipts_never_hold_a_full_account_number() -> None:
    mine, theirs = "GB99000011112222", "US00111122223333"
    said = Term("account", "is", mine, "record")
    for t in (said, replace(said, text=f"Pay {mine}, not {theirs}"), replace(said, source="payee")):
        c = Scrumple(M, facts=[Book(PAYEE, t)], now=lambda: NOW)
        r = c.authorize(intent(account=theirs))
        text = str(r.receipt.to_dict()) + str(r.decision.reasons)
        assert mine not in text and theirs not in text and "****2222" in text


@pytest.mark.parametrize(
    "card",
    ["4111111111111111 12/27 123", "4111 1111 1111 1111 12/27", "7 4111111111111111 123",
     "pan4111111111111111", "4111.1111.1111.1111", "4111\u20131111\u20131111\u20131111",
     4111111111111111],
)  # fmt: skip
def test_card_numbers_are_refused_however_they_are_written(card: str | int) -> None:
    c = client()
    for bad in (intent(facts={"note": card}), intent(lines=(Line("x", text=str(card)),))):
        with pytest.raises(PayError) as e:
            c.pay(bad)
        assert e.value.code == "card_number"
    with pytest.raises(PayError):
        c.authorize(intent(), [Term("note", "is", card, "payee")])
    assert c.pay(intent()).paid
    c.settle(Outcome("p1", "succeeded", 10_000, "USD", rail_ref=str(card)))
    assert "1111111111" not in str(c.receipts[-1].body)


def test_ordinary_long_numbers_are_not_cards() -> None:
    for fine in ("2026/01/04 2026/02/05", "2026-01-04 2026-02-05", "BE41539007547035",
                 "DE89 3704 0044 0532 0130 00", "pi_3Mt4242424242424242Lk", NOW,
                 "4111 1111 1111"):  # fmt: skip
        assert not card_number(fine), fine


@pytest.mark.parametrize("amount", ["80000", True, 80.5])
def test_an_amount_is_a_whole_number(amount: object) -> None:
    with pytest.raises(PayError) as e:
        intent(amount=amount)  # type: ignore[arg-type]
    assert e.value.code == "bad_amount" and "whole number" in str(e.value)


def test_settings_that_make_no_sense_are_refused() -> None:
    for make in (lambda: replace(M, total_minor=-1), lambda: client(mode="enforced")):
        with pytest.raises(PayError):
            make()


def test_text_or_amounts_that_cannot_be_signed_are_refused_before_money_is_set_aside() -> None:
    c = client(mode="watch")
    for bad, code in (
        (intent(purpose="\ud83d"), "bad_input"),
        (intent(reference="\ud83d"), "bad_input"),
        (intent(facts={"x": 1.5}), "bad_input"),
        (intent(amount=10**20), "bad_amount"),
    ):
        with pytest.raises(PayError) as e:
            c.pay(bad)
        assert e.value.code == code and c.store.get("p1") is None


def test_anything_else_than_a_receipt_does_not_verify() -> None:
    good = client().pay(intent()).receipt.to_dict()
    key = Signer.from_seed(b"t").public
    assert verify(good, key)
    for bad in ({}, {**good, "signature": None}, {**good, "signature": "\u00e9"},
                {**good, "body": {"a": 1.5}}, {**good, "kid": 7}):  # fmt: skip
        assert not verify(bad, key)


def test_two_halves_do_not_get_past_the_approval_line() -> None:
    owed = Term("owed", "at_most", 40_000, "record")
    c = Scrumple(replace(M, ask_over_minor=25_000), FakeRail(), [Book(PAYEE, ACCOUNT, owed)],
                 now=lambda: NOW)  # fmt: skip
    assert c.pay(intent("a", 20_000, reference="INV-1")).paid
    half = intent("b", 20_000, reference="inv 1")
    held = c.pay(half)
    assert held.decision.verdict == "hold" and "over 250.00 USD in all" in held.decision.reasons[0]
    c.approve(held, "dana")
    assert c.pay(half).paid


def test_only_the_first_yes_is_fresh() -> None:
    c = client()
    first, second = c.authorize(intent()), c.authorize(intent())
    assert first.fresh and second.decision.approved and not second.fresh
    c.settle(Outcome("p1", "succeeded", 10_000, "USD"))
    assert not c.authorize(intent()).fresh
    assert not client(m=replace(M, valid_until=NOW)).authorize(intent()).fresh


def test_full_width_letters_are_the_same_reference() -> None:
    assert reference_key("INV-\uff17") == reference_key("\uff29NV 7") == reference_key("INV-7")


def test_a_missing_field_is_named() -> None:
    with pytest.raises(PayError, match="missing a required field: agent, mandate"):
        parse(Intent, {"id": "x", "amount_minor": 1, "currency": "USD", "payee": "s"})
