"""Does the lease size formula in `pay.lease_plan` find the cheapest lease?

    python -m scruple.leases.sizing

Simulated payments run through the same refill rule as `LocalSpender`: one lease in use, at
most one waiting, the next asked for when `refill_at` units are left. Each setting is run at
the formula's size and at sizes from an eighth to eight times it, on the same payments.

Where the formula does badly: when a lease holds only a few payments or bursts, because it
takes spending to be smooth; and with very uneven payments, where refills are late more often
than `miss` asks, because a few large payments are not a Poisson count.

What the simulation leaves out: the clock (a lease here never expires), the 30% rules for time
and count, crashes, and the cost of a full decision when the lease is empty, which is counted
apart."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from ..pay.lease_plan import lease_size
from .record import no_options, save

Kind = Literal["even", "uneven", "bursts"]
TIMES = (0.125, 0.25, 0.5, 0.71, 1, 1.41, 2, 4, 8)
GROUP = 20  # payments in one burst
SEED = 20270101


@dataclass(frozen=True, slots=True)
class Ran:
    grants: int
    refused: int  # payments that found the lease empty
    late: int  # refills that arrived after the lease was empty
    tied: float  # mean units tied up: granted and not spent
    cost: float  # per second


def payments(kind: Kind, n: int, rate: float, mean: int, seed: int) -> tuple[Any, Any, float]:
    """Times in seconds, amounts in units, and the variability to give the formula."""
    rng = np.random.default_rng(seed)
    if kind == "bursts":
        at = np.repeat(np.cumsum(rng.exponential(GROUP / rate, n // GROUP)), GROUP)
        return at, np.full(len(at), mean), float(GROUP)
    at = np.cumsum(rng.exponential(1 / rate, n))
    if kind == "even":
        return at, np.full(n, mean), 1.0
    # log-normal: the middle payment is 0.61 of the mean and one in a hundred is over 6 times it
    x = np.maximum(1, np.rint(rng.lognormal(math.log(mean) - 0.5, 1.0, n)))
    return at, x.astype(int), float((x * x).mean() / x.mean() ** 2)


def run(
    at: Sequence[float], amounts: Sequence[int], g: int, refill_at: int, refill_s: float,
    grant_cost: float, hold_cost: float,
) -> Ran:  # fmt: skip
    """One holder. The money is tied up from the moment the refill is asked for."""
    left, waiting, due, end = g, False, math.inf, 0.0
    grants, refused, late, short = 1, 0, 0, False
    tied, held = 0.0, g
    for t, a in zip(at, amounts, strict=True):
        if due <= t:
            due, waiting = math.inf, True
            late += short
            short = False
        tied += held * (t - end)
        end = t
        if a > left and waiting:
            held -= left  # the closing gives the old remainder back
            left, waiting = g, False
        if a > left:
            refused += 1
            short = short or (due < math.inf and a <= g)
        else:
            left -= a
            held -= a
        if left <= refill_at and not waiting and due == math.inf:
            due = t + refill_s
            held += g
            grants += 1
    mean = tied / end
    return Ran(grants, refused, late, mean, grants * grant_cost / end + hold_cost * mean)


def trial(kind: Kind, rate: float, refill_s: float, ratio: float, n: int) -> dict[str, Any]:
    """`ratio` is the cost of one grant over the cost of one mean payment tied up for 1 s."""
    mean = 100
    at, x, spread = payments(kind, n, rate, mean, SEED)
    at, x = at.tolist(), x.tolist()
    known = dict(rate_per_s=rate, amount=mean, refill_s=refill_s, grant_cost=ratio * mean,
                 exposure_cost_per_s=1.0)  # fmt: skip
    size, plain = lease_size(**known, variability=spread), lease_size(**known)
    best = math.sqrt(2 * ratio * mean * rate * mean)  # before the refill point raises it
    grid = {}
    for k in TIMES:
        g = max(math.ceil(best * k), size.refill_at)
        r = run(at, x, g, size.refill_at, refill_s, ratio * mean, 1.0)
        grid[k] = {"limit": g, "cost": round(r.cost, 3)}
    chosen = run(at, x, size.limit, size.refill_at, refill_s, ratio * mean, 1.0)
    simple = run(at, x, plain.limit, plain.refill_at, refill_s, ratio * mean, 1.0)
    cheapest = min(v["cost"] for v in grid.values())
    told = ratio * mean * rate * mean / size.limit + size.limit / 2 + size.refill_at
    return {
        "kind": kind, "rate_per_s": rate, "refill_s": refill_s, "cost_ratio": ratio, "n": len(x),
        "variability": round(spread, 2), "limit": size.limit, "refill_at": size.refill_at,
        "refill_sets_size": size.limit == size.refill_at,
        "cost": round(chosen.cost, 3), "cost_predicted": round(told, 3),
        "worse_than_best_on_grid": round(chosen.cost / cheapest - 1, 4), "grid": grid,
        "grants": chosen.grants, "late": chosen.late, "refused": chosen.refused,
        "late_if_variability_is_ignored": simple.late, "grants_then": simple.grants,
        "refused_then": simple.refused,
    }  # fmt: skip


def report(n: int = 200_000) -> dict[str, Any]:
    rows = []
    for kind in ("even", "uneven", "bursts"):
        for rate in (10.0, 1_000.0):
            for refill_s in (0.01, 0.5):
                for ratio in (1.0, 100.0):
                    r = trial(kind, rate, refill_s, ratio, n)
                    rows.append(r)
                    print(f"{kind:7} {rate:5.0f}/s refill {refill_s:4} s ratio {ratio:5.0f}: limit "
                          f"{r['limit']:8,} refill at {r['refill_at']:7,}; cost {r['cost']:10,.0f} "
                          f"(said {r['cost_predicted']:10,.0f}), "
                          f"{r['worse_than_best_on_grid']:6.1%} over the best; "
                          f"late {r['late']}/{r['grants']}, and "
                          f"{r['late_if_variability_is_ignored']}/{r['grants_then']} if "
                          "variability is ignored")  # fmt: skip
    return {"seed": SEED, "n": n, "miss": 1e-3, "sizes_tried": TIMES, "rows": rows}


if __name__ == "__main__":
    no_options(__doc__)
    save("sizing", report())
