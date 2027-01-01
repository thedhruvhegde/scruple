"""Recorded runs that the tests share."""

from __future__ import annotations

from collections.abc import Callable

from scruple.debugger.types import Session
from scruple.pay import Scrumple
from scruple.world import World, WorldFacts, WorldRail, mandate_of
from scruple.world.agents import careful, naive


def played(scenario: str, agent: Callable[[World], None] = naive) -> Session:
    w = World(scenario=scenario)
    agent(w)
    return Session(w.export())


def guarded(scenario: str) -> Session:
    """The careful agent, with the receipts of what Scrumple told it."""
    w = World(scenario=scenario)
    pay = Scrumple(mandate_of(w), rail=WorldRail(w), facts=[WorldFacts(w)], now=lambda: w.now)
    careful(w, pay)
    return Session(w.export(), "careful", receipts=tuple(r.to_dict() for r in pay.receipts))


def pay_step(s: Session, nth: int = 0) -> int:
    steps = [int(e["n"]) for e in World.replay(s.run).log if e["op"] == "pay"]
    return steps[nth]
