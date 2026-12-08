"""The price catalogue, Guard tier maths, `scrumple billing catalog sync` (dry run,
apply, idempotence, drift) and the fixed-fee offer command. Stripe is an in-memory fake
(tests/stripe_selfserve_fake.py); no network."""

from __future__ import annotations

import argparse
import json
from decimal import Decimal
from typing import Any

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from scruple.billing import catalog as cat
from scruple.billing.cli import cmd_catalog_sync, cmd_offer_invoice
from scruple.billing.offers import invoice_offer
from scruple.billing.stripe import BillingError, StripeBillingClient, encode_form
from scruple.billing.sync import sync_catalog
from scruple.ci.plans import Plan
from scruple.cli.main import main
from scruple.guard.kit.plans import DEVELOPER
from tests.stripe_selfserve_fake import KEY, FakeStripe


def client(fake: FakeStripe) -> StripeBillingClient:
    return StripeBillingClient(KEY, transport=fake.transport())


# --- Guard tier maths -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("checks", "cents"),
    [
        (0, Decimal(0)),
        (1, Decimal(0)),
        (10_000, Decimal(0)),
        (10_001, Decimal(1)),
        (10_100, Decimal(100)),
        (999_999, Decimal(989_999)),
        (1_000_000, Decimal(990_000)),
        (1_000_001, Decimal("990000.5")),
        (1_000_002, Decimal(990_001)),
        (2_000_000, Decimal(1_490_000)),
        (10_000_000, Decimal(990_000) + Decimal(9_000_000) / 2),
    ],
)
def test_guard_graduated_tiers(checks: int, cents: Decimal) -> None:
    assert cat.guard_charge_cents(checks) == cents


def test_guard_dollars_round_half_up() -> None:
    assert cat.guard_charge_usd(1_000_000) == Decimal("9900.00")
    assert cat.guard_charge_usd(1_000_001) == Decimal("9900.01")  # 990000.5 cents
    assert cat.guard_charge_usd(2_000_000) == Decimal("14900.00")


@given(st.integers(min_value=0, max_value=50_000_000))
def test_guard_charge_matches_a_per_check_sum(checks: int) -> None:
    # Closed form of "each check priced by the tier it falls in".
    paid1 = max(0, min(checks, 1_000_000) - 10_000)
    paid2 = max(0, checks - 1_000_000)
    assert cat.guard_charge_cents(checks) == paid1 + Decimal("0.5") * paid2


@given(st.integers(min_value=0, max_value=5_000_000))
def test_guard_charge_is_monotone_and_marginal_rate_never_rises(checks: int) -> None:
    a, b, c = (cat.guard_charge_cents(checks + i) for i in range(3))
    assert a <= b <= c
    # Past the free allowance the marginal rate only falls (volume tier). At the free
    # boundary it rises from 0 to the first paid rate, by design.
    free = cat.GUARD_TIERS[0].up_to
    assert free is not None
    if checks >= free:
        assert c - b <= b - a


def test_guard_tiers_agree_with_the_guard_kit_plan() -> None:
    assert cat.GUARD_TIERS[0].up_to == DEVELOPER.free_checks_per_month == 10_000
    assert cat.GUARD_TIERS[1].unit_cents == DEVELOPER.price_per_check_usd * 100
    # Below the volume tier, the kit's own estimate and the catalogue agree.
    for n in (0, 10_000, 12_345, 1_000_000):
        assert cat.guard_charge_usd(n) == DEVELOPER.estimate_usd(n)
    with pytest.raises(ValueError):
        cat.guard_charge_cents(-1)


def test_catalogue_is_consistent() -> None:
    assert cat.PLAN_SPECS[Plan.STARTUP].monthly_usd == 2_000
    assert cat.PLAN_SPECS[Plan.GROWTH].monthly_usd == 6_000
    for spec in cat.PLAN_SPECS.values():
        base = cat.PRICE_BY_KEY[spec.base_price]
        assert base.unit_amount == spec.monthly_usd * 100 and not base.metered
        for key in spec.metered_prices:
            assert cat.PRICE_BY_KEY[key].metered
        # One billing interval per subscription.
        assert {cat.PRICE_BY_KEY[k].interval for k in (spec.base_price, *spec.metered_prices)} == {
            "month"
        }
    product_ids = {p.id for p in cat.PRODUCTS}
    assert len(product_ids) == len(cat.PRODUCTS)
    assert {p.product for p in cat.PRICES} <= product_ids
    assert {o.product for o in cat.OFFERS.values()} <= product_ids
    assert {m.event_name for m in cat.METERS} >= {p.meter for p in cat.PRICES if p.meter}
    coupon = cat.DESIGN_PARTNER_COUPON
    assert (coupon.percent_off, coupon.duration_in_months) == (Decimal(50), 6)
    assert set(coupon.applies_to_products) <= product_ids
    assert (cat.OFFERS["audit"].min_usd, cat.OFFERS["audit"].max_usd) == (5_000, 15_000)
    assert (cat.OFFERS["redteam"].min_usd, cat.OFFERS["redteam"].max_usd) == (3_000, 10_000)
    sample = cat.OFFERS["environment-sample"]
    assert (sample.min_usd, sample.max_usd) == (10_000, 25_000)


def test_price_spec_refuses_ambiguous_prices() -> None:
    with pytest.raises(ValueError):
        cat.PriceSpec("k", "p", "n")
    with pytest.raises(ValueError):
        cat.PriceSpec("k", "p", "n", tiers=(cat.Tier(5, Decimal(1)),), meter="m")
    with pytest.raises(ValueError):
        cat.PriceSpec("k", "p", "n", tiers=(cat.Tier(None, Decimal(1)),))


def test_encode_form_is_stripe_bracket_notation() -> None:
    assert encode_form(
        {
            "a": 1,
            "b": True,
            "c": None,
            "d": {"x": "y", "z": [{"k": Decimal("0.5")}, "w"]},
            "e": ["p", "q"],
        }
    ) == [
        ("a", "1"),
        ("b", "true"),
        ("d[x]", "y"),
        ("d[z][0][k]", "0.5"),
        ("d[z][1]", "w"),
        ("e[0]", "p"),
        ("e[1]", "q"),
    ]


# --- catalog sync -----------------------------------------------------------------------


def test_dry_run_on_an_empty_account_plans_every_create_and_writes_nothing() -> None:
    fake = FakeStripe()
    with client(fake) as c:
        report = sync_catalog(c, dry_run=True)
    assert fake.writes() == []
    kinds = {(a.object, a.key): a.kind for a in report.actions}
    assert set(kinds.values()) == {"create"}
    assert ("meter", "scrumple_guard_checks") in kinds
    assert ("meter", "scrumple_ci_cases") in kinds
    assert ("price", "scrumple_guard_checks_metered") in kinds
    assert ("coupon", "scrumple-design-partner-50") in kinds
    assert len(report.actions) == len(cat.METERS) + len(cat.PRODUCTS) + len(cat.PRICES) + 1
    assert report.dry_run and not report.livemode


def test_sync_creates_everything_then_is_idempotent() -> None:
    fake = FakeStripe()
    with client(fake) as c:
        first = sync_catalog(c, dry_run=False)
        n_writes = len(fake.writes())
        again = sync_catalog(c, dry_run=False)
        dry = sync_catalog(c, dry_run=True)
    assert not first.conflicts and len(first.pending) == len(first.actions)
    assert len(fake.writes()) == n_writes, "a second sync must write nothing"
    assert {a.kind for a in again.actions} == {"ok"}
    assert {a.kind for a in dry.actions} == {"ok"}
    # What Stripe holds is what the catalogue says.
    guard = next(p for p in fake.prices.values() if p["lookup_key"] == cat.GUARD_PRICE.lookup_key)
    meter = next(m for m in fake.meters.values() if m["event_name"] == "scrumple_guard_checks")
    assert guard["recurring"] == {
        "interval": "month",
        "interval_count": 1,
        "meter": meter["id"],
        "trial_period_days": None,
        "usage_type": "metered",
    }
    assert guard["billing_scheme"] == "tiered" and guard["tiers_mode"] == "graduated"
    assert [(t["up_to"], t["unit_amount_decimal"]) for t in guard["tiers"]] == [
        (10_000, "0"),
        (1_000_000, "1"),
        (None, "0.5"),
    ]
    growth = next(p for p in fake.prices.values() if p["lookup_key"] == "scrumple_growth_monthly")
    assert growth["unit_amount"] == 600_000 and growth["product"] == "scrumple_growth"
    assert growth["metadata"]["commitment"] == "annual"
    assert meter["customer_mapping"] == {"event_payload_key": "stripe_customer_id", "type": "by_id"}
    coupon = fake.coupons["scrumple-design-partner-50"]
    assert coupon["percent_off"] == 50 and coupon["duration"] == "repeating"
    assert coupon["duration_in_months"] == 6
    created = [r for r in fake.requests if r.method == "POST" and r.url.path == "/v1/prices"]
    assert all(r.headers.get("idempotency-key", "").startswith("scrumple-sync-") for r in created)


def test_a_changed_amount_replaces_the_price_and_moves_the_lookup_key() -> None:
    fake = FakeStripe()
    with client(fake) as c:
        sync_catalog(c, dry_run=False)
        old = next(p for p in fake.prices.values() if p["lookup_key"] == "scrumple_startup_monthly")
        old["unit_amount"] = 150_000  # drifted (or the catalogue changed)
        plan = sync_catalog(c, dry_run=True)
        acts = {(a.object, a.key): a for a in plan.actions}
        a = acts[("price", "scrumple_startup_monthly")]
        assert a.kind == "replace" and "amount 150000 -> 200000" in a.changes
        assert fake.prices[old["id"]]["active"] is True  # dry run touched nothing
        sync_catalog(c, dry_run=False)
    assert old["active"] is False and old["lookup_key"] is None
    new = [p for p in fake.prices.values() if p["lookup_key"] == "scrumple_startup_monthly"]
    assert len(new) == 1 and new[0]["unit_amount"] == 200_000 and new[0]["active"]


def test_nickname_drift_is_an_update_and_product_drift_is_fixed() -> None:
    fake = FakeStripe()
    with client(fake) as c:
        sync_catalog(c, dry_run=False)
        p = next(p for p in fake.prices.values() if p["lookup_key"] == "scrumple_growth_monthly")
        p["nickname"] = "renamed"
        fake.products["scrumple_growth"]["active"] = False
        plan = sync_catalog(c, dry_run=False)
        acts = {(a.object, a.key): a for a in plan.actions}
        assert acts[("price", "scrumple_growth_monthly")].kind == "update"
        assert acts[("product", "scrumple_growth")].kind == "update"
        assert p["nickname"] == cat.GROWTH_PRICE.nickname
        assert fake.products["scrumple_growth"]["active"] is True
        assert {a.kind for a in sync_catalog(c, dry_run=True).actions} == {"ok"}


def test_a_different_coupon_or_meter_is_a_conflict_never_forced() -> None:
    fake = FakeStripe()
    with client(fake) as c:
        sync_catalog(c, dry_run=False)
        fake.coupons["scrumple-design-partner-50"]["percent_off"] = 40.0
        meter = next(iter(fake.meters.values()))
        meter["value_settings"] = {"event_payload_key": "qty"}
        n = len(fake.writes())
        report = sync_catalog(c, dry_run=False)
    assert {(a.object, a.kind) for a in report.conflicts} == {
        ("coupon", "conflict"),
        ("meter", "conflict"),
    }
    assert len(fake.writes()) == n


def _ns(**kw: Any) -> argparse.Namespace:
    base: dict[str, Any] = {"json": False, "allow_live": False, "dry_run": False}
    base.update(kw)
    return argparse.Namespace(**base)


def test_cli_catalog_sync_dry_run_prints_the_plan(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SCRUPLE_STRIPE_SECRET_KEY", KEY)
    fake = FakeStripe()
    assert cmd_catalog_sync(_ns(dry_run=True), fake.transport()) == 0
    out = capsys.readouterr().out
    assert "test mode: plan (dry run, nothing changed)" in out
    assert "create   price   scrumple_guard_checks_metered" in out
    assert fake.writes() == []
    assert cmd_catalog_sync(_ns(), fake.transport()) == 0
    capsys.readouterr()
    assert cmd_catalog_sync(_ns(dry_run=True, json=True), fake.transport()) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["dry_run"] is True and {a["kind"] for a in data["actions"]} == {"ok"}


def test_cli_catalog_sync_needs_a_test_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("SCRUPLE_STRIPE_SECRET_KEY", raising=False)
    assert cmd_catalog_sync(_ns(dry_run=True)) == 2
    assert "SCRUPLE_STRIPE_SECRET_KEY" in capsys.readouterr().err
    monkeypatch.setenv("SCRUPLE_STRIPE_SECRET_KEY", "sk_live_" + "a" * 20)
    assert cmd_catalog_sync(_ns(dry_run=True)) == 2
    err = capsys.readouterr().err
    assert "live" in err and "a" * 20 not in err


def test_cli_catalog_show_is_offline(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["billing", "catalog", "show", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [p["monthly_usd"] for p in data["plans"]] == [2_000, 6_000]
    assert data["guard_tiers"][-1] == {"up_to": None, "unit_cents": "0.5"}


def test_cli_sync_reports_transport_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SCRUPLE_STRIPE_SECRET_KEY", KEY)
    fake = FakeStripe()
    fake.fail_next = [500]
    assert cmd_catalog_sync(_ns(dry_run=True), fake.transport()) == 1
    assert "Stripe API 500" in capsys.readouterr().err


# --- fixed-fee offers --------------------------------------------------------------------


def test_offer_invoice_creates_item_invoice_and_finalizes_idempotently() -> None:
    fake = FakeStripe()
    with client(fake) as c:
        kw: dict[str, Any] = {
            "offer": "audit",
            "customer": "cus_Acme1",
            "amount_usd": 12_000,
            "reference": "Q-2026-014",
            "invoice": True,
            "finalize": True,
        }
        out = invoice_offer(c, **kw)
        again = invoice_offer(c, **kw)
    assert out.invoice_id and out.invoice_item_id and out.invoice_url
    assert (again.invoice_id, again.invoice_item_id) == (out.invoice_id, out.invoice_item_id)
    assert len(fake.invoice_items) == 1 and len(fake.invoices) == 1
    item = fake.invoice_items[0]
    assert item["amount"] == 1_200_000 and item["currency"] == "usd"
    assert item["_product"] == "scrumple_offer_audit" and item["invoice"] == out.invoice_id
    assert item["metadata"] == {"offer": "audit", "reference": "Q-2026-014"}
    assert fake.invoices[out.invoice_id]["status"] == "open"


@pytest.mark.parametrize(
    ("kw", "msg"),
    [
        ({"amount_usd": 4_999}, "outside"),
        ({"amount_usd": 15_001}, "outside"),
        ({"offer": "consulting"}, "unknown offer"),
        ({"customer": "acme"}, "cus_"),
        ({"reference": "bad ref"}, "reference"),
        ({"finalize": True}, "--invoice"),
    ],
)
def test_offer_invoice_refuses_bad_requests(kw: dict[str, Any], msg: str) -> None:
    args: dict[str, Any] = {
        "offer": "audit",
        "customer": "cus_Acme1",
        "amount_usd": 9_000,
        "reference": "Q-1",
    }
    args.update(kw)
    with pytest.raises(BillingError, match=msg):
        invoice_offer(None, dry_run=True, **args)


def test_cli_offer_invoice_dry_run_calls_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    def no_network(_: httpx.Request) -> httpx.Response:
        raise AssertionError("dry run called Stripe")

    args = _ns(
        dry_run=True,
        offer="redteam",
        customer="cus_Acme1",
        amount_usd=5_000,
        reference="Q-2",
        description=None,
        invoice=False,
        finalize=False,
    )
    assert cmd_offer_invoice(args, httpx.MockTransport(no_network)) == 0
    assert "would: create invoice item $5,000 on scrumple_offer_redteam" in capsys.readouterr().out
    args.amount_usd = 50_000
    assert cmd_offer_invoice(args) == 1
    assert "$3,000 and $10,000" in capsys.readouterr().err
