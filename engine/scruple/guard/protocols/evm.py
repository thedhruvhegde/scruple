"""EVM signatures for x402's `exact` scheme: Keccak-256, secp256k1 public-key recovery,
EIP-55 addresses and EIP-712 typed-data hashing (EIP-3009 `TransferWithAuthorization`).

`hashlib.sha3_256` is FIPS-202 SHA-3, which pads differently from the Keccak-256 Ethereum
uses, so Keccak-256 is implemented here (a direct transcription of the Keccak reference,
checked against published vectors in tests/guard_protocols/test_evm.py, including the
EIP-712 specification's own `Mail` example). Signing uses `cryptography`'s secp256k1 with
RFC 6979 deterministic nonces; recovery (which `cryptography` does not offer) is affine
arithmetic over the curve here. Signatures with a high `s` (EIP-2 malleability), `r` or
`s` out of range, or a recovery id other than 27/28 (or 0/1) are refused.

This module only verifies what a wallet signed. It does not talk to a chain: balances,
token contracts and settlement are out of scope (docs/guard/PROTOCOLS.md).
"""

from __future__ import annotations

import functools
import re
from collections.abc import Mapping, Sequence
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed, decode_dss_signature

# --- Keccak-256 ----------------------------------------------------------------------------------

_RC = (
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
    0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
    0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
    0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
)  # fmt: skip
# rotation offsets r[x + 5y]
_ROT = (
    0, 1, 62, 28, 27,
    36, 44, 6, 55, 20,
    3, 10, 43, 25, 39,
    41, 45, 15, 21, 8,
    18, 2, 61, 56, 14,
)  # fmt: skip
_M = (1 << 64) - 1
_PI = tuple((y + 5 * ((2 * x + 3 * y) % 5)) for y in range(5) for x in range(5))
_PI_SRC = tuple(x + 5 * y for y in range(5) for x in range(5))


def _rol(v: int, n: int) -> int:
    return ((v << n) | (v >> (64 - n))) & _M if n else v


def _keccak_f(a: list[int]) -> None:
    for rc in _RC:
        c = [a[x] ^ a[x + 5] ^ a[x + 10] ^ a[x + 15] ^ a[x + 20] for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rol(c[(x + 1) % 5], 1) for x in range(5)]
        for i in range(25):
            a[i] ^= d[i % 5]
        b = [0] * 25
        for src, dst in zip(_PI_SRC, _PI, strict=True):
            b[dst] = _rol(a[src], _ROT[src])
        for y in range(0, 25, 5):
            row = b[y : y + 5]
            for x in range(5):
                a[y + x] = row[x] ^ ((~row[(x + 1) % 5]) & _M & row[(x + 2) % 5])
        a[0] ^= rc


def keccak256(data: bytes) -> bytes:
    rate = 136
    msg = bytearray(data)
    msg.append(0x01)
    while len(msg) % rate:
        msg.append(0)
    msg[-1] |= 0x80
    a = [0] * 25
    for off in range(0, len(msg), rate):
        block = msg[off : off + rate]
        for i in range(rate // 8):
            a[i] ^= int.from_bytes(block[8 * i : 8 * i + 8], "little")
        _keccak_f(a)
    return b"".join(a[i].to_bytes(8, "little") for i in range(4))


# --- secp256k1 -----------------------------------------------------------------------------------

P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
G = (
    0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
    0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8,
)
Point = tuple[int, int] | None


def _add(p1: Point, p2: Point) -> Point:
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2:
        if (y1 + y2) % P == 0:
            return None
        lam = 3 * x1 * x1 * pow(2 * y1, -1, P) % P
    else:
        lam = (y2 - y1) * pow(x2 - x1, -1, P) % P
    x3 = (lam * lam - x1 - x2) % P
    return (x3, (lam * (x1 - x3) - y1) % P)


# Jacobian arithmetic for the scalar multiplications (affine inversions are slow)
J = tuple[int, int, int]


def _jdouble(p: J) -> J:
    x, y, z = p
    if y == 0:
        return (0, 0, 0)
    s = 4 * x * y * y % P
    m = 3 * x * x % P
    nx = (m * m - 2 * s) % P
    ny = (m * (s - nx) - 8 * pow(y, 4, P)) % P
    return (nx, ny, 2 * y * z % P)


def _jadd(p: J, q: J) -> J:
    if p[2] == 0:
        return q
    if q[2] == 0:
        return p
    x1, y1, z1 = p
    x2, y2, z2 = q
    z1s, z2s = z1 * z1 % P, z2 * z2 % P
    u1, u2 = x1 * z2s % P, x2 * z1s % P
    s1, s2 = y1 * z2s * z2 % P, y2 * z1s * z1 % P
    if u1 == u2:
        return _jdouble(p) if s1 == s2 else (0, 0, 0)
    h, r = (u2 - u1) % P, (s2 - s1) % P
    h2 = h * h % P
    h3 = h * h2 % P
    u1h2 = u1 * h2 % P
    nx = (r * r - h3 - 2 * u1h2) % P
    ny = (r * (u1h2 - nx) - s1 * h3) % P
    return (nx, ny, h * z1 * z2 % P)


def _to_affine(p: J) -> Point:
    if p[2] == 0:
        return None
    zi = pow(p[2], -1, P)
    zi2 = zi * zi % P
    return (p[0] * zi2 % P, p[1] * zi2 * zi % P)


def _shamir(a: int, pa: tuple[int, int], b: int, pb: tuple[int, int]) -> Point:
    """a*pa + b*pb (Straus-Shamir)."""
    ja: J = (pa[0], pa[1], 1)
    jb: J = (pb[0], pb[1], 1)
    jab = _jadd(ja, jb)
    acc: J = (0, 0, 0)
    for i in range(max(a.bit_length(), b.bit_length()) - 1, -1, -1):
        acc = _jdouble(acc)
        ba, bb = (a >> i) & 1, (b >> i) & 1
        if ba and bb:
            acc = _jadd(acc, jab)
        elif ba:
            acc = _jadd(acc, ja)
        elif bb:
            acc = _jadd(acc, jb)
    return _to_affine(acc)


class EvmSignatureError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        super().__init__(f"{code}: {detail}")


def parse_sig(sig_hex: object) -> tuple[int, int, int]:
    """(v in {0,1}, r, s) from a 65-byte 0x-hex signature r||s||v."""
    if not isinstance(sig_hex, str) or not re.fullmatch(r"0x[0-9a-fA-F]{130}", sig_hex):
        raise EvmSignatureError("malformed", "a signature is 0x + 65 bytes of hex")
    raw = bytes.fromhex(sig_hex[2:])
    r, s, v = int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:64], "big"), raw[64]
    if v in (27, 28):
        v -= 27
    if v not in (0, 1):
        raise EvmSignatureError("bad_v", f"recovery id {raw[64]} is not 27/28 or 0/1")
    if not (1 <= r < N) or not (1 <= s < N):
        raise EvmSignatureError("out_of_range", "r or s out of range")
    if s > N // 2:
        raise EvmSignatureError("high_s", "high-s signature (EIP-2 malleability)")
    return v, r, s


@functools.lru_cache(maxsize=4096)
def recover_pub(digest: bytes, v: int, r: int, s: int) -> tuple[int, int]:
    x = r
    alpha = (pow(x, 3, P) + 7) % P
    y = pow(alpha, (P + 1) // 4, P)
    if y * y % P != alpha:
        raise EvmSignatureError("bad_signature", "r is not the x of a curve point")
    if y % 2 != v:
        y = P - y
    z = int.from_bytes(digest, "big") % N
    rinv = pow(r, -1, N)
    q = _shamir(s * rinv % N, (x, y), (-z * rinv) % N, G)
    if q is None:
        raise EvmSignatureError("bad_signature", "recovered the point at infinity")
    return q


def address_of_pub(pub: tuple[int, int]) -> str:
    raw = pub[0].to_bytes(32, "big") + pub[1].to_bytes(32, "big")
    return checksum("0x" + keccak256(raw)[-20:].hex())


def recover_address(digest: bytes, sig_hex: str) -> str:
    v, r, s = parse_sig(sig_hex)
    return address_of_pub(recover_pub(digest, v, r, s))


_ADDR = re.compile(r"^0x[0-9a-fA-F]{40}$")


def checksum(addr: str) -> str:
    """EIP-55 mixed-case checksum encoding."""
    if not _ADDR.match(addr):
        raise EvmSignatureError("bad_address", f"{addr!r} is not a 20-byte hex address")
    low = addr[2:].lower()
    h = keccak256(low.encode()).hex()
    return "0x" + "".join(c.upper() if int(h[i], 16) >= 8 else c for i, c in enumerate(low))


def valid_address(addr: object) -> bool:
    """A 20-byte hex address whose case is either uniform or a correct EIP-55 checksum."""
    if not isinstance(addr, str) or not _ADDR.match(addr):
        return False
    body = addr[2:]
    if body == body.lower() or body == body.upper():
        return True
    return checksum(addr) == addr


def same_address(a: str, b: str) -> bool:
    return a.lower() == b.lower()


class EvmKey:
    """A secp256k1 signing key (test wallets)."""

    def __init__(self, secret: int) -> None:
        if not 1 <= secret < N:
            raise ValueError("secret out of range")
        self._k = ec.derive_private_key(secret, ec.SECP256K1())
        nums = self._k.public_key().public_numbers()
        self.pub = (nums.x, nums.y)
        self.address = address_of_pub(self.pub)

    @classmethod
    def from_seed(cls, seed: str) -> EvmKey:
        return cls(int.from_bytes(keccak256(seed.encode()), "big") % (N - 1) + 1)

    def sign_digest(self, digest: bytes) -> str:
        der = self._k.sign(digest, ec.ECDSA(Prehashed(hashes.SHA256()), deterministic_signing=True))
        r, s = decode_dss_signature(der)
        if s > N // 2:
            s = N - s
        for v in (0, 1):
            try:
                if recover_pub(digest, v, r, s) == self.pub:
                    return (
                        "0x"
                        + (r.to_bytes(32, "big") + s.to_bytes(32, "big") + bytes([27 + v])).hex()
                    )
            except EvmSignatureError:  # pragma: no cover
                continue
        raise RuntimeError("could not determine the recovery id")  # pragma: no cover


# --- EIP-712 -------------------------------------------------------------------------------------

Types = Mapping[str, Sequence[tuple[str, str]]]  # struct -> [(name, type)]

EIP712_DOMAIN: Sequence[tuple[str, str]] = (
    ("name", "string"),
    ("version", "string"),
    ("chainId", "uint256"),
    ("verifyingContract", "address"),
)
TRANSFER_WITH_AUTHORIZATION: Sequence[tuple[str, str]] = (
    ("from", "address"),
    ("to", "address"),
    ("value", "uint256"),
    ("validAfter", "uint256"),
    ("validBefore", "uint256"),
    ("nonce", "bytes32"),
)


def _deps(primary: str, types: Types, out: set[str]) -> None:
    if primary in out or primary not in types:
        return
    out.add(primary)
    for _, t in types[primary]:
        _deps(t.removesuffix("[]"), types, out)


def encode_type(primary: str, types: Types) -> str:
    deps: set[str] = set()
    _deps(primary, types, deps)
    deps.discard(primary)
    order = [primary, *sorted(deps)]
    return "".join(f"{t}({','.join(f'{ty} {n}' for n, ty in types[t])})" for t in order)


def type_hash(primary: str, types: Types) -> bytes:
    return keccak256(encode_type(primary, types).encode())


def _uint(v: Any, bits: int = 256) -> bytes:
    if isinstance(v, bool):
        raise EvmSignatureError("bad_value", "bool is not a uint")
    n = int(v, 0) if isinstance(v, str) else v
    if not isinstance(n, int) or not 0 <= n < 2**bits:
        raise EvmSignatureError("bad_value", f"{v!r} is not a uint{bits}")
    return n.to_bytes(32, "big")


def _encode_value(t: str, v: Any, types: Types) -> bytes:
    if t in types:
        return hash_struct(t, types, v)
    if t == "address":
        if not isinstance(v, str) or not _ADDR.match(v):
            raise EvmSignatureError("bad_value", f"{v!r} is not an address")
        return bytes(12) + bytes.fromhex(v[2:])
    if t.startswith("uint"):
        return _uint(v, int(t[4:] or 256))
    if t == "bool":
        return _uint(1 if v else 0)
    if t == "bytes32":
        if not isinstance(v, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", v):
            raise EvmSignatureError("bad_value", f"{v!r} is not bytes32")
        return bytes.fromhex(v[2:])
    if t == "string":
        return keccak256(str(v).encode())
    if t == "bytes":
        return keccak256(bytes.fromhex(str(v)[2:]))
    if t.endswith("[]"):
        return keccak256(b"".join(_encode_value(t[:-2], x, types) for x in v))
    raise EvmSignatureError("bad_type", f"unsupported EIP-712 type {t}")


def hash_struct(primary: str, types: Types, data: Mapping[str, Any]) -> bytes:
    enc = type_hash(primary, types)
    for name, t in types[primary]:
        if name not in data:
            raise EvmSignatureError("bad_value", f"{primary}.{name} is missing")
        enc += _encode_value(t, data[name], types)
    return keccak256(enc)


def typed_data_digest(
    domain: Mapping[str, Any], primary: str, types: Types, message: Mapping[str, Any]
) -> bytes:
    dom_fields = [f for f in EIP712_DOMAIN if f[0] in domain]
    all_types = {**types, "EIP712Domain": dom_fields}
    return keccak256(
        b"\x19\x01"
        + hash_struct("EIP712Domain", all_types, domain)
        + hash_struct(primary, all_types, message)
    )


def transfer_digest(domain: Mapping[str, Any], authorization: Mapping[str, Any]) -> bytes:
    return typed_data_digest(
        domain,
        "TransferWithAuthorization",
        {"TransferWithAuthorization": TRANSFER_WITH_AUTHORIZATION},
        authorization,
    )


__all__ = [
    "EIP712_DOMAIN",
    "TRANSFER_WITH_AUTHORIZATION",
    "EvmKey",
    "EvmSignatureError",
    "address_of_pub",
    "checksum",
    "encode_type",
    "hash_struct",
    "keccak256",
    "parse_sig",
    "recover_address",
    "recover_pub",
    "same_address",
    "transfer_digest",
    "typed_data_digest",
    "valid_address",
]
