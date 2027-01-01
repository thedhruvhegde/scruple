"""Our receipt, carried back in the shape the other side expects.

Anything sent to the other side says which facts a payment failed on and never why: the
reasons would tell a seller the payer's limits. `CONCLUDES` says what each shape does and does
not show. None of these formats has been tried against a live counterparty."""

from __future__ import annotations

import base64
import html as _html
import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ec import (
    ECDSA,
    SECP256R1,
    EllipticCurvePrivateKey,
    EllipticCurvePublicNumbers,
)
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)
from cryptography.hazmat.primitives.hashes import SHA256, Hash
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from ..pay import Intent, Receipt, Result, canonical, digest, money
from ..pay.client import PROBLEMS
from ..pay.decide import places
from .model import ConnectError
from .wire import load, screen

Key = Ed25519PrivateKey | EllipticCurvePrivateKey  # EdDSA, or ES256 on P-256
TYPE = "scrumple-receipt+jwt"
SIGNAL = "com.scrumple.receipt"
SKEW_S = 60  # how far ahead another machine's clock may run

CONCLUDES: Mapping[str, tuple[str, str]] = {
    "jws": (
        "The holder of this key made this decision about a payment of this amount to this "
        "payee, for you, and it has not expired.",
        "That the money moved, that the key belongs to who it says, or who bears a loss.",
    ),
    "ucp": (
        "The same as the signed token, in the slot UCP gives to third-party signals.",
        "That UCP or the seller accepts it. UCP does not define a correctness signal.",
    ),
    "ap2": (
        "The issuer reports that the payment for this closed mandate succeeded, failed or "
        "was refused.",
        "That the mandate was valid or that it was the right purchase. Our error codes are our "
        "own.",
    ),
    "x402": (
        "Two requests with this id are the same payment, so the second must not be charged.",
        "That anyone checked or approved it. It is a name, and it is not signed.",
    ),
    "mpp": (
        "The sender says the payment succeeded, and gives the rail's reference for it.",
        "Anything the sender could have made up. The header is not signed and does not hold the "
        "amount. Look the reference up.",
    ),
    "html": (
        "What was decided and on what grounds, in words, with the signed receipt inside it.",
        "That the money moved, that the payee delivered, who bears a loss, or that the page is "
        "genuine. This page has not checked the signature. Check the receipt inside it with the "
        "public key.",
    ),
}


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(s: object) -> bytes:
    try:
        raw = base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)) if isinstance(s, str) else b""
    except ValueError:
        raw = b""
    if not raw or _b64(raw) != s:  # one value, one spelling
        raise ConnectError("bad_token", "The signed token is not well formed")
    return raw


def public_jwk(key: Key) -> dict[str, str]:
    """The public half, to publish at `/.well-known/jwks.json` under its RFC 7638 name."""
    if isinstance(key, Ed25519PrivateKey):
        raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        jwk = {"crv": "Ed25519", "kty": "OKP", "x": _b64(raw)}
    elif isinstance(key.curve, SECP256R1):
        n = key.public_key().public_numbers()
        jwk = {"crv": "P-256", "kty": "EC", "x": _b64(n.x.to_bytes(32, "big")),
               "y": _b64(n.y.to_bytes(32, "big"))}  # fmt: skip
    else:
        raise ConnectError("key", "Sign with an Ed25519 key or a P-256 key")
    return {**jwk, "kid": _kid(jwk)}


def _kid(jwk: Mapping[str, str]) -> str:
    h = Hash(SHA256())
    h.update(canonical({k: jwk[k] for k in ("crv", "kty", "x", "y") if k in jwk}))
    return _b64(h.finalize())


def _sign(key: Key, data: bytes) -> bytes:
    if isinstance(key, Ed25519PrivateKey):
        return key.sign(data)
    r, s = decode_dss_signature(key.sign(data, ECDSA(SHA256())))
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _alg(jwk: Mapping[str, str]) -> str:
    """Decided by the key we trust, never by what a token says about itself."""
    alg = {("OKP", "Ed25519"): "EdDSA", ("EC", "P-256"): "ES256"}.get(
        (jwk.get("kty", ""), jwk.get("crv", "")))  # fmt: skip
    if alg is None:
        raise ConnectError("key", "Check with an Ed25519 key or a P-256 key")
    return alg


def _check(jwk: Mapping[str, str], data: bytes, sig: bytes) -> None:
    alg = _alg(jwk)
    x, y = _unb64(jwk.get("x")), _unb64(jwk.get("y")) if alg == "ES256" else b""
    try:
        if alg == "EdDSA":
            Ed25519PublicKey.from_public_bytes(x).verify(sig, data)
            return
        if len(sig) != 64:
            raise InvalidSignature
        point = EllipticCurvePublicNumbers(
            int.from_bytes(x, "big"), int.from_bytes(y, "big"), SECP256R1())  # fmt: skip
        der = encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big"))
        point.public_key().verify(der, data, ECDSA(SHA256()))
    except (InvalidSignature, ValueError):
        raise ConnectError("bad_signature", "The signature does not match the key") from None


def _token(key: Key, typ: str, claims: Mapping[str, Any]) -> str:
    jwk = public_jwk(key)
    header = {"alg": _alg(jwk), "typ": typ, "kid": jwk["kid"]}
    body = f"{_b64(canonical(header))}.{_b64(canonical(claims))}"
    return f"{body}.{_b64(_sign(key, body.encode()))}"


def _parts(receipt: Receipt) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    """The intent and the decision inside a decision receipt, safe to show to someone."""
    intent, decision = receipt.body.get("intent"), receipt.body.get("decision")
    if not isinstance(intent, Mapping) or not isinstance(decision, Mapping):
        raise ConnectError("bad_receipt", "This is not a receipt for a decision")
    screen(receipt.body)
    return intent, decision


def _failed(findings: Any) -> list[str]:
    """Which facts failed. The sentences stay with the payer."""
    return sorted({f["about"] for f in findings if f["result"] in PROBLEMS})


def _claims(
    receipt: Receipt, *, issuer: str, audience: str, now: int, ttl_ms: int, rail_ref: str | None
) -> dict[str, Any]:
    i, d = _parts(receipt)
    if not receipt.signature:  # what `RemoteScrumple` gives when the service did not answer
        raise ConnectError("unsigned", "Nobody signed this receipt, so it cannot be passed on")
    exp = min(now + ttl_ms, d["expires_at"]) // 1000
    if exp * 1000 <= now:
        raise ConnectError("expired", "This decision has expired", "Ask for a new decision")
    claims = {
        "iss": issuer, "aud": audience, "iat": now // 1000, "exp": exp, "jti": receipt.digest,
        "decision": d["verdict"], "mode": receipt.body["mode"], "failed": _failed(d["findings"]),
        "confirmed": d["confirmed"], "intent_hash": d["intent_digest"],
        "amount": i["amount_minor"], "scale": places(i["currency"], i.get("scale")),
        "currency": i["currency"], "payee": i["payee"],
        "account": i.get("account"), "rail": i["rail"], "reference": i.get("reference"),
        "rail_ref": rail_ref,
    }  # fmt: skip
    claims = {k: v for k, v in claims.items() if v is not None}
    screen(claims)
    return claims


def _current(claims: dict[str, Any], audience: str, now: int) -> dict[str, Any]:
    iat, exp = claims.get("iat"), claims.get("exp")
    if type(iat) is not int or type(exp) is not int:
        raise ConnectError("bad_token", "The signed token does not say when it is valid")
    if claims.get("aud") != audience:
        raise ConnectError("audience", "This receipt was made for someone else")
    if now >= exp * 1000 or iat > now // 1000 + SKEW_S:
        raise ConnectError("expired", "This receipt is not valid at this time",
                           "Ask the payer for a new one")  # fmt: skip
    return claims


def jws(
    receipt: Receipt,
    key: Key,
    *,
    issuer: str,
    audience: str,
    now: int,
    ttl_ms: int = 300_000,
    rail_ref: str | None = None,
) -> str:
    """The receipt as a compact signed token for one reader. Pass only receipts you made or
    have verified: this signs what it is given. `rail_ref` ties it to the other side's own
    handle, such as a checkout hash or a challenge id. It never outlives the decision."""
    return _token(key, TYPE, _claims(receipt, issuer=issuer, audience=audience, now=now,
                                     ttl_ms=ttl_ms, rail_ref=rail_ref))  # fmt: skip


def read_jws(token: str, jwk: Mapping[str, str], *, audience: str, now: int) -> dict[str, Any]:
    """The claims, once the signature, type, audience and times are right. A refusal is also a
    valid token, so then compare `decision`, `mode`, `amount`, `currency` and `payee` with the
    payment in hand, and take each `jti` once. `amount` is in units of 10 to the minus `scale`."""
    parts = token.split(".") if len(token) <= 64 * 1024 and token.isascii() else []
    if len(parts) != 3:
        raise ConnectError("bad_token", "The signed token is not well formed")
    want = {"alg": _alg(jwk), "typ": TYPE, "kid": _kid(jwk)}
    if load(_unb64(parts[0])) != want:
        raise ConnectError("bad_token", "The token is of another type or names another key")
    _check(jwk, f"{parts[0]}.{parts[1]}".encode(), _unb64(parts[2]))
    return _current(load(_unb64(parts[1])), audience, now)


def ucp_signal(
    receipt: Receipt, key: Key, *, issuer: str, audience: str, now: int
) -> dict[str, Any]:
    """An entry for a UCP checkout's `signals`. UCP shows the four fields and leaves the
    signing rule to the provider. Ours: `sig` covers the payload as JSON with sorted keys, no
    spaces, in UTF-8. `issuer` is the https origin that publishes the key."""
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(:[0-9]+)?", issuer):
        raise ConnectError("issuer", "The issuer must be an https origin",
                           "Use the form https://pay.example")  # fmt: skip
    claims = _claims(receipt, issuer=issuer, audience=audience, now=now, ttl_ms=300_000,
                     rail_ref=None)  # fmt: skip
    payload = {"schema": "scrumple.signal/1", **claims}
    return {SIGNAL: {
        "provider_jwks": f"{issuer}/.well-known/jwks.json", "kid": public_jwk(key)["kid"],
        "payload": payload, "sig": _b64(_sign(key, canonical(payload))),
    }}  # fmt: skip


def read_ucp_signal(
    signals: Mapping[str, Any], jwk: Mapping[str, str], *, audience: str, now: int
) -> dict[str, Any]:
    """The seller's side of `ucp_signal`. Take `jwk` from a source you already trust and never
    from the `provider_jwks` link in the message, which its sender chose."""
    entry = load(signals).get(SIGNAL)
    payload = entry.get("payload") if isinstance(entry, Mapping) else None
    if not isinstance(entry, Mapping) or not isinstance(payload, Mapping):
        raise ConnectError("bad_token", "There is no Scrumple receipt in these signals")
    if entry.get("kid") != _kid(jwk) or payload.get("schema") != "scrumple.signal/1":
        raise ConnectError("bad_token", "The signal is of another type or names another key")
    try:
        signed = canonical(payload)
    except TypeError:  # a fraction: we never sign one
        raise ConnectError("bad_token", "The signal is not one of ours") from None
    _check(jwk, signed, _unb64(entry.get("sig")))
    return _current(dict(payload), audience, now)


def ap2_receipt(
    result: Result, key: Key, *, issuer: str, closed_mandate_hash: str, now: int
) -> str:
    """An AP2 0.2 payment receipt. Only for a final answer: an agent that receives an error is
    free to present another mandate, so an error for a held or unknown payment would invite a
    second one. For the same reason, do not pass a stop that came from retrying a payment
    whose first attempt is still unknown."""
    if not isinstance(key, EllipticCurvePrivateKey):
        raise ConnectError("key", "AP2 receipts are signed with a P-256 key")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", closed_mandate_hash):
        raise ConnectError("bad_field", "The mandate hash must be SHA-256 in base64url")
    o, d = result.outcome, result.decision
    claims = {"iss": issuer, "iat": now // 1000, "reference": closed_mandate_hash,
              "payment_id": result.intent.id}  # fmt: skip
    if o is not None and o.status == "succeeded":
        ref = _rail_ref(result)
        # the schema wants both; a rail gives us one, and AP2's own SDK repeats it too
        claims |= {"status": "Success", "psp_confirmation_id": ref, "network_confirmation_id": ref}
    elif o is not None and o.status in ("failed", "voided"):
        claims |= {"status": "Error", "error": "payment_failed",
                   "error_description": "The payment did not go through"}  # fmt: skip
    elif o is None and d.verdict == "stop":
        facts = ", ".join(_failed([{"about": f.about, "result": f.result} for f in d.findings]))
        text = f"The payer's checks stopped this payment: {facts}"
        claims |= {"status": "Error", "error": "payment_stopped", "error_description": text}
    else:
        raise ConnectError("not_final", "This payment has no final answer yet",
                           "Send the receipt when it succeeds, fails or is stopped")  # fmt: skip
    screen(claims)
    return _token(key, "JWT", claims)


def _rail_ref(result: Result) -> str:
    o = result.outcome
    if o is None or not o.rail_ref:
        raise ConnectError("no_reference", "The rail gave no reference for this payment")
    return o.rail_ref


def x402_payment_id(intent: Intent) -> str:
    """The `payment-identifier` for this payment, the same on every retry. Hashed, because
    other payers may use the same plain ids and our invoice numbers are not the server's
    business."""
    return "pay_" + digest([intent.agent, intent.mandate, intent.id])[:32]


def payment_receipt_header(result: Result, *, method: str) -> tuple[str, str]:
    """The MPP `Payment-Receipt` header. The protocol allows one only on success and wants
    `Cache-Control: private` on the same response."""
    o = result.outcome
    if o is None or o.status != "succeeded":
        raise ConnectError("not_final", "MPP has a receipt only for a payment that succeeded")
    if not re.fullmatch(r"[a-z]+", method):
        raise ConnectError("bad_field", "An MPP method is lower-case letters")
    if not 0 < o.at < 253_402_300_800_000:  # the year 10000
        raise ConnectError("bad_field", "The rail did not say when the payment settled")
    body = {"status": "success", "method": method, "reference": _rail_ref(result),
            "timestamp": _time(o.at, "%Y-%m-%dT%H:%M:%SZ")}  # fmt: skip
    screen(body)
    return "Payment-Receipt", _b64(canonical(body))


def _time(ms: int, form: str = "%d %B %Y, %H:%M UTC") -> str:
    return datetime.fromtimestamp(ms // 1000, UTC).strftime(form)


def _e(value: object) -> str:
    """Text for the page. Invisible characters are spelled out: one of them can make a page
    show an account number or a name back to front."""
    return _html.escape("".join(
        c if unicodedata.category(c)[0] != "C" else f"\\u{ord(c):04x}" for c in str(value)
    ))  # fmt: skip


_SAID = {"ok": "Agrees", "fail": "Does not agree", "conflict": "Sources disagree",
         "missing": "Nobody confirmed it", "ignored": "Not counted",
         "waived": "Accepted by a person"}  # fmt: skip
_WHO = {"principal": "The owner", "policy": "The owner's rules", "record": "Our records",
        "bank": "The bank, or payments so far", "payee": "The seller", "message": "A message",
        "agent": "The agent", None: "Nobody"}  # fmt: skip
_TITLE = {"approve": "Approved", "hold": "Held for a person", "stop": "Stopped"}
_STYLE = """body{font:16px/1.5 system-ui,sans-serif;max-width:46rem;margin:2rem auto;
padding:0 1rem;color:#1a1a1a;background:#fff}table{border-collapse:collapse;width:100%}
th,td{text-align:left;vertical-align:top;padding:.4rem .8rem .4rem 0;border-bottom:1px solid #ddd}
.agent{border-left:3px solid #999;padding-left:.8rem}pre{white-space:pre-wrap;
overflow-wrap:anywhere;font-size:.8rem}"""


def _table(rows: Sequence[tuple[object, ...]], head: tuple[str, ...] = ()) -> str:
    top = "<tr>" + "".join(f"<th scope=col>{h}</th>" for h in head) + "</tr>" if head else ""
    return "<table>" + top + "".join(
        f"<tr><th scope=row>{_e(r[0])}</th>" + "".join(f"<td>{_e(c)}</td>" for c in r[1:]) + "</tr>"
        for r in rows) + "</table>"  # fmt: skip


def html(receipt: Receipt) -> str:
    """One page for a person, with the signed receipt inside it. For the payer's own people:
    unlike the signed token, it gives the reasons. It does not check the signature, and the
    page says so. No script, and nothing is fetched."""
    i, d = _parts(receipt)
    cur, scale = i["currency"], i.get("scale")
    total = money(i["amount_minor"], cur, scale)
    facts: list[tuple[object, ...]] = [
        ("Amount", total), ("To", i["payee"]),
        ("Account", i.get("account", "not given")), ("By", i["rail"]),
        ("For", i.get("reference", "no reference")), ("How often", i["plan"]),
        ("Agent", i["agent"]), ("Mandate", i["mandate"]), ("Decided", _time(d["decided_at"])),
        ("Valid until", _time(d["expires_at"])),
    ]  # fmt: skip
    if by := receipt.body.get("approved_by"):
        facts.append(("Accepted by", by))
    checks = list(dict.fromkeys(  # two limits that both agree read the same: one row
        (f["about"].replace("_", " "), _SAID[f["result"]], _WHO[f.get("source")],
         f.get("text", "")) for f in d["findings"]))  # fmt: skip
    why = "".join(f"<li>{_e(f['text'])}</li>" for f in d["findings"]
                  if f["result"] in PROBLEMS)  # fmt: skip
    words: list[tuple[object, ...]] = [
        (line["item"], line["quantity"],
         money(line["unit_minor"], cur, scale) if "unit_minor" in line else "not given",
         line["text"])
        for line in i["lines"]]  # fmt: skip
    watch = ("<p><strong>Watch only.</strong> This decision was recorded and did not stop or "
             "hold the payment.</p>" if receipt.body["mode"] == "watch" else "")  # fmt: skip
    can, cannot = CONCLUDES["html"]
    raw = _html.escape(json.dumps(receipt.to_dict(), indent=1, sort_keys=True))
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width"><title>Payment decision</title>
<style>{_STYLE}</style></head><body>
<h1>{_TITLE[d["verdict"]]}: {_e(total)} to {_e(i["payee"])}</h1>
{watch}{f"<ul>{why}</ul>" if why else ""}
{_table(facts)}
<h2>What was checked</h2>
{_table(checks, ("Fact", "Result", "Who said so", "Why"))}
<h2>What the agent said</h2>
<div class="agent"><p>These are the agent's own words. Nobody confirmed them.</p>
<p>{_e(i["purpose"]) or "It gave no purpose."}</p>
{_table(words, ("Item", "Quantity", "Each", "Description")) if words else ""}</div>
<h2>What this shows</h2>
<p>It shows: {can}</p>
<p>It does not show: {cannot}</p>
{"" if receipt.signature else "<p><strong>Nobody signed this receipt.</strong></p>"}
<details><summary>The signed receipt, {_e(receipt.digest)}</summary><pre>{raw}</pre></details>
</body></html>
"""
