from __future__ import annotations

import math
from dataclasses import replace
from statistics import NormalDist
from typing import Any

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.cover.book import BookSpec, Shock, _covered, draws, loads, simulate, summary
from scruple.cover.types import DAY_MS, NOTICE, Terms

BIG = 10**12
OPEN = Terms(version_cap_minor=BIG, book_cap_minor=BIG, report_lag_ms=0)
NOTE = BookSpec(terms=OPEN)


@pytest.mark.parametrize(
    ("shock", "mean", "var995"),
    [
        (Shock(), 49_182, 98_009),
        (Shock(chance=0), 42_900, 62_900),
        (Shock(multiple=100), 71_500, 232_500),
        (Shock(multiple=100, stop_after_days=1), 45_300, 73_000),
    ],
)
def test_the_worked_case_in_the_note(shock: Shock, mean: float, var995: float) -> None:
    """The note gives no errors. It ran 40,000 years, so allow for a second run of our size."""
    r = simulate(replace(NOTE, shock=shock))
    assert abs(r.mean - mean) < 4 * r.mean_se + 50  # the note rounds to 100 dollars
    assert abs(r.var995 - var995) < 4 * r.var995_se + 50


def test_the_mean_without_caps_or_shock_matches_the_formula() -> None:
    terms = replace(OPEN, customer_cap_minor=BIG)
    spec = BookSpec(terms=terms, shock=Shock(chance=0))
    n, limit = NormalDist(), math.log(1_000)
    below = math.exp(4 + 0.72) * n.cdf((limit - 4 - 1.44) / 1.2)
    above = 1_000 * (1 - n.cdf((limit - 4) / 1.2))
    r = simulate(spec, 20_000)
    assert abs(r.mean - 50 * 20_000 * 5e-4 * 0.8 * (below + above)) < 4 * r.mean_se


def test_same_seed_same_years_and_the_shock_only_adds_loss() -> None:
    calm = replace(NOTE, shock=Shock(chance=0))
    a, _ = draws(NOTE, 1_000, 3)
    assert np.array_equal(a, draws(NOTE, 1_000, 3)[0])
    assert not np.array_equal(a, draws(NOTE, 1_000, 4)[0])
    b, _ = draws(calm, 1_000, 3)
    assert (a >= b).all()
    hit = float((a > b).mean())
    assert 0.15 < hit < 0.25


def test_every_cap_binds() -> None:
    wild = Shock(chance=1, multiple=500)
    for name, most in (("customer_cap_minor", 50), ("version_cap_minor", 2), ("book_cap_minor", 1)):
        cap: dict[str, Any] = {name: 30_000}
        loss, _ = draws(BookSpec(terms=replace(OPEN, **cap), shock=wild, versions=2), 100)
        assert loss.max() <= most * 300 + 1e-6
        assert loss.max() > 0.9 * most * 300


@given(
    loss=st.integers(0, 10**7),
    deductible=st.integers(0, 10**5),
    limit=st.integers(0, 10**6),
    share=st.integers(0, 10_000),
)
def test_covered_loss_agrees_with_the_terms(
    loss: int, deductible: int, limit: int, share: int
) -> None:
    terms = Terms(deductible_minor=deductible, payment_limit_minor=limit, coinsurance_bp=share)
    dollars = float(_covered(terms, np.array([loss / 100]))[0])
    assert terms.covered(loss) - 1e-4 <= dollars * 100 < terms.covered(loss) + 1 + 1e-4


def test_a_shared_version_has_the_same_mean_and_a_worse_tail() -> None:
    hard = Shock(multiple=100)
    one = simulate(replace(NOTE, shock=hard))
    many = simulate(replace(NOTE, shock=hard, versions=50))
    assert abs(one.mean - many.mean) < 4 * math.hypot(one.mean_se, many.mean_se)
    assert one.var995 > 1.5 * many.var995


def test_choosers_cost_more_than_an_even_mix() -> None:
    some = replace(NOTE, joins=0.2)
    assert some.covered_customers == 10
    knows = simulate(some)
    guesses = simulate(replace(some, noise=100.0))
    everyone = simulate(NOTE)
    assert abs(guesses.mean - everyone.mean / 5) < 5 * guesses.mean_se
    assert knows.mean > 1.8 * guesses.mean


def test_late_reports() -> None:
    """Losses spread over a year and told after 30 days on average: 30/365 of them are still
    unknown when it ends. With a 30 day claim window, a share 1/e is never paid."""
    calm = Shock(chance=0)
    late = replace(OPEN, customer_cap_minor=BIG, report_lag_ms=30 * DAY_MS, claim_window_ms=10**15)
    r = simulate(BookSpec(terms=late, shock=calm), 4_000)
    assert r.unreported / r.mean == pytest.approx(30 / 365, rel=0.03)
    short = simulate(BookSpec(terms=replace(late, claim_window_ms=30 * DAY_MS), shock=calm), 4_000)
    assert short.mean / r.mean == pytest.approx(1 - math.exp(-1), rel=0.01)
    assert simulate(NOTE).unreported == 0


def test_standard_errors_match_the_spread_between_runs() -> None:
    runs = [simulate(NOTE, 1_000, seed) for seed in range(50)]
    for name in ("mean", "var995", "tvar99"):
        spread = float(np.std([getattr(r, name) for r in runs], ddof=1))
        stated = float(np.mean([getattr(r, f"{name}_se") for r in runs]))
        assert 0.65 < stated / spread < 1.5, name


def test_loads_come_from_the_shock_and_the_tail() -> None:
    got = loads(NOTE)
    assert got.shock == pytest.approx(0.2 * 14 / 365 * 19, rel=0.1)
    assert 0.8 < got.capital_ratio < 1.2
    calm = loads(replace(NOTE, shock=Shock(chance=0)))
    assert calm.shock == 0
    assert calm.capital_ratio < got.capital_ratio


def test_a_result_is_marked_simulated() -> None:
    r = simulate(NOTE, 1_000)
    assert r.binding is False
    assert r.notice == NOTICE


def test_bad_settings_are_refused() -> None:
    with pytest.raises(ValueError, match="1000 years"):
        simulate(NOTE, 999)
    with pytest.raises(ValueError, match="never pay"):
        loads(BookSpec(terms=Terms(payment_limit_minor=0)), 1_000)
    with pytest.raises(ValueError, match="chance"):
        Shock(chance=1.5)
    with pytest.raises(ValueError, match="stop_after_days"):
        Shock(stop_after_days=-1)
    for bad in ({"customers": 0}, {"rate": 0.0}, {"joins": 0.0}, {"noise": -1.0}):
        with pytest.raises(ValueError, match="must"):
            BookSpec(**bad)


@settings(max_examples=25, deadline=None)
@given(
    caps=st.tuples(*[st.integers(0, 2_000_000)] * 3),
    versions=st.integers(1, 7),
    seed=st.integers(0, 50),
)
def test_a_larger_cap_never_pays_less(caps: tuple[int, int, int], versions: int, seed: int) -> None:
    c, v, b = caps
    terms = replace(OPEN, customer_cap_minor=c, version_cap_minor=v, book_cap_minor=b)
    spec = BookSpec(terms=terms, customers=9, versions=versions)
    small, _ = draws(spec, 20, seed)
    wider = replace(terms, customer_cap_minor=c * 2, version_cap_minor=v * 2)
    large, _ = draws(replace(spec, terms=wider), 20, seed)
    assert (large >= small - 1e-9).all()
    assert (small <= b / 100 + 1e-9).all()


def test_summary_of_known_numbers() -> None:
    r = summary(np.arange(1, 10_001, dtype=np.float64))
    assert (r.mean, r.var995) == (5_000.5, 9_950)
    assert r.tvar99 == pytest.approx(9_950, abs=1)
