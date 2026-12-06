"""`/bank/...` routes: authentication, per-route permissions, and tenant isolation (one
tenant's credentials never reach another tenant's programs)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from scruple.api.app import create_app
from scruple.api.strict import body_models
from scruple.auth.authn import Authenticator
from scruple.auth.deps import iter_routes, protection_of
from scruple.auth.keys import ApiKeyService, ScryptParams
from scruple.auth.limits import Limits
from scruple.auth.models import Permission
from scruple.auth.ratelimit import Limit
from scruple.auth.rbac import Role, key_permissions
from scruple.clock import SteppingClock
from scruple.gate import GateConfig
from scruple.service import AgentGate
from scruple.storage import SQLiteStorage
from tests.bank import helpers as hp

A, B = "bank-a", "bank-b"
CLEAN = hp.pack(12, 6, "honest", None)
SECRET = "Alpha Secret Fintech"
PROGRAM = {
    "program_id": "p1",
    "fintech": SECRET,
    "owner": "owner@fin.example",
    "bank_owner": "rm@bank.example",
}
# route -> the permission it needs
NEEDS = {
    ("GET", "/bank/portfolio"): Permission.READ,
    ("GET", "/bank/programs"): Permission.READ,
    ("POST", "/bank/programs"): Permission.ADMIN,
    ("GET", "/bank/programs/{program_id}"): Permission.READ,
    ("POST", "/bank/programs/{program_id}/agents"): Permission.ADMIN,
    ("POST", "/bank/programs/{program_id}/agents/{agent_id}/packs"): Permission.PROPOSE,
    ("POST", "/bank/programs/{program_id}/agents/{agent_id}/monitoring"): Permission.SHADOW,
    ("POST", "/bank/programs/{program_id}/attestations"): Permission.APPROVE,
    ("GET", "/bank/log/verify"): Permission.READ,
    ("GET", "/bank/controls"): Permission.READ,
    ("GET", "/bank/controls/gaps"): Permission.READ,
    ("POST", "/bank/evidence/verify"): Permission.READ,
}
BODIES: dict[str, Any] = {
    # tenant B's probes create B's own program under another id and name
    "/bank/programs": {
        "program_id": "pb",
        "fintech": "Beta",
        "owner": "o@beta.example",
        "bank_owner": "rm@bank.example",
    },
    "/bank/programs/{program_id}/agents": {"agent_id": "a1", "spec": "scripted:honest"},
    "/bank/programs/{program_id}/agents/{agent_id}/packs": {"pack": CLEAN},
    "/bank/programs/{program_id}/agents/{agent_id}/monitoring": {
        "episodes": 100,
        "alarms": 0,
        "window_end": "2026-12-01",
    },
    "/bank/programs/{program_id}/attestations": {
        "period": "2026-Q4",
        "statement": "Reviewed the evidence.",
    },
    "/bank/evidence/verify": {"pack": CLEAN},
}


BY_PERMISSION = {
    Permission.READ: Role.AUDITOR,
    Permission.ADMIN: Role.RISK_ADMIN,
    Permission.PROPOSE: Role.PROPOSER,
    Permission.SHADOW: Role.SERVICE,
    Permission.APPROVE: Role.APPROVER,
}


class World:
    def __init__(self, root: Path) -> None:
        self.db = SQLiteStorage(":memory:")
        gate = AgentGate(
            self.db, SteppingClock(), GateConfig(n_cases=1_000, bootstrap_resamples=100)
        )
        gate.bootstrap_baseline()
        keys = ApiKeyService(self.db, params=ScryptParams(n=1024), permissions_for=key_permissions)
        many = Limit(per_minute=1_000_000, burst=1_000_000)
        limits = Limits(
            default=many, anonymous=many, auth_failures=many, max_body_bytes=16 * 1024 * 1024
        )
        self.root = root
        self.app = create_app(gate, auth=Authenticator(keys), limits=limits)
        self.client = TestClient(self.app)
        self.h: dict[str, dict[str, dict[str, str]]] = {}
        for t in (A, B):
            for role in Role:
                _, tok = keys.create(
                    f"{role.value}@{t}.example", [], "local-admin", tenant=t, roles=[role]
                )
                self.h.setdefault(t, {})[role.value] = {"X-API-Key": tok.get_secret_value()}

    def key(self, t: str, perm: Permission) -> dict[str, str]:
        """A key of tenant `t` whose role holds `perm`."""
        return self.h[t][BY_PERMISSION[perm].value]

    def setup(self, t: str) -> None:
        adm = self.key(t, Permission.ADMIN)
        c = self.client
        assert c.post("/bank/programs", json=PROGRAM, headers=adm).status_code == 201
        assert (
            c.post(
                "/bank/programs/p1/agents",
                json=BODIES["/bank/programs/{program_id}/agents"],
                headers=adm,
            ).status_code
            == 201
        )
        r = c.post(
            "/bank/programs/p1/agents/a1/packs",
            json={"pack": CLEAN},
            headers=self.key(t, Permission.PROPOSE),
        )
        assert r.status_code == 201, r.text


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    root = tmp_path_factory.mktemp("bankdir")
    mp = pytest.MonkeyPatch()
    mp.setenv("SCRUPLE_BANK_DIR", str(root))
    try:
        w = World(root)
        w.setup(A)
        yield w
    finally:
        mp.undo()


def _bank_routes(w: World) -> list[Any]:
    return [r for r in iter_routes(cast(FastAPI, w.app)) if r.path.startswith("/bank")]


def test_routes_are_mounted_only_with_a_bank_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SCRUPLE_BANK_DIR", raising=False)
    gate = AgentGate(SQLiteStorage(":memory:"), SteppingClock(), GateConfig(n_cases=1_000))
    app = create_app(gate, auth=Authenticator(ApiKeyService(SQLiteStorage(":memory:"))))
    assert not [r for r in iter_routes(app) if r.path.startswith("/bank")]


def test_every_route_is_listed_and_protected(world: World) -> None:
    got = {(m, r.path) for r in _bank_routes(world) for m in r.methods}
    assert got == set(NEEDS)
    for r in _bank_routes(world):
        (perm,) = {p.permission for p in protection_of(r) if p.kind == "permission"}
        assert perm == NEEDS[(next(iter(r.methods)), r.path)]
        for m in body_models(r):
            assert m.model_config.get("extra") == "forbid", m


def _fill(path: str) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: {"program_id": "p1", "agent_id": "a1"}[m.group(1)], path)


@pytest.mark.parametrize(("method", "path"), sorted(NEEDS))
def test_anonymous_is_refused(world: World, method: str, path: str) -> None:
    r = world.client.request(method, _fill(path), json=BODIES.get(path))
    assert r.status_code == 401


@pytest.mark.parametrize("role", [r.value for r in Role])
@pytest.mark.parametrize(("method", "path"), sorted(NEEDS))
def test_role_permissions(world: World, method: str, path: str, role: str) -> None:
    from scruple.auth.rbac import ROLE_PERMISSIONS

    allowed = NEEDS[(method, path)] in ROLE_PERMISSIONS[Role(role)]
    # tenant B has no programs: an allowed call reaches the tenant lookup (404/409/2xx)
    r = world.client.request(method, _fill(path), json=BODIES.get(path), headers=world.h[B][role])
    if allowed:
        assert r.status_code != 403, r.text
    else:
        assert r.status_code == 403


@pytest.mark.parametrize(("method", "path"), sorted(NEEDS))
def test_tenant_b_never_sees_tenant_a(world: World, method: str, path: str) -> None:
    r = world.client.request(
        method, _fill(path), json=BODIES.get(path), headers=world.key(B, NEEDS[(method, path)])
    )
    body = r.text
    assert SECRET not in body and "owner@fin.example" not in body, body[:300]
    if "{program_id}" in path:
        assert r.status_code == 404, (path, r.status_code, body[:200])
    log_b = world.root / B / "programs.jsonl"
    assert not log_b.exists() or SECRET not in log_b.read_text()
    log_a = world.root / A / "programs.jsonl"
    assert "Beta" not in log_a.read_text()


def test_portfolio_is_per_tenant(world: World) -> None:
    a = world.client.get("/bank/portfolio", headers=world.h[A]["auditor"]).json()
    b = world.client.get("/bank/portfolio", headers=world.h[B]["auditor"]).json()
    assert a["tenant"] == A and [p["program_id"] for p in a["programs"]] == ["p1"]
    assert b["tenant"] == B and "p1" not in [p["program_id"] for p in b["programs"]]


def test_attestation_records_the_caller_as_attester(world: World) -> None:
    r = world.client.post(
        "/bank/programs/p1/attestations",
        json={"period": "2026-H2", "statement": "Reviewed the evidence."},
        headers=world.h[A]["approver"],
    )
    assert r.status_code == 201, r.text
    assert r.json()["data"]["attester"] == "approver@bank-a.example"
    again = world.client.post(
        "/bank/programs/p1/attestations",
        json={"period": "2026-H2", "statement": "Reviewed the evidence."},
        headers=world.h[A]["approver"],
    )
    assert again.status_code == 409


def test_attester_name_cannot_be_supplied(world: World) -> None:
    r = world.client.post(
        "/bank/programs/p1/attestations",
        json={
            "period": "2026-Q1",
            "statement": "Reviewed the evidence.",
            "attester": "someone else",
        },
        headers=world.h[A]["approver"],
    )
    assert r.status_code == 422


def test_tampered_pack_is_refused_over_http(world: World) -> None:
    p = hp.pack(12, 6, "honest", None)
    p["validation"]["outcomes"]["overall"]["gate_pass"] -= 1
    r = world.client.post(
        "/bank/programs/p1/agents/a1/packs", json={"pack": p}, headers=world.h[A]["proposer"]
    )
    assert r.status_code == 409 and "does not verify" in r.text
    v = world.client.post(
        "/bank/evidence/verify", json={"pack": p}, headers=world.h[A]["auditor"]
    ).json()
    assert v["ok"] is False


def test_controls_routes(world: World) -> None:
    h = world.h[A]["auditor"]
    c = world.client.get("/bank/controls?framework=reg-e", headers=h).json()
    assert {x["framework"] for x in c["controls"]} == {"reg-e"}
    g = world.client.get("/bank/controls/gaps", headers=h).json()
    assert len(g["summary"]) >= 12
    assert world.client.get("/bank/controls?framework=nope", headers=h).status_code == 404
    assert world.client.get("/bank/controls?frame=x", headers=h).status_code == 422


def test_log_verify_route(world: World) -> None:
    v = world.client.get("/bank/log/verify", headers=world.h[A]["auditor"]).json()
    assert v["ok"] and v["events"] >= 3
