"""Self-serve billing routes: POST /v1/billing/checkout, /portal and /webhook.

Real API keys (tenant-scoped principals), an in-memory Stripe built from Stripe's own
fixtures (tests/stripe_selfserve_fake.py), webhook events built from the vendored
`event`, `checkout.session`, `subscription` and `invoice` fixtures and signed with
Stripe's scheme. No network."""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from scruple.api.app import create_app
from scruple.api.strict import reject_unknown_inputs
from scruple.auth import guard_route
from scruple.auth.authn import Authenticator
from scruple.auth.deps import iter_routes
from scruple.auth.keys import ApiKeyService, ScryptParams
from scruple.auth.limits import Limits
from scruple.auth.middleware import AuthMiddleware
from scruple.auth.ratelimit import Limit
from scruple.auth.rbac import Role, key_permissions
from scruple.billing.api import BillingService, billing_router
from scruple.billing.ports import (
    MemoryPlanSink,
    MemoryProcessedEvents,
    PlanChange,
    TenantBillingAccounts,
)
from scruple.billing.stripe import StripeBillingClient
from scruple.billing.sync import sync_catalog
from scruple.billing.webhooks import HANDLED, BillingWebhookHandler, WebhookRejectedError
from scruple.ci.plans import Plan
from scruple.ingest.stripe.webhook import sign_header
from scruple.service import AgentGate
from scruple.settings import load_settings
from scruple.storage import SQLiteStorage
from tests.stripe_selfserve_fake import KEY, SPEC, FakeStripe, fixture

SECRET = "whsec_billing_test_0123456789"
OTHER = "whsec_somebody_else_9876543210"
T0 = 1_765_000_000
OK = "https://app.example.com/billing/done?session={CHECKOUT_SESSION_ID}"
BACK = "https://app.example.com/billing"


class FixedClock:
    def __init__(self, t: int) -> None:
        self.t = t

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.t, UTC)


@dataclass
class World:
    fake: FakeStripe
    sink: MemoryPlanSink
    clock: FixedClock
    admin: TestClient  # admin of tenant "acme" (a design partner)
    beta: TestClient  # admin of tenant "beta-co"
    reader: TestClient  # auditor of "acme": no admin permission
    anon: TestClient
    service: BillingService


def _app(service: BillingService, keys: ApiKeyService) -> FastAPI:
    many = Limit(per_minute=1_000_000, burst=1_000_000)
    app = FastAPI(dependencies=[Depends(guard_route), Depends(reject_unknown_inputs)])
    app.add_middleware(
        AuthMiddleware,
        authenticator=Authenticator(keys),
        limits=Limits(default=many, anonymous=many, auth_failures=many),
    )
    app.include_router(billing_router(service))
    return app


@pytest.fixture
def world() -> Iterator[World]:
    db = SQLiteStorage(":memory:")
    keys = ApiKeyService(db, params=ScryptParams(n=1024), permissions_for=key_permissions)
    fake = FakeStripe()
    with StripeBillingClient(KEY, transport=fake.transport()) as c:
        sync_catalog(c, dry_run=False)
    sink = MemoryPlanSink()
    clock = FixedClock(T0)
    service = BillingService(
        secret_key=KEY,
        webhook_secrets=[SECRET],
        plan_sink=sink,
        accounts=TenantBillingAccounts(design_partners={"acme"}),
        transport=fake.transport(),
        clock=clock,
    )
    app = _app(service, keys)

    def tc(subject: str, tenant: str, role: Role) -> TestClient:
        _, tok = keys.create(subject, [], "local-admin", tenant=tenant, roles=[role])
        return TestClient(app, headers={"X-API-Key": tok.get_secret_value()})

    yield World(
        fake,
        sink,
        clock,
        tc("ops-acme", "acme", Role.RISK_ADMIN),
        tc("ops-beta", "beta-co", Role.RISK_ADMIN),
        tc("aud-acme", "acme", Role.AUDITOR),
        TestClient(app),
        service,
    )
    db.close()


def checkout(c: TestClient, **over: Any) -> Any:
    body: dict[str, Any] = {
        "plan": "startup",
        "account_id": "acme",
        "success_url": OK,
        "cancel_url": BACK,
    }
    body.update(over)
    return c.post("/v1/billing/checkout", json=body)


# --- checkout -------------------------------------------------------------------------


def test_checkout_creates_a_subscription_session_with_the_metered_guard_price(
    world: World,
) -> None:
    r = checkout(world.admin, plan="growth")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["url"].startswith("https://checkout.stripe.com/")
    assert out["session_id"].startswith("cs_test_") and out["livemode"] is False
    (session,) = world.fake.sessions
    form = session["_form"]
    price = {p["lookup_key"]: p["id"] for p in world.fake.prices.values()}
    assert form["mode"] == "subscription"
    assert form["line_items"] == [
        {"price": price["scrumple_growth_monthly"], "quantity": "1"},
        {"price": price["scrumple_guard_checks_metered"]},  # metered: no quantity
    ]
    assert form["client_reference_id"] == "acme"
    assert form["metadata"] == {"account_id": "acme", "plan": "growth"}
    assert form["subscription_data"] == {"metadata": {"account_id": "acme", "plan": "growth"}}
    assert form["allow_promotion_codes"] == "true" and "discounts" not in form
    assert form["success_url"] == OK and form["cancel_url"] == BACK
    customer = world.fake.customers[out["customer_id"]]
    assert customer["metadata"] == {"scrumple_account_id": "acme"}


def test_a_second_checkout_reuses_the_accounts_customer(world: World) -> None:
    a = checkout(world.admin).json()
    b = checkout(world.admin, plan="growth").json()
    assert a["customer_id"] == b["customer_id"] and len(world.fake.customers) == 1
    assert a["session_id"] != b["session_id"]


def test_design_partner_coupon(world: World) -> None:
    r = checkout(world.admin, coupon="scrumple-design-partner-50")
    assert r.status_code == 200, r.text
    form = world.fake.sessions[-1]["_form"]
    assert form["discounts"] == [{"coupon": "scrumple-design-partner-50"}]
    assert "allow_promotion_codes" not in form  # Stripe refuses both together
    r = checkout(world.beta, account_id="beta-co", coupon="scrumple-design-partner-50")
    assert r.status_code == 403 and "coupon" in r.json()["detail"]
    r = checkout(world.admin, coupon="free-forever")
    assert r.status_code == 400 and "unknown coupon" in r.json()["detail"]
    assert len(world.fake.sessions) == 1


def test_checkout_is_for_admins_of_their_own_account(world: World) -> None:
    assert checkout(world.anon).status_code == 401
    r = checkout(world.reader)
    assert r.status_code == 403 and "admin" in r.json()["detail"]
    r = checkout(world.beta)  # beta-co's admin buying for acme
    assert r.status_code == 403 and "account" in r.json()["detail"]
    assert checkout(world.beta, account_id="beta-co").status_code == 200
    assert len(world.fake.sessions) == 1


@pytest.mark.parametrize(
    "over",
    [
        {"plan": "free"},
        {"plan": "enterprise"},
        {"account_id": "acme'] OR 1"},
        {"success_url": "x"},
        {"extra": 1},
        {"coupon": "a b"},
    ],
)
def test_checkout_input_is_validated(world: World, over: dict[str, Any]) -> None:
    assert checkout(world.admin, **over).status_code == 422
    assert world.fake.sessions == []


@pytest.mark.parametrize(
    "url",
    [
        "http://app.example.com/done",
        "javascript:alert(1)//x",
        "https://user:pw@app.example.com/",
        "ftp://app.example.com/x",
    ],
)
def test_redirect_urls_must_be_https(world: World, url: str) -> None:
    r = checkout(world.admin, success_url=url)
    assert r.status_code == 400, r.text
    assert world.fake.sessions == []


def test_localhost_http_is_allowed_for_test_mode(world: World) -> None:
    assert checkout(world.admin, success_url="http://localhost:3000/ok").status_code == 200


def test_unsynced_catalogue_and_stripe_failures_are_502_without_secrets(world: World) -> None:
    world.fake.prices.clear()
    r = checkout(world.admin)
    assert r.status_code == 502 and "catalog sync" in r.json()["detail"]
    world.service._prices = None
    world.service._client = None
    with StripeBillingClient(KEY, transport=world.fake.transport()) as c:
        sync_catalog(c, dry_run=False)
    world.fake.fail_next = [500]
    r = checkout(world.admin)
    assert r.status_code == 502 and KEY not in r.text and "api_error" in r.text


# --- portal ---------------------------------------------------------------------------


def test_portal_needs_a_customer_then_returns_a_session(world: World) -> None:
    body = {"account_id": "acme", "return_url": BACK}
    r = world.admin.post("/v1/billing/portal", json=body)
    assert r.status_code == 404 and "check out first" in r.json()["detail"]
    cus = checkout(world.admin).json()["customer_id"]
    r = world.admin.post("/v1/billing/portal", json=body)
    assert r.status_code == 200, r.text
    assert r.json() == {"url": "https://billing.stripe.com/p/session/test_fake", "customer_id": cus}
    assert world.fake.portal_sessions[-1]["return_url"] == BACK
    assert world.beta.post("/v1/billing/portal", json=body).status_code == 403
    assert world.reader.post("/v1/billing/portal", json=body).status_code == 403
    bad = {"account_id": "acme", "return_url": "http://evil.example.com/"}
    assert world.admin.post("/v1/billing/portal", json=bad).status_code == 400


def test_portal_uses_the_accounts_modules_customer_when_it_has_one(world: World) -> None:
    class Accounts(TenantBillingAccounts):
        def customer_id(self, account_id: str) -> str | None:
            return "cus_Stored123"

    world.service.accounts = Accounts()
    r = world.admin.post("/v1/billing/portal", json={"account_id": "acme", "return_url": BACK})
    assert r.status_code == 200 and r.json()["customer_id"] == "cus_Stored123"
    assert not any(q.url.path == "/v1/customers/search" for q in world.fake.requests)


# --- unconfigured -----------------------------------------------------------------------


def test_unconfigured_billing_answers_503(world: World) -> None:
    keys = ApiKeyService(
        SQLiteStorage(":memory:"), params=ScryptParams(n=1024), permissions_for=key_permissions
    )
    _, tok = keys.create("ops", [], "local-admin", tenant="acme", roles=[Role.RISK_ADMIN])
    c = TestClient(_app(BillingService(), keys), headers={"X-API-Key": tok.get_secret_value()})
    r = checkout(c)
    assert r.status_code == 503 and "SCRUPLE_STRIPE_SECRET_KEY" in r.json()["detail"]
    r = c.post("/v1/billing/portal", json={"account_id": "acme", "return_url": BACK})
    assert r.status_code == 503
    r = c.post("/v1/billing/webhook", content=b"{}", headers={"Stripe-Signature": "t=1,v1=00"})
    assert r.status_code == 503 and "SCRUPLE_STRIPE_WEBHOOK_SECRET" in r.json()["detail"]
    live = BillingService(secret_key="sk_live_" + "b" * 24, webhook_secrets=["not-a-secret"])
    c = TestClient(_app(live, keys), headers={"X-API-Key": tok.get_secret_value()})
    r = checkout(c)
    assert r.status_code == 503 and "live" in r.json()["detail"] and "b" * 24 not in r.text
    r = c.post("/v1/billing/webhook", content=b"{}")
    assert r.status_code == 503 and "whsec_" in r.json()["detail"]


def test_settings_read_the_keys_from_the_environment_only(tmp_path: Any) -> None:
    s = load_settings(
        env={
            "SCRUPLE_STRIPE_SECRET_KEY": KEY,
            "SCRUPLE_STRIPE_WEBHOOK_SECRET": f"{SECRET}, {OTHER}",
        }
    )
    svc = BillingService.from_settings(s)
    assert svc.webhooks is not None and svc.stripe()[0].livemode is False
    assert KEY not in repr(s) and SECRET not in repr(s)
    cfg = tmp_path / "s.toml"
    cfg.write_text(f'stripe_secret_key = "{KEY}"\n')
    with pytest.raises(ValueError, match="environment"):
        load_settings(config_file=cfg, env={})


def test_create_app_mounts_billing_and_answers_503_until_configured() -> None:
    gate = AgentGate(SQLiteStorage(":memory:"))
    app = create_app(
        gate, settings=load_settings(env={}), auth=Authenticator(dev_actor_header=True)
    )
    c = TestClient(app, headers={"X-Actor": "ops"})
    paths = {r.path for r in iter_routes(app)}
    assert {"/v1/billing/checkout", "/v1/billing/portal", "/v1/billing/webhook"} <= paths
    # Wired to the accounts: only an account the caller's tenant manages can be bought for.
    assert checkout(c, account_id="default").status_code == 403
    assert c.post("/v1/keys", json={"account": "default"}).status_code == 201
    assert checkout(c, account_id="default").status_code == 503
    assert c.post("/v1/billing/webhook", content=b"{}").status_code == 503
    # Configured through settings: the webhook verifies with that secret.
    s = load_settings(env={"SCRUPLE_STRIPE_WEBHOOK_SECRET": SECRET})
    app = create_app(gate, settings=s, auth=Authenticator(dev_actor_header=True))
    body = event("invoice.paid", invoice())
    now = int(datetime.now(UTC).timestamp())
    r = TestClient(app).post(
        "/v1/billing/webhook",
        content=body,
        headers={"Stripe-Signature": sign_header(SECRET, now, body)},
    )
    assert r.status_code == 200 and r.json()["handled"] is True


# --- webhooks -----------------------------------------------------------------------------


def event(
    etype: str,
    obj: dict[str, Any],
    *,
    eid: str = "evt_test_1",
    created: int = T0,
    live: bool = False,
) -> bytes:
    ev = fixture("event", id=eid, type=etype, created=created, livemode=live, data={"object": obj})
    return json.dumps(ev).encode()


def completed_session(plan: str = "startup", account: str = "acme") -> dict[str, Any]:
    return fixture(
        "checkout.session",
        mode="subscription",
        status="complete",
        payment_status="paid",
        client_reference_id=account,
        customer="cus_Acme1",
        subscription="sub_Acme1",
        metadata={"account_id": account, "plan": plan},
    )


def subscription(
    lookup_key: str = "scrumple_growth_monthly", status: str = "active"
) -> dict[str, Any]:
    sub = fixture(
        "subscription",
        id="sub_Acme1",
        customer="cus_Acme1",
        status=status,
        metadata={"account_id": "acme", "plan": "startup"},
    )
    items = copy.deepcopy(sub["items"])
    base = copy.deepcopy(items["data"][0])
    base["price"]["lookup_key"] = lookup_key
    guard = copy.deepcopy(items["data"][0])
    guard["price"]["lookup_key"] = "scrumple_guard_checks_metered"
    items["data"] = [guard, base]
    sub["items"] = items
    return sub


def invoice() -> dict[str, Any]:
    inv = fixture("invoice", customer="cus_Acme1", status="paid")
    inv["parent"] = {
        "type": "subscription_details",
        "quote_details": None,
        "subscription_details": {"subscription": "sub_Acme1", "metadata": {"account_id": "acme"}},
    }
    return inv


def post(world: World, body: bytes, *, secret: str = SECRET, t: int | None = None) -> Any:
    header = sign_header(secret, world.clock.t if t is None else t, body)
    return world.anon.post(
        "/v1/billing/webhook", content=body, headers={"Stripe-Signature": header}
    )


def test_handled_event_types_are_real_stripe_event_types() -> None:
    assert set(SPEC["event_types"]) == HANDLED


def test_checkout_completed_upgrades_the_account(world: World) -> None:
    r = post(world, event("checkout.session.completed", completed_session("growth")))
    assert r.status_code == 200, r.text
    assert r.json() == {
        "received": True,
        "event_id": "evt_test_1",
        "event_type": "checkout.session.completed",
        "duplicate": False,
        "handled": True,
        "account_id": "acme",
        "plan": "growth",
        "status": "active",
        "note": "",
    }
    change = world.sink.latest["acme"]
    assert change == PlanChange(
        account_id="acme",
        plan=Plan.GROWTH,
        status="active",
        customer_id="cus_Acme1",
        subscription_id="sub_Acme1",
        event_id="evt_test_1",
        event_type="checkout.session.completed",
        occurred_at=datetime.fromtimestamp(T0, UTC),
        livemode=False,
    )


@pytest.mark.parametrize(
    ("etype", "obj", "plan", "status"),
    [
        ("customer.subscription.created", subscription(), Plan.GROWTH, "active"),
        (
            "customer.subscription.updated",
            subscription("scrumple_startup_monthly"),
            Plan.STARTUP,
            "active",
        ),
        ("customer.subscription.updated", subscription(status="past_due"), Plan.GROWTH, "past_due"),
        ("customer.subscription.updated", subscription(status="unpaid"), Plan.FREE, "unpaid"),
        ("customer.subscription.deleted", subscription(status="canceled"), Plan.FREE, "canceled"),
    ],
)
def test_subscription_events_set_the_plan(
    world: World, etype: str, obj: dict[str, Any], plan: Plan, status: str
) -> None:
    r = post(world, event(etype, obj))
    assert r.status_code == 200 and r.json()["handled"], r.text
    change = world.sink.latest["acme"]
    assert (change.plan, change.status, change.subscription_id) == (plan, status, "sub_Acme1")


def test_invoice_events_change_status_and_keep_the_plan(world: World) -> None:
    post(world, event("checkout.session.completed", completed_session("startup"), eid="evt_a"))
    world.clock.t += 10
    r = post(world, event("invoice.payment_failed", invoice(), eid="evt_b", created=T0 + 10))
    assert r.json()["status"] == "past_due" and r.json()["plan"] is None
    assert (world.sink.latest["acme"].plan, world.sink.latest["acme"].status) == (
        Plan.STARTUP,
        "past_due",
    )
    world.clock.t += 10
    post(world, event("invoice.paid", invoice(), eid="evt_c", created=T0 + 20))
    assert world.sink.latest["acme"].status == "active"
    assert world.sink.latest["acme"].plan == Plan.STARTUP


def test_out_of_order_delivery_keeps_the_newest_state(world: World) -> None:
    post(
        world,
        event(
            "customer.subscription.deleted",
            subscription(status="canceled"),
            eid="evt_new",
            created=T0,
        ),
    )
    post(
        world,
        event("customer.subscription.created", subscription(), eid="evt_old", created=T0 - 100),
    )
    assert world.sink.latest["acme"].plan == Plan.FREE


def test_redelivery_is_acknowledged_once(world: World) -> None:
    body = event("checkout.session.completed", completed_session())
    first = post(world, body)
    world.clock.t += 5
    again = post(world, body)  # Stripe's retry, re-signed with a new timestamp
    assert first.json()["duplicate"] is False and again.json()["duplicate"] is True
    assert again.status_code == 200 and again.json()["handled"] is False
    assert len(world.sink.applied) == 1


def test_replay_of_a_captured_delivery_is_refused(world: World) -> None:
    body = event("checkout.session.completed", completed_session())
    header = sign_header(SECRET, T0, body)
    hdr = {"Stripe-Signature": header}
    assert world.anon.post("/v1/billing/webhook", content=body, headers=hdr).status_code == 200
    # Inside the tolerance: the same event id is a duplicate, applied once.
    r = world.anon.post("/v1/billing/webhook", content=body, headers=hdr)
    assert r.json()["duplicate"] is True and len(world.sink.applied) == 1
    # Outside it: refused before anything is parsed.
    world.clock.t = T0 + 301
    r = world.anon.post("/v1/billing/webhook", content=body, headers=hdr)
    assert r.status_code == 400 and "tolerance" in r.json()["detail"]


@pytest.mark.parametrize(
    ("kw", "header", "why"),
    [
        ({"secret": OTHER}, None, "no v1 signature matches"),
        ({"t": T0 - 301}, None, "tolerance"),
        ({"t": T0 + 301}, None, "tolerance"),
        ({}, "t=1765000000", "no v1"),
        ({}, "v1=" + "0" * 64, "exactly one numeric t"),
        ({}, "", "missing"),
    ],
)
def test_bad_signatures_are_400_and_change_nothing(
    world: World, kw: dict[str, Any], header: str | None, why: str
) -> None:
    body = event("checkout.session.completed", completed_session())
    if header is None:
        r = post(world, body, **kw)
    else:
        r = world.anon.post(
            "/v1/billing/webhook", content=body, headers={"Stripe-Signature": header}
        )
    assert r.status_code == 400 and why in r.json()["detail"], r.text
    assert world.sink.applied == []


def test_tampered_body_is_refused(world: World) -> None:
    body = event("checkout.session.completed", completed_session("startup"))
    header = sign_header(SECRET, T0, body)
    forged = body.replace(b'"startup"', b'"growth"')
    r = world.anon.post("/v1/billing/webhook", content=forged, headers={"Stripe-Signature": header})
    assert r.status_code == 400 and world.sink.applied == []


def test_secret_rotation_accepts_either_secret() -> None:
    sink = MemoryPlanSink()
    h = BillingWebhookHandler([SECRET, OTHER], sink, MemoryProcessedEvents(), clock=FixedClock(T0))
    for i, secret in enumerate((SECRET, OTHER)):
        body = event("invoice.paid", invoice(), eid=f"evt_r{i}")
        assert h.handle(body, sign_header(secret, T0, body)).handled
    body = event("invoice.paid", invoice(), eid="evt_r9")
    header = sign_header("whsec_third_secret_000000", T0, body)
    with pytest.raises(WebhookRejectedError):
        h.handle(body, header)


def test_unhandled_and_unmappable_events_are_acknowledged(world: World) -> None:
    r = post(world, event("customer.created", fixture("customer"), eid="evt_x"))
    assert r.status_code == 200 and r.json()["handled"] is False
    payment = completed_session()
    payment["mode"] = "payment"
    r = post(world, event("checkout.session.completed", payment, eid="evt_y"))
    assert r.json()["handled"] is False and "subscription" in r.json()["note"]
    orphan = subscription()
    orphan["metadata"] = {}
    r = post(world, event("customer.subscription.updated", orphan, eid="evt_z"))
    assert r.json()["handled"] is False and "account_id" in r.json()["note"]
    assert world.sink.applied == []


def test_live_events_and_non_events_are_refused(world: World) -> None:
    r = post(world, event("invoice.paid", invoice(), live=True))
    assert r.status_code == 422 and "live mode" in r.json()["detail"]
    r = post(world, b'{"id": "evt_1", "object": "charge"}')
    assert r.status_code == 422
    r = post(world, b"x" * (600 * 1024))
    assert r.status_code == 413


def test_a_failing_sink_answers_503_and_the_retry_is_processed(world: World) -> None:
    calls: list[PlanChange] = []

    class Flaky:
        def apply(self, change: PlanChange) -> None:
            calls.append(change)
            if len(calls) == 1:
                raise RuntimeError("accounts database is down")

    h = world.service.webhooks
    assert h is not None
    h._sink = Flaky()
    body = event("checkout.session.completed", completed_session())
    assert post(world, body).status_code == 503
    r = post(world, body)
    assert r.status_code == 200 and r.json()["duplicate"] is False and r.json()["handled"]
    assert len(calls) == 2
