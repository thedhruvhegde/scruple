"""Usage alerts: crossing 80% and 100% of a monthly allowance records one alert per
threshold and month; the metering worker delivers it to the account's webhook,
signed like the Guard kit's decision webhook, through the SSRF-safe HTTP client, with
retries; admins configure the webhook per account (the secret is shown once).

Webhook receivers are `httpx.MockTransport`s and DNS is a fake resolver; no network."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta

import httpx
import pytest

from scruple.accounts.alerts import (
    EVENT_KIND,
    AlertDeliverer,
    AlertSettings,
    crossed,
    event_id,
)
from scruple.accounts.models import UsageIn
from scruple.accounts.plans import Meter, PlanName
from scruple.accounts.service import AccountService
from scruple.auth.keys import ScryptParams
from scruple.clock import SteppingClock
from scruple.guard.kit.notify import (
    EVENT_ID_HEADER,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    verify_signature,
)
from scruple.integrations.runtime import Runtime
from scruple.integrations.safehttp import SafeHttp
from scruple.security.crypto import FieldCipher
from scruple.storage import SQLiteStorage
from tests.accounts._support import T0, Server, make_server

HOOK = "https://hooks.example.com/usage"


def _runtime(handler: httpx.MockTransport, resolve_to: str = "93.184.216.34") -> Runtime:
    http = SafeHttp(transport=handler, resolver=lambda host, port: [resolve_to])
    return Runtime(http=http, cipher=FieldCipher({"k1": b"\x01" * 32}, "k1"))


class Receiver:
    def __init__(self, *statuses: int) -> None:
        self.statuses = list(statuses)
        self.got: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.got.append(req)
        return httpx.Response(self.statuses.pop(0) if self.statuses else 200)


@pytest.fixture
def svc() -> Iterator[AccountService]:
    db = SQLiteStorage(":memory:")
    s = AccountService(db, SteppingClock(T0, timedelta(milliseconds=1)), ScryptParams(n=1024))
    s.create_account("acme", "ops", plan=PlanName.FREE)  # 10,000 guard checks a month
    yield s
    db.close()


def _use(svc: AccountService, n: int, key: str) -> None:
    svc.ingest(
        "acme", [UsageIn(meter=Meter.GUARD_CHECKS, quantity=n, occurred_at=T0, idempotency_key=key)]
    )


def test_thresholds() -> None:
    assert crossed(7_999, 10_000) == () and crossed(8_000, 10_000) == (80,)
    assert crossed(10_000, 10_000) == (80, 100) and crossed(5, 0) == () and crossed(9, None) == ()


def test_delivery_is_signed_retried_and_once(svc: AccountService) -> None:
    rx = Receiver(503, 200)
    settings = AlertSettings(svc, runtime=lambda: _runtime(httpx.MockTransport(rx)))
    cfg = settings.configure("acme", HOOK, "ops")
    assert cfg.secret is not None and cfg.secret.startswith("whsec_")
    deliver = AlertDeliverer(settings, clock=lambda: T0.timestamp())
    _use(svc, 8_500, "a")
    assert deliver.deliver_due() == {"retry": 1}
    assert deliver.deliver_due() == {}  # backing off
    svc._clock = SteppingClock(T0 + timedelta(minutes=5))
    assert deliver.deliver_due() == {"delivered": 1}
    req = rx.got[-1]
    body = req.content
    event = json.loads(body)
    assert event == {
        "kind": EVENT_KIND,
        "version": "1",
        "account_id": "acme",
        "month": "2026-12",
        "meter": "guard_checks",
        "threshold_percent": 80,
        "used": 8_500,
        "included": 10_000,
        "at": event["at"],
    }
    assert req.headers[EVENT_ID_HEADER] == event_id("acme", "2026-12", "guard_checks", 80)
    assert rx.got[0].headers[EVENT_ID_HEADER] == req.headers[EVENT_ID_HEADER]  # stable
    assert verify_signature(
        cfg.secret,
        body,
        req.headers[SIGNATURE_HEADER],
        req.headers[TIMESTAMP_HEADER],
        now=T0.timestamp(),
    )
    assert req.url.host == "93.184.216.34" and req.headers["host"] == "hooks.example.com"
    _use(svc, 100, "b")  # 86%: nothing new
    assert deliver.deliver_due() == {}
    _use(svc, 2_000, "c")  # 106%: the 100% alert, once
    assert deliver.deliver_due() == {"delivered": 1}
    assert [(a.threshold, a.status) for a in settings.alerts("acme")] == [
        (80, "delivered"),
        (100, "delivered"),
    ]
    assert len(rx.got) == 3


def test_no_webhook_refusals_and_private_addresses(svc: AccountService) -> None:
    rx = Receiver(410)
    settings = AlertSettings(svc, runtime=lambda: _runtime(httpx.MockTransport(rx)))
    deliver = AlertDeliverer(settings)
    _use(svc, 9_000, "a")
    assert deliver.deliver_due() == {"no_webhook": 1}  # no replay once one is configured
    settings.configure("acme", HOOK, "ops")
    _use(svc, 1_000, "b")
    assert deliver.deliver_due() == {"failed": 1}  # a 410 is final
    internal = AlertSettings(
        svc, runtime=lambda: _runtime(httpx.MockTransport(rx), resolve_to="169.254.169.254")
    )
    svc.set_plan("acme", PlanName.STARTUP, "ops")
    svc.ingest(
        "acme",
        [UsageIn(meter=Meter.CI_CASES, quantity=250_000, occurred_at=T0, idempotency_key="ci")],
    )
    assert AlertDeliverer(internal).deliver_due() == {"failed": 2}  # metadata address refused
    assert len(rx.got) == 1
    ci = [a for a in settings.alerts("acme") if a.meter is Meter.CI_CASES]
    assert [a.status for a in ci] == ["failed", "failed"]
    assert all("blocked address" in (a.last_error or "") for a in ci)


def test_sealing_needs_field_keys(svc: AccountService) -> None:
    from scruple.integrations.runtime import SealError

    settings = AlertSettings(svc, runtime=lambda: Runtime())  # no SCRUPLE_FIELD_KEYS
    with pytest.raises(SealError, match="SCRUPLE_FIELD_KEYS"):
        settings.configure("acme", HOOK, "ops")
    with pytest.raises(ValueError, match="https"):
        AlertSettings(svc, runtime=lambda: _runtime(httpx.MockTransport(Receiver()))).configure(
            "acme", "http://hooks.example.com/x", "ops"
        )


def test_admin_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCRUPLE_FIELD_KEYS", "k1:" + "A" * 43)
    gen = make_server()
    try:
        _admin_routes(next(gen))
    finally:
        gen.close()


def _admin_routes(server: Server) -> None:
    c, admin = server.http, server.admin
    assert c.post("/v1/keys", json={"account": "acme"}, headers=admin).status_code == 201
    r = c.post("/v1/accounts/acme/alerts", json={"webhook_url": HOOK}, headers=admin)
    assert r.status_code == 200, r.text
    first = r.json()
    assert first["secret"].startswith("whsec_") and first["thresholds"] == [80, 100]
    again = c.post("/v1/accounts/acme/alerts", json={"webhook_url": HOOK}, headers=admin).json()
    assert again["secret"] is None  # shown once
    rotated = c.post(
        "/v1/accounts/acme/alerts", json={"webhook_url": HOOK, "rotate_secret": True}, headers=admin
    ).json()
    assert rotated["secret"] not in (None, first["secret"])
    got = c.get("/v1/accounts/acme/alerts", headers=admin).json()
    assert got["webhook_url"] == HOOK and got["secret"] is None
    bad = c.post(
        "/v1/accounts/acme/alerts", json={"webhook_url": "http://x.example"}, headers=admin
    )
    assert bad.status_code == 400  # a bad URL shape; 422 is schema validation
    assert c.get("/v1/accounts/nope/alerts", headers=admin).status_code == 404
    assert c.get("/v1/accounts/acme/alerts", headers=server.reader).status_code == 403
    assert c.get("/v1/accounts/acme/alerts").status_code == 401
    cleared = c.post("/v1/accounts/acme/alerts", json={"webhook_url": None}, headers=admin)
    assert cleared.status_code == 200 and cleared.json()["webhook_url"] is None
    client = server.client(api_key=admin["X-API-Key"])
    assert client.set_account_alerts("acme", HOOK).secret is None  # the stored secret is kept
    assert client.account_alerts("acme").webhook_url == HOOK
