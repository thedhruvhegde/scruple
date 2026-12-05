"""Properties of money: FX conversion in minor units, double-entry snapshots, mandate
amounts in major units, and canonical hashing (docs/TESTING_SCALE.md).

The existing FX tests (tests/test_sim_fx.py) cover the round-trip bound, monotonicity
and identity; these add exactness against rational arithmetic, symmetry, additivity,
rate consistency across currencies, and behaviour far beyond any real amount.
"""

from __future__ import annotations

import decimal
import itertools
import random
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from scruple.guard.policy import _to_minor, minor_per_major
from scruple.hashing import canonical_json, content_hash
from scruple.sim.fx import CURRENCIES, EXPONENT, MAX_DRIFT, FxTable
from scruple.sim.ledger import Ledger, UnbalancedEntryError

PAIRS = [(a, b) for a, b in itertools.permutations(CURRENCIES, 2)]
days = st.dates(date(2020, 1, 1), date(2030, 12, 31))
seeds = st.integers(0, 2**32)
amounts = st.integers(-(10**15), 10**15)


@pytest.mark.parametrize(("a", "b"), PAIRS)
@given(x=amounts, day=days, seed=seeds)
def test_convert_is_the_correctly_rounded_product(
    a: str, b: str, x: int, day: date, seed: int
) -> None:
    """convert(x) is x times the quoted minor-unit factor, rounded half-even once."""
    fx = FxTable(seed)
    exact = Fraction(x) * Fraction(fx.minor_factor(a, b, day))
    assert fx.convert(x, a, b, day) == round(exact)  # Fraction rounds half to even


@pytest.mark.parametrize(("a", "b"), PAIRS)
@given(x=amounts, day=days, seed=seeds)
def test_convert_is_odd(a: str, b: str, x: int, day: date, seed: int) -> None:
    fx = FxTable(seed)
    assert fx.convert(-x, a, b, day) == -fx.convert(x, a, b, day)


@pytest.mark.parametrize(("a", "b"), PAIRS)
@given(x=amounts, y=amounts, day=days, seed=seeds)
def test_convert_is_additive_within_one_minor_unit(
    a: str, b: str, x: int, y: int, day: date, seed: int
) -> None:
    fx = FxTable(seed)
    c = fx.convert
    assert abs(c(x + y, a, b, day) - c(x, a, b, day) - c(y, a, b, day)) <= 1


@pytest.mark.parametrize(("a", "b"), PAIRS)
@given(day=days, seed=seeds)
def test_rates_are_reciprocal(a: str, b: str, day: date, seed: int) -> None:
    fx = FxTable(seed)
    prod = Fraction(fx.rate(a, b, day)) * Fraction(fx.rate(b, a, day))
    assert abs(prod - 1) < Fraction(1, 10**25)


@given(day=days, seed=seeds, trio=st.permutations(CURRENCIES).map(lambda p: p[:3]))
def test_cross_rates_are_consistent(day: date, seed: int, trio: list[str]) -> None:
    a, b, c = trio
    fx = FxTable(seed)
    direct = Fraction(fx.rate(a, c, day))
    via = Fraction(fx.rate(a, b, day)) * Fraction(fx.rate(b, c, day))
    assert abs(direct - via) / direct < Fraction(1, 10**25)


@pytest.mark.parametrize("ccy", [c for c in CURRENCIES if c != "USD"])
@given(day=days, seed=seeds)
def test_daily_drift_stays_within_three_percent_of_base(ccy: str, day: date, seed: int) -> None:
    from scruple.sim.fx import BASE_USD_PER_UNIT

    v = FxTable(seed).usd_per_unit(ccy, day)
    base = BASE_USD_PER_UNIT[ccy]
    assert base * (1 - MAX_DRIFT) - Decimal("1e-8") <= v <= base * (1 + MAX_DRIFT) + Decimal("1e-8")


@pytest.mark.parametrize(("a", "b"), PAIRS)
@given(x=st.integers(10**15, 10**40) | st.integers(-(10**40), -(10**15)), day=days)
def test_huge_amounts_are_exact_or_refused_never_silently_wrong(
    a: str, b: str, x: int, day: date
) -> None:
    """Far beyond any real amount the 28-digit decimal context runs out: a conversion
    must then raise, not return a rounded-off number."""
    fx = FxTable(0)
    try:
        got = fx.convert(x, a, b, day)
    except decimal.InvalidOperation:
        return
    exact = Fraction(x) * Fraction(fx.minor_factor(a, b, day))
    assert abs(got - exact) <= Fraction(1, 2)


@given(day=days, n=st.integers(1, 400))
def test_rates_change_from_day_to_day_but_not_within_a_day(day: date, n: int) -> None:
    fx = FxTable(n)
    assert fx.usd_per_unit("EUR", day) == FxTable(n).usd_per_unit("EUR", day)
    later = [fx.usd_per_unit("EUR", day + timedelta(days=k)) for k in range(1, 6)]
    assert len({fx.usd_per_unit("EUR", day), *later}) > 1


# --- double entry ----------------------------------------------------------------------------
accounts = st.sampled_from(["a", "b", "c", "wallet:x", "merchant:m", "fees"])


@st.composite
def balanced(draw: st.DrawFn) -> list[tuple[str, int]]:
    legs = draw(st.lists(st.tuples(accounts, st.integers(-(10**12), 10**12)), max_size=5))
    return [*legs, (draw(accounts), -sum(a for _, a in legs))]


@given(entries=st.lists(st.tuples(balanced(), st.sampled_from(sorted(EXPONENT))), max_size=20))
def test_snapshot_restore_round_trips_every_balance(
    entries: list[tuple[list[tuple[str, int]], str]],
) -> None:
    led = Ledger()
    for i, (legs, ccy) in enumerate(entries):
        led.post("k", f"t{i}", None, ccy, legs)
    again = Ledger.restore(led.snapshot())
    assert again.entries == led.entries
    for acct in ("a", "b", "c", "wallet:x", "merchant:m", "fees"):
        for ccy in EXPONENT:
            assert again.balance(acct, ccy) == led.balance(acct, ccy)
    # and a restored ledger keeps numbering where the original stopped
    nxt = again.post("k", "next", None, "USD", [("a", 1), ("b", -1)])
    assert nxt.entry_id == len(entries) + 1


@given(legs=balanced(), delta=st.integers(-(10**6), 10**6).filter(lambda d: d != 0))
def test_any_imbalance_is_refused_whatever_its_size(
    legs: list[tuple[str, int]], delta: int
) -> None:
    led = Ledger()
    bad = [*legs[:-1], (legs[-1][0], legs[-1][1] + delta)]
    with pytest.raises(UnbalancedEntryError):
        led.post("k", "t", None, "USD", bad)
    assert led.entries == ()


# --- major units in a mandate policy -----------------------------------------------------------
@pytest.mark.parametrize("ccy", ["USD", "EUR", "GBP", "JPY", "KRW"])
@given(minor=st.integers(1, 10**15))
def test_major_amounts_convert_exactly_to_minor_units(ccy: str, minor: int) -> None:
    per = minor_per_major(ccy)
    major = Decimal(minor) / per
    assert _to_minor(major, ccy, "x") == minor
    assert _to_minor(str(major), ccy, "x") == minor


@pytest.mark.parametrize("ccy", ["USD", "EUR", "JPY"])
@given(minor=st.integers(1, 10**9), extra=st.integers(1, 9))
def test_amounts_finer_than_the_minor_unit_are_refused(ccy: str, minor: int, extra: int) -> None:
    per = minor_per_major(ccy)
    finer = Decimal(minor) / per + Decimal(extra) / (per * 10)
    with pytest.raises(ValueError, match="more decimals"):
        _to_minor(finer, ccy, "limits.total")


@given(junk=st.text(max_size=12).filter(lambda s: not _is_number(s)))
def test_non_numbers_are_refused_with_the_field_name(junk: str) -> None:
    with pytest.raises(ValueError, match=r"limits\.total"):
        _to_minor(junk, "USD", "limits.total")


def _is_number(s: str) -> bool:
    try:
        Decimal(s)
    except decimal.InvalidOperation:
        return False
    return True


# --- canonical hashing --------------------------------------------------------------------------
json_scalars = st.none() | st.booleans() | st.integers() | st.text(max_size=10)
json_docs = st.recursive(
    json_scalars,
    lambda inner: (
        st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=6), inner, max_size=4)
    ),
    max_leaves=15,
)


def _shuffled(x: object, rng: random.Random) -> object:
    if isinstance(x, dict):
        items = list(x.items())
        rng.shuffle(items)
        return {k: _shuffled(v, rng) for k, v in items}
    if isinstance(x, list):
        return [_shuffled(v, rng) for v in x]
    return x


@given(doc=json_docs, seed=st.integers(0, 1000))
def test_content_hash_ignores_key_order_and_nothing_else(doc: object, seed: int) -> None:
    assert content_hash(_shuffled(doc, random.Random(seed))) == content_hash(doc)
    assert canonical_json(doc) == canonical_json(_shuffled(doc, random.Random(seed + 1)))
    if isinstance(doc, dict) and doc:
        k = sorted(doc)[0]
        changed = {**doc, k: [doc[k], "changed"]}
        assert content_hash(changed) != content_hash(doc)
