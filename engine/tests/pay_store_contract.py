"""What every payment store must do. Subclass `StoreContract`, give it `make`, and pytest runs
the whole suite on your store:

    class TestMine(StoreContract):
        def make(self) -> Store: ...   # a new, empty store

Each store method may be its own transaction. `make` must return something that several
threads can use at once."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.pay import Approval, Intent, Mandate, PayError, Receipt, Signer, Store, Term
from scruple.pay.receipt import GENESIS, verify_chain
from scruple.pay.state import TOTALS, Spend, reference_key, spending_terms

NOW = 1_800_000_000_000
HOUR = 3_600_000
M = Mandate("m1", "acme", "buyer", "USD", 50_000, 100_000, NOW - 1, NOW + 10**9)
SIGNER = Signer.from_seed(b"contract")


def pay(i: str = "p1", amount: int = 10_000, **k: object) -> Intent:
    return replace(Intent(i, "buyer", "m1", amount, "USD", "s1"), **k)  # type: ignore[arg-type]


def reserve(s: Store, i: Intent, m: Mandate = M, now: int = NOW, **k: object) -> Spend:
    return s.reserve(m, i, f"{i.id}/{i.amount_minor}", now, **k)  # type: ignore[arg-type]


def paid(s: Store, i: Intent, m: Mandate = M, now: int = NOW, **k: object) -> Spend:
    reserve(s, i, m, now, **k)
    return s.commit(i.id, i.amount_minor, now)


def refused(code: str, call: Callable[[], object]) -> None:
    with pytest.raises(PayError) as e:
        call()
    assert e.value.code == code


def left(s: Store, m: Mandate = M, now: int = NOW) -> int:
    """What the mandate still has room for."""
    value = s.terms(m, pay("another"), now)[0].value
    assert isinstance(value, int)
    return value


def receipt(i: str) -> Callable[[int, str], Receipt]:
    return lambda seq, prev: SIGNER.sign(
        {"tenant": "t", "seq": seq, "prev": prev, "intent": {"id": i}}
    )


class StoreContract:
    def make(self) -> Store:
        raise NotImplementedError

    def test_a_reservation_is_made_once(self) -> None:
        s = self.make()
        i = pay(reference="INV-1", account="US1", scale=2)
        first = reserve(s, i)
        assert (first.fresh, first.state, first.approved_minor) == (True, "held", 10_000)
        assert (first.account, first.reference, first.scale, first.at) == ("US1", "INV-1", 2, NOW)
        assert not reserve(s, i).fresh
        assert left(s) == 90_000
        refused("intent_reused", lambda: reserve(s, replace(i, amount_minor=9)))
        assert s.get("p1") == first and s.get("p2") is None

    def test_a_payment_that_does_not_fit_is_refused_and_changes_nothing(self) -> None:
        s = self.make()
        reserve(s, pay(amount=60_000))
        refused("state_amount", lambda: reserve(s, pay("p2", 40_001)))
        refused("state_amount", lambda: reserve(s, pay("p2", 0)))
        refused("state_currency", lambda: reserve(s, pay("p2", currency="EUR")))
        refused("state_scale", lambda: reserve(s, pay("p2", scale=6)))
        assert s.get("p2") is None and left(s) == 40_000
        assert reserve(s, pay("p2", 40_000)).fresh

    def test_a_person_can_lift_the_count_and_nothing_else(self) -> None:
        s, m = self.make(), replace(M, max_payments=1)
        reserve(s, pay(), m)
        refused("state_payments", lambda: reserve(s, pay("p2"), m))
        refused("state_amount", lambda: reserve(
            s, pay("p2", 90_001), m, waived=frozenset({"payments"})))  # fmt: skip
        assert reserve(s, pay("p2"), m, waived=frozenset({"payments"})).fresh

    def test_what_the_rail_took_is_what_counts(self) -> None:
        s = self.make()
        reserve(s, pay())
        assert s.commit("p1", 12_000, NOW).amount_minor == 12_000
        assert left(s) == 88_000
        assert s.commit("p1", 15_000, NOW).approved_minor == 10_000
        refused("already_settled", lambda: s.commit("p1", 14_999, NOW))
        refused("already_settled", lambda: s.release("p1"))
        refused("unknown_intent", lambda: s.commit("p2", 1))
        refused("unknown_intent", lambda: s.release("p2"))
        refused("unknown_intent", lambda: s.refund("p2", 1))
        assert left(s) == 85_000

    def test_released_money_comes_back_unless_it_moved_after_all(self) -> None:
        s = self.make()
        reserve(s, pay())
        assert s.release("p1").state == "released" == s.release("p1").state
        assert left(s) == 100_000
        assert reserve(s, pay()).state == "held" and left(s) == 90_000  # tried again
        s.release("p1")
        s.commit("p1", 10_000, NOW)
        assert left(s) == 90_000

    def test_refunds_state_the_total_returned(self) -> None:
        s = self.make()
        paid(s, pay(reference="INV-1"))
        assert s.refund("p1", 4_000).net_minor == s.refund("p1", 4_000).net_minor == 6_000
        assert left(s) == 94_000
        assert s.refund("p1", 99_000).net_minor == 0  # never more than was paid
        assert left(s) == 100_000
        assert reserve(s, pay("p2", reference="INV-1")).fresh

    def test_one_reference_is_paid_once_under_any_mandate_and_spelling(self) -> None:
        s, other = self.make(), replace(M, id="m2")
        reserve(s, pay(reference="INV-1"))
        again = pay("p2", reference="inv 1", mandate="m2")
        refused("state_already_paid", lambda: reserve(s, again, other))
        assert reserve(s, replace(again, id="p3", payee="s2"), other).fresh
        assert reserve(s, replace(again, id="p4", reference=None), other).fresh
        s.release("p1")
        assert reserve(s, again, other).fresh

    def test_instalments_stop_at_what_is_owed(self) -> None:
        s = self.make()
        paid(s, pay("a", reference="INV-1"), owed=25_000)
        b = pay("b", 15_001, reference="INV-1")
        refused("state_amount", lambda: reserve(s, b, owed=25_000))
        reserve(s, replace(b, amount_minor=15_000), owed=25_000)
        refused("state_already_paid", lambda: reserve(
            s, pay("c", 1, reference="INV-1"), owed=25_000))  # fmt: skip

    def test_a_rolling_period_forgets_payments_but_not_open_ones(self) -> None:
        s, m = self.make(), replace(M, period_ms=HOUR)
        paid(s, pay("a"), m)
        reserve(s, pay("b", 20_000), m)
        assert left(s, m, NOW + HOUR - 1) == 70_000
        assert left(s, m, NOW + HOUR) == 80_000
        s.commit("b", 20_000, NOW + 2 * HOUR)  # settled late: counted from then
        assert left(s, m, NOW + 3 * HOUR - 1) == 80_000
        assert left(s, m, NOW + 3 * HOUR) == 100_000
        assert left(s, m, NOW) == 70_000  # a clock that is set back sees them again

    def test_a_payment_settled_just_as_the_period_starts_is_outside_it(self) -> None:
        s, m = self.make(), replace(M, period_ms=HOUR)
        reserve(s, pay("a"), m)
        reserve(s, pay("b"), m, NOW + HOUR)  # the period now starts at NOW
        s.commit("a", 10_000, NOW)
        assert left(s, m, NOW + HOUR) == 90_000

    def test_a_new_version_of_a_mandate_sees_what_the_old_one_spent(self) -> None:
        s = self.make()
        paid(s, pay("a"))
        paid(s, pay("b"), now=NOW + HOUR)
        hourly = replace(M, period_ms=HOUR, version=2)
        assert left(s, hourly, NOW + HOUR) == 90_000
        paid(s, pay("c"), hourly, NOW + HOUR)
        assert left(s, M, NOW + HOUR) == 70_000
        assert left(s, hourly, NOW + HOUR) == 80_000

    def test_an_approval_is_kept_and_a_later_one_replaces_it(self) -> None:
        s = self.make()
        yes = Approval("d1", ("approval",), "dana", NOW, ("k1", "k2"))
        assert s.approval("d1") is None
        s.approve(yes)
        assert s.approval("d1") == yes and s.approval("d2") is None
        s.approve(replace(yes, by="lee", problems=()))
        assert s.approval("d1") == replace(yes, by="lee", problems=())

    def test_receipts_form_one_chain(self) -> None:
        s = self.make()
        made = [s.append(receipt(i)) for i in ("a", "b", "a")]
        assert made[0].body["prev"] == GENESIS
        assert s.receipts() == tuple(made) and s.receipts("a") == (made[0], made[2])
        assert s.receipts("c") == ()
        with pytest.raises(ZeroDivisionError):
            s.append(lambda seq, prev: 1 // 0)  # type: ignore[arg-type,return-value]
        s.append(receipt("é"))
        assert [r.body["seq"] for r in s.receipts()] == [0, 1, 2, 3]
        assert verify_chain(s.receipts(), SIGNER.public) is None

    def test_overlapping_calls_never_pass_the_budget_or_break_the_chain(self) -> None:
        s, fresh, other = self.make(), [], []
        start = threading.Barrier(6)

        def work(me: int) -> None:
            start.wait()
            for n in range(6):  # every thread tries the same 36 payments, each in its own order
                i = f"p{(n * 7 + me * 6) % 36}"
                try:
                    if reserve(s, pay(i)).fresh:
                        fresh.append(i)
                        s.append(receipt(i))
                except PayError as e:
                    other.append(e.code)

        threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(fresh) == len(set(fresh)) == 10 and left(s) == 0
        assert set(other) == {"state_amount"}
        assert len(s.receipts()) == 10 and verify_chain(s.receipts(), SIGNER.public) is None

    def test_running_totals_always_equal_a_full_count(self) -> None:
        settings(max_examples=40, deadline=None)(given(st.data())(self._totals))()

    def _totals(self, data: st.DataObject) -> None:
        s, past, now = self.make(), dict[str, Spend](), NOW
        mandates = [M, replace(M, period_ms=HOUR), replace(M, period_ms=2 * HOUR),
                    replace(M, id="m2", period_ms=HOUR)]  # fmt: skip
        ids, amounts = st.sampled_from("abcdef"), st.integers(1, 9_000)
        for _ in range(data.draw(st.integers(1, 20))):
            now += data.draw(st.sampled_from((0, 1, HOUR // 2, HOUR, -HOUR)))
            m, i, a = data.draw(st.sampled_from(mandates)), data.draw(ids), data.draw(amounts)
            ref = data.draw(st.sampled_from((None, "INV-1", "inv1", "INV-2")))
            want = pay(i, a, reference=ref)
            try:
                match data.draw(st.sampled_from(("reserve", "commit", "release", "refund"))):
                    case "reserve":
                        past[i] = s.reserve(m, want, f"{a}{ref}", now, waived=TOTALS)
                    case "commit":
                        past[i] = s.commit(i, a, now)
                    case "release":
                        past[i] = s.release(i)
                    case _:
                        past[i] = s.refund(i, a)
            except PayError as e:
                if e.code not in ("intent_reused", "unknown_intent", "already_settled"):
                    raise
            for m in mandates:
                seen = s.terms(m, want, now, owed=20_000)
                assert seen == counted(past.values(), m, want, now, owed=20_000)


def counted(past: object, m: Mandate, i: Intent, now: int, owed: int) -> tuple[Term, ...]:
    """The slow, plain way to the same answer: look at every payment."""
    live = [s for s in past if s.state != "released" and s.intent != i.id]  # type: ignore[attr-defined]
    mine = [s for s in live if s.mandate == m.id
            and (m.period_ms is None or s.state == "held" or s.at > now - m.period_ms)]  # fmt: skip
    paid = sum(s.net_minor for s in live if i.reference and s.reference
               and reference_key(s.reference) == reference_key(i.reference))  # fmt: skip
    return spending_terms(m, i, spent=sum(s.net_minor for s in mine), count=len(mine),
                          paid=paid, owed=owed)  # fmt: skip
