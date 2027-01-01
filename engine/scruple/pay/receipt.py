"""Signed receipts: proof of what was decided, on what evidence, in which order.

Each receipt carries the digest of the one before it, so removing or changing one breaks
the chain. Anyone with the public key can check a receipt without asking us."""

from __future__ import annotations

import base64
import hashlib
import os
import tempfile
from collections.abc import Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .canon import canonical, card_number, digest, encode, plain
from .model import Decision, Difference, Intent, Mode, Outcome, PayError

SCHEMA = "scrumple.receipt/1"
OUTCOME = "scrumple.outcome/1"
GENESIS = "0" * 64


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def thumbprint(public: str) -> str:
    """The key's name: RFC 7638, as used by the JWKS."""
    return _b64(hashlib.sha256(canonical({"crv": "Ed25519", "kty": "OKP", "x": public})).digest())


def mask(account: str) -> str:
    """Enough of an account number to recognise it, not enough to use it."""
    return "*" * 4 + account[-4:] if len(account) > 6 else "*" * 4


@dataclass(frozen=True)
class Receipt:
    body: Mapping[str, Any]  # never change it: make a new receipt
    kid: str
    signature: str

    @cached_property
    def digest(self) -> str:
        return digest(self.body)

    def to_dict(self) -> dict[str, Any]:
        return {"body": plain(self.body), "kid": self.kid, "signature": self.signature}


class Signer:
    def __init__(self, key: Ed25519PrivateKey | None = None) -> None:
        self._key = key or Ed25519PrivateKey.generate()
        raw = self._key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.public = _b64(raw)
        self.kid = thumbprint(self.public)

    @classmethod
    def from_seed(cls, seed: bytes) -> Signer:
        """A fixed key for tests and the sandbox. Never use one for real receipts."""
        return cls(Ed25519PrivateKey.from_private_bytes(seed.ljust(32, b"\0")[:32]))

    @classmethod
    def from_file(cls, path: str | Path) -> Signer:
        """The key kept in this file, made the first time. Keep the file as long as the store:
        with a new key, the chain no longer verifies under one key."""
        path = Path(path)
        if not path.exists():
            fd, new = tempfile.mkstemp(dir=path.parent)  # only its owner may read it
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(os.urandom(32))
                    f.flush()
                    os.fsync(fd)
                with suppress(FileExistsError):  # another process was first: use its key
                    os.link(new, path)
            finally:
                os.unlink(new)
        if os.name == "posix" and path.stat().st_mode & 0o077:
            raise PayError("open_key", f"Other users can read {path}; run chmod 600 on it")
        seed = path.read_bytes()
        if len(seed) != 32:
            raise PayError("bad_key", f"{path} does not hold a 32-byte key")
        return cls(Ed25519PrivateKey.from_private_bytes(seed))

    def sign(self, body: Mapping[str, Any]) -> Receipt:
        p = plain(body)
        raw = encode(p)
        r = Receipt(p, self.kid, _b64(self._key.sign(raw)))
        r.__dict__["digest"] = hashlib.sha256(raw).hexdigest()  # the next receipt needs it
        return r

    def jwk(self) -> dict[str, str]:
        return {"kty": "OKP", "crv": "Ed25519", "x": self.public, "kid": self.kid, "use": "sig"}


def body_for(
    intent: Intent,
    decision: Decision,
    *,
    tenant: str,
    seq: int,
    prev: str,
    mode: Mode,
    approved_by: str | None = None,
) -> dict[str, Any]:
    if decision.intent_digest != digest(intent.bound()):
        raise ValueError("this decision was made for a different payment")
    shown = intent if intent.account is None else replace(intent, account=mask(intent.account))
    return {"schema": SCHEMA, "tenant": tenant, "seq": seq, "prev": prev, "mode": mode,
            "intent": plain(shown), "decision": plain(decision),
            **({"approved_by": approved_by} if approved_by else {})}  # fmt: skip


def outcome_body(
    o: Outcome,
    found: Iterable[Difference],
    *,
    decision: str | None,
    tenant: str,
    seq: int,
    prev: str,
) -> dict[str, Any]:
    """What the rail said, chained after the decision it belongs to (`decision` is the digest
    of that receipt). The rail's raw answer stays out: it can hold anything."""
    shown = plain(replace(o, raw={}))
    del shown["raw"]
    for name in ("account", "rail_ref", "code"):
        if (said := shown.get(name)) and (name == "account" or card_number(said)):
            shown[name] = mask(said)
    return {"schema": OUTCOME, "tenant": tenant, "seq": seq, "prev": prev,
            "intent": {"id": o.intent}, "decision": decision, "outcome": shown,
            "differences": plain(tuple(found))}  # fmt: skip


def verify(receipt: Receipt | Mapping[str, Any], public: str) -> bool:
    """False for anything that is not a receipt signed by this key, whatever it holds."""
    try:
        r = receipt if isinstance(receipt, Receipt) else Receipt(
            receipt["body"], receipt["kid"], receipt["signature"])  # fmt: skip
        if r.kid != thumbprint(public):
            return False
        key = Ed25519PublicKey.from_public_bytes(_unb64(public))
        key.verify(_unb64(r.signature), canonical(r.body))
    except (InvalidSignature, ValueError, TypeError, KeyError, AttributeError):
        return False
    return True


def verify_chain(receipts: Iterable[Receipt], public: str, head: str = GENESIS) -> int | None:
    """The position of the first receipt that is wrong, or None. A chain cut short at the
    end still verifies, so compare the last digest with one published elsewhere."""
    for n, r in enumerate(receipts):
        if r.body.get("prev") != head or not verify(r, public):
            return n
        head = r.digest
    return None
