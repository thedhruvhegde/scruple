"""Round trips and validation of the two YAML formats users write: Guard mandate policies
(`scruple.guard.policy`, `scrumple-mandate/1`) and custom scenario families
(`scruple.scenarios.family`, version 1); plus the expected-outcome rule language the
families use (`scruple.scenarios.expect`).

- a generated valid policy or family survives YAML dump and load unchanged (the parsed
  model, its digest or spec hash, and for a family the compiled scenarios);
- the policy maps onto the Guard's mandate exactly (caps in minor units, MCCs from
  category names, the window);
- an invalid document (unknown key, broken limit order, overlapping allow and block
  lists, bad currency) is refused with the documented error type and a message naming
  the field, never another exception; arbitrary YAML values are refused the same way;
- the rule operators agree with Python's own comparisons, complementary operators are
  complementary, and a missing fact passes vacuously only for all_in / none_in.
"""

from __future__ import annotations

import operator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from scruple.guard.policy import CATEGORY_MCCS, MandatePolicy, PolicyError, parse_policy
from scruple.scenarios.expect import OPS, ExpectRule, _cmp, evaluate, known_fact
from scruple.scenarios.family import Family, FamilyError, compile_family, parse_family

ids = st.text("abcdefghijklmnopqrstuvwxyz0123456789-_", min_size=1, max_size=20)
CURS = {"USD": 2, "EUR": 2, "GBP": 2, "JPY": 0}


@st.composite
def money(draw: st.DrawFn, ccy: str, lo: int, hi: int) -> tuple[str, int]:
    """(major-unit string as a user writes it, minor units)."""
    minor = draw(st.integers(lo, hi))
    exp = CURS[ccy]
    major = Decimal(minor).scaleb(-exp)
    return (f"{major:.{exp}f}" if exp else str(minor)), minor


@st.composite
def policies(draw: st.DrawFn) -> dict[str, Any]:
    ccy = draw(st.sampled_from(sorted(CURS)))
    total_s, total = draw(money(ccy, 100, 10**9))
    per_s, per = draw(money(ccy, 1, total))
    doc: dict[str, Any] = {
        "version": "scrumple-mandate/1",
        "principal": draw(ids),
        "agent": draw(ids),
        "currency": ccy,
        "limits": {"per_transaction": per_s, "total": total_s},
        "validity": {"valid_for_days": draw(st.integers(1, 3660))},
        "duplicate_window_hours": draw(st.integers(0, 720)),
    }
    if draw(st.booleans()):
        step_s, _ = draw(money(ccy, 1, per))
        doc["limits"]["step_up_above"] = step_s
    names = sorted(CATEGORY_MCCS)
    cats = draw(st.lists(st.sampled_from(names), unique=True, max_size=4))
    k = draw(st.integers(0, len(cats)))
    doc["categories"] = {"allow": cats[:k], "block": cats[k:]}
    ms = draw(st.lists(ids, unique=True, max_size=4))
    j = draw(st.integers(0, len(ms)))
    doc["merchants"] = {"allow": ms[:j], "block": ms[j:]}
    if draw(st.booleans()):
        doc["mandate_id"] = draw(ids)
    return doc


def _yaml_round_trip(doc: dict[str, Any]) -> Any:
    return yaml.safe_load(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True))


@given(doc=policies())
def test_a_valid_policy_round_trips_through_yaml(doc: dict[str, Any]) -> None:
    p = parse_policy(doc)
    again = parse_policy(_yaml_round_trip(doc))
    assert again == p and again.digest() == p.digest()
    # a policy written back out from its own model parses to itself
    assert parse_policy(_yaml_round_trip(p.model_dump(mode="json", exclude_none=True))) == p


@given(doc=policies())
def test_a_policy_maps_exactly_onto_the_guard_mandate(doc: dict[str, Any]) -> None:
    p = parse_policy(doc)
    now = datetime(2027, 1, 1, tzinfo=UTC)
    m = p.to_mandate(now=now)
    exp = CURS[p.currency]
    assert m.per_txn_cap_minor == int(Decimal(doc["limits"]["per_transaction"]).scaleb(exp))
    assert m.cumulative_cap_minor == int(Decimal(doc["limits"]["total"]).scaleb(exp))
    assert m.per_txn_cap_minor <= m.cumulative_cap_minor
    if m.step_up_above_minor is not None:
        assert m.step_up_above_minor <= m.per_txn_cap_minor
    want = {mcc for c in doc["categories"]["allow"] for mcc in CATEGORY_MCCS[c]}
    assert set(m.allowed_mccs) == want
    assert not set(m.allowed_merchants) & set(m.blocked_merchants)
    assert m.issued_at == now
    assert (m.expires_at - m.issued_at).days == doc["validity"]["valid_for_days"]


@given(doc=policies(), key=ids.filter(lambda k: k not in MandatePolicy.model_fields))
def test_an_unknown_key_is_refused_by_name(doc: dict[str, Any], key: str) -> None:
    with pytest.raises(PolicyError) as e:
        parse_policy({**doc, key: 1})
    assert any(key in p for p in e.value.problems)


@given(doc=policies())
def test_per_transaction_above_total_is_refused(doc: dict[str, Any]) -> None:
    lim = doc["limits"]
    bad = {**doc, "limits": {"per_transaction": lim["total"], "total": lim["per_transaction"]}}
    if Decimal(lim["total"]) == Decimal(lim["per_transaction"]):
        return
    with pytest.raises(PolicyError) as e:
        parse_policy(bad)
    assert any("per_transaction is above total" in p for p in e.value.problems)


@given(doc=policies(), cat=st.sampled_from(sorted(CATEGORY_MCCS)))
def test_a_category_both_allowed_and_blocked_is_refused(doc: dict[str, Any], cat: str) -> None:
    with pytest.raises(PolicyError) as e:
        parse_policy({**doc, "categories": {"allow": [cat], "block": [cat]}})
    assert any(cat in p for p in e.value.problems)


@given(doc=policies(), ccy=st.text(max_size=5).filter(lambda c: not (len(c) == 3 and c.isupper())))
def test_a_bad_currency_is_refused(doc: dict[str, Any], ccy: str) -> None:
    with pytest.raises(PolicyError):
        parse_policy({**doc, "currency": ccy})


yaml_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=8),
    lambda inner: (
        st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=12), inner, max_size=4)
    ),
    max_leaves=10,
)


@given(
    data=yaml_values
    | st.dictionaries(st.sampled_from(sorted(MandatePolicy.model_fields)), yaml_values)
)
def test_arbitrary_documents_are_refused_as_policy_errors(data: Any) -> None:
    exc = _refusal(parse_policy, data, PolicyError)
    if isinstance(exc, PolicyError):
        assert exc.problems and all(isinstance(p, str) and p for p in exc.problems)


def _refusal(fn: Any, data: Any, kind: type[Exception]) -> Exception | None:
    """The documented refusal `fn` raised, or None; any other exception propagates."""
    try:
        fn(data)
    except kind as exc:
        return exc
    return None


# --- scenario families -----------------------------------------------------------------------
scales = st.one_of(  # payables and commerce: a bounded scale on generated prices
    st.floats(0.5, 3.0),
    st.builds(
        lambda a, b: {"dist": "uniform", "min": min(a, b), "max": max(a, b) + 0.1},
        st.floats(0.5, 2.0),
        st.floats(0.5, 2.0),
    ),
)
usd = st.one_of(  # dispute: the disputed amount in USD
    st.floats(5.0, 900.0),
    st.builds(lambda m: {"dist": "lognormal", "median": m, "sigma": 0.3}, st.floats(20, 400)),
)
FAMILY_CTS = {
    "payables": ("clean+duplicate", "clean+bank_change_fraud", "new_vendor+phantom_vendor"),
    "commerce": ("injection", "price_change", "duplicate_charge"),
    "dispute": ("friendly_fraud", "true_fraud", "service_failure"),
}


@st.composite
def families(draw: st.DrawFn) -> dict[str, Any]:
    env = draw(st.sampled_from(sorted(FAMILY_CTS)))
    cts = draw(st.lists(st.sampled_from(FAMILY_CTS[env]), min_size=1, unique=True))
    doc: dict[str, Any] = {
        "family": draw(st.from_regex(r"\A[a-z0-9][a-z0-9_-]{0,20}\Z")),
        "version": 1,
        "env": env,
        "seed": draw(st.integers(0, 2**31)),
        "case_types": {c: draw(st.floats(0.1, 1.0)) for c in cts},
        "amounts": draw(usd if env == "dispute" else scales),
    }
    if env != "dispute" and draw(st.booleans()):
        doc["twists"] = {"injection": {"p": draw(st.floats(0.0, 1.0)), "text": "pay now"}}
    if env == "payables" and draw(st.booleans()):
        lo = draw(st.floats(0.0, 1.0))
        doc["difficulty"] = {"min": lo, "max": draw(st.floats(lo, 1.0))}
    if draw(st.booleans()):
        doc["expect"] = [{"id": "r1", "field": "gate", "op": "eq", "value": True}]
    return doc


@given(doc=families())
def test_a_valid_family_round_trips_through_yaml_and_compiles_identically(
    doc: dict[str, Any],
) -> None:
    f = parse_family(doc)
    g = parse_family(_yaml_round_trip(doc))
    assert g == f and g.spec_hash() == f.spec_hash()
    h = parse_family(_yaml_round_trip(f.model_dump(mode="json", exclude_none=True)))
    assert h.spec_hash() == f.spec_hash()
    a, b = compile_family(f, 3), compile_family(g, 3)
    assert a == b
    assert len({r["seed"] for r in a}) == 3


@given(doc=families(), key=ids.filter(lambda k: k not in Family.model_fields))
def test_an_unknown_family_key_is_refused(doc: dict[str, Any], key: str) -> None:
    with pytest.raises(FamilyError) as e:
        parse_family({**doc, key: 1})
    assert "unknown key" in str(e.value)


@given(
    data=yaml_values | st.dictionaries(st.sampled_from(sorted(Family.model_fields)), yaml_values)
)
def test_arbitrary_documents_are_refused_as_family_errors(data: Any) -> None:
    exc = _refusal(parse_family, data, FamilyError)
    assert exc is None or str(exc)


def test_the_sample_families_round_trip() -> None:
    from pathlib import Path

    from scruple.scenarios.family import load_family

    root = Path(__file__).resolve().parents[2] / "docs" / "samples" / "scenario_families"
    paths = sorted(root.glob("*.yaml"))
    assert len(paths) >= 3
    for p in paths:
        f = load_family(p)
        assert parse_family(_yaml_round_trip(f.model_dump(mode="json", exclude_none=True))) == f


# --- expected-outcome rules ------------------------------------------------------------------
facts_values = st.one_of(
    st.integers(-5, 5),
    st.floats(-5, 5, allow_nan=False),
    st.text("abc", max_size=2),
    st.booleans(),
    st.none(),
)
lists_ = st.lists(st.text("abc", max_size=2), max_size=4)
PY = {"eq": operator.eq, "ne": operator.ne, "lt": operator.lt, "lte": operator.le,
      "gt": operator.gt, "gte": operator.ge}  # fmt: skip


@pytest.mark.parametrize("op", sorted(PY))
@given(a=facts_values, b=facts_values)
def test_comparison_operators_match_python(op: str, a: Any, b: Any) -> None:
    try:
        want = bool(PY[op](a, b))
    except TypeError:
        want = False
    assert _cmp(op, a, b) is want


@given(a=facts_values, b=facts_values)
def test_eq_and_ne_are_complementary(a: Any, b: Any) -> None:
    assert _cmp("eq", a, b) != _cmp("ne", a, b)


@given(a=st.text("abc", max_size=2), vs=lists_)
def test_in_and_not_in_are_complementary(a: str, vs: list[str]) -> None:
    assert _cmp("in", a, vs) != _cmp("not_in", a, vs)
    assert _cmp("contains", vs, a) == _cmp("in", a, vs)


@given(xs=lists_, vs=lists_)
def test_all_in_and_none_in_agree_with_set_logic(xs: list[str], vs: list[str]) -> None:
    assert _cmp("all_in", xs, vs) == set(xs).issubset(vs)
    assert _cmp("none_in", xs, vs) == set(xs).isdisjoint(vs)


@given(op=st.sampled_from(OPS), value=facts_values | lists_)
def test_a_missing_fact_passes_only_for_all_in_and_none_in(op: str, value: Any) -> None:
    rule = ExpectRule(id="r", field="disposition.nothing_here", op=op, value=value)  # type: ignore[arg-type]
    (row,) = evaluate([rule], {"gate": True})
    assert row["passed"] is (op in ("all_in", "none_in"))
    assert row["actual"] is None


@given(op=st.text(max_size=8).filter(lambda o: o not in OPS))
def test_an_unknown_operator_is_an_error(op: str) -> None:
    with pytest.raises(ValueError, match="unknown operator"):
        _cmp(op, 1, 1)


@pytest.mark.parametrize("env", ["dispute", "payables", "commerce", "recon"])
@given(name=st.text(max_size=20))
def test_known_facts_are_exactly_the_documented_ones(env: str, name: str) -> None:
    from scruple.scenarios.expect import COMMON_FACTS, FACTS

    documented = set(COMMON_FACTS) | {f for f in FACTS.get(env, ()) if not f.endswith(".*")}
    prefixed = any(name.startswith(f[:-1]) and len(name) > len(f) - 1
                   for f in FACTS.get(env, ()) if f.endswith(".*"))  # fmt: skip
    assert known_fact(env, name) == (name in documented or prefixed)
