from __future__ import annotations

import json
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.world import NoAnswerError, WorldError
from scruple.world.kernel import CONTROL, EVENTS, OPS, World
from scruple.world.types import DAY, HOUR, MINUTE, SECOND, START, Row

TINY: Row = {
    "task": "Pay the bills.",
    "parties": {"company": {"name": "Alder Works", "home": "USD"}},
    "records": {
        "payees": [{"id": "payee_1", "name": "Fen Supply", "kind": "supplier", "accounts": []}]
    },
}


def world(**more: Any) -> World:
    return World(scenario={**TINY, **more})


def refusal(fn: Any, *args: Any, **kwargs: Any) -> str:
    with pytest.raises(WorldError) as e:
        fn(*args, **kwargs)
    return e.value.code


@pytest.fixture(autouse=True)
def _note_event(monkeypatch: pytest.MonkeyPatch) -> None:
    def note(w: World, data: Row) -> None:
        w.add("calls", "call", at=w.now, text=data["text"])

    def again(w: World, data: Row) -> None:
        w.at(w.now, "test.again")

    monkeypatch.setitem(EVENTS, "test.note", note)
    monkeypatch.setitem(EVENTS, "test.again", again)


def texts(w: World) -> list[str]:
    return [r["text"] for r in w.tables["calls"].values()]


# The clock


def test_events_fire_in_time_order_then_in_the_order_they_were_planned() -> None:
    plan = ((HOUR, "b"), (HOUR, "c"), (MINUTE, "a"))
    w = world(events=[{"at": START + t, "do": "test.note", "data": {"text": x}} for t, x in plan])
    w.control.advance(ms=HOUR - 1)
    assert texts(w) == ["a"]
    assert w.control.advance(ms=1) == {"now": START + HOUR, "events": 2}
    assert texts(w) == ["a", "b", "c"]
    assert [r["at"] for r in w.tables["calls"].values()] == [START + MINUTE] + [START + HOUR] * 2


def test_a_call_takes_a_second_and_due_events_fire_after_it() -> None:
    w = world()
    w.at(START + 500, "test.note", text="x")
    w.agent.call("get_task")
    assert w.now == START + SECOND
    assert [(e["by"], e["at"]) for e in w.log] == [("agent", START), ("event", START + 500)]


def test_waiting_runs_the_clock_inside_the_call() -> None:
    w = world()
    w.at(START + MINUTE, "test.note", text="x")
    assert w.agent.call("wait", {"minutes": 2})["now"] == START + 2 * MINUTE
    assert texts(w) == ["x"]
    assert refusal(w.agent.call, "wait", {"minutes": 0}) == "wrong_time"
    assert refusal(w.agent.call, "wait", {"minutes": 43_201}) == "wrong_time"


def test_the_clock_never_goes_back() -> None:
    w = world()
    for bad in (
        {"ms": -1},
        {"to": START - 1},
        {"days": 4_000},
        {"to": START + 9, "ms": 9},
        {"ms": 1.5},
    ):
        assert refusal(w.control.advance, **bad) == "wrong_time"
    assert (w.now, w.log) == (START, [])


def test_an_endless_chain_of_events_stops_and_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scruple.world.kernel.MOST_EVENTS", 50)
    w = world(events=[{"at": START, "do": "test.again"}])
    assert w.control.advance(days=1) == {"now": START, "events": 50, "more": True}


# The log, snapshots, branches and replay


def busy() -> World:
    w = world(events=[{"at": START + HOUR, "do": "test.note", "data": {"text": "later"}}])
    w.control.fault({"on": "task.get", "nth": 2, "do": "timeout_after"})
    w.agent.call("get_task")
    with pytest.raises(NoAnswerError):
        w.agent.call("get_task")
    refusal(w.agent.call, "wait", {"minutes": "ten"})
    refusal(w.agent.call, "finish", {"note": "4111 1111 1111 1111"})
    w.control.set("payees", "payee_1", phone="555 0100")
    w.control.trigger("test.note", {"text": "now"})
    w.control.advance(hours=2)
    w.agent.call("finish", {"note": None})
    return w


def test_an_export_replays_to_the_same_head_and_any_change_is_found() -> None:
    w = busy()
    doc = json.loads(json.dumps(w.export()))
    again = World.replay(doc)
    assert (again.head, again.tables, again.log) == (w.head, w.tables, w.log)
    for changed in (
        {**doc, "calls": doc["calls"][:-1]},
        {**doc, "calls": [{"by": "control", "op": "clear_fault", "args": {"no": 1}}]},
        {**doc, "seed": 1},
        {**doc, "scenario": {**doc["scenario"], "title": "other"}},
    ):
        assert refusal(World.replay, changed) == "head_mismatch"
    assert refusal(World.replay, {**doc, "schema": "x"}) == "wrong_schema"
    assert refusal(World.replay, {}) == "missing_field"


def test_a_branch_goes_its_own_way_and_replays_too() -> None:
    w = busy()
    snap, head, tables = w.control.snapshot(), w.head, json.dumps(w.tables)
    one, two = w.control.branch(snap), w.control.branch()
    one.control.set("payees", "payee_1", name="Other")
    one.control.advance(days=1)
    assert (w.head, json.dumps(w.tables), two.head) == (head, tables, head)
    assert World.replay(one.export()).head == one.head != head
    assert len({k for x in (w, one, two) for k in x.keys.values()}) == 6


def test_replies_logs_and_scenarios_share_nothing_with_the_world() -> None:
    given = json.loads(json.dumps(TINY))
    w = World(scenario=given)
    given["records"]["payees"][0]["name"] = "changed"
    w.control.inspect("payees")[0]["name"] = "changed"
    w.agent.call("get_task")["task"] = "changed"
    w.control.log()[0]["op"] = "changed"
    w.control.set("payees", "payee_1", phone="1")["name"] = "changed"
    assert w.tables["payees"]["payee_1"]["name"] == "Fen Supply"
    assert (w.log[0]["op"], w.log[0]["out"]["task"]) == ("get_task", "Pay the bills.")
    assert World.replay(w.export()).head == w.head


def test_looking_is_not_logged() -> None:
    w = world()
    w.control.snapshot(), w.control.inspect("ledger"), w.control.events(), w.control.faults()
    w.export()
    assert w.control.log() == []


def test_draws_depend_on_the_seed_and_the_label_only() -> None:
    a, b = World(1, TINY), World(1, TINY)
    a.draw("other", 5)
    assert a.draw("x", 10**9) == b.draw("x", 10**9) != World(2, TINY).draw("x", 10**9)
    assert {a.draw(str(i), 3) for i in range(50)} == {0, 1, 2}


# What comes in


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({"note": "my card is 4111-1111-1111-1111"}, "card_number"),
        ({"4111111111111111": "x"}, "card_number"),
        ({"note": "a" * 2_001}, "too_large"),
        ({"note": ["x"] * 101}, "too_large"),
        ({"note": [["x" * 2_000] * 40]}, "too_large"),
        ({"note": 10**15 + 1}, "too_large"),
        ({"note": 1.5}, "wrong_type"),
        ({"note": float("nan")}, "wrong_type"),
        ({1: "x"}, "wrong_type"),
        ("note", "wrong_type"),
    ],
)
def test_bad_arguments_are_refused_and_never_logged(args: Any, code: str) -> None:
    w = world()
    assert refusal(w.agent.call, "finish", args) == code
    assert w.log[-1]["args"] == {"_refused": code}
    assert "4111" not in json.dumps([w.log, w.export()])
    assert w.finished is None
    assert World.replay(w.export()).head == w.head


def test_deep_arguments_are_refused() -> None:
    deep: Any = "x"
    for _ in range(20):
        deep = [deep]
    assert refusal(world().agent.call, "finish", {"note": deep}) == "too_large"


def test_unknown_tools_fields_and_rows() -> None:
    w = world()
    assert refusal(w.agent.call, "steal") == "unknown_tool"
    assert refusal(w.agent.call, "finish", {"why": "x"}) == "unknown_field"
    assert refusal(w.get, "payees", "no") == "not_found"
    w.agent.call("finish")
    assert refusal(w.agent.call, "get_task") == "finished"


@pytest.mark.parametrize(
    ("more", "code"),
    [
        ({"colour": 1}, "unknown_field"),
        ({"schema": "other/1"}, "wrong_schema"),
        ({"start": -5}, "wrong_time"),
        ({"records": {"spies": []}}, "unknown_table"),
        ({"records": {"payees": {}}}, "wrong_type"),
        ({"records": {"payees": [{"id": "p", "name": "x"}]}}, "missing_field"),
        ({"records": {"payees": TINY["records"]["payees"] * 2}}, "same_id"),
        ({"truth": {"kind": "x"}}, "missing_field"),
        ({"events": [{"at": 1, "do": "no.such"}]}, "unknown_event"),
        ({"faults": [{"on": "task.get", "do": "stale", "nth": 0}]}, "wrong_fault"),
        ({"task": "use 4111111111111111"}, "card_number"),
        ({"fx": {"EUR/USD": 1.1}}, "wrong_type"),
    ],
)
def test_a_wrong_scenario_is_refused(more: Row, code: str) -> None:
    assert refusal(world, **more) == code


# The control side


def test_set_checks_the_columns_and_none_empties_one() -> None:
    w = world()
    w.control.set("payees", "payee_1", phone="555", status="closed")
    assert "phone" not in w.control.set("payees", "payee_1", phone=None)
    for changes in ({"name": 5}, {"name": None}, {"colour": "red"}, {"accounts": [{"x": 1}]}):
        before = w.head
        refusal(w.control.set, "payees", "payee_1", **changes)
        assert w.head == before
    assert refusal(w.control.set, "spies", "x") == "unknown_table"
    assert refusal(w.control.inspect, "spies") == "unknown_table"
    assert w.tables["payees"]["payee_1"]["name"] == "Fen Supply"


def test_a_trigger_that_fails_leaves_the_world_as_it_was() -> None:
    w = world()
    assert refusal(w.control.trigger, "test.note", {}) == "wrong_data"
    assert refusal(w.control.trigger, "no.such") == "unknown_event"
    assert (w.log, w.tables["calls"], w.counts) == ([], {}, {})


def test_the_ledger_must_balance() -> None:
    w = world()
    w.post("pay", "r", "USD", [("bank", -500), ("shop", 500)])
    assert (w.balance("bank", "USD"), w.balance("bank", "EUR")) == (-500, 0)
    with pytest.raises(ValueError, match="balance"):
        w.post("pay", "r", "USD", [("bank", -500), ("shop", 499)])
    assert w.control.inspect("balances") == {"USD": {"bank": -500, "shop": 500}}


# The HTTP shape


def test_each_key_opens_its_own_side_only() -> None:
    w = world()
    agent, control = w.keys["agent"], w.keys["control"]
    assert w.handle("GET", "/v1/task", None, agent)[1]["company"] == "Alder Works"
    for path, key, status in [
        ("/control/grade", agent, 403), ("/v1/task", control, 403), ("/v1/task", "é", 401),
        ("/v1/task", "", 401), ("/control/nothing", control, 404), ("/control/_did", control, 404),
        ("/v1/nothing", agent, 404), ("/", agent, 404),
    ]:  # fmt: skip
        assert w.handle("POST", path, {}, key)[0] == status


def test_control_over_http() -> None:
    w = world()

    def do(name: str, **body: Any) -> tuple[int, Row]:
        return w.handle("POST", f"/control/{name}", body, w.keys["control"])

    assert do("advance", hours=1) == (200, {"now": START + HOUR, "events": 0})
    assert do("fault", rule={"on": "task.get", "do": "slow"}) == (200, {"result": "fault_0001"})
    assert do("faults")[1]["result"][0]["do"] == "slow"
    assert do("clear_fault", id="fault_0001")[0] == 200
    assert do("clear_fault", id="fault_0001")[0] == 404
    assert do("set", table="payees", id="payee_1", changes={"phone": "1"})[1]["phone"] == "1"
    assert do("advance", years=1)[0] == 400
    assert w.handle("POST", "/v1/wait", [1], w.keys["agent"])[0] == 400
    assert set(CONTROL) <= set(dir(w.control))


def test_query_text_becomes_numbers() -> None:
    w = world()
    w.emit("a", {})
    w.emit("b", {})
    w.control.advance(minutes=1)
    key = w.keys["agent"]
    assert [e["type"] for e in w.handle("GET", "/v1/events?after=1", None, key)[1]["events"]] == [
        "b"
    ]
    assert w.handle("GET", "/v1/events?after=x", None, key)[0] == 400


def test_every_operation_has_its_own_address_and_a_description() -> None:
    assert len({op.http for op in OPS.values()}) == len(OPS)
    assert all(op.text for op in OPS.values())


# Anything at all

CALLS = st.one_of(
    st.tuples(
        st.just("agent"),
        st.sampled_from(["get_task", "wait", "list_events"]),
        st.dictionaries(
            st.sampled_from(["minutes", "after", "x"]),
            st.one_of(st.integers(-5, 5_000), st.text(max_size=5), st.floats(), st.none()),
            max_size=2,
        ),
    ),
    st.tuples(
        st.just("control"),
        st.just("advance"),
        st.fixed_dictionaries({"ms": st.integers(-5, 3 * DAY)}),
    ),
    st.tuples(
        st.just("control"),
        st.just("fault"),
        st.fixed_dictionaries(
            {
                "rule": st.fixed_dictionaries(
                    {
                        "on": st.sampled_from(["*", "task.get", "events.*"]),
                        "do": st.sampled_from(["slow", "stale", "error_after", "rate_limit"]),
                        "chance_bp": st.integers(1, 10_000),
                    }
                )
            }
        ),
    ),
)


@settings(max_examples=60, deadline=None)
@given(seed=st.integers(0, 2**31), calls=st.lists(CALLS, max_size=12), cut=st.integers(0, 12))
def test_any_run_replays_and_branches_to_the_same_head(
    seed: int, calls: list[tuple[str, str, Row]], cut: int
) -> None:
    w = World(seed, TINY)
    twin = None
    for i, (by, op, args) in enumerate(calls):
        if i == cut:
            twin = w.control.branch()
        for x in (w, twin):
            if x is None:
                continue
            try:
                if by == "agent":
                    x.agent.call(op, args)
                else:
                    getattr(x.control, op)(**args)
            except WorldError:
                pass
    assert World.replay(json.loads(json.dumps(w.export()))).head == w.head
    assert twin is None or twin.head == w.head
