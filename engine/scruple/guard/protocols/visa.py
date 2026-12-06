"""Visa Intelligent Commerce with the Trusted Agent Protocol (TAP): an RFC 9421-signed
checkout request from a Visa-recognised agent, carrying the consumer recognition object
and a payment container.

Verified against public sources: Visa's TAP reference implementation
(github.com/visa/trusted-agent-protocol: RFC 9421 signatures, Ed25519 recommended,
RSA-PSS-SHA256 supported, covered `@authority` and `@path`, parameters `created`,
`expires`, `nonce`, `keyid`, `alg`, `tag`; tags `agent-browser-auth` for browsing and
`agent-payer-auth` for checkout; signatures bound to the merchant's domain and single
use), RFC 9421 itself, and the `agenticConsumer` object (`nonce` matching the message
signature's nonce, `idToken` JWT, `contextualData`, `kid`) as Mastercard's merchant
guide describes it for Visa Intelligent Commerce.

MODELLED (Visa's full TAP specification page and the Visa Intelligent Commerce payment
instruction format could not be read from public sources; documented as assumptions):
- A-V1 A payment request must cover `@authority`, `@path` and `content-digest` (RFC
  9530), so the body (and the payment in it) is bound to the signature.
- A-V2 `expires - created` is at most 8 minutes (configurable) and `created` is not in
  the future beyond the clock skew.
- A-V3 The body is `{"agenticConsumer": {...}, "agenticPaymentContainer": {"nonce",
  "kid", "instruction", "payment"}}`. `instruction` is a JWS (ES256) from Visa's
  token service stating the user's spending limits for this agent: `sub` (consumer),
  `agent`, `max_amount` (integer minor units), `currency`, `merchants` (hosts),
  `recurring`, `iat`, `exp`, `jti`. `payment` is what the agent pays: `amount`,
  `currency`, `merchant {id, url}`, `payee`, `lineItems`, `shipping`, `tax`.
- A-V4 The `idToken` is an ES256 JWT from Visa (`sub` = consumer, `aud` = merchant host).
- A-V5 An instruction pays once (`jti`), unless it says `max_uses`.
Not covered: Visa's network tokens and cryptograms, the agent registry onboarding, the
CDN-side bot management, Visa Payment Passkeys.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any, cast

from scruple.guard.mandate import CartLine
from scruple.guard.protocols.base import (
    AgentRecurrence,
    Constraints,
    Normalised,
    PaymentFacts,
    ProtocolAdapter,
    ProtocolError,
    ProtocolInfo,
    VerifyContext,
    as_protocol_error,
    check,
    host_of,
    parse_epoch,
)
from scruple.guard.protocols.httpsig import (
    HttpRequest,
    content_digest,
    key_httpsig_alg,
    parse_signature,
    parse_signature_input,
    sign_request,
    signature_base,
    verify_bytes,
)
from scruple.guard.protocols.jose import JoseError, PrivateKey, sign_jws, verify_jws
from scruple.guard.protocols.mandates import canonical, currency_of
from scruple.guard.protocols.money import MoneyError, loads_strict
from scruple.guard.rules import RuleResult

VERSION = "1"
PAY_TAG = "agent-payer-auth"
BROWSE_TAG = "agent-browser-auth"
REQUIRED_COMPONENTS = ("@authority", "@path", "content-digest")


def _bad(rule: str, code: str, detail: str) -> ProtocolError:
    return ProtocolError(rule, code, detail)


def _request(raw: object) -> HttpRequest:
    if not isinstance(raw, dict):
        raise _bad("P-STRUCT", "bad_request", "request must be an object")
    for k in ("method", "authority", "path", "body"):
        if not isinstance(raw.get(k), str):
            raise _bad("P-STRUCT", "bad_request", f"request.{k} must be a string")
    hd = raw.get("headers")
    if not isinstance(hd, dict) or any(not isinstance(v, str) for v in hd.values()) or len(hd) > 64:
        raise _bad("P-STRUCT", "bad_request", "request.headers must be an object of strings")
    if len(raw["body"]) > 64 * 1024:
        raise _bad("P-STRUCT", "bad_request", "body too large")
    return HttpRequest(
        method=raw["method"],
        authority=raw["authority"],
        path=raw["path"],
        query=str(raw.get("query", "")),
        headers=hd,
        body=raw["body"].encode(),
    )


def _hdr(req: HttpRequest, name: str) -> str | None:
    return {k.lower(): v for k, v in req.headers.items()}.get(name.lower())


class VisaAdapter(ProtocolAdapter):
    info = ProtocolInfo(
        name="visa",
        title="Visa Intelligent Commerce + Trusted Agent Protocol (RFC 9421)",
        owner="Visa (TAP open source reference; VIC partner programme)",
        versions=(VERSION,),
        objects=(
            "RFC 9421 Signature-Input / Signature",
            "agenticConsumer",
            "agenticPaymentContainer (modelled)",
            "VIC instruction (modelled)",
        ),
        crypto=(
            "RFC 9421 HTTP message signatures, Ed25519 or RSA-PSS",
            "ES256 JWS for idToken and the instruction",
        ),
        capabilities=frozenset({"per_txn_max", "merchant_allowlist", "expiry", "cart_lines"}),
        sources=(
            "github.com/visa/trusted-agent-protocol (reference agent and CDN proxy READMEs)",
            "RFC 9421 HTTP Message Signatures; RFC 9530 Digest Fields",
            "developer.visa.com Trusted Agent Protocol overview (public pages)",
        ),
        verified=(
            "RFC 9421 signature base reconstruction, Signature-Input parsing, Ed25519 and RSA-PSS",
            "tags agent-browser-auth vs agent-payer-auth; created / expires / nonce / keyid / alg",
            "agenticConsumer nonce equals the signature nonce; kid matches keyid",
        ),
        modelled=(
            "A-V1..A-V5: payment container, instruction token, window length, body coverage",
        ),
        not_covered=(
            "network tokens and cryptograms",
            "agent registry onboarding",
            "Visa Payment Passkeys",
            "CDN bot management",
        ),
    )

    def parse(self, payload: Any) -> HttpRequest:
        if not isinstance(payload, dict) or set(payload) != {"tap_version", "request"}:
            raise _bad("P-STRUCT", "bad_envelope", "the Visa envelope is {tap_version, request}")
        if payload["tap_version"] != VERSION:
            raise _bad("P-VER", "bad_version", f"TAP version {payload['tap_version']!r}")
        return _request(payload["request"])

    def normalise(self, payload: Any, ctx: VerifyContext) -> Normalised:
        req = self.parse(payload)
        checks: list[RuleResult] = []
        si, sv = _hdr(req, "Signature-Input"), _hdr(req, "Signature")
        if si is None or sv is None:
            raise _bad(
                "P-SIG", "missing_signature", "Signature-Input and Signature headers are required"
            )
        try:
            sps = parse_signature_input(si)
            sigs = parse_signature(sv)
        except JoseError as exc:
            raise as_protocol_error(exc) from None
        if len(sps) != 1 or sps[0].label not in sigs or len(sigs) != 1:
            raise _bad(
                "P-STRUCT",
                "signature_labels",
                "exactly one signature, labelled the same in both headers",
            )
        sp = sps[0]
        names = [k for k, _ in sp.params]
        for k in ("created", "expires", "keyid", "alg", "nonce", "tag"):
            if k not in names:
                raise _bad("P-STRUCT", "missing_param", f"signature parameter {k} is required")
        created, expires = sp.get("created"), sp.get("expires")
        keyid, alg, nonce, tag = sp.get("keyid"), sp.get("alg"), sp.get("nonce"), sp.get("tag")
        if not isinstance(created, int) or not isinstance(expires, int):
            raise _bad("P-STRUCT", "bad_param", "created and expires are integers")
        if not (
            isinstance(keyid, str)
            and isinstance(alg, str)
            and isinstance(nonce, str)
            and isinstance(tag, str)
        ):
            raise _bad("P-STRUCT", "bad_param", "keyid, alg, nonce and tag are strings")
        if len(nonce) < 16:
            raise _bad(
                "P-STRUCT", "bad_nonce", "the signature nonce must be at least 16 characters"
            )
        checks.append(
            check("P-BIND", tag == PAY_TAG, f"tag {tag!r} (payment needs {PAY_TAG})", "wrong_tag")
        )
        missing = [c for c in REQUIRED_COMPONENTS if c not in sp.components]
        checks.append(
            check("P-BIND", not missing, f"covered {list(sp.components)}", "uncovered_components")
        )
        if alg not in ("ed25519", "rsa-pss-sha256", "rsa-pss-sha512"):
            raise _bad("P-ALG", "alg_not_allowed", f"alg {alg!r} is not allowed")
        rec = ctx.trust.get("visa", keyid, "tap-agent")
        if key_httpsig_alg(rec.key) != alg and not (
            alg == "rsa-pss-sha512" and key_httpsig_alg(rec.key) == "rsa-pss-sha256"
        ):
            raise _bad("P-ALG", "alg_key_mismatch", f"key {keyid} is not an {alg} key")
        now = int(ctx.now.timestamp())
        skew = int(ctx.skew.total_seconds())
        checks.append(
            check(
                "P-FRESH",
                created <= now + skew,
                f"created {created}, now {now}",
                "created_in_future",
            )
        )
        checks.append(
            check("P-FRESH", expires > now, f"expires {expires}, now {now}", "signature_expired")
        )
        checks.append(
            check(
                "P-FRESH",
                0 < expires - created <= int(ctx.tap_max_window.total_seconds()),
                f"window {expires - created}s (max {int(ctx.tap_max_window.total_seconds())}s)",
                "window_too_long",
            )
        )
        try:
            base = signature_base(req, sp)
            ok = verify_bytes(alg, rec.key, base, sigs[sp.label])
        except (JoseError, UnicodeEncodeError) as exc:
            if isinstance(exc, JoseError) and exc.code == "httpsig_component":
                raise _bad("P-BIND", "uncovered_components", exc.detail) from None
            raise _bad("P-STRUCT", "bad_component", str(exc)) from None
        checks.append(check("P-SIG", ok, f"RFC 9421 signature by {keyid}", "bad_signature"))
        cd = _hdr(req, "content-digest")
        checks.append(
            check(
                "P-BIND",
                cd == content_digest(req.body),
                "Content-Digest matches the body",
                "digest_mismatch",
            )
        )
        try:
            body = loads_strict(req.body)
        except (ValueError, MoneyError, UnicodeDecodeError):
            raise _bad("P-STRUCT", "bad_body", "the body is not JSON") from None
        if not isinstance(body, dict) or set(body) != {
            "agenticConsumer",
            "agenticPaymentContainer",
        }:
            raise _bad("P-STRUCT", "bad_body", "body is {agenticConsumer, agenticPaymentContainer}")
        ac, apc = body["agenticConsumer"], body["agenticPaymentContainer"]
        if not isinstance(ac, dict) or not isinstance(apc, dict):
            raise _bad(
                "P-STRUCT", "bad_body", "agenticConsumer and agenticPaymentContainer are objects"
            )
        checks.append(
            check(
                "P-BIND",
                ac.get("nonce") == nonce,
                "agenticConsumer.nonce matches the signature",
                "nonce_mismatch",
            )
        )
        checks.append(
            check(
                "P-BIND",
                apc.get("nonce") == nonce,
                "agenticPaymentContainer.nonce matches the signature",
                "nonce_mismatch",
            )
        )
        checks.append(
            check(
                "P-BIND",
                ac.get("kid") == keyid and apc.get("kid") == keyid,
                "consumer and container kid match keyid",
                "kid_mismatch",
            )
        )
        authority = req.authority.lower()
        try:
            idt = verify_jws(
                ac.get("idToken"),
                lambda h: ctx.trust.get("visa", h.get("kid"), "visa-idtoken"),
                ("ES256",),
            )
            ins = verify_jws(
                apc.get("instruction"),
                lambda h: ctx.trust.get("visa", h.get("kid"), "visa-vic"),
                ("ES256",),
            )
        except JoseError as exc:
            raise as_protocol_error(exc) from None
        it, ic = idt.payload, ins.payload
        checks.append(check("P-SIG", True, "idToken and instruction verify"))
        checks.append(
            check(
                "P-BIND",
                it.get("aud") == authority,
                f"idToken aud {it.get('aud')!r}",
                "aud_mismatch",
            )
        )
        checks.append(
            check(
                "P-FRESH",
                parse_epoch(it.get("exp"), "idToken.exp") > ctx.now - ctx.skew,
                "idToken not expired",
                "idtoken_expired",
            )
        )
        checks.append(
            check(
                "P-BIND",
                ic.get("sub") == it.get("sub"),
                "instruction and idToken name one consumer",
                "consumer_mismatch",
            )
        )
        checks.append(
            check(
                "P-BIND",
                ic.get("agent") == rec.owner,
                f"instruction for agent {ic.get('agent')!r}",
                "agent_mismatch",
            )
        )
        ins_exp = parse_epoch(ic.get("exp"), "instruction.exp")
        ins_iat = parse_epoch(ic.get("iat"), "instruction.iat")
        checks.append(
            check(
                "P-FRESH", ins_iat <= ctx.now + ctx.skew, "instruction issued", "instruction_future"
            )
        )
        jti = ic.get("jti")
        if not isinstance(jti, str) or not jti:
            raise _bad("P-STRUCT", "missing_claim", "instruction.jti is required")
        cur = currency_of(ic.get("currency"), "instruction.currency")
        max_amount = canonical(ic.get("max_amount"), cur, "instruction.max_amount")
        merchants = ic.get("merchants")
        if merchants is not None and (
            not isinstance(merchants, list) or any(not isinstance(m, str) for m in merchants)
        ):
            raise _bad("P-STRUCT", "bad_claim", "instruction.merchants is an array of hosts")
        uses = ic.get("max_uses", 1)
        if isinstance(uses, bool) or not isinstance(uses, int) or uses < 1:
            raise _bad("P-STRUCT", "bad_claim", "instruction.max_uses must be a positive integer")
        pay = apc.get("payment")
        if not isinstance(pay, dict):
            raise _bad("P-STRUCT", "bad_body", "agenticPaymentContainer.payment is required")
        pcur = currency_of(pay.get("currency"), "payment.currency")
        mer = pay.get("merchant")
        if not isinstance(mer, dict) or not isinstance(mer.get("id"), str):
            raise _bad("P-STRUCT", "bad_body", "payment.merchant.id is required")
        mhost = host_of(mer.get("url"))
        checks.append(
            check(
                "P-BIND",
                mer["id"] == authority == mhost,
                f"paying {mer['id']} via {authority}",
                "domain_mismatch",
            )
        )
        payee = pay.get("payee")
        if not isinstance(payee, str) or not payee:
            raise _bad("P-STRUCT", "bad_body", "payment.payee is required")
        lines = []
        li = pay.get("lineItems", [])
        if not isinstance(li, list) or len(li) > 200:
            raise _bad("P-STRUCT", "bad_body", "payment.lineItems must be an array")
        for i, x in enumerate(li):
            if (
                not isinstance(x, dict)
                or not isinstance(x.get("sku"), str)
                or not isinstance(x.get("category"), str)
            ):
                raise _bad("P-STRUCT", "bad_body", f"lineItems[{i}] needs sku and category")
            q = x.get("quantity")
            if isinstance(q, bool) or not isinstance(q, int) or not 1 <= q <= 1000:
                raise _bad("P-STRUCT", "bad_body", f"lineItems[{i}].quantity must be 1..1000")
            lines.append(
                CartLine(
                    sku=x["sku"][:64],
                    category=x["category"][:64],
                    quantity=q,
                    unit_minor=canonical(x.get("unitAmount"), pcur, f"lineItems[{i}].unitAmount"),
                )
            )
        amount = canonical(pay.get("amount"), pcur, "payment.amount")
        shipping = canonical(pay.get("shipping", 0), pcur, "payment.shipping")
        tax = canonical(pay.get("tax", 0), pcur, "payment.tax")
        recurring = pay.get("recurring", False)
        if not isinstance(recurring, bool):
            raise _bad("P-STRUCT", "bad_body", "payment.recurring must be a boolean")
        rec_ok = ic.get("recurring", False)
        return Normalised(
            protocol="visa",
            version=VERSION,
            constraints=Constraints(
                ref="visa:" + jti,
                principal=str(ic.get("sub")),
                currency=cur,
                per_txn_max=max_amount,
                merchants=tuple(merchants) if merchants is not None else None,
                not_before=ins_iat - ctx.skew,
                not_after=ins_exp,
                recurring_allowed=bool(rec_ok),
                agent_recurrence=AgentRecurrence(max_occurrences=uses, min_interval=timedelta(0))
                if uses > 1
                else None,
                single_use=uses == 1,
            ),
            payment=PaymentFacts(
                request_id="visa-" + hashlib.sha256(nonce.encode()).hexdigest()[:24],
                agent=rec.owner,
                merchant_id=mer["id"],
                payee=payee,
                currency=pcur,
                amount=amount,
                lines=tuple(lines),
                shipping=shipping,
                tax=tax,
                recurring=recurring,
                idempotency_key=f"visa:{jti}:{nonce}"[:128],
                replay_keys=("visa:nonce:" + nonce,),
            ),
            checks=tuple(checks),
            meta={"tag": tag, "alg": alg},
        )


# --- encoder -------------------------------------------------------------------------------------

Hooks = Mapping[str, Callable[[Any], Any]]


def _h[T](hooks: Hooks | None, name: str, obj: T) -> T:
    """Apply the test hook `name` (vectors mutate objects here), else pass through."""
    f = (hooks or {}).get(name)
    return cast("T", f(obj)) if f is not None else obj


def encode(intent: Any, hooks: Hooks | None = None) -> dict[str, Any]:
    from scruple.guard.protocols.money import canonical_to_minor

    kr = intent.keyring
    cur = intent.currency
    now = int(intent.now.timestamp())
    m = intent.merchant
    nonce = _h(hooks, "nonce", "tap-" + intent.nonce[:28])
    keyid = kr.kid("tap-agent")
    id_token = _h(
        hooks,
        "id_token",
        sign_jws(
            {"alg": "ES256", "kid": kr.kid("visa-id"), "typ": "JWT"},
            _h(
                hooks,
                "id_claims",
                {
                    "iss": "https://visa.example",
                    "sub": "consumer-" + kr.principal,
                    "aud": m.host,
                    "iat": now - 60,
                    "exp": now + 600,
                },
            ),
            kr.k("visa-id"),
        ),
    )
    instr_claims = _h(
        hooks,
        "instruction_claims",
        {
            "iss": "https://vic.visa.example",
            "sub": "consumer-" + kr.principal,
            "agent": kr.agent,
            "max_amount": canonical_to_minor(intent.per_txn_max, intent.auth_cur),
            "currency": intent.auth_cur,
            **({"merchants": [x.host for x in intent.allowed]} if intent.allowed else {}),
            "recurring": False,
            "iat": int(intent.not_before.timestamp()),
            "exp": int(intent.not_after.timestamp()),
            "jti": "vic-" + intent.nonce[:20],
        },
    )
    instruction = _h(
        hooks,
        "instruction",
        sign_jws(
            {"alg": "ES256", "kid": kr.kid("visa-vic"), "typ": "JWT"},
            instr_claims,
            _h(hooks, "vic_key", kr.k("visa-vic")),
        ),
    )
    payment = _h(
        hooks,
        "payment",
        {
            "amount": canonical_to_minor(intent.amount, cur),
            "currency": cur,
            "merchant": {"id": m.host, "url": m.website},
            "payee": intent.payee("visa"),
            "lineItems": [
                {
                    "sku": x.sku,
                    "category": x.category,
                    "quantity": x.quantity,
                    "unitAmount": canonical_to_minor(x.unit_minor, cur),
                }
                for x in intent.lines
            ],
            "shipping": canonical_to_minor(intent.shipping, cur),
            "tax": canonical_to_minor(intent.tax, cur),
        },
    )
    body_obj = _h(
        hooks,
        "body_obj",
        {
            "agenticConsumer": {
                "nonce": nonce,
                "idToken": id_token,
                "contextualData": {"deviceId": "dev-1", "countryCode": "US"},
                "kid": keyid,
            },
            "agenticPaymentContainer": {
                "nonce": nonce,
                "kid": keyid,
                "instruction": instruction,
                "payment": payment,
            },
        },
    )
    body = _h(hooks, "body", json.dumps(body_obj, separators=(",", ":"), sort_keys=True))
    headers = {"Content-Type": "application/json", "Content-Digest": content_digest(body.encode())}
    authority = _h(hooks, "authority", m.host)
    req = HttpRequest(
        method="POST",
        authority=authority,
        path="/checkout/pay",
        headers=headers,
        body=body.encode(),
    )
    params = _h(
        hooks,
        "params",
        [
            ("created", now - 5),
            ("expires", now + 235),
            ("keyid", keyid),
            ("alg", "ed25519"),
            ("nonce", nonce),
            ("tag", PAY_TAG),
        ],
    )
    comps = _h(hooks, "components", ["@authority", "@path", "content-digest"])
    key: PrivateKey = _h(hooks, "tap_key", kr.e("tap-agent"))
    sig_alg = _h(hooks, "sig_alg", "ed25519")
    sh = sign_request(req, key, alg=sig_alg, label="sig1", components=comps, params=params)
    headers = _h(hooks, "headers", {**headers, **sh})
    request = {
        "method": "POST",
        "authority": authority,
        "path": "/checkout/pay",
        "query": "",
        "headers": headers,
        "body": body,
    }
    request = _h(hooks, "request", request)
    return _h(hooks, "envelope", {"tap_version": VERSION, "request": request})


__all__ = ["BROWSE_TAG", "PAY_TAG", "VERSION", "VisaAdapter", "encode"]
