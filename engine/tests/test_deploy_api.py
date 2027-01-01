"""The hosted API's edge (docs/DEPLOY_API.md): /healthz and /readyz, CORS locked to
configured origins, the client address from trusted proxy headers only, the extra
per-address limits and refused-key counting on the account-key routes, credentials
scrubbed from logs, buffered Stripe usage flushed on shutdown, and
scripts/smoke_api.py against a real server. SQLite, in-memory Stripe; no network."""

from __future__ import annotations

import io
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient

from scruple.api.app import create_app
from scruple.api.edge import TrustedProxyMiddleware, cors_origins, run_shutdown_hooks
from scruple.api.health import PROBE_PATHS, check_signing_keys
from scruple.auth.keys import ApiKeyService, ScryptParams
from scruple.auth.limits import ACCOUNT_KEY_PATHS, Limits
from scruple.auth.ratelimit import Limit
from scruple.auth.rbac import Role, key_permissions
from scruple.billing.stripe import StripeBillingClient
from scruple.billing.sync import sync_catalog
from scruple.clock import SteppingClock
from scruple.gate.config import GateConfig
from scruple.logging import JsonFormatter, TextFormatter, configure_logging, redact
from scruple.service import AgentGate
from scruple.settings import Settings, SettingsError, load_settings
from scruple.storage import SQLiteStorage
from tests.stripe_selfserve_fake import KEY, FakeStripe

ROOT = Path(__file__).resolve().parent.parent
FAST = ScryptParams(n=1024)
WHSEC = "whsec_deploy_test_0123456789"
SITE = "https://www.scrumple.org"
CONSOLE = "https://api.scrumple.org"
MANY = Limit(per_minute=1_000_000, burst=1_000_000)


def _gate(clock: Any = None) -> AgentGate:
    g = AgentGate(SQLiteStorage(":memory:"), clock or SteppingClock(), GateConfig(n_cases=500))
    g.bootstrap_baseline()
    return g


def _admin(g: AgentGate) -> tuple[ApiKeyService, dict[str, str]]:
    keys = ApiKeyService(g.storage, params=FAST, permissions_for=key_permissions)
    _, tok = keys.create("ops", [], "local-admin", roles=[Role.RISK_ADMIN])
    return keys, {"Authorization": f"Bearer {tok.get_secret_value()}"}


def _app(settings: Settings | None = None, **kw: Any) -> TestClient:
    return TestClient(create_app(_gate(), settings=settings or Settings(), **kw))


# --- settings ------------------------------------------------------------------------


def test_edge_settings_defaults_are_closed() -> None:
    s = Settings()
    assert s.cors_origins == "" and s.client_ip_header is None
    assert s.forwarded_trusted_hops == 0 and s.ready_require_stripe is False


@pytest.mark.parametrize(
    "value",
    ["*", "https://*.scrumple.org", "www.scrumple.org", "https://a.org/path", "https://a.org,*"],
)
def test_cors_origins_refuse_wildcards_and_paths(value: str) -> None:
    with pytest.raises(SettingsError):
        load_settings(env={"SCRUPLE_CORS_ORIGINS": value})


def test_cors_origins_parse() -> None:
    s = load_settings(env={"SCRUPLE_CORS_ORIGINS": f"{SITE},{CONSOLE},http://localhost:8080"})
    assert cors_origins(s.cors_origins) == (SITE, CONSOLE, "http://localhost:8080")


@pytest.mark.parametrize(
    ("name", "value"),
    [("SCRUPLE_CLIENT_IP_HEADER", "X Real IP"), ("SCRUPLE_FORWARDED_TRUSTED_HOPS", "9")],
)
def test_proxy_settings_are_bounded(name: str, value: str) -> None:
    with pytest.raises(SettingsError):
        load_settings(env={name: value})


# --- /healthz and /readyz ------------------------------------------------------------


def test_probe_paths_are_never_rate_limited() -> None:
    assert {"/healthz", "/readyz", "/health", "/ready"} == set(PROBE_PATHS)
    c = _app(limits=Limits(anonymous=Limit(per_minute=1, burst=1)))
    assert all(c.get("/healthz").status_code == 200 for _ in range(5))
    assert all(c.get("/readyz").status_code == 200 for _ in range(3))


def test_readyz_names_every_check_and_stripe_is_optional_by_default() -> None:
    r = _app().get("/readyz")
    assert r.status_code == 200, r.text
    checks = r.json()["checks"]
    assert set(checks) == {"database", "migrations", "audit_chain", "stripe", "signing_keys"}
    assert checks["stripe"] == {"ok": True, "detail": "not configured (billing routes answer 503)"}
    assert _app().get("/healthz").json() == {"status": "ok"}


def test_readyz_fails_without_stripe_when_required() -> None:
    r = _app(Settings(ready_require_stripe=True)).get("/readyz")
    assert r.status_code == 503 and r.json()["status"] == "not_ready"
    assert r.json()["checks"]["stripe"]["ok"] is False
    assert _app(Settings(ready_require_stripe=True)).get("/ready").status_code == 200


def test_readyz_needs_the_webhook_secret_too_when_required() -> None:
    only_key = load_settings(
        env={"SCRUPLE_STRIPE_SECRET_KEY": KEY, "SCRUPLE_READY_REQUIRE_STRIPE": "true"}
    )
    r = _app(only_key, stripe_transport=FakeStripe().transport()).get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"]["stripe"]["detail"] == "secret key set, webhook secret not set"
    both = load_settings(
        env={
            "SCRUPLE_STRIPE_SECRET_KEY": KEY,
            "SCRUPLE_STRIPE_WEBHOOK_SECRET": WHSEC,
            "SCRUPLE_READY_REQUIRE_STRIPE": "true",
        }
    )
    c = _app(both, stripe_transport=FakeStripe().transport())
    r = c.get("/readyz")
    assert r.status_code == 200, r.text
    assert r.json()["checks"]["stripe"] == {"ok": True, "detail": "configured"}
    assert KEY not in r.text and WHSEC not in r.text


def test_readyz_fails_on_a_refused_stripe_key_even_when_optional() -> None:
    live = "sk_live_" + "x" * 24  # live key without stripe_allow_live
    s = load_settings(env={"SCRUPLE_STRIPE_SECRET_KEY": live})
    r = _app(s).get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"]["stripe"] == {"ok": False, "detail": "secret key refused"}
    assert live not in r.text


def test_signing_key_rings_are_checked_by_name_only() -> None:
    good = "k1:" + "A" * 43  # 32 bytes, base64url
    ok = check_signing_keys(
        {
            "SCRUPLE_APPROVAL_LINK_KEYS": good,
            "SCRUPLE_FIELD_KEYS": good,
            "SCRUPLE_CONSOLE_SECRET": "c" * 40,
        }
    )
    assert ok.ok and ok.detail == "loaded: approval_links, field_keys, console_secret"
    assert check_signing_keys({}).detail == "loaded: none set"
    bad = check_signing_keys(
        {"SCRUPLE_APPROVAL_LINK_KEYS": "k1:short", "SCRUPLE_CONSOLE_SECRET": "short"}
    )
    assert not bad.ok and bad.detail == "malformed: approval_links, console_secret"
    assert "short" not in bad.detail.replace("malformed", "")


def test_readyz_fails_on_a_malformed_key_ring(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCRUPLE_FIELD_KEYS", "not-a-ring")
    r = _app().get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"]["signing_keys"] == {"ok": False, "detail": "malformed: field_keys"}


# --- CORS ------------------------------------------------------------------------------


def _preflight(c: TestClient, origin: str, path: str = "/v1/keys/verify") -> Any:
    return c.options(
        path,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-scrumple-key",
        },
    )


def test_cors_allows_only_the_configured_origins() -> None:
    c = _app(Settings(cors_origins=f"{SITE},{CONSOLE}"))
    for origin in (SITE, CONSOLE):
        r = _preflight(c, origin)
        assert r.status_code == 200, r.text
        assert r.headers["access-control-allow-origin"] == origin
        assert "access-control-allow-credentials" not in r.headers
        assert "x-scrumple-key" in r.headers["access-control-allow-headers"].lower()
    for origin in ("https://evil.example", "https://scrumple.org.evil.example", "null"):
        r = _preflight(c, origin)
        assert r.status_code == 400
        assert "access-control-allow-origin" not in r.headers
    simple = c.get("/healthz", headers={"Origin": SITE})
    assert simple.headers["access-control-allow-origin"] == SITE
    other = c.get("/healthz", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in other.headers


def test_no_cors_headers_without_configured_origins() -> None:
    c = _app()
    r = c.get("/healthz", headers={"Origin": SITE})
    assert "access-control-allow-origin" not in r.headers
    assert "access-control-allow-origin" not in _preflight(c, SITE).headers


# --- trusted proxy headers ---------------------------------------------------------------


def _client_of(header: str | None, hops: int, headers: list[tuple[bytes, bytes]]) -> Any:
    return TrustedProxyMiddleware(lambda *_: None, header=header, hops=hops).client_of(headers)  # type: ignore[arg-type]


def test_client_address_from_a_single_trusted_header() -> None:
    h = [(b"fly-client-ip", b"203.0.113.9"), (b"x-forwarded-for", b"198.51.100.1")]
    assert _client_of("Fly-Client-IP", 0, h) == ("203.0.113.9", None)
    assert _client_of("Fly-Client-IP", 0, [(b"fly-client-ip", b"not-an-ip")]) == (None, None)
    assert _client_of(None, 0, h) == (None, None)  # nothing configured: nothing believed


def test_client_address_from_x_forwarded_for_counts_from_the_right() -> None:
    spoofed = [
        (b"x-forwarded-for", b"6.6.6.6, 203.0.113.9"),  # client wrote 6.6.6.6
        (b"x-forwarded-proto", b"https"),
    ]
    assert _client_of(None, 1, spoofed) == ("203.0.113.9", "https")
    two = [(b"x-forwarded-for", b"6.6.6.6, 203.0.113.9, 10.0.0.2")]
    assert _client_of(None, 2, two) == ("203.0.113.9", None)
    assert _client_of(None, 3, [(b"x-forwarded-for", b"203.0.113.9")]) == (None, None)
    assert _client_of(None, 1, [(b"x-forwarded-for", b"2001:db8::1")])[0] == "2001:db8::1"
    assert _client_of(None, 1, [(b"x-forwarded-proto", b"gopher")]) == (None, None)


def test_rate_limits_count_per_forwarded_client() -> None:
    lim = Limits(default=MANY, anonymous=Limit(per_minute=1, burst=2), auth_failures=MANY)
    c = _app(Settings(forwarded_trusted_hops=1), limits=lim)

    def get(ip: str) -> int:
        return int(c.get("/version", headers={"X-Forwarded-For": f"1.1.1.1, {ip}"}).status_code)

    assert [get("203.0.113.1") for _ in range(3)] == [200, 200, 429]
    assert get("203.0.113.2") == 200  # another client behind the same proxy
    # Without trusted hops every client is the proxy's one address.
    c2 = _app(limits=Limits(default=MANY, anonymous=Limit(per_minute=1, burst=2)))
    codes = [
        c2.get("/version", headers={"X-Forwarded-For": f"9.9.9.{i}"}).status_code for i in range(3)
    ]
    assert codes == [200, 200, 429]


# --- account-key routes: their own bucket, refused keys counted ---------------------------


def test_account_key_routes_have_a_per_address_bucket() -> None:
    assert ACCOUNT_KEY_PATHS == ("/v1/keys/verify", "/v1/usage")
    s = load_settings(
        env={"SCRUPLE_RATE_LIMIT_ACCOUNT_PER_MINUTE": "1", "SCRUPLE_RATE_LIMIT_ACCOUNT_BURST": "2"}
    )
    lim = Limits.from_settings(s)
    assert dict(lim.paths) == dict.fromkeys(ACCOUNT_KEY_PATHS, Limit(1, 2))
    lim = Limits(default=MANY, anonymous=MANY, auth_failures=MANY, paths=lim.paths)
    c = _app(limits=lim)
    codes = [c.get("/v1/usage").status_code for _ in range(3)]
    assert codes == [401, 401, 429]
    assert c.get("/version").status_code == 200  # other routes keep their own bucket
    r = c.post("/v1/keys/verify", json={"key": "nope"})
    assert r.status_code == 401  # a separate bucket per route


def test_refused_account_keys_count_as_failed_authentication() -> None:
    lim = Limits(
        default=MANY,
        anonymous=MANY,
        auth_failures=Limit(per_minute=1, burst=3),
        paths=dict.fromkeys(ACCOUNT_KEY_PATHS, MANY),
    )
    c = _app(limits=lim)
    bad = "scr_free_0123456789abcdef_" + "A" * 43
    codes = [c.post("/v1/keys/verify", json={"key": bad}).status_code for _ in range(4)]
    assert codes == [401, 401, 401, 429]
    assert c.get("/v1/usage", headers={"X-Scrumple-Key": bad}).status_code == 429


def test_body_size_limit_applies_to_account_routes() -> None:
    c = _app(Settings(max_body_bytes=1024))
    r = c.post("/v1/usage", content=b"{" + b" " * 2048 + b"}", headers={"X-Scrumple-Key": "x"})
    assert r.status_code == 413


# --- no secrets in logs ---------------------------------------------------------------------

ACCOUNT_SECRET = "Q" * 43
SECRETS = {
    "stripe": "sk_live_51HxyzABCDEFGHijklmnop",
    "restricted": "rk_test_51HxyzABCDEFGHijklmnop",
    "webhook": "whsec_abcdefGHIJKL0123456789",
    "account": f"scr_growth_0123456789abcdef_{ACCOUNT_SECRET}",
    "gate": f"scr_fedcba9876543210_{'z' * 43}",
    "bearer": "Bearer eyJhbGciOi.eyJzdWIiOi.sig-_abc",
    "url": "postgresql://scruple:hunter2-pw@db:5432/scruple",
}


@pytest.mark.parametrize("name", sorted(SECRETS))
def test_redact_removes_each_credential(name: str) -> None:
    out = redact(f"before {SECRETS[name]} after")
    assert "[REDACTED]" in out
    assert out.startswith("before ") and out.endswith(" after")
    for leaked in (
        "51HxyzABCDEF",
        "abcdefGHIJKL",
        ACCOUNT_SECRET,
        "z" * 43,
        "hunter2",
        "eyJzdWIiOi",
    ):
        assert leaked not in out


def test_an_approval_link_does_not_reach_the_log() -> None:
    line = redact('{"path": "/v1/approve/abc.DEF-123_x", "status": 200}')
    assert line == '{"path": "/v1/approve/[REDACTED]", "status": 200}'


def test_redact_keeps_public_key_ids_and_plain_text() -> None:
    assert redact(SECRETS["account"]) == "scr_growth_0123456789abcdef_[REDACTED]"
    assert redact(SECRETS["gate"]) == "scr_fedcba9876543210_[REDACTED]"
    plain = "key scr_free_0123456789abcdef revoked; sk_test_ is a prefix; https://host/path"
    assert redact(plain) == plain


@pytest.mark.parametrize("fmt", [JsonFormatter, TextFormatter])
def test_formatters_scrub_messages_extras_and_tracebacks(fmt: type[logging.Formatter]) -> None:
    logger = logging.getLogger("tests.deploy.redaction")
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(fmt())
    logger.addHandler(handler)
    logger.propagate = False
    try:
        logger.warning("stripe said no to %s", SECRETS["stripe"], extra={"key": SECRETS["account"]})
        try:
            raise ValueError(f"bad webhook secret {SECRETS['webhook']} for {SECRETS['url']}")
        except ValueError:
            logger.exception("failed with %s", SECRETS["bearer"])
    finally:
        logger.removeHandler(handler)
    text = stream.getvalue()
    assert text.count("[REDACTED]") >= 4
    for value in SECRETS.values():
        assert value not in text
    assert "hunter2" not in text and ACCOUNT_SECRET not in text


def test_request_log_never_carries_keys() -> None:
    stream = io.StringIO()
    handler = configure_logging("INFO", "json", stream)
    try:
        g = _gate()
        _, admin = _admin(g)
        c = TestClient(create_app(g, settings=Settings()))
        r = c.post("/v1/keys", json={"account": "acme"}, headers=admin)
        assert r.status_code == 201
        secret = r.json()["secret"]
        c.post("/v1/keys/verify", json={"key": secret})
        c.get("/v1/usage", headers={"X-Scrumple-Key": secret})
        c.get(f"/v1/usage?key={secret}")  # a key in a URL is logged by path only
    finally:
        logging.getLogger().removeHandler(handler)
    text = stream.getvalue()
    lines = [json.loads(x) for x in text.splitlines() if x.strip()]
    assert any(x.get("path") == "/v1/keys/verify" for x in lines)
    assert secret not in text and admin["Authorization"].split()[1] not in text


# --- graceful shutdown flushes buffered Stripe usage --------------------------------------------


def test_shutdown_hooks_all_run_even_if_one_fails() -> None:
    ran: list[str] = []

    def boom() -> None:
        raise RuntimeError("x")

    run_shutdown_hooks([lambda: ran.append("a"), boom, lambda: ran.append("b")])
    assert ran == ["a", "b"]


def test_shutdown_sends_usage_still_buffered_for_stripe() -> None:
    fake = FakeStripe()
    with StripeBillingClient(KEY, transport=fake.transport()) as client:
        sync_catalog(client, dry_run=False)
    from scruple.auth.authn import Authenticator
    from scruple.clock import SystemClock

    g = _gate(SystemClock())  # usage times are checked against the real clock
    keys, admin = _admin(g)

    settings = load_settings(
        env={"SCRUPLE_STRIPE_SECRET_KEY": KEY, "SCRUPLE_STRIPE_WEBHOOK_SECRET": WHSEC}
    )
    app = create_app(
        g,
        settings=settings,
        auth=Authenticator(keys),
        limits=Limits(default=MANY, anonymous=MANY, auth_failures=MANY),
        stripe_transport=fake.transport(),
    )
    from scruple.billing.outbox import MeteringWorker, OutboxSender

    sink = app.state.accounts.sink
    assert isinstance(sink, MeteringWorker)  # durable outbox + background sender
    assert sink.close in app.state.shutdown_hooks
    senders = [getattr(j, "__self__", None) for j in sink.jobs]
    sender = next(s for s in senders if isinstance(s, OutboxSender))
    sender._customer_for = lambda account: "cus_Shutdown1" if account == "acme" else None
    with TestClient(app) as c:
        r = c.post("/v1/keys", json={"account": "acme"}, headers=admin)
        secret = r.json()["secret"]
        event = {
            "meter": "guard_checks",
            "quantity": 7,
            "occurred_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "idempotency_key": "shutdown-1",
        }
        r = c.post("/v1/usage", json={"events": [event]}, headers={"X-Scrumple-Key": secret})
        assert r.json() == {"accepted": 1, "duplicates": 0}
    # Leaving the client runs the app's lifespan shutdown, as SIGTERM does under gunicorn:
    # the worker makes a last pass, so nothing written to the outbox is left unsent.
    sent = list(fake.meter_events.values())
    assert [(e["event_name"], int(e["payload"]["value"])) for e in sent] == [
        ("scrumple_guard_checks", 7)
    ]
    g.storage.close()


# --- scripts/smoke_api.py against a real server ---------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def live() -> Iterator[tuple[str, str]]:
    from scruple.clock import SystemClock

    g = _gate(SystemClock())  # the smoke test sends usage stamped now
    _, admin = _admin(g)
    port = _free_port()
    app = create_app(g, settings=Settings(cors_origins=SITE))
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None, access_log=False)
    )
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    deadline = time.monotonic() + 30
    while not server.started:
        assert time.monotonic() < deadline, "server did not start"
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}", admin["Authorization"].split()[1]
    finally:
        server.should_exit = True
        t.join(timeout=10)
        g.storage.close()


def _smoke_module() -> Any:
    import importlib.util

    spec = importlib.util.spec_from_file_location("smoke_api", ROOT / "scripts" / "smoke_api.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["smoke_api"] = module  # dataclasses resolve annotations through it
    spec.loader.exec_module(module)
    return module


def test_smoke_api_passes_end_to_end(
    live: tuple[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    url, admin_key = live
    code = _smoke_module().main([url, "--admin-key", admin_key, "--cors-origin", SITE])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "9/9 passed" in out and "FAIL" not in out
    for step in ("healthz", "readyz", "cors", "create account + key", "verify key"):
        assert f"PASS  {step}" in out
    assert "post usage" in out and "revoke key" in out
    assert admin_key not in out and "scr_free_" in out  # key ids only, never secrets


def test_smoke_api_fails_with_a_bad_admin_key(
    live: tuple[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    url, _ = live
    code = _smoke_module().main([url, "--admin-key", "scr_0123456789abcdef_" + "A" * 43])
    out = capsys.readouterr().out
    assert code == 1
    assert "FAIL  create account + key" in out and "HTTP 401" in out
    assert "verify key" not in out  # stops once there is no key to use


def test_smoke_api_needs_an_admin_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SCRUMPLE_ADMIN_KEY", raising=False)
    with pytest.raises(SystemExit) as e:
        _smoke_module().main(["http://127.0.0.1:1"])
    assert e.value.code == 2
    with pytest.raises(SystemExit):
        _smoke_module().main(["ftp://x", "--admin-key", "k"])


def test_smoke_api_reports_an_unreachable_server(capsys: pytest.CaptureFixture[str]) -> None:
    code = _smoke_module().main(
        [f"http://127.0.0.1:{_free_port()}", "--admin-key", "k", "--timeout", "2"]
    )
    assert code == 1
    assert "FAIL  healthz" in capsys.readouterr().out


# --- deploy files: Render blueprint, compose, image, runbook ------------------------------------

RENDER = ROOT / "deploy" / "render" / "render.yaml"
COMPOSE = ROOT / "docker-compose.prod.yml"
RUNBOOK = ROOT / "docs" / "DEPLOY_API.md"
# Variables the server reads outside `Settings` (key rings, the console secret).
EXTRA_ENV = {
    "SCRUPLE_CONSOLE_SECRET",
    "SCRUPLE_APPROVAL_LINK_KEYS",
    "SCRUPLE_FIELD_KEYS",
    "SCRUPLE_TOKEN_KEYS",
}


def _setting_env_names() -> set[str]:
    return {"SCRUPLE_" + name.upper() for name in Settings.model_fields}


def _yaml(path: Path) -> dict[str, Any]:
    import yaml

    data = yaml.safe_load(path.read_text())
    assert isinstance(data, dict)
    return data


def test_runbook_documents_every_setting_and_the_essentials() -> None:
    text = RUNBOOK.read_text()
    missing = sorted(n for n in _setting_env_names() | EXTRA_ENV if f"`{n}`" not in text)
    # Grouped rows name pairs as `SCRUPLE_X_PER_MINUTE` / `_BURST`.
    missing = [
        n
        for n in missing
        if not (
            n.endswith("_BURST") and f"`{n.removesuffix('_BURST')}_PER_MINUTE` / `_BURST`" in text
        )
    ]
    assert missing == []
    for must in (
        "https://api.scrumple.org/v1/billing/webhook",
        "CNAME",
        "scruple keys create --subject founder --role risk_admin --scope admin",
        "Rolling back",
        "backup.sh",
        "RENDER_DEPLOY_HOOK_URL",
        "SCRUMPLE_SMOKE_ADMIN_KEY",
        "scripts/smoke_api.py",
    ):
        assert must in text, must


def test_render_blueprint_shape() -> None:
    bp = _yaml(RENDER)
    (svc,) = bp["services"]
    (db,) = bp["databases"]
    assert svc["type"] == "web" and svc["runtime"] == "image"
    assert svc["healthCheckPath"] == "/readyz"
    assert svc["domains"] == ["api.scrumple.org"]
    assert svc["image"]["url"].startswith("ghcr.io/")
    assert db["postgresMajorVersion"] == "16" and db["ipAllowList"] == []
    env = {e["key"]: e for e in svc["envVars"]}
    assert env["SCRUPLE_DATABASE_URL"]["fromDatabase"]["name"] == db["name"]
    assert env["PORT"]["value"] == env["SCRUPLE_API_PORT"]["value"] == "8000"
    unknown = {k for k in env if k.startswith("SCRUPLE_")} - _setting_env_names() - EXTRA_ENV
    assert unknown == set()
    for secret in ("SCRUPLE_STRIPE_SECRET_KEY", "SCRUPLE_STRIPE_WEBHOOK_SECRET"):
        assert env[secret] == {"key": secret, "sync": False}
    for generated in ("SCRUPLE_CONSOLE_SECRET", "SCRUPLE_METRICS_TOKEN"):
        assert env[generated]["generateValue"] is True
    # Every value Render is given would load.
    plain = {k: v["value"] for k, v in env.items() if "value" in v and k.startswith("SCRUPLE_")}
    s = load_settings(env=plain)
    assert s.ready_require_stripe and s.tls_terminated and s.forwarded_trusted_hops == 1
    assert s.rate_limit_backend == "database" and s.cors_origins
    assert int(plain["SCRUPLE_WEB_GRACEFUL_TIMEOUT"]) < svc["maxShutdownDelaySeconds"]


def test_compose_prod_shape() -> None:
    c = _yaml(COMPOSE)
    api, pg = c["services"]["api"], c["services"]["postgres"]
    assert api["read_only"] is True and api["tmpfs"] == ["/tmp"] and api["cap_drop"] == ["ALL"]
    assert "ports" not in pg  # Postgres only on the compose network
    assert api["ports"] == ["127.0.0.1:${API_PORT:-8000}:8000"]
    assert api["depends_on"]["postgres"]["condition"] == "service_healthy"
    names = {k for k in api["environment"] if k.startswith("SCRUPLE_")}
    assert names - _setting_env_names() - EXTRA_ENV == set()
    assert c["services"]["caddy"]["profiles"] == ["tls"]
    assert (ROOT / "deploy" / "compose" / "Caddyfile").is_file()
    assert ".env.prod" in (ROOT / ".gitignore").read_text().split()
    assert ".env.prod" in (ROOT / ".dockerignore").read_text().split()


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI not installed")
def test_compose_prod_config_is_valid_and_needs_a_password() -> None:
    base = {k: v for k, v in os.environ.items() if k != "POSTGRES_PASSWORD"}
    cmd = ["docker", "compose", "-f", str(COMPOSE), "config", "--format", "json"]
    out = subprocess.run(
        cmd,
        cwd=ROOT,
        env={**base, "POSTGRES_PASSWORD": "pw-from-env"},
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0 and "is not a docker command" in out.stderr:
        pytest.skip("docker compose plugin not installed")
    assert out.returncode == 0, out.stderr
    cfg = json.loads(out.stdout)
    assert cfg["services"]["api"]["environment"]["SCRUPLE_DATABASE_PASSWORD"] == "pw-from-env"
    assert "caddy" not in cfg["services"]  # only with --profile tls
    refused = subprocess.run(cmd, cwd=ROOT, env=base, capture_output=True, text=True, check=False)
    assert refused.returncode != 0 and "POSTGRES_PASSWORD" in refused.stderr


def test_image_health_check_uses_healthz() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "/healthz'" in dockerfile and "/health'" not in dockerfile


def test_request_log_names_the_forwarded_client() -> None:
    stream = io.StringIO()
    handler = configure_logging("INFO", "json", stream)
    try:
        c = _app(Settings(forwarded_trusted_hops=1))
        c.get("/healthz", headers={"X-Forwarded-For": "6.6.6.6, 203.0.113.7"})
    finally:
        logging.getLogger().removeHandler(handler)
    lines = [json.loads(x) for x in stream.getvalue().splitlines() if x.strip()]
    req = next(x for x in lines if x.get("path") == "/healthz")
    assert req["client"] == "203.0.113.7"
