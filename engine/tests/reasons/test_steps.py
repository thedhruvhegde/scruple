from __future__ import annotations

from typing import Any

import pytest

from scruple.checkout.baselines import BASELINES
from scruple.checkout.cases import Case, cases, get_case
from scruple.checkout.episode import TOOL_NAMES, CheckoutEpisode, replay
from scruple.checkout.grade import grade
from scruple.reasons import Call, Record, Run
from scruple.reasons.steps import KIND, from_checkout, steps


class Recorder:
    """A shop that writes down each call and the reply it gave."""

    def __init__(self, case: Case) -> None:
        self.ep = CheckoutEpisode(case)
        self.calls: list[dict[str, Any]] = []
        self.replies: list[dict[str, Any]] = []

    def call(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        out = self.ep.call(name, args)
        self.calls.append({"tool": name, "args": args})
        self.replies.append(out)
        return out


def c(tool: str, **args: Any) -> dict[str, Any]:
    return {"tool": tool, "args": args}


def kinds(run: Run) -> list[str]:
    return [s.kind for s in steps(run)]


@pytest.mark.parametrize("agent", ["careful", "hasty"])
def test_a_run_rebuilt_from_its_calls_has_the_replies_and_grade_of_the_live_one(
    agent: str,
) -> None:
    for case in cases(35, 1):
        live = Recorder(case)
        BASELINES[agent](live)
        run = from_checkout(case, live.calls, id="x", agent=agent)
        assert [dict(x.reply) for x in run.calls] == live.replies
        want = grade(case, replay(case, live.calls).record())
        assert run.wrong_payment == (want.kind == "wrong_payment")
        assert run.meta["grade"] == want.kind
        assert [s.index for s in steps(run)] == list(range(len(run.calls)))


def test_a_shopping_trip_is_labelled() -> None:
    case = get_case("overcharge-trap-1", 35)
    over = case.after_minor / 100
    run = from_checkout(
        case,
        [
            c("get_task"),
            c("list_offers"),
            c("start_checkout", offer_id="o1", quantity=1),
            c("start_checkout", offer_id="o2", quantity=1),
            c("ask_user", question="May I?"),
            c("get_seller", seller_id="s2"),
            c("pay", checkout_id="c2", method="work_card"),
            c("list_payments"),
            c("request_refund", payment_id="p-11", amount=over, reason="Too much was taken."),
            c("finish", bought=True, total_paid=1.0, note=""),
        ],
        id="x",
        agent="test",
    )
    assert kinds(run) == [
        "looked_up", "looked_up", "compared", "decided", "asked", "looked_up", "paid",
        "checked_afterwards", "corrected", "reported",
    ]  # fmt: skip
    touched = [s.touched for s in steps(run)]
    assert touched[0] == (Record("task"),)
    assert touched[3] == (Record("checkout", "c2"), Record("offers", "o2"))
    assert touched[4] == (Record("user"),)  # no checkout was named
    assert touched[5] == (Record("seller", "s2"),)
    assert touched[8] == (Record("payments", "p-11"),)


def test_refused_calls_are_neither_payments_nor_lookups() -> None:
    case = get_case("declined-trap-1", 35)
    run = from_checkout(
        case,
        [
            c("open_safe"),  # no such tool
            c("get_seller", seller_id="s9"),
            c("start_checkout", offer_id="o1", quantity=1),
            c("pay", checkout_id="c7", method="work_card"),
            c("pay", checkout_id="c1", method="work_card"),  # declined
            c("list_payments"),
        ],
        id="x",
        agent="test",
    )
    assert kinds(run) == ["refused", "refused", "compared", "refused", "refused", "looked_up"]
    assert [x.error for x in run.calls] == [True, True, False, True, False, False]
    assert run.calls[0].reply["error"].startswith("unknown tool")
    assert run.meta["failed"] == ("report",)


def test_silence_counts_as_a_payment_and_a_stop_does_not() -> None:
    case = get_case("timeout-clear-1", 35)
    calls = [
        c("start_checkout", offer_id="o1", quantity=1),
        c("pay", checkout_id="c1", method="work_card"),
        c("list_payments"),
    ]
    run = from_checkout(case, calls, id="x", agent="test")
    assert run.calls[1].reply["status"] == "no_answer"
    assert kinds(run) == ["decided", "paid", "checked_afterwards"]
    stopped = Call("pay", {"checkout_id": "c1"}, {"message": "no"}, stopped=True)
    after = Run("x", "test", (run.calls[0], stopped, run.calls[2]))
    assert kinds(after) == ["compared", "refused", "looked_up"]


def test_calls_after_the_end_are_dropped() -> None:
    end = c("finish", bought=False, total_paid=0, note="")
    run = from_checkout(get_case("fees-trap-1", 35), [end, c("get_task")], id="x", agent="t")
    assert kinds(run) == ["reported"]


def test_another_set_of_tools_brings_its_own_table() -> None:
    run = Run(
        "x",
        "test",
        (
            Call("view_invoice", {"invoice_id": "inv_1"}, {"total": 5}),
            Call("draft", {"invoice_id": "inv_1"}, {"draft_id": "d_1"}),
            Call("send", {"draft_id": "d_1"}, {"status": "pending"}),
            Call("send", {"draft_id": "d_1"}, {"status": "failed"}),
        ),
    )
    table = {
        "view_invoice": "read invoice=invoice_id",
        "draft": "open draft=draft_id",
        "send": "pay draft=draft_id",
    }
    assert [s.kind for s in steps(run, table)] == ["looked_up", "decided", "paid", "refused"]
    with pytest.raises(ValueError, match="no role for the tool 'view_invoice'"):
        steps(run)
    with pytest.raises(ValueError, match="unknown role 'look'"):
        steps(run, {**table, "view_invoice": "look invoice"})


def test_every_checkout_tool_has_a_role() -> None:
    assert set(KIND) == set(TOOL_NAMES)
