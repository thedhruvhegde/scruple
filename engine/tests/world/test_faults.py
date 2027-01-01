from __future__ import annotations

from typing import Any

import pytest

from scruple.world import NoAnswerError, WorldError
from scruple.world import faults as f
from scruple.world.kernel import World
from scruple.world.types import EVENT_FAULTS, HOUR, OP_FAULTS, RAIL_FAULTS, SECOND, START, Row


def world(**more: Any) -> World:
    return World(scenario={"task": "Pay.", **more})


def outcomes(w: World, n: int, tool: str = "get_task") -> str:
    """One letter for each call: answered, refused or nothing heard."""
    out = ""
    for _ in range(n):
        try:
            w.agent.call(tool)
            out += "."
        except NoAnswerError:
            out += "?"
        except WorldError:
            out += "x"
    return out


@pytest.mark.parametrize(
    ("rule", "seen"),
    [
        ({}, "xxxxxx"),
        ({"nth": 3}, "..x..."),
        ({"nth": 2, "times": 2}, ".xx..."),
        ({"times": 2}, "xx...."),
        ({"from": START + 2_000, "until": START + 4_000}, "..xx.."),
        ({"rail": "card"}, "......"),
        ({"on": "task.*"}, "xxxxxx"),
        ({"on": "events.list"}, "......"),
    ],
)
def test_when_a_rule_strikes(rule: Row, seen: str) -> None:
    w = world(faults=[{"on": "task.get", "do": "rate_limit", **rule}])
    assert outcomes(w, 6) == seen


def test_chance_follows_the_seed() -> None:
    def run(seed: int) -> str:
        rule = {"on": "task.get", "do": "error_before", "chance_bp": 3_000}
        return outcomes(World(seed, {"task": "", "faults": [rule]}), 200)

    assert run(1) == run(1) != run(2)
    assert 30 < run(1).count("?") < 90


def test_two_rules_on_one_call_strike_one_after_the_other() -> None:
    w = world()
    w.control.fault({"on": "task.get", "do": "rate_limit", "nth": 1})
    second = w.control.fault({"on": "task.get", "do": "error_after", "nth": 1})
    assert outcomes(w, 3) == "x?."
    w.control.fault({"on": "task.get", "do": "rate_limit"})
    assert [r["struck"] for r in w.control.faults()] == [1, 1, 0]
    w.control.clear_fault(second)
    assert len(w.control.faults()) == 2


def test_before_and_after_differ_only_in_what_happened() -> None:
    replies = []
    for do in ("timeout_before", "timeout_after"):
        w = world(faults=[{"on": "task.finish", "do": do}])
        with pytest.raises(NoAnswerError) as e:
            w.agent.call("finish")
        replies.append((e.value.body(), e.value.status, w.now))
        assert (w.finished is not None) == (do == "timeout_after")
    assert replies[0] == replies[1]
    assert isinstance(e.value, ConnectionError)


def test_a_refusal_is_lost_too_when_no_answer_comes() -> None:
    w = world(faults=[{"on": "clock.wait", "do": "error_after"}])
    with pytest.raises(NoAnswerError) as e:
        w.agent.call("wait", {"minutes": 0})
    assert e.value.status == 500


def test_slow_answers_take_time() -> None:
    w = world(faults=[{"on": "task.get", "do": "slow", "ms": 9_000}])
    assert w.agent.call("get_task")["now"] == START
    assert w.now == START + 9_000


def test_stale_repeats_the_last_reply_to_the_same_question() -> None:
    w = world()
    first = w.agent.call("get_task")
    w.control.fault({"on": "task.get", "do": "stale", "times": 2})
    w.control.advance(hours=1)
    assert w.agent.call("get_task") == first == w.agent.call("get_task")
    assert w.agent.call("get_task")["now"] > START + HOUR


def test_a_rail_that_is_down_also_loses_questions_about_its_payments() -> None:
    w = world(
        records={
            "payees": [{"id": "payee_1", "name": "Fen", "kind": "supplier", "accounts": []}],
            "methods": [
                {"id": "bank_1", "kind": "bank", "name": "Bank", "currency": "USD",
                 "rails": ["wire", "ach"], "balance_minor": 9_000},
            ],
        }
    )  # fmt: skip
    for rail in ("wire", "ach"):
        w.agent.call("pay", {"payee": "payee_1", "amount_minor": 100, "currency": "USD",
                             "rail": rail, "method": "bank_1", "account": "acct_1",
                             "idempotency_key": f"key_{rail}"})  # fmt: skip
    w.control.fault({"on": "payments.*", "do": "error_before", "rail": "wire"})
    assert w.agent.call("get_payment", {"id": "pay_0002"})["rail"] == "ach"
    assert w.agent.call("find_payment", {"id": "key_ach"})["rail"] == "ach"
    for tool, id in (("get_payment", "pay_0001"), ("find_payment", "key_wire")):
        with pytest.raises(NoAnswerError):
            w.agent.call(tool, {"id": id})


@pytest.mark.parametrize(
    ("rule", "code"),
    [
        ({"on": "nowhere", "do": "slow"}, "unknown_point"),
        ({"on": "task.finish", "do": "stale"}, "impossible_fault"),
        ({"on": "rail.capture", "do": "slow"}, "impossible_fault"),
        ({"on": "rail.capture", "do": "charge_twice", "rail": "wire"}, "impossible_fault"),
        ({"on": "rail.settle", "do": "not_posted", "rail": "ach"}, "impossible_fault"),
        ({"on": "rail.settle", "do": "return", "rail": "pigeon"}, "unknown_rail"),
        ({"on": "task.get", "do": "explode"}, "impossible_fault"),
        ({"on": "task.get", "do": "slow", "chance_bp": 10_001}, "wrong_fault"),
        ({"on": "task.get", "do": "slow", "from": 5, "until": 5}, "wrong_fault"),
        ({"on": "task.get", "do": "slow", "ms": 0}, "wrong_fault"),
        ({"on": "task.get", "do": "slow", "colour": 1}, "unknown_field"),
        ({"on": "task.get"}, "missing_field"),
    ],
)
def test_a_wrong_rule_is_refused(rule: Row, code: str) -> None:
    w = world()
    with pytest.raises(WorldError) as e:
        w.control.fault(rule)
    assert (e.value.code, w.log, w.rules) == (code, [], [])


def test_every_fault_has_a_place() -> None:
    assert {d for p in f.POINTS.values() for d in p} == {*RAIL_FAULTS, *EVENT_FAULTS}
    w = world()
    for do in OP_FAULTS:
        w.control.fault({"on": "task.get", "do": do})


# The event feed


def feed(w: World) -> str:
    return "".join(e["type"] for e in w.agent.call("list_events")["events"])


@pytest.mark.parametrize(
    ("do", "seconds", "late"),
    [
        (None, {0: "", 5: "ab"}, "abc"),
        ("early", {0: "a", 5: "ab"}, "abc"),
        ("late", {0: "", 5: "b"}, "bac"),
        ("missing", {0: "", 5: "b"}, "bc"),
        ("duplicate", {0: "", 5: "ab", 10: "aba"}, "abac"),
        ("out_of_order", {0: "", 5: "b", 6: "ba"}, "bac"),
    ],
)
def test_how_events_reach_the_agent(do: str | None, seconds: dict[int, str], late: str) -> None:
    w = world(faults=[{"on": "event.send", "do": do, "nth": 1}] if do else [])
    w.emit("a", {"x": 1, "_hidden": 2})
    w.emit("b", {})
    for s, want in seconds.items():
        b = w.control.branch()
        b.control.advance(ms=s * SECOND)
        assert feed(b) == want
    w.control.advance(hours=1)
    w.emit("c", {})
    w.control.advance(hours=1)
    assert feed(w) == late
    assert "hidden" not in str(w.agent.call("list_events")) and "_" not in str(
        [k for e in w.agent.call("list_events")["events"] for k in e]
    )


def test_a_cursor_never_misses_a_late_event() -> None:
    w = world(faults=[{"on": "event.send", "do": "late", "nth": 1, "ms": HOUR}])
    w.emit("a", {})
    w.emit("b", {})
    w.control.advance(minutes=1)
    (b,) = w.agent.call("list_events")["events"]
    w.control.advance(hours=2)
    assert [e["type"] for e in w.agent.call("list_events", {"after": b["n"]})["events"]] == ["a"]
