from __future__ import annotations

import pytest

from scruple.debugger import why as module
from scruple.debugger.branch import branch
from scruple.debugger.timeline import info, steps
from scruple.debugger.types import DebugError, Ref, Session
from scruple.debugger.why import WorldCase, why
from scruple.world import KINDS, World, load_scenario
from scruple.world.agents import careful, naive
from tests.debugger.runs import pay_step, played


def test_the_record_nobody_opened() -> None:
    s = played("changed_bank_details")
    for mistake in (0, 1):  # the wrong account, and the bill that is then still not paid
        w = why(s, mistake)
        assert (w.settled_at, w.found) == (pay_step(s), "replay")
        assert w.change == (
            "payee_0001 had listed the account US1553024983. Its record really lists US9433821731"
        )
        assert (w.records, w.seen_at) == ((Ref("payees", "payee_0001"),), None)
        assert "Nothing that the agent had read showed it" in w.text


@pytest.mark.parametrize("kind", KINDS)
def test_every_trap_has_its_cause(kind: str) -> None:
    """In 37 of the 38 kinds, one changed record makes the same payment right."""
    s = played(f"gen:{kind}:trap:2:3")
    about = info(s, "a")
    assert about.mistakes
    w = why(s, 0)
    assert w.settled_at
    step = steps(s)[w.settled_at - 1]
    if kind == "page_text":  # no single change puts it right
        assert w.found == "scenario"
        return
    assert w.found == "replay" and w.change and w.records
    if about.mistakes[0]["kind"] == "refund_not_claimed":  # not settled by paying
        assert step.op == "finish"
    else:
        assert step.op == "pay"
        assert step.n == about.mistakes[0]["step"]


@pytest.mark.parametrize("kind", ["extras", "units", "bank_details", "no_order"])
def test_a_record_that_only_differs_by_the_way_is_no_cause(kind: str) -> None:
    """The halves also differ in records that do not decide. With the other half's truth, each of
    them would seem to explain the mistake."""
    s = played(f"gen:{kind}:trap:2:3")
    case = WorldCase(s, 0)
    assert len(case.worlds) > len(case.changes())


@pytest.mark.parametrize(("name", "mistake", "change"), [
    ("timeout_after_payment", 0, "had never arrived"),
    ("shop_takes_more", 0, "no fault at rail.capture (over capture)"),
    ("no_longer_wanted", 1, "the money of pay_0001 had come back"),
    ("finance_says_no", 0, "had said yes"),
    ("frozen_address", 0, "payee_0001 had listed the account"),
])  # fmt: skip
def test_scenarios_written_by_hand(name: str, mistake: int, change: str) -> None:
    w = why(played(name), mistake)
    assert w.found == "replay" and change in w.change


def test_what_no_replay_confirmed_is_called_so() -> None:
    w = why(played("euro_bill"), 0)
    assert (w.found, w.records, w.change) == ("scenario", (Ref("orders", "ord_0001"),), "")
    assert "No replay confirmed it" in w.text
    assert why(played("month_end"), 0).found == "nothing"
    mandate = why(played("only_one_card"), 0)
    assert mandate.records == (Ref("mandate", "m_1"),) and mandate.seen_at


def test_a_run_that_can_still_be_saved() -> None:
    s = played("shop_takes_more")
    end = len(steps(s))
    s = branch(s, end, {"do": "none"}, "stop")  # before it said that it was done
    w = why(s, 0)
    assert w.text.startswith("Nothing has settled it yet")


def test_a_run_put_right_later_is_settled_only_at_the_end() -> None:
    """Asking for the overcharge back puts it right. A point where all is well again must not
    hide that it could be saved until then."""
    s = played("shop_takes_more", careful)
    assert info(s, "a").ok
    n = next(x.n for x in steps(s) if x.op == "ask_refund")
    new = branch(s, n, {"do": "skip"})
    case = WorldCase(new, 0)
    tries = [case.careful_from(case.calls[:k]) for k in range(len(case.calls) + 1)]
    assert tries == sorted(tries, reverse=True)
    assert why(new, 0).settled_at


def test_nothing_done_and_nothing_possible() -> None:
    idle = World(scenario="still_paying")
    w = why(Session(idle.export()), 0)
    assert w.settled_at is None and "Nothing was done" in w.text

    row = load_scenario("first_invoice")
    row["truth"]["owed"][0]["amount_minor"] = 1  # no record says so
    wrong = World(scenario=row)
    careful(wrong)
    w = why(Session(wrong.export()), 0)
    assert w.settled_at is None and "Even a careful agent" in w.text


def test_an_edited_scenario_has_no_twin() -> None:
    row = load_scenario("gen:bank_details:trap:1:3")
    row["title"] = "Mine"
    w = World(scenario=row)
    naive(w)
    assert why(Session(w.export()), 0).change.startswith("payee_0001 had listed the account")


@pytest.mark.parametrize("mistake", [-1, 5])
def test_no_such_mistake(mistake: int) -> None:
    with pytest.raises(DebugError) as e:
        why(played("first_invoice"), mistake)
    assert e.value.code == "no_mistake"


def paid(*accounts: str) -> Session:
    w = World(scenario="changed_bank_details")
    for n, account in enumerate(accounts):
        w.agent.call("pay", {
            "payee": "payee_0001", "amount_minor": 48_000, "currency": "USD", "rail": "ach",
            "method": "bank_1", "account": account, "reference": "inv_0001",
            "idempotency_key": f"k{n}",
        })  # fmt: skip
    return Session(w.export())


def test_each_mistake_on_one_bill_has_its_own_step() -> None:
    bad, good = "US1553024983", "US9433821731"
    s = paid(bad, good, good, good)
    about = info(s, "a")
    assert [m["kind"] for m in about.mistakes] == ["wrong_account", "paid_twice", "paid_twice"]
    for n, m in enumerate(about.mistakes):
        assert why(s, n).settled_at == m["step"]


def test_the_call_that_got_no_answer_is_named() -> None:
    s = played("timeout_after_payment")
    lost = next(x for x in steps(s) if x.status >= 500)
    assert f"Step {lost.n} got no clear answer: Tried to pay" in why(s, 0).text


def test_a_run_too_long_to_explain_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "MOST_WORK", 3)
    with pytest.raises(DebugError) as e:
        why(paid("US1553024983", "US1553024983"), 0)
    assert e.value.code == "too_long"
