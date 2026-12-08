"""POST /v1/guard/check on the pre-flight HTTP API (FastAPI TestClient, synthetic data)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from scruple.guard.kit import MemoryUsageStore, Meter, Plan
from scruple.guard.protocols import ENCODERS, NAMES
from scruple.guard.protocols.api import API_VERSION, PreflightService, create_app, demo_service
from scruple.guard.protocols.intent import Intent

Svc = tuple[PreflightService, dict[str, Intent]]


@pytest.fixture
def svc() -> Svc:
    return demo_service()


@pytest.fixture
def client(svc: Svc) -> TestClient:
    return TestClient(create_app(svc[0]))


def _intent(svc: Svc, k: int = 0) -> Intent:
    return list(svc[1].values())[k]


def _native(i: Intent, **over: Any) -> dict[str, Any]:
    payment = i.native_request("ap2").model_dump(mode="json")
    payment.update(over)
    return {"mandate_id": i.policy().mandate_id, "payment": payment, "at": i.now.isoformat()}


def _post(client: TestClient, body: dict[str, Any], key: str) -> Any:
    return client.post("/v1/guard/check", json=body, headers={"Idempotency-Key": key})


def test_native_allow(client: TestClient, svc: Svc) -> None:
    i = _intent(svc)
    r = _post(client, _native(i), "n1")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["api_version"] == API_VERSION and d["verdict"] == "allow", d["reasons"]
    assert d["protocol"] == "native" and d["recorded"] and d["metered"] == "free_tier"
    assert d["usage"]["checks"] == 1 and d["usage"]["free_checks_per_month"] == 10_000
    assert d["evidence"]["seq"] >= 1 and len(d["evidence"]["hash"]) == 64
    assert isinstance(d["latency_ms"], float)


def test_native_deny_with_alternative(client: TestClient, svc: Svc) -> None:
    i = next(x for x in svc[1].values() if not x.items)  # a mandate without an intent cart
    cap = i.policy().per_txn_cap_minor
    over = cap + i.unit
    body = _native(i, amount_minor=over, lines=[], shipping_minor=over, tax_minor=0)
    d = _post(client, body, "n2").json()
    assert d["verdict"] == "deny" and "G-TXN" in {r["rule"] for r in d["reasons"]}
    assert {r["rule"] for r in d["reasons"]} <= {"G-TXN", "G-STEP"}
    assert d["alternative_amount_minor"] is not None and d["alternative_amount_minor"] <= cap
    assert not d["recorded"]


@pytest.mark.parametrize("protocol", [p for p in NAMES if p not in ("x402", "kyapay")])
def test_protocol_matches_preflight(client: TestClient, svc: Svc, protocol: str) -> None:
    i = _intent(svc, NAMES.index(protocol) % len(svc[1]))
    payload = ENCODERS[protocol](i)
    body = {"mandate_id": i.policy().mandate_id, "payload": payload, "at": i.now.isoformat()}
    d = _post(client, {**body, "protocol": protocol}, f"g-{protocol}").json()
    assert d["verdict"] == "allow", d["reasons"]
    assert d["protocol"] == protocol and d["amount_minor"] == i.amount
    # the same object through /v1/preflight is now a replay: the state is shared
    r = client.post(
        f"/v1/preflight/{protocol}", json=body, headers={"Idempotency-Key": f"p-{protocol}"}
    ).json()
    assert r["decision"] == "deny" and "P-NONCE" in {x["rule"] for x in r["reasons"]}


def test_idempotency(client: TestClient, svc: Svc) -> None:
    i = _intent(svc)
    body = _native(i)
    r1, r2 = _post(client, body, "same"), _post(client, body, "same")
    assert r1.json() == r2.json() and r2.headers.get("Idempotent-Replayed") == "true"
    assert client.get("/v1/evidence").json()["records"] == 1
    r3 = _post(client, {**body, "at": i.not_before.isoformat()}, "same")
    assert r3.status_code == 409 and r3.json()["error"]["code"] == "idempotency_conflict"


def test_errors(client: TestClient, svc: Svc) -> None:
    i = _intent(svc)
    body = _native(i)
    assert client.post("/v1/guard/check", json=body).status_code == 428
    cases: list[tuple[dict[str, Any], int, str]] = [
        ({**body, "protocol": "swift"}, 404, "unknown_protocol"),
        ({**body, "mandate_id": "missing"}, 404, "unknown_mandate"),
        ({**body, "extra": 1}, 400, "bad_request"),
        ({"payment": body["payment"]}, 400, "bad_request"),
        ({**body, "payment": {"amount_minor": 1}}, 400, "bad_payment"),
        ({"protocol": "ap2", "payment": {}}, 400, "bad_request"),
    ]
    for n, (b, status, code) in enumerate(cases):
        r = _post(client, b, f"e{n}")
        assert (r.status_code, r.json()["error"]["code"]) == (status, code), b


def test_client_time_needs_permission(svc: Svc) -> None:
    s, intents = demo_service(allow_client_time=False)
    c = TestClient(create_app(s))
    i = next(iter(intents.values()))
    r = _post(c, _native(i), "t1")
    assert r.status_code == 400 and r.json()["error"]["code"] == "client_time_not_allowed"


def test_service_meter_is_injectable(svc: Svc) -> None:
    s = svc[0]
    s.meter = Meter(
        Plan("tiny", 1, s.meter.plan.price_per_check_usd), MemoryUsageStore(), api_key=None
    )
    c = TestClient(create_app(s))
    i = _intent(svc)
    first = _post(c, _native(i), "m1").json()
    second = _post(c, _native(i, idempotency_key="other", request_id="r2"), "m2").json()
    assert first["metered"] == "free_tier" and second["metered"] == "over_free_tier"
