"""An in-process API with self-serve signup on, an in-memory mailer, a clock the test
moves, console sessions, and (optionally) the in-memory Stripe. No network."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from scruple.accounts.service import AccountService
from scruple.api.app import create_app
from scruple.auth.authn import Authenticator
from scruple.auth.keys import ApiKeyService, ScryptParams
from scruple.auth.limits import Limits
from scruple.auth.ratelimit import Limit
from scruple.auth.rbac import key_permissions
from scruple.auth.session import SessionSigner
from scruple.billing.stripe import StripeBillingClient
from scruple.billing.sync import sync_catalog
from scruple.selfserve.mail import Email, MemoryMailer
from scruple.selfserve.service import SignupService
from scruple.service import AgentGate
from scruple.settings import load_settings
from scruple.storage import SQLiteStorage
from tests.stripe_selfserve_fake import KEY, FakeStripe

T0 = datetime(2026, 12, 8, 12, tzinfo=UTC)
SECRET = b"selfserve-test-secret-0123456789abcdef"
BASE = "https://app.test"
FAST = ScryptParams(n=1024)
ENV = {"SCRUPLE_SIGNUP": "on", "SCRUPLE_SIGNUP_BASE_URL": BASE}
TERMS = "2026-12-03"
_CSRF = re.compile(r'name="csrf" value="([0-9a-f]{64})"')
_LINK = re.compile(rf"{re.escape(BASE)}(/console/(?:signup|signin)/verify)\?token=([A-Za-z0-9_-]+)")


class ManualClock:
    """Moves 1 ms per read, and as far as `advance` says."""

    def __init__(self, start: datetime = T0) -> None:
        self.t = start

    def now(self) -> datetime:
        t = self.t
        self.t = t + timedelta(milliseconds=1)
        return t

    def advance(self, d: timedelta) -> None:
        self.t += d


@dataclass
class World:
    app: Any
    db: SQLiteStorage
    clock: ManualClock
    mail: MemoryMailer
    keys: ApiKeyService
    fake: FakeStripe | None

    @property
    def accounts(self) -> AccountService:
        svc: AccountService = self.app.state.accounts
        return svc

    @property
    def signups(self) -> SignupService:
        svc: SignupService = self.app.state.signup
        return svc

    def client(self) -> TestClient:
        """A fresh browser (its own cookies)."""
        return TestClient(self.app, base_url=BASE)

    def api_key(self, subject: str, role: str, tenant: str | None = None) -> dict[str, str]:
        kw: dict[str, Any] = {"roles": [role]}
        if tenant is not None:
            kw["tenant"] = tenant
        _, tok = self.keys.create(subject, (), "local-admin", **kw)
        return {"X-API-Key": tok.get_secret_value()}


def make_world(
    monkeypatch: pytest.MonkeyPatch,
    *,
    env: Mapping[str, str] | None = None,
    stripe: bool = False,
    sessions: bool = True,
) -> World:
    for k, v in {**ENV, **(env or {})}.items():
        monkeypatch.setenv(k, v)
    db = SQLiteStorage(":memory:")
    clock = ManualClock()
    gate = AgentGate(db, clock)
    keys = ApiKeyService(db, params=FAST, permissions_for=key_permissions)
    auth = Authenticator(keys, sessions=SessionSigner(SECRET) if sessions else None)
    fake: FakeStripe | None = None
    settings = load_settings(env={})
    if stripe:
        fake = FakeStripe()
        with StripeBillingClient(KEY, transport=fake.transport()) as c:
            sync_catalog(c, dry_run=False)
        settings = load_settings(env={"SCRUPLE_STRIPE_SECRET_KEY": KEY})
    many = Limit(per_minute=1_000_000, burst=1_000_000)
    app = create_app(
        gate,
        settings=settings,
        auth=auth,
        limits=Limits(default=many, anonymous=many, auth_failures=many),
        stripe_transport=fake.transport() if fake else None,
    )
    mail = MemoryMailer()
    app.state.signup.mailer = mail
    return World(app, db, clock, mail, keys, fake)


def csrf_of(html: str) -> str:
    m = _CSRF.search(html)
    assert m is not None, "no CSRF field on the page"
    return m.group(1)


def link_in(mail: Email) -> tuple[str, str]:
    """(path, token) of the link in an email."""
    m = _LINK.search(mail.text)
    assert m is not None, mail.text
    return m.group(1), m.group(2)


def signup(
    c: TestClient, email: str = "ana@acme.dev", org: str = "Acme Payments", **over: Any
) -> Any:
    body = {"email": email, "org_name": org, "accepted_terms_version": TERMS, **over}
    return c.post("/v1/signup", json=body)


def confirm(c: TestClient, path: str, token: str) -> Any:
    """Open the emailed link's confirm page and press its button."""
    page = c.get(f"{path}?token={token}")
    assert page.status_code == 200, page.text
    action = path.replace("/verify", "/confirm")
    return c.post(action, data={"csrf": csrf_of(page.text), "token": token}, follow_redirects=False)


def signed_up(
    w: World, email: str = "ana@acme.dev", org: str = "Acme Payments"
) -> tuple[TestClient, str, str]:
    """A browser signed in after a completed signup: (client, account_id, first key)."""
    c = w.client()
    assert signup(c, email, org).status_code == 202
    r = confirm(c, *link_in(w.mail.sent[-1]))
    assert r.status_code == 200, r.text
    m = re.search(r'<pre class="secret">(scr_free_[^<]+)</pre>', r.text)
    assert m is not None
    acct = re.search(r"Account <b>([a-z0-9-]+)</b>", r.text)
    assert acct is not None
    return c, acct.group(1), m.group(1)
