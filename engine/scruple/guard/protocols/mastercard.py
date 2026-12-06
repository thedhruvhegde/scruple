"""Mastercard Agent Pay: Verifiable Intent v0.1 credential chains (the user's authorisation
of an agent, as layered SD-JWTs), plus the structure of the Agentic Token the agent pays
with.

Verified against github.com/agent-intent/verifiable-intent spec/credential-format.md and
spec/constraints.md (Draft v0.1, maintained by Mastercard; verifiableintent.dev):

- ES256 at every layer, `_sd_alg` "sha-256", layers joined with `~`;
- L1 (issuer SD-JWT, `typ` sd+jwt): `iss`, `sub`, `iat`, `exp` (at most one year),
  `vct`, `cnf.jwk` (the user's key), `pan_last_four`, `scheme`; no `sd_hash`;
- L2 (user KB-SD-JWT signed with L1's cnf key): `typ` kb-sd-jwt (immediate) or
  kb-sd-jwt+kb (autonomous), `nonce`, `aud`, `iat`, `exp`, `sd_hash` =
  B64U(SHA-256(serialised L1)), `delegate_payload`. Immediate mandates are closed (final
  values, no cnf / constraints, lifetime 15 minutes); autonomous mandates are open, both
  carry the same `cnf.jwk` (with `kid`) and at least one constraint, and live no longer
  than L1;
- L3a / L3b (agent KB-SD-JWTs, autonomous only, `typ` kb-sd-jwt, `kid` = L2 cnf kid, no
  `cnf`, own nonce, lifetime at most 1 hour): L3a to the network carries the closed
  payment mandate (`transaction_id`, `payee`, `payment_amount` in minor units), L3b to the
  merchant the closed checkout (`checkout_jwt`, `checkout_hash`); `transaction_id` equals
  L3b's `checkout_hash`;
- constraint types `mandate.checkout.allowed_merchants`, `mandate.checkout.line_items`,
  `mandate.payment.allowed_payees`, `mandate.payment.amount_range`,
  `mandate.payment.budget`, `mandate.payment.recurrence`,
  `mandate.payment.agent_recurrence` (needs amount_range and budget),
  `mandate.payment.reference`; unknown types always fail an open mandate.

Envelope (ours): `{"vi_version": "0.1", "mode": "autonomous" | "immediate", "chain":
"L1~L2~[L3a~L3b~]", "agentic_token": {...}?}`.

ASSUMPTIONS: A-MC1 the Guard (at the agent's wallet / credential provider) sees L3a and
L3b together, each `sd_hash`-bound to the full L2 presentation; A-MC2 L3a's `aud` is the
verifier's configured network audience and L3b's `aud` the checkout's merchant; A-MC3
SHOULD-level lifetimes (L1 one year, immediate L2 15 minutes) are enforced as MUST;
A-MC4 the Agentic Token (network token + dynamic cryptogram, "DTVC") is checked for
shape only: 13-19 digit token passing the Luhn check, 3-4 digit cryptogram, expiry; its
cryptogram is validated by the network, not here. A-CO1 the checkout JWT's shape.
Not covered: Web Bot Auth agent recognition at the CDN (see the Visa TAP adapter for the
RFC 9421 checks), agent registration, token provisioning, network authorisation.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import timedelta
from typing import Any, cast

from scruple.guard.protocols.acp import luhn_ok
from scruple.guard.protocols.ap2 import (
    bind_closed,
    by_vct,
    checkout_jwt,
    constraints_from,
    delegate_payload,
    holder_key,
    open_constraints,
    time_window,
)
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
    parse_epoch,
)
from scruple.guard.protocols.jose import (
    JoseError,
    KeyRecord,
    PrivateKey,
    b64u_decode,
    json_object,
    jwk_of,
    sha256_b64u,
    thumbprint,
)
from scruple.guard.protocols.mandates import OpenTerms, checkout_hash, parse_constraints
from scruple.guard.protocols.sdjwt import (
    Disclosures,
    Layer,
    digest,
    issue,
    parse_chain,
    serialise_chain,
    verify_layer,
)
from scruple.guard.rules import RuleResult

VERSION = "0.1"
L1_MAX = timedelta(days=366)
L2_IMMEDIATE_MAX = timedelta(minutes=15)
L3_MAX = timedelta(hours=1)


def _bad(rule: str, code: str, detail: str) -> ProtocolError:
    return ProtocolError(rule, code, detail)


def _header(layer: Layer) -> dict[str, Any]:
    return json_object(b64u_decode(layer.jwt.split(".")[0], "header"), "header")


def _verify(
    layer: Layer, key: KeyRecord, typ: tuple[str, ...], prev: Layer | None
) -> dict[str, Any]:
    try:
        return verify_layer(layer, key, ("ES256",), typ=typ, prev=prev).claims
    except JoseError as exc:
        e = as_protocol_error(exc)
        if e.rule == "P-SIG" and prev is not None:
            raise _bad(
                "P-CHAIN",
                "kb_signature",
                "a layer is not signed with the key the previous layer binds",
            ) from None
        raise e from None


def _lifetime(
    claims: Mapping[str, Any],
    where: str,
    mx: timedelta,
    ctx: VerifyContext,
    checks: list[RuleResult],
) -> None:
    iat = parse_epoch(claims.get("iat"), f"{where}.iat")
    exp = parse_epoch(claims.get("exp"), f"{where}.exp")
    checks.append(
        check(
            "P-FRESH", iat <= ctx.now + ctx.skew, f"{where} iat {iat.isoformat()}", "iat_in_future"
        )
    )
    checks.append(
        check("P-FRESH", ctx.now < exp + ctx.skew, f"{where} exp {exp.isoformat()}", "expired")
    )
    checks.append(
        check(
            "P-FRESH",
            timedelta(0) < exp - iat <= mx,
            f"{where} lifetime {exp - iat} (max {mx})",
            "lifetime",
        )
    )


def validate_agentic_token(tok: object) -> None:
    if not isinstance(tok, dict) or set(tok) - {"token", "dtvc", "exp_month", "exp_year"}:
        raise _bad(
            "P-STRUCT", "bad_agentic_token", "agentic_token is {token, dtvc, exp_month, exp_year}"
        )
    t = tok.get("token")
    if not isinstance(t, str) or not re.fullmatch(r"[0-9]{13,19}", t) or not luhn_ok(t):
        raise _bad(
            "P-STRUCT", "bad_agentic_token", "agentic_token.token must be 13-19 digits passing Luhn"
        )
    if not re.fullmatch(r"[0-9]{3,4}", str(tok.get("dtvc"))):
        raise _bad(
            "P-STRUCT", "bad_agentic_token", "agentic_token.dtvc must be a 3-4 digit cryptogram"
        )
    if not re.fullmatch(r"(0[1-9]|1[0-2])", str(tok.get("exp_month"))) or not re.fullmatch(
        r"20[0-9]{2}", str(tok.get("exp_year"))
    ):
        raise _bad("P-STRUCT", "bad_agentic_token", "agentic_token expiry malformed")


class MastercardAdapter(ProtocolAdapter):
    info = ProtocolInfo(
        name="mastercard",
        title="Mastercard Agent Pay: Verifiable Intent v0.1 + Agentic Token",
        owner="Mastercard (open specification, Apache-2.0)",
        versions=(VERSION,),
        objects=(
            "L1 issuer SD-JWT",
            "L2 user KB-SD-JWT (immediate or autonomous)",
            "L3a / L3b agent KB-SD-JWTs",
            "Agentic Token",
        ),
        crypto=(
            "SD-JWT with ES256 at every layer",
            "sd_hash chaining",
            "cnf key binding with kid match",
        ),
        capabilities=frozenset(
            {
                "per_txn_max",
                "budget",
                "merchant_allowlist",
                "payee_allowlist",
                "expiry",
                "cart_lines",
                "agent_recurrence",
                "min_amount",
            }
        ),
        sources=(
            "github.com/agent-intent/verifiable-intent spec/credential-format.md (Draft v0.1)",
            "github.com/agent-intent/verifiable-intent spec/constraints.md",
            "developer.mastercard.com Agent Pay documentation "
            "(Verifiable Intent, Agentic Token overview)",
        ),
        verified=(
            "layer typ values, ES256, _sd_alg, sd_hash, cnf binding and kid match per layer",
            "lifetimes: L1 1 year, immediate L2 15 minutes, autonomous L2 within L1, L3 1 hour",
            "every registered constraint type with its inclusivity rules; unknown types fail",
            "transaction_id = checkout_hash; payment.reference pairing; distinct L2 / L3 nonces",
        ),
        modelled=("A-MC1..4 and A-CO1 (see the module docstring)",),
        not_covered=(
            "Web Bot Auth at the CDN layer",
            "agent registration and token provisioning",
            "network authorisation of the DTVC",
        ),
    )

    def parse(self, payload: Any) -> tuple[str, list[Layer]]:
        if not isinstance(payload, dict) or set(payload) - {
            "vi_version",
            "mode",
            "chain",
            "agentic_token",
        }:
            raise _bad(
                "P-STRUCT",
                "bad_envelope",
                "the VI envelope is {vi_version, mode, chain, agentic_token?}",
            )
        if payload.get("vi_version") != VERSION:
            raise _bad(
                "P-VER", "bad_version", f"Verifiable Intent version {payload.get('vi_version')!r}"
            )
        mode = payload.get("mode")
        if mode not in ("autonomous", "immediate"):
            raise _bad("P-STRUCT", "bad_mode", "mode must be autonomous or immediate")
        if "agentic_token" in payload:
            validate_agentic_token(payload["agentic_token"])
        try:
            layers = parse_chain(payload.get("chain"))
        except JoseError as exc:
            raise as_protocol_error(exc) from None
        if len(layers) != (4 if mode == "autonomous" else 2):
            raise _bad(
                "P-STRUCT",
                "layer_count",
                f"{mode} mode has {4 if mode == 'autonomous' else 2} layers, got {len(layers)}",
            )
        return mode, layers

    def normalise(self, payload: Any, ctx: VerifyContext) -> Normalised:
        mode, layers = self.parse(payload)
        checks: list[RuleResult] = []
        l1, l2 = layers[0], layers[1]
        try:
            issuer = ctx.trust.get("mastercard", _header(l1).get("kid"), "vi-issuer")
        except JoseError as exc:
            raise as_protocol_error(exc) from None
        c1 = _verify(l1, issuer, ("sd+jwt",), None)
        checks.append(check("P-SIG", True, f"L1 signed by {issuer.kid}"))
        _lifetime(c1, "L1", L1_MAX, ctx, checks)
        for k in ("iss", "sub", "vct", "pan_last_four", "scheme"):
            if not isinstance(c1.get(k), str):
                raise _bad("P-STRUCT", "missing_claim", f"L1 claim {k} is required")
        user = holder_key(c1, lambda _j: None, "vi-user")
        typ2 = ("kb-sd-jwt+kb",) if mode == "autonomous" else ("kb-sd-jwt",)
        c2 = _verify(l2, user, typ2, l1)
        checks.append(check("P-CHAIN", True, "L2 signed with L1's cnf key over L1's sd_hash"))
        l1_exp = parse_epoch(c1.get("exp"), "L1.exp")
        if mode == "immediate":
            _lifetime(c2, "L2", L2_IMMEDIATE_MAX, ctx, checks)
        else:
            _lifetime(c2, "L2", timedelta(days=30), ctx, checks)
        l2_exp = parse_epoch(c2.get("exp"), "L2.exp")
        checks.append(check("P-FRESH", l2_exp <= l1_exp, "L2 does not outlive L1", "outlives_l1"))
        n2 = c2.get("nonce")
        if not isinstance(n2, str) or len(n2) < 16:
            raise _bad("P-STRUCT", "bad_nonce", "L2 nonce must be at least 16 characters")
        mandates = delegate_payload(c2, "L2")
        principal = str(c1["sub"])
        nonces = ["vi:nonce:" + n2]
        if mode == "immediate":
            for m in mandates:
                if "cnf" in m or "constraints" in m:
                    raise _bad(
                        "P-STRUCT",
                        "immediate_open",
                        "immediate mandates carry no cnf or constraints",
                    )
            cc = by_vct(mandates, "mandate.checkout.1", "L2")
            cp = by_vct(mandates, "mandate.payment.1", "L2")
            terms = OpenTerms()
            agent = str(c2.get("aud", "unknown"))
            window = (parse_epoch(c2.get("iat"), "L2.iat"), l2_exp)
            ref = "vi:" + sha256_b64u(l2.serialise())
        else:
            oc = by_vct(mandates, "mandate.checkout.open.1", "L2")
            op = by_vct(mandates, "mandate.payment.open.1", "L2")
            kc = holder_key(
                oc, lambda j: ctx.trust.owner_of_thumbprint("mastercard", j), "vi-agent"
            )
            ka = holder_key(
                op, lambda j: ctx.trust.owner_of_thumbprint("mastercard", j), "vi-agent"
            )
            checks.append(
                check(
                    "P-CHAIN",
                    thumbprint(kc.key) == thumbprint(ka.key),
                    "checkout and payment mandates bind one agent key",
                    "cnf_mismatch",
                )
            )
            for m in (oc, op):
                cnf_kid = (
                    m["cnf"]["jwk"].get("kid") if isinstance(m["cnf"].get("jwk"), dict) else None
                )
                if not isinstance(cnf_kid, str):
                    raise _bad("P-STRUCT", "missing_kid", "autonomous cnf.jwk must include kid")
                if not isinstance(m.get("constraints"), list) or not m["constraints"]:
                    raise _bad(
                        "P-CONSTR", "no_constraints", f"{m['vct']} needs at least one constraint"
                    )
            terms = parse_constraints([oc, op], "vi")
            l3a, l3b = layers[2], layers[3]
            for name, lay in (("L3a", l3a), ("L3b", l3b)):
                hk = _header(lay).get("kid")
                checks.append(
                    check(
                        "P-CHAIN",
                        hk == ka.kid,
                        f"{name} kid {hk!r} vs L2 cnf kid {ka.kid!r}",
                        "kid_mismatch",
                    )
                )
            ca = _verify(l3a, ka, ("kb-sd-jwt",), l2)
            cb = _verify(l3b, ka, ("kb-sd-jwt",), l2)
            checks.append(
                check("P-CHAIN", True, "L3a and L3b signed with the agent key over L2's sd_hash")
            )
            for name, c in (("L3a", ca), ("L3b", cb)):
                _lifetime(c, name, L3_MAX, ctx, checks)
                if "cnf" in c:
                    raise _bad("P-STRUCT", "l3_cnf", f"{name} must not carry cnf")
                n = c.get("nonce")
                if not isinstance(n, str) or len(n) < 16:
                    raise _bad(
                        "P-STRUCT", "bad_nonce", f"{name} nonce must be at least 16 characters"
                    )
                checks.append(
                    check("P-NONCE", n != n2, f"{name} nonce differs from L2's", "nonce_reuse")
                )
                nonces.append("vi:nonce:" + n)
            checks.append(
                check(
                    "P-NONCE",
                    ca["nonce"] != cb["nonce"],
                    "L3a and L3b nonces differ",
                    "nonce_reuse",
                )
            )
            net = ctx.audiences.get("mastercard")
            checks.append(
                check("P-BIND", ca.get("aud") == net, f"L3a aud {ca.get('aud')!r}", "aud_mismatch")
            )
            cp = by_vct(delegate_payload(ca, "L3a"), "mandate.payment.1", "L3a")
            cc = by_vct(delegate_payload(cb, "L3b"), "mandate.checkout.1", "L3b")
            oc_disc = next(
                (d for d in l2.disclosures if _is_vct(d, "mandate.checkout.open.1")), None
            )
            if terms.reference is not None:
                checks.append(
                    check(
                        "P-CHAIN",
                        oc_disc is not None and digest(oc_disc) == terms.reference,
                        "payment.reference names the open checkout mandate",
                        "reference_mismatch",
                    )
                )
            agent = ka.owner
            window = (
                time_window([oc, op], "open mandate")
                if all("iat" in m and "exp" in m for m in (oc, op))
                else (
                    parse_epoch(c2.get("iat"), "L2.iat"),
                    l2_exp,
                )
            )
            ref = "vi:" + sha256_b64u(serialise_chain([l1, l2]))
        co, payee, amount, cur, cats = bind_closed(
            protocol="mastercard",
            ctx=ctx,
            terms=terms,
            closed_checkout=cc,
            closed_payment=cp,
            checks=checks,
            instrument_required=False,
        )
        if mode == "autonomous":
            checks.append(
                check(
                    "P-BIND",
                    cb.get("aud") == co.merchant.key,
                    f"L3b aud {cb.get('aud')!r}",
                    "aud_mismatch",
                )
            )
        lines = tuple(
            x.model_copy(update={"category": c}) for x, c in zip(co.lines, cats, strict=True)
        )
        cons: Constraints = constraints_from(
            protocol="mastercard", ref=ref, principal=principal, terms=terms, window=window
        )
        if terms.subscription:
            cons = replace(cons, recurring_allowed=True)
        tid = str(cp.get("transaction_id"))
        return Normalised(
            protocol="mastercard",
            version=VERSION,
            constraints=cons,
            payment=PaymentFacts(
                request_id="vi-" + hashlib.sha256(tid.encode()).hexdigest()[:24],
                agent=agent,
                merchant_id=co.merchant.key,
                payee=payee.key,
                currency=cur,
                amount=amount,
                lines=lines,
                shipping=co.shipping,
                tax=co.tax,
                idempotency_key=("vi:" + tid)[:128],
                replay_keys=tuple(nonces),
            ),
            checks=tuple(checks),
            meta={"mode": mode},
        )


def _is_vct(disc: str, vct: str) -> bool:
    from scruple.guard.protocols.money import loads_strict

    try:
        arr = loads_strict(b64u_decode(disc))
    except (JoseError, ValueError):
        return False
    return (
        isinstance(arr, list)
        and len(arr) == 2
        and isinstance(arr[1], dict)
        and arr[1].get("vct") == vct
    )


# --- encoder -------------------------------------------------------------------------------------

Hooks = Mapping[str, Callable[[Any], Any]]


def _h[T](hooks: Hooks | None, name: str, obj: T) -> T:
    """Apply the test hook `name` (vectors mutate objects here), else pass through."""
    f = (hooks or {}).get(name)
    return cast("T", f(obj)) if f is not None else obj


def encode(intent: Any, hooks: Hooks | None = None, *, mode: str = "autonomous") -> dict[str, Any]:
    from scruple.guard.protocols.money import canonical_to_minor

    kr = intent.keyring
    now = int(intent.now.timestamp())
    user: PrivateKey = kr.k("vi-user")
    agent: PrivateKey = kr.k("vi-agent")
    d1 = Disclosures.new(f"vi-l1-{intent.seed}-{intent.nonce}")
    l1_payload = _h(
        hooks,
        "l1_payload",
        {
            "iss": "https://credentials.mastercard.com",
            "sub": kr.principal,
            "iat": int(intent.not_before.timestamp()) - 86400,
            "exp": int(intent.not_before.timestamp()) + 300 * 86400,
            "vct": "https://credentials.mastercard.com/card",
            "cnf": {"jwk": _h(hooks, "user_jwk", jwk_of(user))},
            "pan_last_four": "4444",
            "scheme": "Mastercard",
            "_sd_alg": "sha-256",
            "_sd": [d1.claim("email", "user@example.com", "email")],
        },
    )
    l1 = issue(
        _h(hooks, "l1_header", {"alg": "ES256", "typ": "sd+jwt", "kid": kr.kid("vi-issuer")}),
        l1_payload,
        _h(hooks, "issuer_key", kr.k("vi-issuer")),
        d1,
    )
    l1 = _h(hooks, "l1_layer", l1)
    cj = checkout_jwt(intent, hooks, "mastercard")
    ch = checkout_hash(cj)
    closed_payment = _h(
        hooks,
        "closed_payment",
        {
            "vct": "mandate.payment.1",
            "transaction_id": ch,
            "payee": {
                "id": intent.payee("mastercard"),
                "name": intent.merchant.name,
                "website": intent.merchant.website,
            },
            "payment_amount": {
                "amount": canonical_to_minor(intent.amount, intent.currency),
                "currency": intent.currency,
            },
        },
    )
    closed_checkout = _h(
        hooks,
        "closed_checkout",
        {"vct": "mandate.checkout.1", "checkout_jwt": cj, "checkout_hash": ch},
    )
    d2 = Disclosures.new(f"vi-l2-{intent.seed}-{intent.nonce}")
    if mode == "immediate":
        l2_payload = {
            "nonce": "n2-" + intent.nonce[:24],
            "aud": kr.agent,
            "iat": now - 30,
            "exp": now + 600,
            "sd_hash": sha256_b64u(l1.serialise()),
            "_sd_alg": "sha-256",
            "delegate_payload": [
                d2.element(closed_checkout, "cc"),
                d2.element(closed_payment, "cp"),
            ],
        }
        l2 = issue(
            {"alg": "ES256", "typ": "kb-sd-jwt"},
            _h(hooks, "l2_payload", l2_payload),
            _h(hooks, "user_key", user),
            d2,
        )
        l2 = _h(hooks, "l2_layer", l2)
        chain = _h(hooks, "chain", serialise_chain([l1, l2]))
        return _h(hooks, "envelope", {"vi_version": VERSION, "mode": "immediate", "chain": chain})
    agent_jwk = {**jwk_of(agent), "kid": kr.kid("vi-agent")}
    chk, pay = open_constraints(intent, "vi")
    oc = _h(
        hooks,
        "open_checkout",
        {
            "vct": "mandate.checkout.open.1",
            "cnf": {"jwk": agent_jwk},
            "iat": int(intent.not_before.timestamp()),
            "exp": int(intent.not_after.timestamp()),
            "constraints": chk
            or [
                {
                    "type": "mandate.checkout.allowed_merchants",
                    "allowed": [
                        {"id": m.host, "name": m.name, "website": m.website}
                        for m in intent.universe
                    ],
                }
            ],
        },
    )
    oc_ref = d2.element(oc, "open-checkout")
    pay = _h(
        hooks,
        "payment_constraints",
        [*pay, {"type": "mandate.payment.reference", "conditional_transaction_id": oc_ref["..."]}],
    )
    op = _h(
        hooks,
        "open_payment",
        {
            "vct": "mandate.payment.open.1",
            "cnf": {"jwk": _h(hooks, "cnf_jwk_payment", agent_jwk)},
            "iat": int(intent.not_before.timestamp()),
            "exp": int(intent.not_after.timestamp()),
            "constraints": pay,
        },
    )
    op_ref = d2.element(op, "open-payment")
    l2_payload = _h(
        hooks,
        "l2_payload",
        {
            "nonce": "n2-" + intent.nonce[:24],
            "aud": kr.agent,
            "iat": int(intent.not_before.timestamp()),
            "exp": min(
                int(intent.not_after.timestamp()), int(intent.not_before.timestamp()) + 29 * 86400
            ),
            "sd_hash": sha256_b64u(l1.serialise()),
            "_sd_alg": "sha-256",
            "delegate_payload": [oc_ref, op_ref],
        },
    )
    l2 = issue(
        _h(hooks, "l2_header", {"alg": "ES256", "typ": "kb-sd-jwt+kb"}),
        l2_payload,
        _h(hooks, "user_key", user),
        d2,
    )
    l2 = _h(hooks, "l2_layer", l2)
    d3a = Disclosures.new(f"vi-l3a-{intent.seed}-{intent.nonce}")
    d3b = Disclosures.new(f"vi-l3b-{intent.seed}-{intent.nonce}")
    sd2 = sha256_b64u(l2.serialise())
    l3a_payload = _h(
        hooks,
        "l3a_payload",
        {
            "nonce": "n3a-" + intent.nonce[:24],
            "aud": kr.audiences["mastercard"],
            "iat": now - 2,
            "exp": now + 300,
            "sd_hash": sd2,
            "_sd_alg": "sha-256",
            "delegate_payload": [d3a.element(closed_payment, "cp")],
        },
    )
    l3b_payload = _h(
        hooks,
        "l3b_payload",
        {
            "nonce": "n3b-" + intent.nonce[:24],
            "aud": intent.merchant.host,
            "iat": now - 2,
            "exp": now + 300,
            "sd_hash": sd2,
            "_sd_alg": "sha-256",
            "delegate_payload": [d3b.element(closed_checkout, "cc")],
        },
    )
    hdr = _h(hooks, "l3_header", {"alg": "ES256", "typ": "kb-sd-jwt", "kid": kr.kid("vi-agent")})
    akey = _h(hooks, "agent_key", agent)
    l3a = _h(hooks, "l3a_layer", issue(hdr, l3a_payload, akey, d3a))
    l3b = _h(hooks, "l3b_layer", issue(hdr, l3b_payload, akey, d3b))
    chain = _h(hooks, "chain", serialise_chain([l1, l2, l3a, l3b]))
    env: dict[str, Any] = {
        "vi_version": VERSION,
        "mode": "autonomous",
        "chain": chain,
        "agentic_token": {
            "token": "5555555555554444",
            "dtvc": "123",
            "exp_month": "09",
            "exp_year": "2029",
        },
    }
    return _h(hooks, "envelope", env)


__all__ = ["VERSION", "MastercardAdapter", "encode", "validate_agentic_token"]
