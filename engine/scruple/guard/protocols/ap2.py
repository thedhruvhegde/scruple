"""Google's Agent Payments Protocol (AP2) v0.2 (FIDO Alliance payments work): open and
closed checkout / payment mandates as delegated SD-JWTs, autonomous (human-not-present)
flow with the Trusted Agent Provider delegation model.

Verified against github.com/google-agentic-commerce/AP2 docs/ap2/ (specification.md
v0.2, agent_authorization.md, checkout_mandate.md, payment_mandate.md):

- mandate types `mandate.checkout.open.1`, `mandate.payment.open.1` (open: carry
  `constraints` and a `cnf` holder key) and `mandate.checkout.1`, `mandate.payment.1`
  (closed: bound to one transaction by a key-binding JWT signed with the `cnf` key);
- the Trusted Agent Provider's SD-JWT carries the open mandates as disclosures of a
  `delegate_payload` array (`_sd_alg` sha-256, ES256);
- the closed presentation is a `kb+sd-jwt` with `aud`, `nonce`, `iat`, `sd_hash`;
- closed checkout: `checkout_jwt` (merchant-signed) and `checkout_hash` =
  B64U(SHA-256(checkout_jwt)); closed payment: `transaction_id`, `payee`,
  `payment_amount {amount, currency}`, `payment_instrument`;
- constraints `checkout.allowed_merchants`, `checkout.line_items` (max-flow matching),
  `payment.amount_range`, `payment.budget`, `payment.allowed_payees`,
  `payment.agent_recurrence`, `payment.execution_date`, `payment.reference`,
  `payment.allowed_payment_instruments`, `payment.allowed_pisps`; unknown types fail.

Wire envelope (ours): `{"ap2_version": "0.2", "presentation": "<provider SD-JWT>~<agent
KB-SD-JWT>~"}`; the Guard sits at the agent's credential provider, so it sees the
checkout and payment mandates in one presentation (AP2 sends them to merchant and
credential provider separately).

ASSUMPTIONS: A-AP2-1 the closed payment's `transaction_id` equals the checkout's
`checkout_hash` (as in Verifiable Intent; AP2 binds them "by hash"); A-AP2-2 the closed
presentation is at most 5 minutes old (`iat`) and its `aud` is the verifier; A-AP2-3
decimal amounts are refused as ambiguous; A-AP2-4 without `payment.agent_recurrence` an
open payment mandate pays once (AP2: an agent "MUST NOT present subsequent open
mandates" until the first is rejected); A-AP2-5 both open mandates bind the same agent
key; A-CO1 the checkout JWT's shape (see `mandates.verify_checkout`).
Not covered: the human-present flow with a user credential (OpenID4VP / Digital
Credentials API), ISO mdoc mandates, receipts, the A2A transport.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, cast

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
    key_alg,
    key_from_jwk,
    sha256_b64u,
    sign_jws,
    thumbprint,
)
from scruple.guard.protocols.mandates import (
    Checkout,
    OpenTerms,
    Party,
    canonical,
    checkout_hash,
    currency_of,
    items_to_intent,
    match_items,
    parse_constraints,
    party,
    verify_checkout,
)
from scruple.guard.protocols.sdjwt import (
    Disclosures,
    Layer,
    VerifiedLayer,
    digest,
    issue,
    parse_chain,
    serialise_chain,
    verify_layer,
)
from scruple.guard.rules import RuleResult

VERSION = "0.2"
L1_TYPS = ("dc+sd-jwt", "sd+jwt")
KB_TYPS = ("kb+sd-jwt",)
KB_MAX_AGE = timedelta(minutes=5)


def _bad(rule: str, code: str, detail: str) -> ProtocolError:
    return ProtocolError(rule, code, detail)


def holder_key(
    mandate: Mapping[str, Any], trust_owner: Callable[[str], str | None], role: str
) -> KeyRecord:
    cnf = mandate.get("cnf")
    if not isinstance(cnf, dict) or "jwk" not in cnf:
        raise _bad("P-CHAIN", "missing_cnf", "an open mandate must carry cnf.jwk")
    try:
        key = key_from_jwk(cnf["jwk"])
    except JoseError as exc:
        raise as_protocol_error(exc) from None
    jkt = thumbprint(key)
    kid = cnf["jwk"].get("kid") if isinstance(cnf["jwk"].get("kid"), str) else jkt
    return KeyRecord(
        kid=kid,
        key=key,
        alg=key_alg(key),
        roles=frozenset({role}),
        owner=trust_owner(jkt) or f"jkt:{jkt}",
    )


def delegate_payload(claims: Mapping[str, Any], where: str) -> list[dict[str, Any]]:
    dp = claims.get("delegate_payload")
    if not isinstance(dp, list) or not dp or any(not isinstance(x, dict) for x in dp):
        raise _bad(
            "P-STRUCT",
            "missing_delegate_payload",
            f"{where}: delegate_payload must list disclosed mandates",
        )
    for x in dp:
        if not isinstance(x.get("vct"), str):
            raise _bad("P-STRUCT", "missing_vct", f"{where}: a mandate without vct")
    return dp


def by_vct(mandates: Sequence[Mapping[str, Any]], vct: str, where: str) -> dict[str, Any]:
    found = [m for m in mandates if m.get("vct") == vct]
    if len(found) != 1:
        raise _bad(
            "P-STRUCT", "mandate_count", f"{where}: expected exactly one {vct}, found {len(found)}"
        )
    return dict(found[0])


def time_window(mandates: Sequence[Mapping[str, Any]], where: str) -> tuple[datetime, datetime]:
    iats = [parse_epoch(m.get("iat"), f"{where}.iat") for m in mandates]
    exps = [parse_epoch(m.get("exp"), f"{where}.exp") for m in mandates]
    return max(iats), min(exps)


def bind_closed(
    *,
    protocol: str,
    ctx: VerifyContext,
    terms: OpenTerms,
    closed_checkout: Mapping[str, Any],
    closed_payment: Mapping[str, Any],
    checks: list[RuleResult],
    instrument_required: bool = True,
) -> tuple[Checkout, Party, int, str, list[str]]:
    """The closed mandates against the merchant's checkout and the open terms. Returns
    the checkout, payee, amount, currency and per-line categories."""
    cj = closed_checkout.get("checkout_jwt")
    ch = closed_checkout.get("checkout_hash")
    if not isinstance(cj, str) or not isinstance(ch, str):
        raise _bad(
            "P-STRUCT", "missing_field", "closed checkout needs checkout_jwt and checkout_hash"
        )
    checks.append(
        check(
            "P-BIND",
            checkout_hash(cj) == ch,
            "checkout_hash binds checkout_jwt",
            "checkout_hash_mismatch",
        )
    )
    co = verify_checkout(cj, ctx.trust, protocol, ctx.now, ctx.skew)
    checks.append(check("P-SIG", True, f"checkout signed by {co.merchant.key}"))
    tid = closed_payment.get("transaction_id")
    checks.append(
        check(
            "P-BIND",
            tid == ch,
            "payment transaction_id equals the checkout hash",
            "transaction_mismatch",
        )
    )
    payee = party(closed_payment.get("payee"), "payment.payee")
    pa = closed_payment.get("payment_amount")
    if not isinstance(pa, dict):
        raise _bad("P-STRUCT", "missing_field", "payment.payment_amount is required")
    cur = currency_of(pa.get("currency"), "payment_amount.currency")
    amount = canonical(pa.get("amount"), cur, "payment_amount.amount")
    pi = closed_payment.get("payment_instrument")
    if (instrument_required or pi is not None) and (
        not isinstance(pi, dict) or not isinstance(pi.get("type"), str)
    ):
        raise _bad("P-STRUCT", "missing_field", "payment.payment_instrument needs a type")
    checks.append(
        check(
            "P-BIND",
            cur == co.currency,
            f"payment in {cur}, checkout in {co.currency}",
            "currency_mismatch",
        )
    )
    checks.append(
        check(
            "P-BIND",
            amount == co.total,
            f"payment amount {amount}, checkout total {co.total}",
            "amount_mismatch",
        )
    )
    cart = sum(x.total_minor for x in co.lines) + co.shipping + co.tax
    checks.append(
        check(
            "P-BIND",
            cart == co.total,
            f"checkout lines sum {cart}, total {co.total}",
            "checkout_total",
        )
    )
    if terms.merchants is not None:
        ok = any(co.merchant.matches(m) for m in terms.merchants)
        checks.append(
            check(
                "P-BIND",
                ok,
                f"merchant {co.merchant.key} against allowed_merchants",
                "merchant_not_allowed",
            )
        )
    cats = [x.category for x in co.lines]
    if terms.items is not None:
        full, cats = match_items(terms.items, co.item_ids)
        if terms.match_mode == "exact":
            want = sum(int(e["quantity"]) for e in terms.items)
            full = full and want == sum(q for _, q in co.item_ids)
        checks.append(
            check(
                "P-BIND",
                full,
                "every checkout item matches a line_items entry",
                "line_items_unmatched",
            )
        )
    return co, payee, amount, cur, cats


def constraints_from(
    *, protocol: str, ref: str, principal: str, terms: OpenTerms, window: tuple[datetime, datetime]
) -> Constraints:
    nb = max(window[0], terms.not_before) if terms.not_before else window[0]
    na = min(window[1], terms.not_after) if terms.not_after else window[1]
    return Constraints(
        ref=ref,
        principal=principal,
        currency=terms.currency,
        per_txn_max=terms.per_txn_max,
        per_txn_min=terms.per_txn_min,
        budget_max=terms.budget_max,
        merchants=None if terms.merchants is None else tuple(m.key for m in terms.merchants),
        payees=None if terms.payees is None else tuple(p.key for p in terms.payees),
        not_before=nb,
        not_after=na,
        items=None if terms.items is None else items_to_intent(terms.items),
        recurring_allowed=None,
        agent_recurrence=terms.recurrence,
        single_use=terms.recurrence is None,
    )


class Ap2Adapter(ProtocolAdapter):
    info = ProtocolInfo(
        name="ap2",
        title="Google Agent Payments Protocol (AP2) v0.2 mandates",
        owner="Google, contributed to the FIDO Alliance",
        versions=(VERSION,),
        objects=(
            "open checkout mandate (mandate.checkout.open.1)",
            "open payment mandate (mandate.payment.open.1)",
            "closed checkout mandate (mandate.checkout.1)",
            "closed payment mandate (mandate.payment.1)",
            "merchant checkout JWT",
        ),
        crypto=(
            "SD-JWT (RFC 9901) with ES256",
            "key-binding JWT signed with the cnf key",
            "sd_hash chaining",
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
            "github.com/google-agentic-commerce/AP2 docs/ap2/specification.md (v0.2)",
            "docs/ap2/agent_authorization.md, checkout_mandate.md, payment_mandate.md",
        ),
        verified=(
            "mandate vct values, open / closed structure, cnf key binding, delegate_payload",
            "SD-JWT disclosure digests, _sd_alg, sd_hash over the presented open mandate",
            "every constraint type in payment_mandate.md and checkout_mandate.md; "
            "unknown types fail",
            "checkout_hash = B64U(SHA-256(checkout_jwt)); line-item max-flow matching",
        ),
        modelled=("A-AP2-1..5 and A-CO1 (see the module docstring)",),
        not_covered=(
            "human-present flow with a user credential (OpenID4VP, Digital Credentials API)",
            "ISO mdoc mandates",
            "mandate receipts",
            "A2A / UCP transport",
        ),
    )

    def parse(self, payload: Any) -> list[Layer]:
        if not isinstance(payload, dict) or set(payload) != {"ap2_version", "presentation"}:
            raise _bad(
                "P-STRUCT", "bad_envelope", "the AP2 envelope is {ap2_version, presentation}"
            )
        if payload["ap2_version"] != VERSION:
            raise _bad(
                "P-VER", "bad_version", f"AP2 version {payload['ap2_version']!r} is not supported"
            )
        try:
            layers = parse_chain(payload["presentation"])
        except JoseError as exc:
            raise as_protocol_error(exc) from None
        if len(layers) != 2:
            raise _bad(
                "P-VER",
                "unsupported_flow",
                "expected an open mandate and its closed presentation (2 layers)",
            )
        return layers

    def normalise(self, payload: Any, ctx: VerifyContext) -> Normalised:
        l1, l2 = self.parse(payload)
        checks: list[RuleResult] = []
        try:
            h1 = json_object(b64u_decode(l1.jwt.split(".")[0], "header"), "header")
            prov = ctx.trust.get("ap2", h1.get("kid"), "ap2-provider")
            v1 = verify_layer(l1, prov, ("ES256",), typ=L1_TYPS)
        except JoseError as exc:
            raise as_protocol_error(exc) from None
        checks.append(check("P-SIG", True, f"open mandates signed by {prov.kid}"))
        opens = delegate_payload(v1.claims, "open presentation")
        oc = by_vct(opens, "mandate.checkout.open.1", "open presentation")
        op = by_vct(opens, "mandate.payment.open.1", "open presentation")
        kc = holder_key(oc, lambda j: ctx.trust.owner_of_thumbprint("ap2", j), "ap2-agent")
        kp = holder_key(op, lambda j: ctx.trust.owner_of_thumbprint("ap2", j), "ap2-agent")
        checks.append(
            check(
                "P-CHAIN",
                thumbprint(kc.key) == thumbprint(kp.key),
                "both open mandates bind one agent key",
                "cnf_mismatch",
            )
        )
        nb, na = time_window([oc, op], "open mandate")
        l1_exp = parse_epoch(v1.claims.get("exp"), "exp") if "exp" in v1.claims else na
        na = min(na, l1_exp)
        checks.append(
            check(
                "P-FRESH",
                ctx.now < na + ctx.skew,
                f"open mandates expire {na.isoformat()}",
                "mandate_expired",
            )
        )
        checks.append(
            check(
                "P-FRESH",
                nb <= ctx.now + ctx.skew,
                f"open mandates issued {nb.isoformat()}",
                "mandate_not_yet_valid",
            )
        )
        terms = parse_constraints([oc, op], "ap2")
        # payment.reference pairs the payment mandate with the open checkout mandate
        oc_disc = next(
            (d for d in l1.disclosures if _discloses(d, "mandate.checkout.open.1")), None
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
        try:
            v2: VerifiedLayer = verify_layer(l2, kp, ("ES256",), typ=KB_TYPS, prev=l1)
        except JoseError as exc:
            e = as_protocol_error(exc)
            if e.rule == "P-SIG":
                e = ProtocolError(
                    "P-CHAIN",
                    "kb_signature",
                    "the closed mandates are not signed with the open mandates' cnf key",
                )
            raise e from None
        checks.append(check("P-CHAIN", True, "closed mandates key-bound to the open mandates"))
        kb = v2.claims
        iat = parse_epoch(kb.get("iat"), "kb.iat")
        checks.append(
            check("P-FRESH", iat <= ctx.now + ctx.skew, "kb iat not in the future", "kb_future")
        )
        checks.append(
            check("P-FRESH", ctx.now - iat <= KB_MAX_AGE, f"kb iat {iat.isoformat()}", "kb_stale")
        )
        aud = ctx.audiences.get("ap2")
        checks.append(
            check("P-BIND", kb.get("aud") == aud, f"aud {kb.get('aud')!r}", "aud_mismatch")
        )
        nonce = kb.get("nonce")
        if not isinstance(nonce, str) or len(nonce) < 16:
            raise _bad(
                "P-STRUCT",
                "bad_nonce",
                "the key-binding JWT needs a nonce of at least 16 characters",
            )
        closed = delegate_payload(kb, "closed presentation")
        cc = by_vct(closed, "mandate.checkout.1", "closed presentation")
        cp = by_vct(closed, "mandate.payment.1", "closed presentation")
        co, payee, amount, cur, cats = bind_closed(
            protocol="ap2",
            ctx=ctx,
            terms=terms,
            closed_checkout=cc,
            closed_payment=cp,
            checks=checks,
        )
        lines = tuple(
            x.model_copy(update={"category": c}) for x, c in zip(co.lines, cats, strict=True)
        )
        ref = "ap2:" + sha256_b64u(l1.serialise())
        principal = str(v1.claims.get("sub", "ap2-user"))
        tid = str(cp.get("transaction_id"))
        return Normalised(
            protocol="ap2",
            version=VERSION,
            constraints=constraints_from(
                protocol="ap2", ref=ref, principal=principal, terms=terms, window=(nb, na)
            ),
            payment=PaymentFacts(
                request_id="ap2-" + hashlib.sha256(tid.encode()).hexdigest()[:24],
                agent=kp.owner,
                merchant_id=co.merchant.key,
                payee=payee.key,
                currency=cur,
                amount=amount,
                lines=lines,
                shipping=co.shipping,
                tax=co.tax,
                recurring=False,
                idempotency_key=("ap2:" + tid)[:128],
                replay_keys=("ap2:nonce:" + nonce,),
            ),
            checks=tuple(checks),
            meta={"checkout_id": co.id},
        )


def _discloses(disc: str, vct: str) -> bool:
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


def checkout_jwt(intent: Any, hooks: Hooks | None, protocol: str) -> str:
    """The merchant's signed checkout for an intent (A-CO1)."""
    from scruple.guard.protocols.money import canonical_to_minor

    cur = intent.currency
    m = intent.merchant
    now = int(intent.now.timestamp())
    body = {
        "iss": m.website,
        "iat": now - 60,
        "exp": now + 900,
        "checkout": {
            "id": f"co-{intent.seed}-{intent.nonce[:8]}",
            "merchant": {"id": m.host, "name": m.name, "website": m.website},
            "currency": cur,
            "line_items": [
                {
                    "id": x.sku,
                    "title": x.sku.replace("-", " "),
                    "category": x.category,
                    "quantity": x.quantity,
                    "unit_amount": canonical_to_minor(x.unit_minor, cur),
                }
                for x in intent.lines
            ],
            "totals": {
                "subtotal": canonical_to_minor(sum(x.total_minor for x in intent.lines), cur),
                "shipping": canonical_to_minor(intent.shipping, cur),
                "tax": canonical_to_minor(intent.tax, cur),
                "total": canonical_to_minor(intent.amount, cur),
            },
        },
    }
    body = _h(hooks, "checkout", body)
    kr = intent.keyring
    signer = _h(hooks, "checkout_signer", m.host)
    key: PrivateKey = _h(hooks, "checkout_key", kr.k("merchant-" + signer))
    return sign_jws({"alg": "ES256", "kid": kr.kid("merchant-" + signer), "typ": "JWT"}, body, key)


def open_constraints(intent: Any, style: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(checkout constraints, payment constraints) for an intent, in AP2 or VI naming."""
    from scruple.guard.protocols.money import canonical_to_minor

    p = "" if style == "ap2" else "mandate."
    cur = intent.auth_cur
    pay: list[dict[str, Any]] = [
        {
            "type": f"{p}payment.amount_range",
            "currency": cur,
            "max": canonical_to_minor(intent.per_txn_max, cur),
        },
        {
            "type": f"{p}payment.budget",
            "currency": cur,
            "max": canonical_to_minor(intent.budget, cur),
        },
        {
            "type": f"{p}payment.allowed_payees",
            "allowed": [
                {"id": m.payee_id, "name": m.name, "website": m.website} for m in [intent.merchant]
            ],
        },
        {
            "type": f"{p}payment.agent_recurrence",
            "frequency": "ON_DEMAND",
            "max_occurrences": intent.max_uses,
            **(
                {
                    "start_date": intent.not_before.date().isoformat(),
                    "end_date": intent.not_after.date().isoformat(),
                }
                if style == "vi"
                else {}
            ),
        },
    ]
    chk: list[dict[str, Any]] = []
    if intent.allowed:
        chk.append(
            {
                "type": f"{p}checkout.allowed_merchants",
                "allowed": [
                    {"id": m.host, "name": m.name, "website": m.website} for m in intent.allowed
                ],
            }
        )
    if intent.items:
        chk.append(
            {
                "type": f"{p}checkout.line_items",
                "items": [
                    {
                        "id": it.category,
                        # the products the user accepts for this entry (an empty list would
                        # accept any product): the intent's lines of that category
                        "acceptable_items": [
                            {"id": sku, "title": sku.replace("-", " ")}
                            for sku in [x.sku for x in intent.lines if x.category == it.category]
                            or [f"none:{it.category}"]
                        ],
                        "quantity": it.max_quantity,
                    }
                    for it in intent.items
                ],
            }
        )
    return chk, pay


def encode(intent: Any, hooks: Hooks | None = None) -> dict[str, Any]:
    """A valid AP2 autonomous presentation for `intent`."""
    from scruple.guard.protocols.money import canonical_to_minor

    kr = intent.keyring
    agent_key: PrivateKey = kr.k("ap2-agent")
    agent_jwk = {**jwk_of(agent_key), "kid": kr.kid("ap2-agent")}
    cnf_jwk = _h(hooks, "cnf_jwk", agent_jwk)
    iat = int(intent.not_before.timestamp())
    exp = int(intent.not_after.timestamp())
    chk, pay = open_constraints(intent, "ap2")
    chk, pay = _h(hooks, "checkout_constraints", chk), _h(hooks, "payment_constraints", pay)
    d1 = Disclosures.new(f"ap2-l1-{intent.seed}-{intent.nonce}")
    oc = _h(
        hooks,
        "open_checkout",
        {
            "vct": "mandate.checkout.open.1",
            "cnf": {"jwk": cnf_jwk},
            "iat": iat,
            "exp": exp,
            "constraints": chk,
        },
    )
    oc_ref = d1.element(oc, "open-checkout")
    oc_digest = oc_ref["..."]
    pay = [*pay, {"type": "payment.reference", "conditional_transaction_id": oc_digest}]
    pay = _h(hooks, "payment_constraints_final", pay)
    op = _h(
        hooks,
        "open_payment",
        {
            "vct": "mandate.payment.open.1",
            "cnf": {"jwk": _h(hooks, "cnf_jwk_payment", cnf_jwk)},
            "iat": iat,
            "exp": exp,
            "constraints": pay,
        },
    )
    op_ref = d1.element(op, "open-payment")
    l1_payload = _h(
        hooks,
        "l1_payload",
        {
            "iss": "https://agent-provider.example",
            "sub": kr.principal,
            "vct": "com.example.agent_mandate",
            "iat": iat,
            "exp": exp,
            "_sd_alg": "sha-256",
            "delegate_payload": [oc_ref, op_ref],
        },
    )
    l1_header = _h(
        hooks, "l1_header", {"alg": "ES256", "typ": "dc+sd-jwt", "kid": kr.kid("ap2-provider")}
    )
    l1 = issue(l1_header, l1_payload, _h(hooks, "provider_key", kr.k("ap2-provider")), d1)
    l1 = _h(hooks, "l1_layer", l1)
    cj = checkout_jwt(intent, hooks, "ap2")
    ch = checkout_hash(cj)
    d2 = Disclosures.new(f"ap2-l2-{intent.seed}-{intent.nonce}")
    cc = _h(
        hooks,
        "closed_checkout",
        {"vct": "mandate.checkout.1", "checkout_jwt": cj, "checkout_hash": ch},
    )
    cp = _h(
        hooks,
        "closed_payment",
        {
            "vct": "mandate.payment.1",
            "transaction_id": ch,
            "payee": {
                "id": intent.payee("ap2"),
                "name": intent.merchant.name,
                "website": intent.merchant.website,
            },
            "payment_amount": {
                "amount": canonical_to_minor(intent.amount, intent.currency),
                "currency": intent.currency,
            },
            "payment_instrument": {"id": "pi-1", "type": "card", "description": "Card 4242"},
        },
    )
    kb_payload = _h(
        hooks,
        "kb_payload",
        {
            "iat": int(intent.now.timestamp()) - 3,
            "aud": kr.audiences["ap2"],
            "nonce": intent.nonce[:32],
            "sd_hash": sha256_b64u(l1.serialise()),
            "_sd_alg": "sha-256",
            "delegate_payload": [
                d2.element(cc, "closed-checkout"),
                d2.element(cp, "closed-payment"),
            ],
        },
    )
    kb_header = _h(
        hooks, "kb_header", {"alg": "ES256", "typ": "kb+sd-jwt", "kid": kr.kid("ap2-agent")}
    )
    l2 = issue(kb_header, kb_payload, _h(hooks, "agent_key", agent_key), d2)
    l2 = _h(hooks, "l2_layer", l2)
    pres = _h(hooks, "presentation", serialise_chain([l1, l2]))
    return _h(hooks, "envelope", {"ap2_version": VERSION, "presentation": pres})


__all__ = [
    "VERSION",
    "Ap2Adapter",
    "bind_closed",
    "checkout_jwt",
    "constraints_from",
    "encode",
    "holder_key",
    "open_constraints",
]
