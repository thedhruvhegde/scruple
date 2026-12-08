"""Step-ups and refunds on POST /v1/guard/check, finalised through POST /v1/step-ups/{id}
(FastAPI TestClient, synthetic data)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from scruple.guard.kit import Decision
from scruple.guard.mandate import RefundRequest, RefundTerms, sign_mandate
from scruple.guard.protocols import ENCODERS, NAMES
from scruple.guard.protocols.api import PreflightService, create_app
from scruple.guard.protocols.intent import POLICY_KEY, Intent, generate
from scruple.guard.rules import Approval

APPROVAL_KEY = b"guard-kit-test-approval-key"


def _service(protocol: str = "ap2", **mandate: Any) -> tuple[TestClient, PreflightService, Intent]:
    """One mandate whose step-up threshold sits just below the intent's amount."""
    base = generate(31).with_(items=())
    i = base.with_(step_up_above=base.amount - base.unit)
    svc = PreflightService(
        ctx=i.keyring.context(i.now),
        policy_key=POLICY_KEY,
        approval_key=APPROVAL_KEY,
        allow_client_time=True,
    )
    m = i.policy()
    if mandate:
        m = sign_mandate(m.model_copy(update=mandate), POLICY_KEY)
    svc.register(m, i.registry_for("ap2"), {protocol: i.registry_for(protocol)})
    return TestClient(create_app(svc)), svc, i


def _check(c: TestClient, body: dict[str, Any], key: str) -> Any:
    r = c.post("/v1/guard/check", json=body, headers={"Idempotency-Key": key})
    assert r.status_code == 200, r.text
    return r.json()


def _native(i: Intent, **over: Any) -> dict[str, Any]:
    payment = i.native_request("ap2").model_dump(mode="json") | over
    return {"mandate_id": i.policy().mandate_id, "payment": payment, "at": i.now.isoformat()}


def _answer(c: TestClient, d: dict[str, Any], approve: bool, key: bytes = APPROVAL_KEY) -> Any:
    ap = Approval.sign(d["step_up"]["prompt"]["request_digest"], approve, key)
    return c.post(
        f"/v1/step-ups/{d['step_up']['id']}", json={"approval": ap.model_dump(mode="json")}
    )


@pytest.mark.parametrize("approve", [True, False])
def test_native_step_up_round_trip(approve: bool) -> None:
    c, svc, i = _service()
    d = _check(c, _native(i), "n1")
    assert d["verdict"] == "step_up" and "G-STEP" in {r["rule"] for r in d["reasons"]}
    su = d["step_up"]
    assert su["id"].startswith("su_") and su["prompt"]["amount_minor"] == d["amount_minor"]
    assert su["prompt"]["request_digest"] == d["request_digest"] and su["prompt"]["why"]
    assert not d["recorded"]
    # the replayed response carries the same step-up
    assert _check(c, _native(i), "n1")["step_up"] == su
    r = _answer(c, d, approve)
    assert r.status_code == 200 and r.json()["final"] == ("allow" if approve else "deny")
    assert r.json()["step_up"] == su["id"]
    st = svc.sessions[i.policy().mandate_id].state
    assert (d["request_id"] in {p.request_id for p in st.payments}) is approve
    assert _answer(c, d, approve).status_code == 409  # answered once
    assert c.get("/v1/evidence").json()["records"] == 2


def test_forged_or_mismatched_approval_is_denied() -> None:
    c, svc, i = _service()
    d = _check(c, _native(i), "n1")
    r = _answer(c, d, True, key=b"not-the-user")
    assert r.json()["final"] == "deny"
    assert svc.sessions[i.policy().mandate_id].state.payments == ()
    assert c.post("/v1/step-ups/su_nope", json={"approval": {}}).status_code == 404


def test_allow_and_deny_have_no_step_up() -> None:
    c, _svc, i = _service()
    small = i.amount - 2 * i.unit
    allow = _check(c, _native(i, amount_minor=small, shipping_minor=small, tax_minor=0,
                              lines=[]), "a1")  # fmt: skip
    assert allow["verdict"] == "allow" and "step_up" not in allow
    deny = _check(c, _native(i, currency="EUR", idempotency_key="k2", request_id="r2"), "d1")
    assert deny["verdict"] == "deny" and "step_up" not in deny


@pytest.mark.parametrize("protocol", [p for p in NAMES if p not in ("x402", "kyapay")])
def test_protocol_step_up_commits_on_approval(protocol: str) -> None:
    c, svc, i = _service(protocol)
    body = {
        "mandate_id": i.policy().mandate_id,
        "protocol": protocol,
        "payload": ENCODERS[protocol](i),
        "at": i.now.isoformat(),
    }
    d = _check(c, body, "p1")
    assert d["verdict"] == "step_up", d["reasons"]
    assert _answer(c, d, True).json()["final"] == "allow"
    assert svc.sessions[i.policy().mandate_id].state.spent_minor == d["amount_minor"]
    # recorded like an allow: the same object again is a replay
    again = _check(c, body, "p2")
    assert again["verdict"] == "deny"


def test_refund_step_up_and_finalise() -> None:
    terms = RefundTerms(max_per_refund_minor=100, max_refunds_per_period=2)
    c, svc, i = _service(refunds=terms)
    mid = i.policy().mandate_id
    small = i.amount - 2 * i.unit
    pay = _native(i, amount_minor=small, shipping_minor=small, tax_minor=0, lines=[])
    paid = _check(c, pay, "pay")
    assert paid["verdict"] == "allow", paid["reasons"]

    def refund(n: int, amount: int, dest: str = "original") -> dict[str, Any]:
        rf = RefundRequest(
            request_id=f"rf-{n}",
            mandate_id=mid,
            agent_id=i.policy().agent_id,
            payment_id=paid["request_id"],
            merchant_id=pay["payment"]["merchant_id"],
            currency=i.policy().currency,
            amount_minor=amount,
            destination=dest,
            idempotency_key=f"rfk-{n}",
            at=i.now + timedelta(minutes=n),
        )
        return {"mandate_id": mid, "refund": rf.model_dump(mode="json"), "at": i.now.isoformat()}

    big = _check(c, refund(1, 150), "r1")  # above the per-refund maximum: the user decides
    assert big["verdict"] == "step_up" and big["kind"] == "refund"
    assert [r["rule"] for r in big["reasons"]] == ["G-RCAP"]
    assert big["alternative_amount_minor"] == 100
    assert big["step_up"]["prompt"]["kind"] == "refund"
    assert _answer(c, big, True).json()["final"] == "allow"
    assert svc.sessions[mid].state.refunded(paid["request_id"]) == 150
    away = _check(c, refund(2, 50, "acct-elsewhere"), "r2")
    assert away["verdict"] == "deny" and "G-RDEST" in {r["rule"] for r in away["reasons"]}
    assert "step_up" not in away
    ok = _check(c, refund(3, 50), "r3")
    assert ok["verdict"] == "allow" and ok["recorded"]


def test_bad_refund_body() -> None:
    c, _svc, i = _service()
    mid = i.policy().mandate_id
    for n, body in enumerate(
        [
            {"mandate_id": mid, "refund": {"amount_minor": 1}},
            {"mandate_id": mid, "refund": {}, "payment": {}},
            {"mandate_id": mid, "protocol": "ap2", "payload": {}, "refund": {}},
        ]
    ):
        r = c.post("/v1/guard/check", json=body, headers={"Idempotency-Key": f"b{n}"})
        assert r.status_code == 400, body


def test_service_on_decision_sees_every_check() -> None:
    c, svc, i = _service()
    seen: list[Decision] = []
    svc.on_decision = seen.append
    _check(c, _native(i), "n1")
    _check(c, _native(i), "n1")  # an idempotent replay is not a new decision
    assert [d.verdict for d in seen] == ["step_up"]

    def boom(_d: Decision) -> None:
        raise RuntimeError("alerting is down")

    svc.on_decision = boom
    small = i.amount - 2 * i.unit
    d = _check(c, _native(i, amount_minor=small, shipping_minor=small, tax_minor=0, lines=[],
                          request_id="r9", idempotency_key="k9"), "n9")  # fmt: skip
    assert d["verdict"] == "allow"  # a failing callback never changes the decision
