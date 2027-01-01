from __future__ import annotations

from dataclasses import replace
from random import Random

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.pay import MemoryStore, Spend
from scruple.proving.bank import Bank, Crash, Fault
from scruple.proving.differential import SIGNER, memory, rules
from scruple.proving.invariants import broken
from scruple.proving.trace import BILL, MANDATE, Step, Trace, play, trace_from
from scruple.world.types import DAY, START


@st.composite
def traces(draw: st.DrawFn) -> Trace:
    return trace_from(lambda n: draw(st.integers(0, n - 1)))


def bank(*faults: Fault, at: list[int] | None = None) -> Bank:
    when = at or [START]
    return Bank(lambda: when[0], dict(enumerate(faults)))


@pytest.mark.parametrize(
    ("fault", "raised", "left"),
    [("lost_before", TimeoutError, 0), ("lost_after", TimeoutError, 1),
     ("crash_before", Crash, 0), ("crash_after", Crash, 1)],
)  # fmt: skip
def test_no_answer_says_nothing_about_the_money(
    fault: Fault, raised: type[BaseException], left: int
) -> None:
    b = bank(fault)
    with pytest.raises(raised):
        b.pay(BILL)
    assert len(b.moved) == left
    assert (b.status("a") is not None) == bool(left)


@pytest.mark.parametrize(
    ("fault", "said", "moved", "extra"),
    [("decline", ("failed", 0), 0, 0), ("pending", ("pending", 10_000), 10_000, 0),
     ("more", ("succeeded", 15_000), 10_000, 5_000), ("less", ("succeeded", 5_000), 5_000, 0)],
)  # fmt: skip
def test_what_the_bank_says_and_does(
    fault: Fault, said: tuple[str, int], moved: int, extra: int
) -> None:
    b = bank(fault)
    o = b.pay(BILL)
    assert (o.status, o.amount_minor) == said
    assert (sum(m.amount_minor for m in b.moved), b.extra) == (moved, extra)
    later = b.status("a")
    assert later is not None and later.status == ("failed" if fault == "decline" else "succeeded")


def test_an_id_pays_once_until_the_bank_forgets_it() -> None:
    at = [START]
    b = bank(at=at)
    b.pay(BILL)
    b.pay(BILL)
    assert len(b.moved) == 1
    at[0] += DAY
    assert b.status("a") is not None
    b.pay(BILL)
    assert len(b.moved) == 2


def test_forget_drops_only_what_was_told() -> None:
    b = Bank(lambda: START, {1: "lost_after", 2: "forget"})
    b.pay(BILL)
    with pytest.raises(TimeoutError):
        b.pay(replace(BILL, id="b"))
    assert b.status("b") is not None  # nobody has heard of it yet
    assert b.status("a") is None


def test_forget_drops_a_payment_it_called_pending() -> None:
    b = Bank(lambda: START, {0: "pending", 1: "forget"})
    b.pay(BILL)
    assert b.status("a") is None


def test_a_refund_counts_once_for_each_key() -> None:
    b = bank()
    assert b.refund("a", 1, "k").status == "failed"
    b.pay(BILL)
    assert [b.refund("a", 4_000, k).amount_minor for k in "xxy"] == [4_000, 4_000, 8_000]
    assert sum(m.amount_minor for m in b.moved) == 2_000


def test_a_run_goes_on_after_a_crash_and_asks_again_at_the_end() -> None:
    t = Trace((Step("pay", "a"), Step("settle", "a"), Step("void", "a"), Step("refund", "a"),
               Step("approve", "a")), {0: "crash_after"})  # fmt: skip
    seen = play(t, memory())
    assert seen.answers[:5] == (
        {"crash": "pay"}, {"settled": "succeeded"}, {"refused": "already_sent"},
        {"refund": "refunded"}, {"nothing": "held"},
    )  # fmt: skip
    assert [m.amount_minor for m in seen.moved] == [10_000, -10_000]
    assert seen.left_minor == MANDATE.total_minor


def test_a_person_says_yes() -> None:
    t = Trace((Step("pay", "a"), Step("approve", "a"), Step("pay", "a")),
              mandate=replace(MANDATE, ask_over_minor=1))  # fmt: skip
    held, yes, paid, _ = play(t, memory()).answers
    assert (held["verdict"], yes, paid["verdict"]) == ("hold", {"approved": "a"}, "approve")


def test_one_number_makes_one_run() -> None:
    a, b = (trace_from(Random(5).randrange) for _ in range(2))
    assert a == b and play(a, memory()) == play(b, memory())


def test_the_runs_reach_the_cases_that_matter() -> None:
    """A test of the generator: a run in which every payment is refused would prove nothing."""
    answers = [a for n in range(300) for a in play(trace_from(Random(n).randrange),
                                                   memory()).answers]  # fmt: skip
    seen = {(a.get("verdict"), (a.get("outcome") or ("none",))[0]) for a in answers}
    assert {("approve", s) for s in ("succeeded", "failed", "unknown", "pending")} <= seen
    assert {("hold", "none"), ("stop", "none"), ("stop", "succeeded")} <= seen
    assert {"settled", "refund", "approved", "crash"} <= {k for a in answers for k in a}


@settings(max_examples=150, deadline=None)
@given(traces())
def test_no_rule_breaks_in_any_run(trace: Trace) -> None:
    assert rules(trace) == []


def test_a_store_that_gives_money_back_too_early_is_caught() -> None:
    """A test of the harness: here a payment that timed out frees its budget."""

    class Hopeful(MemoryStore):
        def reserve(self, *args, **kwargs) -> Spend:  # type: ignore[no-untyped-def]
            s = super().reserve(*args, **kwargs)
            self.release(s.intent)
            return s

    found = set()
    for n in range(300):
        t = trace_from(Random(n).randrange)
        seen = play(t, memory(Hopeful))
        found |= {*broken(seen.moved, seen.receipts, SIGNER.public, t.mandate, seen.left_minor)}
    assert "lost_money" in found
