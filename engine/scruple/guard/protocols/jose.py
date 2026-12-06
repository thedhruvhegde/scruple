"""JOSE for the protocol adapters: base64url, JWKs, JWK thumbprints and JWS (compact and
detached), on `cryptography`.

The verifier is deliberately narrow; every check below has a mutation class in the
conformance suites (docs/guard/PROTOCOLS.md, "cryptographic"):

- base64url is strict (RFC 7515 section 2: no padding, URL-safe alphabet only), so two
  encodings of the same bytes cannot both verify;
- `alg` must be in the caller's allow-list; `none` and every MAC algorithm (`HS*`) are
  refused outright, so a public key can never be used as an HMAC secret (the classic
  algorithm-confusion attack);
- the key that verifies is chosen by the *caller's* trust store, never by the token: the
  `jwk`, `jku`, `x5u` and `x5c` headers are refused, and the key's own algorithm must
  equal the header's (a P-256 key cannot verify an `EdDSA` header, an RSA key registered
  for PS256 cannot verify RS256: no downgrade);
- `crit` is refused unless every listed extension is one the caller understands;
- ECDSA signatures are the fixed-size `r || s` of RFC 7518 section 3.4 (a DER signature is
  malformed), and ECDSA signing is deterministic (RFC 6979) so test vectors are stable.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)

from scruple.guard.protocols.money import MoneyError, loads_strict

MAX_TOKEN = 64 * 1024
_B64U = re.compile(r"^[A-Za-z0-9_-]*$")
FORBIDDEN_HEADERS = frozenset({"jwk", "jku", "x5u", "x5c"})
ALL_ALGS = frozenset({"ES256", "ES384", "ES256K", "EdDSA", "PS256", "RS256"})

PublicKey = ec.EllipticCurvePublicKey | ed25519.Ed25519PublicKey | rsa.RSAPublicKey
PrivateKey = ec.EllipticCurvePrivateKey | ed25519.Ed25519PrivateKey | rsa.RSAPrivateKey


class JoseError(ValueError):
    """A token or key that does not verify. `code` is a stable machine-readable reason."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


# --- base64url -----------------------------------------------------------------------------------


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64u_decode(text: object, where: str = "base64url") -> bytes:
    if not isinstance(text, str) or not _B64U.match(text) or len(text) % 4 == 1:
        raise JoseError("malformed", f"{where} is not unpadded base64url")
    try:
        out = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):  # pragma: no cover - the regex rules these out
        raise JoseError("malformed", f"{where} is not base64url") from None
    if b64u(out) != text:  # non-canonical trailing bits
        raise JoseError("malformed", f"{where} is not canonical base64url")
    return out


def b64u_json(obj: Any) -> str:
    return b64u(json.dumps(obj, separators=(",", ":"), sort_keys=True).encode())


def json_object(raw: bytes, where: str) -> dict[str, Any]:
    try:
        obj = loads_strict(raw)
    except (ValueError, MoneyError, UnicodeDecodeError) as exc:
        raise JoseError("malformed", f"{where} is not JSON: {exc}") from None
    if not isinstance(obj, dict):
        raise JoseError("malformed", f"{where} is not a JSON object")
    return obj


def sha256_b64u(text: str) -> str:
    """B64U(SHA-256(ASCII(text))): the SD-JWT digest, `sd_hash` and `checkout_hash`."""
    return b64u(hashlib.sha256(text.encode("ascii")).digest())


# --- keys ----------------------------------------------------------------------------------------


def key_alg(key: PublicKey | PrivateKey) -> str:
    """The one JWS algorithm a key is registered for by default."""
    if isinstance(key, ed25519.Ed25519PublicKey | ed25519.Ed25519PrivateKey):
        return "EdDSA"
    if isinstance(key, ec.EllipticCurvePublicKey | ec.EllipticCurvePrivateKey):
        name = key.curve.name
        return {"secp256r1": "ES256", "secp384r1": "ES384", "secp256k1": "ES256K"}.get(
            name, "unsupported"
        )
    return "PS256"


def public_of(key: PublicKey | PrivateKey) -> PublicKey:
    if isinstance(key, ec.EllipticCurvePrivateKey | ed25519.Ed25519PrivateKey | rsa.RSAPrivateKey):
        return key.public_key()
    return key


def _int_b64(n: int, size: int | None = None) -> str:
    length = size if size is not None else max(1, (n.bit_length() + 7) // 8)
    return b64u(n.to_bytes(length, "big"))


_CURVES: dict[str, tuple[str, ec.EllipticCurve, int]] = {
    "P-256": ("secp256r1", ec.SECP256R1(), 32),
    "P-384": ("secp384r1", ec.SECP384R1(), 48),
    "secp256k1": ("secp256k1", ec.SECP256K1(), 32),
}


def jwk_of(key: PublicKey | PrivateKey, kid: str | None = None) -> dict[str, str]:
    """Public JWK (RFC 7517) of a key."""
    pub = public_of(key)
    out: dict[str, str]
    if isinstance(pub, ed25519.Ed25519PublicKey):
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        out = {
            "kty": "OKP",
            "crv": "Ed25519",
            "x": b64u(pub.public_bytes(Encoding.Raw, PublicFormat.Raw)),
        }
    elif isinstance(pub, ec.EllipticCurvePublicKey):
        crv = next(k for k, v in _CURVES.items() if v[0] == pub.curve.name)
        size = _CURVES[crv][2]
        nums = pub.public_numbers()
        out = {"kty": "EC", "crv": crv, "x": _int_b64(nums.x, size), "y": _int_b64(nums.y, size)}
    else:
        rn = pub.public_numbers()
        out = {"kty": "RSA", "n": _int_b64(rn.n), "e": _int_b64(rn.e)}
    if kid is not None:
        out["kid"] = kid
    return out


def key_from_jwk(jwk: object) -> PublicKey:
    """A public key from a JWK; private members are refused (a JWK with `d` was leaked)."""
    if not isinstance(jwk, Mapping):
        raise JoseError("bad_key", "a JWK must be an object")
    if "d" in jwk or "p" in jwk:
        raise JoseError("bad_key", "a public JWK must not carry private members")
    kty = jwk.get("kty")
    try:
        if kty == "OKP" and jwk.get("crv") == "Ed25519":
            raw = b64u_decode(jwk.get("x"), "jwk.x")
            if len(raw) != 32:
                raise JoseError("bad_key", "Ed25519 x must be 32 bytes")
            return ed25519.Ed25519PublicKey.from_public_bytes(raw)
        if kty == "EC" and jwk.get("crv") in _CURVES:
            _, curve, size = _CURVES[str(jwk["crv"])]
            x, y = b64u_decode(jwk.get("x"), "jwk.x"), b64u_decode(jwk.get("y"), "jwk.y")
            if len(x) != size or len(y) != size:
                raise JoseError("bad_key", "EC coordinates have the wrong length")
            nums = ec.EllipticCurvePublicNumbers(
                int.from_bytes(x, "big"), int.from_bytes(y, "big"), curve
            )
            return nums.public_key()  # raises ValueError for a point off the curve
        if kty == "RSA":
            n = int.from_bytes(b64u_decode(jwk.get("n"), "jwk.n"), "big")
            e = int.from_bytes(b64u_decode(jwk.get("e"), "jwk.e"), "big")
            if n.bit_length() < 2048:
                raise JoseError("bad_key", "RSA keys must be at least 2048 bits")
            return rsa.RSAPublicNumbers(e, n).public_key()
    except ValueError as exc:
        if isinstance(exc, JoseError):
            raise
        raise JoseError("bad_key", f"invalid key: {exc}") from None
    raise JoseError("bad_key", f"unsupported JWK kty={kty!r} crv={jwk.get('crv')!r}")


def thumbprint(key_or_jwk: PublicKey | PrivateKey | Mapping[str, Any]) -> str:
    """RFC 7638 JWK thumbprint (SHA-256, base64url)."""
    jwk = dict(key_or_jwk) if isinstance(key_or_jwk, Mapping) else jwk_of(key_or_jwk)
    members = {"EC": ("crv", "kty", "x", "y"), "OKP": ("crv", "kty", "x"), "RSA": ("e", "kty", "n")}
    req = members.get(str(jwk.get("kty")))
    if req is None or any(m not in jwk for m in req):
        raise JoseError("bad_key", "cannot take the thumbprint of this JWK")
    body = json.dumps({m: jwk[m] for m in req}, separators=(",", ":"), sort_keys=True)
    return b64u(hashlib.sha256(body.encode()).digest())


def same_key(a: PublicKey, b: PublicKey) -> bool:
    return thumbprint(a) == thumbprint(b)


@dataclass(frozen=True)
class KeyRecord:
    """A key in a trust store: which key id, which algorithm, for which roles."""

    kid: str
    key: PublicKey
    alg: str
    roles: frozenset[str] = field(default_factory=frozenset)
    owner: str = ""  # the agent, issuer, merchant or wallet the key belongs to

    @classmethod
    def of(cls, kid: str, key: PublicKey | PrivateKey, *roles: str, owner: str = "") -> KeyRecord:
        return cls(
            kid=kid, key=public_of(key), alg=key_alg(key), roles=frozenset(roles), owner=owner
        )


# --- raw signatures ------------------------------------------------------------------------------

_HASHES: dict[str, hashes.HashAlgorithm] = {
    "ES256": hashes.SHA256(),
    "ES384": hashes.SHA384(),
    "ES256K": hashes.SHA256(),
    "PS256": hashes.SHA256(),
    "RS256": hashes.SHA256(),
}


def raw_sign(alg: str, key: PrivateKey, data: bytes) -> bytes:
    if alg == "EdDSA" and isinstance(key, ed25519.Ed25519PrivateKey):
        return key.sign(data)
    if alg in ("ES256", "ES384", "ES256K") and isinstance(key, ec.EllipticCurvePrivateKey):
        der = key.sign(data, ec.ECDSA(_HASHES[alg], deterministic_signing=True))
        r, s = decode_dss_signature(der)
        size = (key.curve.key_size + 7) // 8
        return r.to_bytes(size, "big") + s.to_bytes(size, "big")
    if alg == "PS256" and isinstance(key, rsa.RSAPrivateKey):
        return key.sign(
            data, padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32), hashes.SHA256()
        )
    if alg == "RS256" and isinstance(key, rsa.RSAPrivateKey):
        return key.sign(data, padding.PKCS1v15(), hashes.SHA256())
    raise JoseError("alg_key_mismatch", f"cannot sign {alg} with this key")


def raw_verify(alg: str, key: PublicKey, data: bytes, sig: bytes) -> bool:
    try:
        if alg == "EdDSA":
            if not isinstance(key, ed25519.Ed25519PublicKey):
                return False
            key.verify(sig, data)
            return True
        if alg in ("ES256", "ES384", "ES256K"):
            if not isinstance(key, ec.EllipticCurvePublicKey):
                return False
            want = {"ES256": "secp256r1", "ES384": "secp384r1", "ES256K": "secp256k1"}[alg]
            if key.curve.name != want:
                return False
            size = (key.curve.key_size + 7) // 8
            if len(sig) != 2 * size:
                return False
            r, s = int.from_bytes(sig[:size], "big"), int.from_bytes(sig[size:], "big")
            key.verify(encode_dss_signature(r, s), data, ec.ECDSA(_HASHES[alg]))
            return True
        if alg in ("PS256", "RS256"):
            if not isinstance(key, rsa.RSAPublicKey) or key.key_size < 2048:
                return False
            pad: padding.AsymmetricPadding = (
                padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32)
                if alg == "PS256"
                else padding.PKCS1v15()
            )
            key.verify(sig, data, pad, hashes.SHA256())
            return True
    except (InvalidSignature, ValueError):
        return False
    return False


# --- JWS -----------------------------------------------------------------------------------------


def sign_jws(header: Mapping[str, Any], payload: Mapping[str, Any] | bytes, key: PrivateKey) -> str:
    """Compact JWS. `header` must carry `alg`."""
    h = b64u_json(dict(header))
    p = (
        payload
        if isinstance(payload, bytes)
        else json.dumps(payload, separators=(",", ":"), sort_keys=True, default=str).encode()
    )
    pb = b64u(p)
    sig = raw_sign(str(header["alg"]), key, f"{h}.{pb}".encode("ascii"))
    return f"{h}.{pb}.{b64u(sig)}"


def sign_detached(header: Mapping[str, Any], payload: bytes, key: PrivateKey) -> str:
    """RFC 7515 Appendix F detached JWS: `header..signature`."""
    h, _, sig = sign_jws(header, payload, key).split(".")
    return f"{h}..{sig}"


@dataclass(frozen=True)
class VerifiedJws:
    header: dict[str, Any]
    payload: dict[str, Any]
    key: KeyRecord
    signing_input: str


KeyResolver = Callable[[dict[str, Any]], KeyRecord | None]


def parse_header(token: object) -> dict[str, Any]:
    if not isinstance(token, str) or len(token) > MAX_TOKEN:
        raise JoseError("malformed", "a JWS must be a string of at most 64 KiB")
    parts = token.split(".")
    if len(parts) != 3:
        raise JoseError("malformed", "a compact JWS has three parts")
    return json_object(b64u_decode(parts[0], "JWS header"), "JWS header")


def verify_jws(
    token: object,
    resolve: KeyResolver,
    allowed_algs: Collection[str],
    *,
    typ: Collection[str] | None = None,
    detached_payload: bytes | None = None,
    known_crit: Collection[str] = (),
) -> VerifiedJws:
    """Verify a compact (or, with `detached_payload`, detached) JWS against a key the
    caller's resolver picks. Raises `JoseError` with a stable code."""
    if not isinstance(token, str) or len(token) > MAX_TOKEN:
        raise JoseError("malformed", "a JWS must be a string of at most 64 KiB")
    parts = token.split(".")
    if len(parts) != 3:
        raise JoseError("malformed", "a compact JWS has three parts")
    h_b64, p_b64, s_b64 = parts
    header = json_object(b64u_decode(h_b64, "JWS header"), "JWS header")
    alg = header.get("alg")
    if not isinstance(alg, str):
        raise JoseError("malformed", "the JWS header has no alg")
    if alg.lower() == "none" or alg.upper().startswith("HS"):
        raise JoseError("alg_forbidden", f"alg {alg} is never accepted")
    if alg not in allowed_algs or alg not in ALL_ALGS:
        raise JoseError("alg_not_allowed", f"alg {alg} is not allowed here")
    bad = FORBIDDEN_HEADERS & set(header)
    if bad:
        raise JoseError(
            "embedded_key", f"header carries {sorted(bad)}: keys come from the trust store"
        )
    crit = header.get("crit")
    if crit is not None and (
        not isinstance(crit, list) or not crit or any(c not in known_crit for c in crit)
    ):
        raise JoseError("crit_unknown", f"unsupported critical header parameters {crit!r}")
    if typ is not None:
        t = header.get("typ")
        if not isinstance(t, str) or t.lower().removeprefix("application/") not in {
            x.lower() for x in typ
        }:
            raise JoseError("typ_mismatch", f"typ {t!r} is not one of {sorted(typ)}")
    if detached_payload is not None:
        if p_b64 != "":
            raise JoseError("malformed", "a detached JWS has an empty payload part")
        p_b64 = b64u(detached_payload)
        payload_raw = detached_payload
    else:
        payload_raw = b64u_decode(p_b64, "JWS payload")
    sig = b64u_decode(s_b64, "JWS signature")
    rec = resolve(header)
    if rec is None:
        raise JoseError("unknown_key", f"no trusted key for kid {header.get('kid')!r}")
    if rec.alg != alg:
        raise JoseError(
            "alg_key_mismatch", f"key {rec.kid} is registered for {rec.alg}, token says {alg}"
        )
    signing_input = f"{h_b64}.{p_b64}"
    if not raw_verify(alg, rec.key, signing_input.encode("ascii"), sig):
        raise JoseError("bad_signature", "the JWS signature does not verify")
    payload = json_object(payload_raw, "JWS payload") if detached_payload is None else {}
    return VerifiedJws(header=header, payload=payload, key=rec, signing_input=signing_input)


def decode_unverified(token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Header and payload without verification (for encoders and mutation tools only)."""
    h, p, _ = token.split(".")
    return json_object(b64u_decode(h), "header"), json_object(b64u_decode(p), "payload")


__all__ = [
    "ALL_ALGS",
    "FORBIDDEN_HEADERS",
    "JoseError",
    "KeyRecord",
    "KeyResolver",
    "PrivateKey",
    "PublicKey",
    "VerifiedJws",
    "b64u",
    "b64u_decode",
    "b64u_json",
    "decode_unverified",
    "json_object",
    "jwk_of",
    "key_alg",
    "key_from_jwk",
    "parse_header",
    "public_of",
    "raw_sign",
    "raw_verify",
    "same_key",
    "sha256_b64u",
    "sign_detached",
    "sign_jws",
    "thumbprint",
    "verify_jws",
]
