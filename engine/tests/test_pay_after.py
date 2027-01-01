"""After the decision: settle, void, refund, and comparing the bank with the receipts."""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.pay import (
    BankEntry,
    Intent,
    Mandate,
    Outcome,
    PayError,
    Scrumple,
    Signer,
    Term,
    reconcile,
    verify_chain,
)

NOW = 1_800_000_000_000
DAY = 86_400_000
M = Mandate("m1", "acme", "buyer", "USD", 50_000, 100_000, NOW - 1, NOW + 400 * DAY)
IBAN = "US00111122223333"


class Records:
    def terms(self, i: Intent) -> tuple[Term, ...]:
        return (Term("payee", "is", "s1", "record"), Term("account", "is", IBAN, "record"),
                Term("owed", "at_most", 10**6, "record"))  # fmt: skip


class Rail:
    """Moves money, then does what the test scripts for that call: raise, or answer with this."""

    name = "test"
    scales = True

    def __init__(self) -> None:
        self.state: dict[str, Outcome] = {}
        self.script: list[Any] = []  # one entry per call to `pay` or `refund`
        self.blind = False  # `status` cannot answer
        self.calls: list[str] = []
        self.keys: dict[str, Outcome] = {}

    def _answer(self, o: Outcome) -> Any:
        said = self.script.pop(0) if self.script else None
        if isinstance(said, Exception):
            raise said
        return o if said is None else said

    def pay(self, i: Intent) -> Any:
        self.calls.append(i.id)
        o = Outcome(i.id, "succeeded", i.amount_minor, i.currency, i.account, f"tr_{i.id}")
        return self._answer(self.state.setdefault(i.id, o))

    def status(self, intent_id: str) -> Outcome | None:
        if self.blind:
            raise ConnectionError
        return self.state.get(intent_id)

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Any:
        if key not in self.keys:
            was = sum(o.amount_minor for o in self.keys.values())
            self.keys[key] = Outcome(intent_id, "refunded", was + amount_minor, "USD")
        return self._answer(self.keys[key])


def pay(i: str = "p1", amount: int = 10_000, **k: Any) -> Intent:
    return replace(Intent(i, "buyer", "m1", amount, "USD", "s1", account=IBAN, rail="ach"), **k)


def client(m: Mandate = M, **k: Any) -> tuple[Scrumple, Rail]:
    rail = Rail()
    k.setdefault("now", lambda: NOW)
    return Scrumple(m, rail, [Records()], signer=Signer.from_seed(b"t"), **k), rail


def line(amount: int = 10_000, intent: str | None = "p1", id: str = "", **k: Any) -> BankEntry:
    return replace(BankEntry(id or f"b{amount}", amount, "USD", NOW, intent=intent), **k)


def room(c: Scrumple, amount: int) -> bool:
    """Whether the budget has room, without taking it."""
    ok = c.authorize(pay("probe", amount)).decision.approved
    if ok:
        c.void("probe")
    return ok


# settle, void, refund


def test_a_timeout_is_resolved_by_asking_and_paid_once() -> None:
    c, rail = client()
    rail.script = [TimeoutError()]
    r = c.pay(pay())
    assert r.paid and rail.calls == ["p1"]  # the rail knew
    rail.script, rail.blind = [TimeoutError()], True
    r = c.pay(pay("p2"))
    assert r.outcome and r.outcome.status == "unknown" and r.outcome.code == "TimeoutError"
    again = c.pay(pay("p2"))
    assert again.outcome and again.outcome.status == "unknown" and rail.calls == ["p1", "p2"]
    with pytest.raises(PayError, match="cannot say"):
        c.void("p2")
    rail.blind = False
    assert c.pay(pay("p2")).paid and rail.calls == ["p1", "p2"]


def test_a_rail_that_answers_badly_cannot_lose_the_payment() -> None:
    c, rail = client(replace(M, total_minor=15_000))
    rail.script, rail.blind = [Outcome("other", "succeeded", 0, "USD")], True
    r = c.pay(pay())  # the wrong id, and no amount
    assert r.outcome and r.outcome.intent == "p1"
    assert [d.kind for d in r.differences] == ["less_than_approved"]
    assert not room(c, 6_000)  # 0.00 would have given the whole budget back

    c, rail = client()
    rail.pay = lambda i: None  # type: ignore[method-assign]
    r = c.pay(pay())
    assert r.outcome and r.outcome.status == "unknown"


def test_a_refused_retry_still_says_that_the_first_try_paid() -> None:
    at = [NOW]
    c, rail = client(now=lambda: at[0])
    rail.script, rail.blind = [TimeoutError()], True
    c.pay(pay())
    at[0], rail.blind = M.valid_until, False
    r = c.pay(pay())
    assert r.decision.verdict == "stop" and r.paid and rail.calls == ["p1"]
    assert c.pay(pay("p2")).outcome is None and rail.calls == ["p1"]


def test_a_rail_that_forgot_an_old_payment_does_not_get_it_again() -> None:
    c, rail = client()
    first = c.pay(pay())
    for said in (None, Outcome("p1", "failed"), Outcome("p1", "unknown")):
        rail.status = lambda _, said=said: said  # type: ignore[method-assign, misc]
        again = c.pay(pay())
        assert again.paid and again.settled == first.settled and rail.calls == ["p1"]


def test_a_hold_or_a_sent_payment_the_rail_forgot_is_not_sent_again() -> None:
    c, rail = client()
    rail.status = lambda _: None  # type: ignore[method-assign, assignment]
    for n, status in enumerate(("authorized", "pending")):
        rail.script = [Outcome(f"p{n}", status, 10_000, "USD")]  # type: ignore[arg-type]
        c.pay(pay(f"p{n}"))
        again = c.pay(pay(f"p{n}")).outcome
        assert again and again.status == status
    assert rail.calls == ["p0", "p1"]
    c.authorize(pay("p2"))  # never sent, so this is the first time
    assert c.pay(pay("p2")).paid


def test_money_recorded_without_a_receipt_is_not_sent_again() -> None:
    c, rail = client()
    c.authorize(pay())
    c.store.commit("p1", 10_000)  # the process died before it signed the outcome
    assert c.pay(pay()).paid and rail.calls == []


def test_a_failed_payment_gives_its_budget_back_and_can_be_tried_again() -> None:
    c, rail = client(replace(M, total_minor=15_000))
    rail.state["p1"] = Outcome("p1", "failed", code="R03")
    rail.script = [Outcome("p1", "failed", code="R03")]
    assert not c.pay(pay()).paid
    assert room(c, 15_000)
    del rail.state["p1"]
    assert c.pay(pay()).paid
    assert not room(c, 6_000)


def test_void_is_harmless_twice_and_refused_once_money_moved() -> None:
    at = [NOW]
    c, _ = client(now=lambda: at[0])
    c.authorize(pay())
    first = c.void("p1")
    at[0] += 5
    assert c.void("p1") == first
    c.pay(pay("p2"))
    for p, code in (("p2", "already_sent"), ("nobody", "unknown_intent")):
        with pytest.raises(PayError) as e:
            c.void(p)
        assert e.value.code == code


def test_void_waits_for_a_payment_that_is_being_sent() -> None:
    c, rail = client()
    inside, go_on = threading.Event(), threading.Event()
    send = rail.pay

    def slow(i: Intent) -> Any:
        inside.set()
        assert go_on.wait(10)
        return send(i)

    rail.pay = slow  # type: ignore[method-assign]
    said: list[str] = []

    def void() -> None:
        try:
            c.void("p1")
        except PayError as e:
            said.append(e.code)

    a, b = threading.Thread(target=c.pay, args=(pay(),)), threading.Thread(target=void)
    a.start()
    assert inside.wait(10)
    b.start()
    go_on.set()
    a.join(10)
    b.join(10)
    assert said == ["already_sent"]
    s = c.store.get("p1")
    assert s and s.state == "spent"


def test_the_same_payment_from_many_threads_calls_the_rail_once() -> None:
    c, rail = client()
    got: list[bool] = []
    ts = [threading.Thread(target=lambda: got.append(c.pay(pay()).paid)) for _ in range(12)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert got == [True] * 12 and rail.calls == ["p1"]
    assert verify_chain(c.receipts, c.signer.public) is None


def test_a_refund_that_timed_out_is_repeated_not_doubled() -> None:
    c, rail = client(replace(M, total_minor=10_000))
    c.pay(pay())
    rail.script = [TimeoutError()]
    assert c.refund("p1", 4_000).status == "unknown"
    assert not room(c, 1)  # not returned until someone says so
    assert c.refund("p1", 4_000).amount_minor == 4_000
    assert room(c, 4_000) and not room(c, 4_001)
    with pytest.raises(PayError, match=r"At most 60\.00 USD"):
        c.refund("p1", 6_001)
    assert c.refund("p1").amount_minor == 10_000 and len(rail.keys) == 2


def test_a_return_heard_twice_or_late_counts_once() -> None:
    c, _ = client(replace(M, total_minor=10_000))
    c.pay(pay())
    back = Outcome("p1", "refunded", 10_000, "USD", code="R10")
    assert c.settle(back) == c.settle(back)
    assert room(c, 10_000)
    with pytest.raises(PayError, match="Nothing was reserved"):
        c.settle(Outcome("nobody", "succeeded", 1, "USD"))


def test_the_rail_word_after_a_void_is_recorded_as_a_difference() -> None:
    c, _ = client()
    c.authorize(pay())
    c.void("p1")
    r = c.settle(Outcome("p1", "succeeded", 10_000, "USD"))
    assert [d["kind"] for d in r.body["differences"]] == ["not_approved"]


def test_watch_mode_can_settle_what_could_not_be_counted() -> None:
    c, rail = client(mode="watch")
    rail.script, rail.blind = [TimeoutError()], True
    c.pay(pay(currency="EUR"))  # the mandate is in USD, so its budget is not touched
    held = c.store.get("p1")
    assert held is not None and held.mandate == "m1 in EUR 2"
    r = c.settle(Outcome("p1", "succeeded", 10_500, "EUR", IBAN))
    assert [d["kind"] for d in r.body["differences"]] == ["more_than_approved"]


def test_an_approval_needs_a_name_and_something_to_approve() -> None:
    c, _ = client(replace(M, ask_over_minor=5_000))
    r = c.pay(pay())
    for by, facts, code in ((" ", None, "no_approver"), ("buyer ", None, "self_approval"),
                            ("dana", ["acount"], "nothing_approved")):  # fmt: skip
        with pytest.raises(PayError) as e:
            c.approve(r, by, facts)
        assert e.value.code == code


def test_a_masked_account_from_the_rail_is_not_a_difference() -> None:
    c, rail = client()
    rail.script = [Outcome("p1", "succeeded", 10_000, "USD", "****3333"),
                   Outcome("p2", "succeeded", 10_000, "USD", "****4444")]  # fmt: skip
    assert not c.pay(pay()).differences
    assert [d.kind for d in c.pay(pay("p2")).differences] == ["wrong_account"]


# reconcile


def check(c: Scrumple, *entries: BankEntry, days: int | None = None) -> list[tuple[str, int]]:
    now = None if days is None else NOW + days * DAY
    return [(d.kind, d.amount_minor) for d in reconcile(c.receipts, entries, now=now)]


@pytest.fixture
def paid() -> Scrumple:
    c, _ = client()
    c.pay(pay(reference="INV-1"))
    return c


CASES: dict[str, tuple[list[BankEntry], list[tuple[str, int]]]] = {
    "agrees": ([line()], []),
    "taken in parts": ([line(6_000), line(4_000)], []),
    "twice": ([line(id="a"), line(id="b")], [("charged_twice", 10_000)]),
    "twice, one returned": ([line(id="a"), line(id="b"), line(-10_000)], []),
    "twice, half returned": (
        [line(id="a"), line(id="b"), line(-5_000)], [("charged_twice", 5_000)]),
    "the same line in two exports": ([line(), line()], []),
    "too much": ([line(10_500)], [("more_than_approved", 500)]),
    "a tip added later": ([line(), line(500)], [("more_than_approved", 500)]),
    "too little": ([line(9_000)], [("less_than_approved", -1_000)]),
    "nothing": ([], [("not_charged", -10_000)]),
    "only pending": ([line(status="pending")], [("not_charged", -10_000)]),
    "another account": ([line(account="GB00999988887777")], [("wrong_account", 10_000)]),
    "a masked account": ([line(account="****3333")], []),
    "another currency": ([line(currency="EUR")], [("wrong_currency", 10_000)]),
    "returned by the bank": ([line(), line(-10_000)], [("less_than_approved", -10_000)]),
    "an id we never saw": ([line(), line(700, "px")], [("no_receipt", 700)]),
    "by the rail's own reference": ([line(intent=None, rail_ref="tr_p1")], []),
    "by invoice": ([line(intent=None, reference="inv 1", payee="s1")], []),
    "by invoice, paid again": (
        [line(), line(intent=None, reference="INV-1", id="b")], [("charged_twice", 10_000)]),
    "the invoice of someone else": (
        [line(), line(5, None, reference="INV-1", payee="s2")], [("no_receipt", 5)]),
    "no hint at all": ([line(), line(700, None)], [("no_receipt", 700)]),
}  # fmt: skip


@pytest.mark.parametrize("name", CASES)
def test_what_the_bank_shows(name: str, paid: Scrumple) -> None:
    entries, expected = CASES[name]
    assert check(paid, *entries) == expected


def test_a_charge_may_take_days_to_show(paid: Scrumple) -> None:
    assert check(paid, days=4) == []
    assert check(paid, line(6_000), days=4) == []
    assert check(paid, line(11_000), days=0) == [("more_than_approved", 1_000)]
    assert check(paid, days=5) == [("not_charged", -10_000)]


def test_refunds_are_compared_too(paid: Scrumple) -> None:
    paid.refund("p1", 4_000)
    assert check(paid, line(), line(-4_000)) == []
    assert check(paid, line()) == [("refund_missing", 4_000)]
    assert check(paid, line(), days=1) == []
    assert check(paid, line(), line(-3_000)) == [("refund_missing", 1_000)]
    paid.refund("p1")
    assert check(paid) == []  # never shown, and nothing should be


def test_money_for_a_payment_nobody_let_through() -> None:
    c, rail = client(replace(M, ask_over_minor=20_000))
    c.pay(pay("held", 30_000))
    c.pay(pay("stopped", 60_000))
    c.authorize(pay("void"))
    c.void("void")
    rail.script = [Outcome("failed", "failed")]
    rail.state["failed"] = Outcome("failed", "failed")
    c.pay(pay("failed"))
    found = reconcile(c.receipts, [line(7, i, i) for i in ("held", "stopped", "void", "failed")])
    assert {d.kind for d in found} == {"not_approved"}
    assert [d.text.split("was ")[1] for d in found] == [
        "held for a person", "stopped", "voided", "recorded as failed"]  # fmt: skip
    assert reconcile(c.receipts, []) == ()
    assert check(c, line(7, "held"), line(-7, "held")) == []


def test_watch_mode_money_is_not_called_unapproved() -> None:
    c, _ = client(mode="watch")
    assert c.pay(pay(amount=60_000)).decision.verdict == "stop"
    assert check(c, line(60_000)) == []


def test_an_approval_used_and_never_reported_is_matched_by_the_bank() -> None:
    c, _ = client()
    c.authorize(pay())  # the process died before it could settle
    assert check(c) == [] and check(c, line()) == []


def test_an_unknown_payment_says_its_budget_is_still_held() -> None:
    c, rail = client()
    rail.script, rail.blind = [TimeoutError()], True
    c.pay(pay())
    (d,) = reconcile(c.receipts, [])
    assert d.kind == "not_charged" and "still set aside" in d.text
    c.settle(Outcome("p1", "authorized", 10_000, "USD"))
    assert reconcile(c.receipts, []) == ()  # a hold on a card is not yet a charge


def test_instalments_without_ids_are_told_apart_by_amount_or_reported() -> None:
    c, _ = client()
    for n, amount in enumerate((10_000, 10_000, 20_000)):
        assert c.pay(pay(f"p{n}", amount, reference="INV-1")).paid

    def part(amount: int, id: str) -> BankEntry:
        return line(amount, None, id, reference="INV-1", payee="s1")

    three = [part(10_000, "a"), part(10_000, "b"), part(20_000, "c")]
    assert check(c, *three) == []
    assert check(c, *three, part(10_000, "d")) == [("charged_twice", 10_000)]
    c.refund("p1")
    assert check(c, *three, part(-10_000, "d")) == []
    (d,) = reconcile(c.receipts, [*three, part(-10_000, "d"), part(777, "e")])
    assert d.kind == "no_receipt" and "p0 or p1 or p2" in d.text


def test_a_line_that_only_looks_like_a_payment_is_not_matched() -> None:
    c, _ = client()
    c.pay(pay())
    found = reconcile(c.receipts, [line(intent=None)], now=NOW)
    assert [d.kind for d in found] == ["no_receipt"] and "may belong to p1" in found[0].text


def test_units_smaller_than_a_cent_are_not_lost() -> None:
    c, _ = client(replace(M, scale=6))
    c.pay(pay(amount=1_200, scale=6))
    assert check(c, line(1)) == [("more_than_approved", 8_800)]  # 0.01 USD for 0.0012
    (d,) = reconcile(c.receipts, [])
    assert (d.amount_minor, d.scale) == (-1_200, 6)


def test_two_tenants_are_not_mixed() -> None:
    a, _ = client()
    b, _ = client(tenant="other")
    a.pay(pay())
    b.pay(pay())
    with pytest.raises(PayError, match="one tenant"):
        reconcile([*a.receipts, *b.receipts], [])


amounts = st.integers(1, 20_000)


@settings(max_examples=60, deadline=None)
@given(
    st.lists(amounts, max_size=8),
    st.randoms(use_true_random=False),
    st.lists(st.tuples(amounts, st.sampled_from(["p0", "p1", "ghost", None])), max_size=4),
)
def test_an_honest_bank_agrees_and_extra_money_is_always_reported(
    sizes: list[int], rnd: Any, extra: list[tuple[int, str | None]]
) -> None:
    c, _ = client(replace(M, total_minor=10**6))
    honest = []
    for n, amount in enumerate(sizes):
        ref = f"INV-{n % 3}"
        assert c.pay(pay(f"p{n}", amount, reference=ref)).paid
        by: dict[str, Any] = rnd.choice([{"intent": f"p{n}"}, {"rail_ref": f"tr_p{n}"},
                         {"reference": ref, "payee": "s1"}])  # fmt: skip
        honest.append(replace(line(amount, None, f"b{n}"), **by))
    assert reconcile(c.receipts, honest) == ()
    more = [line(a, i, f"x{n}") for n, (a, i) in enumerate(extra)]
    entries = honest + more
    found = reconcile(c.receipts, entries)
    assert sum(d.amount_minor for d in found) == sum(a for a, _ in extra)
    rnd.shuffle(entries)
    assert reconcile(c.receipts, entries) == found


def test_one_payment_can_have_several_differences_and_each_names_its_line(paid: Scrumple) -> None:
    found = reconcile(paid.receipts, [line(id="a"), line(id="b", account="X1")])
    assert [(d.kind, d.intent, d.ref) for d in found] == [
        ("wrong_account", "p1", "b"), ("charged_twice", "p1", "b")]  # fmt: skip


def test_a_scale_no_amount_can_have_is_refused() -> None:
    for scale in (-1, 31):
        with pytest.raises(PayError) as e:
            pay(scale=scale)
        assert e.value.code == "bad_scale"


def test_hundreds_of_equal_payments_for_one_reference_are_matched_one_to_one() -> None:
    c, _ = client(replace(M, total_minor=10**9))
    for n in range(400):
        c.pay(pay(f"p{n}", 100, reference="TOP-UP"))
    lines = [line(100, None, f"b{n}", reference="TOP-UP") for n in range(401)]
    assert check(c, *lines[:400]) == []
    assert check(c, *lines) == [("charged_twice", 100)]


def test_any_raw_answer_is_kept_out_of_the_receipt() -> None:
    c, rail = client()
    rail.script = [Outcome("p1", "succeeded", 10_000, "USD", IBAN, raw={"fee": 0.3, "x": object()})]
    r = c.pay(pay())
    assert r.paid and r.settled is not None and "raw" not in r.settled.body["outcome"]


@pytest.mark.parametrize(
    "wrong",
    [{"status": "ok"}, "paid", Outcome("p1", "succeeded", "10000", "USD"),  # type: ignore[arg-type]
     Outcome("p1", "done", 10_000, "USD")],  # type: ignore[arg-type]
)  # fmt: skip
def test_an_answer_we_cannot_read_is_unknown(wrong: Any) -> None:
    c, rail = client()
    rail.script, rail.blind = [wrong], True
    r = c.pay(pay())
    assert r.outcome is not None and r.outcome.status == "unknown" and not r.paid
    spend = c.store.get("p1")
    assert spend is not None and spend.state == "held"


def test_a_rail_that_later_says_less_does_not_hide_the_payment() -> None:
    c, rail = client()
    c.pay(pay())
    rail.state["p1"] = Outcome("p1", "succeeded", 3_000, "USD", IBAN)
    r = c.pay(pay())
    assert r.paid and [d.kind for d in r.differences] == ["less_than_approved"]
    spend = c.store.get("p1")
    assert spend is not None and spend.amount_minor == 10_000  # what was counted stays counted
    with pytest.raises(PayError):
        c.settle(rail.state["p1"])


def test_a_callback_that_fails_does_not_hide_the_payment() -> None:
    def boom(_: Any) -> None:
        raise RuntimeError

    c, _ = client(on_result=boom)
    assert c.pay(pay()).paid


def test_a_refund_answer_that_is_not_the_total_is_not_believed() -> None:
    c, rail = client()
    c.pay(pay())
    assert c.refund("p1", 4_000).status == "refunded"
    rail.script = [Outcome("p1", "refunded", 4_000, "USD")]  # only this refund, not both
    assert c.refund("p1", 4_000).status == "unknown"
    assert c.refund("p1", 4_000).amount_minor == 8_000  # the same key, so no third refund
    assert len(rail.keys) == 2


def test_money_that_went_to_somebody_else_is_found() -> None:
    c, _ = client()
    c.pay(pay())
    line = BankEntry("b1", 10_000, "USD", NOW, intent="p1", payee="Evil Corp")
    (d,) = reconcile(c.receipts, [line], now=NOW)
    assert d.kind == "wrong_account" and "Evil Corp" in d.text
    assert reconcile(c.receipts, [replace(line, payee="S1")], now=NOW) == ()
