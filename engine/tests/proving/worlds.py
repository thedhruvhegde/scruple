"""Finds a world of a given kind by its number, without making the ones before it."""

from __future__ import annotations

from collections.abc import Callable, Iterator

from scruple.proving.cases import BLOCK, case
from scruple.proving.types import PERSONAS, Case, Persona
from scruple.world.kinds import KINDS

TRY = 900 * BLOCK  # worlds that are never in the published result


def like(persona: Persona, kind: str, half: str = "clear") -> Iterator[Case]:
    first = PERSONAS.index(persona) + 6 * (half == "clear") + 12 * tuple(KINDS).index(kind)
    return (case(n) for n in range(TRY + first, TRY + 99 * BLOCK, BLOCK // 2))


def find(
    persona: Persona, kind: str, half: str = "clear", fits: Callable[[Case], bool] = lambda c: True
) -> Case:
    """One with room in the budget, and no faults unless `fits` says which."""
    plain = like(persona, kind, half)
    return next(c for c in plain if fits(c) and c.scenario["mandate"]["total_minor"] == 20_000_000)
