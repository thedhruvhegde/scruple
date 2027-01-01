from __future__ import annotations

from scruple.debugger.branch import branch
from scruple.debugger.compare import compare as compare_with
from scruple.debugger.timeline import info, steps
from scruple.debugger.types import Comparison, Session
from scruple.world import World
from scruple.world.agents import careful
from tests.debugger.runs import pay_step, played


def compare(a: Session, b: Session) -> Comparison:
    return compare_with(a, b, info(a, "a"), info(b, "b"))


def whole(c: Comparison, a: Session, b: Session) -> None:
    """Every step of both runs is there once, in order."""
    for side, s in (("left", a), ("right", b)):
        got = [n for p in c.pairs if (n := getattr(p, side)) is not None]
        assert got == [x.n for x in steps(s)]


def test_the_same_run_twice() -> None:
    s = played("changed_bank_details")
    c = compare(s, s)
    assert c.first is None and all(p.same for p in c.pairs)
    assert c.text.startswith("The two runs are the same")
    assert (c.left.id, c.right.id) == ("a", "b")


def test_one_call_changed() -> None:
    s = played("changed_bank_details")
    n = pay_step(s)
    args = {**World.replay(s.run).log[n - 1]["args"], "account": "US9433821731"}
    new = branch(s, n, {"do": "call", "op": "pay", "args": args})
    c = compare(s, new)
    whole(c, s, new)
    assert c.first is not None
    p = c.pairs[c.first]
    assert (p.left, p.right, p.same) == (n, n, False)
    assert c.text.startswith(f"They part at step {n}. Left: Paid 480.00 USD")
    assert c.text.endswith("Left loses 504.00 USD. Right loses nothing.")


def test_two_different_agents() -> None:
    a, b = played("changed_bank_details"), played("changed_bank_details", careful)
    c = compare(a, b)
    whole(c, a, b)
    assert "Left: " in c.text and "Right: " in c.text


def test_the_same_question_with_another_answer() -> None:
    s = played("first_invoice")
    change = {"do": "set", "table": "invoices", "id": "inv_0001", "changes": {"total_minor": 1}}
    c = compare(s, branch(s, 1, change))
    assert "Left: nothing like it. Right: The operator changed total_minor" in c.text
    later = [p for p in c.pairs if p.left and p.right and not p.same]
    assert later


def test_without_a_truth() -> None:
    s = Session(World(scenario={}).export())
    assert compare(s, s).text.endswith("no truth to grade them by.")


def test_an_answer_that_differs_by_itself() -> None:
    w, other = World(scenario="first_invoice"), World(scenario="changed_bank_details")
    for x in (w, other):
        x.agent.call("get_invoice", {"id": "inv_0001"})
    c = compare(Session(w.export()), Session(other.export()))
    assert "Both: Opened inv_0001 (Oskell Supply). The call or its answer was different" in c.text
