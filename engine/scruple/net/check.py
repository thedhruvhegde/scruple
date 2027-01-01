"""What a payment provider runs before it accepts an agent's payment, without calling us.

    answer = check(receipt, intent, payment, jwks, now=now, used=seen_before)
    if not answer.ok: refuse(answer.reasons)

The payer's agent sends the receipt and the intent. The provider builds `payment` from what
it is really about to do, and never from what it was sent. `jwks` is the service's
`/.well-known/jwks.json`, kept by the provider; fetch it again when a key is unknown.

`verify_proof` and `verify_consistency` do the same for the transparency log.

`check` shows that the service approved exactly this payment a short while ago. It cannot show
that the mandate was not revoked since, or that the payer's records were right."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from scruple.pay import Intent, digest, money, verify
from scruple.pay.decide import places
from scruple.pay.log import HEAD_SCHEMA, check_consistency, check_inclusion, leaf_hash
from scruple.pay.receipt import SCHEMA

BAD = (KeyError, TypeError, ValueError, AttributeError, RecursionError)


@dataclass(frozen=True, slots=True)
class Payment:
    """The payment about to be made. `payer` is the tenant whose money it is: without it, one
    company's receipt would cover another company's payment."""

    payer: str
    amount_minor: int
    currency: str
    payee: str
    account: str | None
    rail: str
    scale: int | None = None  # decimals in the amount, as in `Intent.scale`


@dataclass(frozen=True, slots=True)
class Check:
    """`key` names the payment, not the receipt: a payment decided twice has two receipts
    and one key. Store it, and refuse it the second time."""

    ok: bool
    reasons: tuple[str, ...]
    digest: str = ""
    key: str = ""
    reuse_checked: bool = False


def check(
    receipt: Mapping[str, Any],
    intent: Intent,
    payment: Payment,
    jwks: Mapping[str, Any],
    *,
    now: int,
    skew_ms: int = 30_000,
    used: Callable[[str], bool] | None = None,
) -> Check:
    """Whether this receipt covers exactly this payment, now. `used(key)` is called last, and
    only if all else is well, so it may claim the key and say whether it was already taken."""
    jwk = _signed_by(receipt, jwks)
    if isinstance(jwk, str):
        return Check(False, (jwk,))
    body, name = receipt["body"], digest(receipt["body"])
    if body.get("schema") != SCHEMA:
        return Check(False, ("This is not a receipt for a decision",), name)
    d, retired = body["decision"], jwk.get("retired_at")
    key = digest([body["tenant"], intent.id])
    wrong = [
        text
        for bad, text in (
            (d["verdict"] != "approve", f"The decision was {d['verdict']}, not approve"),
            (body["mode"] != "enforce", "The decision was only watched, not enforced"),
            (now >= d["expires_at"] + skew_ms, "The receipt has expired"),
            (d["decided_at"] > now + skew_ms, "The receipt is dated in the future"),
            (retired is not None and d["decided_at"] > retired + skew_ms,
             "The receipt is dated after its signing key was retired"),
            (digest(intent.bound()) != d["intent_digest"], "The receipt is for a different intent"),
            *_compare(body["tenant"], intent, payment),
        )
        if bad
    ]  # fmt: skip
    asked = used is not None and not wrong
    if asked and used is not None and used(key):
        wrong.append("This payment was already made with a receipt")
    return Check(not wrong, tuple(wrong), name, key, asked)


def _compare(tenant: str, i: Intent, p: Payment) -> list[tuple[bool, str]]:
    asked, approved = ((x.amount_minor, x.currency, places(x.currency, x.scale)) for x in (p, i))
    return [
        (p.payer != tenant, f"The receipt belongs to {tenant}, not {p.payer}"),
        (asked != approved, f"The payment is {money(*asked)}; {money(*approved)} was approved"),
        (p.payee != i.payee, f"The payment is to {p.payee}; {i.payee} was approved"),
        (p.account != i.account, "The payment goes to an account that was not approved"),
        (p.rail != i.rail, f"The payment is by {p.rail}; {i.rail} was approved"),
    ]


def _signed_by(receipt: Mapping[str, Any], jwks: Mapping[str, Any]) -> Mapping[str, Any] | str:
    """The key that signed this receipt, or what is wrong."""
    try:
        jwk: Mapping[str, Any] | None = next(
            (k for k in jwks["keys"] if k["kid"] == receipt["kid"]), None
        )
        if jwk is None:
            return "The signing key is unknown. Fetch the public keys again, once"
        if verify(receipt, jwk["x"]):
            return jwk
    except BAD:
        return "This is not a receipt"
    return "The signature is wrong, so the receipt was changed or is not ours"


def verify_proof(proof: Mapping[str, Any], jwks: Mapping[str, Any]) -> bool:
    """Whether the receipt with this digest is in the log whose signed head is in the proof."""
    try:
        head = _head(proof["head"], jwks)
        path = [bytes.fromhex(h) for h in proof["path"]]
        return head["size"] == proof["size"] and check_inclusion(
            leaf(proof["digest"]), proof["index"], head["size"], path, bytes.fromhex(head["root"])
        )
    except BAD:
        return False


def verify_consistency(
    old: Mapping[str, Any], proof: Mapping[str, Any], jwks: Mapping[str, Any]
) -> bool:
    """Whether the log in `proof` still starts with everything under `old`, a head you kept."""
    try:
        was, now = _head(old, jwks), _head(proof["head"], jwks)
        roots = bytes.fromhex(was["root"]), bytes.fromhex(now["root"])
        path = [bytes.fromhex(h) for h in proof["path"]]
        return was["log"] == now["log"] and check_consistency(
            was["size"], now["size"], *roots, path
        )
    except BAD:
        return False


def leaf(digest: str) -> bytes:
    return leaf_hash(bytes.fromhex(digest))


def _head(signed: Mapping[str, Any], jwks: Mapping[str, Any]) -> Mapping[str, Any]:
    body: Mapping[str, Any] = signed["body"]
    if isinstance(_signed_by(signed, jwks), str) or body["schema"] != HEAD_SCHEMA:
        raise ValueError("not a signed log head")
    return body
