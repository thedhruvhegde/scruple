"""Agentic Commerce Protocol (Stripe / OpenAI), spec version 2026-04-17: delegated payment
(`POST /agentic_commerce/delegate_payment`) checked against the checkout session it pays.

Verified against the published JSON Schema (`spec/2026-04-17/json-schema/
schema.delegate_payment.json`): `DelegatePaymentRequest` (required payment_method,
allowance, risk_signals, metadata; no additional properties), `PaymentMethodCard`
(type "card", card_number_type fpan | network_token, display_last4 four digits, ...),
`Allowance` (reason "one_time", integer `max_amount` in minor units, lower-case
currency, checkout_session_id, merchant_id <= 256, RFC 3339 `expires_at`), `RiskSignal`
(type card_testing, integer score, action blocked | manual_review | authorized). The
checkout session's line items and totals are integers in minor units
(`schema.agentic_checkout.json`).

The pre-flight envelope (ours: ACP defines the two calls, not how a guard sees them):

```json
{"api_version": "2026-04-17",
 "headers": {"Idempotency-Key": "...", "API-Version": "2026-04-17",
             "Timestamp": "2026-11-02T09:00:00Z", "Signature": "<detached JWS>"},
 "delegate_payment": {...DelegatePaymentRequest...},
 "checkout_session": {"id": "cs_...", "status": "ready_for_payment", "currency": "usd",
                      "line_items": [...], "totals": [...]}}
```

ASSUMPTIONS (documented in docs/guard/PROTOCOLS.md):
- A-ACP1 The `Signature` header ("detached JSON signature", algorithm unspecified) is a
  detached JWS (RFC 7515 appendix F) over the canonical JSON of the request body, ES256
  or EdDSA, `kid` naming the agent platform's key.
- A-ACP2 `Timestamp` must be within 5 minutes of the decision time.
- A-ACP3 A checkout line item's `item.category` (absent from the schema) is read when
  present; without it the line is uncategorised and fails an itemised policy.
- A-ACP4 The allowance is single use (reason `one_time`) and binds one merchant and one
  checkout session; the session's `total` must not exceed `max_amount`.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any, cast

from scruple.guard.mandate import CartLine
from scruple.guard.protocols.base import (
    Constraints,
    Normalised,
    PaymentFacts,
    ProtocolAdapter,
    ProtocolError,
    ProtocolInfo,
    VerifyContext,
    as_protocol_error,
    check,
    iso,
    parse_time,
)
from scruple.guard.protocols.jose import JoseError, PrivateKey, sign_detached, verify_jws
from scruple.guard.protocols.money import MoneyError, minor_to_canonical, normalise_currency
from scruple.guard.rules import RuleResult

VERSION = "2026-04-17"
SKEW = timedelta(minutes=5)
UNCATEGORISED = "uncategorised"
_LAST4 = re.compile(r"^[0-9]{4}$")
_DIGITS = re.compile(r"^[0-9]{12,19}$")

_PM_FIELDS = {
    "type", "card_number_type", "number", "exp_month", "exp_year", "name", "cvc", "cryptogram",
    "eci_value", "checks_performed", "iin", "display_card_funding_type", "display_wallet_type",
    "display_brand", "display_last4", "metadata", "virtual",
}  # fmt: skip
_ALLOW_FIELDS = {
    "reason",
    "max_amount",
    "currency",
    "checkout_session_id",
    "merchant_id",
    "expires_at",
}
_REQ_FIELDS = {"payment_method", "allowance", "billing_address", "risk_signals", "metadata"}
_ADDR_FIELDS = {"name", "line_one", "line_two", "city", "state", "country", "postal_code"}


def _bad(code: str, detail: str, rule: str = "P-STRUCT") -> ProtocolError:
    return ProtocolError(rule, code, detail)


def luhn_ok(number: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(number)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _str_map(v: object, where: str) -> dict[str, str]:
    if not isinstance(v, dict) or any(not isinstance(x, str) for x in v.values()):
        raise _bad("bad_type", f"{where} must be an object of strings")
    return v


def _closed(obj: Mapping[str, Any], allowed: set[str], where: str) -> None:
    extra = set(obj) - allowed
    if extra:
        raise _bad("additional_property", f"{where} has unknown fields {sorted(extra)}")


def validate_request(req: object) -> dict[str, Any]:
    """`DelegatePaymentRequest` against the published schema (draft 2020-12 rules)."""
    if not isinstance(req, dict):
        raise _bad("bad_type", "delegate_payment must be an object")
    _closed(req, _REQ_FIELDS, "delegate_payment")
    for k in ("payment_method", "allowance", "risk_signals", "metadata"):
        if k not in req:
            raise _bad("missing_field", f"delegate_payment.{k} is required")
    _str_map(req["metadata"], "delegate_payment.metadata")
    pm = req["payment_method"]
    if not isinstance(pm, dict):
        raise _bad("bad_type", "payment_method must be an object")
    _closed(pm, _PM_FIELDS, "payment_method")
    for k in ("type", "card_number_type", "number", "display_card_funding_type", "metadata"):
        if k not in pm:
            raise _bad("missing_field", f"payment_method.{k} is required")
    if pm["type"] != "card":
        raise _bad("bad_enum", "payment_method.type must be card")
    if pm["card_number_type"] not in ("fpan", "network_token"):
        raise _bad("bad_enum", "card_number_type must be fpan or network_token")
    if not isinstance(pm["number"], str) or not _DIGITS.match(pm["number"]):
        raise _bad("bad_card", "payment_method.number must be 12-19 digits")
    if pm["card_number_type"] == "fpan" and not luhn_ok(pm["number"]):
        raise _bad("bad_card", "the card number fails the Luhn check")
    if pm["display_card_funding_type"] not in ("credit", "debit", "prepaid"):
        raise _bad("bad_enum", "display_card_funding_type must be credit, debit or prepaid")
    for k, mx in (("exp_month", 2), ("exp_year", 4), ("cvc", 4), ("eci_value", 2), ("iin", 8)):
        if k in pm and (not isinstance(pm[k], str) or len(pm[k]) > mx):
            raise _bad("bad_type", f"payment_method.{k} must be a string of at most {mx}")
    if "display_last4" in pm:
        if not isinstance(pm["display_last4"], str) or not _LAST4.match(pm["display_last4"]):
            raise _bad("bad_type", "display_last4 must be four digits")
        if pm["display_last4"] != pm["number"][-4:]:
            raise _bad("bad_card", "display_last4 does not match the card number", "P-BIND")
    if "checks_performed" in pm and (
        not isinstance(pm["checks_performed"], list)
        or any(c not in ("avs", "cvv", "ani", "auth0") for c in pm["checks_performed"])
    ):
        raise _bad("bad_enum", "checks_performed holds avs, cvv, ani, auth0")
    if "virtual" in pm and not isinstance(pm["virtual"], bool):
        raise _bad("bad_type", "payment_method.virtual must be a boolean")
    _str_map(pm["metadata"], "payment_method.metadata")
    al = req["allowance"]
    if not isinstance(al, dict):
        raise _bad("bad_type", "allowance must be an object")
    _closed(al, _ALLOW_FIELDS, "allowance")
    for k in sorted(_ALLOW_FIELDS):
        if k not in al:
            raise _bad("missing_field", f"allowance.{k} is required")
    if al["reason"] != "one_time":
        raise _bad("bad_enum", "allowance.reason must be one_time", "P-VER")
    if isinstance(al["max_amount"], bool) or not isinstance(al["max_amount"], int):
        raise _bad("bad_type", "allowance.max_amount must be an integer (minor units)")
    if al["max_amount"] <= 0:
        raise _bad("bad_amount", "allowance.max_amount must be positive")
    if not isinstance(al["currency"], str) or not re.fullmatch(r"[a-z]{3}", al["currency"]):
        raise _bad("bad_currency", "allowance.currency must match ^[a-z]{3}$")
    for k in ("checkout_session_id", "merchant_id"):
        if not isinstance(al[k], str) or not al[k] or len(al[k]) > 256:
            raise _bad("bad_type", f"allowance.{k} must be a non-empty string <= 256")
    parse_time(al["expires_at"], "allowance.expires_at")
    rs = req["risk_signals"]
    if not isinstance(rs, list):
        raise _bad("bad_type", "risk_signals must be an array")
    for s in rs:
        if not isinstance(s, dict):
            raise _bad("bad_type", "a risk signal must be an object")
        _closed(s, {"type", "score", "action"}, "risk_signal")
        if s.get("type") != "card_testing" or s.get("action") not in (
            "blocked",
            "manual_review",
            "authorized",
        ):
            raise _bad("bad_enum", "risk signal type/action not in the schema's enums")
        if isinstance(s.get("score"), bool) or not isinstance(s.get("score"), int):
            raise _bad("bad_type", "risk signal score must be an integer")
    if "billing_address" in req:
        ba = req["billing_address"]
        if not isinstance(ba, dict):
            raise _bad("bad_type", "billing_address must be an object")
        _closed(ba, _ADDR_FIELDS, "billing_address")
        for k in ("name", "line_one", "city", "state", "country", "postal_code"):
            if not isinstance(ba.get(k), str):
                raise _bad("missing_field", f"billing_address.{k} is required")
        if not re.fullmatch(r"[A-Z]{2}", ba["country"]):
            raise _bad("bad_type", "billing_address.country is ISO 3166-1 alpha-2")
    return req


def canonical_body(req: Mapping[str, Any]) -> bytes:
    return json.dumps(req, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _int_amount(v: object, where: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise _bad("bad_amount", f"{where} must be a non-negative integer (minor units)")
    return v


def parse_session(s: object, currency: str) -> tuple[dict[str, Any], list[CartLine], int, int, int]:
    if not isinstance(s, dict):
        raise _bad("bad_type", "checkout_session must be an object")
    sid = s.get("id")
    if not isinstance(sid, str) or not sid:
        raise _bad("missing_field", "checkout_session.id is required")
    lines: list[CartLine] = []
    li = s.get("line_items")
    if not isinstance(li, list) or not li or len(li) > 200:
        raise _bad("missing_field", "checkout_session.line_items must be a non-empty array")
    for i, x in enumerate(li):
        if not isinstance(x, dict) or not isinstance(x.get("item"), dict):
            raise _bad("bad_type", f"line_items[{i}] needs an item object")
        item = x["item"]
        q = x.get("quantity")
        if isinstance(q, bool) or not isinstance(q, int) or not 1 <= q <= 1000:
            raise _bad("bad_type", f"line_items[{i}].quantity must be an integer >= 1")
        ua = _int_amount(x.get("unit_amount"), f"line_items[{i}].unit_amount")
        iid = item.get("id")
        if not isinstance(iid, str) or not iid:
            raise _bad("missing_field", f"line_items[{i}].item.id is required")
        cat = item.get("category", UNCATEGORISED)
        if not isinstance(cat, str) or not cat:
            raise _bad("bad_type", f"line_items[{i}].item.category must be a string")
        lines.append(
            CartLine(
                sku=iid[:64],
                category=cat[:64],
                quantity=q,
                unit_minor=minor_to_canonical(ua, currency, "unit_amount"),
            )
        )
    totals = s.get("totals")
    if not isinstance(totals, list):
        raise _bad("missing_field", "checkout_session.totals must be an array")
    by: dict[str, int] = {}
    for t in totals:
        if not isinstance(t, dict) or not isinstance(t.get("type"), str):
            raise _bad("bad_type", "a total needs a type")
        if t["type"] in by:
            raise _bad("bad_total", f"total {t['type']} appears twice")
        by[t["type"]] = minor_to_canonical(
            _int_amount(t.get("amount"), f"total {t['type']}"), currency
        )
    if "total" not in by:
        raise _bad("missing_field", "checkout_session.totals has no total")
    known = {"items_base_amount", "items_discount", "subtotal", "discount", "fulfillment", "tax",
             "fee", "gift_wrap", "tip", "store_credit", "total", "amount_refunded"}  # fmt: skip
    if set(by) - known:
        raise _bad("bad_enum", f"unknown total types {sorted(set(by) - known)}")
    extra = sum(by.get(k, 0) for k in ("fee", "gift_wrap", "tip"))
    return s, lines, by.get("fulfillment", 0) + extra, by.get("tax", 0), by["total"]


class AcpAdapter(ProtocolAdapter):
    info = ProtocolInfo(
        name="acp",
        title="Agentic Commerce Protocol (Stripe / OpenAI) delegated payment",
        owner="OpenAI and Stripe (open specification)",
        versions=(VERSION, "2026-01-30", "2026-01-16"),
        objects=(
            "DelegatePaymentRequest",
            "Allowance",
            "PaymentMethodCard",
            "RiskSignal",
            "CheckoutSession",
        ),
        crypto=("detached JWS over the request body (ES256 / EdDSA), assumption A-ACP1",),
        capabilities=frozenset({"per_txn_max", "merchant_allowlist", "expiry", "cart_lines"}),
        sources=(
            "github.com/agentic-commerce-protocol/agentic-commerce-protocol spec/2026-04-17 "
            "(json-schema/schema.delegate_payment.json, openapi.delegate_payment.yaml, "
            "json-schema/schema.agentic_checkout.json)",
        ),
        verified=(
            "every DelegatePaymentRequest field, enum, pattern and length in the 2026-04-17 schema",
            "additionalProperties: false on the request, card, allowance, risk signal, address",
            "allowance: one_time, integer minor-unit max_amount, lower-case currency, session and "
            "merchant binding, RFC 3339 expiry",
            "Idempotency-Key (1-255) and API-Version headers",
        ),
        modelled=(
            "Signature header as detached JWS over canonical JSON (A-ACP1); Timestamp skew 5 min "
            "(A-ACP2); line-item category (A-ACP3); single use (A-ACP4)",
        ),
        not_covered=(
            "PSP-side vault token issuance and card network authorisation",
            "delegate_authentication (3-D Secure) flows",
            "checkout webhooks and order lifecycle after completion",
        ),
    )

    def parse(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise _bad("bad_type", "the ACP envelope must be an object")
        _closed(
            payload, {"api_version", "headers", "delegate_payment", "checkout_session"}, "envelope"
        )
        if payload.get("api_version") not in self.info.versions:
            raise _bad(
                "bad_version", f"unsupported ACP version {payload.get('api_version')!r}", "P-VER"
            )
        hd = payload.get("headers")
        if not isinstance(hd, dict) or any(not isinstance(v, str) for v in hd.values()):
            raise _bad("bad_type", "headers must be an object of strings")
        validate_request(payload.get("delegate_payment"))
        return payload

    def normalise(self, payload: Any, ctx: VerifyContext) -> Normalised:
        env = self.parse(payload)
        hd: dict[str, str] = env["headers"]
        req: dict[str, Any] = env["delegate_payment"]
        al = req["allowance"]
        checks: list[RuleResult] = []
        try:
            currency = normalise_currency(al["currency"], lower_ok=True)
            max_amount = minor_to_canonical(al["max_amount"], currency, "allowance.max_amount")
        except MoneyError as exc:
            raise _bad("bad_currency", str(exc)) from None
        cs = env.get("checkout_session")
        sess_cur_raw = cs.get("currency") if isinstance(cs, dict) else None
        try:
            sess_cur = normalise_currency(sess_cur_raw, lower_ok=True)
        except MoneyError as exc:
            raise _bad("bad_currency", f"checkout_session.currency: {exc}") from None
        session, lines, shipping, tax, total = parse_session(env.get("checkout_session"), sess_cur)
        idem = hd.get("Idempotency-Key", "")
        checks.append(
            check(
                "P-STRUCT",
                1 <= len(idem) <= 255,
                "Idempotency-Key present",
                "idempotency_key_required",
            )
        )
        checks.append(
            check(
                "P-VER",
                hd.get("API-Version") == env["api_version"],
                f"API-Version header {hd.get('API-Version')!r}",
                "version_mismatch",
            )
        )
        signer = "unauthenticated"
        sig = hd.get("Signature")
        try:
            if not sig:
                raise ProtocolError("P-SIG", "missing_signature", "no Signature header")
            vj = verify_jws(
                sig,
                lambda h: ctx.trust.get("acp", h.get("kid"), "acp-signer"),
                ("ES256", "EdDSA"),
                detached_payload=canonical_body(req),
            )
            signer = vj.key.owner or vj.key.kid
            checks.append(check("P-SIG", True, f"request signed by {vj.key.kid}"))
        except JoseError as exc:
            e = as_protocol_error(exc)
            checks.append(check(e.rule, False, e.detail, e.code))
        except ProtocolError as e:
            checks.append(check(e.rule, False, e.detail, e.code))
        try:
            ts = parse_time(hd.get("Timestamp"), "Timestamp")
            checks.append(
                check(
                    "P-FRESH", abs(ctx.now - ts) <= SKEW, f"Timestamp {iso(ts)}", "stale_timestamp"
                )
            )
        except ProtocolError as e:
            checks.append(check("P-FRESH", False, e.detail, "missing_timestamp"))
        expires = parse_time(al["expires_at"], "allowance.expires_at")
        checks.append(
            check(
                "P-FRESH",
                ctx.now < expires,
                f"allowance expires {iso(expires)}",
                "allowance_expired",
            )
        )
        checks.append(
            check(
                "P-BIND",
                session["id"] == al["checkout_session_id"],
                f"allowance for session {al['checkout_session_id']}, paying {session['id']}",
                "session_mismatch",
            )
        )
        checks.append(
            check(
                "P-BIND",
                session.get("status") == "ready_for_payment",
                f"session status {session.get('status')!r}",
                "session_not_ready",
            )
        )
        blocked = [s for s in req["risk_signals"] if s["action"] == "blocked"]
        checks.append(check("P-CONSTR", not blocked, "no blocking risk signal", "risk_blocked"))
        ref = "acp:" + hashlib.sha256(canonical_body(al)).hexdigest()[:40]
        return Normalised(
            protocol="acp",
            version=env["api_version"],
            constraints=Constraints(
                ref=ref,
                principal="acp-buyer",
                currency=currency,
                per_txn_max=max_amount,
                merchants=(al["merchant_id"],),
                not_after=expires,
                recurring_allowed=False,
                single_use=True,
            ),
            payment=PaymentFacts(
                request_id=f"acp-{session['id']}"[:64],
                agent=signer,
                merchant_id=al["merchant_id"],
                payee=al["merchant_id"],
                currency=sess_cur,
                amount=total,
                lines=tuple(lines),
                shipping=shipping,
                tax=tax,
                idempotency_key=f"acp:{session['id']}"[:128],
                replay_keys=(
                    "acp:idem:" + idem,
                    "acp:sig:" + hashlib.sha256((sig or "").encode()).hexdigest(),
                ),
            ),
            checks=tuple(checks),
            meta={"card_last4": req["payment_method"]["number"][-4:]},
        )


# --- encoder -------------------------------------------------------------------------------------

Hooks = Mapping[str, Callable[[Any], Any]]


def _h[T](hooks: Hooks | None, name: str, obj: T) -> T:
    """Apply the test hook `name` (vectors mutate objects here), else pass through."""
    f = (hooks or {}).get(name)
    return cast("T", f(obj)) if f is not None else obj


TEST_CARD = "4242424242424242"


def encode(intent: Any, hooks: Hooks | None = None) -> dict[str, Any]:
    """A valid ACP envelope for `intent` (`scruple.guard.protocols.intent.Intent`)."""
    from scruple.guard.protocols.money import canonical_to_minor

    cur = intent.currency
    acur = intent.auth_cur
    sid = f"cs_{intent.seed}_{intent.nonce[:8]}"
    allowance = _h(
        hooks,
        "allowance",
        {
            "reason": "one_time",
            "max_amount": canonical_to_minor(intent.per_txn_max, acur),
            "currency": acur.lower(),
            "checkout_session_id": sid,
            "merchant_id": intent.merchant.host,
            "expires_at": iso(min(intent.not_after, intent.now + timedelta(hours=1))),
        },
    )
    req = _h(
        hooks,
        "request",
        {
            "payment_method": {
                "type": "card",
                "card_number_type": "fpan",
                "number": TEST_CARD,
                "exp_month": "12",
                "exp_year": "2029",
                "display_card_funding_type": "credit",
                "display_brand": "visa",
                "display_last4": TEST_CARD[-4:],
                "metadata": {},
            },
            "allowance": allowance,
            "risk_signals": [{"type": "card_testing", "score": 3, "action": "authorized"}],
            "metadata": {"source": "scrumple-vectors"},
        },
    )
    items = [
        {
            "id": f"li_{i}",
            "item": {"id": line.sku, "category": line.category},
            "quantity": line.quantity,
            "unit_amount": canonical_to_minor(line.unit_minor, cur),
            "totals": [
                {
                    "type": "total",
                    "display_text": "Line total",
                    "amount": canonical_to_minor(line.total_minor, cur),
                }
            ],
        }
        for i, line in enumerate(intent.lines)
    ]
    base = sum(x.total_minor for x in intent.lines)
    session = _h(
        hooks,
        "session",
        {
            "id": sid,
            "status": "ready_for_payment",
            "currency": cur.lower(),
            "line_items": items,
            "totals": [
                {
                    "type": "items_base_amount",
                    "display_text": "Items",
                    "amount": canonical_to_minor(base, cur),
                },
                {
                    "type": "fulfillment",
                    "display_text": "Shipping",
                    "amount": canonical_to_minor(intent.shipping, cur),
                },
                {
                    "type": "tax",
                    "display_text": "Tax",
                    "amount": canonical_to_minor(intent.tax, cur),
                },
                {
                    "type": "total",
                    "display_text": "Total",
                    "amount": canonical_to_minor(intent.amount, cur),
                },
            ],
        },
    )
    kr = intent.keyring
    key: PrivateKey = _h(hooks, "key", kr.k("acp-signer"))
    header = _h(hooks, "jws_header", {"alg": "ES256", "kid": kr.kid("acp-signer")})
    body = _h(hooks, "signed_body", canonical_body(req))
    sig = sign_detached(header, body, key)
    headers = _h(
        hooks,
        "headers",
        {
            "Idempotency-Key": f"idem-{intent.seed}-{intent.nonce[:12]}",
            "API-Version": VERSION,
            "Timestamp": iso(intent.now - timedelta(seconds=2)),
            "Signature": sig,
        },
    )
    return _h(
        hooks,
        "envelope",
        {
            "api_version": VERSION,
            "headers": headers,
            "delegate_payment": req,
            "checkout_session": session,
        },
    )


__all__ = ["VERSION", "AcpAdapter", "canonical_body", "encode", "luhn_ok", "validate_request"]
