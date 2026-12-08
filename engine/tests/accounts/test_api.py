"""The /v1/keys and /v1/usage routes: admin-only key management, account-key auth for
verify and usage, idempotent batch ingest, and the typed client's methods."""

from __future__ import annotations

from datetime import timedelta

import pytest

from scruple.accounts.keys import parse_account_key
from scruple.accounts.plans import GROWTH, Meter, PlanName
from scruple.client import ForbiddenError, UnauthorizedError
from tests.accounts._support import T0, Server


def _ev(key: str, qty: int = 1, meter: str = "ci_cases") -> dict[str, object]:
    return {"meter": meter, "quantity": qty, "occurred_at": T0.isoformat(), "idempotency_key": key}


def test_key_management_is_admin_only(server: Server) -> None:
    c = server.http
    body = {"account": "acme", "plan": "growth"}
    assert c.post("/v1/keys", json=body).status_code == 401
    assert c.post("/v1/keys", json=body, headers=server.reader).status_code == 403
    assert c.get("/v1/keys", headers=server.reader).status_code == 403
    assert (
        c.delete("/v1/keys/scr_growth_0000000000000000", headers=server.reader).status_code == 403
    )

    r = c.post("/v1/keys", json=body, headers=server.admin)
    assert r.status_code == 201
    out = r.json()
    assert out["account"]["plan"] == "growth" and out["secret"].startswith(out["key"]["key_id"])
    listed = c.get("/v1/keys", headers=server.admin).json()
    assert [k["key_id"] for k in listed] == [out["key"]["key_id"]]
    assert "secret" not in str(listed) and "scrypt" not in str(listed)
    assert c.get("/v1/keys?account=other", headers=server.admin).json() == []
    assert c.get("/v1/keys?acount=acme", headers=server.admin).status_code == 422  # typo
    r = c.delete(f"/v1/keys/{out['key']['key_id']}", headers=server.admin)
    assert r.status_code == 200 and r.json()["revoked_at"] is not None
    assert c.delete("/v1/keys/scr_growth_0000000000000000", headers=server.admin).status_code == 404
    assert c.post("/v1/keys", json={**body, "extra": 1}, headers=server.admin).status_code == 422
    bad = {"account": "Not An Id", "plan": "growth"}
    assert c.post("/v1/keys", json=bad, headers=server.admin).status_code == 422


def test_verify_returns_plan_limits_and_remaining(server: Server) -> None:
    secret = server.issue("acme", "growth")
    c = server.http
    r = c.post("/v1/keys/verify", json={"key": secret})
    assert r.status_code == 200
    v = r.json()
    assert v["valid"] and v["plan"] == "growth" and v["account_id"] == "acme"
    assert v["limits"]["ci_max_cases_per_run"] == GROWTH.ci_max_cases_per_run
    assert v["limits"]["monthly"]["ci_cases"] == GROWTH.included(Meter.CI_CASES)
    ci = next(m for m in v["usage"]["meters"] if m["meter"] == "ci_cases")
    assert ci["used"] == 0 and ci["remaining"] == GROWTH.included(Meter.CI_CASES)
    for bad in ("nope", secret[:-2] + "zz", "scr_growth_" + "0" * 16):
        r = c.post("/v1/keys/verify", json={"key": bad})
        assert r.status_code == 401 and r.json()["detail"] == "invalid account key"
    # The account key is not a gate credential.
    assert c.get("/rules", headers={"X-API-Key": secret}).status_code == 401


def test_usage_ingest_is_idempotent_and_reported_by_month(server: Server) -> None:
    secret = server.issue("acme", "startup")
    c = server.http
    h = {"X-Scrumple-Key": secret}
    batch = {"events": [_ev("run-1", 120), _ev("run-2", 80), _ev("g-1", 5, "guard_checks")]}
    assert c.post("/v1/usage", json=batch).status_code == 401
    assert c.post("/v1/usage", json=batch, headers={"X-Scrumple-Key": "nope"}).status_code == 401
    r = c.post("/v1/usage", json=batch, headers=h)
    assert r.status_code == 200 and r.json() == {"accepted": 3, "duplicates": 0}
    r = c.post("/v1/usage", json=batch, headers=h)  # a retry
    assert r.json() == {"accepted": 0, "duplicates": 3}
    rep = c.get("/v1/usage", headers=h).json()
    assert rep["month"] == "2026-12" and rep["plan"] == "startup"
    used = {m["meter"]: m["used"] for m in rep["meters"]}
    used_want = {"ci_cases": 200, "guard_checks": 5, "redteam_runs": 0, "audit_runs": 0}
    assert used == used_want | {"ratings": 0}
    nov = c.get("/v1/usage?month=2026-11", headers=h).json()
    assert all(m["used"] == 0 for m in nov["meters"])
    assert c.get("/v1/usage?month=2026-13", headers=h).status_code == 422
    assert c.get("/v1/usage?month=2026-12").status_code == 401
    assert c.post("/v1/usage", json={"events": []}, headers=h).status_code == 422
    future = {"events": [{**_ev("f"), "occurred_at": (T0 + timedelta(days=9)).isoformat()}]}
    assert c.post("/v1/usage", json=future, headers=h).status_code == 422
    naive = {"events": [{**_ev("n"), "occurred_at": "2026-12-08T12:00:00"}]}
    assert c.post("/v1/usage", json=naive, headers=h).status_code == 422
    assert c.post("/v1/usage", json={"events": [_ev("x", -1)]}, headers=h).status_code == 422
    assert (
        c.post("/v1/usage", json={"events": [_ev("x", 1, "gpu_hours")]}, headers=h).status_code
        == 422
    )


def test_revoked_key_stops_working(server: Server) -> None:
    secret = server.issue()
    parsed = parse_account_key(secret)
    assert parsed is not None
    key_id = parsed[0]
    c = server.http
    assert c.post("/v1/keys/verify", json={"key": secret}).status_code == 200
    assert c.delete(f"/v1/keys/{key_id}", headers=server.admin).status_code == 200
    assert c.post("/v1/keys/verify", json={"key": secret}).status_code == 401
    assert c.get("/v1/usage", headers={"X-Scrumple-Key": secret}).status_code == 401


def test_typed_client_methods(server: Server) -> None:
    admin = server.client(api_key=server.admin["X-API-Key"])
    created = admin.create_account_key("acme", plan="growth", description="ci")
    assert created.key.description == "ci" and created.account.plan is PlanName.GROWTH
    assert [k.key_id for k in admin.account_keys()] == [created.key.key_id]
    anon = server.client()
    v = anon.verify_account_key(created.secret)
    assert v.plan is PlanName.GROWTH and v.usage.meter(Meter.CI_CASES).used == 0
    from scruple.accounts.models import UsageIn

    ev = UsageIn(meter=Meter.AUDIT_RUNS, quantity=1, occurred_at=T0, idempotency_key="a-1")
    assert anon.report_usage(created.secret, [ev, ev]).accepted == 1
    assert anon.account_usage(created.secret).meter("audit_runs").over == 1
    assert admin.revoke_account_key(created.key.key_id).revoked_at is not None
    with pytest.raises(UnauthorizedError):
        anon.verify_account_key(created.secret)
    with pytest.raises(ForbiddenError):
        server.client(api_key=server.reader["X-API-Key"]).account_keys()
