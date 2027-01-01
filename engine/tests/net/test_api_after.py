"""What follows a write in a real deployment: webhooks, metering, the sweep, and the network
mounted in the main app."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from scruple.accounts.plans import Meter
from scruple.accounts.service import AccountService
from scruple.api.app import create_app
from scruple.auth.authn import Authenticator
from scruple.auth.keys import ApiKeyService, ScryptParams
from scruple.auth.rbac import key_permissions
from scruple.integrations.jobs import make_handlers
from scruple.integrations.runtime import Runtime
from scruple.integrations.safehttp import SafeHttp
from scruple.integrations.signing import standard_headers
from scruple.integrations.webhooks import EndpointIn, WebhookError, create_endpoint
from scruple.jobs.queue import queue_for
from scruple.jobs.worker import JobContext, Worker
from scruple.net import app as net_app
from scruple.net.model import EVENTS, Caller
from scruple.net.webhooks import AfterWrite, pump
from scruple.pay import Intent, PayError, parse
from scruple.security.crypto import FieldCipher
from scruple.service import AgentGate
from scruple.storage import SQLiteStorage

from .api import NOW, World, intent


class Deployed:
    """One company with a webhook endpoint, a worker and the real `AfterWrite`."""

    def __init__(self, tmp: Path) -> None:
        self.path, self.got, self.at = str(tmp / "net.db"), list[httpx.Request](), NOW
        self.storage = SQLiteStorage(self.path)
        self.w = World(tenants=("acme",), storage=self.storage)
        self.gate = AgentGate(self.storage.for_tenant("acme"), self)
        self.queue = queue_for(self.storage, clock=self)
        self.accounts = AccountService(self.storage, self)
        self.after = AfterWrite(self.w.net, self.storage, self.queue, self.accounts)
        self.runtime = Runtime(
            http=SafeHttp(transport=httpx.MockTransport(self.receive),
                          resolver=lambda h, p: ["93.184.215.14"]),
            cipher=FieldCipher({"k1": b"\x07" * 32}, "k1"),
        )  # fmt: skip

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.at / 1000, UTC)

    def receive(self, request: httpx.Request) -> httpx.Response:
        self.got.append(request)
        return httpx.Response(200)

    def endpoint(self, *events: str) -> str:
        body = EndpointIn(url="https://hooks.example.com/pay", events=events or EVENTS)
        return create_endpoint(self.gate, self.runtime, body, "owner")[1]

    def deliver(self) -> list[dict[str, Any]]:
        handlers = make_handlers(self.runtime, self)
        worker = Worker(self.queue, JobContext(database=self.path), handlers=handlers,
                        isolation="thread", lease_s=30)  # fmt: skip
        while worker.run_once() is not None:
            pass
        out = [json.loads(r.content) for r in self.got]
        return out


@pytest.fixture
def d(tmp_path: Path) -> Deployed:
    d = Deployed(tmp_path)
    d.w.set_up()
    return d


def ask(d: Deployed, **more: Any) -> None:
    d.w.net.authorize(Caller("acme", "agent"), parse(Intent, intent(**more)))


def test_events_arrive_once_signed_the_standard_way(d: Deployed) -> None:
    ask(d, id="early", ref="INV-1")
    d.at = d.w.at = NOW + 1_000
    secret = d.endpoint()
    ask(d, id="pay-2", amount=30_000, ref="INV-2")
    d.after("acme", "pay-2")
    d.after("acme", None)
    (event,) = d.deliver()  # nothing from before the endpoint was there
    assert event["type"] == "authorization.held" and event["data"]["id"] == "pay-2"
    assert "GB00TEST000123456789" not in json.dumps(event)
    (sent,) = d.got
    key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    signed = f"{sent.headers['webhook-id']}.{sent.headers['webhook-timestamp']}.".encode()
    mac = hmac.new(key, signed + sent.content, hashlib.sha256).digest()
    assert sent.headers["webhook-signature"] == "v1," + base64.b64encode(mac).decode()
    assert sent.headers["webhook-id"] == event["id"]


def test_an_endpoint_gets_only_the_events_it_asked_for(d: Deployed) -> None:
    d.endpoint("mandate.revoked")
    ask(d)
    d.w.net.revoke(Caller("acme", "owner"), "m1")
    d.after("acme", None)
    assert [e["type"] for e in d.deliver()] == ["mandate.revoked"]
    with pytest.raises(WebhookError, match="unknown event"):
        EndpointIn(url="https://x.example.com", events=("payment.made",)).checked_events()


def test_a_crash_before_the_cursor_moves_sends_nothing_twice(
    d: Deployed, monkeypatch: pytest.MonkeyPatch
) -> None:
    d.endpoint()
    ask(d)
    begin = d.w.net.db.begin

    def crash(tenant: str, *, write: bool = True) -> Any:
        if write:
            raise PayError("busy", "no")
        return begin(tenant, write=False)

    monkeypatch.setattr(d.w.net.db, "begin", crash)
    d.after("acme", None)  # logged, not raised
    monkeypatch.undo()
    assert pump(d.w.net, d.storage, d.queue, "acme") == 1
    assert pump(d.w.net, d.storage, d.queue, "acme") == 0
    assert len(d.deliver()) == 1


def test_old_secrets_still_sign() -> None:
    """Secrets made before the standard headers were base64url without padding."""
    raw = b"\xfb\xff\xbf" * 11
    for text in (base64.b64encode(raw), base64.urlsafe_b64encode(raw).rstrip(b"=")):
        got = standard_headers(["whsec_" + text.decode()], "evt_1", 1, b"{}")
        mac = base64.b64encode(hmac.new(raw, b"evt_1.1.{}", hashlib.sha256).digest()).decode()
        assert got["webhook-signature"] == "v1," + mac


def test_a_payment_is_metered_once_however_often_it_is_asked(d: Deployed) -> None:
    d.after("acme", "pay-1")  # no account: nothing to meter, nothing fails
    account = d.accounts.create_account("acme", "test", tenant="acme").account_id
    for payment in ("pay-1", "pay-1", "pay-2"):
        d.after("acme", payment)
    assert d.accounts.totals(account, d.now().strftime("%Y-%m"))[Meter.GUARD_CHECKS] == 2


def test_the_sweep_closes_a_hold_nobody_answered(d: Deployed) -> None:
    d.endpoint("hold.resolved")
    ask(d, id="pay-2", amount=30_000, ref="INV-2")
    d.w.at = d.at = NOW + 2 * 86_400_000
    d.after.sweep()
    (event,) = d.deliver()
    assert event["data"]["state"] == "expired"


def test_the_sweep_runs_while_the_app_serves(d: Deployed, monkeypatch: pytest.MonkeyPatch) -> None:
    swept = threading.Event()
    monkeypatch.setattr(net_app, "SWEEP_S", 0.001)
    monkeypatch.setattr(d.after, "sweep", swept.set)
    net_app.sweep_while_running(d.w.app, d.after)
    with TestClient(d.w.app):
        assert swept.wait(10)
    assert "net-sweep" not in {t.name for t in threading.enumerate()}


def test_the_main_app_serves_the_network_only_with_a_signing_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = SQLiteStorage(":memory:")
    keys = ApiKeyService(storage, params=ScryptParams(n=1024), permissions_for=key_permissions)
    _, token = keys.create("owner", [], "test", roles=["risk_admin"])
    headers = {"X-API-Key": token.get_secret_value()}

    def client() -> TestClient:
        return TestClient(create_app(AgentGate(storage), auth=Authenticator(keys)))

    monkeypatch.delenv("SCRUMPLE_RECEIPT_KEYS", raising=False)
    assert client().get("/v1/trust", headers=headers).status_code == 404
    monkeypatch.setenv("SCRUMPLE_RECEIPT_KEYS", "k:too-short")
    with pytest.raises(PayError):
        client()
    seed = base64.urlsafe_b64encode(hashlib.sha256(b"test").digest()).decode()
    monkeypatch.setenv("SCRUMPLE_RECEIPT_KEYS", f"k:{seed}")
    c = client()
    assert c.get("/v1/trust", headers=headers).json() == {"items": [], "next": None}
    assert c.get("/v1/trust").status_code == 401
    r = c.put("/v1/mandates/m1", json={"amount": 1}, headers=headers)
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_input"
    assert "/v1/trust" not in c.get("/openapi.json", headers=headers).json()["paths"]
    assert len(c.get("/.well-known/jwks.json").json()["keys"]) == 1
