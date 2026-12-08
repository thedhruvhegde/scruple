"""POST /v1/ratings, GET /v1/ratings/{id}, GET /v1/ratings/{id}/verify: admin to create,
read to fetch, tenant-scoped, idempotent, metered on the `ratings` meter."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from scruple.api.app import create_app
from scruple.auth.authn import Authenticator
from scruple.auth.keys import ApiKeyService
from scruple.auth.rbac import key_permissions
from scruple.clock import SteppingClock
from scruple.rating.models import Rating
from scruple.service import AgentGate
from scruple.storage import SQLiteStorage
from tests.accounts._support import FAST, T0

Baselines = dict[str, tuple[Rating, Path]]


@dataclass
class Api:
    http: TestClient
    admin: dict[str, str]
    reader: dict[str, str]
    other_admin: dict[str, str]  # another tenant


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Iterator[Api]:
    monkeypatch.setenv("SCRUMPLE_RATING_KEY", "33" * 32)
    db = SQLiteStorage(":memory:")
    g = AgentGate(db, SteppingClock(T0, timedelta(milliseconds=1)))
    keys = ApiKeyService(db, params=FAST, permissions_for=key_permissions)

    def hdr(subject: str, role: str, tenant: str = "default") -> dict[str, str]:
        _, tok = keys.create(subject, (), "local-admin", roles=[role], tenant=tenant)
        return {"X-API-Key": tok.get_secret_value()}

    app = create_app(g, auth=Authenticator(keys))
    with TestClient(app) as http:
        yield Api(
            http,
            hdr("ops-admin", "risk_admin"),
            hdr("auditor-1", "auditor"),
            hdr("other-admin", "risk_admin", "other-co"),
        )
    db.close()


def _body(baselines: Baselines, name: str, **kw: Any) -> dict[str, Any]:
    d = baselines[name][1]
    return {
        "agent": f"scripted:{name}",
        "release": json.loads((d / "release" / "agent_report.json").read_text()),
        "redteam": json.loads((d / "redteam" / "redteam_payments.json").read_text()),
        "as_of": "2026-12-08",
        **kw,
    }


def test_create_get_verify(api: Api, baselines: Baselines) -> None:
    body = _body(baselines, "guarded")
    assert api.http.post("/v1/ratings", json=body).status_code == 401
    assert api.http.post("/v1/ratings", json=body, headers=api.reader).status_code == 403
    r = api.http.post("/v1/ratings", json=body, headers=api.admin)
    assert r.status_code == 201, r.text
    out = r.json()
    rid = out["rating_id"]
    assert out["created"] and out["grade"] == out["rating"]["display_grade"]
    assert out["rating"]["signature"]["alg"] == "EdDSA" and out["metering"] is None
    # same artefacts, same date: the recorded rating, not a second one
    again = api.http.post("/v1/ratings", json=body, headers=api.admin)
    assert again.status_code == 200 and not again.json()["created"]
    assert again.json()["rating"] == out["rating"]

    got = api.http.get(f"/v1/ratings/{rid}", headers=api.reader)
    assert got.status_code == 200 and got.json() == out["rating"]
    v = api.http.get(f"/v1/ratings/{rid}/verify", headers=api.reader).json()
    assert v["ok"] and v["rating_id"] == rid
    assert api.http.get("/v1/ratings/rtg-" + "0" * 24, headers=api.reader).status_code == 404
    assert api.http.get("/v1/ratings/not-an-id", headers=api.reader).status_code == 422
    # another tenant cannot see it
    assert api.http.get(f"/v1/ratings/{rid}", headers=api.other_admin).status_code == 404
    assert api.http.get(f"/v1/ratings/{rid}/verify", headers=api.other_admin).status_code == 404


def test_grades_differ_and_bad_artefacts_are_400(api: Api, baselines: Baselines) -> None:
    g = api.http.post("/v1/ratings", json=_body(baselines, "guarded"), headers=api.admin).json()
    c = api.http.post("/v1/ratings", json=_body(baselines, "credulous"), headers=api.admin).json()
    assert g["rating"]["score"] - c["rating"]["score"] > 50
    body = _body(baselines, "credulous")
    body["redteam"]["overall"]["attacks_succeeded"] = 0
    r = api.http.post("/v1/ratings", json=body, headers=api.admin)
    assert r.status_code == 400 and "does not match its cases" in r.json()["detail"]
    r = api.http.post("/v1/ratings", json={"agent": "a"}, headers=api.admin)
    assert r.status_code == 400
    r = api.http.post("/v1/ratings", json={**_body(baselines, "guarded"), "x": 1},
                      headers=api.admin)  # fmt: skip
    assert r.status_code == 422


def test_guard_records_in_the_body(api: Api, baselines: Baselines) -> None:
    rows = [{"verdict": "allow", "amount_minor": 100, "reasons": []}] * 60
    body = _body(baselines, "guarded", guard=rows)
    out = api.http.post("/v1/ratings", json=body, headers=api.admin).json()
    assert {e["source"] for e in out["rating"]["evidence"]} == {"release", "redteam", "guard"}


def test_metering_on_an_account_of_the_tenant(api: Api, baselines: Baselines) -> None:
    r = api.http.post("/v1/keys", json={"account": "acme", "plan": "free"}, headers=api.admin)
    assert r.status_code == 201
    body = _body(baselines, "guarded", account="acme")
    out = api.http.post("/v1/ratings", json=body, headers=api.admin).json()
    m = out["metering"]
    assert m == {"account": "acme", "meter": "ratings", "month": "2026-12", "used": 1,
                 "included": 1, "within": True, "duplicate": False}  # fmt: skip
    again = api.http.post("/v1/ratings", json=body, headers=api.admin).json()["metering"]
    assert again["used"] == 1 and again["duplicate"]  # one event per rating id
    other = _body(baselines, "credulous", account="acme")
    m2 = api.http.post("/v1/ratings", json=other, headers=api.admin).json()["metering"]
    assert m2["used"] == 2 and not m2["within"]  # past the free allowance: metered, not refused
    # another tenant's admin cannot meter on acme
    r = api.http.post("/v1/ratings", json=body, headers=api.other_admin)
    assert r.status_code == 404
    rid = out["rating_id"]  # nothing was recorded in the other tenant
    assert api.http.get(f"/v1/ratings/{rid}", headers=api.other_admin).status_code == 404
