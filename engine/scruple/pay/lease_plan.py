"""Which payments should use a lease, and how big the lease should be."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .lease import Lease
from .model import Intent


@dataclass(frozen=True, slots=True)
class Size:
    """Both in the units of `amount`. Pass them to `grant` and `LocalSpender`."""

    limit: int
    refill_at: int


@dataclass(frozen=True, slots=True)
class Path:
    path: Literal["lease", "local", "remote"]
    why: str


def lease_size(
    *,
    rate_per_s: float,
    amount: float,
    refill_s: float,
    grant_cost: float,
    exposure_cost_per_s: float,
    miss: float = 1e-3,
) -> Size:
    """`amount` is the mean payment. `grant_cost` is the cost of one grant, and
    `exposure_cost_per_s` what it costs to have one unit tied up for a second, both in the
    same unit of money. `miss` is the chance that a refill arrives too late. Planning only:
    floats are fine here because no payment is decided from them."""
    raise NotImplementedError


def path_for(intent: Intent, lease: Lease | None = None) -> Path:
    """`lease`: decide in memory. `local`: the full decision in this process. `remote`: the
    full decision by the network service, which sees every agent and keeps the record."""
    raise NotImplementedError
