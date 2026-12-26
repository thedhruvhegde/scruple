"""Console account pages: overview with usage, API keys (create, list, revoke), billing
(upgrade through Checkout, portal, design-partner coupon), quickstart; CSRF, RBAC and
tenancy isolation. Synthetic data only; Stripe is the in-memory fake."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from scruple.accounts.plans import PlanName
from scruple.auth.deps import iter_routes, protection_of
from scruple.billing.catalog import DESIGN_PARTNER_COUPON
from scruple.ci.init import starter_workflow
from tests.selfserve._support import World, csrf_of, make_world, signed_up
from tests.test_console_support import structure

PAGES = (
    "/console/account",
    "/console/account/keys",
    "/console/account/billing",
    "/console/account/quickstart",
)


@pytest.fixture
def w(monkeypatch: pytest.MonkeyPatch) -> World:
    return make_world(monkeypatch)


@pytest.fixture
def ws(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    w = make_world(monkeypatch, stripe=True)
    yield w
    w.accounts.sink.close()  # type: ignore[attr-defined]


def _usage(c: TestClient, key: str, cases: int) -> None:
    ev = {
        "meter": "ci_cases",
        "quantity": cases,
        "occurred_at": datetime(2026, 12, 8, 13, tzinfo=UTC).isoformat(),
        "idempotency_key": f"run-{cases}",
    }
    r = c.post("/v1/usage", json={"events": [ev]}, headers={"X-Scrumple-Key": key})
    assert r.status_code == 200, r.text


def test_every_page_renders_with_the_console_structure(w: World) -> None:
    c, account_id, _ = signed_up(w)
    for path in PAGES:
        r = c.get(path)
        assert r.status_code == 200, (path, r.text)
        s = structure(r.text)
        assert s.inline_scripts == 0 and s.h1 == 1, path
        assert all(f["csrf"] for f in s.forms if f["method"] == "post"), path
        assert account_id in r.text and "Content-Security-Policy" in r.headers
        assert r.headers["Cache-Control"] == "no-store"


def test_account_routes_declare_permissions(w: World) -> None:
    mine = [
        r for r in iter_routes(w.app) if r.path.startswith(("/console/account", "/console/sign"))
    ]
    assert len(mine) >= 14
    for r in mine:
        kinds = {p.kind for p in protection_of(r)}
        public = r.path.startswith(("/console/signup", "/console/signin", "/console/signout"))
        assert kinds == ({"public"} if public else {"permission"}), r.path


def test_overview_shows_plan_limits_and_usage_bars(w: World) -> None:
    c, account_id, key = signed_up(w)
    _usage(c, key, 2_500)
    r = c.get("/console/account")
    assert (
        "No plan (no subscription)" in r.text
        and "needs a paid plan" in r.text
        and "CI gate cases" in r.text
    )
    assert "not included; 2,500 metered" in r.text
    acct = w.accounts.get_account(account_id)
    assert acct is not None
    w.accounts.set_plan(account_id, PlanName.STARTUP, "ops", acct.tenant)
    r = c.get("/console/account")
    assert "Startup ($2k/mo)" in r.text and "Need more?" in r.text
    assert re.search(r'<progress class="use" value="2500" max="250000">', r.text)
    assert "1.0%" in r.text
    _usage(c, key, 249_000)  # past the allowance: metered, never blocked
    r = c.get("/console/account")
    assert '<progress class="use over" value="250000" max="250000">' in r.text
    assert "1,500 over" in r.text or "1500 over" in r.text


def test_keys_create_shows_the_secret_once_and_revoke_works(w: World) -> None:
    c, account_id, first = signed_up(w)
    page = c.get("/console/account/keys")
    assert first not in page.text and "first key (self-serve signup)" in page.text
    r = c.post(
        "/console/account/keys",
        data={"csrf": csrf_of(page.text), "account": account_id, "description": "ci repo"},
    )
    assert r.status_code == 201
    m = re.search(r'<pre class="secret">(scr_free_[^<]+)</pre>', r.text)
    assert m is not None and "only time the key is shown" in r.text
    second = m.group(1)
    assert c.post("/v1/keys/verify", json={"key": second}).status_code == 200
    listing = c.get("/console/account/keys").text
    assert second not in listing and "ci repo" in listing
    key_id = re.search(r"(scr_free_[0-9a-f]{16})", second)
    assert key_id is not None
    r = c.post(
        f"/console/account/keys/{key_id.group(1)}/revoke",
        data={"csrf": csrf_of(listing), "account": account_id},
        follow_redirects=False,
    )
    assert r.status_code == 303 and "msg=revoked" in r.headers["location"]
    assert c.post("/v1/keys/verify", json={"key": second}).status_code == 401
    assert c.post("/v1/keys/verify", json={"key": first}).status_code == 200


def test_forms_need_csrf(w: World) -> None:
    c, account_id, _ = signed_up(w)
    n = len(w.accounts.list_keys(w.accounts.get_account(account_id).tenant))  # type: ignore[union-attr]
    r = c.post("/console/account/keys", data={"account": account_id})
    assert r.status_code == 403
    r = c.post("/console/account/keys", data={"account": account_id, "csrf": "0" * 64})
    assert r.status_code == 403
    assert len(w.accounts.list_keys(w.accounts.get_account(account_id).tenant)) == n  # type: ignore[union-attr]


def test_tenancy_isolation(w: World) -> None:
    a, acct_a, key_a = signed_up(w, "ana@acme.dev", "Acme")
    b, acct_b, key_b = signed_up(w, "bo@beta.io", "Beta")
    assert acct_a != acct_b
    # Each browser sees only its own account, and another's answers 404.
    assert acct_b not in a.get("/console/account").text
    for path in PAGES:
        assert a.get(f"{path}?account={acct_b}").status_code == 404, path
    page = a.get("/console/account/keys").text
    token = csrf_of(page)
    kid_b = w.accounts.list_keys(w.accounts.get_account(acct_b).tenant)[0].key_id  # type: ignore[union-attr]
    # Revoking B's key: naming B's account, or A's account with B's key id.
    r = a.post(f"/console/account/keys/{kid_b}/revoke", data={"csrf": token, "account": acct_b})
    assert r.status_code == 404
    r = a.post(f"/console/account/keys/{kid_b}/revoke", data={"csrf": token, "account": acct_a})
    assert r.status_code == 404
    r = a.post("/console/account/keys", data={"csrf": token, "account": acct_b})
    assert r.status_code == 404
    r = a.post(
        "/console/account/billing/upgrade",
        data={"csrf": token, "account": acct_b, "plan": "growth"},
    )
    assert r.status_code == 404
    assert b.post("/v1/keys/verify", json={"key": key_b}).status_code == 200
    # The gate API keys of A's tenant do not list B's account keys either.
    tenant_a = w.accounts.get_account(acct_a).tenant  # type: ignore[union-attr]
    hdr = w.api_key("ops-a", "risk_admin", tenant=tenant_a)
    listed = a.get("/v1/keys", headers=hdr).json()
    assert {k["account_id"] for k in listed} == {acct_a}
    assert key_a


def test_rbac_reader_sees_overview_but_not_keys(w: World) -> None:
    _, account_id, _ = signed_up(w)
    tenant = w.accounts.get_account(account_id).tenant  # type: ignore[union-attr]
    reader = TestClient(w.app, headers=w.api_key("auditor-1", "auditor", tenant=tenant))
    assert reader.get("/console/account").status_code == 200
    assert reader.get("/console/account/quickstart").status_code == 200
    assert reader.get("/console/account/billing").status_code == 200
    assert reader.get("/console/account/keys").status_code == 403
    anon = w.client()
    for path in PAGES:
        assert anon.get(path).status_code == 401


def test_a_tenant_without_an_account_gets_a_notice(w: World) -> None:
    c = TestClient(w.app, headers=w.api_key("ops", "risk_admin", tenant="empty-co"))
    r = c.get("/console/account")
    assert r.status_code == 404 and "No account yet" in r.text


def test_operator_tenant_picks_among_several_accounts(w: World) -> None:
    hdr = w.api_key("ops", "risk_admin")
    c = TestClient(w.app, headers=hdr)
    for name in ("acme", "beta"):
        assert c.post("/v1/keys", json={"account": name}, headers=hdr).status_code == 201
    r = c.get("/console/account")
    assert r.status_code == 200 and '<select name="account">' in r.text
    assert "account <b>acme</b>" in r.text
    assert "account <b>beta</b>" in c.get("/console/account?account=beta").text


def test_quickstart_has_the_three_snippets(w: World) -> None:
    c, _, _ = signed_up(w)
    r = c.get("/console/account/quickstart")
    assert "scrumple ci init" in r.text and "export SCRUMPLE_API_KEY=scr_free_..." in r.text
    assert "thedhruvhegde/scruple@main" in r.text
    assert "from scruple.guard.kit import Guard" in r.text
    assert "secrets.SCRUMPLE_API_KEY" in starter_workflow()
    assert "SCRUMPLE_API_URL=https://app.test" in r.text


def test_billing_unconfigured_says_so(w: World) -> None:
    c, account_id, _ = signed_up(w)
    page = c.get("/console/account/billing")
    assert "not configured" in page.text and "Upgrade to" not in page.text
    r = c.post(
        "/console/account/billing/upgrade",
        data={
            "csrf": csrf_of(c.get("/console/account").text),
            "account": account_id,
            "plan": "growth",
        },
    )
    assert r.status_code == 503 and "not configured" in r.text


def test_upgrade_goes_to_checkout_and_portal_manages(ws: World) -> None:
    c, account_id, _ = signed_up(ws)
    assert ws.fake is not None
    page = c.get("/console/account/billing")
    assert "Upgrade to Startup" in page.text and "Upgrade to Growth" in page.text
    token = csrf_of(page.text)
    # No customer yet: the portal says so.
    r = c.post("/console/account/billing/portal", data={"csrf": token, "account": account_id})
    assert r.status_code == 404 and "upgrade first" in r.text
    r = c.post(
        "/console/account/billing/upgrade",
        data={"csrf": token, "account": account_id, "plan": "growth"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"].startswith("https://")
    form = ws.fake.sessions[-1]["_form"]
    assert form["metadata"] == {"account_id": account_id, "plan": "growth"}
    assert "discounts" not in form and form["allow_promotion_codes"] == "true"
    assert form["success_url"].startswith(
        f"https://app.test/console/account/billing?account={account_id}"
    )
    # Flag the account a design partner: the coupon is applied automatically.
    tenant = ws.accounts.get_account(account_id).tenant  # type: ignore[union-attr]
    hdr = ws.api_key("ops", "risk_admin", tenant=tenant)
    r = c.post(f"/v1/accounts/{account_id}/billing", json={"design_partner": True}, headers=hdr)
    assert r.status_code == 200
    page = c.get("/console/account/billing")
    assert DESIGN_PARTNER_COUPON.name in page.text
    r = c.post(
        "/console/account/billing/upgrade",
        data={"csrf": token, "account": account_id, "plan": "startup"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    form = ws.fake.sessions[-1]["_form"]
    assert form["discounts"] == [{"coupon": DESIGN_PARTNER_COUPON.id}]
    # The customer exists now: the portal opens.
    r = c.post(
        "/console/account/billing/portal",
        data={"csrf": token, "account": account_id},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"].startswith("https://")
    # Free and enterprise are not sold through checkout.
    r = c.post(
        "/console/account/billing/upgrade",
        data={"csrf": token, "account": account_id, "plan": "enterprise"},
    )
    assert r.status_code == 422


def test_upgrade_needs_admin(ws: World) -> None:
    _, account_id, _ = signed_up(ws)
    tenant = ws.accounts.get_account(account_id).tenant  # type: ignore[union-attr]
    reader = TestClient(ws.app, headers=ws.api_key("auditor-1", "auditor", tenant=tenant))
    page = reader.get("/console/account/billing")
    r = reader.post(
        "/console/account/billing/upgrade",
        data={"csrf": csrf_of(page.text), "account": account_id, "plan": "growth"},
    )
    assert r.status_code == 403
