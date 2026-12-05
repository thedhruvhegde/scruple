"""The HTTP API under hostile callers: authentication on every route, tenant isolation
(two tenants), out-of-range ids, NaN bodies, security headers, CORS.

Finding covered: F-09 (the imported-shadow routes took an unbounded `version` that
reached the database driver). The broad cross-tenant sweep over every route lives in
`tests/test_tenancy_api.py`; this file keeps a focused two-tenant check on the
objects a customer cares about most (rules, decisions, reports, episodes, audit).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from scruple.api.app import create_app
from scruple.api.strict import takes_body
from scruple.auth.authn import Authenticator
from scruple.auth.deps import iter_routes, protection_of
from scruple.auth.keys import ApiKeyService, ScryptParams
from scruple.auth.limits import Limits
from scruple.auth.ratelimit import Limit
from scruple.auth.rbac import Role, key_permissions
from scruple.clock import SteppingClock
from scruple.domain import RuleSpec
from scruple.gate import GateConfig
from scruple.registry import Provenance
from scruple.service import AgentGate
from scruple.sim.library import GOOD_RULE
from scruple.storage import SQLiteStorage

A, B = "sec-a", "sec-b"
CFG = GateConfig(n_cases=1_000, bootstrap_resamples=100, canary_n_cases=1_000)


class World:
    def __init__(self) -> None:
        self.db = SQLiteStorage(":memory:")
        root = AgentGate(self.db, SteppingClock(), CFG)
        root.bootstrap_baseline()
        keys = ApiKeyService(self.db, params=ScryptParams(n=1024), permissions_for=key_permissions)
        many = Limit(per_minute=1_000_000, burst=1_000_000)
        app = create_app(
            root,
            auth=Authenticator(keys),
            limits=Limits(default=many, anonymous=many, auth_failures=many),
        )
        self.app = app
        self.client = TestClient(app, raise_server_exceptions=False)
        self.roles: dict[str, dict[Role, dict[str, str]]] = {}
        for t in (A, B):
            for role in Role:
                _, tok = keys.create(f"{role.value}-{t}", [], "local-admin", tenant=t, roles=[role])
                self.roles.setdefault(t, {})[role] = {"X-API-Key": tok.get_secret_value()}
        # a risk admin (read, approve, admin) per tenant
        self.h = {t: self.roles[t][Role.RISK_ADMIN] for t in (A, B)}
        # tenant A owns a rule with decisions
        a = AgentGate(self.db.for_tenant(A), SteppingClock(), CFG)
        a.bootstrap_baseline()
        spec = RuleSpec.model_validate(GOOD_RULE.model_dump(mode="json"))
        rv = a.propose("a-secret-rule", spec, "owner-a", Provenance(agent_id=f"proposer-{A}"))
        self.decisions = [r.decision.decision_id for r in a.evaluate(rv.rule_id, rv.version, "x")]
        self.rule = rv.rule_id


@pytest.fixture(scope="module")
def world() -> Iterator[World]:
    w = World()
    yield w
    w.db.close()


def test_tenant_b_cannot_read_tenant_a_objects(world: World) -> None:
    w, rid = world, world.rule
    assert w.decisions
    a_paths = [f"/rules/{rid}", *(f"/decisions/{d}" for d in w.decisions),
               *(f"/decisions/{d}/report" for d in w.decisions),
               f"/shadow/rules/{rid}/versions/1"]  # fmt: skip
    for path in a_paths:
        assert w.client.get(path, headers=w.h[A]).status_code == 200, path
        r = w.client.get(path, headers=w.h[B])
        assert r.status_code in (403, 404), (path, r.status_code)
        assert rid not in r.text or r.status_code == 404
    for path in ("/rules", "/decisions"):
        r = w.client.get(path, headers=w.h[B])
        assert r.status_code == 200 and rid not in r.text
        assert not any(d in r.text for d in w.decisions)
    # B's audit chain is its own: verifying it never mentions A's head or rule
    a_head = w.client.get("/audit/verify", headers=w.h[A]).json()
    b_head = w.client.get("/audit/verify", headers=w.h[B]).json()
    assert a_head != b_head and rid not in str(b_head)


def test_tenant_b_cannot_act_on_tenant_a_rule(world: World) -> None:
    w, rid = world, world.rule
    for path, body in [
        (f"/rules/{rid}/versions/1/approve", None),
        (f"/rules/{rid}/versions/1/evaluate", None),
        (f"/rules/{rid}/rollback", {"reason": "cross-tenant"}),
    ]:
        for role in Role:
            r = w.client.post(path, json=body, headers=w.roles[B][role])
            assert r.status_code in (403, 404, 409), (path, role, r.status_code, r.text[:200])
    versions = w.client.get(f"/rules/{rid}", headers=w.h[A]).json()
    assert [v["status"] for v in versions] == ["proposed"] or all(
        v["status"] != "approved" for v in versions
    )


def test_episode_rows_are_isolated_per_tenant_and_ids_are_parameters(world: World) -> None:
    from datetime import UTC, datetime

    from scruple.storage.episodes import EpisodeRow

    store = world.db.episodes
    evil = "ep-1'; DROP TABLE episodes; --"
    now = datetime(2026, 1, 1, tzinfo=UTC)
    store.insert_episode(EpisodeRow(tenant_id=A, episode_id=evil, kind="dispute", seed=7,
                                    case_type=None, nonce=0, created_at=now))  # fmt: skip
    store.append_call(A, evil, 1, "get_case' OR '1'='1", '{"x": "\' OR 1=1 --"}', now)
    assert store.get_episode(A, evil) is not None
    assert store.get_episode(B, evil) is None
    assert store.calls(B, evil) == []
    assert store.calls(A, evil)[0]["tool"] == "get_case' OR '1'='1"
    assert store.count_episodes(B) == 0 and store.count_episodes(A) >= 1
    with pytest.raises(ValueError):
        world.db.for_tenant("x' OR '1'='1")  # tenant ids are validated, never interpolated


def test_every_non_public_route_requires_credentials(world: World) -> None:
    app = cast(FastAPI, world.app)
    checked = 0
    for route in iter_routes(app):
        kinds = {r.kind for r in protection_of(route)}
        if kinds & {"public", "signed"} or "permission" not in kinds:
            continue  # public probes, signed webhooks, self-authenticating routes
        path = route.path.replace("{version}", "1")
        for part in ("rule_id", "decision_id", "job_id", "name", "episode_id", "filter_id",
                     "endpoint_id", "delivery_id", "token", "path"):  # fmt: skip
            path = path.replace("{" + part + "}", "x").replace("{" + part + ":path}", "x")
        for method in sorted(route.methods or ()):
            if method in ("HEAD", "OPTIONS"):
                continue
            r = world.client.request(method, path)
            assert r.status_code in (401, 403), (method, path, r.status_code)
            bad = world.client.request(method, path, headers={"X-API-Key": "sk_live_forged"})
            assert bad.status_code in (401, 403), (method, path, bad.status_code)
            checked += 1
    assert checked > 30


@pytest.mark.parametrize("version", ["0", "-1", str(2**63), str(2**70), "1e3", "NaN"])
@pytest.mark.parametrize("tail", ["imported", "imported/history"])
def test_imported_shadow_versions_are_bounded(world: World, version: str, tail: str) -> None:
    """F-09: an out-of-range version reached SQLite and came back as a 500."""
    r = world.client.get(
        f"/shadow/rules/{world.rule}/versions/{version}/{tail}", headers=world.h[A]
    )
    assert r.status_code == 422, (version, r.status_code, r.text[:200])


def test_nan_and_infinity_in_any_body_is_never_a_500(world: World) -> None:
    app = cast(FastAPI, world.app)
    for route in iter_routes(app):
        if "POST" not in (route.methods or set()) or not takes_body(route):
            continue
        path = route.path
        for part in ("rule_id", "decision_id", "job_id", "name", "endpoint_id", "filter_id"):
            path = path.replace("{" + part + "}", "x")
        path = path.replace("{version}", "1")
        for raw in ('{"x": NaN}', '{"x": Infinity, "y": [-Infinity]}', "[NaN]"):
            for role in Role:
                hdr = {**world.roles[A][role], "content-type": "application/json"}
                r = world.client.post(path, content=raw.encode(), headers=hdr)
                assert r.status_code != 500, (path, raw, role, r.status_code, r.text[:200])


def test_security_headers_and_no_cors(world: World) -> None:
    r = world.client.get("/version", headers={"Origin": "https://evil.example"})
    h = {k.lower(): v for k, v in r.headers.items()}
    assert h.get("x-content-type-options") == "nosniff"
    assert "frame-ancestors 'none'" in h.get("content-security-policy", "") or h.get(
        "x-frame-options", ""
    ).upper() in ("DENY", "SAMEORIGIN")
    assert "access-control-allow-origin" not in h
    r = world.client.get("/openapi.json")
    assert r.status_code == 401  # the schema is for authenticated readers only
    assert world.client.get("/docs").status_code in (401, 404)


def test_errors_do_not_leak_internals(world: World) -> None:
    r = world.client.get("/decisions/does-not-exist", headers=world.h[A])
    assert r.status_code == 404
    body: Any = r.json()
    text = str(body).lower()
    assert "traceback" not in text and "sqlite" not in text and "select " not in text
