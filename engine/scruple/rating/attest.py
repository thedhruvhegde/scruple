"""The rating's signed attestation: Ed25519, verifiable offline.

The signature reuses the Guard certificate machinery (`scruple.guard.protocols`): the
issuer key comes from `$SCRUMPLE_RATING_KEY` (else `$SCRUMPLE_CERT_KEY`; an Ed25519 PEM
private key or a 64-hex-digit seed; unset: an ephemeral key, verifiable by the embedded
public key but not pinnable in advance), the key id is the RFC 7638 thumbprint, and the
attestation is a compact JWS (`typ` `scrumple-rating+jws`) over

    {rating_id, rating_sha256, agent, grade, provisional, issued_at, valid_until,
     method_version}

where `rating_sha256` is the SHA-256 of the canonical JSON of the rating without its
`signature` block. Verifying needs nothing but the rating file (and, to pin the issuer,
its key id): no network, no Scrumple account.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from cryptography.hazmat.primitives.asymmetric import ed25519

from scruple.guard.protocols.certificate import load_issuer_key
from scruple.guard.protocols.jose import (
    JoseError,
    KeyRecord,
    jwk_of,
    key_from_jwk,
    sign_jws,
    thumbprint,
    verify_jws,
)
from scruple.hashing import content_hash
from scruple.rating.models import Rating, Signature

TYP = "scrumple-rating+jws"
KEY_ENV = "SCRUMPLE_RATING_KEY"
_CLAIMS = (
    "rating_id",
    "agent",
    "grade",
    "provisional",
    "issued_at",
    "valid_until",
    "method_version",
)


def issuer_key() -> tuple[ed25519.Ed25519PrivateKey, str]:
    """The rating issuer key: `$SCRUMPLE_RATING_KEY`, else the Guard certificate key."""
    env = KEY_ENV if os.environ.get(KEY_ENV, "").strip() else "SCRUMPLE_CERT_KEY"
    return load_issuer_key(env)


def rating_digest(doc: Mapping[str, Any]) -> str:
    return content_hash({k: v for k, v in doc.items() if k != "signature"})


def claims(doc: Mapping[str, Any]) -> dict[str, Any]:
    return {k: doc.get(k) for k in _CLAIMS} | {"rating_sha256": rating_digest(doc)}


def sign_rating(rating: Rating, key: ed25519.Ed25519PrivateKey) -> Rating:
    """The rating with its `signature` block (any old one replaced)."""
    unsigned = rating.model_copy(update={"signature": None})
    body = unsigned.body()
    kid = thumbprint(key)
    jws = sign_jws({"alg": "EdDSA", "kid": kid, "typ": TYP}, claims(body), key)
    sig = Signature(kid=kid, jwk=jwk_of(key, kid), rating_sha256=rating_digest(body), jws=jws)
    return unsigned.model_copy(update={"signature": sig})


def verify_rating(
    doc: Mapping[str, Any],
    *,
    trusted_kids: Sequence[str] = (),
    at: date | None = None,
    certificate_pdf: bytes | None = None,
) -> dict[str, Any]:
    """Check the signature, the digest, the signed claims, the schema and (with `at`)
    the validity window; optionally that a certificate PDF carries the digest.
    Returns `{"ok", "status", "trusted", "checks": [...]}`; never raises on bad input."""
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "ok": ok, "detail": detail})

    kid = ""
    sig = doc.get("signature") if isinstance(doc, Mapping) else None
    if not isinstance(sig, Mapping) or not isinstance(sig.get("jwk"), Mapping):
        add("signature", False, "no signature block")
    else:
        kid = str(sig.get("kid", ""))
        try:
            jwk = {k: v for k, v in dict(sig["jwk"]).items() if k != "kid"}
            add("key_id", thumbprint(jwk) == kid, "kid is the RFC 7638 thumbprint of the key")
            rec = KeyRecord.of(kid, key_from_jwk(jwk), "rating-issuer")
            v = verify_jws(
                sig.get("jws"),
                lambda h: rec if h.get("kid") == kid else None,
                ("EdDSA",),
                typ=(TYP,),
            )
            add("signature", True, "Ed25519 signature verifies")
            dig = rating_digest(doc)
            add(
                "digest",
                v.payload.get("rating_sha256") == dig == sig.get("rating_sha256"),
                f"rating sha256 {dig}",
            )
            want = claims(doc)
            bad = [k for k in _CLAIMS if v.payload.get(k) != want[k]]
            add(
                "claims",
                not bad,
                "signed claims match the rating"
                if not bad
                else f"signed claims differ: {', '.join(bad)}",
            )
        except (JoseError, ValueError, KeyError, TypeError) as exc:
            add("signature", False, f"signature does not verify: {exc}"[:300])
    try:
        Rating.model_validate(doc)
        add("schema", True, "rating.json matches schema version 1")
    except ValueError as exc:
        add("schema", False, f"schema: {str(exc).splitlines()[0]}"[:300])
    trusted = bool(kid) and kid in trusted_kids
    if trusted_kids:
        add(
            "issuer_pinned",
            trusted,
            f"issuer key {kid[:16]} {'is' if trusted else 'is NOT'} in the pinned set",
        )
    expired = False
    if at is not None:
        try:
            start = date.fromisoformat(str(doc.get("issued_at")))
            end = date.fromisoformat(str(doc.get("valid_until")))
            expired = at > end
            add("validity", start <= at <= end, f"valid {start} to {end}; checked at {at}")
        except ValueError:
            add("validity", False, "issued_at / valid_until unreadable")
    if certificate_pdf is not None:
        from scruple.bank.verify import pdf_has

        dig = rating_digest(doc) if isinstance(doc, Mapping) else ""
        add(
            "certificate",
            bool(dig) and pdf_has(certificate_pdf, dig),
            "the certificate PDF carries this rating's sha256",
        )
    ok = all(c["ok"] for c in checks)
    if ok:
        status = "valid" if trusted else "valid (self-asserted issuer: pin the key with --trust)"
    else:
        status = (
            "EXPIRED"
            if expired and all(c["ok"] for c in checks if c["check"] != "validity")
            else "INVALID"
        )
    return {
        "ok": ok,
        "status": status,
        "trusted": trusted,
        "issuer_kid": kid,
        "rating_id": doc.get("rating_id") if isinstance(doc, Mapping) else None,
        "grade": doc.get("display_grade") if isinstance(doc, Mapping) else None,
        "checks": checks,
    }


__all__ = [
    "KEY_ENV",
    "TYP",
    "claims",
    "issuer_key",
    "rating_digest",
    "sign_rating",
    "verify_rating",
]
