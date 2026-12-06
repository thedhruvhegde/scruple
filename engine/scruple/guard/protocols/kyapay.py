"""Skyfire KYAPay payment tokens (IETF draft-skyfire-oauth-kyapay-token, -04,
November 2026): `pay+jwt` and `kya-pay+jwt` JWTs a seller (the "Target") accepts as
payment.

Verified against the draft text (github.com/skyfire-xyz/draft-skyfire-oauth-kyapay-token):

- header `alg` (ES256 is the floor; `none` and MAC algorithms refused), `kid`, `typ`
  `pay+jwt` / `kya-pay+jwt` (case-insensitive, optional `application/` prefix);
- claims `iss` (an origin; trusted before any key is fetched), `sub`, `aud` (the
  Target's agent account), `iat`, `exp` (clock skew 5..60 s, 30 recommended), `jti`
  (UUID), `tsi` (Target service id), `tdm`; PAY claims `amt` (decimal string, currency
  units), `cur` (ISO 4217), `val` (string, settlement-network units), `stp` (coin | card),
  `sti` (settlement information: `usdc`, or `visa_vic` / `mastercard_scof` with a network
  `payment_token` 12-19 characters, expiry and a 3-4 digit cryptogram), optional
  `tps` (pay_per_use | subscription | pay_per_mb | custom), `tpr`, `mnr`.

ASSUMPTIONS:
- A-K1 A `pay+jwt` token pays once unless `tps` is `pay_per_use` with `mnr`: then it may
  be presented `mnr` times, each for `tpr` (or `amt` without `tpr`), all within `amt`.
  The draft says a repeated `jti` is not by itself replay; we count uses per `jti`.
- A-K2 For `stp: coin` (USDC), `val` must equal `amt` in 6-decimal atomic units; for
  cards `val`'s unit is not specified and is not compared.
- A-K3 The issuer's key is registered in the trust store with `owner` = the issuer
  origin; a key of another issuer (or of another role) cannot sign for `iss`.
- A-K4 The agent is `aid.id` when the token carries KYA claims, else `sub`.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any, cast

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
    parse_epoch,
)
from scruple.guard.protocols.jose import (
    JoseError,
    PrivateKey,
    b64u_decode,
    json_object,
    sign_jws,
    verify_jws,
)
from scruple.guard.protocols.money import (
    MoneyError,
    atomic_to_canonical,
    canonical_to_major_str,
    major_to_canonical,
    normalise_currency,
)
from scruple.guard.rules import RuleResult

TYPS = ("pay+jwt", "kya-pay+jwt")
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_ORIGIN = re.compile(r"^https://[a-z0-9.-]+(:[0-9]{1,5})?$")
_TOKEN = re.compile(r"^[0-9]{12,19}$")


def _bad(code: str, detail: str, rule: str = "P-STRUCT") -> ProtocolError:
    return ProtocolError(rule, code, detail)


def _s(c: Mapping[str, Any], k: str, required: bool = True) -> str | None:
    v = c.get(k)
    if v is None and not required:
        return None
    if not isinstance(v, str) or not v or len(v) > 512:
        raise _bad("missing_claim", f"claim {k} must be a non-empty string")
    return v


class KyaPayAdapter(ProtocolAdapter):
    info = ProtocolInfo(
        name="kyapay",
        title="Skyfire KYAPay payment token (pay+jwt)",
        owner="Skyfire (IETF individual draft)",
        versions=("draft-04",),
        objects=("PAY token", "KYA+PAY token"),
        crypto=("JWS ES256 with the issuer's JWKS key",),
        capabilities=frozenset({"per_txn_max", "budget", "merchant_allowlist", "expiry"}),
        sources=("IETF draft-skyfire-oauth-kyapay-token-04 (November 2026)",),
        verified=(
            "header alg / kid / typ rules, issuer trust before key lookup",
            "required claims iss, sub, aud, iat, exp, jti (UUID), tsi, amt, cur, val, stp, sti",
            "clock skew window, audience and target binding, settlement sub-claims",
        ),
        modelled=(
            "A-K1 use counting, A-K2 amt/val consistency for USDC, A-K3 issuer key ownership, "
            "A-K4 agent identity",
        ),
        not_covered=(
            "the KYA identity verification behind hid/apd/aid",
            "token exchange",
            "settlement",
        ),
    )

    def parse(self, payload: Any) -> tuple[str, dict[str, Any]]:
        tok = payload.get("token") if isinstance(payload, dict) else payload
        if not isinstance(tok, str) or tok.count(".") != 2:
            raise _bad("malformed", "a KYAPay token is a compact JWS")
        if isinstance(payload, dict) and set(payload) - {"token"}:
            raise _bad("malformed", "the KYAPay envelope is {token}")
        try:
            claims = json_object(b64u_decode(tok.split(".")[1], "payload"), "payload")
        except JoseError as e:
            raise _bad("malformed", e.detail) from None
        return tok, claims

    def normalise(self, payload: Any, ctx: VerifyContext) -> Normalised:
        tok, unverified = self.parse(payload)
        iss = _s(unverified, "iss")
        assert iss is not None
        if not _ORIGIN.match(iss):
            raise _bad("bad_issuer", "iss must be an https origin without a path")
        if iss not in ctx.kyapay_issuers:
            raise _bad("untrusted_issuer", f"issuer {iss} is not trusted", "P-KEY")
        checks: list[RuleResult] = []
        try:
            vj = verify_jws(
                tok,
                lambda h: ctx.trust.get("kyapay", h.get("kid"), "kyapay-issuer"),
                ("ES256",),
                typ=TYPS,
            )
        except JoseError as exc:
            raise as_protocol_error(exc) from None
        if vj.key.owner != iss:
            raise _bad(
                "issuer_key_mismatch",
                f"key {vj.key.kid} belongs to {vj.key.owner}, not {iss}",
                "P-KEY",
            )
        c = vj.payload
        checks.append(check("P-SIG", True, f"signed by {vj.key.kid}"))
        for k in ("sub", "aud", "jti", "tsi", "amt", "cur", "val", "stp"):
            _s(c, k)
        if not isinstance(c.get("sti"), dict):
            raise _bad("missing_claim", "claim sti must be an object")
        if not _UUID.match(c["jti"]):
            raise _bad("bad_jti", "jti must be a UUID")
        iat, exp = parse_epoch(c.get("iat"), "iat"), parse_epoch(c.get("exp"), "exp")
        checks.append(
            check("P-FRESH", iat <= ctx.now + ctx.skew, f"iat {iat.isoformat()}", "iat_in_future")
        )
        checks.append(
            check("P-FRESH", exp > ctx.now - ctx.skew, f"exp {exp.isoformat()}", "expired")
        )
        checks.append(check("P-FRESH", exp > iat, "exp after iat", "bad_lifetime"))
        aud = ctx.audiences.get("kyapay")
        checks.append(
            check("P-BIND", c["aud"] == aud, f"aud {c['aud']!r}, we are {aud!r}", "aud_mismatch")
        )
        try:
            cur = normalise_currency(c["cur"])
            amt = major_to_canonical(c["amt"], cur, "amt")
            tpr = major_to_canonical(c["tpr"], cur, "tpr") if c.get("tpr") is not None else None
        except MoneyError as exc:
            raise _bad("bad_amount", str(exc)) from None
        if not re.fullmatch(r"(0|[1-9][0-9]{0,40})", c["val"]):
            raise _bad("bad_amount", "val must be an integer string")
        checks.append(
            check("P-AMOUNT", amt > 0 and int(c["val"]) > 0, "amt and val positive", "non_positive")
        )
        sti = c["sti"]
        stp = c["stp"]
        if stp not in ("coin", "card"):
            raise _bad("bad_stp", "stp must be coin or card")
        if stp == "coin":
            if sti.get("type") != "usdc":
                raise _bad("bad_sti", "coin settlement must be usdc", "P-ASSET")
            try:
                coin = atomic_to_canonical(c["val"], 6, "val")
            except MoneyError as exc:
                raise _bad("bad_amount", str(exc)) from None
            checks.append(
                check(
                    "P-BIND",
                    cur == "USD" and coin == amt,
                    f"amt {c['amt']} {cur}, val {c['val']} USDC units",
                    "amt_val_mismatch",
                )
            )
        else:
            if sti.get("type") not in ("visa_vic", "mastercard_scof"):
                raise _bad("bad_sti", "card settlement must be visa_vic or mastercard_scof")
            tokn = sti.get("payment_token")
            if not isinstance(tokn, str) or not _TOKEN.match(tokn):
                raise _bad("bad_sti", "payment_token must be a 12-19 digit network token")
            if not re.fullmatch(
                r"(0[1-9]|1[0-2])", str(sti.get("token_expiration_month"))
            ) or not re.fullmatch(r"20[0-9]{2}", str(sti.get("token_expiration_year"))):
                raise _bad("bad_sti", "token expiration month/year malformed")
            if not re.fullmatch(r"[0-9]{3,4}", str(sti.get("token_security_code"))):
                raise _bad("bad_sti", "token_security_code must be a 3-4 digit cryptogram")
        if "verified" in sti and sti["verified"] is not True:
            raise _bad("bad_sti", "sti.verified, when present, must be true", "P-BIND")
        tps = c.get("tps")
        if tps is not None and tps not in ("pay_per_use", "subscription", "pay_per_mb", "custom"):
            raise _bad("bad_tps", f"tps {tps!r} not in the draft's values")
        mnr = c.get("mnr")
        if mnr is not None and (
            isinstance(mnr, bool) or not isinstance(mnr, int) or not 1 <= mnr <= 1_000_000
        ):
            raise _bad("bad_mnr", "mnr must be a positive integer")
        multi = tps == "pay_per_use" and mnr is not None and mnr > 1
        amount = tpr if (tps == "pay_per_use" and tpr is not None) else amt
        if multi:
            checks.append(
                check(
                    "P-BIND",
                    tpr is None or (mnr is not None and tpr * mnr <= amt),
                    "mnr x tpr within amt",
                    "uses_exceed_amount",
                )
            )
        agent = c.get("sub")
        aid = c.get("aid")
        if isinstance(aid, dict) and isinstance(aid.get("id"), str):
            agent = aid["id"]
        jti = c["jti"].lower()
        stamp = ctx.now.isoformat() if multi else ""
        rid = "kyapay-" + hashlib.sha256((jti + stamp).encode()).hexdigest()[:24]
        return Normalised(
            protocol="kyapay",
            version="draft-04",
            constraints=Constraints(
                ref="kyapay:" + jti,
                principal=str(c["sub"]),
                currency=cur,
                per_txn_max=amt,
                budget_max=amt,
                merchants=(c["tsi"],),
                not_after=exp + ctx.skew,
                agent_recurrence=AgentRecurrence(max_occurrences=mnr, min_interval=timedelta(0))
                if multi
                else None,
                single_use=not multi,
            ),
            payment=PaymentFacts(
                request_id=rid,
                agent=str(agent),
                merchant_id=c["tsi"],
                payee=c["tsi"],
                currency=cur,
                amount=amount,
                recurring=tps == "subscription",
                idempotency_key=f"kyapay:{jti}:{stamp}",
                replay_keys=() if multi else ("kyapay:jti:" + jti,),
            ),
            checks=tuple(checks),
            meta={"stp": stp, "tps": tps},
        )


# --- encoder -------------------------------------------------------------------------------------

Hooks = Mapping[str, Callable[[Any], Any]]


def _h[T](hooks: Hooks | None, name: str, obj: T) -> T:
    """Apply the test hook `name` (vectors mutate objects here), else pass through."""
    f = (hooks or {}).get(name)
    return cast("T", f(obj)) if f is not None else obj


def uuid_of(text: str) -> str:
    h = hashlib.sha256(text.encode()).hexdigest()
    return f"{h[:8]}-{h[8:12]}-4{h[13:16]}-a{h[17:20]}-{h[20:32]}"


def encode(intent: Any, hooks: Hooks | None = None) -> dict[str, Any]:
    kr = intent.keyring
    now = int(intent.now.timestamp())
    cur = intent.currency
    amt = canonical_to_major_str(intent.amount, cur)
    claims: dict[str, Any] = {
        "iss": kr.kyapay_issuer,
        "sub": "pairwise-"
        + hashlib.sha256(f"{kr.principal}|{intent.merchant.host}".encode()).hexdigest()[:16],
        "aud": kr.audiences["kyapay"],
        "iat": now - 5,
        "exp": now + 300,
        "jti": uuid_of(intent.nonce),
        "tsi": intent.merchant.host,
        "tdm": intent.merchant.host,
        "amt": amt,
        "cur": cur,
        "aid": {"id": kr.agent, "name": "Agent One"},
        "apd": {"id": "platform-1", "name": "Agent Platform"},
        "hid": {"id": "human-" + kr.principal},
    }
    if cur == "USD":
        claims.update(
            stp="coin",
            val=str(intent.amount),  # canonical micro-units equal USDC atomic units
            sti={"type": "usdc"},
        )
    else:
        claims.update(
            stp="card",
            val=str(intent.amount),
            sti={
                "type": "visa_vic",
                "payment_token": "4895370012003478",
                "token_expiration_month": "08",
                "token_expiration_year": "2029",
                "token_security_code": "123",
            },
        )
    claims = _h(hooks, "claims", claims)
    header = _h(
        hooks, "header", {"alg": "ES256", "kid": kr.kid("kyapay-issuer"), "typ": "kya-pay+jwt"}
    )
    key: PrivateKey = _h(hooks, "key", kr.k("kyapay-issuer"))
    tok = _h(hooks, "token", sign_jws(header, claims, key))
    return _h(hooks, "envelope", {"token": tok})


__all__ = ["TYPS", "KyaPayAdapter", "encode", "uuid_of"]
