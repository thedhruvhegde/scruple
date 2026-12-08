"""Server-signed key verification: the plan a client caches is one the server signed.

    signer = ResponseSigner.from_env()                 # server: $SCRUPLE_KEYS_SIGNING_KEY
    token = signer.sign(claims)                        # VerifyOut.signature
    trust = TrustedKeys.from_env()                     # client: pinned keys (+ override)
    signed = verify_signed(token, trust, key_id=..., now=...)   # or SignatureError

`POST /v1/keys/verify` answers with `signature`: a compact JWS (RFC 7515), `alg`
EdDSA (Ed25519), `typ` `scrumple-key-verification+jws` and the signing key's `kid`
in the header, whose payload holds what a client acts on:

    {"v": 1, "account_id": ..., "key_id": ..., "plan": ..., "remaining": {...},
     "iat": <unix s>, "exp": <iat + 35 days>}

The JWS helpers are the Guard protocol adapters' (`scruple.guard.protocols.jose`):
`none` and HMAC algorithms are refused, the key is chosen by the client's trust store
by `kid` (never by the token: `jwk`/`jku`/`x5u`/`x5c` headers are refused), and the
key's algorithm must match the header's.

Clients (`scruple.accounts.remote`) trust the public keys pinned in the package
(`verify_keys.json`, a JWKS) or, for a self-hosted server, `$SCRUMPLE_KEYS_TRUST`
(a JWKS as JSON, or the path of a file holding one; it replaces the pinned set). A
client accepts an answer only if the signature verifies against a trusted key, the
payload's `key_id` is the presented key's, and `exp` has not passed; it caches the
token itself, so editing the cache (a plan, an account, a date) breaks the signature.

Rotation: the trust set may hold several keys. Publish the new public key in
`verify_keys.json` (and the server's `GET /v1/keys/jwks`) alongside the old one,
release, move the server to the new private key, then drop the old key from the set
in a later release. Tokens signed by the old key stay valid until their `exp` while
the old key is still trusted.

Server key: `SCRUPLE_KEYS_SIGNING_KEY` holds an Ed25519 private key (PEM, or 64 hex
digits of seed), as `SCRUMPLE_CERT_KEY` does for Guard certificates. Unset, the server
signs with a fresh key per process (logged): clients that pin the production keys
will not accept its answers and fall back as for an unreachable server. `kid` is
`$SCRUPLE_KEYS_SIGNING_KID`, else the `kid` the pinned set gives this key, else the
key's RFC 7638 thumbprint.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric import ed25519

    from scruple.guard.protocols.jose import KeyRecord

SIGNING_KEY_ENV: Final = "SCRUPLE_KEYS_SIGNING_KEY"
SIGNING_KID_ENV: Final = "SCRUPLE_KEYS_SIGNING_KID"
TRUST_ENV: Final = "SCRUMPLE_KEYS_TRUST"
TYP: Final = "scrumple-key-verification+jws"
VERSION: Final = 1
VALIDITY: Final = timedelta(days=35)
PINNED_KEYS: Final = Path(__file__).with_name("verify_keys.json")

LOG = logging.getLogger("scruple.accounts.signing")


class SignatureError(ValueError):
    """The signed verification is missing, forged, for another key, or expired."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


@dataclass(frozen=True)
class SignedVerification:
    """The verified payload of a signed answer."""

    account_id: str
    key_id: str
    plan: str
    remaining: Mapping[str, int | None]
    issued_at: datetime
    expires_at: datetime


class ResponseSigner:
    """Signs verification claims with one Ed25519 key."""

    def __init__(self, key: ed25519.Ed25519PrivateKey, kid: str | None = None) -> None:
        """`kid` defaults to the `kid` the pinned set gives this key, else its RFC 7638
        thumbprint."""
        from scruple.guard.protocols.jose import same_key, thumbprint

        self._key = key
        if kid is None:
            pinned = TrustedKeys.pinned().records.values()
            kid = next((r.kid for r in pinned if same_key(r.key, key.public_key())), None)
        self.kid = kid or thumbprint(key)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ResponseSigner:
        from cryptography.hazmat.primitives.asymmetric import ed25519
        from cryptography.hazmat.primitives.serialization import load_pem_private_key

        e = os.environ if env is None else env
        raw = e.get(SIGNING_KEY_ENV, "").strip()
        kid = e.get(SIGNING_KID_ENV, "").strip() or None
        if not raw:
            LOG.warning(
                "%s is not set: key verifications are signed with a key made for this "
                "process; clients that pin the production keys will not accept them",
                SIGNING_KEY_ENV,
            )
            return cls(ed25519.Ed25519PrivateKey.generate(), kid)
        if raw.startswith("-----BEGIN"):
            k = load_pem_private_key(raw.encode(), password=None)
            if not isinstance(k, ed25519.Ed25519PrivateKey):
                raise ValueError(f"{SIGNING_KEY_ENV} must hold an Ed25519 private key")
            return cls(k, kid)
        try:
            seed = bytes.fromhex(raw)
        except ValueError:
            seed = b""
        if len(seed) != 32:
            raise ValueError(
                f"{SIGNING_KEY_ENV} must be a PEM Ed25519 private key or 64 hex digits"
            )
        return cls(ed25519.Ed25519PrivateKey.from_private_bytes(seed), kid)

    def jwk(self) -> dict[str, str]:
        from scruple.guard.protocols.jose import jwk_of

        return {**jwk_of(self._key, self.kid), "use": "sig", "alg": "EdDSA"}

    def sign(
        self,
        *,
        account_id: str,
        key_id: str,
        plan: str,
        remaining: Mapping[str, int | None],
        issued_at: datetime,
        validity: timedelta = VALIDITY,
    ) -> str:
        from scruple.guard.protocols.jose import sign_jws

        iat = int(issued_at.timestamp())
        claims: dict[str, Any] = {
            "v": VERSION,
            "account_id": account_id,
            "key_id": key_id,
            "plan": plan,
            "remaining": dict(remaining),
            "iat": iat,
            "exp": iat + int(validity.total_seconds()),
        }
        return sign_jws({"alg": "EdDSA", "kid": self.kid, "typ": TYP}, claims, self._key)


class TrustedKeys:
    """The public keys a client accepts signed verifications from, by `kid`."""

    def __init__(self, records: Mapping[str, KeyRecord]) -> None:
        self.records = dict(records)

    @classmethod
    def from_jwks(cls, doc: object) -> TrustedKeys:
        from scruple.guard.protocols.jose import KeyRecord, key_from_jwk

        keys = doc.get("keys") if isinstance(doc, Mapping) else None
        if not isinstance(keys, list):
            raise ValueError("a JWKS is an object with a `keys` list")
        out: dict[str, KeyRecord] = {}
        for jwk in keys:
            if not isinstance(jwk, Mapping) or not isinstance(jwk.get("kid"), str):
                raise ValueError("every trusted key needs a string `kid`")
            if jwk.get("kty") != "OKP" or jwk.get("crv") != "Ed25519":
                raise ValueError(f"trusted key {jwk['kid']} is not an Ed25519 key")
            out[jwk["kid"]] = KeyRecord.of(jwk["kid"], key_from_jwk(jwk))
        return cls(out)

    @classmethod
    def pinned(cls) -> TrustedKeys:
        return cls.from_jwks(json.loads(PINNED_KEYS.read_text(encoding="utf-8")))

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> TrustedKeys:
        """`$SCRUMPLE_KEYS_TRUST` (inline JWKS JSON, or a path to one), else the pinned set."""
        e = os.environ if env is None else env
        raw = e.get(TRUST_ENV, "").strip()
        if not raw:
            return cls.pinned()
        text = raw if raw.startswith("{") else Path(raw).expanduser().read_text(encoding="utf-8")
        return cls.from_jwks(json.loads(text))

    @property
    def kids(self) -> tuple[str, ...]:
        return tuple(sorted(self.records))


def verify_signed(
    token: object, trust: TrustedKeys, *, key_id: str, now: datetime
) -> SignedVerification:
    """The payload of `token` if a trusted key signed it for `key_id` and it has not
    expired at `now`; else `SignatureError` with a stable code."""
    from scruple.guard.protocols.jose import JoseError, verify_jws

    if not isinstance(token, str) or not token:
        raise SignatureError("unsigned", "the answer carries no signature")
    try:
        v = verify_jws(token, lambda h: trust.records.get(str(h.get("kid"))), {"EdDSA"}, typ={TYP})
    except JoseError as exc:
        raise SignatureError(exc.code, exc.detail) from None
    p = v.payload
    try:
        if p["v"] != VERSION:
            raise SignatureError("version", f"unsupported version {p['v']!r}")
        iat, exp = int(p["iat"]), int(p["exp"])
        remaining = p.get("remaining") or {}
        out = SignedVerification(
            account_id=str(p["account_id"]),
            key_id=str(p["key_id"]),
            plan=str(p["plan"]),
            remaining={str(k): (None if x is None else int(x)) for k, x in remaining.items()},
            issued_at=datetime.fromtimestamp(iat, UTC),
            expires_at=datetime.fromtimestamp(exp, UTC),
        )
    except SignatureError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise SignatureError("malformed", f"the signed payload is incomplete: {exc}") from None
    if out.key_id != key_id:
        raise SignatureError("wrong_key", "the answer was signed for another key")
    if now >= out.expires_at:
        raise SignatureError("expired", f"the signed answer expired at {out.expires_at:%Y-%m-%d}")
    return out


__all__ = [
    "PINNED_KEYS",
    "SIGNING_KEY_ENV",
    "SIGNING_KID_ENV",
    "TRUST_ENV",
    "TYP",
    "VALIDITY",
    "ResponseSigner",
    "SignatureError",
    "SignedVerification",
    "TrustedKeys",
    "verify_signed",
]
