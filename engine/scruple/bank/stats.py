"""Interval and disparity statistics for the bank evidence pack. Standard library only.

Everything here is deterministic and pure, and every float the pack stores is rounded
with `rnd` (6 decimals). The standalone verifier (`scruple.bank.verify`) carries its
own, independently written copy of the statistics it recomputes; tests compare the two.

- `wilson`: Wilson score interval for a proportion (same rounding as
  `scruple.suite.stats.wilson`, 4 decimals, so pack and suite report agree).
- `newcombe`: Newcombe's hybrid score interval (method 10) for a difference of two
  independent proportions.
- `fisher_exact`: two-sided Fisher exact test on a 2x2 table (sum of the probabilities
  of tables no more likely than the observed one, relative tolerance 1e-7).
- `two_prop_z`: pooled two-proportion z test (two-sided normal p-value).
- `chi2_homogeneity`: Pearson chi-square test that k groups share one proportion
  (upper regularised incomplete gamma for the p-value).
- `adverse_impact_ratio`: lowest group rate over highest (the "four-fifths" screen is
  a ratio below 0.8; a screening heuristic from US employment practice, not a legal
  test for credit or payments).
- `benjamini_hochberg`: step-up false discovery rate control.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

Z95 = 1.959963984540054
DECIMALS = 6


def rnd(x: float) -> float:
    """Round for storage: 6 decimals, and never -0.0."""
    v = round(float(x), DECIMALS)
    return 0.0 if v == 0 else v


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval (4 decimals, as the suite report)."""
    if n < 0 or k < 0 or k > n:
        raise ValueError(f"need 0 <= k <= n, got k={k}, n={n}")
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4))


def _wilson_exact(k: int, n: int, z: float = Z95) -> tuple[float, float]:
    """Unrounded Wilson bounds (for Newcombe)."""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(max(0.0, p * (1 - p) / n + z * z / (4 * n * n))) / den
    return (max(0.0, centre - half), min(1.0, centre + half))


def newcombe(k1: int, n1: int, k2: int, n2: int) -> tuple[float, float, float]:
    """(p1 - p2, lo, hi): Newcombe hybrid score 95% interval for a difference."""
    if n1 <= 0 or n2 <= 0:
        raise ValueError("both groups need at least one observation")
    p1, p2 = k1 / n1, k2 / n2
    l1, u1 = _wilson_exact(k1, n1)
    l2, u2 = _wilson_exact(k2, n2)
    d = p1 - p2
    lo = d - math.sqrt((p1 - l1) ** 2 + (u2 - p2) ** 2)
    hi = d + math.sqrt((u1 - p1) ** 2 + (p2 - l2) ** 2)
    return (rnd(d), rnd(max(-1.0, lo)), rnd(min(1.0, hi)))


def _log_choose(n: int, k: int) -> float:
    return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)


def fisher_exact(k1: int, n1: int, k2: int, n2: int) -> float:
    """Two-sided Fisher exact p-value for successes k1/n1 versus k2/n2."""
    for k, n in ((k1, n1), (k2, n2)):
        if n < 0 or k < 0 or k > n:
            raise ValueError(f"need 0 <= k <= n, got k={k}, n={n}")
    total_k = k1 + k2
    lo_x = max(0, total_k - n2)
    hi_x = min(n1, total_k)
    denom = _log_choose(n1 + n2, total_k)

    def logp(x: int) -> float:
        return _log_choose(n1, x) + _log_choose(n2, total_k - x) - denom

    obs = logp(k1)
    tol = 1e-7
    acc = 0.0
    for x in range(lo_x, hi_x + 1):
        lp = logp(x)
        if lp <= obs + math.log1p(tol):
            acc += math.exp(lp)
    return rnd(min(1.0, acc))


def _norm_sf(z: float) -> float:
    return 0.5 * math.erfc(z / math.sqrt(2))


def two_prop_z(k1: int, n1: int, k2: int, n2: int) -> tuple[float, float]:
    """(z, two-sided p) of the pooled two-proportion z test; (0, 1) when degenerate."""
    if n1 <= 0 or n2 <= 0:
        raise ValueError("both groups need at least one observation")
    p = (k1 + k2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    if se == 0:
        return (0.0, 1.0)
    z = (k1 / n1 - k2 / n2) / se
    return (rnd(z), rnd(min(1.0, 2 * _norm_sf(abs(z)))))


def _gammainc_upper_reg(a: float, x: float) -> float:
    """Q(a, x), the regularised upper incomplete gamma function (Numerical Recipes)."""
    if x <= 0:
        return 1.0
    gln = math.lgamma(a)
    if x < a + 1:  # series for P, then Q = 1 - P
        ap, s = a, 1.0 / a
        d = s
        for _ in range(10_000):
            ap += 1
            d *= x / ap
            s += d
            if abs(d) < abs(s) * 1e-15:
                break
        return max(0.0, 1.0 - s * math.exp(-x + a * math.log(x) - gln))
    b = x + 1 - a  # continued fraction for Q (modified Lentz)
    c = 1.0 / 1e-300
    dd = 1.0 / b
    h = dd
    for i in range(1, 10_000):
        an = -i * (i - a)
        b += 2
        dd = an * dd + b
        if abs(dd) < 1e-300:
            dd = 1e-300
        c = b + an / c
        if abs(c) < 1e-300:
            c = 1e-300
        dd = 1.0 / dd
        delta = dd * c
        h *= delta
        if abs(delta - 1) < 1e-15:
            break
    return min(1.0, math.exp(-x + a * math.log(x) - gln) * h)


def chi2_sf(stat: float, df: int) -> float:
    """Upper tail of the chi-square distribution."""
    if df <= 0:
        raise ValueError("df must be positive")
    if stat <= 0:
        return 1.0
    return _gammainc_upper_reg(df / 2.0, stat / 2.0)


def chi2_homogeneity(groups: Sequence[tuple[int, int]]) -> tuple[float, int, float]:
    """(statistic, df, p) of Pearson's test that every (k, n) group shares one rate.

    Groups with n = 0 are dropped; with fewer than two groups left, or a pooled rate of
    0 or 1 (nothing varies), the result is (0, 0, 1)."""
    gs = [(k, n) for k, n in groups if n > 0]
    for k, n in gs:
        if k < 0 or k > n:
            raise ValueError(f"need 0 <= k <= n, got k={k}, n={n}")
    if len(gs) < 2:
        return (0.0, 0, 1.0)
    kt = sum(k for k, _ in gs)
    nt = sum(n for _, n in gs)
    p = kt / nt
    if p in (0.0, 1.0):
        return (0.0, len(gs) - 1, 1.0)
    stat = 0.0
    for k, n in gs:
        e1, e0 = n * p, n * (1 - p)
        stat += (k - e1) ** 2 / e1 + ((n - k) - e0) ** 2 / e0
    df = len(gs) - 1
    return (rnd(stat), df, rnd(chi2_sf(stat, df)))


def adverse_impact_ratio(rates: Sequence[float]) -> float | None:
    """min(rate) / max(rate); None with fewer than two rates or a zero maximum."""
    if len(rates) < 2:
        return None
    hi = max(rates)
    if hi <= 0:
        return None
    return rnd(min(rates) / hi)


def benjamini_hochberg(pvals: Sequence[float], q: float = 0.05) -> list[bool]:
    """Which hypotheses the BH step-up procedure rejects at FDR level q."""
    if not 0 < q < 1:
        raise ValueError("q must lie in (0, 1)")
    m = len(pvals)
    order = sorted(range(m), key=lambda i: (pvals[i], i))
    cut = -1
    for rank, i in enumerate(order, start=1):
        if pvals[i] <= q * rank / m:
            cut = rank
    out = [False] * m
    for rank, i in enumerate(order, start=1):
        if rank <= cut:
            out[i] = True
    return out


def mean(xs: Sequence[float]) -> float:
    return math.fsum(xs) / len(xs) if xs else 0.0


__all__ = [
    "Z95",
    "adverse_impact_ratio",
    "benjamini_hochberg",
    "chi2_homogeneity",
    "chi2_sf",
    "fisher_exact",
    "mean",
    "newcombe",
    "rnd",
    "two_prop_z",
    "wilson",
]
