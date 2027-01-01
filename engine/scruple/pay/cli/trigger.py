"""`scrumple trigger`: one scenario in the simulated world, played twice by scripted agents."""

from __future__ import annotations

from collections.abc import Iterator

from ..client import Scrumple
from ..decide import money
from ..receipt import SCHEMA
from .project import CliError
from .receipts import reasons, title


def names() -> list[tuple[str, str]]:
    from ...world import load_scenario, scenario_names

    return [(n, load_scenario(n)["title"]) for n in scenario_names()]


def play(name: str) -> Iterator[str]:
    from ...world import Grade, World, WorldError, WorldFacts, WorldRail, mandate_of
    from ...world.agents import careful, naive

    def lost(g: Grade) -> Iterator[str]:
        yield f"  Lost: {money(g.loss_minor, g.currency)}"
        yield from (f"  {m.text}" for m in g.mistakes)

    try:
        w = World(scenario=name)
    except (WorldError, OSError, ValueError) as e:
        raise CliError(f"{e}. Run `scrumple trigger` to list the scenarios.") from e
    yield f"{w.scenario['title']} (simulated, and both agents are scripts)"
    yield f"  Task: {w.agent.call('get_task')['task']}"
    naive(w)
    yield "\nAn agent that pays what it is asked to pay:"
    yield from lost(w.control.grade())

    w = World(scenario=name)
    pay = Scrumple(mandate_of(w), rail=WorldRail(w), facts=[WorldFacts(w)], now=lambda: w.now)
    careful(w, pay)
    yield "\nAn agent that asks Scrumple before each payment:"
    seen = set()  # it asks again later, to hear how a payment ended
    for r in pay.receipts:
        said = title(r)
        if r.body["schema"] == SCHEMA and said not in seen:
            seen.add(said)
            yield f"  {said}"
            yield from (f"            {why}" for why in reasons(r))
            yield f"            receipt {r.digest[:12]}"
    yield from lost(w.control.grade())
    yield "\nNext: run `scrumple init` in your own project"
