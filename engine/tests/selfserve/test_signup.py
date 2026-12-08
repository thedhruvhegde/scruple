"""Self-serve signup end to end: email, verification link, account, first key, session;
tokens single-use, expiring and hashed at rest; abuse controls. Synthetic data only."""

from __future__ import annotations

import hashlib
from datetime import timedelta

import pytest

from scruple.audit.log import AuditLog
from scruple.auth.session import COOKIE as SESSION_COOKIE
from scruple.selfserve.service import EVENT_SIGNUP_VERIFIED
from tests.selfserve._support import (
    BASE,
    TERMS,
    World,
    confirm,
    csrf_of,
    link_in,
    make_world,
    signed_up,
    signup,
)


@pytest.fixture
def w(monkeypatch: pytest.MonkeyPatch) -> World:
    return make_world(monkeypatch)


def test_signup_to_first_key_end_to_end(w: World) -> None:
    c = w.client()
    r = signup(c)
    assert r.status_code == 202 and r.json()["status"] == "pending"
    (mail,) = w.mail.sent
    assert mail.to == "ana@acme.dev" and "Acme Payments" in mail.text
    path, token = link_in(mail)
    assert path == "/console/signup/verify"
    # Nothing exists until the link is used.
    (pending,) = w.signups._by_email("ana@acme.dev")
    assert pending.verified_at is None and w.accounts.get_account(pending.account_id) is None
    # Opening the link (or a mail scanner fetching it) uses nothing.
    assert c.get(f"{path}?token={token}").status_code == 200
    assert (
        c.get(f"/v1/signup/verify?token={token}", follow_redirects=False).headers["location"]
        == f"/console/signup/verify?token={token}"
    )
    done = confirm(c, path, token)
    assert done.status_code == 200, done.text
    assert "only time the key is shown" in done.text
    acct = w.accounts.get_account(pending.account_id)
    assert acct is not None and acct.plan.value == "free" and acct.tenant == pending.tenant
    assert acct.name == "Acme Payments"
    # The key in the page works against the API.
    secret = done.text.split('<pre class="secret">')[1].split("</pre>")[0]
    v = c.post("/v1/keys/verify", json={"key": secret})
    assert v.status_code == 200 and v.json()["plan"] == "free"
    # The browser is signed in to its own tenant's console.
    assert SESSION_COOKIE in c.cookies
    page = c.get("/console/account")
    assert page.status_code == 200 and pending.account_id in page.text
    assert "acting as ana@acme.dev" in page.text
    # Audited in the new tenant's own chain, by the signer.
    events = AuditLog(w.db.for_tenant(acct.tenant), w.clock).entries()
    kinds = [e.event_type for e in events]
    for k in ("tenant.created", "accounts.account_created", "accounts.key_created"):
        assert k in kinds
    assert kinds[-1] == EVENT_SIGNUP_VERIFIED and events[-1].actor == "ana@acme.dev"
    assert events[-1].payload["terms_version"] == TERMS


def test_tokens_are_single_use_and_hashed_at_rest(w: World) -> None:
    c = w.client()
    signup(c)
    path, token = link_in(w.mail.sent[-1])
    rows = w.db.connection.query("SELECT * FROM signup_tokens")
    assert [r["token_hash"] for r in rows] == [hashlib.sha256(token.encode()).hexdigest()]
    assert all(token not in str(dict(r)) for r in rows)
    assert confirm(c, path, token).status_code == 200
    again = confirm(w.client(), path, token)
    assert again.status_code == 400 and "already used" in again.text
    r = c.post("/v1/signup/verify", json={"token": token})
    assert r.status_code == 400 and "already used" in r.json()["detail"]
    assert len(w.accounts.list_accounts(w.signups._by_email("ana@acme.dev")[0].tenant)) == 1


def test_verification_link_expires(w: World) -> None:
    c = w.client()
    signup(c)
    path, token = link_in(w.mail.sent[-1])
    w.clock.advance(timedelta(hours=24, minutes=1))
    r = confirm(c, path, token)
    assert r.status_code == 400 and "expired" in r.text


def test_api_clients_verify_with_json(w: World) -> None:
    c = w.client()
    signup(c, "dev@beta.io", "Beta")
    _, token = link_in(w.mail.sent[-1])
    r = c.post("/v1/signup/verify", json={"token": token})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["plan"] == "free" and body["secret"].startswith("scr_free_")
    assert body["account_id"].startswith("beta-") and body["tenant"] == body["account_id"]
    assert body["console_url"] == f"{BASE}/console/signin"
    assert c.post("/v1/signup/verify", json={"token": "x" * 10}).status_code == 422


def test_known_address_gets_a_signin_link_not_a_second_account(w: World) -> None:
    _, account_id, _ = signed_up(w)
    r = signup(w.client(), "ana@acme.dev", "Acme Again")
    assert r.status_code == 202 and r.json() == signup(w.client(), "zed@acme.dev").json()
    again = w.mail.sent[-2]
    assert again.to == "ana@acme.dev" and "already have" in again.text
    assert link_in(again)[0] == "/console/signin/verify"
    tenant = w.accounts.get_account(account_id).tenant  # type: ignore[union-attr]
    assert [a.account_id for a in w.accounts.list_accounts(tenant)] == [account_id]


def test_a_pending_signup_is_reused_and_verified_once(w: World) -> None:
    c = w.client()
    signup(c)
    signup(c, org="Acme renamed")
    first, second = (link_in(m) for m in w.mail.sent)
    assert len(w.signups._by_email("ana@acme.dev")) == 1
    assert confirm(c, *second).status_code == 200
    assert confirm(c, *first).status_code == 400  # the signup is verified already


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"email": "not-an-address"}, "valid email"),
        ({"email": "a@b"}, "valid email"),
        ({"email": "x@mailinator.com"}, "disposable"),
        ({"email": "x@eu.mailinator.com"}, "disposable"),
        ({"email": "x@blocked.example"}, "disposable"),
        ({"accepted_terms_version": "2020-01-01"}, "current terms"),
        ({"org_name": "  \x07 "}, "organisation name"),
    ],
)
def test_bad_input_is_refused_and_sends_nothing(
    monkeypatch: pytest.MonkeyPatch, over: dict[str, str], why: str
) -> None:
    w = make_world(monkeypatch, env={"SCRUPLE_SIGNUP_BLOCKED_DOMAINS": "blocked.example"})
    r = signup(w.client(), **over)
    assert r.status_code == 400 and why in str(r.json()["detail"]), r.text
    assert w.mail.sent == []


def test_unknown_fields_are_refused(w: World) -> None:
    r = w.client().post(
        "/v1/signup",
        json={"email": "a@acme.dev", "org_name": "Acme", "accepted_terms_version": TERMS, "x": 1},
    )
    assert r.status_code == 422


def test_rate_limits_by_address_domain_and_email(monkeypatch: pytest.MonkeyPatch) -> None:
    w = make_world(monkeypatch, env={"SCRUPLE_SIGNUP_IP_PER_HOUR": "3"})
    c = w.client()
    for i in range(3):
        assert signup(c, f"u{i}@d{i}.dev").status_code == 202
    r = signup(c, "u9@d9.dev")
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
    w2 = make_world(
        monkeypatch,
        env={"SCRUPLE_SIGNUP_IP_PER_HOUR": "100", "SCRUPLE_SIGNUP_DOMAIN_PER_HOUR": "2"},
    )
    c2 = w2.client()
    assert signup(c2, "a@same.dev").status_code == 202
    assert signup(c2, "b@same.dev").status_code == 202
    r = signup(c2, "c@same.dev")
    assert r.status_code == 429 and "email domain" in r.json()["detail"]
    assert signup(c2, "c@other.dev").status_code == 202
    w3 = make_world(monkeypatch, env={"SCRUPLE_SIGNUP_DOMAIN_PER_HOUR": "100"})
    c3 = w3.client()
    for _ in range(3):
        assert signup(c3, "same@one.dev").status_code == 202
    assert signup(c3, "same@one.dev").status_code == 429
    assert len(w3.mail.sent) == 3


def test_signup_is_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    w = make_world(monkeypatch, env={"SCRUPLE_SIGNUP": "off"})
    c = w.client()
    r = signup(c)
    assert r.status_code == 503 and "not enabled" in r.json()["detail"]
    assert c.post("/v1/signin", json={"email": "a@acme.dev"}).status_code == 503


def test_mail_failure_is_502_and_reveals_nothing(w: World) -> None:
    w.mail.fail = True
    r = signup(w.client())
    assert r.status_code == 502 and "could not be sent" in r.json()["detail"]


def test_email_signin_flow(w: World) -> None:
    _, account_id, _ = signed_up(w)
    c = w.client()  # a new browser
    assert c.get("/console/account").status_code == 401
    page = c.get("/console/signin")
    assert page.status_code == 200
    r = c.post("/console/signin", data={"csrf": csrf_of(page.text), "email": "ana@acme.dev"})
    assert r.status_code == 200 and "on its way" in r.text
    path, token = link_in(w.mail.sent[-1])
    assert path == "/console/signin/verify"
    # An unknown address gets the same page and no email.
    n = len(w.mail.sent)
    r = c.post("/console/signin", data={"csrf": csrf_of(page.text), "email": "nobody@acme.dev"})
    assert r.status_code == 200 and "on its way" in r.text and len(w.mail.sent) == n
    done = confirm(c, path, token)
    assert done.status_code == 303 and done.headers["location"] == "/console/account"
    assert account_id in c.get("/console/account").text
    assert confirm(w.client(), path, token).status_code == 400  # single use
    # Sign out clears the session in this browser.
    page = c.get("/console/account")
    out = c.post("/console/signout", data={"csrf": csrf_of(page.text)}, follow_redirects=False)
    assert out.status_code == 303 and SESSION_COOKIE not in c.cookies
    assert c.get("/console/account").status_code == 401


def test_signin_links_expire_after_minutes(w: World) -> None:
    signed_up(w)
    c = w.client()
    assert c.post("/v1/signin", json={"email": "ana@acme.dev"}).status_code == 202
    path, token = link_in(w.mail.sent[-1])
    w.clock.advance(timedelta(minutes=16))
    assert confirm(c, path, token).status_code == 400


def test_confirm_needs_this_browsers_csrf_token_and_origin(w: World) -> None:
    c = w.client()
    signup(c)
    path, token = link_in(w.mail.sent[-1])
    page = c.get(f"{path}?token={token}")
    # No token: refused (another site cannot post the form for the visitor).
    r = c.post("/console/signup/confirm", data={"token": token})
    assert r.status_code == 403
    r = c.post(
        "/console/signup/confirm",
        data={"csrf": csrf_of(page.text), "token": token},
        headers={"Origin": "https://evil.example"},
    )
    assert r.status_code == 403
    # Another browser's CSRF token does not fit this one's cookie.
    other = w.client()
    other_page = other.get(f"{path}?token={token}")
    r = c.post("/console/signup/confirm", data={"csrf": csrf_of(other_page.text), "token": token})
    assert r.status_code == 403
    assert confirm(c, path, token).status_code == 200  # still unused


def test_without_console_sessions_the_key_is_still_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    w = make_world(monkeypatch, sessions=False)
    c = w.client()
    signup(c)
    r = confirm(c, *link_in(w.mail.sent[-1]))
    assert r.status_code == 200 and "scr_free_" in r.text and "not signed in" in r.text
    assert SESSION_COOKIE not in c.cookies


def test_offboarded_tenant_cannot_sign_in(w: World) -> None:
    from scruple.tenancy.directory import TenantDirectory

    _, account_id, _ = signed_up(w)
    tenant = w.accounts.get_account(account_id).tenant  # type: ignore[union-attr]
    TenantDirectory(w.db, w.clock).append(tenant, "offboarded", {}, "ops")
    c = w.client()
    c.post("/v1/signin", json={"email": "ana@acme.dev"})
    r = confirm(c, *link_in(w.mail.sent[-1]))
    assert r.status_code == 400


def test_cors_only_for_listed_origins_and_only_signup(monkeypatch: pytest.MonkeyPatch) -> None:
    site = "https://www.scrumple.test"
    w = make_world(monkeypatch, env={"SCRUPLE_SIGNUP_ALLOWED_ORIGINS": f"{site}/, https://b.test"})
    c = w.client()
    pre = c.options("/v1/signup", headers={"Origin": site, "Access-Control-Request-Method": "POST"})
    assert pre.status_code == 204 and pre.headers["access-control-allow-origin"] == site
    assert "access-control-allow-credentials" not in pre.headers
    r = c.post(
        "/v1/signup",
        json={"email": "a@acme.dev", "org_name": "Acme", "accepted_terms_version": TERMS},
        headers={"Origin": site},
    )
    assert r.status_code == 202 and r.headers["access-control-allow-origin"] == site
    evil = c.post("/v1/signup", json={}, headers={"Origin": "https://evil.test"})
    assert "access-control-allow-origin" not in evil.headers
    other = c.get("/version", headers={"Origin": site})
    assert "access-control-allow-origin" not in other.headers
