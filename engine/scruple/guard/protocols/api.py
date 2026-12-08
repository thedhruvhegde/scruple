"""The pre-flight HTTP API (FastAPI): one endpoint per protocol, allow / step_up / deny.

    GET  /v1/health
    GET  /v1/protocols                    what each adapter verifies, models, does not cover
    POST /v1/mandates                     register a signed Guard mandate and its merchants
    POST /v1/preflight/{protocol}         check one protocol object (Idempotency-Key required)
    POST /v1/guard/check                  the Guard kit's check (scruple.guard.kit): a native
                                          payment or refund, or a protocol object, with the
                                          in-mandate alternative amount and the meter
                                          (Idempotency-Key); a step_up returns a step-up id
    POST /v1/step-ups/{step_up_id}        the user's signed answer to a step-up (from
                                          /v1/preflight or /v1/guard/check)
    GET  /v1/evidence                    evidence chain length and head
    POST /v1/badges/verify                check a certificate badge against an issuer key

Contract (`API_VERSION`): a decision is a 200 whatever the verdict; errors are
`{"error": {"code", "message"}}` with 400 (malformed JSON or request), 404 (unknown
protocol, mandate or step-up), 409 (Idempotency-Key reused with another body, or a
step-up already answered), 413 (body above `MAX_BODY_BYTES`), 422 (missing header) or
428 (no Idempotency-Key). The same Idempotency-Key with the same body returns the stored
decision without re-checking or re-recording it (`Idempotent-Replayed: true`).

Bodies are parsed with `loads_strict`: a JSON number with a fraction or exponent becomes
a `Decimal` that every adapter refuses as an amount, never a float. Decision time is the
server clock; a client-supplied `at` is honoured only when the service was built with
`allow_client_time` (tests and demos).

Step-ups: a `step_up` decision from either check endpoint carries
`step_up: {id, prompt}`; the prompt is rendered by the Guard from the request. The
client finalises it with `POST /v1/step-ups/{id}` and the user's `Approval` signed over
`request_digest`; an approved step-up is then recorded in the spend state like an allow.

Alerting: `PreflightService.on_decision` (e.g. `scruple.guard.kit.notify.WebhookNotifier`,
or `notifier_from_env()` for the `SCRUMPLE_GUARD_WEBHOOK_URL` / `_SECRET` setting) is
called with every /v1/guard/check decision; it never changes the response.
"""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from scruple.guard.evidence import EvidenceChain
from scruple.guard.kit.guard import NATIVE, Guard, ProtocolPayment
from scruple.guard.kit.guard import Decision as KitDecision
from scruple.guard.kit.metering import MemoryUsageStore, Meter
from scruple.guard.mandate import Mandate, MerchantRecord, PaymentRequest, RefundRequest
from scruple.guard.protocols import ADAPTERS, NAMES
from scruple.guard.protocols.base import VerifyContext, parse_time
from scruple.guard.protocols.money import MoneyError, loads_strict
from scruple.guard.protocols.preflight import PROTOCOL_ONLY, PreflightResult, Session, commit
from scruple.guard.rules import Approval, approval_prompt, finalize
from scruple.guard.rules import Decision as GuardDecision
from scruple.hashing import canonical_json

API_VERSION = "2026-12-01"
MAX_BODY_BYTES = 256 * 1024
MAX_IDEMPOTENCY = 100_000


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


@dataclass
class _Pending:
    """A step-up waiting for the user: the decision and how to record it if approved."""

    decision: GuardDecision
    on_allow: Callable[[], None]
    answered: bool = False


def _commit_later(sess: Session, res: PreflightResult, ctx: VerifyContext) -> Callable[[], None]:
    def run() -> None:
        if res.normalised is not None:
            allowed = replace(res, verdict="allow")
            sess.state = commit(allowed, ctx, state=sess.state, ledger=sess.ledger)

    return run


def _record_later(sess: Session, req: PaymentRequest | RefundRequest) -> Callable[[], None]:
    def run() -> None:
        if isinstance(req, RefundRequest):
            sess.state = sess.state.after_refund(req)
        else:
            sess.state = sess.state.after(req)

    return run


@dataclass
class PreflightService:
    """Sessions per mandate, one shared nonce store (`ctx`), evidence, idempotency."""

    ctx: VerifyContext
    policy_key: str | bytes
    approval_key: str | bytes
    allow_client_time: bool = False
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    sessions: dict[str, Session] = field(default_factory=dict)
    registries: dict[str, dict[str, MerchantRecord]] = field(default_factory=dict)
    chain: EvidenceChain = field(default_factory=EvidenceChain)
    pending: dict[str, _Pending] = field(default_factory=dict)
    # Guard kit metering for /v1/guard/check: in memory, the developer plan's allowance
    meter: Meter = field(default_factory=lambda: Meter(store=MemoryUsageStore()))
    # alerting on /v1/guard/check decisions (scruple.guard.kit.notify.WebhookNotifier)
    on_decision: Callable[[KitDecision], object] | None = None
    _idem: OrderedDict[str, tuple[str, int, dict[str, Any]]] = field(default_factory=OrderedDict)
    _lock: threading.RLock = field(default_factory=threading.RLock)

    def register(
        self,
        mandate: Mandate,
        registry: Mapping[str, MerchantRecord],
        per_protocol: Mapping[str, Mapping[str, MerchantRecord]] | None = None,
    ) -> str:
        """One session (one spend state) per mandate, whatever the protocol; a protocol may
        name merchants' payee accounts differently (an x402 payee is an address)."""
        from scruple.guard.mandate import signature_ok

        if not signature_ok(mandate, self.policy_key):
            raise ApiError(400, "bad_mandate_signature", "the mandate's signature does not verify")
        with self._lock:
            self.registries[mandate.mandate_id] = dict(registry)
            for proto, reg in (per_protocol or {}).items():
                self.registries[f"{mandate.mandate_id}|{proto}"] = dict(reg)
            self.sessions[mandate.mandate_id] = Session(
                policy=mandate, ctx=self.ctx, registry=dict(registry), policy_key=self.policy_key
            )
        return mandate.mandate_id

    def _session(self, mandate_id: str | None, protocol: str) -> Session:
        if mandate_id is None:
            key = f"{PROTOCOL_ONLY}:{protocol}"
            if key not in self.sessions:
                self.sessions[key] = Session(policy=None, ctx=self.ctx, registry={})
            return self.sessions[key]
        s = self.sessions.get(mandate_id)
        if s is None:
            raise ApiError(404, "unknown_mandate", f"no mandate {mandate_id!r} is registered")
        return s

    def preflight(
        self, protocol: str, body: Mapping[str, Any], idem: str
    ) -> tuple[int, dict[str, Any], bool]:
        if protocol not in ADAPTERS:
            raise ApiError(
                404,
                "unknown_protocol",
                f"unknown protocol {protocol!r}; choose from {', '.join(NAMES)}",
            )
        if set(body) - {"mandate_id", "payload", "at"} or "payload" not in body:
            raise ApiError(400, "bad_request", "body is {mandate_id?, payload, at?}")
        mid = body.get("mandate_id")
        if mid is not None and (not isinstance(mid, str) or len(mid) > 128):
            raise ApiError(400, "bad_request", "mandate_id must be a string")
        fp = hashlib.sha256(f"{protocol}|{canonical_json(_plain(body))}".encode()).hexdigest()
        with self._lock:
            hit = self._idem.get(idem)
            if hit is not None:
                if hit[0] != fp:
                    raise ApiError(
                        409,
                        "idempotency_conflict",
                        "this Idempotency-Key was used with another request",
                    )
                return hit[1], hit[2], True
            now = self.clock()
            if body.get("at") is not None:
                if not self.allow_client_time:
                    raise ApiError(
                        400, "client_time_not_allowed", "decision time is the server clock"
                    )
                try:
                    now = parse_time(body["at"], "at")
                except Exception as exc:
                    raise ApiError(400, "bad_request", f"at: {exc}") from None
            sess = self._session(mid, protocol)
            if mid is not None:
                sess.registry = self.registries.get(f"{mid}|{protocol}", self.registries[mid])
            res = sess.check(ADAPTERS[protocol], body["payload"], now)
            rec = self.chain.append(res.decision, res.verdict)
            out = _decision_json(protocol, res, rec.seq, rec.hash)
            if res.verdict == "step_up" and res.request is not None:
                sid = self._step_up_id(rec.hash, idem)
                self.pending[sid] = _Pending(
                    res.decision, _commit_later(sess, res, sess.ctx.at(now))
                )
                out["step_up"] = {"id": sid, "prompt": approval_prompt(res.request, res.decision)}
            self._idem[idem] = (fp, 200, out)
            while len(self._idem) > MAX_IDEMPOTENCY:
                self._idem.popitem(last=False)
            return 200, out, False

    @staticmethod
    def _step_up_id(evidence_hash: str, idem: str) -> str:
        return "su_" + hashlib.sha256(f"{evidence_hash}|{idem}".encode()).hexdigest()[:24]

    def guard_check(self, body: Mapping[str, Any], idem: str) -> tuple[dict[str, Any], bool]:
        """`scruple.guard.kit.Guard.check` over a mandate's session. Body
        `{mandate_id?, protocol?, payment | refund | payload, at?}`: `protocol` is `native`
        (the default; `payment` is a Guard PaymentRequest or `refund` a RefundRequest, its
        `at` replaced by the decision time) or an adapter name (`payload` is the protocol
        object). Shares spend state, evidence, step-ups and idempotency with
        /v1/preflight."""
        if set(body) - {"mandate_id", "protocol", "payment", "refund", "payload", "at"}:
            raise ApiError(
                400,
                "bad_request",
                "body is {mandate_id?, protocol?, payment | refund | payload, at?}",
            )
        protocol = body.get("protocol", NATIVE)
        if protocol != NATIVE and protocol not in ADAPTERS:
            raise ApiError(
                404,
                "unknown_protocol",
                f"unknown protocol {protocol!r}; choose from {NATIVE}, {', '.join(NAMES)}",
            )
        mid = body.get("mandate_id")
        if mid is not None and (not isinstance(mid, str) or len(mid) > 128):
            raise ApiError(400, "bad_request", "mandate_id must be a string")
        native_keys = {"payment", "refund", "payload"} & set(body)
        if protocol == NATIVE and (mid is None or native_keys not in ({"payment"}, {"refund"})):
            raise ApiError(
                400, "bad_request", "a native check is {mandate_id, payment | refund, at?}"
            )
        if protocol != NATIVE and ("payload" not in body or {"payment", "refund"} & set(body)):
            raise ApiError(
                400, "bad_request", "a protocol check is {mandate_id?, protocol, payload, at?}"
            )
        fp = hashlib.sha256(f"guard|{canonical_json(_plain(body))}".encode()).hexdigest()
        with self._lock:
            hit = self._idem.get(idem)
            if hit is not None:
                if hit[0] != fp:
                    raise ApiError(
                        409,
                        "idempotency_conflict",
                        "this Idempotency-Key was used with another request",
                    )
                return hit[2], True
            now = self.clock()
            if body.get("at") is not None:
                if not self.allow_client_time:
                    raise ApiError(
                        400, "client_time_not_allowed", "decision time is the server clock"
                    )
                try:
                    now = parse_time(body["at"], "at")
                except Exception as exc:
                    raise ApiError(400, "bad_request", f"at: {exc}") from None
            sess = self._session(mid, protocol)
            registries: dict[str, Mapping[str, MerchantRecord]] = {}
            if mid is not None:
                registries[NATIVE] = self.registries[mid]
                registries[protocol] = self.registries.get(
                    f"{mid}|{protocol}", self.registries[mid]
                )
            guard = Guard.attach(
                sess,
                self.meter,
                registries=registries,
                clock=self.clock,
                on_decision=self.on_decision,
            )
            if protocol == NATIVE:
                req: PaymentRequest | RefundRequest
                try:
                    if "refund" in body:
                        req = RefundRequest.model_validate(body["refund"])
                    else:
                        req = PaymentRequest.model_validate(body["payment"])
                except Exception as exc:
                    raise ApiError(400, "bad_payment", str(exc)[:300]) from None
                d = guard.check(req, now=now)
            else:
                d = guard.check(ProtocolPayment(protocol, body["payload"]), now=now)
            rec = self.chain.append(d.guard_decision, d.verdict)
            out = {
                "api_version": API_VERSION,
                **d.to_dict(),
                "evidence": {"seq": rec.seq, "hash": rec.hash},
            }
            pending = self._guard_step_up(sess, d, now)
            if pending is not None:
                sid = self._step_up_id(rec.hash, idem)
                self.pending[sid] = pending[0]
                out["step_up"] = {"id": sid, "prompt": pending[1]}
            self._idem[idem] = (fp, 200, out)
            while len(self._idem) > MAX_IDEMPOTENCY:
                self._idem.popitem(last=False)
            return out, False

    def _guard_step_up(
        self, sess: Session, d: KitDecision, now: datetime
    ) -> tuple[_Pending, dict[str, object]] | None:
        """The pending step-up for a /v1/guard/check step_up decision, and its prompt."""
        if d.verdict != "step_up":
            return None
        res = d.preflight
        if res is not None:
            if res.request is None:
                return None
            on_allow = _commit_later(sess, res, sess.ctx.at(now))
            return _Pending(d.guard_decision, on_allow), approval_prompt(res.request, res.decision)
        if d.request is None:
            return None
        pending = _Pending(d.guard_decision, _record_later(sess, d.request))
        return pending, approval_prompt(d.request, d.guard_decision)

    def answer(self, sid: str, body: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            p = self.pending.get(sid)
            if p is None:
                raise ApiError(404, "unknown_step_up", f"no step-up {sid!r}")
            if p.answered:
                raise ApiError(409, "already_answered", "this step-up was already answered")
            try:
                ap = Approval.model_validate(body.get("approval"))
            except Exception:
                raise ApiError(
                    400, "bad_request", "body is {approval: {request_digest, approved, signature}}"
                ) from None
            final = finalize(p.decision, ap, key=self.approval_key)
            p.answered = True
            if final == "allow":
                p.on_allow()
            rec = self.chain.append(p.decision, final, ap)
            return {"step_up": sid, "final": final, "evidence": {"seq": rec.seq, "hash": rec.hash}}


def _plain(x: Any) -> Any:
    from decimal import Decimal

    if isinstance(x, Decimal):
        return {"$decimal": str(x)}
    if isinstance(x, dict):
        return {k: _plain(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_plain(v) for v in x]
    return x


def _decision_json(protocol: str, res: PreflightResult, seq: int, h: str) -> dict[str, Any]:
    d = res.decision
    return {
        "api_version": API_VERSION,
        "protocol": protocol,
        "version": res.version,
        "decision": res.verdict,
        "request_id": d.request_id,
        "mandate_id": d.mandate_id,
        "reasons": [{"rule": r.rule, "outcome": r.outcome, "detail": r.detail} for r in d.reasons],
        "rules": [{"rule": r.rule, "outcome": r.outcome} for r in d.rules],
        "payment": res.summary().get("payment") if res.normalised is not None else None,
        "evidence": {"seq": seq, "hash": h},
    }


def _err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


async def _json_body(request: Request) -> Any:
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise ApiError(413, "too_large", f"body above {MAX_BODY_BYTES} bytes")
    try:
        body = loads_strict(raw)
    except (ValueError, MoneyError, RecursionError):
        raise ApiError(
            400, "bad_json", "body is not valid JSON (NaN and Infinity are refused)"
        ) from None
    if not isinstance(body, dict):
        raise ApiError(400, "bad_request", "body must be a JSON object")
    return body


def create_app(service: PreflightService) -> FastAPI:
    app = FastAPI(title="Scrumple Guard pre-flight", version=API_VERSION)

    @app.exception_handler(ApiError)
    async def _api_error(_r: Request, exc: ApiError) -> JSONResponse:
        return _err(exc.status, exc.code, exc.message)

    @app.get("/v1/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "api_version": API_VERSION, "protocols": list(NAMES)}

    @app.get("/v1/protocols")
    def protocols() -> dict[str, Any]:
        return {"protocols": [a.info.as_dict() for a in ADAPTERS.values()]}

    @app.post("/v1/mandates")
    async def mandates(request: Request) -> JSONResponse:
        body = await _json_body(request)
        try:
            m = Mandate.model_validate(body.get("mandate"))
            reg = {
                r.merchant_id: r
                for r in (MerchantRecord.model_validate(x) for x in body.get("registry") or [])
            }
            per = {
                str(p): {r.merchant_id: r for r in (MerchantRecord.model_validate(x) for x in rs)}
                for p, rs in (body.get("registries") or {}).items()
            }
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(400, "bad_mandate", str(exc)[:300]) from None
        return JSONResponse({"mandate_id": service.register(m, reg, per)}, status_code=201)

    @app.post("/v1/preflight/{protocol}")
    async def preflight(protocol: str, request: Request) -> JSONResponse:
        idem = request.headers.get("idempotency-key")
        if protocol not in ADAPTERS:
            raise ApiError(404, "unknown_protocol", f"unknown protocol {protocol!r}")
        if not idem:
            raise ApiError(428, "idempotency_key_required", "send an Idempotency-Key header")
        if len(idem) > 255:
            raise ApiError(400, "bad_request", "Idempotency-Key is at most 255 characters")
        body = await _json_body(request)
        status, out, replayed = service.preflight(protocol, body, idem)
        resp = JSONResponse(out, status_code=status)
        if replayed:
            resp.headers["Idempotent-Replayed"] = "true"
        return resp

    @app.post("/v1/guard/check")
    async def guard_check(request: Request) -> JSONResponse:
        idem = request.headers.get("idempotency-key")
        if not idem:
            raise ApiError(428, "idempotency_key_required", "send an Idempotency-Key header")
        if len(idem) > 255:
            raise ApiError(400, "bad_request", "Idempotency-Key is at most 255 characters")
        body = await _json_body(request)
        out, replayed = service.guard_check(body, idem)
        resp = JSONResponse(out)
        if replayed:
            resp.headers["Idempotent-Replayed"] = "true"
        return resp

    @app.post("/v1/step-ups/{sid}")
    async def step_up(sid: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        return JSONResponse(service.answer(sid, body))

    @app.get("/v1/evidence")
    def evidence() -> dict[str, Any]:
        return {"records": len(service.chain.records), "head": service.chain.head}

    @app.post("/v1/badges/verify")
    async def badges(request: Request) -> JSONResponse:
        from scruple.guard.protocols.certificate import verify_badge

        body = await _json_body(request)
        badge, jwk = body.get("badge"), body.get("jwk")
        if not isinstance(badge, str) or not isinstance(jwk, dict):
            raise ApiError(
                400, "bad_request", "body is {badge: compact JWS, jwk: issuer public key}"
            )
        try:
            return JSONResponse(verify_badge(badge, jwk))
        except (ValueError, KeyError, TypeError) as exc:
            raise ApiError(400, "bad_jwk", str(exc)[:200]) from None

    return app


def demo_service(
    seeds: range = range(1, 9), *, allow_client_time: bool = True
) -> tuple[PreflightService, dict[str, Any]]:
    """A service trusting the synthetic keyring, with one mandate per seed (demo, tests)."""
    from scruple.guard.protocols.intent import POLICY_KEY, generate

    first = generate(seeds[0])
    svc = PreflightService(
        ctx=first.keyring.context(first.now),
        policy_key=POLICY_KEY,
        approval_key=b"demo-user-approval-key",
        allow_client_time=allow_client_time,
    )
    intents = {}
    for s in seeds:
        i = generate(s)
        svc.register(i.policy(), i.registry_for("ap2"), {p: i.registry_for(p) for p in NAMES})
        intents[i.policy().mandate_id] = i
    return svc, intents


__all__ = [
    "API_VERSION",
    "MAX_BODY_BYTES",
    "ApiError",
    "PreflightService",
    "create_app",
    "demo_service",
]
