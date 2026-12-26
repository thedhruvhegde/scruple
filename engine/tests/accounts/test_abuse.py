"""Abuse controls on account keys: a per-key token bucket on `/v1/keys/verify` and the
usage routes (smaller for free-plan keys), and a cap on active free-plan keys per
tenant."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest

from scruple.accounts.api import KEY_LIMITS
from scruple.accounts.plans import PlanName
from scruple.accounts.service import AccountService, FreeKeyLimitError
from scruple.auth.keys import ScryptParams
from scruple.auth.limits import Limits
from scruple.auth.ratelimit import InMemoryBuckets, Limit
from scruple.clock import SteppingClock
from scruple.storage import SQLiteStorage
from tests.accounts._support import T0, Server, make_server

MANY = Limit(per_minute=1_000_000, burst=1_000_000)


@pytest.fixture
def server() -> Iterator[Server]:
    """The gate's own per-address limits out of the way: only the per-key ones apply,
    on a stopped clock (no refill mid-test, however slow the run)."""
    buckets = InMemoryBuckets(monotonic=lambda: 0.0)
    limits = Limits(default=MANY, anonymous=MANY, auth_failures=MANY, backend=buckets)
    yield from make_server(limits)


def test_free_keys_are_rate_limited_per_key_on_verify(server: Server) -> None:
    free_a, free_b = server.issue("free-a", "free"), server.issue("free-b", "free")
    paid = server.issue("paid", "growth")
    burst = KEY_LIMITS["verify"][0].burst
    for _ in range(burst):
        assert server.http.post("/v1/keys/verify", json={"key": free_a}).status_code == 200
    r = server.http.post("/v1/keys/verify", json={"key": free_a})
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
    # Another key has its own bucket; a paid key's bucket is larger.
    assert server.http.post("/v1/keys/verify", json={"key": free_b}).status_code == 200
    for _ in range(burst + 1):
        assert server.http.post("/v1/keys/verify", json={"key": paid}).status_code == 200


def test_usage_routes_share_a_per_key_bucket(server: Server) -> None:
    key = server.issue("free-a", "free")
    h = {"X-Scrumple-Key": key}
    burst = KEY_LIMITS["usage"][0].burst
    for i in range(burst):
        path = "/v1/usage/statement" if i % 2 else "/v1/usage"
        assert server.http.get(path, headers=h).status_code == 200
    ev = {
        "meter": "guard_checks",
        "quantity": 1,
        "occurred_at": T0.isoformat(),
        "idempotency_key": "x",
    }
    assert server.http.post("/v1/usage", json={"events": [ev]}, headers=h).status_code == 429
    assert server.http.get("/v1/usage", headers=h).status_code == 429
    # A bad key is a 401 as before (the gate's per-address limits throttle guessing).
    assert server.http.get("/v1/usage", headers={"X-Scrumple-Key": "nope"}).status_code == 401


def test_free_key_cap_per_tenant() -> None:
    db = SQLiteStorage(":memory:")
    svc = AccountService(
        db, SteppingClock(T0, timedelta(milliseconds=1)), ScryptParams(n=1024), max_free_keys=2
    )
    k1, _, _ = svc.issue_key("acct-a", "ops")
    svc.issue_key("acct-b", "ops")
    with pytest.raises(FreeKeyLimitError, match="2 active unsubscribed keys"):
        svc.issue_key("acct-c", "ops")
    svc.issue_key("paid", "ops", plan=PlanName.GROWTH)  # paid accounts are not capped
    svc.issue_key("paid", "ops")  # nor their extra keys
    svc.issue_key("acct-t2", "ops", tenant="other")  # another tenant has its own cap
    assert svc.free_keys("default") == 2
    svc.revoke_key(k1.key_id, "ops")
    svc.issue_key("acct-c", "ops")  # a revoked key frees a slot
    svc.set_plan("acct-b", PlanName.STARTUP, "ops")  # an upgrade frees one too
    svc.issue_key("acct-d", "ops")
    assert svc.free_keys("default") == 2
    db.close()


def test_free_key_cap_from_env_and_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCRUPLE_ACCOUNTS_MAX_FREE_KEYS", "1")
    gen = make_server()
    server = next(gen)
    try:
        server.issue("acct-a", "free")
        r = server.http.post("/v1/keys", json={"account": "acct-b"}, headers=server.admin)
        assert r.status_code == 409 and "unsubscribed keys" in r.json()["detail"]
        server.issue("acct-c", "startup")
    finally:
        gen.close()
