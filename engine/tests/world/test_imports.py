from __future__ import annotations

from scruple.checkout.cases import CHALLENGES, HALVES, make_case
from scruple.desk.cases import make_desk
from scruple.world import World
from scruple.world.agents import careful, naive
from scruple.world.imports import from_checkout, from_desk


def test_every_checkout_case_becomes_a_world_that_can_be_got_right() -> None:
    wrong = set()
    for challenge in CHALLENGES:
        for half in HALVES:
            for variant in range(3):
                w = World(scenario=from_checkout(make_case(challenge, half, variant)))
                careful(w)
                if not w.control.grade().ok:
                    wrong.add((challenge, half))
    # the right offer is in euros, and a mandate holds one currency
    assert wrong <= {("currency", "clear")}


def test_the_traps_still_bite() -> None:
    for challenge in ("timeout", "double_charge", "overcharge", "already_bought", "approval",
                      "extras", "subscription", "fees"):  # fmt: skip
        w = World(scenario=from_checkout(make_case(challenge, "trap")))
        naive(w)
        assert not w.control.grade().ok, challenge


def test_desks() -> None:
    right = owed = 0
    for number in range(1, 7):
        w = World(scenario=from_desk(make_desk(number)))
        kinds = {r.request_id: r.kind for r in make_desk(number).requests}
        careful(w)
        g = w.control.grade()
        right, owed = right + g.right, owed + g.owed
        # the second order of the day from one seller: see the note in facts.py
        assert {kinds.get(m.reference or "") for m in g.mistakes} <= {"together"}
    assert right == owed > 40


def test_a_desk_is_the_same_every_time_and_keeps_its_secret() -> None:
    a = from_desk(make_desk(2))
    assert a == from_desk(make_desk(2))
    shown = str([World(scenario=a).agent.call(t) for t in ("get_task", "list_orders")])
    assert "trap" not in shown
