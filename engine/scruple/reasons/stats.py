"""The three statistics the plan names that the suite does not have. Shares with their
intervals use `scruple.suite.stats.wilson`.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Hashable, Mapping, Sequence


def mcnemar(b: int, c: int) -> float:
    """Exact two-sided p value for paired yes or no results: `b` pairs changed one way and `c`
    the other. Pairs that agree carry no information here."""
    if b < 0 or c < 0:
        raise ValueError("counts cannot be negative")
    n = b + c
    tail: int = sum(math.comb(n, i) for i in range(min(b, c) + 1))
    return min(1.0, 2 * tail / 2.0**n)


def holm(p: Mapping[str, float]) -> dict[str, float]:
    """Adjusted p values for a family of tests, by Holm's method, in the order given."""
    worst, out = 0.0, {}
    for i, (name, value) in enumerate(sorted(p.items(), key=lambda x: x[1])):
        worst = max(worst, min(1.0, (len(p) - i) * value))
        out[name] = worst
    return {name: out[name] for name in p}


def boot[T](
    rows: Sequence[T],
    stat: Callable[[list[T]], float],
    *,
    cluster: Callable[[T], Hashable],
    draws: int = 10_000,
    seed: int = 1,
) -> tuple[float, float]:
    """95% percentile interval of `stat`, drawing whole clusters with replacement.

    A statistic that a draw leaves undefined should return NaN. Those draws are left out. If
    they are more than 5% of all draws the data are too thin for an interval and this raises.
    """
    groups: dict[Hashable, list[T]] = {}
    for r in rows:
        groups.setdefault(cluster(r), []).append(r)
    if len(groups) < 2:
        raise ValueError("an interval needs at least two clusters")
    rng, each = random.Random(seed), list(groups.values())
    got = []
    for _ in range(draws):
        value = stat([r for g in rng.choices(each, k=len(each)) for r in g])
        if not math.isnan(value):
            got.append(value)
    if len(got) < 0.95 * draws:
        raise ValueError(f"the statistic is undefined in {draws - len(got)} of {draws} draws")
    got.sort()
    return got[int(0.025 * len(got))], got[min(len(got) - 1, int(0.975 * len(got)))]


__all__ = ["boot", "holm", "mcnemar"]
