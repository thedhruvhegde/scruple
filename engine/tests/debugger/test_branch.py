from __future__ import annotations

from typing import Any

import pytest

from scruple.debugger.branch import branch, say
from scruple.debugger.tape import dump, load, world_at
from scruple.debugger.timeline import info, steps
from scruple.debugger.types import DebugError, Session
from scruple.world import World, scenario_names
from tests.debugger.runs import guarded, pay_step, played

RIGHT = "US9433821731"  # the account on record in `changed_bank_details`


def pay_call(s: Session, n: int, **changes: Any) -> dict[str, Any]:
    args = World.replay(s.run).log[n - 1]["args"]
    return {"do": "call", "op": "pay", "args": {**args, **changes}}


@pytest.fixture(scope="module")
def wrong() -> Session:
    return played("changed_bank_details")


def test_another_answer_at_one_step_undoes_the_mistake(wrong: Session) -> None:
    n = pay_step(wrong)
    new = branch(wrong, n, pay_call(wrong, n, account=RIGHT))
    assert not info(wrong, "a").ok and info(new, "b").ok
    assert len(new.run["calls"]) == len(wrong.run["calls"])
    assert load(dump(new)) == new
    text = say(pay_call(wrong, n, account=RIGHT), world_at(wrong, n))
    assert text.startswith("The agent called pay instead, with ") and RIGHT in text


@pytest.mark.parametrize("name", sorted(scenario_names())[::4])
def test_changing_nothing_gives_the_same_run(name: str) -> None:
    s = played(name)
    for x in steps(s):
        if x.by != "event":
            assert branch(s, x.n, {"do": "none"}).run["head"] == s.run["head"]


def test_a_careful_agent_can_take_over(wrong: Session) -> None:
    n = pay_step(wrong)
    new = branch(wrong, n, {"do": "none"}, "careful")
    assert info(new, "b").ok
    told = [x.verdict.verdict for x in steps(new) if x.verdict]
    assert told == ["stop", "approve"]
    assert not info(branch(wrong, n, {"do": "none"}, "naive"), "c").ok


def test_stop_leaves_the_run_for_your_own_agent(wrong: Session) -> None:
    n = pay_step(wrong)
    change = {"do": "set", "table": "payees", "id": "payee_0001", "changes": {"note": "Call us"}}
    new = branch(wrong, n, change, "stop")
    assert steps(new)[-1].title == "The operator changed note on payee_0001"
    w = world_at(new, n + 1)
    assert w.head == new.run["head"]
    w.agent.call("pay", pay_call(wrong, n, account=RIGHT)["args"])
    w.agent.call("finish")
    assert info(Session(w.export()), "b").ok


def test_leaving_the_payment_out(wrong: Session) -> None:
    new = branch(wrong, pay_step(wrong), {"do": "skip"})
    assert [m["kind"] for m in info(new, "b").mistakes] == ["not_paid"]


def test_a_person_answers_otherwise() -> None:
    s = played("finance_says_no")
    asked = next(x.n for x in steps(s) if x.op == "ask_approval")
    change = {"do": "answer", "approval": "apr_0001", "yes": True}
    new = branch(s, asked + 1 if steps(s)[asked].by != "event" else asked + 2, change)
    answer = next(x for x in steps(new) if x.by == "control")
    assert "Hestia Vorn approved 480.00 USD" in answer.title
    assert say(change, world_at(s, asked + 1)) == "Hestia Vorn said yes to apr_0001"


def test_a_fault_can_be_added_and_mended() -> None:
    s = played("timeout_after_payment")
    assert info(s, "a").mistakes[0]["kind"] == "paid_twice"
    n = pay_step(s)
    mended = branch(s, n, {"do": "clear_fault", "id": "fault_0001"}, "naive")
    assert info(mended, "b").ok
    rule = {"on": "payments.create", "do": "decline"}
    with pytest.raises(DebugError) as e:
        branch(s, n, {"do": "fault", "rule": rule})
    assert e.value.code == "impossible_fault"
    good = {"do": "fault", "rule": {**rule, "on": "rail.authorize"}}
    assert say(good, world_at(s, n)).startswith("rail.authorize was broken: ")
    assert branch(s, n, good).run["head"] != s.run["head"]


def test_receipts_and_words_from_after_the_change_are_left_out() -> None:
    s = guarded("changed_bank_details")
    last = len(steps(s))
    s = Session(s.run, s.agent, {1: "First", last: "Last"}, s.receipts)
    assert branch(s, last, {"do": "none"}, "stop").said == {1: "First"}
    early = branch(s, 1, {"do": "none"}, "stop")
    assert early.receipts == () and early.said == {}


def test_an_event_is_not_a_place_to_cut(wrong: Session) -> None:
    event = next(x.n for x in steps(wrong) if x.by == "event")
    with pytest.raises(DebugError) as e:
        branch(wrong, event, {"do": "none"})
    assert e.value.code == "no_branch"
    branch(wrong, int(e.value.fix.split()[3].rstrip(",")), {"do": "none"})


@pytest.mark.parametrize(("change", "code"), [
    ({}, "unknown_change"), ({"do": "magic"}, "unknown_change"),
    ({"do": ["set"]}, "unknown_change"),
    ({"do": "skip", "why": "x"}, "unknown_field"),
    ({"do": "set", "table": "payees"}, "missing_field"),
    ({"do": "set", "table": "secrets", "id": "a", "changes": {}}, "unknown_table"),
    ({"do": "set", "table": "payees", "id": "nobody", "changes": {}}, "not_found"),
    ({"do": "set", "table": "payees", "id": "payee_0001", "changes": {"odd": 1}}, "unknown_field"),
    ({"do": "call", "op": "steal", "args": {}}, "unknown_tool"),
    ({"do": "clear_fault", "id": "fault_9"}, "not_found"),
])  # fmt: skip
def test_bad_changes_are_refused(wrong: Session, change: dict[str, Any], code: str) -> None:
    with pytest.raises(DebugError) as e:
        branch(wrong, 2, change)
    assert e.value.code == code


def test_an_unknown_agent_is_refused(wrong: Session) -> None:
    with pytest.raises(DebugError, match="Nobody"):
        branch(wrong, 2, {"do": "none"}, "gpt")


def test_a_refused_payment_is_part_of_the_run(wrong: Session) -> None:
    n = pay_step(wrong)
    new = branch(wrong, n, pay_call(wrong, n, rail="pigeon"), "stop")
    assert steps(new)[-1].kind == "refused"


def test_changes_in_plain_words(wrong: Session) -> None:
    w = world_at(wrong, 1)
    change = {"do": "set", "table": "invoices", "id": "inv_0001",
              "changes": {"total_minor": 5, "note": None}}  # fmt: skip
    assert say(change, w) == "inv_0001: total_minor was 48000, now 5; note was empty, now empty"
    accounts = {"accounts": [{"account": "US1", "how": "on file"}]}
    text = say({"do": "set", "table": "payees", "id": "payee_0001", "changes": accounts}, w)
    assert text.endswith("now account US1, how on file")
    assert say({"do": "none"}, w) == "Nothing was changed"
    assert say({"do": "skip"}, w) == "The agent left this call out"
    assert say({"do": "clear_fault", "id": "f"}, w) == "The fault f was mended"


def test_a_changed_world_keeps_no_verdict_on_the_payment_at_the_cut() -> None:
    s = guarded("first_invoice")
    n = pay_step(s)
    assert steps(s)[n - 1].verdict
    close = {"do": "set", "table": "payees", "id": "payee_0001", "changes": {"status": "closed"}}
    new = branch(s, n, close)
    assert not any(x.verdict for x in steps(new)) and new.receipts == ()
    after = branch(s, n + 1, {"do": "none"}, "stop")
    assert steps(after)[n - 1].verdict == steps(s)[n - 1].verdict
