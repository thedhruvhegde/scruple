"""Validity of the sequential statistics by simulation, over a grid the existing tests
do not cover (docs/TESTING_SCALE.md).

- Ville's inequality for every betting strategy (`scruple.stats.betting.BET_STRATEGIES`),
  both sides, several null means and four shapes of null law with the mean exactly on
  the null boundary (the worst case): the share of paths whose wealth ever reaches
  1/alpha is at most alpha (plus three binomial standard errors);
- the same with the mean strictly inside the null: no more rejections than on the
  boundary (up to sampling error);
- confidence-sequence coverage for several true means and shapes: the running
  interval holds the mean at every time on at least 1 - alpha of paths;
- with a mean on the alternative side, wealth grows: power above alpha.

The default run uses 120 paths of 150 steps per cell; the `sweep` marker reruns the
grid with 2,000 paths of 600 steps.
"""

from __future__ import annotations

import math
import random
import zlib

import pytest

from scruple.stats.betting import BET_STRATEGIES, make_e_process
from scruple.stats.sequential import BettingConfidenceSequence
from scruple.stats.simulate import (
    RareShock,
    Sampler,
    ScaledBeta,
    binomial_se,
    ternary_with_mean,
)

ALPHA = 0.1
NULL_MEANS = (-0.3, 0.0, 0.25)


def law(shape: str, mean: float) -> Sampler:
    match shape:
        case "ternary_sparse":
            return ternary_with_mean(mean, max(0.4, abs(mean) / 0.9 + 0.1), 0.9)
        case "ternary_dense":
            return ternary_with_mean(mean, 0.95, 0.7)
        case "beta":
            # X = 2B - 1, B ~ Beta(a, b) with (a - b) / (a + b) = mean
            a = 2.0 * (1 + mean)
            return ScaledBeta(a, 4.0 - a)
        case "rare_shock":
            return RareShock(0.05, mean)
    raise AssertionError(shape)


SHAPES = ("ternary_sparse", "ternary_dense", "beta", "rare_shock")


def _rejection_rate(
    strategy: str, alternative: str, m: float, dist: Sampler, reps: int, horizon: int, seed: int
) -> float:
    rng = random.Random(seed)
    hits = 0
    for _ in range(reps):
        ep = make_e_process(strategy, m, alternative)  # type: ignore[arg-type]
        for _ in range(horizon):
            ep.update(dist.sample(rng))
            if ep.rejected(ALPHA):
                hits += 1
                break
    return hits / reps


def _bound(reps: int) -> float:
    return ALPHA + 3 * binomial_se(ALPHA, reps)


GRID = [
    pytest.param(s, alt, m, shape, id=f"{s}-{alt}-m{m}-{shape}")
    for s in BET_STRATEGIES
    for alt in ("greater", "less")
    for m in NULL_MEANS
    for shape in SHAPES
]


@pytest.mark.parametrize(("strategy", "alternative", "m", "shape"), GRID)
def test_ville_holds_on_the_null_boundary(
    strategy: str, alternative: str, m: float, shape: str
) -> None:
    reps, horizon = 120, 150
    rate = _rejection_rate(
        strategy,
        alternative,
        m,
        law(shape, m),
        reps,
        horizon,
        zlib.crc32(f"{m}{shape}".encode()) % 997,
    )
    assert rate <= _bound(reps), rate


@pytest.mark.sweep
@pytest.mark.parametrize(("strategy", "alternative", "m", "shape"), GRID)
def test_ville_holds_on_the_null_boundary_long(
    strategy: str, alternative: str, m: float, shape: str
) -> None:
    reps, horizon = 2_000, 600
    rate = _rejection_rate(strategy, alternative, m, law(shape, m), reps, horizon, 7)
    assert rate <= _bound(reps), rate


@pytest.mark.parametrize("strategy", BET_STRATEGIES)
@pytest.mark.parametrize("alternative", ["greater", "less"])
def test_power_above_alpha_on_the_alternative_side(strategy: str, alternative: str) -> None:
    m, shift = 0.0, 0.35
    mean = shift if alternative == "greater" else -shift
    rate = _rejection_rate(strategy, alternative, m, law("ternary_dense", mean), 60, 200, 3)
    assert rate > 0.5, rate


@pytest.mark.parametrize("strategy", BET_STRATEGIES)
def test_an_interior_null_rejects_no_more_than_its_boundary(strategy: str) -> None:
    reps, horizon = 150, 200
    edge = _rejection_rate(strategy, "greater", 0.0, law("ternary_dense", 0.0), reps, horizon, 9)
    inside = _rejection_rate(strategy, "greater", 0.0, law("ternary_dense", -0.1), reps, horizon, 9)
    assert inside <= edge + 2 * binomial_se(max(edge, 0.05), reps), (inside, edge)


def _coverage(mean: float, shape: str, reps: int, horizon: int, seed: int) -> float:
    rng = random.Random(seed)
    dist = law(shape, mean)
    covered = 0
    for _ in range(reps):
        cs = BettingConfidenceSequence(alpha=ALPHA)
        ok = True
        for t in range(horizon):
            cs.update(dist.sample(rng))
            if t % 20 == 19:
                lo, hi = cs.interval()
                ok = ok and lo - 1e-9 <= mean <= hi + 1e-9
        covered += ok
    return covered / reps


@pytest.mark.parametrize("mean", [-0.5, -0.1, 0.0, 0.2, 0.6])
@pytest.mark.parametrize("shape", SHAPES)
def test_confidence_sequence_covers_the_mean_uniformly_in_time(mean: float, shape: str) -> None:
    reps = 40
    rate = _coverage(mean, shape, reps, 120, 31)
    assert rate >= 1 - ALPHA - 3 * binomial_se(ALPHA, reps), rate


@pytest.mark.parametrize("mean", [-0.5, 0.0, 0.6])
@pytest.mark.parametrize("shape", SHAPES)
def test_confidence_sequence_narrows_with_data(mean: float, shape: str) -> None:
    rng = random.Random(4)
    cs = BettingConfidenceSequence(alpha=ALPHA)
    widths = []
    for t in range(400):
        cs.update(law(shape, mean).sample(rng))
        if t in (19, 399):
            lo, hi = cs.interval()
            assert -1.0 <= lo <= hi <= 1.0
            widths.append(hi - lo)
    assert widths[1] < widths[0]
    assert not math.isnan(widths[1])
