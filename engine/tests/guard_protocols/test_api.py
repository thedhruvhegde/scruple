"""Contract tests of the pre-flight HTTP API."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from scruple.guard.protocols import ENCODERS, NAMES
from scruple.guard.protocols.api import (
    API_VERSION,
    MAX_BODY_BYTES,
    PreflightService,
    create_app,
    demo_service,
)
from scruple.guard.protocols.intent import POLICY_KEY, Intent, generate
from scruple.guard.rules import Approval

APPROVAL_KEY = b"demo-user-approval-key"


@pytest.fixture
def svc() -> tuple[PreflightService, dict[str, Intent]]:
    return demo_service()


@pytest.fixture
def client(svc: tuple[PreflightService, dict[str, Intent]]) -> TestClient:
    return TestClient(create_app(svc[0]))


def _intent(svc: tuple[PreflightService, dict[str, Intent]], k: int = 0) -> Intent:
    return list(svc[1].values())[k]


def _post(client: TestClient, protocol: str, i: Intent, key: str, **extra: Any) -> Any:
    body = {
        "mandate_id": i.policy().mandate_id,
        "payload": ENCODERS[protocol](i),
        "at": i.now.isoformat(),
        **extra,
    }
    return client.post(f"/v1/preflight/{protocol}", json=body, headers={"Idempotency-Key": key})


def test_health_and_protocols(client: TestClient) -> None:
    h = client.get("/v1/health").json()
    assert h["ok"] and h["api_version"] == API_VERSION and h["protocols"] == list(NAMES)
    ps = client.get("/v1/protocols").json()["protocols"]
    assert [p["name"] for p in ps] == list(NAMES)
    for p in ps:
        assert p["verified"] and p["not_covered"] and p["sources"]


@pytest.mark.parametrize("protocol", [p for p in NAMES if p not in ("x402", "kyapay")])
def test_allow_per_protocol(client: TestClient, svc: Any, protocol: str) -> None:
    """Demo mandates may be itemised; the lineless formats are covered below."""
    i = _intent(svc, NAMES.index(protocol) % len(svc[1]))
    r = _post(client, protocol, i, f"k-{protocol}")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["decision"] == "allow", d["reasons"]
    assert (
        d["protocol"] == protocol and d["evidence"]["seq"] >= 1 and len(d["evidence"]["hash"]) == 64
    )
    assert {x["rule"] for x in d["rules"]} >= {"G-SIG", "G-TXN", "P-SIG"}


@pytest.mark.parametrize("protocol", ["x402", "kyapay"])
def test_allow_lineless_protocols(protocol: str) -> None:
    i = generate(77).with_(items=())
    svc = PreflightService(
        ctx=i.keyring.context(i.now),
        policy_key=POLICY_KEY,
        approval_key=APPROVAL_KEY,
        allow_client_time=True,
    )
    svc.register(i.policy(), i.registry_for(protocol))
    c = TestClient(create_app(svc))
    d = _post(c, protocol, i, "k1").json()
    assert d["decision"] == "allow", d["reasons"]


@pytest.mark.parametrize("protocol", NAMES)
def test_idempotent_replay_and_conflict(client: TestClient, svc: Any, protocol: str) -> None:
    i = _intent(svc, 1).with_(items=())
    body = {"mandate_id": None, "payload": ENCODERS[protocol](i), "at": i.now.isoformat()}
    r1 = client.post(f"/v1/preflight/{protocol}", json=body, headers={"Idempotency-Key": "same"})
    r2 = client.post(f"/v1/preflight/{protocol}", json=body, headers={"Idempotency-Key": "same"})
    assert r1.status_code == r2.status_code == 200
    assert r1.json() == r2.json()
    assert (
        r2.headers.get("Idempotent-Replayed") == "true" and "Idempotent-Replayed" not in r1.headers
    )
    assert client.get("/v1/evidence").json()["records"] == 1  # the replay was not re-recorded
    other = {**body, "at": (i.now + timedelta(seconds=1)).isoformat()}
    r3 = client.post(f"/v1/preflight/{protocol}", json=other, headers={"Idempotency-Key": "same"})
    assert r3.status_code == 409 and r3.json()["error"]["code"] == "idempotency_conflict"
    # the same object under a new key is a protocol replay: refused
    r4 = client.post(f"/v1/preflight/{protocol}", json=body, headers={"Idempotency-Key": "new"})
    assert r4.status_code == 200 and r4.json()["decision"] == "deny"


def test_errors(client: TestClient, svc: Any) -> None:
    i = _intent(svc)
    body = {"mandate_id": i.policy().mandate_id, "payload": {}}
    assert client.post("/v1/preflight/ap2", json=body).status_code == 428
    assert (
        client.post("/v1/preflight/nope", json=body, headers={"Idempotency-Key": "a"}).status_code
        == 404
    )
    r = client.post(
        "/v1/preflight/ap2",
        json={**body, "mandate_id": "missing"},
        headers={"Idempotency-Key": "b"},
    )
    assert r.status_code == 404 and r.json()["error"]["code"] == "unknown_mandate"
    r = client.post("/v1/preflight/ap2", content=b"{not json", headers={"Idempotency-Key": "c"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_json"
    r = client.post(
        "/v1/preflight/ap2", content=b'{"payload": NaN}', headers={"Idempotency-Key": "d"}
    )
    assert r.status_code == 400
    r = client.post("/v1/preflight/ap2", content=b"[]", headers={"Idempotency-Key": "e"})
    assert r.status_code == 400
    r = client.post(
        "/v1/preflight/ap2", json={"payload": {}, "extra": 1}, headers={"Idempotency-Key": "f"}
    )
    assert r.status_code == 400
    big = b'{"payload": "' + b"x" * MAX_BODY_BYTES + b'"}'
    assert (
        client.post("/v1/preflight/ap2", content=big, headers={"Idempotency-Key": "g"}).status_code
        == 413
    )
    assert (
        client.post(
            "/v1/preflight/ap2", json=body, headers={"Idempotency-Key": "h" * 256}
        ).status_code
        == 400
    )


def test_hostile_payload_is_a_deny_not_an_error(client: TestClient) -> None:
    hostile: list[object] = [None, 1, "x", [], {"ap2_version": "0.2", "presentation": 1.5}]
    for k, payload in enumerate(hostile):
        r = client.post(
            "/v1/preflight/ap2", json={"payload": payload}, headers={"Idempotency-Key": f"h{k}"}
        )
        assert r.status_code == 200 and r.json()["decision"] == "deny"


def test_decimal_amount_is_refused_not_floated(client: TestClient, svc: Any) -> None:
    i = _intent(svc).with_(items=())
    payload = ENCODERS["acp"](i)
    raw = json.loads(json.dumps({"payload": payload, "at": i.now.isoformat()}))
    raw["payload"]["delegate_payment"]["allowance"]["max_amount"] = "__X__"
    body = json.dumps(raw).replace('"__X__"', "100.5")
    r = client.post("/v1/preflight/acp", content=body.encode(), headers={"Idempotency-Key": "dec"})
    assert r.status_code == 200
    d = r.json()
    assert d["decision"] == "deny" and d["reasons"][0]["rule"] in ("P-STRUCT", "P-SIG")


def test_client_time_needs_opt_in() -> None:
    i = generate(5)
    svc = PreflightService(
        ctx=i.keyring.context(i.now), policy_key=POLICY_KEY, approval_key=APPROVAL_KEY
    )
    c = TestClient(create_app(svc))
    r = c.post(
        "/v1/preflight/ap2",
        json={"payload": {}, "at": i.now.isoformat()},
        headers={"Idempotency-Key": "t"},
    )
    assert r.status_code == 400 and r.json()["error"]["code"] == "client_time_not_allowed"


def test_mandate_registration_checks_the_signature(client: TestClient) -> None:
    i = generate(9)
    good = i.policy().model_dump(mode="json")
    r = client.post(
        "/v1/mandates",
        json={
            "mandate": good,
            "registry": [v.model_dump(mode="json") for v in i.registry_for("ap2").values()],
        },
    )
    assert r.status_code == 201 and r.json()["mandate_id"] == good["mandate_id"]
    bad = {**good, "duplicate_window_hours": 1}
    r = client.post("/v1/mandates", json={"mandate": bad, "registry": []})
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_mandate_signature"
    assert client.post("/v1/mandates", json={"mandate": {"x": 1}}).status_code == 400


def _step_up_service(protocol: str) -> tuple[TestClient, Intent]:
    base = generate(31).with_(items=())
    i = base.with_(step_up_above=base.amount - base.unit)
    svc = PreflightService(
        ctx=i.keyring.context(i.now),
        policy_key=POLICY_KEY,
        approval_key=APPROVAL_KEY,
        allow_client_time=True,
    )
    svc.register(i.policy(), i.registry_for(protocol))
    return TestClient(create_app(svc)), i


@pytest.mark.parametrize("protocol", NAMES)
@pytest.mark.parametrize("approve", [True, False])
def test_step_up_flow(protocol: str, approve: bool) -> None:
    c, i = _step_up_service(protocol)
    d = _post(c, protocol, i, "s1").json()
    assert d["decision"] == "step_up", d["reasons"]
    su = d["step_up"]
    prompt = su["prompt"]
    assert prompt["merchant_id"] == i.merchant.host and prompt["why"]
    ap = Approval.sign(prompt["request_digest"], approve, APPROVAL_KEY)
    r = c.post(f"/v1/step-ups/{su['id']}", json={"approval": ap.model_dump(mode="json")})
    assert r.status_code == 200 and r.json()["final"] == ("allow" if approve else "deny")
    again = c.post(f"/v1/step-ups/{su['id']}", json={"approval": ap.model_dump(mode="json")})
    assert again.status_code == 409
    assert c.get("/v1/evidence").json()["records"] == 2
    if approve:  # an approved payment counts: the same object again is a replay
        d2 = _post(c, protocol, i, "s2").json()
        assert d2["decision"] == "deny"


def test_step_up_forged_approval_is_denied() -> None:
    c, i = _step_up_service("ap2")
    d = _post(c, "ap2", i, "s1").json()
    ap = Approval.sign(d["step_up"]["prompt"]["request_digest"], True, b"not-the-user")
    r = c.post(f"/v1/step-ups/{d['step_up']['id']}", json={"approval": ap.model_dump(mode="json")})
    assert r.json()["final"] == "deny"
    assert (
        c.post("/v1/step-ups/su_missing", json={"approval": ap.model_dump(mode="json")}).status_code
        == 404
    )
    assert c.post(f"/v1/step-ups/{d['step_up']['id']}", json={"approval": 1}).status_code in (
        400,
        409,
    )


def test_spend_is_shared_across_protocols() -> None:
    """One mandate, two formats: the budget counts both payments."""
    base = generate(41).with_(items=())
    i = base.with_(budget=base.amount + base.amount // 2, per_txn_max=base.amount)
    svc = PreflightService(
        ctx=i.keyring.context(i.now),
        policy_key=POLICY_KEY,
        approval_key=APPROVAL_KEY,
        allow_client_time=True,
    )
    svc.register(i.policy(), i.registry_for("ap2"), {p: i.registry_for(p) for p in NAMES})
    c = TestClient(create_app(svc))
    assert _post(c, "ap2", i, "a").json()["decision"] == "allow"
    j = i.with_(nonce="f" * 64, now=i.now + timedelta(minutes=1))
    d = _post(c, "visa", j, "b").json()
    assert d["decision"] == "deny" and any(r["rule"] in ("G-CUM", "G-DUP") for r in d["reasons"])
