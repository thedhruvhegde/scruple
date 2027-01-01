"""Lease sizes, which path a payment takes, and the experiments behind both."""

from __future__ import annotations

import json
import math
import runpy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.leases import costs, million, model_check, sizing
from scruple.leases.model_check import CLONED, LIFE, ROLLING, RULES, Setup, search
from scruple.pay import Intent, Line, Mandate, MemoryStore, PayError, Signer, Term
from scruple.pay.lease import Lease, LeaseAuthority
from scruple.pay.lease_holder import LocalSpender, Ticket
from scruple.pay.lease_plan import lease_size, path_for

PLAN: dict[str, Any] = dict(
    rate_per_s=1_000, amount=10, refill_s=0.01, grant_cost=50, exposure_cost_per_s=0.01
)
API = Intent("p", "buyer", "m1", 1, "USD", "api.example", "0xabc", "stablecoin")


# --- size ---------------------------------------------------------------------------------


def test_the_size_is_where_the_two_costs_meet() -> None:
    size = lease_size(**PLAN)
    assert size.limit == math.ceil(math.sqrt(2 * 50 * 1_000 * 10 / 0.01)) == 10_000
    # Poisson(10) passes 21 with chance 0.0007 and 20 with chance 0.0016; plus one payment
    assert size.refill_at == 220


def test_more_to_lose_means_a_smaller_lease_but_never_less_than_a_refill_needs() -> None:
    sizes = [lease_size(**PLAN | {"exposure_cost_per_s": h}) for h in (0.001, 0.1, 10, 1_000)]
    assert [s.limit for s in sizes] == sorted((s.limit for s in sizes), reverse=True)
    assert sizes[-1].limit == sizes[-1].refill_at == 220


def test_uneven_payments_need_an_earlier_refill() -> None:
    assert lease_size(**PLAN, variability=20).refill_at > 2 * lease_size(**PLAN).refill_at


def test_a_size_converts_to_what_grant_takes() -> None:
    size = lease_size(**PLAN)
    assert (size.limit_minor(), size.limit_minor(2), size.limit_minor(6)) == (10_000, 100, 1)


@pytest.mark.parametrize(
    "wrong",
    [{"rate_per_s": 0}, {"amount": -1}, {"miss": 0}, {"refill_s": -1}, {"variability": 0.5},
     {"exposure_cost_per_s": math.nan}, {"rate_per_s": math.inf}, {"refill_s": math.inf},
     {"variability": math.nan}],
)  # fmt: skip
def test_a_plan_from_nonsense_is_refused(wrong: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="above 0"):
        lease_size(**PLAN | wrong)


@given(mean=st.floats(0, 200), miss=st.floats(1e-6, 0.5))
@settings(max_examples=60, deadline=None)
def test_the_refill_point_is_the_smallest_that_is_rarely_passed(mean: float, miss: float) -> None:
    def above(n: int) -> float:
        below = (math.exp(k * math.log(mean) - mean - math.lgamma(k + 1)) for k in range(n + 1))
        return 1 - math.fsum(below) if mean else 0.0

    size = lease_size(**PLAN | {"amount": 1, "rate_per_s": 1_000, "refill_s": mean / 1_000},
                      miss=miss)  # fmt: skip
    n = size.refill_at - 1
    assert above(n) <= miss * (1 + 1e-6)
    assert n == 0 or above(n - 1) > miss * (1 - 1e-6)


def test_the_simulation_follows_the_same_refill_rule_as_the_real_spender() -> None:
    at, amounts, _ = sizing.payments("uneven", 400, 1_000.0, 100, 7)
    g, refill_at, now = 1_500, 700, 1_000
    authority, holder = Signer(), Signer()
    clerk = LeaseAuthority(MemoryStore(), OWNER.get, authority, facts=[Vendors()], now=lambda: now)
    first = clerk.grant("m1", holder_key=holder.public, payees={"api.example": "0xabc"},
                        limit_minor=g, per_payment=g)  # fmt: skip
    grants = []

    class Count:
        close, live = clerk.close, clerk.live

        def renew(self, lease: Lease) -> Lease:
            grants.append(lease)
            return clerk.renew(lease)

    s = LocalSpender(first, holder, authority_key=authority.public, source=Count(),
                     refill_at=refill_at, now=lambda: now)  # fmt: skip
    yes = 0
    for n, a in enumerate(amounts.tolist()):
        yes += isinstance(s.spend("api.example", a, f"p{n}"), Ticket)
        s.tick()
    ran = sizing.run(at.tolist(), amounts.tolist(), g, refill_at, 0.0, 1.0, 1.0)
    assert (ran.grants, ran.refused) == (1 + len(grants), 400 - yes)


@pytest.mark.parametrize("kind", ["even", "uneven", "bursts"])
def test_the_formula_is_close_to_the_best_size_tried(kind: sizing.Kind) -> None:
    r = sizing.trial(kind, 1_000.0, 0.01, 100.0, 40_000)
    assert r["worse_than_best_on_grid"] < 0.05
    assert r["cost"] == pytest.approx(r["cost_predicted"], rel=0.05)


def test_the_size_report_has_every_setting(capsys: pytest.CaptureFixture[str]) -> None:
    r = sizing.report(1_000)
    assert len(r["rows"]) == 24 == len(capsys.readouterr().out.splitlines())


# --- path ---------------------------------------------------------------------------------


OWNER = {"m1": Mandate("m1", "acme", "buyer", "USD", 10**6, 10**8, 0, 10**12)}


class Vendors:
    def terms(self, _: Intent) -> tuple[Term, ...]:
        return (Term("payee", "is", "api.example", "record"),
                Term("account", "is", "0xabc", "record"))  # fmt: skip


def granted(scale: int = 2, **more: Any) -> tuple[Lease, Signer, Signer]:
    authority, holder = Signer(), Signer()
    clerk = LeaseAuthority(
        MemoryStore(), OWNER.get, authority, facts=[Vendors()], now=lambda: 1_000
    )
    asked: dict[str, Any] = dict(payees={"api.example": "0xabc"}, limit_minor=100,
                                 per_payment=500, scale=scale)  # fmt: skip
    return clerk.grant("m1", holder_key=holder.public, **asked | more), authority, holder


def test_each_kind_of_payment_gets_the_path_we_recommend() -> None:
    paths = {k.name: path_for(k.intent, costs.LEASE).path for k in costs.KINDS}
    assert paths == {
        "metered API call": "lease", "card authorisation": "local",
        "instant transfer": "remote", "batch ACH": "remote", "agent checkout": "remote",
    }  # fmt: skip


def test_without_a_lease_a_payment_that_cannot_be_undone_is_checked_remotely() -> None:
    assert path_for(API).path == "remote"
    assert path_for(replace(API, rail="card", account=None)).path == "local"
    assert path_for(replace(API, rail="card", plan="monthly")).path == "remote"
    for unknown in ("pix", "zelle", "sepa_instant", "wallet", ""):
        assert path_for(replace(API, rail=unknown)).path == "remote"


CHANGES: list[dict[str, Any]] = [
    {}, {"purpose": "weather"}, {"amount_minor": 5}, {"amount_minor": 6}, {"amount_minor": 0},
    {"payee": "other"}, {"account": "0xbad"}, {"account": None}, {"currency": "EUR"},
    {"rail": "ach"}, {"agent": "thief"}, {"mandate": "m2"}, {"reference": "INV-1"},
    {"lines": (Line("x"),)}, {"plan": "monthly"}, {"extras": ("tip",)}, {"category": "5734"},
    {"facts": {"note": "x"}}, {"scale": 2}, {"scale": 6}, {"method": "card-1"},
]  # fmt: skip


@pytest.mark.parametrize("change", CHANGES, ids=str)
def test_covers_agrees_with_what_the_holder_would_approve(change: dict[str, Any]) -> None:
    lease, authority, holder = granted()
    s = LocalSpender(lease, holder, authority_key=authority.public, now=lambda: 1_000)
    i = replace(API, **change)
    assert lease.covers(i) is isinstance(s.spend_intent(i), Ticket)


def test_the_cost_report_covers_every_kind_and_never_shows_a_cost_as_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake(case: str, where: Path, n: int) -> dict[str, Any]:
        us = {"p50": 5.0, "p99": 50.0, "p99.9": 90.0, "max": 100.0}
        return {"what": case, "rate": 1, "n": n, "service_us": us,
                "from_schedule_us": us | {"p99": 2_000.0},
                "load_before": 0, "load_after": 0}  # fmt: skip

    monkeypatch.setattr(costs, "measure", fake)
    result = costs.report()
    costs.show(result)
    metered = result["rows"][0]["check"]
    assert metered["lease"]["share_of_time_p50"] == pytest.approx(0.005)
    assert metered["lease"]["share_of_time_p99"] == pytest.approx(2)  # with the waiting
    assert metered["remote"]["share_of_time_p50"] == pytest.approx(20.005)  # with the network
    printed = capsys.readouterr().out
    assert all(k.name in printed for k in costs.KINDS) and " 0%" not in printed
    assert costs.share(0.0000000123) == "0.0000012%"


# --- model check --------------------------------------------------------------------------

SMALL = Setup(budget=2, sizes=(2,), leases=2)


@pytest.mark.parametrize("c", [Setup(budget=3), Setup(budget=2, period=2)], ids=["life", "rolling"])
def test_no_reachable_state_passes_the_budget(c: Setup) -> None:
    f = search(c)
    assert f.complete and not f.broken and f.most == 0 and f.states > 1_000


@pytest.mark.parametrize("rule", [r for r in RULES if r != "close_once"])
def test_every_rule_is_needed(rule: str) -> None:
    c = replace(SMALL, period=3) if rule.startswith("window") else SMALL
    f = search(replace(c, off=frozenset({rule})))
    assert "moved, and the budget is 2" in f.broken and len(f.run) >= 3


def test_copies_reach_their_bound_and_never_pass_it() -> None:
    f = search(replace(CLONED, sizes=(2,), leases=1))
    assert f.complete and not f.broken and f.most == 2


@pytest.mark.slow
def test_the_larger_models_hold() -> None:
    for c in (LIFE, ROLLING):
        f = search(c)
        assert f.complete and not f.broken


def test_the_report_prints_the_run_that_breaks_the_promise(
    capsys: pytest.CaptureFixture[str],
) -> None:
    f = model_check.show("no waiting", replace(SMALL, off=frozenset({"reclaim_waits"})))
    printed = capsys.readouterr().out
    assert f["run"][0] in printed and f["broken"] in printed


# --- a million payments, a few at a time ---------------------------------------------------


def test_worlds_where_everything_goes_wrong_keep_the_bounds() -> None:
    worlds = [million.play(seed, 1_000) for seed in range(12)]
    assert [x for w in worlds for x in w.broken] == []
    assert sum(w.tally["approved"] for w in worlds) > 2_000


def test_a_world_is_the_same_every_time() -> None:
    a, b = million.play(3, 600), million.play(3, 600)
    assert (a.tally, a.use, a.ever) == (b.tally, b.use, b.ever)


class TooGenerous(LeaseAuthority):
    """Settles a lost lease at nothing, without waiting."""

    def reclaim(self, lease: Lease, charged_minor: int | None = None) -> int:
        self.store.commit(lease.id, 0)
        return lease.limit_minor


class TooEarly(LeaseAuthority):
    """Dates a settled lease now, and forgets the charges still on their way."""

    def _settle(self, lease: Lease, used: int, said: tuple[int, int, str] | None = None) -> int:
        rail_ms, self.rail_ms = self.rail_ms, 0
        try:
            return super()._settle(lease, used, said)
        finally:
            self.rail_ms = rail_ms


class Deaf(LeaseAuthority):
    """Does not tell a holder that the mandate is revoked."""

    def live(self, lease: Lease) -> bool:
        return True


@pytest.mark.parametrize(("broken", "seed"), [(TooGenerous, 0), (TooEarly, 125), (Deaf, 0)])
def test_the_harness_notices_a_broken_authority(broken: type[LeaseAuthority], seed: int) -> None:
    """`TooEarly` shows in about one world in forty, so its search starts near one."""
    assert any(million.play(seed + n, 2_500, broken).broken for n in range(60))


@pytest.mark.filterwarnings("ignore:.*found in sys.modules:RuntimeWarning")
@pytest.mark.parametrize("script", [model_check, sizing, costs])
def test_asking_for_help_runs_nothing(
    script: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["x", "--help"])
    with pytest.raises(SystemExit):
        runpy.run_module(script.__name__, run_name="__main__")
    assert "usage" in capsys.readouterr().out


def test_the_run_goes_on_from_where_it_stopped(tmp_path: Path) -> None:
    go = ["--approved", "300", "--seconds", "0.0001"]
    while (
        not (done := tmp_path / "million.json").exists() or not json.loads(done.read_text())["done"]
    ):
        assert million.main(go, tmp_path) == 0
    r = json.loads(done.read_text())
    assert r["tally"]["approved"] >= 300 and r["broken"] == [] and r["worlds"] >= 1


def test_a_late_charge_never_shares_a_period_with_the_next_lease() -> None:
    """Found by the model check. 100 is approved at 0 s and reaches the rail 29 s later. At
    60.001 s it is still in the last 60 s of money moved, so no room may be given back."""
    now = [1_000_000]
    m = replace(OWNER["m1"], total_minor=100, per_payment_minor=100, period_ms=60_000)
    authority, holder = Signer(), Signer()
    clerk = LeaseAuthority(
        MemoryStore(),
        {"m1": m}.get,
        authority,
        facts=[Vendors()],
        now=lambda: now[0],
        rail_ms=30_000,
    )

    def grant() -> Lease:
        return clerk.grant("m1", holder_key=holder.public, payees={"api.example": "0xabc"},
                           limit_minor=100, per_payment=100)  # fmt: skip

    s = LocalSpender(
        grant(), holder, authority_key=authority.public, source=clerk, now=lambda: now[0]
    )
    assert isinstance(s.spend("api.example", 100, "a"), Ticket)
    s.close()
    now[0] += 60_001
    with pytest.raises(PayError, match="does not have room"):
        grant()
    now[0] += 30_000
    assert grant().limit_minor == 100
