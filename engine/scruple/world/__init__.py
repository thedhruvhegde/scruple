"""A simulated world of money for agents that pay. One seed gives one world, always the same.

    from scruple.world import World, WorldRail, WorldFacts

Standard library plus `cryptography`, relative imports only: this package also ships in the
light `scrumple` package. Names load on first use, so importing it costs almost nothing."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

from .types import Grade, Mistake, NoAnswerError, WorldError

if TYPE_CHECKING:
    from .client import WorldFacts, WorldRail, mandate_of
    from .kernel import World
    from .scenarios import KINDS, load_scenario, make_scenario, scenario_names

_WHERE = {
    "World": "kernel", "WorldRail": "client", "WorldFacts": "client", "mandate_of": "client",
    "KINDS": "scenarios", "load_scenario": "scenarios", "make_scenario": "scenarios",
    "scenario_names": "scenarios",
}  # fmt: skip


def __getattr__(name: str) -> Any:
    if name not in _WHERE:
        raise AttributeError(name)
    return getattr(import_module(f".{_WHERE[name]}", __name__), name)


__all__ = [
    "KINDS", "Grade", "Mistake", "NoAnswerError", "World", "WorldError", "WorldFacts", "WorldRail",
    "load_scenario", "make_scenario", "mandate_of", "scenario_names",
]  # fmt: skip
