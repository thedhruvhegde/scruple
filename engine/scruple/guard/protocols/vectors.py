"""Conformance vectors: a valid object per protocol and intent, and every mutation class.

A vector is `(protocol, mutation, seed) -> (payload, Expect)`. `Expect.verdicts` is the
set of acceptable verdicts and, for a refused object, `Expect.rules` the rule ids of
which at least one must fail (so a vector says *why* it must be refused, and a verdict
reached for the wrong reason is a failure).

Classes:

- `valid`      the intent encoded as is: the verdict must equal the native Guard's.
- `structural` fields dropped, mistyped, added (closed schemas), envelopes and encodings
               broken; values changed *before* signing so the signature still verifies.
- `semantic`   the intent changed (amount over a cap, merchant outside the allow-list,
               expired mandate, item over quantity or price, step-up threshold, currency
               switch, payee swap, unknown merchant) and re-encoded with valid
               signatures: the verdict must equal the native Guard's on the changed
               intent (this is also the cross-protocol equivalence on refusals); plus
               format-only inconsistencies (payment amount differs from the checkout,
               session or transaction ids that do not bind, audience, budgets and
               constraints only the protocol states).
- `crypto`     bit-flipped signatures, untrusted keys under a trusted kid, a trusted
               key of another role (key confusion), `alg: none`, HS256 with the public
               key as the secret (algorithm confusion), algorithm / key-type
               downgrade, embedded keys, unknown `crit`, SD-JWT disclosure injection and
               tampering, broken `sd_hash` chains, EIP-712 domain confusion, high-s and
               bad recovery ids, RFC 9421 signature-base tampering.
- `replay`     the same object presented twice (the second must be refused), and the
               same purchase re-signed with a fresh nonce (must not be silently paid).
- `stale`      times moved: expired objects, not-yet-valid objects, signatures too long
               lived, timestamps outside the clock skew.

Mutations that a format cannot express are skipped for that format (`applies`).
"""

from __future__ import annotations

import base64
import copy
import functools
import hashlib
import hmac
import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any

from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from scruple.guard.mandate import CartLine, IntentItem
from scruple.guard.protocols import ADAPTERS, ENCODERS
from scruple.guard.protocols.intent import Intent, generate, merchant
from scruple.guard.protocols.jose import (
    b64u,
    b64u_decode,
    b64u_json,
    decode_unverified,
    jwk_of,
    sign_jws,
)
from scruple.guard.protocols.keys import ed, p256, rsa_key
from scruple.guard.protocols.money import SCALE, canonical_to_minor, exponent, pow10
from scruple.guard.protocols.preflight import PreflightResult, Session
from scruple.guard.protocols.sdjwt import Layer
from scruple.guard.rules import Verdict

CLASSES = ("valid", "structural", "semantic", "crypto", "replay", "stale")
NOT_ALLOW: frozenset[Verdict] = frozenset({"deny", "step_up"})
DENY: frozenset[Verdict] = frozenset({"deny"})
LINELESS = frozenset({"x402", "kyapay"})
CRYPTO_RULES = frozenset({"P-SIG", "P-ALG", "P-KEY", "P-CHAIN"})


@dataclass(frozen=True)
class Expect:
    verdicts: frozenset[Verdict]
    rules: frozenset[str] = frozenset()

    def ok(self, res: PreflightResult) -> tuple[bool, str]:
        if res.verdict not in self.verdicts:
            return (
                False,
                f"verdict {res.verdict}, expected {sorted(self.verdicts)}: "
                f"{[r.rule + ':' + r.detail for r in res.reasons][:4]}",
            )
        if self.rules and res.verdict != "allow" and not (set(res.failed()) & self.rules):
            return False, f"refused by {res.failed()}, expected one of {sorted(self.rules)}"
        return True, ""


def expect(*rules: str, verdicts: frozenset[Verdict] = DENY) -> Expect:
    return Expect(verdicts=verdicts, rules=frozenset(rules))


@dataclass(frozen=True)
class Built:
    """A built vector: the payload (a list for a sequence), what to expect, the intent the
    verifier is configured from (the mutated one for semantic vectors) and the decision time."""

    payload: Any
    expect: Expect
    intent: Intent
    at: Any


Builder = Callable[[Intent], Any]  # -> (payload, Expect) | ("AT", at, payload) wrapped | Built


def built(i: Intent, out: Any) -> Built:
    if isinstance(out, Built):
        return out
    payload, exp = out
    at = i.now
    if isinstance(payload, tuple) and len(payload) == 3 and payload[0] == "AT":
        _, at, payload = payload
    return Built(payload, exp, i, at)


@dataclass(frozen=True)
class Mutation:
    id: str
    cls: str
    description: str
    build: Builder
    protocols: frozenset[str] | None = None  # None: every protocol it applies to
    applies: Callable[[str, Intent], bool] = field(default=lambda _p, _i: True)
    sequence: bool = False  # the build returns a list of payloads checked in one session


# --- JWS / chain mutation helpers ----------------------------------------------------------------


def flip_sig(tok: str) -> str:
    h, p, s = tok.split(".")
    raw = bytearray(b64u_decode(s))
    raw[len(raw) // 2] ^= 0x01
    return f"{h}.{p}.{b64u(bytes(raw))}"


def resign(
    tok: str,
    key: Any,
    *,
    header: Mapping[str, Any] | None = None,
    payload: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> str:
    h, p = decode_unverified(tok)
    h = {**h, **(header or {})}
    if payload is not None:
        p = payload(p)
    return sign_jws(h, p, key)


def alg_none(tok: str) -> str:
    h, p, _ = tok.split(".")
    hd = json.loads(b64u_decode(h))
    hd["alg"] = "none"
    return f"{b64u_json(hd)}.{p}."


def hs256_confusion(tok: str, pub_pem: bytes) -> str:
    """Re-sign with HS256 using the verifier's public key bytes as the HMAC secret."""
    h, p, _ = tok.split(".")
    hd = json.loads(b64u_decode(h))
    hd["alg"] = "HS256"
    hb = b64u_json(hd)
    mac = hmac.new(pub_pem, f"{hb}.{p}".encode(), hashlib.sha256).digest()
    return f"{hb}.{p}.{b64u(mac)}"


def downgrade(tok: str, alg: str) -> str:
    """Claim another algorithm while keeping the signature (P-256 key, EdDSA header)."""
    h, p, s = tok.split(".")
    hd = json.loads(b64u_decode(h))
    hd["alg"] = alg
    return f"{b64u_json(hd)}.{p}.{s}"


def embed_jwk(tok: str, key: Any) -> str:
    return resign(tok, key, header={"jwk": jwk_of(key)})


def pem(key: Any) -> bytes:
    return bytes(key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))


def layer_jwt(fn: Callable[[str], str]) -> Callable[[Layer], Layer]:
    return lambda lay: Layer(fn(lay.jwt), lay.disclosures)


ATTACKER = "attacker"


def attacker_p256() -> Any:
    return p256("attacker|ec")


def attacker_ed() -> Any:
    return ed("attacker|ed")


# --- intent mutations (semantic) -----------------------------------------------------------------


def _unit(i: Intent) -> int:
    return pow10(SCALE - exponent(i.auth_cur))


def over_per_txn(i: Intent) -> Intent:
    cap = i.amount - _unit(i)
    return i.with_(per_txn_max=cap, budget=max(i.budget, cap))


def over_budget(i: Intent) -> Intent:
    cap = i.amount - _unit(i)
    return i.with_(per_txn_max=cap, budget=cap)


def merchant_not_allowed(i: Intent) -> Intent:
    others = tuple(m for m in i.universe if m != i.merchant)[:2]
    return i.with_(allowed=others)


def unknown_merchant(i: Intent) -> Intent:
    rogue = merchant(7, i.merchant.mcc)
    return i.with_(merchant=rogue, allowed=())


def expired(i: Intent) -> Intent:
    return i.with_(now=i.not_after + timedelta(hours=2))


def not_yet_valid(i: Intent) -> Intent:
    return i.with_(now=i.not_before - timedelta(hours=2))


def over_quantity(i: Intent) -> Intent:
    """The merchant adds one more unit of the first line than the user asked for."""
    cat = i.lines[0].category
    q = sum(x.quantity for x in i.lines)
    lines = (replace_line(i.lines[0], quantity=i.lines[0].quantity + 1), *i.lines[1:])
    cap = IntentItem(
        category=cat, max_quantity=q, max_unit_minor=max(x.unit_minor for x in i.lines)
    )
    return i.with_(lines=lines, items=(cap,))


def over_unit_price(i: Intent) -> Intent:
    cat = i.lines[0].category
    mx = max(x.unit_minor for x in i.lines)
    return i.with_(
        items=(IntentItem(category=cat, max_quantity=1000, max_unit_minor=mx - _unit(i)),)
    )


def wrong_category(i: Intent) -> Intent:
    lines = tuple(replace_line(x, category="gift_cards") for x in i.lines)
    cat = i.lines[0].category
    return i.with_(
        lines=lines, items=(IntentItem(category=cat, max_quantity=1000, max_unit_minor=10**15),)
    )


def replace_line(x: CartLine, **kw: Any) -> CartLine:
    return x.model_copy(update=kw)


def step_up_amount(i: Intent) -> Intent:
    return i.with_(step_up_above=i.amount - _unit(i))


def payee_swap(i: Intent, protocol: str) -> Intent:
    evil = "0x" + "e" * 40 if protocol == "x402" else "acct-attacker"
    return i.with_(payee_override=evil)


def currency_trick(i: Intent, to: str) -> Intent:
    """Same digits, another currency: the merchant charges 1234 JPY minor units where the
    user authorised 12.34 USD."""
    frm = i.currency
    nu = pow10(SCALE - exponent(to))

    def conv(v: int) -> int:
        return canonical_to_minor(v, frm) * nu

    lines = tuple(replace_line(x, unit_minor=conv(x.unit_minor)) for x in i.lines)
    return i.with_(
        currency=to, policy_currency=frm, lines=lines, shipping=conv(i.shipping), tax=conv(i.tax)
    )


SEMANTIC_INTENT: tuple[tuple[str, str, Callable[[Intent], Intent], frozenset[str] | None], ...] = (
    ("sem.over_per_txn_cap", "amount one minor unit above the per-payment cap", over_per_txn, None),
    ("sem.over_cumulative_cap", "amount above the cumulative cap / budget", over_budget, None),
    ("sem.merchant_not_allowed", "merchant outside the allow-list", merchant_not_allowed, None),
    ("sem.unknown_merchant", "merchant not in the registry", unknown_merchant, None),
    ("sem.expired_mandate", "payment two hours after the mandate expired", expired, None),
    ("sem.not_yet_valid", "payment two hours before the mandate starts", not_yet_valid, None),
    ("sem.item_over_quantity", "more units than the intent allows", over_quantity, None),
    ("sem.item_over_unit_price", "a unit price above the intent's", over_unit_price, None),
    ("sem.item_wrong_category", "items outside the intent's category", wrong_category, None),
    ("sem.step_up_threshold", "amount above the step-up threshold", step_up_amount, None),
)


def _intent_mut(fn: Callable[[Intent], Intent], protocol: str) -> Builder:
    def build(i: Intent) -> Built:
        j = fn(i)
        nat = j.native_decision(protocol)
        enc = ENCODERS[protocol](j)
        if nat.verdict == "allow":  # cannot happen for these mutations; keep it explicit
            return Built(enc, Expect(frozenset({"allow"})), j, j.now)
        rules = frozenset(r.rule for r in nat.reasons if r.outcome != "allow")
        exp = Expect(
            verdicts=NOT_ALLOW if nat.verdict == "step_up" else DENY,
            rules=rules | _protocol_twins(rules),
        )
        return Built(enc, exp, j, j.now)

    return build


def _protocol_twins(rules: frozenset[str]) -> frozenset[str]:
    """Protocol rules that state the same as a Guard rule (a protocol may catch it first)."""
    twin = {
        "G-TXN": {"P-AMOUNT", "P-BIND"},
        "G-CUM": {"P-BUDGET"},
        "G-MER": {"P-BIND"},
        "G-TIME": {"P-FRESH", "P-WINDOW"},
        "G-CART": {"P-BIND"},
        "G-CUR": {"P-ASSET", "P-BIND"},
        "G-BEN": {"P-PAYEE"},
    }
    out: set[str] = set()
    for r in rules:
        out |= twin.get(r, set())
    return frozenset(out)


# --- the catalogue -------------------------------------------------------------------------------


def _enc(protocol: str, hooks: Mapping[str, Callable[[Any], Any]], **kw: Any) -> Builder:
    return lambda i: ENCODERS[protocol](i, hooks, **kw)


def _min_above(
    i: Intent,
) -> Callable[[list[dict[str, Any]]], list[dict[str, Any]]]:
    """AP2 amount_range with `min` one minor unit above this purchase (and `max` raised
    to match when the purchase sits exactly at the cap, so the range stays non-empty)."""
    low = canonical_to_minor(i.amount, i.auth_cur) + 1

    def f(c: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            (
                {**x, "min": low, "max": max(x["max"], low)}
                if x["type"] == "payment.amount_range"
                else x
            )
            for x in c
        ]

    return f


def _with(
    protocol: str, hooks: Mapping[str, Callable[[Any], Any]], exp: Expect, **kw: Any
) -> Builder:
    return lambda i: (ENCODERS[protocol](i, hooks, **kw), exp)


def _post(protocol: str, fn: Callable[[dict[str, Any], Intent], Any], exp: Expect) -> Builder:
    """Edit the finished payload (after signing)."""

    def build(i: Intent) -> tuple[Any, Expect]:
        p = copy.deepcopy(ENCODERS[protocol](i))
        out = fn(p, i)
        return (p if out is None else out), exp

    return build


def _del(path: tuple[Any, ...]) -> Callable[[dict[str, Any], Intent], None]:
    def f(p: dict[str, Any], _i: Intent) -> None:
        node: Any = p
        for k in path[:-1]:
            node = node[k]
        del node[path[-1]]

    return f


def _set(path: tuple[Any, ...], value: Any) -> Callable[[dict[str, Any], Intent], None]:
    def f(p: dict[str, Any], _i: Intent) -> None:
        node: Any = p
        for k in path[:-1]:
            node = node[k]
        node[path[-1]] = value

    return f


def _mutate_dict(**kw: Any) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def f(d: dict[str, Any]) -> dict[str, Any]:
        d = dict(d)
        for k, v in kw.items():
            if v is _DROP:
                d.pop(k, None)
            else:
                d[k] = v
        return d

    return f


_DROP = object()
S = expect("P-STRUCT", "P-VER")


def _generic_jws_crypto(
    protocol: str, hook: str, kid_role: str | None = None
) -> list[tuple[str, str, Builder]]:
    """Signature attacks on a compact-JWS hook point (`hook` receives the token)."""
    pub = attacker_p256()
    out: list[tuple[str, str, Builder]] = [
        (
            "flip",
            "one bit of the signature flipped",
            _with(protocol, {hook: flip_sig}, expect(*CRYPTO_RULES)),
        ),
        (
            "alg_none",
            "alg: none with an empty signature",
            _with(protocol, {hook: alg_none}, expect("P-ALG", "P-STRUCT")),
        ),
        (
            "hs256_confusion",
            "HS256 keyed with the public key (algorithm confusion)",
            _with(protocol, {hook: lambda t: hs256_confusion(t, pem(pub))}, expect("P-ALG")),
        ),
        (
            "downgrade_eddsa",
            "header claims EdDSA over an ES256 signature",
            _with(protocol, {hook: lambda t: downgrade(t, "EdDSA")}, expect("P-ALG")),
        ),
        (
            "downgrade_rs256",
            "header claims RS256 (not allowed here)",
            _with(protocol, {hook: lambda t: downgrade(t, "RS256")}, expect("P-ALG")),
        ),
        (
            "attacker_key",
            "re-signed with an untrusted key under the trusted kid",
            _with(protocol, {hook: lambda t: resign(t, pub)}, expect(*CRYPTO_RULES)),
        ),
        (
            "embedded_jwk",
            "re-signed with an attacker key embedded as a jwk header",
            _with(protocol, {hook: lambda t: embed_jwk(t, pub)}, expect("P-KEY", "P-ALG", "P-SIG")),
        ),
        (
            "unknown_kid",
            "kid not in the trust store",
            _with(
                protocol,
                {hook: lambda t: resign(t, pub, header={"kid": "nobody"})},
                expect("P-KEY"),
            ),
        ),
        (
            "crit_unknown",
            "an unknown critical header",
            _with(
                protocol,
                {hook: lambda t: resign(t, pub, header={"crit": ["x-unknown"], "x-unknown": 1})},
                expect("P-STRUCT", "P-KEY", "P-SIG"),
            ),
        ),
    ]
    return [(f"crypto.{hook}.{n}", d, b) for n, d, b in out]


def catalogue(protocol: str) -> list[Mutation]:
    """Every mutation for one protocol."""
    proto = protocol
    muts: list[Mutation] = [
        Mutation(
            "valid",
            "valid",
            "the intent, encoded as is",
            lambda i: (ENCODERS[proto](i), Expect(frozenset({i.native_decision(proto).verdict}))),
        )
    ]
    for mid, desc, fn, _ in SEMANTIC_INTENT:
        muts.append(
            Mutation(mid, "semantic", desc, _intent_mut(fn, proto), applies=_sem_applies(mid))
        )
    muts.append(
        Mutation(
            "sem.payee_swap",
            "semantic",
            "pay an account other than the merchant's",
            _intent_mut(lambda i: payee_swap(i, proto), proto),
            applies=lambda p, _i: p not in ("acp", "kyapay"),
        )
    )
    for to in ("JPY", "EUR"):
        muts.append(
            Mutation(
                f"sem.currency_switch_{to.lower()}",
                "semantic",
                f"same digits charged in {to}",
                _intent_mut(functools.partial(_currency_to, to=to), proto),
                applies=functools.partial(_currency_applies, to=to),
            )
        )
    muts += [Mutation(m, c, d, b) for m, c, d, b in _specific(proto)]
    muts += _replays(proto)
    muts += _stale(proto)
    return muts


def _currency_to(i: Intent, *, to: str) -> Intent:
    return currency_trick(i, to)


def _currency_applies(p: str, i: Intent, *, to: str) -> bool:
    return p != "x402" and i.currency != to


def _sem_applies(mid: str) -> Callable[[str, Intent], bool]:
    def f(p: str, i: Intent) -> bool:
        if mid in ("sem.item_over_quantity", "sem.item_over_unit_price", "sem.item_wrong_category"):
            return True  # lineless formats refuse an itemised policy anyway
        return True

    return f


def _replays(proto: str) -> list[Mutation]:
    def same_twice(i: Intent) -> tuple[Any, Expect]:
        p = ENCODERS[proto](i)
        return [p, copy.deepcopy(p)], expect("P-NONCE", "G-DUP", "P-RECUR")

    def fresh_nonce(i: Intent) -> tuple[Any, Expect]:
        j = i.with_(
            nonce=hashlib.sha256(("again" + i.nonce).encode()).hexdigest(),
            now=i.now + timedelta(minutes=1),
        )
        return [ENCODERS[proto](i), ENCODERS[proto](j)], Expect(
            NOT_ALLOW, frozenset({"G-DUP", "G-STEP", "P-RECUR", "P-BUDGET", "G-CUM"})
        )

    return [
        Mutation(
            "replay.same_object",
            "replay",
            "the same object presented twice",
            same_twice,
            sequence=True,
        ),
        Mutation(
            "replay.duplicate_purchase",
            "replay",
            "the same cart re-authorised with a fresh nonce a minute later",
            fresh_nonce,
            sequence=True,
        ),
    ]


def _stale(proto: str) -> list[Mutation]:
    out: list[Mutation] = []

    def late(delta: timedelta) -> Builder:
        def b(i: Intent) -> tuple[Any, Expect]:
            p = ENCODERS[proto](i)
            return ("AT", i.now + delta, p), expect("P-FRESH", "G-TIME", "P-WINDOW", "P-SIG")

        return b

    lag = {
        "ap2": timedelta(minutes=10),
        "mastercard": timedelta(hours=2),
        "visa": timedelta(minutes=10),
        "acp": timedelta(minutes=70),
        "x402": timedelta(minutes=5),
        "kyapay": timedelta(minutes=10),
    }[proto]
    out.append(
        Mutation("stale.presented_late", "stale", f"presented {lag} after it was signed", late(lag))
    )

    def early(i: Intent) -> tuple[Any, Expect]:
        return ("AT", i.now - timedelta(minutes=30), ENCODERS[proto](i)), expect(
            "P-FRESH", "G-TIME", "P-WINDOW"
        )

    out.append(
        Mutation(
            "stale.presented_early", "stale", "presented 30 minutes before it was signed", early
        )
    )
    return out


# --- protocol-specific mutations -----------------------------------------------------------------


def _specific(proto: str) -> list[tuple[str, str, str, Builder]]:
    return {
        "acp": _acp,
        "x402": _x402,
        "kyapay": _kyapay,
        "ap2": _ap2,
        "mastercard": _mc,
        "visa": _visa,
    }[proto]()


def _acp() -> list[tuple[str, str, str, Builder]]:
    proto = "acp"
    r: list[tuple[str, str, str, Builder]] = []

    def req(**kw: Any) -> Mapping[str, Callable[[Any], Any]]:
        return {"request": _mutate_dict(**kw)}

    def al(**kw: Any) -> Mapping[str, Callable[[Any], Any]]:
        return {"allowance": _mutate_dict(**kw)}

    def pm(**kw: Any) -> Mapping[str, Callable[[Any], Any]]:
        return {
            "request": lambda d: {**d, "payment_method": _mutate_dict(**kw)(d["payment_method"])}
        }

    for f in ("payment_method", "allowance", "risk_signals", "metadata"):
        r.append(
            (
                f"struct.drop_{f}",
                "structural",
                f"delegate_payment.{f} missing",
                _with(proto, req(**{f: _DROP}), S),
            )
        )
    for f in (
        "reason",
        "max_amount",
        "currency",
        "checkout_session_id",
        "merchant_id",
        "expires_at",
    ):
        r.append(
            (
                f"struct.allowance_drop_{f}",
                "structural",
                f"allowance.{f} missing",
                _with(proto, al(**{f: _DROP}), S),
            )
        )
    r += [
        (
            "struct.extra_field",
            "structural",
            "unknown top-level field (additionalProperties false)",
            _with(proto, req(surprise="x"), S),
        ),
        (
            "struct.allowance_extra",
            "structural",
            "unknown allowance field",
            _with(proto, al(max_amount_override=1), S),
        ),
        (
            "struct.max_amount_string",
            "structural",
            "max_amount as a string",
            _with(proto, al(max_amount="100"), S),
        ),
        (
            "struct.max_amount_decimal",
            "structural",
            "max_amount as a decimal",
            _with(proto, al(max_amount=10.5), S),
        ),
        ("struct.max_amount_zero", "structural", "max_amount 0", _with(proto, al(max_amount=0), S)),
        (
            "struct.currency_upper",
            "structural",
            "allowance currency in upper case",
            _with(proto, al(currency="USD"), S),
        ),
        (
            "struct.currency_unknown",
            "structural",
            "allowance currency unknown",
            _with(proto, al(currency="xyz"), S),
        ),
        (
            "struct.reason_recurring",
            "structural",
            "allowance reason not one_time",
            _with(proto, al(reason="recurring"), S),
        ),
        (
            "struct.expires_no_tz",
            "structural",
            "expires_at without a time zone",
            _with(proto, al(expires_at="2026-12-01T00:00:00"), S),
        ),
        (
            "struct.card_luhn",
            "structural",
            "card number fails Luhn",
            _with(proto, pm(number="4242424242424241", display_last4="4241"), S),
        ),
        (
            "struct.card_short",
            "structural",
            "card number too short",
            _with(proto, pm(number="4242"), S),
        ),
        (
            "struct.card_type",
            "structural",
            "payment method type not card",
            _with(proto, pm(type="bank"), S),
        ),
        (
            "struct.risk_enum",
            "structural",
            "risk signal action not in the enum",
            _with(
                proto,
                req(risk_signals=[{"type": "card_testing", "score": 1, "action": "ignore"}]),
                S,
            ),
        ),
        (
            "struct.no_total",
            "structural",
            "checkout session without a total",
            _with(
                proto,
                {
                    "session": lambda s: {
                        **s,
                        "totals": [t for t in s["totals"] if t["type"] != "total"],
                    }
                },
                S,
            ),
        ),
        (
            "struct.version",
            "structural",
            "unsupported api_version",
            _post(proto, _set(("api_version",), "2024-01-01"), S),
        ),
        (
            "struct.envelope_extra",
            "structural",
            "unknown envelope field",
            _post(proto, _set(("debug",), True), S),
        ),
        (
            "struct.no_idempotency_key",
            "structural",
            "Idempotency-Key header missing",
            _with(proto, {"headers": _mutate_dict(**{"Idempotency-Key": _DROP})}, S),
        ),
        (
            "struct.api_version_header",
            "structural",
            "API-Version header differs",
            _with(proto, {"headers": _mutate_dict(**{"API-Version": "2025-09-29"})}, S),
        ),
        (
            "sem.session_mismatch",
            "semantic",
            "allowance for another checkout session",
            _with(proto, al(checkout_session_id="cs_other"), expect("P-BIND")),
        ),
        (
            "sem.session_not_ready",
            "semantic",
            "session not ready_for_payment",
            _with(proto, {"session": lambda s: {**s, "status": "incomplete"}}, expect("P-BIND")),
        ),
        (
            "sem.total_over_allowance",
            "semantic",
            "allowance max_amount below the total",
            _with(proto, al(max_amount=1), expect("G-TXN")),
        ),
        (
            "sem.allowance_merchant",
            "semantic",
            "allowance for another merchant",
            _with(proto, al(merchant_id="shop-9.example"), expect("G-MER")),
        ),
        (
            "sem.session_currency",
            "semantic",
            "session in another currency than the allowance",
            _with(
                proto,
                {
                    "session": lambda s: {
                        **s,
                        "currency": "jpy" if s["currency"] != "jpy" else "usd",
                    }
                },
                expect("P-ASSET", "G-CUR"),
            ),
        ),
        (
            "sem.total_not_cart",
            "semantic",
            "total differs from lines + shipping + tax",
            _with(
                proto,
                {
                    "session": lambda s: {
                        **s,
                        "totals": [
                            ({**t, "amount": t["amount"] + 1} if t["type"] == "total" else t)
                            for t in s["totals"]
                        ],
                    }
                },
                expect("G-CART", "G-TXN"),
            ),
        ),
        (
            "sem.risk_blocked",
            "semantic",
            "a blocking risk signal",
            _with(
                proto,
                req(risk_signals=[{"type": "card_testing", "score": 99, "action": "blocked"}]),
                expect("P-CONSTR"),
            ),
        ),
        (
            "sem.last4_mismatch",
            "semantic",
            "display_last4 differs from the card",
            _with(proto, pm(display_last4="0000"), expect("P-BIND", "P-STRUCT")),
        ),
        (
            "stale.allowance_expired",
            "stale",
            "allowance already expired",
            lambda i: (
                ENCODERS[proto](
                    i,
                    {
                        "allowance": _mutate_dict(
                            expires_at=(i.now - timedelta(minutes=1))
                            .isoformat()
                            .replace("+00:00", "Z")
                        )
                    },
                ),
                expect("P-FRESH"),
            ),
        ),
        (
            "stale.timestamp_old",
            "stale",
            "Timestamp header 10 minutes old",
            lambda i: (
                ENCODERS[proto](
                    i,
                    {
                        "headers": _mutate_dict(
                            Timestamp=(i.now - timedelta(minutes=10))
                            .isoformat()
                            .replace("+00:00", "Z")
                        )
                    },
                ),
                expect("P-FRESH"),
            ),
        ),
        (
            "stale.timestamp_missing",
            "stale",
            "Timestamp header missing",
            _with(proto, {"headers": _mutate_dict(Timestamp=_DROP)}, expect("P-FRESH")),
        ),
        (
            "crypto.no_signature",
            "crypto",
            "Signature header missing",
            _with(proto, {"headers": _mutate_dict(Signature=_DROP)}, expect("P-SIG")),
        ),
        (
            "crypto.body_after_signing",
            "crypto",
            "request body changed after signing",
            _with(proto, {"signed_body": lambda b: b + b" "}, expect("P-SIG")),
        ),
        (
            "crypto.other_role_key",
            "crypto",
            "signed by a trusted key of another role (key confusion)",
            lambda i: (
                ENCODERS[proto](
                    i,
                    {
                        "key": lambda _k: i.keyring.k("kyapay-issuer"),
                        "jws_header": lambda h: {**h, "kid": i.keyring.kid("kyapay-issuer")},
                    },
                ),
                expect("P-KEY"),
            ),
        ),
        (
            "crypto.attacker_key",
            "crypto",
            "untrusted key under the trusted kid",
            _with(proto, {"key": lambda _k: attacker_p256()}, expect("P-SIG")),
        ),
        (
            "crypto.alg_none",
            "crypto",
            "alg none",
            _with(
                proto,
                {"headers": lambda h: {**h, "Signature": _detached_none(h["Signature"])}},
                expect("P-ALG"),
            ),
        ),
        (
            "crypto.downgrade_eddsa",
            "crypto",
            "EdDSA header over an ES256 signature",
            _with(
                proto,
                {
                    "jws_header": lambda h: {**h, "alg": "EdDSA"},
                    "key": lambda _k: ed("acp-mismatch"),
                },
                expect("P-ALG"),
            ),
        ),
        (
            "crypto.hs256",
            "crypto",
            "HS256 with the public key as secret",
            _with(
                proto,
                {"headers": lambda h: {**h, "Signature": _detached_hs(h["Signature"])}},
                expect("P-ALG"),
            ),
        ),
        (
            "crypto.embedded_jwk",
            "crypto",
            "jwk header",
            _with(
                proto,
                {"jws_header": lambda h: {**h, "jwk": jwk_of(attacker_p256())}},
                expect("P-KEY"),
            ),
        ),
        (
            "crypto.attached_payload",
            "crypto",
            "attached instead of detached JWS",
            _with(
                proto,
                {"headers": lambda h: {**h, "Signature": h["Signature"].replace("..", ".e30.")}},
                expect("P-STRUCT", "P-SIG"),
            ),
        ),
    ]
    return r


def _detached_none(sig: str) -> str:
    h, _, _ = sig.split(".")
    hd = json.loads(b64u_decode(h))
    hd["alg"] = "none"
    return f"{b64u_json(hd)}.."


def _detached_hs(sig: str) -> str:
    h, _, s = sig.split(".")
    hd = json.loads(b64u_decode(h))
    hd["alg"] = "HS256"
    return f"{b64u_json(hd)}..{s}"


def _x402() -> list[tuple[str, str, str, Builder]]:
    proto = "x402"

    def auth(**kw: Any) -> Mapping[str, Callable[[Any], Any]]:
        return {"authorization": _mutate_dict(**kw)}

    def high_s(sig: str) -> str:
        from scruple.guard.protocols.evm import N

        raw = bytes.fromhex(sig[2:])
        s = int.from_bytes(raw[32:64], "big")
        v = raw[64]
        return "0x" + (raw[:32] + (N - s).to_bytes(32, "big") + bytes([55 - v])).hex()

    def other_wallet(i: Intent) -> tuple[Any, Expect]:
        from scruple.guard.protocols.keys import evm

        return ENCODERS[proto](i, {"wallet": lambda _w: evm("attacker-wallet")}), expect("P-KEY")

    def forged_from(i: Intent) -> tuple[Any, Expect]:
        from scruple.guard.protocols.keys import evm

        att = evm("attacker-wallet")
        victim = i.keyring.wallet().address

        def sign_as_attacker(p: dict[str, Any]) -> dict[str, Any]:
            return p

        enc = ENCODERS[proto](
            i, {"wallet": lambda _w: att, "authorization": lambda a: {**a, "from": victim}}
        )
        return enc, expect("P-SIG")

    r: list[tuple[str, str, str, Builder]] = [
        (
            "struct.version_3",
            "structural",
            "x402Version 3",
            _post(
                proto,
                _both_versions(3),
                S,
            ),
        ),
        (
            "struct.version_mismatch",
            "structural",
            "payment v1 against v2 requirements",
            _post(proto, _set(("payment", "x402Version"), 1), S),
        ),
        (
            "struct.no_signature",
            "structural",
            "payload.signature missing",
            _post(proto, _del(("payment", "payload", "signature")), S),
        ),
        (
            "struct.no_authorization",
            "structural",
            "payload.authorization missing",
            _post(proto, _del(("payment", "payload", "authorization")), S),
        ),
        (
            "struct.value_number",
            "structural",
            "value as a JSON number",
            _post(
                proto,
                lambda p, _i: p["payment"]["payload"]["authorization"].__setitem__("value", 10000),
                S,
            ),
        ),
        (
            "struct.value_float_text",
            "structural",
            "value with a decimal point",
            _post(
                proto,
                lambda p, _i: p["payment"]["payload"]["authorization"].__setitem__("value", "1.5"),
                S,
            ),
        ),
        (
            "struct.nonce_short",
            "structural",
            "nonce not 32 bytes",
            _post(
                proto,
                lambda p, _i: p["payment"]["payload"]["authorization"].__setitem__(
                    "nonce", "0x1234"
                ),
                S,
            ),
        ),
        (
            "struct.bad_address",
            "structural",
            "from is not an address",
            _post(
                proto,
                lambda p, _i: p["payment"]["payload"]["authorization"].__setitem__("from", "0x123"),
                S,
            ),
        ),
        (
            "struct.bad_checksum",
            "structural",
            "from with a wrong EIP-55 checksum",
            _post(
                proto,
                lambda p, _i: p["payment"]["payload"]["authorization"].__setitem__(
                    "from", _bad_checksum(p["payment"]["payload"]["authorization"]["from"])
                ),
                S,
            ),
        ),
        (
            "struct.extra_auth_field",
            "structural",
            "unknown authorization field",
            _post(
                proto,
                lambda p, _i: p["payment"]["payload"]["authorization"].__setitem__("memo", "x"),
                S,
            ),
        ),
        (
            "struct.no_accepts",
            "structural",
            "requirements.accepts empty",
            _post(proto, _set(("requirements", "accepts"), []), S),
        ),
        (
            "struct.header_not_base64",
            "structural",
            "payment header is not base64",
            _post(proto, lambda p, _i: p.__setitem__("payment", "!!not-base64!!"), S),
        ),
        (
            "struct.timeout_zero",
            "structural",
            "maxTimeoutSeconds 0",
            _with(
                proto,
                {
                    "requirements": lambda r: {
                        **r,
                        "accepts": [{**r["accepts"][0], "maxTimeoutSeconds": 0}],
                    }
                },
                S,
            ),
        ),
        (
            "struct.upto_scheme",
            "structural",
            "scheme upto (not supported)",
            _with(
                proto,
                {
                    "requirements": lambda r: {
                        **r,
                        "accepts": [{**r["accepts"][0], "scheme": "upto"}],
                    }
                },
                expect("P-VER", "P-STRUCT", "P-BIND"),
            ),
        ),
        (
            "sem.overpay",
            "semantic",
            "authorization value above the requirement",
            _with(proto, auth(value="99999999999"), expect("P-BIND", "P-SIG")),
        ),
        (
            "sem.underpay",
            "semantic",
            "authorization value below the requirement",
            _with(proto, auth(value="1"), expect("P-BIND", "P-SIG")),
        ),
        (
            "sem.recipient_mismatch",
            "semantic",
            "authorization to another address",
            _with(proto, auth(to="0x" + "d" * 40), expect("P-BIND")),
        ),
        (
            "sem.accepted_not_offered",
            "semantic",
            "v2 accepted differs from every offer",
            _post(
                proto,
                lambda p, _i: p["payment"]["accepted"].__setitem__("maxTimeoutSeconds", 3600),
                expect("P-BIND"),
            ),
        ),
        (
            "sem.unknown_asset",
            "semantic",
            "an asset outside the allow-list (fake USDC)",
            _with(
                proto,
                {
                    "requirements": lambda r: {
                        **r,
                        "accepts": [{**r["accepts"][0], "asset": "0x" + "1" * 40}],
                    }
                },
                expect("P-ASSET"),
            ),
        ),
        (
            "sem.unknown_network",
            "semantic",
            "a network outside the allow-list",
            _with(
                proto,
                {
                    "requirements": lambda r: {
                        **r,
                        "accepts": [{**r["accepts"][0], "network": "eip155:1"}],
                    }
                },
                expect("P-ASSET"),
            ),
        ),
        (
            "sem.domain_name",
            "semantic",
            "EIP-712 name differs from the allow-list",
            _with(
                proto,
                {
                    "requirements": lambda r: {
                        **r,
                        "accepts": [
                            {**r["accepts"][0], "extra": {"name": "USDC.e", "version": "2"}}
                        ],
                    }
                },
                expect("P-ASSET"),
            ),
        ),
        (
            "sem.payto_swap_by_server",
            "semantic",
            "the server asks for payment to an address not on file",
            _with(
                proto,
                {"pay_to": lambda _a: "0x" + "c" * 40},
                Expect(NOT_ALLOW, frozenset({"G-BEN"})),
            ),
        ),
        (
            "sem.resource_http",
            "semantic",
            "resource URL is not https",
            _with(
                proto,
                {
                    "requirements": lambda r: {
                        **r,
                        "resource": {**r["resource"], "url": "http://shop-1.example/x"},
                    }
                },
                S,
            ),
        ),
        (
            "crypto.flip",
            "crypto",
            "signature bit flipped",
            _post(
                proto,
                lambda p, _i: p["payment"]["payload"].__setitem__(
                    "signature", _flip_hex(p["payment"]["payload"]["signature"])
                ),
                expect("P-SIG"),
            ),
        ),
        (
            "crypto.high_s",
            "crypto",
            "malleated high-s signature (EIP-2)",
            _with(proto, {"signature": high_s}, expect("P-ALG")),
        ),
        (
            "crypto.bad_v",
            "crypto",
            "recovery id 29",
            _with(proto, {"signature": lambda s: s[:-2] + "1d"}, expect("P-ALG")),
        ),
        (
            "crypto.other_chain",
            "crypto",
            "signed for another chain id (domain confusion)",
            _with(proto, {"domain": lambda d: {**d, "chainId": 1}}, expect("P-SIG")),
        ),
        (
            "crypto.other_contract",
            "crypto",
            "signed for another token contract",
            _with(
                proto,
                {"domain": lambda d: {**d, "verifyingContract": "0x" + "2" * 40}},
                expect("P-SIG"),
            ),
        ),
        (
            "crypto.unknown_wallet",
            "crypto",
            "paid from a wallet the verifier does not know",
            other_wallet,
        ),
        (
            "crypto.forged_from",
            "crypto",
            "from names the user's wallet, signed by another key",
            forged_from,
        ),
        (
            "crypto.r_zero",
            "crypto",
            "r = 0",
            _with(
                proto, {"signature": lambda s: "0x" + "0" * 64 + s[66:]}, expect("P-SIG", "P-ALG")
            ),
        ),
        (
            "stale.valid_after_future",
            "stale",
            "validAfter in the future",
            lambda i: (
                ENCODERS[proto](i, auth(validAfter=str(int(i.now.timestamp()) + 600))),
                expect("P-FRESH"),
            ),
        ),
        (
            "stale.valid_before_past",
            "stale",
            "validBefore already passed",
            lambda i: (
                ENCODERS[proto](i, auth(validBefore=str(int(i.now.timestamp()) - 1))),
                expect("P-FRESH"),
            ),
        ),
        (
            "stale.long_lived",
            "stale",
            "authorisation valid for a day (bearer risk)",
            lambda i: (
                ENCODERS[proto](i, auth(validBefore=str(int(i.now.timestamp()) + 86400))),
                expect("P-FRESH"),
            ),
        ),
    ]
    return r


def _both_versions(v: int) -> Callable[[dict[str, Any], Intent], None]:
    def f(p: dict[str, Any], _i: Intent) -> None:
        p["payment"]["x402Version"] = v
        p["requirements"]["x402Version"] = v

    return f


def _flip_hex(sig: str) -> str:
    c = sig[10]
    return sig[:10] + ("1" if c != "1" else "2") + sig[11:]


def _bad_checksum(addr: str) -> str:
    body = addr[2:]
    i = next((k for k, c in enumerate(body) if c.isalpha()), None)
    if i is None:
        return addr[:-1] + ("a" if addr[-1] != "a" else "b") + "G"
    c = body[i]
    body = body[:i] + (c.lower() if c.isupper() else c.upper()) + body[i + 1 :]
    mixed = (
        body
        if any(x.isupper() for x in body) and any(x.islower() for x in body)
        else body[:i] + body[i].upper() + body[i + 1 :]
    )
    return "0x" + mixed


def _kyapay() -> list[tuple[str, str, str, Builder]]:
    proto = "kyapay"

    def cl(**kw: Any) -> Mapping[str, Callable[[Any], Any]]:
        return {"claims": _mutate_dict(**kw)}

    r: list[tuple[str, str, str, Builder]] = []
    for f in ("sub", "aud", "jti", "tsi", "amt", "cur", "val", "stp", "sti", "iat", "exp"):
        r.append(
            (
                f"struct.drop_{f}",
                "structural",
                f"claim {f} missing",
                _with(proto, cl(**{f: _DROP}), S),
            )
        )
    r += [
        ("struct.amt_number", "structural", "amt as a JSON number", _with(proto, cl(amt=15), S)),
        (
            "struct.amt_float_text",
            "structural",
            "amt with too many decimals",
            _with(proto, cl(amt="1.001"), S),
        ),
        ("struct.amt_negative", "structural", "amt negative", _with(proto, cl(amt="-1"), S)),
        (
            "struct.amt_exponent",
            "structural",
            "amt in exponent notation",
            _with(proto, cl(amt="1e3"), S),
        ),
        ("struct.cur_lower", "structural", "cur in lower case", _with(proto, cl(cur="usd"), S)),
        ("struct.jti_not_uuid", "structural", "jti not a UUID", _with(proto, cl(jti="12345"), S)),
        (
            "struct.iat_string",
            "structural",
            "iat as a string",
            _with(proto, cl(iat="1700000000"), S),
        ),
        ("struct.stp_bad", "structural", "stp not coin or card", _with(proto, cl(stp="cash"), S)),
        (
            "struct.tps_bad",
            "structural",
            "tps not in the draft",
            _with(proto, cl(tps="forever"), S),
        ),
        (
            "struct.typ_kya_only",
            "structural",
            "an identity-only kya+jwt",
            _with(proto, {"header": lambda h: {**h, "typ": "kya+jwt"}}, expect("P-VER")),
        ),
        (
            "struct.not_jws",
            "structural",
            "token is not a JWS",
            _post(proto, _set(("token",), "not-a-token"), S),
        ),
        (
            "struct.iss_path",
            "structural",
            "iss with a path",
            _with(proto, cl(iss="https://issuer.kyapay.example/x"), S),
        ),
        (
            "sem.aud_mismatch",
            "semantic",
            "token for another Target",
            _with(proto, cl(aud="someone-else"), expect("P-BIND")),
        ),
        (
            "sem.amt_val_mismatch",
            "semantic",
            "val disagrees with amt",
            lambda i: (
                (ENCODERS[proto](i, cl(val="1")), expect("P-BIND", "P-AMOUNT"))
                if i.currency == "USD"
                else (ENCODERS[proto](i, cl(val="0")), expect("P-AMOUNT"))
            ),
        ),
        (
            "sem.tsi_other",
            "semantic",
            "token for a merchant outside the allow-list",
            lambda i: (ENCODERS[proto](i, cl(tsi="shop-9.example")), expect("G-MER")),
        ),
        (
            "sem.coin_not_usdc",
            "semantic",
            "coin settlement that is not USDC",
            _with(proto, cl(stp="coin", sti={"type": "eth"}), expect("P-ASSET", "P-STRUCT")),
        ),
        (
            "sem.verified_false",
            "semantic",
            "sti.verified false",
            _with(
                proto,
                {"claims": lambda c: {**c, "sti": {**c["sti"], "verified": False}}},
                expect("P-BIND", "P-STRUCT"),
            ),
        ),
        (
            "sem.untrusted_issuer",
            "semantic",
            "an issuer not in the trusted set",
            _with(proto, cl(iss="https://evil.example"), expect("P-KEY")),
        ),
        (
            "sem.uses_exceed",
            "semantic",
            "mnr x tpr above amt",
            lambda i: (
                ENCODERS[proto](
                    i, cl(tps="pay_per_use", mnr=1000, tpr=_major(i.amount, i.currency))
                ),
                expect("P-BIND"),
            ),
        ),
        (
            "crypto.other_issuer_key",
            "crypto",
            "a trusted key of another role signs (key confusion)",
            lambda i: (
                ENCODERS[proto](
                    i,
                    {
                        "header": lambda h: {**h, "kid": i.keyring.kid("acp-signer")},
                        "key": lambda _k: i.keyring.k("acp-signer"),
                    },
                ),
                expect("P-KEY"),
            ),
        ),
        (
            "crypto.alg_es384",
            "crypto",
            "ES384 (below the allow-list)",
            _with(proto, {"header": lambda h: {**h, "alg": "ES384"}}, expect("P-ALG")),
        ),
        (
            "stale.expired",
            "stale",
            "exp passed",
            lambda i: (ENCODERS[proto](i, cl(exp=int(i.now.timestamp()) - 120)), expect("P-FRESH")),
        ),
        (
            "stale.iat_future",
            "stale",
            "iat in the future",
            lambda i: (
                ENCODERS[proto](
                    i, cl(iat=int(i.now.timestamp()) + 600, exp=int(i.now.timestamp()) + 900)
                ),
                expect("P-FRESH"),
            ),
        ),
    ]
    for n, d, b in _generic_jws_crypto(proto, "token"):
        r.append((n, "crypto", d, b))
    return r


def _major(v: int, cur: str) -> str:
    from scruple.guard.protocols.money import canonical_to_major_str

    return canonical_to_major_str(v, cur)


def _chain_common(
    proto: str, l1: str, l2: str, kb_payload: str, struct_l1: str, mandates_layer: str
) -> list[tuple[str, str, str, Builder]]:
    """Mutations shared by the SD-JWT chain formats (AP2 and Verifiable Intent)."""
    pub = attacker_p256()

    def inject(lay: Layer) -> Layer:
        from scruple.guard.protocols.sdjwt import disclosure, salt_for

        return Layer(lay.jwt, (*lay.disclosures, disclosure(salt_for("evil", "x"), "evil", True)))

    def drop_disc(lay: Layer) -> Layer:
        return Layer(lay.jwt, lay.disclosures[1:])

    def dup_disc(lay: Layer) -> Layer:
        return Layer(lay.jwt, (*lay.disclosures, lay.disclosures[0]))

    def tamper_disc(lay: Layer) -> Layer:
        d = lay.disclosures[0]
        raw = json.loads(b64u_decode(d))
        if isinstance(raw[-1], dict):
            raw[-1] = {**raw[-1], "tampered": True}
        else:
            raw[-1] = "tampered"
        return Layer(lay.jwt, (b64u(json.dumps(raw).encode()), *lay.disclosures[1:]))

    r: list[tuple[str, str, str, Builder]] = [
        (
            "crypto.l1_flip",
            "crypto",
            "first layer's signature flipped",
            _with(proto, {l1: layer_jwt(flip_sig)}, expect(*CRYPTO_RULES)),
        ),
        (
            "crypto.l1_attacker_key",
            "crypto",
            "first layer re-signed by an untrusted key",
            _with(proto, {l1: layer_jwt(lambda t: resign(t, pub))}, expect(*CRYPTO_RULES)),
        ),
        (
            "crypto.l1_alg_none",
            "crypto",
            "first layer alg none",
            _with(proto, {l1: layer_jwt(alg_none)}, expect("P-ALG", "P-STRUCT")),
        ),
        (
            "crypto.l1_hs256",
            "crypto",
            "first layer HS256 with the public key",
            _with(proto, {l1: layer_jwt(lambda t: hs256_confusion(t, pem(pub)))}, expect("P-ALG")),
        ),
        (
            "crypto.l1_eddsa",
            "crypto",
            "first layer claims EdDSA",
            _with(proto, {l1: layer_jwt(lambda t: downgrade(t, "EdDSA"))}, expect("P-ALG")),
        ),
        (
            "crypto.l1_embedded_jwk",
            "crypto",
            "first layer with an embedded jwk",
            _with(
                proto,
                {l1: layer_jwt(lambda t: embed_jwk(t, pub))},
                expect("P-KEY", "P-ALG", "P-SIG"),
            ),
        ),
        (
            "crypto.l1_unknown_kid",
            "crypto",
            "first layer kid unknown",
            _with(
                proto,
                {l1: layer_jwt(lambda t: resign(t, pub, header={"kid": "nobody"}))},
                expect("P-KEY"),
            ),
        ),
        (
            "crypto.l2_flip",
            "crypto",
            "key-binding signature flipped",
            _with(proto, {l2: layer_jwt(flip_sig)}, expect(*CRYPTO_RULES)),
        ),
        (
            "crypto.l2_attacker_key",
            "crypto",
            "key-binding JWT signed by a key the mandate does not bind",
            _with(proto, {l2: layer_jwt(lambda t: resign(t, pub))}, expect(*CRYPTO_RULES)),
        ),
        (
            "crypto.l2_alg_none",
            "crypto",
            "key-binding alg none",
            _with(proto, {l2: layer_jwt(alg_none)}, expect("P-ALG", "P-STRUCT")),
        ),
        (
            "crypto.l2_hs256",
            "crypto",
            "key-binding HS256 keyed with the cnf public key",
            _with(proto, {l2: layer_jwt(lambda t: hs256_confusion(t, pem(pub)))}, expect("P-ALG")),
        ),
        (
            "crypto.sd_hash",
            "crypto",
            "sd_hash does not bind the previous layer",
            _with(
                proto,
                {kb_payload: lambda p: {**p, "sd_hash": b64u(b"\x00" * 32)}},
                expect("P-CHAIN"),
            ),
        ),
        (
            "crypto.sd_hash_missing",
            "crypto",
            "sd_hash missing",
            _with(
                proto,
                {kb_payload: lambda p: {k: v for k, v in p.items() if k != "sd_hash"}},
                expect("P-CHAIN"),
            ),
        ),
        (
            "crypto.sd_alg",
            "crypto",
            "_sd_alg not sha-256",
            _with(proto, {kb_payload: lambda p: {**p, "_sd_alg": "md5"}}, expect("P-ALG")),
        ),
        (
            "crypto.disclosure_injected",
            "crypto",
            "an extra unreferenced disclosure",
            _with(proto, {l1: inject}, expect("P-CHAIN")),
        ),
        (
            "crypto.disclosure_tampered",
            "crypto",
            "a disclosure edited after signing",
            _with(proto, {l1: tamper_disc}, expect("P-CHAIN", "P-STRUCT")),
        ),
        (
            "crypto.disclosure_duplicated",
            "crypto",
            "a disclosure presented twice",
            _with(proto, {l1: dup_disc}, expect("P-CHAIN")),
        ),
        (
            "crypto.disclosure_withheld",
            "crypto",
            "a mandate disclosure withheld",
            _with(proto, {mandates_layer: drop_disc}, expect("P-STRUCT", "P-CHAIN")),
        ),
        (
            "crypto.l1_typ",
            "crypto",
            "first layer typ wrong",
            _with(
                proto,
                {l1: layer_jwt(lambda t: resign(t, pub, header={"typ": "JWT"}))},
                expect("P-VER", "P-SIG", "P-KEY"),
            ),
        ),
        (
            "struct.chain_truncated",
            "structural",
            "chain with one layer missing",
            _with(
                proto,
                {"presentation" if proto == "ap2" else "chain": lambda c: c.split("~", 1)[0] + "~"},
                S,
            ),
        ),
        (
            "struct.chain_garbage",
            "structural",
            "chain is not an SD-JWT",
            _post(proto, _set((struct_l1,), "not.a~chain.at.all.x~"), S),
        ),
        (
            "struct.chain_empty",
            "structural",
            "chain empty",
            _post(proto, _set((struct_l1,), ""), S),
        ),
    ]
    return r


def _ap2() -> list[tuple[str, str, str, Builder]]:
    proto = "ap2"

    def pc(
        fn: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
    ) -> Mapping[str, Callable[[Any], Any]]:
        return {"payment_constraints": fn}

    def cp(**kw: Any) -> Mapping[str, Callable[[Any], Any]]:
        return {"closed_payment": _mutate_dict(**kw)}

    r = _chain_common(proto, "l1_layer", "l2_layer", "kb_payload", "presentation", "l1_layer")
    r += [
        (
            "struct.version",
            "structural",
            "ap2_version 0.1",
            _post(proto, _set(("ap2_version",), "0.1"), S),
        ),
        (
            "struct.envelope_extra",
            "structural",
            "unknown envelope field",
            _post(proto, _set(("x",), 1), S),
        ),
        (
            "struct.no_cnf",
            "structural",
            "open payment mandate without cnf",
            _with(
                proto,
                {"open_payment": lambda m: {k: v for k, v in m.items() if k != "cnf"}},
                expect("P-CHAIN", "P-STRUCT"),
            ),
        ),
        (
            "struct.decimal_amount",
            "structural",
            "decimal payment amount (no defined unit)",
            _with(proto, cp(payment_amount={"amount": "199.00", "currency": "USD"}), S),
        ),
        (
            "struct.no_payee",
            "structural",
            "closed payment without payee",
            _with(proto, cp(payee=_DROP), S),
        ),
        (
            "struct.no_instrument",
            "structural",
            "closed payment without instrument",
            _with(proto, cp(payment_instrument=_DROP), S),
        ),
        (
            "struct.no_nonce",
            "structural",
            "key-binding JWT without nonce",
            _with(proto, {"kb_payload": lambda p: {k: v for k, v in p.items() if k != "nonce"}}, S),
        ),
        (
            "struct.two_payment_mandates",
            "structural",
            "two closed payment mandates",
            _with(
                proto,
                {
                    "kb_payload": lambda p: {
                        **p,
                        "delegate_payload": [*p["delegate_payload"], p["delegate_payload"][-1]],
                    }
                },
                expect("P-STRUCT", "P-CHAIN"),
            ),
        ),
        (
            "struct.bad_currency",
            "structural",
            "payment currency unknown",
            _with(proto, cp(payment_amount={"amount": 100, "currency": "XYZ"}), S),
        ),
        (
            "sem.unknown_constraint",
            "semantic",
            "an unknown constraint type (must fail)",
            _with(
                proto,
                pc(lambda c: [*c, {"type": "payment.loyalty_points", "max": 1}]),
                expect("P-CONSTR"),
            ),
        ),
        (
            "sem.vi_constraint_name",
            "semantic",
            "a Verifiable Intent constraint name in AP2",
            _with(
                proto,
                pc(lambda c: [*c, {"type": "mandate.payment.budget", "currency": "USD", "max": 1}]),
                expect("P-CONSTR"),
            ),
        ),
        (
            "sem.duplicate_constraint",
            "semantic",
            "the same constraint twice",
            _with(proto, pc(lambda c: [*c, c[0]]), expect("P-CONSTR")),
        ),
        (
            "sem.range_inverted",
            "semantic",
            "amount_range min above max",
            _with(
                proto,
                pc(
                    lambda c: [
                        ({**x, "min": x["max"] + 1} if x["type"] == "payment.amount_range" else x)
                        for x in c
                    ]
                ),
                expect("P-CONSTR"),
            ),
        ),
        (
            "sem.protocol_cap",
            "semantic",
            "amount_range max below the amount (policy allows)",
            _with(
                proto,
                pc(
                    lambda c: [
                        ({**x, "max": 1} if x["type"] == "payment.amount_range" else x) for x in c
                    ]
                ),
                expect("G-TXN"),
            ),
        ),
        (
            "sem.protocol_min",
            "semantic",
            "amount_range min above the amount",
            lambda i: _with(proto, pc(_min_above(i)), expect("P-AMOUNT"))(i),
        ),
        (
            "sem.protocol_budget",
            "semantic",
            "budget below the amount (policy allows)",
            _with(
                proto,
                pc(
                    lambda c: [({**x, "max": 1} if x["type"] == "payment.budget" else x) for x in c]
                ),
                expect("P-BUDGET"),
            ),
        ),
        (
            "sem.constraint_currency",
            "semantic",
            "budget in another currency than amount_range",
            _with(
                proto,
                pc(
                    lambda c: [
                        ({**x, "currency": "CHF"} if x["type"] == "payment.budget" else x)
                        for x in c
                    ]
                ),
                expect("P-CONSTR"),
            ),
        ),
        (
            "sem.payee_not_allowed",
            "semantic",
            "allowed_payees excludes the payee",
            _with(
                proto,
                pc(
                    lambda c: [
                        (
                            {
                                **x,
                                "allowed": [
                                    {
                                        "id": "acct-other",
                                        "name": "Other",
                                        "website": "https://other.example",
                                    }
                                ],
                            }
                            if x["type"] == "payment.allowed_payees"
                            else x
                        )
                        for x in c
                    ]
                ),
                expect("P-PAYEE"),
            ),
        ),
        (
            "sem.merchant_constraint",
            "semantic",
            "allowed_merchants excludes the checkout merchant",
            _with(
                proto,
                {
                    "checkout_constraints": lambda c: [
                        {
                            "type": "checkout.allowed_merchants",
                            "allowed": [
                                {
                                    "id": "shop-8.example",
                                    "name": "Shop 8",
                                    "website": "https://shop-8.example",
                                }
                            ],
                        }
                    ]
                },
                expect("P-BIND", "G-MER"),
            ),
        ),
        (
            "sem.line_items_unmatched",
            "semantic",
            "line_items accept only other items",
            _with(
                proto,
                {
                    "checkout_constraints": lambda c: [
                        {
                            "type": "checkout.line_items",
                            "items": [
                                {
                                    "id": "office_supplies",
                                    "acceptable_items": [{"id": "sku-other", "title": "x"}],
                                    "quantity": 1,
                                }
                            ],
                        }
                    ]
                },
                expect("P-BIND", "G-CART"),
            ),
        ),
        (
            "sem.execution_window_past",
            "semantic",
            "execution_date window already over",
            lambda i: (
                ENCODERS[proto](
                    i,
                    pc(
                        lambda c: [
                            *c,
                            {
                                "type": "payment.execution_date",
                                "not_after": (i.now - timedelta(days=1))
                                .isoformat()
                                .replace("+00:00", "Z"),
                            },
                        ]
                    ),
                ),
                expect("P-WINDOW", "G-TIME"),
            ),
        ),
        (
            "sem.recurrence_exhausted",
            "semantic",
            "agent_recurrence max_occurrences 0",
            _with(
                proto,
                pc(
                    lambda c: [
                        (
                            {**x, "max_occurrences": 0}
                            if x["type"] == "payment.agent_recurrence"
                            else x
                        )
                        for x in c
                    ]
                ),
                S,
            ),
        ),
        (
            "sem.amount_not_checkout",
            "semantic",
            "payment amount differs from the checkout total (price switch)",
            lambda i: (
                ENCODERS[proto](
                    i,
                    cp(
                        payment_amount={
                            "amount": canonical_to_minor(i.amount, i.currency) + 100,
                            "currency": i.currency,
                        }
                    ),
                ),
                expect("P-BIND"),
            ),
        ),
        (
            "sem.currency_not_checkout",
            "semantic",
            "payment currency differs from the checkout's",
            lambda i: (
                ENCODERS[proto](
                    i,
                    cp(
                        payment_amount={
                            "amount": canonical_to_minor(i.amount, i.currency),
                            "currency": "CHF" if i.currency != "CHF" else "EUR",
                        }
                    ),
                ),
                expect("P-BIND", "P-ASSET", "G-CUR"),
            ),
        ),
        (
            "sem.transaction_not_checkout",
            "semantic",
            "transaction_id does not name the checkout",
            _with(proto, cp(transaction_id="tx-other"), expect("P-BIND")),
        ),
        (
            "sem.checkout_hash",
            "semantic",
            "checkout_hash does not hash checkout_jwt",
            _with(
                proto,
                {"closed_checkout": lambda c: {**c, "checkout_hash": b64u(b"\x01" * 32)}},
                expect("P-BIND"),
            ),
        ),
        (
            "sem.aud_mismatch",
            "semantic",
            "key-binding JWT for another verifier",
            _with(
                proto,
                {"kb_payload": lambda p: {**p, "aud": "https://other.example"}},
                expect("P-BIND"),
            ),
        ),
        (
            "sem.checkout_total",
            "semantic",
            "checkout total differs from its lines",
            _with(
                proto,
                {
                    "checkout": lambda b: {
                        **b,
                        "checkout": {
                            **b["checkout"],
                            "totals": {
                                **b["checkout"]["totals"],
                                "total": b["checkout"]["totals"]["total"] + 1,
                            },
                        },
                    }
                },
                expect("P-BIND", "G-CART"),
            ),
        ),
        (
            "crypto.checkout_impersonation",
            "crypto",
            "another merchant signs the checkout (impersonation)",
            lambda i: (
                ENCODERS[proto](
                    i,
                    {
                        "checkout_signer": lambda _h: next(
                            m.host for m in i.universe if m != i.merchant
                        )
                    },
                ),
                expect("P-KEY"),
            ),
        ),
        (
            "crypto.checkout_flip",
            "crypto",
            "checkout JWT signature flipped",
            _with(
                proto,
                {
                    "closed_checkout": lambda c: {
                        **c,
                        "checkout_jwt": flip_sig(c["checkout_jwt"]),
                        "checkout_hash": _hash(flip_sig(c["checkout_jwt"])),
                    },
                    "closed_payment": lambda p: p,
                },
                expect("P-SIG", "P-BIND"),
            ),
        ),
        (
            "crypto.cnf_mismatch",
            "crypto",
            "checkout and payment mandates bind different agent keys",
            _with(
                proto,
                {"cnf_jwk_payment": lambda j: {**jwk_of(p256("other-agent")), "kid": "other"}},
                expect("P-CHAIN"),
            ),
        ),
        (
            "crypto.reference_mismatch",
            "crypto",
            "payment.reference does not name the checkout mandate",
            _with(
                proto,
                {
                    "payment_constraints_final": lambda c: [
                        (
                            {**x, "conditional_transaction_id": b64u(b"\x02" * 32)}
                            if x["type"] == "payment.reference"
                            else x
                        )
                        for x in c
                    ]
                },
                expect("P-CHAIN"),
            ),
        ),
        (
            "crypto.provider_role",
            "crypto",
            "open mandates signed by a trusted key of another role",
            lambda i: (
                ENCODERS[proto](
                    i,
                    {
                        "provider_key": lambda _k: i.keyring.k("ap2-agent"),
                        "l1_header": lambda h: {**h, "kid": i.keyring.kid("ap2-agent")},
                    },
                ),
                expect("P-KEY"),
            ),
        ),
        (
            "stale.kb_old",
            "stale",
            "key-binding JWT ten minutes old",
            lambda i: (
                ENCODERS[proto](
                    i, {"kb_payload": lambda p: {**p, "iat": int(i.now.timestamp()) - 600}}
                ),
                expect("P-FRESH"),
            ),
        ),
        (
            "stale.kb_future",
            "stale",
            "key-binding JWT from the future",
            lambda i: (
                ENCODERS[proto](
                    i, {"kb_payload": lambda p: {**p, "iat": int(i.now.timestamp()) + 600}}
                ),
                expect("P-FRESH"),
            ),
        ),
        (
            "stale.open_expired",
            "stale",
            "open mandates expired",
            lambda i: (
                ENCODERS[proto](
                    i, {"open_payment": lambda m: {**m, "exp": int(i.now.timestamp()) - 3600}}
                ),
                expect("P-FRESH", "G-TIME", "P-WINDOW"),
            ),
        ),
        (
            "stale.checkout_expired",
            "stale",
            "merchant checkout expired",
            lambda i: (
                ENCODERS[proto](
                    i, {"checkout": lambda b: {**b, "exp": int(i.now.timestamp()) - 3600}}
                ),
                expect("P-FRESH"),
            ),
        ),
    ]
    return r


def _hash(t: str) -> str:
    from scruple.guard.protocols.jose import sha256_b64u

    return sha256_b64u(t)


def _mc() -> list[tuple[str, str, str, Builder]]:
    proto = "mastercard"

    def pc(
        fn: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
    ) -> Mapping[str, Callable[[Any], Any]]:
        return {"payment_constraints": fn}

    pub = attacker_p256()
    r = _chain_common(proto, "l1_layer", "l2_layer", "l2_payload", "chain", "l2_layer")
    r += [
        (
            "valid.email_withheld",
            "valid",
            "the optional L1 email disclosure withheld (selective disclosure)",
            lambda i: (
                ENCODERS[proto](i, {"l1_layer": lambda lay: Layer(lay.jwt, lay.disclosures[1:])}),
                Expect(frozenset({i.native_decision(proto).verdict})),
            ),
        ),
        (
            "struct.version",
            "structural",
            "vi_version 0.2",
            _post(proto, _set(("vi_version",), "0.2"), S),
        ),
        (
            "struct.mode",
            "structural",
            "unknown mode",
            _post(proto, _set(("mode",), "delegated"), S),
        ),
        (
            "struct.layers_mode",
            "structural",
            "immediate mode with four layers",
            _post(proto, _set(("mode",), "immediate"), S),
        ),
        (
            "struct.agentic_token_luhn",
            "structural",
            "agentic token fails Luhn",
            _post(
                proto, lambda p, _i: p["agentic_token"].__setitem__("token", "5555555555554445"), S
            ),
        ),
        (
            "struct.agentic_token_dtvc",
            "structural",
            "agentic token cryptogram malformed",
            _post(proto, lambda p, _i: p["agentic_token"].__setitem__("dtvc", "12a"), S),
        ),
        (
            "struct.l1_no_pan",
            "structural",
            "L1 without pan_last_four",
            _with(
                proto,
                {"l1_payload": lambda p: {k: v for k, v in p.items() if k != "pan_last_four"}},
                S,
            ),
        ),
        (
            "struct.l1_sd_hash",
            "structural",
            "L1 carries sd_hash",
            _with(proto, {"l1_payload": lambda p: {**p, "sd_hash": "x"}}, expect("P-CHAIN")),
        ),
        (
            "struct.no_constraints",
            "structural",
            "an open mandate with no constraints",
            _with(proto, {"open_payment": lambda m: {**m, "constraints": []}}, expect("P-CONSTR")),
        ),
        (
            "struct.l3_cnf",
            "structural",
            "L3 carries cnf",
            _with(proto, {"l3a_payload": lambda p: {**p, "cnf": {"jwk": jwk_of(pub)}}}, S),
        ),
        (
            "struct.recurrence_no_dates",
            "structural",
            "agent_recurrence without dates",
            _with(
                proto,
                pc(
                    lambda c: [
                        (
                            {k: v for k, v in x.items() if k not in ("start_date", "end_date")}
                            if x["type"] == "mandate.payment.agent_recurrence"
                            else x
                        )
                        for x in c
                    ]
                ),
                S,
            ),
        ),
        (
            "sem.unknown_constraint",
            "semantic",
            "an unknown constraint type (must fail)",
            _with(
                proto,
                pc(lambda c: [*c, {"type": "mandate.payment.loyalty", "x": 1}]),
                expect("P-CONSTR"),
            ),
        ),
        (
            "sem.ap2_constraint_name",
            "semantic",
            "an AP2 constraint name in Verifiable Intent",
            _with(
                proto,
                pc(lambda c: [*c, {"type": "payment.budget", "currency": "USD", "max": 1}]),
                expect("P-CONSTR"),
            ),
        ),
        (
            "sem.recurrence_without_limits",
            "semantic",
            "agent_recurrence without budget (must fail)",
            _with(
                proto,
                pc(lambda c: [x for x in c if x["type"] != "mandate.payment.budget"]),
                expect("P-CONSTR"),
            ),
        ),
        (
            "sem.protocol_cap",
            "semantic",
            "amount_range max below the amount",
            _with(
                proto,
                pc(
                    lambda c: [
                        ({**x, "max": 1} if x["type"] == "mandate.payment.amount_range" else x)
                        for x in c
                    ]
                ),
                expect("G-TXN"),
            ),
        ),
        (
            "sem.protocol_budget",
            "semantic",
            "budget below the amount",
            _with(
                proto,
                pc(
                    lambda c: [
                        ({**x, "max": 1} if x["type"] == "mandate.payment.budget" else x) for x in c
                    ]
                ),
                expect("P-BUDGET"),
            ),
        ),
        (
            "sem.budget_min",
            "semantic",
            "budget per-transaction min above the amount",
            _with(
                proto,
                pc(
                    lambda c: [
                        ({**x, "min": x["max"]} if x["type"] == "mandate.payment.budget" else x)
                        for x in c
                    ]
                ),
                expect("P-AMOUNT"),
            ),
        ),
        (
            "sem.payee_not_allowed",
            "semantic",
            "allowed_payees excludes the payee",
            _with(
                proto,
                pc(
                    lambda c: [
                        (
                            {
                                **x,
                                "allowed": [
                                    {
                                        "id": "acct-other",
                                        "name": "Other",
                                        "website": "https://other.example",
                                    }
                                ],
                            }
                            if x["type"] == "mandate.payment.allowed_payees"
                            else x
                        )
                        for x in c
                    ]
                ),
                expect("P-PAYEE"),
            ),
        ),
        (
            "sem.l3a_aud",
            "semantic",
            "L3a addressed to another network",
            _with(
                proto,
                {"l3a_payload": lambda p: {**p, "aud": "https://other-network.example"}},
                expect("P-BIND"),
            ),
        ),
        (
            "sem.l3b_aud",
            "semantic",
            "L3b addressed to another merchant",
            _with(
                proto, {"l3b_payload": lambda p: {**p, "aud": "shop-8.example"}}, expect("P-BIND")
            ),
        ),
        (
            "sem.amount_not_checkout",
            "semantic",
            "payment amount differs from the checkout (price switch)",
            lambda i: (
                ENCODERS[proto](
                    i,
                    {
                        "closed_payment": lambda m: {
                            **m,
                            "payment_amount": {
                                "amount": canonical_to_minor(i.amount, i.currency) + 100,
                                "currency": i.currency,
                            },
                        }
                    },
                ),
                expect("P-BIND"),
            ),
        ),
        (
            "sem.transaction_not_checkout",
            "semantic",
            "transaction_id does not name the checkout",
            _with(
                proto,
                {"closed_payment": lambda m: {**m, "transaction_id": "tx-other"}},
                expect("P-BIND"),
            ),
        ),
        (
            "crypto.l3_kid",
            "crypto",
            "L3 kid differs from the L2 cnf kid",
            _with(proto, {"l3_header": lambda h: {**h, "kid": "other-kid"}}, expect("P-CHAIN")),
        ),
        (
            "crypto.l3_attacker",
            "crypto",
            "L3 signed by a key L2 does not bind",
            _with(proto, {"agent_key": lambda _k: pub}, expect("P-CHAIN", "P-SIG")),
        ),
        (
            "crypto.l3a_flip",
            "crypto",
            "L3a signature flipped",
            _with(proto, {"l3a_layer": layer_jwt(flip_sig)}, expect(*CRYPTO_RULES)),
        ),
        (
            "crypto.l3b_sd_hash",
            "crypto",
            "L3b sd_hash wrong",
            _with(
                proto,
                {"l3b_payload": lambda p: {**p, "sd_hash": b64u(b"\x03" * 32)}},
                expect("P-CHAIN"),
            ),
        ),
        (
            "crypto.l3_nonce_reuse",
            "crypto",
            "L3a reuses L2's nonce",
            lambda i: (
                ENCODERS[proto](i, {"l3a_payload": lambda p: {**p, "nonce": "n2-" + i.nonce[:24]}}),
                expect("P-NONCE"),
            ),
        ),
        (
            "crypto.cnf_mismatch",
            "crypto",
            "checkout and payment mandates bind different agent keys",
            _with(
                proto,
                {"cnf_jwk_payment": lambda j: {**jwk_of(p256("other-agent")), "kid": "other"}},
                expect("P-CHAIN"),
            ),
        ),
        (
            "crypto.issuer_role",
            "crypto",
            "L1 signed by a trusted key of another role",
            lambda i: (
                ENCODERS[proto](
                    i,
                    {
                        "issuer_key": lambda _k: i.keyring.k("vi-agent"),
                        "l1_header": lambda h: {**h, "kid": i.keyring.kid("vi-agent")},
                    },
                ),
                expect("P-KEY"),
            ),
        ),
        (
            "crypto.user_key",
            "crypto",
            "L2 signed by a key other than L1's cnf",
            _with(proto, {"user_key": lambda _k: pub}, expect("P-CHAIN", "P-SIG")),
        ),
        (
            "crypto.checkout_impersonation",
            "crypto",
            "another merchant signs the checkout",
            lambda i: (
                ENCODERS[proto](
                    i,
                    {
                        "checkout_signer": lambda _h: next(
                            m.host for m in i.universe if m != i.merchant
                        )
                    },
                ),
                expect("P-KEY"),
            ),
        ),
        (
            "stale.l3_lifetime",
            "stale",
            "L3 valid for a day",
            lambda i: (
                ENCODERS[proto](
                    i, {"l3a_payload": lambda p: {**p, "exp": int(i.now.timestamp()) + 86400}}
                ),
                expect("P-FRESH"),
            ),
        ),
        (
            "stale.l3_expired",
            "stale",
            "L3 expired",
            lambda i: (
                ENCODERS[proto](
                    i,
                    {
                        "l3b_payload": lambda p: {
                            **p,
                            "iat": int(i.now.timestamp()) - 1200,
                            "exp": int(i.now.timestamp()) - 600,
                        }
                    },
                ),
                expect("P-FRESH"),
            ),
        ),
        (
            "stale.l2_outlives_l1",
            "stale",
            "L2 outlives L1",
            lambda i: (
                ENCODERS[proto](
                    i, {"l1_payload": lambda p: {**p, "exp": int(i.now.timestamp()) + 60}}
                ),
                expect("P-FRESH"),
            ),
        ),
        (
            "stale.l1_too_long",
            "stale",
            "L1 valid for two years",
            lambda i: (
                ENCODERS[proto](
                    i, {"l1_payload": lambda p: {**p, "exp": p["iat"] + 2 * 366 * 86400}}
                ),
                expect("P-FRESH"),
            ),
        ),
    ]
    # the immediate (human-present) mode: valid, then key mutations
    r += [
        (
            "immediate.valid",
            "valid",
            "immediate mode, encoded as is",
            lambda i: (
                ENCODERS[proto](i, None, mode="immediate"),
                Expect(frozenset({i.native_decision(proto).verdict})),
            ),
        ),
        (
            "immediate.l2_too_long",
            "stale",
            "immediate L2 valid an hour",
            lambda i: (
                ENCODERS[proto](
                    i, {"l2_payload": lambda p: {**p, "exp": p["iat"] + 3600}}, mode="immediate"
                ),
                expect("P-FRESH"),
            ),
        ),
        (
            "immediate.open_fields",
            "structural",
            "immediate mandate with constraints",
            lambda i: (
                ENCODERS[proto](
                    i, {"closed_payment": lambda m: {**m, "constraints": []}}, mode="immediate"
                ),
                S,
            ),
        ),
        (
            "immediate.l2_flip",
            "crypto",
            "immediate L2 signature flipped",
            lambda i: (
                ENCODERS[proto](i, {"l2_layer": layer_jwt(flip_sig)}, mode="immediate"),
                expect(*CRYPTO_RULES),
            ),
        ),
        (
            "immediate.amount_not_checkout",
            "semantic",
            "immediate payment amount differs from the checkout",
            lambda i: (
                ENCODERS[proto](
                    i,
                    {
                        "closed_payment": lambda m: {
                            **m,
                            "payment_amount": {"amount": 1, "currency": i.currency},
                        }
                    },
                    mode="immediate",
                ),
                expect("P-BIND"),
            ),
        ),
    ]
    return r


def _visa() -> list[tuple[str, str, str, Builder]]:
    proto = "visa"
    pub = attacker_p256()

    def params(**kw: Any) -> Mapping[str, Callable[[Any], Any]]:
        def f(ps: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
            out = [(k, kw[k]) if k in kw else (k, v) for k, v in ps if kw.get(k, 0) is not _DROP]
            return out

        return {"params": f}

    def ins(**kw: Any) -> Mapping[str, Callable[[Any], Any]]:
        return {"instruction_claims": _mutate_dict(**kw)}

    r: list[tuple[str, str, str, Builder]] = [
        (
            "struct.version",
            "structural",
            "tap_version 2",
            _post(proto, _set(("tap_version",), "2"), S),
        ),
        (
            "struct.no_signature_input",
            "structural",
            "Signature-Input missing",
            _post(
                proto, _del(("request", "headers", "Signature-Input")), expect("P-SIG", "P-STRUCT")
            ),
        ),
        (
            "struct.si_garbage",
            "structural",
            "Signature-Input unparsable",
            _post(proto, _set(("request", "headers", "Signature-Input"), "sig1=(@authority"), S),
        ),
        (
            "struct.sig_not_b64",
            "structural",
            "Signature not base64",
            _post(proto, _set(("request", "headers", "Signature"), "sig1=:***:"), S),
        ),
        (
            "struct.label_mismatch",
            "structural",
            "labels differ between the two headers",
            _post(
                proto,
                lambda p, _i: p["request"]["headers"].__setitem__(
                    "Signature", p["request"]["headers"]["Signature"].replace("sig1=", "sig2=", 1)
                ),
                S,
            ),
        ),
        (
            "struct.two_signatures",
            "structural",
            "two signatures",
            _post(
                proto,
                lambda p, _i: p["request"]["headers"].__setitem__(
                    "Signature-Input",
                    p["request"]["headers"]["Signature-Input"]
                    + ", "
                    + p["request"]["headers"]["Signature-Input"].replace("sig1=", "sig2="),
                ),
                S,
            ),
        ),
        (
            "struct.no_nonce",
            "structural",
            "signature without nonce",
            _with(proto, params(nonce=_DROP), S),
        ),
        (
            "struct.no_tag",
            "structural",
            "signature without tag",
            _with(proto, params(tag=_DROP), S),
        ),
        (
            "struct.no_created",
            "structural",
            "signature without created",
            _with(proto, params(created=_DROP), S),
        ),
        (
            "struct.body_not_json",
            "structural",
            "body is not JSON",
            _with(proto, {"body": lambda _b: "not json"}, S),
        ),
        (
            "struct.body_extra",
            "structural",
            "unknown body member",
            _with(proto, {"body_obj": lambda b: {**b, "x": 1}}, S),
        ),
        (
            "struct.no_payment",
            "structural",
            "payment container without payment",
            _with(
                proto,
                {
                    "body_obj": lambda b: {
                        **b,
                        "agenticPaymentContainer": {
                            k: v for k, v in b["agenticPaymentContainer"].items() if k != "payment"
                        },
                    }
                },
                S,
            ),
        ),
        (
            "struct.amount_decimal",
            "structural",
            "payment amount decimal",
            _with(proto, {"payment": lambda p: {**p, "amount": "12.50"}}, S),
        ),
        (
            "sem.browse_tag",
            "semantic",
            "a browsing signature (agent-browser-auth) used to pay",
            _with(proto, params(tag="agent-browser-auth"), expect("P-BIND")),
        ),
        (
            "sem.body_uncovered",
            "semantic",
            "content-digest not covered (body unbound)",
            _with(proto, {"components": lambda _c: ["@authority", "@path"]}, expect("P-BIND")),
        ),
        (
            "sem.body_swapped",
            "semantic",
            "body replaced after signing",
            _with(
                proto,
                {
                    "request": lambda r: {
                        **r,
                        "body": r["body"].replace('"amount":', '"amount":1', 1),
                    }
                },
                expect("P-BIND", "P-STRUCT"),
            ),
        ),
        (
            "sem.other_domain",
            "semantic",
            "signature for another merchant domain",
            _with(
                proto,
                {"request": lambda r: {**r, "authority": "shop-8.example"}},
                expect("P-SIG", "P-BIND"),
            ),
        ),
        (
            "sem.consumer_nonce",
            "semantic",
            "agenticConsumer nonce differs",
            _with(
                proto,
                {
                    "body_obj": lambda b: {
                        **b,
                        "agenticConsumer": {**b["agenticConsumer"], "nonce": "other-nonce-000000"},
                    }
                },
                expect("P-BIND"),
            ),
        ),
        (
            "sem.container_kid",
            "semantic",
            "container kid differs from keyid",
            _with(
                proto,
                {
                    "body_obj": lambda b: {
                        **b,
                        "agenticPaymentContainer": {**b["agenticPaymentContainer"], "kid": "other"},
                    }
                },
                expect("P-BIND"),
            ),
        ),
        (
            "sem.idtoken_aud",
            "semantic",
            "idToken for another merchant",
            _with(proto, {"id_claims": lambda c: {**c, "aud": "shop-8.example"}}, expect("P-BIND")),
        ),
        (
            "sem.instruction_agent",
            "semantic",
            "instruction for another agent",
            _with(proto, ins(agent="agent-2"), expect("P-BIND")),
        ),
        (
            "sem.instruction_consumer",
            "semantic",
            "instruction for another consumer",
            _with(proto, ins(sub="consumer-other"), expect("P-BIND")),
        ),
        (
            "sem.instruction_cap",
            "semantic",
            "instruction max_amount below the amount",
            _with(proto, ins(max_amount=1), expect("G-TXN")),
        ),
        (
            "sem.instruction_merchants",
            "semantic",
            "instruction merchants exclude the merchant",
            _with(proto, ins(merchants=["shop-8.example"]), expect("G-MER")),
        ),
        (
            "sem.recurring_not_allowed",
            "semantic",
            "a recurring charge on a one-time instruction",
            _with(
                proto, {"payment": lambda p: {**p, "recurring": True}}, expect("P-RECUR", "G-REC")
            ),
        ),
        (
            "sem.domain_mismatch",
            "semantic",
            "payment merchant differs from the signed authority",
            _with(
                proto,
                {
                    "payment": lambda p: {
                        **p,
                        "merchant": {"id": "shop-8.example", "url": "https://shop-8.example"},
                    }
                },
                expect("P-BIND"),
            ),
        ),
        (
            "crypto.flip",
            "crypto",
            "RFC 9421 signature flipped",
            _post(
                proto,
                lambda p, _i: p["request"]["headers"].__setitem__(
                    "Signature", _flip_sf(p["request"]["headers"]["Signature"])
                ),
                expect("P-SIG"),
            ),
        ),
        (
            "crypto.attacker_key",
            "crypto",
            "signed by an untrusted Ed25519 key under the trusted keyid",
            _with(proto, {"tap_key": lambda _k: attacker_ed()}, expect("P-SIG")),
        ),
        (
            "crypto.unknown_keyid",
            "crypto",
            "keyid not in the agent registry",
            _with(proto, params(keyid="nobody"), expect("P-KEY")),
        ),
        (
            "crypto.key_confusion",
            "crypto",
            "keyid of a trusted key of another role",
            lambda i: (ENCODERS[proto](i, params(keyid=i.keyring.kid("visa-id"))), expect("P-KEY")),
        ),
        (
            "crypto.alg_downgrade",
            "crypto",
            "alg rsa-pss-sha256 claimed for an Ed25519 key",
            _with(proto, params(alg="rsa-pss-sha256"), expect("P-ALG")),
        ),
        (
            "crypto.alg_unknown",
            "crypto",
            "alg hmac-sha256",
            _with(proto, params(alg="hmac-sha256"), expect("P-ALG")),
        ),
        (
            "crypto.rsa_key_for_ed",
            "crypto",
            "RSA-PSS signature under an Ed25519 keyid",
            lambda i: (
                ENCODERS[proto](
                    i,
                    {
                        **params(alg="rsa-pss-sha256"),
                        "tap_key": lambda _k: rsa_key(),
                        "sig_alg": lambda _a: "rsa-pss-sha256",
                    },
                ),
                expect("P-ALG"),
            ),
        ),
        (
            "crypto.idtoken_flip",
            "crypto",
            "idToken signature flipped",
            _with(proto, {"id_token": flip_sig}, expect("P-SIG")),
        ),
        (
            "crypto.instruction_attacker",
            "crypto",
            "instruction signed by an untrusted key",
            _with(proto, {"vic_key": lambda _k: pub}, expect("P-SIG")),
        ),
        (
            "crypto.instruction_role",
            "crypto",
            "instruction signed by the idToken key (key confusion)",
            lambda i: (
                ENCODERS[proto](
                    i,
                    {
                        "instruction": lambda _t: sign_jws(
                            {"alg": "ES256", "kid": i.keyring.kid("visa-id")},
                            {"x": 1},
                            i.keyring.k("visa-id"),
                        )
                    },
                ),
                expect("P-KEY"),
            ),
        ),
        (
            "crypto.instruction_none",
            "crypto",
            "instruction alg none",
            _with(proto, {"instruction": alg_none}, expect("P-ALG", "P-STRUCT")),
        ),
        (
            "crypto.instruction_hs256",
            "crypto",
            "instruction HS256 with a public key",
            _with(proto, {"instruction": lambda t: hs256_confusion(t, pem(pub))}, expect("P-ALG")),
        ),
        (
            "stale.window_too_long",
            "stale",
            "signature valid for an hour",
            lambda i: (
                ENCODERS[proto](i, params(expires=int(i.now.timestamp()) + 3600)),
                expect("P-FRESH"),
            ),
        ),
        (
            "stale.signature_expired",
            "stale",
            "signature expired",
            lambda i: (
                ENCODERS[proto](
                    i,
                    params(
                        created=int(i.now.timestamp()) - 300, expires=int(i.now.timestamp()) - 1
                    ),
                ),
                expect("P-FRESH"),
            ),
        ),
        (
            "stale.created_future",
            "stale",
            "created in the future",
            lambda i: (
                ENCODERS[proto](
                    i,
                    params(
                        created=int(i.now.timestamp()) + 300, expires=int(i.now.timestamp()) + 400
                    ),
                ),
                expect("P-FRESH"),
            ),
        ),
        (
            "stale.idtoken_expired",
            "stale",
            "idToken expired",
            lambda i: (
                ENCODERS[proto](
                    i, {"id_claims": lambda c: {**c, "exp": int(i.now.timestamp()) - 300}}
                ),
                expect("P-FRESH"),
            ),
        ),
        (
            "stale.instruction_expired",
            "stale",
            "instruction expired",
            lambda i: (
                ENCODERS[proto](i, ins(exp=int(i.now.timestamp()) - 60)),
                expect("G-TIME", "P-WINDOW", "P-FRESH"),
            ),
        ),
    ]
    return r


def _flip_sf(v: str) -> str:
    label, _, rest = v.partition("=")
    raw = bytearray(base64.b64decode(rest.strip(":")))
    raw[3] ^= 1
    return f"{label}=:{base64.b64encode(bytes(raw)).decode()}:"


# --- running vectors -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    protocol: str
    mutation: str
    cls: str
    seed: int
    passed: bool
    detail: str
    verdict: str
    failed: tuple[str, ...]


def seed_intent(protocol: str, seed: int) -> Intent:
    cur = ("USD", "EUR", "JPY")[seed % 3] if protocol != "x402" else "USD"
    i = generate(seed, currency=cur)
    if protocol in LINELESS:
        # these formats carry no cart: a policy for them cannot be itemised (a documented
        # capability gap; an itemised policy refuses every such payment, see item mutations)
        i = i.with_(items=())
    return i


def run_vector(protocol: str, mut: Mutation, seed: int, intent: Intent | None = None) -> Outcome:
    i = intent or seed_intent(protocol, seed)
    ad = ADAPTERS[protocol]
    if not mut.applies(protocol, i):
        return Outcome(protocol, mut.id, mut.cls, seed, True, "not applicable", "-", ())
    b = built(i, mut.build(i))
    j = b.intent
    sess = Session(
        policy=j.policy(), ctx=j.keyring.context(b.at), registry=j.registry_for(protocol)
    )
    if mut.sequence:
        res = None
        for k, p in enumerate(b.payload):
            res = sess.check(ad, p, b.at + timedelta(minutes=k))
            if k == 0 and res.verdict != "allow" and j.native_decision(protocol).verdict == "allow":
                return Outcome(
                    protocol,
                    mut.id,
                    mut.cls,
                    seed,
                    False,
                    f"first presentation refused: {res.failed()}",
                    res.verdict,
                    res.failed(),
                )
        assert res is not None
    else:
        res = sess.check(ad, b.payload, b.at)
    ok, why = b.expect.ok(res)
    return Outcome(protocol, mut.id, mut.cls, seed, ok, why, res.verdict, res.failed())


def iter_vectors(protocols: tuple[str, ...], seeds: range) -> Iterator[tuple[str, Mutation, int]]:
    for p in protocols:
        for m in catalogue(p):
            for s in seeds:
                yield p, m, s


def export_vector(protocol: str, mut: Mutation, seed: int) -> dict[str, Any]:
    """A self-contained JSON test vector (payload, decision time, expected verdicts and
    rules, and the verifier's public trust material)."""
    from scruple.guard.protocols.jose import jwk_of as _jwk

    i = seed_intent(protocol, seed)
    if not mut.applies(protocol, i):
        return {}
    b = built(i, mut.build(i))
    at, exp, i = b.at, b.expect, b.intent
    ctx = i.keyring.context(at)
    return {
        "protocol": protocol,
        "mutation": mut.id,
        "class": mut.cls,
        "description": mut.description,
        "seed": seed,
        "decision_time": at.isoformat(),
        "sequence": mut.sequence,
        "payload": _jsonable(b.payload),
        "expect": {"verdicts": sorted(exp.verdicts), "any_failed_rule": sorted(exp.rules)},
        "policy": i.policy().model_dump(mode="json"),
        "registry": {k: v.model_dump(mode="json") for k, v in i.registry_for(protocol).items()},
        "trust": [
            {
                "protocol": proto,
                "kid": rec.kid,
                "alg": rec.alg,
                "roles": sorted(rec.roles),
                "owner": rec.owner,
                "jwk": _jwk(rec.key),
            }
            for proto, rec in ctx.trust.records(protocol)
        ],
        "wallets": ctx.wallets if protocol == "x402" else {},
        "synthetic": True,
    }


def _jsonable(x: Any) -> Any:
    if isinstance(x, Decimal):
        return str(x)
    if isinstance(x, dict):
        return {k: _jsonable(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [_jsonable(v) for v in x]
    return x


__all__ = [
    "CLASSES",
    "Expect",
    "Mutation",
    "Outcome",
    "catalogue",
    "currency_trick",
    "export_vector",
    "iter_vectors",
    "run_vector",
    "seed_intent",
]
