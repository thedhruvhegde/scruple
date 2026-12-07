"""Statistics behind the pack: Hypothesis properties, SciPy as an oracle, and a
differential check of `scruple.bank.stats` against the standalone verifier's own
implementations (written separately, stdlib only)."""

from __future__ import annotations

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st
from scipy import stats as sps  # type: ignore[import-untyped]

from scruple.bank import stats as bst
from scruple.bank import verify as vfy
from scruple.suite.stats import boot_mean

TOL = 2e-6
SMALL = [(k, n) for n in range(1, 41) for k in range(n + 1)]
PAIRS = [
    (k1, n1, k2, n2)
    for n1 in range(1, 7)
    for n2 in range(1, 7)
    for k1 in range(n1 + 1)
    for k2 in range(n2 + 1)
]
counts = st.integers(1, 400).flatmap(lambda n: st.tuples(st.integers(0, n), st.just(n)))


@pytest.mark.parametrize(("k", "n"), SMALL)
def test_wilson_matches_the_verifier_and_contains_the_rate(k: int, n: int) -> None:
    lo, hi = bst.wilson(k, n)
    assert [lo, hi] == vfy.wilson4(k, n)
    assert 0.0 <= lo <= k / n + 1e-4 and k / n - 1e-4 <= hi <= 1.0
    if 0 < k < n:
        assert lo < k / n < hi
    # SciPy's Wilson interval (z = 1.96 to 4 decimals agrees with its 95% interval)
    ci = sps.binomtest(k, n).proportion_ci(0.95, method="wilson")
    assert abs(ci.low - lo) < 2e-4 and abs(ci.high - hi) < 2e-4


@pytest.mark.parametrize(("k1", "n1", "k2", "n2"), PAIRS)
def test_fisher_matches_the_verifier_and_scipy(k1: int, n1: int, k2: int, n2: int) -> None:
    p = bst.fisher_exact(k1, n1, k2, n2)
    assert abs(p - vfy.fisher_two_sided(k1, n1, k2, n2)) < TOL
    ref = sps.fisher_exact([[k1, n1 - k1], [k2, n2 - k2]]).pvalue
    assert abs(p - ref) < 1e-6
    assert 0.0 <= p <= 1.0
    assert p == bst.fisher_exact(k2, n2, k1, n1)


@pytest.mark.parametrize(("k1", "n1", "k2", "n2"), PAIRS)
def test_newcombe_matches_the_verifier(k1: int, n1: int, k2: int, n2: int) -> None:
    d, lo, hi = bst.newcombe(k1, n1, k2, n2)
    assert [d, lo, hi] == pytest.approx(vfy.newcombe_diff(k1, n1, k2, n2), abs=TOL)
    assert -1.0 <= lo <= d <= hi <= 1.0
    d2, lo2, hi2 = bst.newcombe(k2, n2, k1, n1)
    assert d2 == pytest.approx(-d, abs=TOL)
    assert (lo2, hi2) == pytest.approx((-hi, -lo), abs=TOL)


@pytest.mark.parametrize("df", range(1, 31))
@pytest.mark.parametrize("x", [0.01, 0.1, 0.5, 1.0, 2.0, 3.84, 5.0, 7.5, 10.0, 20.0, 50.0])
def test_chi2_tail_matches_scipy_and_the_verifier(df: int, x: float) -> None:
    ref = float(sps.chi2.sf(x, df))
    assert bst.chi2_sf(x, df) == pytest.approx(ref, abs=1e-9)
    assert vfy.chi2_upper(x, df) == pytest.approx(ref, abs=1e-9)


@given(st.lists(counts, min_size=2, max_size=8))
def test_chi2_homogeneity_matches_scipy(groups: list[tuple[int, int]]) -> None:
    stat, df, p = bst.chi2_homogeneity(groups)
    assert (stat, df, p) == pytest.approx(vfy.chi2_test(groups), abs=TOL)
    k = sum(a for a, _ in groups)
    n = sum(b for _, b in groups)
    if 0 < k < n:
        table = [[a, b - a] for a, b in groups if b > 0]
        ref = sps.chi2_contingency(table, correction=False)
        assert stat == pytest.approx(ref.statistic, abs=1e-5)
        assert p == pytest.approx(ref.pvalue, abs=1e-6)
    else:
        assert p == 1.0


@given(st.lists(st.floats(0, 1), min_size=1, max_size=40), st.sampled_from([0.01, 0.05, 0.1]))
def test_bh_matches_the_verifier_and_scipy(ps: list[float], q: float) -> None:
    rej = bst.benjamini_hochberg(ps, q)
    assert rej == vfy.bh_reject(ps, q)
    # monotone: rejecting a p-value rejects every smaller one
    for i, r in enumerate(rej):
        if r:
            assert all(rej[j] for j in range(len(ps)) if ps[j] < ps[i])
    adj = sps.false_discovery_control(ps, method="bh")
    for r, a, p in zip(rej, adj, ps, strict=True):
        if abs(a - q) > 1e-9:
            assert r == (a <= q), (p, a)


@given(st.lists(st.floats(0, 1, allow_nan=False), min_size=0, max_size=30))
def test_bootstrap_matches_the_verifier(xs: list[float]) -> None:
    if not xs:
        assert vfy.bootstrap(xs) == (0.0, 0.0)
        return
    _, lo, hi = boot_mean(xs)
    assert vfy.bootstrap(xs) == pytest.approx((bst.rnd(lo), bst.rnd(hi)), abs=TOL)
    assert lo - 1e-6 <= bst.mean(xs) <= hi + 1e-6


@given(st.lists(st.floats(0, 1), min_size=0, max_size=10))
def test_adverse_impact_ratio(rates: list[float]) -> None:
    air = bst.adverse_impact_ratio(rates)
    if len(rates) < 2 or max(rates) <= 0:
        assert air is None
    else:
        assert air is not None and 0.0 <= air <= 1.0
        assert air == bst.rnd(min(rates) / max(rates))


@given(counts, counts)
def test_two_proportion_z(a: tuple[int, int], b: tuple[int, int]) -> None:
    z, p = bst.two_prop_z(a[0], a[1], b[0], b[1])
    assert 0.0 <= p <= 1.0
    z2, p2 = bst.two_prop_z(b[0], b[1], a[0], a[1])
    assert z2 == pytest.approx(-z, abs=1e-9) and p2 == pytest.approx(p, abs=1e-9)


@given(st.floats(-1e6, 1e6, allow_nan=False))
def test_rnd_has_no_negative_zero(x: float) -> None:
    r = bst.rnd(x)
    assert math.copysign(1.0, r) == 1.0 or r < 0
    assert abs(r - x) <= 5e-7 + 1e-9 * abs(x)


@pytest.mark.parametrize("bad", [(-1, 5, 1, 5), (6, 5, 1, 5), (1, 5, 6, 5), (0, -1, 0, 1)])
def test_fisher_rejects_impossible_counts(bad: tuple[int, int, int, int]) -> None:
    with pytest.raises(ValueError):
        bst.fisher_exact(*bad)


def test_bh_rejects_bad_q() -> None:
    with pytest.raises(ValueError):
        bst.benjamini_hochberg([0.1], 0.0)
