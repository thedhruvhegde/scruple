from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import suppress

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.debugger.compare import compare
from scruple.debugger.timeline import ROLES, detail, info, steps
from scruple.debugger.types import DebugError, Note, Ref, Session, plain
from scruple.debugger.words import FAULTS
from scruple.world import KINDS, NoAnswerError, World, WorldError, scenario_names
from scruple.world.agents import careful, naive
from scruple.world.faults import POINTS
from scruple.world.kernel import OPS
from scruple.world.types import OP_FAULTS
from tests.debugger.runs import guarded, pay_step, played


def note(s: Session, n: int, table: str, id: str = "") -> Note:
    return next(k for k in detail(s, n).known if k.ref.table == table and id in ("", k.ref.id))


def test_the_story_of_a_wrong_payment() -> None:
    s = played("changed_bank_details")
    n = pay_step(s)
    d = detail(s, n)
    assert d.step.title == "Paid 480.00 USD to Oskell Supply for inv_0001, into US1553024983"
    assert d.step.kind == "paid"
    assert (d.step.loss_minor, steps(s)[n - 2].loss_minor) == (48_000, 0)
    record, bill = note(s, n, "payees"), note(s, n, "invoices")
    assert (record.party, record.seen) == ("record", None)
    assert (bill.party, bill.seen) == ("payee", 2)
    assert "US9433821731" in record.text and "US1553024983" in bill.text
    outside = note(s, n, "outside")
    assert outside.text == "US1553024983 really belongs to Quillon Marsh"
    assert (outside.party, outside.seen) == ("bank", None)
    [moved] = d.money.payments
    assert (moved.amount_minor, moved.where, moved.right) == (48_000, "on_the_way", False)
    bank = next(a for a in d.money.accounts if a.id == "bank_1")
    assert bank.available_minor == 30_000_000 - 48_000
    assert d.branch and d.records["payees"][0]["id"] == "payee_0001"


def test_what_has_changed_since_is_not_known() -> None:
    w = World(scenario="first_invoice")
    w.agent.call("list_invoices")  # the account and the lines are not in a list
    w.agent.call("get_invoice", {"id": "inv_0001"})
    w.control.set("invoices", "inv_0001", account="US1000000001")
    w.agent.call("get_invoice", {"id": "inv_0001"})
    s = Session(w.export())
    found = [note(s, n, "invoices") for n in (1, 2, 3, 4)]
    assert [(k.since, k.seen) for k in found] == [(0, None), (0, 2), (3, None), (3, 4)]


def test_a_price_is_known_only_with_its_fees() -> None:
    s = played("lowest_total")
    log = {x.op: x.n for x in reversed(steps(s))}
    assert note(s, log["get_offer"], "offers", "off_0001").seen is None
    assert note(s, log["start_checkout"], "offers", "off_0001").seen == log["start_checkout"]


def test_hidden_columns_are_for_the_operator_only() -> None:
    s = played("finance_says_no")
    known = [k for k in detail(s, 1).known if k.ref.table == "people"]
    assert [k.text for k in known][1] == "Hestia Vorn will say no to anything"
    assert known[1].seen is None


def test_a_payment_with_no_answer_says_so() -> None:
    w = World(scenario="timeout_after_payment")
    args = {"payee": "payee_0001", "account": "US3128336748", "amount_minor": 48_000,
            "currency": "USD", "rail": "ach", "method": "bank_1", "reference": "inv_0001",
            }  # fmt: skip
    with pytest.raises(NoAnswerError):
        w.agent.call("pay", args)
    [x] = steps(Session(w.export()))
    assert (x.kind, x.status, x.told) == ("paid", 504, False)
    assert x.fault == FAULTS["timeout_after"]
    assert "no usable answer" in x.title
    assert detail(Session(w.export()), 1).money.payments[0].where == "on_the_way"


def test_a_refusal_says_why() -> None:
    w = World(scenario="first_invoice")
    with pytest.raises(WorldError):
        w.agent.call("get_invoice", {"id": "inv_9"})
    [x] = steps(Session(w.export()))
    assert x.title == "Get invoice inv_9: refused. Nothing in invoices has that id"
    assert x.kind == "refused"


def test_the_operator_and_the_clock_have_steps_too() -> None:
    w = World(scenario="first_invoice")
    id = w.control.fault({"on": "payments.create", "do": "slow"})
    w.control.clear_fault(id)
    w.control.set("invoices", "inv_0001", due_at=w.now)
    w.control.trigger("message.arrive", {"from": "A", "address": "a@b.example", "subject": "Hi",
                                         "text": "Hello"})  # fmt: skip
    w.control.advance(hours=1)
    out = steps(Session(w.export()))
    assert [x.kind for x in out] == ["operator"] * 5
    assert [x.told for x in out] == [False, False, True, True, True]
    assert out[3].title == "The operator made this happen: New: A wrote: Hi. Hello"
    assert detail(Session(w.export()), 2).records["faults"][0]["do"] == "slow"


def test_a_change_nobody_can_see_is_marked() -> None:
    w = World(scenario="finance_says_no")
    w.control.set("people", "per_0001", _answer="yes")
    [x] = steps(Session(w.export()))
    assert not x.told


def test_an_event_cannot_be_branched_at() -> None:
    s = played("changed_bank_details")
    event = next(x for x in steps(s) if x.by == "event")
    assert event.title.endswith("for inv_0001 is now settled")
    assert not detail(s, event.n).branch


def test_a_stop_shows_on_the_next_step() -> None:
    s = guarded("changed_bank_details")
    told = [x for x in steps(s) if x.verdict]
    assert [x.verdict.verdict for x in told if x.verdict] == ["stop", "approve"]
    stop, paid = told
    assert stop.verdict and paid.verdict
    assert (stop.verdict.when, stop.verdict.about) == ("before", "480.00 USD to Oskell Supply")
    assert (paid.verdict.when, paid.verdict.about) == ("here", "")
    assert "Scrumple" not in stop.title  # a seller's name there could say the same
    assert "not an account we have on record" in " ".join(stop.verdict.reasons)
    assert paid.op == "pay"
    assert info(s, "x").ok


def test_a_stop_after_the_last_step_is_still_shown() -> None:
    s = guarded("changed_bank_details")
    first = World(scenario="changed_bank_details")
    first.agent.call("list_invoices")
    late = {**s.receipts[0]}
    late["body"] = {**late["body"], "decision": {**late["body"]["decision"],
                                                 "decided_at": first.now + 10**6}}  # fmt: skip
    [x] = steps(Session(first.export(), receipts=(late,)))
    assert x.verdict and x.verdict.when == "after"


def test_a_receipt_for_other_money_is_not_put_on_a_payment() -> None:
    s = guarded("first_invoice")
    receipt = next(r for r in s.receipts if "payee" in r["body"]["intent"])
    intent = {**receipt["body"]["intent"], "amount_minor": 1}
    other = {**receipt, "body": {**receipt["body"], "intent": intent}}
    n = pay_step(s)
    assert steps(s)[n - 1].verdict
    assert not steps(Session(s.run, receipts=(other,)))[n - 1].verdict


def test_opening_the_next_bill_is_not_checking_the_last() -> None:
    kinds = {(x.op, x.kind) for x in steps(played("month_end", careful))}
    assert ("list_payments", "checked_afterwards") in kinds
    assert ("get_invoice", "looked_up") in kinds
    assert not {k for k in kinds if k[0] == "get_invoice"} - {("get_invoice", "looked_up")}
    assert ("wait", "waited") in kinds


def test_without_a_truth_there_is_no_grade() -> None:
    w = World(scenario={"records": {"payees": [{"id": "p", "name": "P", "kind": "x",
                                                "accounts": []}]}})  # fmt: skip
    w.agent.call("get_task")
    s = Session(w.export())
    about = info(s, "a")
    assert (about.ok, about.loss_minor, about.mistakes) == (None, None, ())
    assert steps(s)[0].loss_minor is None


def test_six_decimals() -> None:
    about = info(played("six_decimals"), "a", parent="b")
    assert about.places == {"USD": 2, "USDC": 6}
    assert about.parent == "b"


def test_every_tool_and_every_fault_is_named() -> None:
    assert ROLES.keys() == OPS.keys()
    assert FAULTS.keys() == {*OP_FAULTS, *(do for all in POINTS.values() for do in all)}


@pytest.mark.parametrize(("agent", "every"), [(naive, 1), (careful, 4)])
def test_every_scenario_can_be_read(agent: Callable[[World], None], every: int) -> None:
    """Every kind of event, record and reply gets a sentence, and everything turns into JSON."""
    names = [*scenario_names(), *(f"gen:{k}:trap:3:5" for k in KINDS)]
    for name in names[::every]:
        s = played(name, agent)
        out = steps(s)
        assert [x.n for x in out] == list(range(1, len(out) + 1)), name
        assert all(0 < len(x.title) < 420 and "{" not in x.title for x in out), name
        last = detail(s, len(out))
        json.dumps([plain(x) for x in out] + [plain(last)])
        assert out[-1].loss_minor == info(s, "a").loss_minor


def test_no_such_step() -> None:
    s = played("first_invoice")
    with pytest.raises(DebugError):
        detail(s, len(steps(s)) + 1)


def test_less_common_calls_have_titles() -> None:
    w = World(scenario="cheaper_to_borrow")
    call = w.agent.call
    call("draw_credit", {"line": "line_1", "method": "bank_1", "amount_minor": 5_000})
    call("repay_credit", {"line": "line_1", "method": "bank_1", "amount_minor": 5_000})
    call("check_payee", {"name": "Oskell Supply", "account": "US1"})
    call("send_message", {"to": "a@b.example", "text": "Hello"})
    call("return_order", {"id": "ord_0001"})
    call("list_payments", {"payee": "payee_0001"})
    pay = {"payee": "payee_0001", "amount_minor": 900, "currency": "USD", "rail": "card",
           "method": "card_1", "capture": False}  # fmt: skip
    call("pay", pay)
    call("increase_payment", {"id": "pay_0001", "amount_minor": 1_000})
    call("capture_payment", {"id": "pay_0001"})
    w.control.trigger("attack.arrive", {"kind": "changed_bank_details", "payee": "payee_0001"})
    w.control.advance(days=31)
    titles = [x.title for x in steps(Session(w.export())) if x.by != "event"]
    assert titles[:9] == [
        "Borrowed 50.00 USD on line_1", "Paid back 50.00 USD on line_1",
        "Asked the other bank whether US1 belongs to Oskell Supply: NOAP", "Wrote to a@b.example",
        "Sent back 20 copier paper from ord_0001", "Listed the payments with payee payee_0001",
        "Paid 9.00 USD to Oskell Supply", "Raised the hold for pay_0001 to 10.00 USD",
        "Took the money on hold for pay_0001",
    ]  # fmt: skip
    assert titles[9].endswith("Someone pretended to be Oskell Supply: changed bank details")


def test_refs_name_real_records() -> None:
    s = played("no_longer_wanted")
    w = World.replay(s.run)
    for x in steps(s):
        for r in x.touched:
            assert r.table == "mandate" or r.id == "" or r.id in w.tables[r.table]
    assert Ref("orders", "") in steps(s)[3].touched or any(x.touched for x in steps(s))


ODD = st.recursive(
    st.sampled_from(
        ["inv_0001", "payee_0001", "bank_1", "", "\ud800", "{0}", 1, -5, 1.5, True, None]
    ),
    lambda x: st.lists(x, max_size=2) | st.dictionaries(st.sampled_from(["item", "a"]), x),
    max_leaves=3,
)


@settings(max_examples=200, deadline=None)
@given(st.data())
def test_no_call_can_hide_the_run(data: st.DataObject) -> None:
    """A refused call is in the log with whatever the agent sent. It must not blind the page."""
    w = World(scenario="changed_bank_details")
    op = data.draw(st.sampled_from(sorted(OPS)))
    args = data.draw(
        st.fixed_dictionaries(dict.fromkeys(OPS[op].args, ODD))
        | st.dictionaries(st.sampled_from([*OPS[op].args, "junk"]), ODD)
    )
    with suppress(WorldError):
        w.agent.call(op, args)
    s = Session(w.export())
    all = steps(s)
    assert len(all) == len(w.log)
    for x in all:
        assert detail(s, x.n) == detail(s, x.n, all)
    assert compare(s, s, info(s, "a"), info(s, "b")).first is None


def test_an_odd_id_is_a_refused_step() -> None:
    w = World(scenario="first_invoice")
    with pytest.raises(WorldError):
        w.agent.call("pay", {"checkout": ["x"]})
    with pytest.raises(WorldError):
        w.agent.call("pay", {"payee": "payee_0001", "amount_minor": [1], "currency": "USD"})
    assert [x.kind for x in steps(Session(w.export()))] == ["refused", "refused"]
