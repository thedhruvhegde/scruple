"""The accounts side of Stripe billing (`scruple.accounts.billing_link`): Stripe plan
changes reach the account's plan (audited, ordered by event time), the customer id and
design-partner flag are stored per account, processed webhook events persist, and the
whole path works end to end through the app: key -> checkout -> signed webhooks ->
growth limits -> usage -> Stripe meter events -> cancellation -> free.

Stripe is the in-memory fake (tests/stripe_selfserve_fake.py); SQLite; no network."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from scruple.accounts.billing_link import (
    EVENT_BILLING_EVENT,
    EVENT_DESIGN_PARTNER_SET,
    BillingLink,
    SQLProcessedEvents,
    wire_billing,
)
from scruple.accounts.plans import GROWTH, PlanName
from scruple.accounts.service import EVENT_PLAN_SET, AccountService, UnknownAccountError
from scruple.api.app import create_app
from scruple.audit.log import AuditLog
from scruple.auth.authn import Authenticator
from scruple.auth.keys import ApiKeyService, ScryptParams
from scruple.auth.limits import Limits
from scruple.auth.ratelimit import Limit
from scruple.auth.rbac import Role, key_permissions
from scruple.billing.catalog import DESIGN_PARTNER_COUPON
from scruple.billing.outbox import METERED, MeteringWorker, UsageOutbox
from scruple.billing.ports import PlanChange
from scruple.billing.stripe import StripeBillingClient
from scruple.billing.sync import sync_catalog
from scruple.ci.plans import Plan
from scruple.clock import SteppingClock
from scruple.ingest.stripe.webhook import sign_header
from scruple.service import AgentGate
from scruple.settings import load_settings
from scruple.storage import ImmutableHistoryError, SQLiteStorage
from tests.stripe_selfserve_fake import KEY, FakeStripe, fixture

T0 = datetime(2026, 12, 8, 12, tzinfo=UTC)
FAST = ScryptParams(n=1024)
SECRET = "whsec_wire_test_0123456789"


@pytest.fixture
def db() -> Iterator[SQLiteStorage]:
    s = SQLiteStorage(":memory:")
    yield s
    s.close()


def _accounts(db: SQLiteStorage) -> AccountService:
    return AccountService(db, SteppingClock(T0), FAST)


def change(
    plan: Plan | None,
    status: str = "active",
    *,
    at: int = 0,
    eid: str = "evt_1",
    account: str = "acme",
    customer: str | None = "cus_Acme1",
) -> PlanChange:
    return PlanChange(
        account_id=account,
        plan=plan,
        status=status,  # type: ignore[arg-type]
        customer_id=customer,
        subscription_id="sub_Acme1",
        event_id=eid,
        event_type="customer.subscription.updated",
        occurred_at=T0 + timedelta(seconds=at),
        livemode=False,
    )


# --- PlanSink ---------------------------------------------------------------------------


def test_a_stripe_plan_change_sets_the_plan_and_is_audited(db: SQLiteStorage) -> None:
    accounts = _accounts(db)
    accounts.create_account("acme", "ops")
    link = BillingLink(accounts)
    link.apply(change(Plan.GROWTH, eid="evt_up"))
    acct = accounts.get_account("acme")
    assert acct is not None and acct.plan is PlanName.GROWTH
    b = link.get("acme")
    assert (b.stripe_customer_id, b.subscription_id, b.subscription_status) == (
        "cus_Acme1",
        "sub_Acme1",
        "active",
    )
    assert b.plan_event_id == "evt_up" and b.plan_event_at == T0
    entries = AuditLog(db.for_tenant("default"), SteppingClock(T0)).entries()
    plan_set = [e for e in entries if e.event_type == EVENT_PLAN_SET][-1]
    assert plan_set.actor == "stripe-webhook"
    assert plan_set.payload["event_id"] == "evt_up" and plan_set.payload["to"] == "growth"
    billed = [e for e in entries if e.event_type == EVENT_BILLING_EVENT]
    assert billed[-1].payload["plan_from"] == "free" and billed[-1].payload["plan_to"] == "growth"
    link.apply(change(Plan.GROWTH, eid="evt_up"))  # the same event redelivered: no-op
    assert len(AuditLog(db.for_tenant("default"), SteppingClock(T0)).entries()) == len(entries)


def test_out_of_order_events_never_regress_the_plan(db: SQLiteStorage) -> None:
    accounts = _accounts(db)
    accounts.create_account("acme", "ops")
    link = BillingLink(accounts)
    link.apply(change(Plan.GROWTH, at=10, eid="evt_a"))
    link.apply(change(Plan.FREE, "canceled", at=30, eid="evt_c"))
    link.apply(change(Plan.GROWTH, "active", at=20, eid="evt_b"))  # late, older
    acct = accounts.get_account("acme")
    assert acct is not None and acct.plan is PlanName.FREE
    b = link.get("acme")
    assert b.subscription_status == "canceled" and b.plan_event_id == "evt_c"
    # The same event again changes nothing (and appends nothing).
    n = len(AuditLog(db.for_tenant("default"), SteppingClock(T0)).entries())
    link.apply(change(Plan.GROWTH, "active", at=20, eid="evt_b"))
    assert len(AuditLog(db.for_tenant("default"), SteppingClock(T0)).entries()) == n


def test_a_status_only_event_keeps_the_plan_and_a_later_plan_event_still_applies(
    db: SQLiteStorage,
) -> None:
    accounts = _accounts(db)
    accounts.create_account("acme", "ops")
    link = BillingLink(accounts)
    link.apply(change(None, "active", at=50, eid="evt_inv"))  # invoice.paid first
    acct = accounts.get_account("acme")
    assert acct is not None and acct.plan is PlanName.FREE
    # The subscription event is older than the invoice, but it is the first plan event.
    link.apply(change(Plan.STARTUP, "active", at=40, eid="evt_sub"))
    acct = accounts.get_account("acme")
    assert acct is not None and acct.plan is PlanName.STARTUP
    assert link.get("acme").status_event_at == T0 + timedelta(seconds=50)
    link.apply(change(None, "past_due", at=60, eid="evt_fail"))
    b = link.get("acme")
    assert b.plan is PlanName.STARTUP and b.subscription_status == "past_due"


def test_an_unknown_account_is_acknowledged_and_changes_nothing(
    db: SQLiteStorage, caplog: pytest.LogCaptureFixture
) -> None:
    link = BillingLink(_accounts(db))
    link.apply(change(Plan.GROWTH, account="ghost"))  # does not raise
    assert "unknown account" in caplog.text
    with pytest.raises(UnknownAccountError):
        link.get("ghost")


# --- BillingAccounts ----------------------------------------------------------------------


def test_manage_customer_and_design_partner_coupon(db: SQLiteStorage) -> None:
    accounts = _accounts(db)
    accounts.create_account("acme", "ops", tenant="bank-a")
    link = BillingLink(accounts)
    assert link.can_manage("bank-a", "acme")
    assert not link.can_manage("bank-b", "acme") and not link.can_manage("bank-a", "ghost")
    assert link.customer_id("acme") is None
    coupon = DESIGN_PARTNER_COUPON.id
    assert not link.coupon_allowed("acme", coupon)
    with pytest.raises(UnknownAccountError):
        link.set_design_partner("acme", True, "ops-b", tenant="bank-b")
    assert link.set_design_partner("acme", True, "ops-a", tenant="bank-a").design_partner
    assert link.coupon_allowed("acme", coupon) and not link.coupon_allowed("acme", "other")
    link.set_design_partner("acme", True, "ops-a", tenant="bank-a")  # no change: not audited
    sets = [
        e
        for e in AuditLog(db.for_tenant("bank-a"), SteppingClock(T0)).entries()
        if e.event_type == EVENT_DESIGN_PARTNER_SET
    ]
    assert len(sets) == 1 and sets[0].payload == {"account_id": "acme", "design_partner": True}
    link.set_design_partner("acme", False, "ops-a", tenant="bank-a")
    assert not link.coupon_allowed("acme", coupon)
    link.apply(change(Plan.STARTUP))
    assert link.customer_id("acme") == "cus_Acme1"


def test_processed_events_survive_a_restart(db: SQLiteStorage) -> None:
    accounts = _accounts(db)
    first = SQLProcessedEvents(accounts)
    assert not first.seen("evt_1")
    first.mark("evt_1")
    first.mark("evt_1")  # idempotent
    again = SQLProcessedEvents(AccountService(db, SteppingClock(T0), FAST))
    assert again.seen("evt_1") and not again.seen("evt_2")


def test_rows_are_never_deleted(db: SQLiteStorage) -> None:
    accounts = _accounts(db)
    accounts.create_account("acme", "ops")
    link = BillingLink(accounts)
    link.set_design_partner("acme", True, "ops")
    SQLProcessedEvents(accounts).mark("evt_1")
    for sql in (
        "DELETE FROM account_billing",
        "DELETE FROM billing_webhook_events",
        "UPDATE billing_webhook_events SET processed_at='x'",
    ):
        with pytest.raises(ImmutableHistoryError, match=r"immutable|append-only"):
            db.unsafe_execute(sql)


def test_wiring_without_stripe_delivers_alerts_only(db: SQLiteStorage) -> None:
    accounts = _accounts(db)
    billing, link = wire_billing(load_settings(env={}), accounts)
    assert billing.plan_sink is link and billing.accounts is link
    assert isinstance(accounts.sink, MeteringWorker) and len(accounts.sink.jobs) == 1
    assert accounts.outbox_meters == frozenset()  # no Stripe: nothing is enqueued
    live = load_settings(env={"SCRUPLE_STRIPE_SECRET_KEY": "sk_live_" + "a" * 24})
    wire_billing(live, accounts)  # refused key: logged, Stripe reporting stays off
    assert isinstance(accounts.sink, MeteringWorker) and len(accounts.sink.jobs) == 1
    assert accounts.outbox_meters == frozenset()
    wire_billing(load_settings(env={"SCRUPLE_STRIPE_SECRET_KEY": KEY}), accounts)
    assert isinstance(accounts.sink, MeteringWorker) and len(accounts.sink.jobs) == 2
    assert accounts.outbox_meters == METERED
    accounts.sink.close()


# --- end to end ---------------------------------------------------------------------------


def _event(etype: str, obj: dict[str, Any], eid: str, created: int) -> bytes:
    ev = fixture("event", id=eid, type=etype, created=created, livemode=False, data={"object": obj})
    return json.dumps(ev).encode()


def _subscription(customer: str, lookup_key: str, status: str = "active") -> dict[str, Any]:
    sub = fixture(
        "subscription",
        id="sub_Acme1",
        customer=customer,
        status=status,
        metadata={"account_id": "acme", "plan": "growth"},
    )
    item = sub["items"]["data"][0]
    item["price"]["lookup_key"] = lookup_key
    sub["items"]["data"] = [item]
    return sub


class Stack:
    def __init__(self) -> None:
        self.db = SQLiteStorage(":memory:")
        self.fake = FakeStripe()
        with StripeBillingClient(KEY, transport=self.fake.transport()) as c:
            sync_catalog(c, dry_run=False)
        keys = ApiKeyService(self.db, params=FAST, permissions_for=key_permissions)
        _, tok = keys.create("ops", [], "local-admin", roles=[Role.RISK_ADMIN])
        self.admin = {"X-API-Key": tok.get_secret_value()}
        many = Limit(per_minute=1_000_000, burst=1_000_000)
        settings = load_settings(
            env={"SCRUPLE_STRIPE_SECRET_KEY": KEY, "SCRUPLE_STRIPE_WEBHOOK_SECRET": SECRET}
        )
        self.app = create_app(
            AgentGate(self.db),
            settings=settings,
            auth=Authenticator(keys),
            limits=Limits(default=many, anonymous=many, auth_failures=many),
            stripe_transport=self.fake.transport(),
        )
        self.http = TestClient(self.app)

    def webhook(self, body: bytes) -> dict[str, Any]:
        now = int(datetime.now(UTC).timestamp())
        r = self.http.post(
            "/v1/billing/webhook",
            content=body,
            headers={"Stripe-Signature": sign_header(SECRET, now, body)},
        )
        assert r.status_code == 200, r.text
        out: dict[str, Any] = r.json()
        return out

    def verify(self, secret: str) -> dict[str, Any]:
        r = self.http.post("/v1/keys/verify", json={"key": secret})
        assert r.status_code == 200, r.text
        out: dict[str, Any] = r.json()
        return out

    def sink(self) -> MeteringWorker:
        sink = self.app.state.accounts.sink
        assert isinstance(sink, MeteringWorker)
        return sink


@pytest.fixture
def stack() -> Iterator[Stack]:
    s = Stack()
    yield s
    s.sink().close()
    s.db.close()


def test_end_to_end_checkout_to_growth_to_stripe_meters_and_back_to_free(stack: Stack) -> None:
    s, c = stack, stack.http
    # 1. An account and its key (free plan).
    r = c.post("/v1/keys", json={"account": "acme"}, headers=s.admin)
    assert r.status_code == 201, r.text
    secret = r.json()["secret"]
    assert s.verify(secret)["plan"] == "free"

    # 2. Checkout for Growth: Stripe makes the customer and the session.
    body = {
        "plan": "growth",
        "account_id": "acme",
        "success_url": "https://app.example.com/ok",
        "cancel_url": "https://app.example.com/no",
    }
    r = c.post("/v1/billing/checkout", json=body, headers=s.admin)
    assert r.status_code == 200, r.text
    customer = r.json()["customer_id"]
    form = s.fake.sessions[-1]["_form"]
    assert form["metadata"] == {"account_id": "acme", "plan": "growth"}
    # Not a design partner: the coupon is refused until an admin sets the flag.
    r = c.post(
        "/v1/billing/checkout",
        json={**body, "coupon": DESIGN_PARTNER_COUPON.id},
        headers=s.admin,
    )
    assert r.status_code == 403
    r = c.post("/v1/accounts/acme/billing", json={"design_partner": True}, headers=s.admin)
    assert r.status_code == 200 and r.json()["design_partner"] is True
    r = c.post(
        "/v1/billing/checkout",
        json={**body, "coupon": DESIGN_PARTNER_COUPON.id},
        headers=s.admin,
    )
    assert r.status_code == 200 and r.json()["customer_id"] == customer

    # 3. Stripe's webhooks: the checkout completed, then the subscription was created.
    t = int(datetime.now(UTC).timestamp()) - 60
    session = fixture(
        "checkout.session",
        mode="subscription",
        status="complete",
        payment_status="paid",
        client_reference_id="acme",
        customer=customer,
        subscription="sub_Acme1",
        metadata={"account_id": "acme", "plan": "growth"},
    )
    out = s.webhook(_event("checkout.session.completed", session, "evt_e2e_1", t))
    assert out["handled"] and out["plan"] == "growth"
    sub = _subscription(customer, "scrumple_growth_monthly")
    out = s.webhook(_event("customer.subscription.created", sub, "evt_e2e_2", t + 1))
    assert out["handled"] and out["status"] == "active"
    again = s.webhook(_event("customer.subscription.created", sub, "evt_e2e_2", t + 1))
    assert again["duplicate"] is True

    # 4. The account is on Growth, and key verification reports Growth's limits.
    b = c.get("/v1/accounts/acme/billing", headers=s.admin).json()
    assert b["plan"] == "growth" and b["stripe_customer_id"] == customer
    assert b["subscription_status"] == "active" and b["design_partner"] is True
    v = s.verify(secret)
    assert v["plan"] == "growth"
    assert v["limits"]["ci_max_cases_per_run"] == GROWTH.ci_max_cases_per_run
    assert v["limits"]["ci_evidence_pack"] is True

    # 5. Usage ingested via /v1/usage reaches Stripe's meters for the stored customer.
    now = datetime.now(UTC).replace(microsecond=0)
    h = {"X-Scrumple-Key": secret}
    events = [
        {"meter": m, "quantity": q, "occurred_at": now.isoformat(), "idempotency_key": k}
        for m, q, k in (
            ("guard_checks", 40, "g-1"),
            ("guard_checks", 2, "g-2"),
            ("ci_cases", 1_200, "ci-1"),
            ("redteam_runs", 1, "rt-1"),
        )
    ]
    r = c.post("/v1/usage", json={"events": events}, headers=h)
    assert r.status_code == 200 and r.json() == {"accepted": 4, "duplicates": 0}
    r = c.post("/v1/usage", json={"events": events}, headers=h)  # a client retry
    assert r.json() == {"accepted": 0, "duplicates": 4}
    sink = s.sink()
    sink.run_once()  # what the background worker does after each ingest
    sent = sorted(
        (e["event_name"], e["payload"]["stripe_customer_id"], int(e["payload"]["value"]))
        for e in s.fake.meter_events.values()
    )
    assert sent == [
        ("scrumple_ci_cases", customer, 1_200),
        ("scrumple_guard_checks", customer, 42),
    ]
    outbox = UsageOutbox(s.app.state.accounts)
    rows = outbox.rows()
    assert sorted(r["idempotency_key"] for r in rows) == ["ci-1", "g-1", "g-2"]  # no rt-1
    assert {r["status"] for r in rows} == {"sent"}  # red-team runs are fixed fee: not metered
    hour = int(now.replace(minute=0, second=0).timestamp())
    assert all(hour <= e["timestamp"] <= int(now.timestamp()) for e in s.fake.meter_events.values())

    # 6. Cancelled: back to free; a late, older update does not bring Growth back.
    gone = _subscription(customer, "scrumple_growth_monthly", "canceled")
    out = s.webhook(_event("customer.subscription.deleted", gone, "evt_e2e_3", t + 3))
    assert out["plan"] == "free" and out["status"] == "canceled"
    s.webhook(_event("customer.subscription.updated", sub, "evt_e2e_late", t + 2))
    v = s.verify(secret)
    assert v["plan"] == "free"
    assert v["limits"]["ci_max_cases_per_run"] < GROWTH.ci_max_cases_per_run
    assert c.get("/v1/accounts/acme/billing", headers=s.admin).json()["subscription_status"] == (
        "canceled"
    )


def test_billing_link_routes_are_admin_only_and_tenant_scoped(stack: Stack) -> None:
    c = stack.http
    assert c.get("/v1/accounts/acme/billing", headers=stack.admin).status_code == 404
    assert c.post("/v1/keys", json={"account": "acme"}, headers=stack.admin).status_code == 201
    assert c.get("/v1/accounts/acme/billing").status_code == 401
    r = c.post("/v1/accounts/acme/billing", json={"design_partner": "yes"}, headers=stack.admin)
    assert r.status_code == 422
    r = c.post("/v1/accounts/Bad_Id/billing", json={"design_partner": True}, headers=stack.admin)
    assert r.status_code == 422
    out = c.get("/v1/accounts/acme/billing", headers=stack.admin).json()
    assert out["plan"] == "free" and out["design_partner"] is False
    assert out["stripe_customer_id"] is None
