"""The service's signing keys: one signs, and every key that ever signed stays published, so
an old receipt still verifies after a rotation.

`SCRUMPLE_RECEIPT_KEYS` holds `name:base64url-of-32-bytes,...`. The first one signs. To
rotate, put a new key in front and restart every worker. There is no default and no
generated key: a receipt signed by a key nobody kept is worth nothing."""

# ruff: noqa: SIM118 - `Db.keys()` lists signing keys; a Db is not a dict
from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import Any

from scruple.ingest.keys import KeyConfigError, parse_key_ring
from scruple.pay import PayError, Signer

from .model import Db

ENV = "SCRUMPLE_RECEIPT_KEYS"


class Keyring:
    def __init__(self, db: Db, seeds: Sequence[bytes], now: int) -> None:
        if not seeds or any(len(s) != 32 for s in seeds):
            raise PayError("receipt_keys", f"{ENV} needs at least one key of exactly 32 bytes")
        signers = [Signer.from_seed(s) for s in seeds]
        self.signer, self._db = signers[0], db
        known = {k.kid: k for k in db.keys()}
        if (old := known.get(self.signer.kid)) and old.retired_at is not None:
            raise PayError(
                "receipt_keys", f"The first key in {ENV} was retired. Put a new key first"
            )
        for s in signers:
            db.add_key(s.kid, s.public, now)
        for k in db.keys():
            if k.kid != self.signer.kid and k.retired_at is None:
                db.retire_key(k.kid, now)

    @classmethod
    def from_env(cls, db: Db, now: int, env: Mapping[str, str] | None = None) -> Keyring:
        raw = (os.environ if env is None else env).get(ENV, "")
        try:
            seeds = list(parse_key_ring(raw, ENV)[0].values())
        except KeyConfigError as e:
            raise PayError("receipt_keys", str(e)) from None
        # 32 random bytes hold about 30 different values; a typed or repeated key holds few
        if any(len(s) == 32 and len(set(s)) < 16 for s in seeds):
            raise PayError("receipt_keys", f"{ENV} holds a key that is not random")
        return cls(db, seeds, now)

    def public(self, kid: str) -> str | None:
        return next((k.public for k in self._db.keys() if k.kid == kid), None)

    def jwks(self) -> dict[str, Any]:
        """Every key, as RFC 7517 writes them. `retired_at` is ours: milliseconds since 1970."""
        return {"keys": [
            {"kty": "OKP", "crv": "Ed25519", "x": k.public, "kid": k.kid, "use": "sig",
             "alg": "EdDSA", **({} if k.retired_at is None else {"retired_at": k.retired_at})}
            for k in self._db.keys()]}  # fmt: skip
