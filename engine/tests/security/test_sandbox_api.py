"""The local payments sandbox under hostile requests: bind address, body size, amounts,
mass assignment, idempotency abuse, CORS.

Finding covered: F-06 (NaN/Infinity amounts were a 500, unbounded amounts, lists and
ids, no request size limit).
"""

from __future__ import annotations

import argparse
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from scruple.sandbox.app import MAX_BODY_BYTES, MAX_MINOR, create_sandbox_app
from scruple.sandbox.cli import add_sandbox_parser, cmd_sandbox
from scruple.sandbox.state import Sandbox

JSON = {"content-type": "application/json"}


def _client(seed: int = 1) -> tuple[Sandbox, TestClient]:
    sb = Sandbox(seed)
    return sb, TestClient(create_sandbox_app(sb), raise_server_exceptions=False)


def _wallet(c: TestClient, amount: int = 100_000) -> str:
    r = c.post("/v1/wallets", json={"opening_balance_minor": amount})
    assert r.status_code == 200
    return str(r.json()["id"])


def test_serve_binds_loopback_by_default_and_refuses_other_hosts() -> None:
    p = argparse.ArgumentParser()
    add_sandbox_parser(p.add_subparsers())
    args = p.parse_args(["sandbox", "serve"])
    assert args.host == "127.0.0.1" and not args.allow_remote
    for host in ("0.0.0.0", "192.168.1.5", "::"):  # noqa: S104 - the refusal is the test
        bad = p.parse_args(["sandbox", "serve", "--host", host])
        with pytest.raises(ValueError, match="loopback"):
            cmd_sandbox(bad)


# Every amount field, the routes that take it, and a valid body around it.
AMOUNT_ROUTES: list[tuple[str, str, dict[str, Any]]] = [
    ("/v1/wallets", "opening_balance_minor", {}),
    ("/v1/payments", "amount_minor", {"merchant_id": "m_bluebird", "source": "wal_x"}),
    ("/v1/transfers", "amount_minor", {"source_wallet": "wal_x"}),
    ("/v1/refunds", "amount_minor", {"payment_id": "pay_x"}),
    ("/v1/mandates", "max_per_payment_minor", {}),
    ("/v1/mandates", "max_total_minor", {}),
    ("/v1/mandates", "step_up_above_minor", {}),
    ("/v1/payments/pay_x/capture", "amount_minor", {}),
    ("/v1/checkout_sessions/cs_x/confirm", "expected_amount_minor", {"source": "wal_x"}),
]
HOSTILE_NUMBERS = ["NaN", "Infinity", "-Infinity", "1e400", "1.5", "-1", "0",
                   "1" + "0" * 30, "1" + "0" * 4000, '"100"', "true", "null", "[]"]  # fmt: skip


@pytest.mark.parametrize(("path", "field", "base"), AMOUNT_ROUTES)
@pytest.mark.parametrize("raw", HOSTILE_NUMBERS)
def test_hostile_amounts_are_a_clean_4xx_never_a_500(
    path: str, field: str, base: dict[str, Any], raw: str
) -> None:
    _sb, c = _client()
    body = json.dumps(base)[:-1] + ("," if base else "") + f'"{field}": {raw}' + "}"
    r = c.post(path, content=body.encode(), headers=JSON)
    assert r.status_code < 500, (path, field, raw, r.text[:200])
    if raw in ("NaN", "Infinity", "-Infinity", "1e400", "1.5", "1" + "0" * 30):
        assert r.status_code == 422, (path, field, raw)
    assert "NaN" not in r.text and "Infinity" not in r.text  # the input is never echoed


@settings(max_examples=60, deadline=None, suppress_health_check=list(HealthCheck))
@given(st.integers(min_value=-(10**20), max_value=10**20))
def test_wallet_balance_never_goes_negative_or_overflows(amount: int) -> None:
    sb, c = _client()
    w = _wallet(c, 1_000)
    r = c.post(f"/v1/wallets/{w}/fund", json={"amount_minor": amount})
    assert r.status_code < 500
    if not 0 < amount <= MAX_MINOR:
        assert r.status_code == 422
    r = c.post("/v1/payments", json={"merchant_id": "m_bluebird", "source": w,
                                    "amount_minor": max(1, min(amount, MAX_MINOR))})  # fmt: skip
    assert r.status_code < 500
    bal = c.get(f"/v1/wallets/{w}").json()
    numbers = [v for k, v in bal.items() if k.endswith("_minor") and isinstance(v, int)]
    assert numbers and all(0 <= v <= 2 * MAX_MINOR for v in numbers), bal


def test_request_bodies_are_capped() -> None:
    _sb, c = _client()
    big = b'{"owner": "' + b"a" * (MAX_BODY_BYTES + 10) + b'"}'
    assert c.post("/v1/wallets", content=big, headers=JSON).status_code == 413

    def chunks() -> Any:  # no Content-Length: a streamed body is counted as it arrives
        yield b'{"owner": "'
        for _ in range(100):
            yield b"a" * 1024
        yield b'"}'

    r = c.post("/v1/wallets", content=chunks(), headers=JSON)
    assert r.status_code == 413
    assert c.post("/v1/wallets", json={"owner": "ok"}).status_code == 200


def test_lists_and_ids_are_bounded() -> None:
    _sb, c = _client()
    assert c.post("/v1/mandates", json={"merchants": ["m"] * 101}).status_code == 422
    assert c.post("/v1/mandates", json={"blocked_mccs": ["7995"] * 101}).status_code == 422
    assert c.post("/v1/payments", json={"merchant_id": "m" * 65, "source": "wal_x",
                                       "amount_minor": 1}).status_code == 422  # fmt: skip
    assert c.post("/v1/cards", json={"number": "4" * 40}).status_code == 422


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/v1/wallets", {"balance_minor": 10**9}),  # server-owned fields
        ("/v1/wallets", {"id": "wal_admin"}),
        (
            "/v1/payments",
            {"merchant_id": "m_bluebird", "source": "w", "amount_minor": 1, "status": "succeeded"},
        ),  # fmt: skip
        ("/v1/mandates", {"signature": "00" * 32}),
        ("/v1/mandates", {"per_txn_cap_minor": 10**9}),  # the full mandate body path
    ],
)
def test_mass_assignment_is_refused(path: str, body: dict[str, Any]) -> None:
    _sb, c = _client()
    assert c.post(path, json=body).status_code == 422


def test_idempotency_key_replays_without_a_second_charge_and_refuses_reuse() -> None:
    sb, c = _client()
    w = _wallet(c, 50_000)
    pay = {"merchant_id": "m_bluebird", "source": w, "amount_minor": 10_000}
    h = {"Idempotency-Key": "pay-1"}
    first = c.post("/v1/payments", json=pay, headers=h)
    again = c.post("/v1/payments", json=pay, headers=h)
    assert first.status_code == again.status_code == 200
    assert again.json()["idempotent_replay"] is True
    assert again.json()["id"] == first.json()["id"]
    assert c.get(f"/v1/wallets/{w}").json()["balance_minor"] == 40_000  # charged once
    other = c.post("/v1/payments", json={**pay, "amount_minor": 1}, headers=h)
    assert other.status_code == 409
    cross = c.post("/v1/transfers", json={"source_wallet": w, "amount_minor": 1}, headers=h)
    assert cross.status_code == 409  # the key is bound to method, path and body
    assert c.post("/v1/wallets", json={}, headers={"Idempotency-Key": "k" * 256}).status_code == 422


def test_no_cors_headers_and_unknown_ids_are_404() -> None:
    _sb, c = _client()
    r = c.get("/v1/merchants", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in {k.lower() for k in r.headers}
    pre = c.options(
        "/v1/payments",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert "access-control-allow-origin" not in {k.lower() for k in pre.headers}
    for path in ("/v1/wallets/wal_9999", "/v1/payments/../../etc/passwd", "/v1/cards/%00"):
        assert c.get(path).status_code in (404, 422)
