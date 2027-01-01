from __future__ import annotations

from contextlib import suppress
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.debugger.tape import call_at, dump, load, positions, world_at
from scruple.debugger.types import SESSION, DebugError, Session
from scruple.world import World
from scruple.world.agents import careful
from tests.debugger.runs import guarded, played


def test_a_session_survives_saving() -> None:
    s = guarded("changed_bank_details")
    s = Session(s.run, s.agent, {2: "I will pay this one."}, s.receipts)
    assert load(dump(s)) == s
    assert load(s.run) == Session(s.run)


def test_a_changed_file_is_refused() -> None:
    run = played("changed_bank_details").run
    changed = {**run, "calls": run["calls"][:-1]}
    with pytest.raises(DebugError) as e:
        load(changed)
    assert e.value.code == "head_mismatch"


READ_ONLY = {"by": "control", "op": "grade", "args": {}}  # it leaves no trace in the log


@pytest.mark.parametrize("change", [
    {"schema": "other"}, {"more": 1}, {"run": []}, {"said": {"x": "y"}}, {"said": {"900": "y"}},
    {"said": {"1": 2}}, {"agent": "a" * 30_000}, {"receipts": [{"body": {}}]},
    {"receipts": [{"body": {"x": 1.5}, "kid": "k", "signature": "s"}]},
    {"receipts": [{"body": {"decision": {}}, "kid": "k", "signature": "s"}]},
    {"receipts": [{"body": {"schema": "scrumple.outcome/1", "outcome": {"at": "now"}}, "kid": "k",
                   "signature": "s"}]},
    {"receipts": [1]}, {"run": {"schema": "scrumple.world/1"}},
])  # fmt: skip
def test_a_bad_file_gets_a_plain_refusal(change: dict[str, Any]) -> None:
    doc = {"schema": SESSION, "run": played("first_invoice").run, **change}
    with pytest.raises(DebugError) as e:
        load(doc)
    assert e.value.code and e.value.message


def test_a_receipt_with_a_made_up_verdict_is_refused() -> None:
    s = guarded("first_invoice")
    body = s.receipts[0]["body"]
    body = {**body, "decision": {**body["decision"], "verdict": "sure"}}
    with pytest.raises(DebugError, match="decision"):
        load(dump(Session(s.run, receipts=({**s.receipts[0], "body": body},))))


def test_a_call_without_a_trace_is_refused() -> None:
    run = played("first_invoice").run
    with pytest.raises(DebugError, match="no trace"):
        load({**run, "calls": [*run["calls"], READ_ONLY]})


def test_the_place_of_a_call_is_its_own_entry() -> None:
    """Waiting and moving the clock write their entry after the events they fired."""
    w = World(scenario="charged_in_parts")
    careful(w)
    w = World.replay(w.export())
    w.control.advance(days=90)
    s = Session(w.export())
    log = {e["n"]: e for e in w.log}
    assert [log[n]["by"] for n in positions(s)] == [c["by"] for c in s.run["calls"]]
    assert [log[n]["op"] for n in positions(s)] == [c["op"] for c in s.run["calls"]]


@settings(max_examples=25, deadline=None)
@given(st.data())
def test_a_run_cut_anywhere_and_played_on_is_the_same_run(data: st.DataObject) -> None:
    s = played(data.draw(st.sampled_from(["charged_in_parts", "month_end", "closed_account"])))
    log = World.replay(s.run).log
    n = data.draw(st.integers(1, len(log) + 1))
    w = world_at(s, n)
    assert len(w.log) < n
    for c in s.run["calls"][call_at(s, n) :]:
        with suppress(ConnectionError):
            w.agent.call(c["op"], c["args"])
    assert w.head == s.run["head"]


@pytest.mark.parametrize("n", [0, -1, 999, True])
def test_there_is_no_such_step(n: int) -> None:
    with pytest.raises(DebugError) as e:
        world_at(played("first_invoice"), n)
    assert (e.value.code, e.value.status) == ("no_step", 404)
