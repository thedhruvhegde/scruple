from __future__ import annotations

import base64
import hashlib

import pytest

from scruple.net.keys import ENV, Keyring
from scruple.net.model import Db, PublicKey
from scruple.pay import PayError, verify


class KeyTable:
    """The two writes and one read a key ring makes. The real tables have their own tests."""

    def __init__(self) -> None:
        self.rows: dict[str, PublicKey] = {}

    def keys(self) -> list[PublicKey]:
        return list(self.rows.values())

    def add_key(self, kid: str, public: str, at: int) -> None:
        self.rows.setdefault(kid, PublicKey(kid, public, at))

    def retire_key(self, kid: str, at: int) -> None:
        k = self.rows[kid]
        self.rows[kid] = PublicKey(kid, k.public, k.added_at, at)


def key_db() -> Db:
    return KeyTable()  # type: ignore[return-value]


def seed(name: str) -> bytes:
    return hashlib.sha256(name.encode()).digest()


def env(*seeds: bytes) -> dict[str, str]:
    return {ENV: ",".join(
        f"k{n}:{base64.urlsafe_b64encode(s).decode()}" for n, s in enumerate(seeds))}  # fmt: skip


def test_rotation_keeps_old_receipts_good_and_says_when_a_key_stopped() -> None:
    db = key_db()
    old = Keyring.from_env(db, 1_000, env(seed("old")))
    receipt = old.signer.sign({"n": 1})
    new = Keyring.from_env(db, 2_000, env(seed("new"), seed("old")))

    assert new.signer.kid != old.signer.kid
    public = new.public(receipt.kid)
    assert public is not None and verify(receipt, public)
    jwks = {k["kid"]: k for k in new.jwks()["keys"]}
    assert jwks[old.signer.kid]["retired_at"] == 2_000
    assert "retired_at" not in jwks[new.signer.kid]
    assert "d" not in jwks[new.signer.kid]  # the private half never leaves

    # a key dropped from the variable stays published, and a restart changes nothing
    again = Keyring.from_env(db, 3_000, env(seed("new")))
    assert again.jwks() == new.jwks()
    assert again.public("someone-else") is None


def test_a_retired_key_never_signs_again() -> None:
    db = key_db()
    Keyring(db, [seed("old")], 1)
    Keyring(db, [seed("new")], 2)
    with pytest.raises(PayError, match="retired") as e:
        Keyring(db, [seed("old")], 3)
    assert e.value.code == "receipt_keys"


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {ENV: ""},
        {ENV: "no-colon"},
        env(b"short"),
        env(seed("good"), b"x" * 33),
        env(b"\0" * 32),
        env(b"change-me".ljust(32, b"!")),
    ],
)
def test_nothing_starts_without_a_proper_key(bad: dict[str, str]) -> None:
    db = key_db()
    with pytest.raises(PayError) as e:
        Keyring.from_env(db, 1, bad)
    assert e.value.code == "receipt_keys"
    assert db.keys() == []
