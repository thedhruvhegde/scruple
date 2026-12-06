"""Hypothesis properties of the protocol pre-flight.

- monotonicity: tightening the user's mandate never allows more;
- cross-format equivalence: the same intent gets the same verdict in every format;
- replay: an allowed object is never allowed a second time;
- no float money: amounts are integers end to end, floats are refused at every edge.
"""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from scruple.guard.mandate import IntentItem
from scruple.guard.protocols import ADAPTERS, ENCODERS, NAMES
from scruple.guard.protocols.intent import Intent, generate
from scruple.guard.protocols.money import (
    ISO_EXPONENTS,
    SCALE,
    MoneyError,
    Rounding,
    atomic_to_canonical,
    canonical_to_atomic,
    canonical_to_major_str,
    canonical_to_minor,
    loads_strict,
    major_to_canonical,
    minor_to_canonical,
)
from scruple.guard.protocols.preflight import Session
from scruple.guard.protocols.vectors import LINELESS, seed_intent

RANK = {"allow": 0, "step_up": 1, "deny": 2}
SLOW = settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow])
protocols = st.sampled_from(NAMES)
seeds = st.integers(min_value=0, max_value=50_000)


def verdict(protocol: str, i: Intent) -> str:
    sess = Session(
        policy=i.policy(), ctx=i.keyring.context(i.now), registry=i.registry_for(protocol)
    )
    return sess.check(ADAPTERS[protocol], ENCODERS[protocol](i), i.now).verdict


@st.composite
def tightening(draw: st.DrawFn, i: Intent) -> Intent:
    """A mandate no wider than `i`'s: lower caps, fewer merchants, a shorter window,
    tighter items, a lower step-up threshold."""
    u = i.unit
    kw: dict[str, object] = {}
    if draw(st.booleans()):
        kw["per_txn_max"] = max(u, i.per_txn_max - draw(st.integers(0, 4000)) * u)
    if draw(st.booleans()):
        kw["budget"] = max(u, i.budget - draw(st.integers(0, 20000)) * u)
    if draw(st.booleans()):
        pool = list(i.allowed or i.universe)  # a subset of what was allowed
        kw["allowed"] = tuple(
            draw(st.lists(st.sampled_from(pool), min_size=1, max_size=len(pool), unique=True))
        )
    if draw(st.booleans()):
        kw["not_after"] = i.not_after - timedelta(hours=draw(st.integers(0, 24 * 30)))
    if draw(st.booleans()) and i.lines:
        cat = i.lines[0].category
        prev = {it.category: it for it in i.items}
        base = prev.get(cat)
        mq = draw(st.integers(1, base.max_quantity if base else 10))
        mu = draw(st.integers(1, base.max_unit_minor // u if base else 5000)) * u
        kw["items"] = (IntentItem(category=cat, max_quantity=mq, max_unit_minor=mu),)
    if draw(st.booleans()):
        cur = i.step_up_above if i.step_up_above is not None else i.per_txn_max * 10
        kw["step_up_above"] = max(u, cur - draw(st.integers(0, 5000)) * u)
    out = i.with_(**kw)
    return out.with_(per_txn_max=min(out.per_txn_max, out.budget))  # a mandate needs cap <= budget


@SLOW
@given(protocols, seeds, st.data())
def test_tightening_never_allows_more(protocol: str, seed: int, data: st.DataObject) -> None:
    loose = seed_intent(protocol, seed)
    tight = data.draw(tightening(loose))
    if protocol in LINELESS:
        tight = tight.with_(items=())
    if tight.not_after <= tight.not_before:
        return
    assert RANK[verdict(protocol, tight)] >= RANK[verdict(protocol, loose)]


@SLOW
@given(seeds, st.data())
def test_tightened_mandate_same_verdict_in_every_format(seed: int, data: st.DataObject) -> None:
    base = generate(seed, currency="USD").with_(items=())
    i = data.draw(tightening(base)).with_(items=())
    if i.not_after <= i.not_before:
        return
    native = i.native_decision("ap2").verdict
    got = {p: verdict(p, i) for p in NAMES}
    assert set(got.values()) == {native}, got


@SLOW
@given(protocols, seeds)
def test_replay_is_never_allowed_twice(protocol: str, seed: int) -> None:
    i = seed_intent(protocol, seed)
    sess = Session(
        policy=i.policy(), ctx=i.keyring.context(i.now), registry=i.registry_for(protocol)
    )
    payload = ENCODERS[protocol](i)
    first = sess.check(ADAPTERS[protocol], payload, i.now)
    assert first.verdict == "allow"
    for k in range(1, 4):
        again = sess.check(
            ADAPTERS[protocol], json.loads(json.dumps(payload)), i.now + timedelta(seconds=k * 7)
        )
        assert again.verdict != "allow"


@SLOW
@given(protocols, seeds)
def test_replay_across_sessions_shares_the_nonce_store(protocol: str, seed: int) -> None:
    """Two wallets' sessions on one verifier: the second still refuses the replay."""
    i = seed_intent(protocol, seed)
    ctx = i.keyring.context(i.now)
    a = Session(policy=None, ctx=ctx, registry=i.registry_for(protocol))
    b = Session(policy=None, ctx=ctx, registry=i.registry_for(protocol))
    payload = ENCODERS[protocol](i)
    assert a.check(ADAPTERS[protocol], payload, i.now).verdict == "allow"
    assert b.check(ADAPTERS[protocol], payload, i.now).verdict == "deny"


@SLOW
@given(protocols, seeds)
def test_normalised_amounts_are_integers(protocol: str, seed: int) -> None:
    i = seed_intent(protocol, seed)
    n = ADAPTERS[protocol].normalise(ENCODERS[protocol](i), i.keyring.context(i.now))
    for v in (
        n.payment.amount,
        n.payment.shipping,
        n.payment.tax,
        *(x.unit_minor for x in n.payment.lines),
    ):
        assert type(v) is int
    for v in (n.constraints.per_txn_max, n.constraints.budget_max, n.constraints.per_txn_min):
        assert v is None or type(v) is int
    assert n.payment.amount == i.amount


currencies = st.sampled_from(sorted(ISO_EXPONENTS))


@given(currencies, st.integers(min_value=0, max_value=10**15))
def test_minor_round_trip(cur: str, minor: int) -> None:
    assert canonical_to_minor(minor_to_canonical(minor, cur), cur) == minor


@given(currencies, st.integers(min_value=0, max_value=10**15))
def test_major_string_round_trip(cur: str, minor: int) -> None:
    c = minor_to_canonical(minor, cur)
    assert major_to_canonical(canonical_to_major_str(c, cur), cur) == c


@given(st.integers(min_value=0, max_value=10**30), st.integers(min_value=0, max_value=18))
def test_atomic_exact_round_trip(atomic: int, decimals: int) -> None:
    try:
        c = atomic_to_canonical(str(atomic), decimals, "v", Rounding.EXACT)
    except MoneyError:
        assert decimals > SCALE and atomic % 10 ** (decimals - SCALE) != 0
        return
    assert canonical_to_atomic(c, decimals) == str(atomic)


@pytest.mark.parametrize("raw", ["1e999999", "1E+40", "-1", "1e-40"])
def test_decimal_amounts_out_of_range_are_refused(raw: str) -> None:
    with pytest.raises(MoneyError):
        major_to_canonical(Decimal(raw), "USD")
    with pytest.raises(MoneyError):
        minor_to_canonical(Decimal(raw), "USD")


def test_uint256_atomic_amounts_are_exact() -> None:
    big = 2**256 - 1
    assert atomic_to_canonical(str(big), 0) == big * 10**SCALE
    whole = big // 10**12 * 10**12  # whole micro-units at 18 decimals
    assert canonical_to_atomic(atomic_to_canonical(str(whole), 18), 18) == str(whole)


@given(st.floats(allow_nan=True, allow_infinity=True))
def test_floats_are_never_money(x: float) -> None:
    with pytest.raises((MoneyError, TypeError, ValueError)):
        minor_to_canonical(x, "USD")  # type: ignore[arg-type]
    with pytest.raises((MoneyError, TypeError, ValueError)):
        major_to_canonical(x, "USD")  # type: ignore[arg-type]


@given(st.decimals(allow_nan=False, allow_infinity=False, places=4))
def test_loads_strict_has_no_floats(d: Decimal) -> None:
    text = json.dumps({"a": [str(d)], "n": 1}).replace(f'"{d}"', str(d))
    out = loads_strict(text)
    assert not any(isinstance(v, float) for v in out["a"])


@pytest.mark.parametrize("text", ["NaN", "Infinity", "-Infinity", '{"a": NaN}'])
def test_loads_strict_refuses_non_numbers(text: str) -> None:
    with pytest.raises(ValueError):
        loads_strict(text)


@pytest.mark.sweep
@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(protocols, seeds, st.data())
def test_tightening_sweep(protocol: str, seed: int, data: st.DataObject) -> None:
    test_tightening_never_allows_more.hypothesis.inner_test(protocol, seed, data)  # type: ignore[attr-defined]
