"""HTTP Message Signatures (RFC 9421), the subset Visa's Trusted Agent Protocol and Web
Bot Auth (the basis of Mastercard Agent Pay's agent recognition) use.

`Signature-Input` and `Signature` are RFC 8941 dictionaries. We parse them strictly
(one label, an inner list of quoted component names, parameters that are integers or
quoted strings, a byte-sequence signature) and rebuild the signature base exactly as
RFC 9421 section 2.5 does:

    "@authority": merchant.example
    "@path": /checkout
    "@signature-params": ("@authority" "@path");created=...;expires=...;keyid="...";...

Derived components supported: ``@method``, ``@authority``, ``@path``, ``@query``,
``@target-uri``; any other covered component is a lower-case header name (for example
``content-digest``, RFC 9530, which binds the body). Algorithms: ``ed25519`` (RFC 9421
section 3.3.6), ``rsa-pss-sha512`` (3.3.1) and ``rsa-pss-sha256`` (named by the TAP
reference agent; MGF1-SHA256, 32-byte salt; our reading).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

from scruple.guard.protocols.jose import JoseError, PrivateKey, PublicKey

ALGS = ("ed25519", "rsa-pss-sha512", "rsa-pss-sha256")
_TOKEN_KEY = re.compile(r"^[a-z*][a-z0-9_\-.*]{0,63}$")
_COMPONENT = re.compile(r"^(@[a-z-]{1,32}|[a-z0-9][a-z0-9\-]{0,63})$")
DERIVED = ("@method", "@authority", "@path", "@query", "@target-uri")


@dataclass(frozen=True)
class SigParams:
    label: str
    components: tuple[str, ...]
    params: tuple[tuple[str, int | str], ...]

    def get(self, name: str) -> int | str | None:
        return next((v for k, v in self.params if k == name), None)

    def serialise_value(self) -> str:
        comps = " ".join(f'"{c}"' for c in self.components)
        ps = "".join(f";{k}={v}" if isinstance(v, int) else f';{k}="{v}"' for k, v in self.params)
        return f"({comps}){ps}"

    def header(self) -> str:
        return f"{self.label}={self.serialise_value()}"


@dataclass(frozen=True)
class HttpRequest:
    method: str
    authority: str
    path: str
    query: str = ""
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""

    def component(self, name: str) -> str:
        if name == "@method":
            return self.method.upper()
        if name == "@authority":
            return self.authority.lower()
        if name == "@path":
            return self.path
        if name == "@query":
            return "?" + self.query
        if name == "@target-uri":
            return f"https://{self.authority.lower()}{self.path}" + (
                f"?{self.query}" if self.query else ""
            )
        if name.startswith("@"):
            raise JoseError("httpsig_component", f"unsupported derived component {name}")
        hv = {k.lower(): v for k, v in self.headers.items()}.get(name)
        if hv is None:
            raise JoseError("httpsig_component", f"covered header {name} is missing")
        return hv.strip()


def content_digest(body: bytes) -> str:
    return "sha-256=:" + base64.b64encode(hashlib.sha256(body).digest()).decode() + ":"


# --- structured-field parsing (RFC 8941 subset) --------------------------------------------------


class _Cursor:
    def __init__(self, s: str) -> None:
        self.s, self.i = s, 0

    def peek(self) -> str:
        return self.s[self.i] if self.i < len(self.s) else ""

    def eat(self, ch: str) -> None:
        if self.peek() != ch:
            raise JoseError("httpsig_syntax", f"expected {ch!r} at {self.i}")
        self.i += 1

    def ws(self) -> None:
        while self.peek() == " ":
            self.i += 1

    def key(self) -> str:
        m = re.compile(r"[a-z*][a-z0-9_\-.*]*").match(self.s, self.i)
        if not m:
            raise JoseError("httpsig_syntax", f"expected a key at {self.i}")
        self.i = m.end()
        return m.group(0)

    def string(self) -> str:
        self.eat('"')
        out: list[str] = []
        while True:
            c = self.peek()
            if c == "":
                raise JoseError("httpsig_syntax", "unterminated string")
            self.i += 1
            if c == '"':
                return "".join(out)
            if c == "\\":
                n = self.peek()
                if n not in ('"', "\\"):
                    raise JoseError("httpsig_syntax", "bad escape")
                self.i += 1
                out.append(n)
            elif not (0x20 <= ord(c) <= 0x7E):
                raise JoseError("httpsig_syntax", "non-ASCII in string")
            else:
                out.append(c)

    def integer(self) -> int:
        m = re.compile(r"-?[0-9]{1,15}").match(self.s, self.i)
        if not m:
            raise JoseError("httpsig_syntax", f"expected an integer at {self.i}")
        self.i = m.end()
        return int(m.group(0))

    def bare(self) -> int | str:
        if self.peek() == '"':
            return self.string()
        return self.integer()

    def params(self) -> list[tuple[str, int | str]]:
        out: list[tuple[str, int | str]] = []
        while self.peek() == ";":
            self.i += 1
            self.ws()
            k = self.key()
            if any(k == x for x, _ in out):
                raise JoseError("httpsig_syntax", f"duplicate parameter {k}")
            self.eat("=")
            out.append((k, self.bare()))
        return out


def parse_signature_input(value: str) -> list[SigParams]:
    if not isinstance(value, str) or len(value) > 4096:
        raise JoseError("httpsig_syntax", "Signature-Input must be a string under 4 KiB")
    c = _Cursor(value.strip())
    out: list[SigParams] = []
    while True:
        c.ws()
        label = c.key()
        if not _TOKEN_KEY.match(label) or any(s.label == label for s in out):
            raise JoseError("httpsig_syntax", f"bad or duplicate label {label!r}")
        c.eat("=")
        c.eat("(")
        comps: list[str] = []
        while True:
            c.ws()
            if c.peek() == ")":
                c.i += 1
                break
            comp = c.string()
            if not _COMPONENT.match(comp) or comp in comps:
                raise JoseError("httpsig_syntax", f"bad or repeated component {comp!r}")
            comps.append(comp)
        out.append(SigParams(label, tuple(comps), tuple(c.params())))
        c.ws()
        if c.peek() == "":
            return out
        c.eat(",")


def parse_signature(value: str) -> dict[str, bytes]:
    if not isinstance(value, str) or len(value) > 8192:
        raise JoseError("httpsig_syntax", "Signature must be a string under 8 KiB")
    out: dict[str, bytes] = {}
    for part in value.split(","):
        label, eq, rest = part.strip().partition("=")
        if not eq or not rest.startswith(":") or not rest.endswith(":") or len(rest) < 2:
            raise JoseError("httpsig_syntax", "Signature members are label=:base64:")
        if label in out or not _TOKEN_KEY.match(label):
            raise JoseError("httpsig_syntax", f"bad or duplicate signature label {label!r}")
        try:
            out[label] = base64.b64decode(rest[1:-1], validate=True)
        except (binascii.Error, ValueError):
            raise JoseError("httpsig_syntax", "signature is not base64") from None
    return out


def signature_base(req: HttpRequest, sp: SigParams) -> bytes:
    lines = [f'"{c}": {req.component(c)}' for c in sp.components]
    for line in lines:
        if "\n" in line or "\r" in line:
            raise JoseError("httpsig_component", "a component value contains a newline")
    lines.append(f'"@signature-params": {sp.serialise_value()}')
    return "\n".join(lines).encode("ascii", errors="strict")


def sign_request(
    req: HttpRequest,
    key: PrivateKey,
    *,
    alg: str,
    label: str,
    components: Sequence[str],
    params: Sequence[tuple[str, int | str]],
) -> dict[str, str]:
    sp = SigParams(label, tuple(components), tuple(params))
    base = signature_base(req, sp)
    if alg == "ed25519" and isinstance(key, ed25519.Ed25519PrivateKey):
        sig = key.sign(base)
    elif alg.startswith("rsa-pss") and isinstance(key, rsa.RSAPrivateKey):
        h: hashes.HashAlgorithm = hashes.SHA512() if alg == "rsa-pss-sha512" else hashes.SHA256()
        sig = key.sign(base, padding.PSS(mgf=padding.MGF1(h), salt_length=h.digest_size), h)
    else:
        raise JoseError("alg_key_mismatch", f"cannot sign {alg} with this key")
    return {
        "Signature-Input": sp.header(),
        "Signature": f"{label}=:{base64.b64encode(sig).decode()}:",
    }


def verify_bytes(alg: str, key: PublicKey, base: bytes, sig: bytes) -> bool:
    try:
        if alg == "ed25519":
            if not isinstance(key, ed25519.Ed25519PublicKey):
                return False
            key.verify(sig, base)
            return True
        if alg in ("rsa-pss-sha512", "rsa-pss-sha256"):
            if not isinstance(key, rsa.RSAPublicKey) or key.key_size < 2048:
                return False
            h: hashes.HashAlgorithm = (
                hashes.SHA512() if alg == "rsa-pss-sha512" else hashes.SHA256()
            )
            key.verify(sig, base, padding.PSS(mgf=padding.MGF1(h), salt_length=h.digest_size), h)
            return True
    except (InvalidSignature, ValueError):
        return False
    return False


def key_httpsig_alg(key: PublicKey) -> str:
    if isinstance(key, ed25519.Ed25519PublicKey):
        return "ed25519"
    if isinstance(key, rsa.RSAPublicKey):
        return "rsa-pss-sha256"
    return "unsupported"


__all__ = [
    "ALGS",
    "DERIVED",
    "HttpRequest",
    "SigParams",
    "content_digest",
    "key_httpsig_alg",
    "parse_signature",
    "parse_signature_input",
    "sign_request",
    "signature_base",
    "verify_bytes",
]
