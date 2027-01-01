"""Where to put the line between approve and hold, with a promise about the risk.

Each past payment has a risk score and is known to be bad or not. Payments scoring at or below
the cut are approved. Both rules return the highest cut that keeps bad approvals at or below
`alpha`, and refuse when there is too little data to say so.

- `conformal` keeps the *average* over many calibration sets below alpha. Any one cut can
  still be worse, and often is.
- `learn_then_test` keeps this one cut below alpha, with a chance of at least 1 - delta.

Three limits. The rate is per payment submitted: divide by `approved` for the rate among
approved ones. New payments must come from the same source as the old, and an attacker who can
see the score breaks that, so payee, mandate and duplicate checks must stay hard rules. And a
held payment has no known outcome, so calibrate where the truth is known."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

from .types import Simulated


@dataclass(frozen=True, slots=True)
class Threshold(Simulated):
    cut: float | None  # approve at or below this score; None means hold everything
    n: int
    needed: int  # fewest payments that could support this alpha, even with none bad
    risk: float  # bad approvals per payment submitted, as the rule estimates it
    reason: str  # ok, insufficient_calibration or too_risky
    approved: float = 0.0  # share of these payments at or below the cut


def _check(alpha: float) -> None:
    if not 0 < alpha < 1:
        raise ValueError("alpha and delta must lie between 0 and 1")


def conformal(
    scores: Sequence[float] | npt.NDArray[np.float64],
    bad: Sequence[bool] | npt.NDArray[np.bool_],
    alpha: float,
) -> Threshold:
    """Conformal risk control (https://arxiv.org/abs/2208.02814) for a loss of 0 or 1."""
    _check(alpha)
    n = len(scores)
    allowed = math.floor(alpha * (n + 1) + 1e-9) - 1
    needed = math.ceil(1 / alpha - 1 - 1e-9)
    return _highest(scores, bad, allowed, needed, lambda k: (k + 1) / (n + 1))


def learn_then_test(
    scores: Sequence[float] | npt.NDArray[np.float64],
    bad: Sequence[bool] | npt.NDArray[np.bool_],
    alpha: float,
    delta: float = 0.05,
) -> Threshold:
    """Learn then Test (https://arxiv.org/abs/2110.01052), cuts tested from the lowest up. Risk
    only grows with the cut, so the first failure ends the test and nothing is lost to trying
    many. `risk` is the plain observed share; the promise is that the truth is below alpha."""
    _check(alpha)
    _check(delta)
    n = len(scores)
    allowed, chance = -1, 0.0
    while allowed < n:  # how many bad approvals still make "risk is above alpha" unlikely
        k = allowed + 1
        log_ways = math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)
        chance += math.exp(log_ways + k * math.log(alpha) + (n - k) * math.log1p(-alpha))
        if chance > delta:
            break
        allowed = k
    needed = math.ceil(math.log(delta) / math.log1p(-alpha) - 1e-9)
    return _highest(scores, bad, allowed, needed, lambda k: k / n)


def _highest(scores: Sequence[float] | npt.NDArray[np.float64],
             bad: Sequence[bool] | npt.NDArray[np.bool_],
             allowed: int, needed: int, risk: Callable[[int], float]) -> Threshold:  # fmt: skip
    """The highest observed score with at most `allowed` bad payments at or below it."""
    s, b = np.asarray(scores, dtype=np.float64), np.asarray(bad, dtype=np.bool_)
    if s.ndim != 1 or s.shape != b.shape:
        raise ValueError("give one score and one outcome for each payment")
    if np.isnan(s).any():
        raise ValueError("a score is not a number")
    n = s.size
    if n < needed:
        return Threshold(None, n, needed, 1.0, "insufficient_calibration")
    worst = np.sort(s[b])
    # Scores must stay strictly below the first bad payment that would be one too many.
    fits = s[s < worst[allowed]] if allowed < worst.size else s
    if not fits.size:
        return Threshold(None, n, needed, 0.0, "too_risky")
    cut = float(fits.max())
    k = int(np.searchsorted(worst, cut, side="right"))
    return Threshold(cut, n, needed, risk(k), "ok", fits.size / n)


__all__ = ["Threshold", "conformal", "learn_then_test"]
