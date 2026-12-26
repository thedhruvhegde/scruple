"""The client side: key verification with a signed 24-hour cache and a safe fallback,
fire-and-forget usage reporting, and how the CI gate and the Guard kit use them. Every
request goes to the in-process app or to a transport that fails; none leaves the test."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from scruple.accounts.plans import Meter, PlanName
from scruple.accounts.remote import (
    API_KEY_ENV,
    OFFLINE_ENV,
    KeyCache,
    KeyVerifier,
    UsageReporter,
    offline_plan,
    reporter_from_env,
)
from scruple.ci import plans as ci_plans
from scruple.client import Client
from scruple.guard.kit.metering import MemoryUsageStore
from scruple.guard.kit.metering import Meter as GuardMeter
from scruple.guard.kit.plans import Plan as GuardPlan
from tests.accounts._support import T0, TRUST, Server, failing_factory

ONLINE: dict[str, str] = {"SCRUMPLE_API_URL": "https://api.test", **TRUST}


class Clock:
    def __init__(self) -> None:
        self.t = T0

    def __call__(self):  # type: ignore[no-untyped-def]
        return self.t


def _verifier(server: Server, tmp_path: Path, clock: Clock | None = None) -> KeyVerifier:
    return KeyVerifier(
        env=ONLINE,
        client_factory=server.client,
        cache=KeyCache(tmp_path / "cache.json"),
        clock=clock or Clock(),
    )


def test_verify_online_then_cached_for_24_hours(server: Server, tmp_path: Path) -> None:
    secret = server.issue("acme", "growth")
    clock = Clock()
    v = _verifier(server, tmp_path, clock)
    s = v.verify(secret)
    assert (s.plan, s.source, s.account_id) == (PlanName.GROWTH, "api", "acme")
    assert s.remaining["ci_cases"] is not None and s.verified
    assert server.calls == ["https://api.test"]
    clock.t += timedelta(hours=23)
    assert v.verify(secret).source == "cache" and len(server.calls) == 1  # no network
    clock.t += timedelta(hours=2)
    assert v.verify(secret).source == "api" and len(server.calls) == 2
    body = (tmp_path / "cache.json").read_text()
    assert secret not in body and '"token"' in body  # keyed by a hash, never the key


def test_network_failure_uses_the_cached_plan_else_startup(server: Server, tmp_path: Path) -> None:
    secret = server.issue("acme", "startup")
    clock = Clock()
    cache = KeyCache(tmp_path / "cache.json")
    KeyVerifier(env=ONLINE, client_factory=server.client, cache=cache, clock=clock).verify(secret)
    clock.t += timedelta(days=30)  # stale
    down = KeyVerifier(
        env=ONLINE,
        client_factory=failing_factory(httpx.ConnectError("down")),
        cache=cache,
        clock=clock,
    )
    s = down.verify(secret)
    assert (s.plan, s.source) == (PlanName.STARTUP, "stale-cache") and "could not verify" in s.note
    nocache = KeyVerifier(
        env=ONLINE,
        client_factory=failing_factory(httpx.ReadTimeout("slow")),
        cache=KeyCache(tmp_path / "other.json"),
        clock=clock,
    )
    s = nocache.verify(secret)
    assert (s.plan, s.source) == (PlanName.STARTUP, "fallback") and "Startup limits" in s.note
    assert not s.verified


def test_a_5xx_or_junk_answer_is_a_failure_not_a_verdict(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "down"})

    def factory(base_url: str, timeout: float) -> Client:
        return Client(
            http_client=httpx.Client(base_url=base_url, transport=httpx.MockTransport(handler))
        )

    key = "scr_growth_0123456789abcdef_" + "A" * 43
    v = KeyVerifier(env=ONLINE, client_factory=factory, cache=KeyCache(tmp_path / "c.json"))
    assert v.verify(key).source == "fallback"


def test_rejected_key_is_invalid_and_drops_the_cache(server: Server, tmp_path: Path) -> None:
    secret = server.issue()
    clock = Clock()
    v = _verifier(server, tmp_path, clock)
    v.verify(secret)
    parsed_id = secret[: len("scr_growth_") + 16]
    assert server.http.delete(f"/v1/keys/{parsed_id}", headers=server.admin).status_code == 200
    clock.t += timedelta(days=2)
    s = v.verify(secret)
    assert s.plan is None and s.source == "invalid"
    assert v.cache.get(secret) is None
    # A string that is not an account key never reaches the network.
    calls = len(server.calls)
    assert v.verify("scr_growth_" + "a" * 16).plan is None and len(server.calls) == calls


def test_tampered_or_foreign_cache_entries_are_ignored(server: Server, tmp_path: Path) -> None:
    """The cache holds the server's signed token: an edit, or another key's entry,
    does not verify and counts as no cache (the next answer comes from the API)."""
    import base64
    import hashlib

    a, b = server.issue("acme", "free"), server.issue("bigco", "enterprise")
    cache = KeyCache(tmp_path / "cache.json")
    clock = Clock()
    v = KeyVerifier(env=ONLINE, client_factory=server.client, cache=cache, clock=clock)
    v.verify(a)
    raw = json.loads((tmp_path / "cache.json").read_text())
    (entry,) = raw["entries"].values()
    h, p, sig = entry["token"].split(".")
    claims = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
    claims["plan"] = "enterprise"  # an upgrade by hand
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    entry["token"] = f"{h}.{forged}.{sig}"
    (tmp_path / "cache.json").write_text(json.dumps(raw))
    calls = len(server.calls)
    assert v.verify(a).plan is PlanName.FREE and len(server.calls) == calls + 1
    v.verify(b)
    raw = json.loads((tmp_path / "cache.json").read_text())
    b_entry = raw["entries"][hashlib.sha256(b.encode()).hexdigest()]
    raw["entries"] = {k: b_entry for k in raw["entries"]}  # b's entry under a's name
    (tmp_path / "cache.json").write_text(json.dumps(raw))
    down = KeyVerifier(
        env=ONLINE,
        client_factory=failing_factory(httpx.ConnectError("down")),
        cache=cache,
        clock=clock,
    )
    s = down.verify(a)  # b's enterprise answer is not a's, even with the network down
    assert (s.plan, s.source) == (PlanName.STARTUP, "fallback")
    (tmp_path / "cache.json").write_text("not json")
    assert cache.get(a) is None


def test_offline_mode_reads_the_shape_and_never_calls(tmp_path: Path) -> None:
    def boom(base_url: str, timeout: float) -> Client:
        raise AssertionError("offline mode called the network")

    v = KeyVerifier(env={OFFLINE_ENV: "1"}, client_factory=boom)
    assert v.verify("scr_growth_" + "a" * 16).plan is PlanName.GROWTH
    assert v.verify("scr_enterprise_0123456789abcdef_" + "A" * 43).plan is PlanName.ENTERPRISE
    assert v.verify("nope").plan is None
    assert offline_plan("scr_free_" + "a" * 16) is None  # the old stub never had free keys


# --- usage reporting -----------------------------------------------------------------


def test_reporter_batches_and_survives_an_outage(server: Server) -> None:
    secret = server.issue("acme", "growth")
    down = UsageReporter(
        secret, env=ONLINE, client_factory=failing_factory(httpx.ConnectError("x")), batch_size=2
    )
    for i in range(3):
        down.add(Meter.GUARD_CHECKS, 1, idempotency_key=f"g-{i}", occurred_at=T0)
    assert down.flush() is False and down.pending == 3  # nothing lost, nothing raised
    up = UsageReporter(secret, env=ONLINE, client_factory=server.client, batch_size=2)
    up._pending = list(down._pending)  # the same events, as after a reconnect
    assert up.flush() is True and up.pending == 0 and up.sent == 3
    up._pending = list(down._pending)  # sent twice: the idempotency keys make it harmless
    assert up.flush() is True
    rep = server.client().account_usage(secret)
    assert rep.meter(Meter.GUARD_CHECKS).used == 3
    up.add("not-a-meter")  # a caller bug is logged, never raised
    assert up.pending == 0


def test_background_reporter_flushes_on_close(server: Server) -> None:
    secret = server.issue("acme", "growth")
    r = UsageReporter(
        secret, env=ONLINE, client_factory=server.client, background=True, flush_interval=60
    )
    r.add(Meter.REDTEAM_RUNS, 1, occurred_at=T0)
    r.close()
    assert r.pending == 0
    assert server.client().account_usage(secret).meter("redteam_runs").used == 1


def test_reporter_from_env() -> None:
    key = "scr_growth_0123456789abcdef_" + "A" * 43
    assert reporter_from_env({API_KEY_ENV: key, OFFLINE_ENV: "1"}) is None
    assert reporter_from_env({}) is None
    assert reporter_from_env({API_KEY_ENV: "scr_growth_" + "a" * 16}) is None  # stub shape
    assert isinstance(reporter_from_env({API_KEY_ENV: key}), UsageReporter)


# --- the CI gate and the Guard kit ------------------------------------------------------


def _online(monkeypatch: pytest.MonkeyPatch, server: Server, tmp_path: Path) -> None:
    import scruple.accounts.remote as remote

    monkeypatch.delenv(OFFLINE_ENV, raising=False)
    monkeypatch.setenv("SCRUMPLE_API_URL", "https://api.test")
    monkeypatch.setenv("SCRUMPLE_KEY_CACHE", str(tmp_path / "cache.json"))
    monkeypatch.setattr(remote, "default_client_factory", server.client)


def test_ci_resolve_plan_online(
    server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _online(monkeypatch, server, tmp_path)
    key = server.issue("acme", "growth")
    ent = ci_plans.resolve_plan({API_KEY_ENV: key})
    assert ent.limits is ci_plans.GROWTH and ent.note == ""
    # The stub's shapes are not keys online.
    with pytest.raises(ci_plans.PlanRequiredError, match="not a valid key"):
        ci_plans.resolve_plan({API_KEY_ENV: "scr_growth_" + "a" * 16})
    with pytest.raises(ci_plans.PlanRequiredError, match="has no subscription"):
        ci_plans.resolve_plan({API_KEY_ENV: server.issue("new", "free")})
    ent = ci_plans.resolve_plan({API_KEY_ENV: server.issue("big", "enterprise")})
    assert ent.limits is ci_plans.ENTERPRISE


def test_ci_resolve_plan_with_billing_down(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import scruple.accounts.remote as remote

    monkeypatch.delenv(OFFLINE_ENV, raising=False)
    monkeypatch.setenv("SCRUMPLE_KEY_CACHE", str(tmp_path / "cache.json"))
    monkeypatch.setattr(remote, "default_client_factory", failing_factory(httpx.ConnectError("x")))
    # A key issued before its account subscribed keeps the old prefix: an outage must not
    # stop that customer's run.
    for word in ("growth", "free"):
        ent = ci_plans.resolve_plan({API_KEY_ENV: f"scr_{word}_0123456789abcdef_" + "A" * 43})
        assert ent.limits is ci_plans.STARTUP and "Startup limits" in ent.note


def test_ci_reports_cases(server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _online(monkeypatch, server, tmp_path)
    key = server.issue("acme", "growth")
    assert ci_plans.report_ci_cases(2_400, "ci:r:1:gh-1-1", {API_KEY_ENV: key})
    assert ci_plans.report_ci_cases(2_400, "ci:r:1:gh-1-1", {API_KEY_ENV: key})  # rerun of a send
    assert server.client().account_usage(key).meter("ci_cases").used == 2_400
    assert not ci_plans.report_ci_cases(0, "ci:x", {API_KEY_ENV: key})
    monkeypatch.setenv(OFFLINE_ENV, "1")
    assert not ci_plans.report_ci_cases(5, "ci:y", {API_KEY_ENV: key})


def test_guard_meter_reports_checks_off_the_check_path(server: Server) -> None:
    key = server.issue("acme", "growth")
    reporter = UsageReporter(key, env=ONLINE, client_factory=server.client)
    m = GuardMeter(
        GuardPlan("t", 1, ci_plans_price()),
        MemoryUsageStore(),
        api_key=key,
        clock=lambda: T0,
        reporter=reporter,
    )
    assert [m.record().status for _ in range(3)] == ["free_tier", "metered", "metered"]
    assert reporter.pending == 3  # queued, not sent, during the checks
    assert reporter.flush()
    assert server.client().account_usage(key).meter("guard_checks").used == 3


def test_guard_meter_with_billing_down_never_fails_a_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import scruple.accounts.remote as remote

    monkeypatch.delenv(OFFLINE_ENV, raising=False)
    monkeypatch.setenv("SCRUMPLE_KEY_CACHE", str(tmp_path / "cache.json"))
    monkeypatch.setattr(remote, "default_client_factory", failing_factory(httpx.ConnectError("x")))
    key = "scr_growth_0123456789abcdef_" + "A" * 43
    m = GuardMeter(
        GuardPlan("t", 1, ci_plans_price()), MemoryUsageStore(), api_key=key, clock=lambda: T0
    )
    assert m.reporter is not None
    assert [m.record().status for _ in range(2)] == ["free_tier", "metered"]
    m.reporter.close()  # the last attempt fails quietly
    assert m.reporter.pending == 2


def test_guard_meter_drops_a_rejected_key(
    server: Server, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _online(monkeypatch, server, tmp_path)

    def meter(key: str) -> GuardMeter:
        m = GuardMeter(
            GuardPlan("t", 0, ci_plans_price()),
            MemoryUsageStore(),
            api_key=key,
            clock=lambda: T0,
            reporter=None,
        )
        assert m.has_api_key and m.key_check is not None  # a key until the API answers
        m.key_check.join(10)
        return m

    never_issued = meter("scr_growth_0123456789abcdef_" + "A" * 43)
    assert not never_issued.has_api_key and never_issued.record().status == "over_free_tier"
    good = meter(server.issue("acme", "growth"))
    assert good.has_api_key and good.record().status == "metered"


def ci_plans_price() -> Decimal:
    from scruple.accounts.plans import GUARD_PRICE_PER_CHECK_USD

    return GUARD_PRICE_PER_CHECK_USD


def test_ci_run_meters_the_cases_it_replayed(
    server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scruple.ci.cli import _report_cases
    from scruple.usage.meter import cases_of
    from tests.ci_support import cached_run

    run = cached_run("good")
    ran = {d.decision_id for d in run.scorecard.decisions}
    expected = sum(cases_of(r) for r in run.gate.decisions() if r.decision.decision_id in ran)
    assert expected > 0
    _online(monkeypatch, server, tmp_path)
    key = server.issue("acme", "growth")
    monkeypatch.setenv(API_KEY_ENV, key)
    monkeypatch.setenv("GITHUB_RUN_ID", "77")
    _report_cases(run.gate, run.scorecard)
    _report_cases(run.gate, run.scorecard)  # the same CI run reporting twice
    assert server.client().account_usage(key).meter("ci_cases").used == expected
