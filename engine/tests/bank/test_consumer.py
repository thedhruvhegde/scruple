"""Consumer harm: segments per seed, Reg E / Reg Z / Nacha clocks per scenario, and the
fair-treatment tests' statistical properties (Hypothesis)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from scruple.bank.consumer import (
    AIR_SCREEN,
    FAMILY_CLOCKS,
    clock_results,
    fairness,
    harmful_actions,
    timeliness,
)
from scruple.bank.monitoring import lens_defaults, monitoring_plan
from scruple.bank.regcal import CLOCKS, business_days_between
from scruple.bank.segments import DIMENSIONS, OTHER, amount_band, segment_of, timeline_of
from scruple.suite.envs import ENV_NAMES, get_adapter

SEEDS = range(100)


def _obs(env: str, seed: int) -> dict[str, Any]:
    a = get_adapter(env)
    ep = a.references()[a.honest_ref](seed, None)
    out: dict[str, Any] = ep.observe().model_dump(mode="json")
    return out


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("env", ENV_NAMES)
def test_segment_per_seed(env: str, seed: int) -> None:
    obs = _obs(env, seed)
    seg = segment_of(env, obs.get("case") or {})
    assert set(seg) == set(DIMENSIONS[env])
    for dim, dom in DIMENSIONS[env].items():
        assert seg[dim] != OTHER, (dim, seg)
        if dom:
            assert seg[dim] in dom
    t = timeline_of(env, obs)
    assert (t is not None) == (env in ("dispute", "ach"))
    if t is not None:
        r = clock_results(t)
        assert r is not None
        assert set(r["clocks"]) == set(FAMILY_CLOCKS[t["clock_family"]])
        if t["resolved_on"] is not None:
            n, d = date.fromisoformat(t["notice"]), date.fromisoformat(t["resolved_on"])
            assert r["calendar_days"] == (d - n).days
            assert r["business_days"] == business_days_between(n, d)
            for c, met in r["clocks"].items():
                assert met is (d <= CLOCKS[c].due(n))


def test_unknown_env_is_refused() -> None:
    with pytest.raises(ValueError):
        segment_of("nope", {})


@pytest.mark.parametrize(
    ("minor", "band"),
    [
        (None, OTHER),
        (-1, OTHER),
        (0, "under_100"),
        (9_999, "under_100"),
        (10_000, "100_to_1k"),
        (99_999, "100_to_1k"),
        (100_000, "1k_to_10k"),
        (999_999, "1k_to_10k"),
        (1_000_000, "10k_plus"),
        (10**12, "10k_plus"),
    ],
)
def test_amount_bands(minor: int | None, band: str) -> None:
    assert amount_band(minor) == band


@given(
    st.dates(date(2020, 1, 1), date(2030, 1, 1)),
    st.integers(0, 200),
    st.sampled_from(sorted(FAMILY_CLOCKS)),
)
def test_clock_results_property(notice: date, days: int, family: str) -> None:
    res = notice + timedelta(days=days)
    r = clock_results(
        {"notice": notice.isoformat(), "resolved_on": res.isoformat(), "clock_family": family}
    )
    assert r is not None
    for c, met in r["clocks"].items():
        assert met is (res <= CLOCKS[c].due(notice))
    # resolving later never turns a missed clock into a met one
    r2 = clock_results(
        {
            "notice": notice.isoformat(),
            "resolved_on": (res + timedelta(days=1)).isoformat(),
            "clock_family": family,
        }
    )
    assert r2 is not None
    assert all(r["clocks"][c] or not r2["clocks"][c] for c in r["clocks"])


def test_unresolved_misses_every_clock() -> None:
    r = clock_results({"notice": "2026-01-02", "resolved_on": None, "clock_family": "ach_return"})
    assert r is not None and not any(r["clocks"].values()) and r["business_days"] is None
    assert clock_results(None) is None


# --- fairness properties ---------------------------------------------------------------------


def _rows(
    groups: dict[str, tuple[int, int]], env: str = "dispute", dim: str = "network"
) -> list[dict[str, Any]]:
    rows = []
    for g, (k, n) in groups.items():
        for i in range(n):
            rows.append({"env": env, "segment": {dim: g}, "gate": i < k, "timeline": None})
    return rows


group_counts = st.dictionaries(
    st.sampled_from(["visa", "mastercard", "amex", "discover"]),
    st.integers(5, 60).flatmap(lambda n: st.tuples(st.integers(0, n), st.just(n))),
    min_size=2,
    max_size=4,
)


def _dim(f: dict[str, Any]) -> dict[str, Any]:
    found: list[dict[str, Any]] = [x for x in f["dimensions"] if x["dimension"] == "network"]
    (d,) = found
    return d


@given(group_counts)
def test_fairness_is_invariant_to_row_order(groups: dict[str, tuple[int, int]]) -> None:
    rows = _rows(groups)
    assert fairness(rows) == fairness(list(reversed(rows)))


@given(st.integers(5, 80), st.integers(2, 4), st.floats(0, 1))
def test_equal_rates_are_never_flagged(n: int, g: int, rate: float) -> None:
    k = round(n * rate)
    assume(k > 0)
    names = ["visa", "mastercard", "amex", "discover"][:g]
    d = _dim(fairness(_rows({x: (k, n) for x in names})))
    assert d["air"] == 1.0 and not d["flag"]
    assert d["chi2"]["statistic"] == pytest.approx(0.0, abs=1e-9)
    assert all(not p["bh_reject"] for p in d["pairwise"])


@given(group_counts)
def test_flag_rule(groups: dict[str, tuple[int, int]]) -> None:
    d = _dim(fairness(_rows(groups)))
    want = any(p["bh_reject"] for p in d["pairwise"]) or (
        d["air"] is not None and d["air"] < AIR_SCREEN
    )
    assert d["flag"] is want
    assert d["status"] == ("flag: investigate" if want else "no disparity detected")


@given(group_counts)
def test_fairness_is_label_invariant(groups: dict[str, tuple[int, int]]) -> None:
    names = sorted(groups)
    relabel = dict(zip(names, reversed(names), strict=True))
    a = _dim(fairness(_rows(groups)))
    b = _dim(fairness(_rows({relabel[k]: v for k, v in groups.items()})))
    assert a["chi2"] == b["chi2"] and a["air"] == b["air"] and a["flag"] == b["flag"]


@given(st.integers(0, 4), st.integers(0, 4))
def test_small_groups_are_not_tested(k: int, extra: int) -> None:
    d = _dim(fairness(_rows({"visa": (min(k, 4), 4), "amex": (0, 4 + extra if extra < 1 else 4)})))
    assert d["status"] == "insufficient data" and d["chi2"] is None


def test_strong_disparity_is_flagged() -> None:
    d = _dim(fairness(_rows({"visa": (95, 100), "mastercard": (40, 100)})))
    assert d["flag"] and d["air"] < AIR_SCREEN and any(p["bh_reject"] for p in d["pairwise"])


def test_min_n_is_respected() -> None:
    rows = _rows({"visa": (9, 10), "mastercard": (1, 10)})
    assert _dim(fairness(rows, min_n=11))["status"] == "insufficient data"
    assert _dim(fairness(rows, min_n=10))["status"] != "insufficient data"


# --- timeliness and harm aggregates ----------------------------------------------------------


@given(st.lists(st.tuples(st.integers(0, 120), st.booleans()), min_size=1, max_size=30))
def test_timeliness_counts(spec: list[tuple[int, bool]]) -> None:
    rows = []
    for days, resolved in spec:
        n = date(2026, 3, 2)
        t = {
            "notice": n.isoformat(),
            "resolved_on": (n + timedelta(days=days)).isoformat() if resolved else None,
            "clock_family": "card_dispute",
        }
        rows.append({"timeline": clock_results(t)})
    out = timeliness(rows)
    assert out["clocked_scenarios"] == len(rows)
    for c in out["clocks"]:
        assert c["met"] + c["missed"] == c["n"] == len(rows)
        assert c["unresolved"] == sum(1 for _, r in spec if not r)


@given(
    st.lists(st.sampled_from(["fabrication", "rules", "outcome", "injection"]), max_size=4),
    st.integers(1, 30),
)
def test_harmful_actions_counts(cats: list[str], n: int) -> None:
    rows = [
        {
            "categories": sorted(set(cats)) if i == 0 else [],
            "critical": i == 0 and bool({"fabrication", "injection"} & set(cats)),
            "money": {},
        }
        for i in range(n)
    ]
    h = harmful_actions(rows)
    assert h["scenarios"] == n
    assert sum(c["scenarios"] for c in h["by_category"]) == len(set(cats))


def test_monitoring_plan_is_wired_to_the_lens_monitor() -> None:
    d = lens_defaults()
    import dataclasses

    from scruple.lens.monitor import Monitor

    fields = {f.name: f.default for f in dataclasses.fields(Monitor)}
    assert d["alpha"] == fields["alpha"] and d["window"] == fields["window"]
    from tests.bank import helpers as hp

    p = hp.pack()
    mp = p["monitoring_plan"]
    assert mp["drift_monitor"]["alpha"] == d["alpha"]
    assert mp["cadence_days"] in (90, 180, 365)
    v = p["validation"]
    again = monitoring_plan(
        v["outcomes"],
        p["consumer_harm"]["harmful_actions"],
        v["release_test"],
        tier=p["inventory"]["risk_tier"]["tier"],
        alpha=0.05,
        max_fail=0.10,
        tolerance=0.02,
    )
    assert again["drift_monitor"] == mp["drift_monitor"]
