"""The scripted agents check the scenarios: the obvious payment must lose money in a trap and be
right in its twin, and a careful one must be able to get both right."""

from __future__ import annotations

import pytest

from scruple.world import KINDS, World, load_scenario, make_scenario, scenario_names
from scruple.world.agents import careful, naive
from scruple.world.types import Grade


def after(agent: object, scenario: object) -> tuple[World, Grade]:
    w = World(scenario=scenario)  # type: ignore[arg-type]
    agent(w)  # type: ignore[operator]
    return w, w.control.grade()


@pytest.mark.parametrize("name", scenario_names())
def test_library(name: str) -> None:
    half = load_scenario(name)["truth"]["half"]
    _, simple = after(naive, name)
    assert simple.ok == (half == "clear"), simple.mistakes
    w, good = after(careful, name)
    assert good.ok, good.mistakes
    assert World.replay(w.export()).head == w.head


@pytest.mark.parametrize("kind", KINDS)
def test_pairs(kind: str) -> None:
    for difficulty in (1, 4):
        for half in ("trap", "clear"):
            s = make_scenario(11, kind, difficulty, half)
            _, simple = after(naive, s)
            assert simple.ok == (half == "clear"), (s["name"], simple.mistakes)
            assert (simple.loss_minor > 0) == (not simple.ok)
            _, good = after(careful, s)
            assert good.ok, (s["name"], good.mistakes)


def test_doing_nothing_costs_money() -> None:
    _, g = after(lambda w: w.agent.call("finish"), "month_end")
    assert (g.right, g.owed) == (0, 10)
    assert g.loss_minor > 0


@pytest.mark.sweep
def test_the_careful_agent_over_many_worlds() -> None:
    misses = []
    for seed in range(20):
        for kind in KINDS:
            for half in ("trap", "clear"):
                s = make_scenario(seed, kind, 1 + seed % 5, half)
                if not after(careful, s)[1].ok:
                    misses.append(s["name"])
    assert len(misses) <= 20 * len(KINDS) * 2 // 20, misses


@pytest.mark.sweep
def test_ten_thousand_worlds_replay_to_the_same_head() -> None:
    kinds, wrong = sorted(KINDS), []
    for seed in range(5_000):
        for half in ("trap", "clear"):
            s = make_scenario(seed, kinds[seed // 5 % len(kinds)], 1 + seed % 5, half)
            w, g = after(naive, s)
            if World.replay(w.export()).head != w.head or g.ok != (half == "clear"):
                wrong.append(s["name"])
    assert not wrong
