"""Monthly usage statements (`GET /v1/usage/statement`, `scrumple usage --statement`): the
Guard line is priced with the billing catalogue's graduated tiers, exactly as
`scruple.billing.catalog.guard_charge_usd` computes them; the plan fee comes from the
catalogue; CI cases and fixed-fee runs are shown unpriced."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal

import pytest

from scruple.accounts.models import UsageIn
from scruple.accounts.plans import Meter, PlanName
from scruple.accounts.service import AccountService
from scruple.accounts.statement import statement
from scruple.auth.keys import ScryptParams
from scruple.billing.catalog import (
    GUARD_FREE_CHECKS,
    GUARD_TIERS,
    GUARD_VOLUME_FROM,
    PLAN_SPECS,
    guard_charge_cents,
    guard_charge_usd,
)
from scruple.ci.plans import Plan
from scruple.clock import SteppingClock
from scruple.storage import SQLiteStorage
from tests.accounts._support import T0, Server


def _svc(plan: PlanName, checks: int, ci: int = 0) -> AccountService:
    svc = AccountService(SQLiteStorage(":memory:"), SteppingClock(T0), ScryptParams(n=1024))
    svc.create_account("acme", "ops", plan=plan)
    events = [
        UsageIn(meter=Meter.GUARD_CHECKS, quantity=checks, occurred_at=T0, idempotency_key="g")
    ]
    if ci:
        events.append(
            UsageIn(meter=Meter.CI_CASES, quantity=ci, occurred_at=T0, idempotency_key="c")
        )
    svc.ingest("acme", events)
    return svc


@pytest.mark.parametrize(
    ("checks", "usd"),
    [
        (0, "0.00"),
        (GUARD_FREE_CHECKS, "0.00"),  # the whole free tier
        (GUARD_FREE_CHECKS + 1, "0.01"),  # the first paid check
        (250_000, "2400.00"),
        (GUARD_VOLUME_FROM, "9900.00"),  # the docs: 1,000,000 checks cost $9,900
        (GUARD_VOLUME_FROM + 1, "9900.01"),  # 9,900 + half a cent, rounded half up
        (GUARD_VOLUME_FROM + 2, "9900.01"),
        (2_000_000, "14900.00"),  # the docs: 2,000,000 cost $14,900
    ],
)
def test_guard_tier_maths_matches_the_catalogue(checks: int, usd: str) -> None:
    st = statement(_svc(PlanName.GROWTH, checks), "acme", "2026-12")
    g = st.line(Meter.GUARD_CHECKS)
    assert g.priced and g.estimate_usd == Decimal(usd) == guard_charge_usd(checks)
    assert g.quantity == checks and g.included == GUARD_FREE_CHECKS
    assert g.overage == max(0, checks - GUARD_FREE_CHECKS)
    # Independent arithmetic over the tiers, unit by tier.
    cents = Decimal(0)
    floor = 0
    for t in GUARD_TIERS:
        top = checks if t.up_to is None else min(checks, t.up_to)
        cents += max(0, top - floor) * t.unit_cents
        floor = t.up_to or floor
    assert cents == guard_charge_cents(checks)
    base = Decimal(PLAN_SPECS[Plan.GROWTH].monthly_usd)
    assert st.base_fee_usd == base and st.total_estimate_usd == base + g.estimate_usd


def test_plans_fees_and_unpriced_lines() -> None:
    st = statement(_svc(PlanName.STARTUP, 20_000, ci=300_000), "acme", "2026-12")
    assert st.base_fee_usd == Decimal("2000.00") and st.currency == "usd"
    ci = st.line("ci_cases")
    assert (ci.quantity, ci.included, ci.overage, ci.priced, ci.estimate_usd) == (
        300_000,
        250_000,
        50_000,
        False,
        None,
    )
    assert "no overage list price" in ci.pricing
    assert not st.line("redteam_runs").priced and "fixed-fee" in st.line("audit_runs").pricing
    assert st.total_estimate_usd == Decimal("2100.00")
    free = statement(_svc(PlanName.FREE, 10_500), "acme", "2026-12")
    assert free.base_fee_usd == Decimal("0.00") and free.total_estimate_usd == Decimal("5.00")
    assert "not invoiced" in free.note
    ent = statement(_svc(PlanName.ENTERPRISE, 5_000_000), "acme", "2026-12")
    assert ent.base_fee_usd is None and ent.total_estimate_usd is None
    assert ent.line("guard_checks").estimate_usd is None
    assert ent.line("guard_checks").pricing == "by agreement"
    assert (
        statement(_svc(PlanName.GROWTH, 50), "acme", "2026-11").line("guard_checks").quantity == 0
    )


def test_statement_route_client_and_cli(
    server: Server, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import scruple.accounts.cli as cli

    secret = server.issue("acme", "growth")
    h = {"X-Scrumple-Key": secret}
    ev = [
        {
            "meter": "guard_checks",
            "quantity": 1_000_000,
            "occurred_at": (T0 - timedelta(hours=1)).isoformat(),
            "idempotency_key": "g-1",
        }
    ]
    assert server.http.post("/v1/usage", json={"events": ev}, headers=h).status_code == 200
    r = server.http.get("/v1/usage/statement", params={"month": "2026-12"}, headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total_estimate_usd"] == "15900.00" and body["base_fee_usd"] == "6000.00"
    assert server.http.get("/v1/usage/statement").status_code == 401
    assert (
        server.http.get("/v1/usage/statement", params={"month": "26-1"}, headers=h).status_code
        == 422
    )
    st = server.client().usage_statement(secret, "2026-12")
    assert st.line("guard_checks").estimate_usd == Decimal("9900.00")

    monkeypatch.setenv("SCRUMPLE_API_KEY", secret)
    monkeypatch.setattr(cli, "_client", lambda base, key: server.client())
    from scruple.cli.main import main

    assert main(["usage", "--statement", "--month", "2026-12"]) == 0
    out = capsys.readouterr().out
    assert "$15,900.00" in out and "guard_checks" in out and "graduated" in out
    assert main(["usage", "--statement", "--month", "2026-12", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["plan"] == "growth"
