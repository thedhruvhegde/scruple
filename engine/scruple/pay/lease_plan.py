"""Which payments should use a lease, and how big the lease should be."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from .lease import FINAL_RAILS, Lease
from .model import Intent

DISPUTABLE = ("card", "ach")


@dataclass(frozen=True, slots=True)
class Size:
    """Both in the units of `amount`, which are lease units. `refill_at` goes to
    `LocalSpender` as it is, and `limit_minor(scale)` to `grant`."""

    limit: int
    refill_at: int

    def limit_minor(self, scale: int = 0) -> int:
        return -(-self.limit // int(10**scale))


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
    variability: float = 1.0,
) -> Size:
    """The cheapest lease for payments of `amount` units on average, at `rate_per_s`.

    A lease of g units is granted rate * amount / g times a second, and on average g / 2
    units plus the refill point are tied up. `grant_cost` is the cost of one grant and
    `exposure_cost_per_s` the cost of one unit tied up for a second, in the same money. The
    sum is least at g = sqrt(2 * grant_cost * rate * amount / exposure_cost_per_s).

    `refill_s` is the time from noticing that a refill is due to having it. `miss` is the
    chance that one refill arrives too late; those payments take the full decision.
    `variability` is 1 for equal payments at random times. For uneven ones use
    mean(x * x) / mean(x) ** 2, and multiply by n if they come in groups of n. A few very
    large payments among small ones still make refills late more often than `miss`.

    A lease must also be used up within its `ttl_ms`, or time ends it first. For planning
    only: floats are fine here because no payment is decided from them."""
    above_0 = all(0 < x < math.inf for x in (rate_per_s, amount, grant_cost, exposure_cost_per_s))
    if not (above_0 and 0 <= refill_s < math.inf and 0 < miss < 1 <= variability < math.inf):
        raise ValueError("rates, amounts and costs must be above 0, and variability 1 or more")
    # fewer, larger payments with the same mean and variance of spending
    one, due = amount * variability, rate_per_s * refill_s / variability
    refill_at = math.ceil((_most(due, miss) + 1) * one)  # + 1: the payment that crossed it
    best = math.sqrt(2 * grant_cost * rate_per_s * amount / exposure_cost_per_s)
    return Size(max(math.ceil(best), refill_at), refill_at)


def _most(mean: float, miss: float) -> int:
    """The smallest n that a Poisson count with this mean passes with chance `miss` or less."""
    if mean == 0:
        return 0
    n, above = math.ceil(mean + 12 * math.sqrt(mean) + 40), 0.0
    while n > 0:
        above += math.exp(n * math.log(mean) - mean - math.lgamma(n + 1))
        if above > miss:
            break
        n -= 1
    return n


def path_for(intent: Intent, lease: Lease | None = None) -> Path:
    """`lease`: decide in memory. `local`: the full decision in this process. `remote`: the
    full decision by the network service, which sees every agent and keeps the record.

    Without a service, take `local` for `remote` and keep one store for all agents."""
    if intent.reference is not None or intent.lines:
        return Path("remote", "An order or invoice may already have been paid by another agent")
    if intent.plan != "once":
        return Path("remote", "A repeating payment needs a record that outlives this process")
    if intent.rail in FINAL_RAILS:
        return Path("remote", "This kind of payment mostly cannot be undone")
    if lease is not None and lease.covers(intent):
        return Path("lease", "The lease already settled who, where and how much")
    if intent.rail in DISPUTABLE:
        return Path("local", "Can be disputed later, so the full decision here is enough, as "
                    "long as all agents on this budget share one store")  # fmt: skip
    return Path("remote", "May not be possible to undo, and no lease covers it")
