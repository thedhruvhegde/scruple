from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.net.check import verify_consistency, verify_proof
from scruple.net.keys import Keyring
from scruple.net.log import Log
from scruple.net.model import Tx
from scruple.pay import PayError, Receipt, Signer
from scruple.pay.receipt import GENESIS
from tests.net.test_keys import key_db, seed

SIGNER = Signer.from_seed(seed("receipts"))


class Chain:
    """What the log reads of a transaction: receipts in order."""

    def __init__(self, tenant: str = "acme", size: int = 0) -> None:
        self.tenant, self.rows, self.reads = tenant, list[Receipt](), 0
        self.grow(size)

    def grow(self, n: int, note: str = "") -> None:
        for _ in range(n):
            seq, prev = len(self.rows), self.rows[-1].digest if self.rows else GENESIS
            self.rows.append(SIGNER.sign({"seq": seq, "prev": prev, "note": note}))

    def receipt_count(self) -> int:
        return len(self.rows)

    def receipt(self, digest: str) -> Receipt | None:
        return next((r for r in self.rows if r.digest == digest), None)

    def receipt_digests(self, start: int, limit: int = 10_000) -> Sequence[str]:
        found = [r.digest for r in self.rows[start : start + limit]]
        self.reads += len(found)
        return found

    @property
    def tx(self) -> Tx:
        return self  # type: ignore[return-value]


def new_log(tenants: int = 256) -> tuple[Log, dict[str, Any]]:
    """A log and its public keys."""
    keys = Keyring(key_db(), [seed("log")], 0)
    return Log(keys, tenants), keys.jwks()


@settings(max_examples=40, deadline=None)
@given(st.lists(st.integers(0, 9), min_size=1, max_size=5))
def test_every_receipt_and_every_kept_head_can_be_proved(steps: list[int]) -> None:
    log, jwks = new_log()
    chain = Chain()
    kept = [log.head(chain.tx, 0)]
    for at, n in enumerate(steps, 1):
        chain.grow(n)
        kept.append(log.head(chain.tx, at))
    for r in chain.rows:
        assert verify_proof(log.proof(chain.tx, r.digest, 99), jwks)
    for old in kept:
        proof = log.consistency(chain.tx, old["body"]["size"], 99)
        assert verify_consistency(old, proof, jwks)


def test_a_removed_or_changed_receipt_shows() -> None:
    log, jwks = new_log()
    honest = Chain(size=5)
    kept = log.head(honest.tx, 1)
    forged = Chain(size=3)
    forged.grow(4, "changed")
    assert not verify_consistency(kept, log.consistency(forged.tx, 5, 2), jwks)


def test_receipts_undone_by_a_rollback_never_reach_a_later_head() -> None:
    log, jwks = new_log()
    chain = Chain(size=4)
    before = log.head(chain.tx, 1)
    undone = Chain(size=4)
    undone.grow(2, "undone")
    log.head(undone.tx, 2)  # read inside a transaction that then rolled back

    assert log.head(chain.tx, 1) == before
    chain.grow(3, "real")
    after = log.head(chain.tx, 3)
    assert after == new_log()[0].head(chain.tx, 3)
    assert verify_consistency(before, log.consistency(chain.tx, 4, 3), jwks)


def test_a_reader_behind_the_cache_sees_its_own_size_and_catching_up_is_cheap() -> None:
    log, jwks = new_log()
    late, early = Chain(size=40), Chain(size=30)
    log.head(late.tx, 1)
    assert log.head(early.tx, 1)["body"]["size"] == 30
    assert verify_proof(log.proof(early.tx, early.rows[7].digest, 1), jwks)
    late.reads = 0
    late.grow(1)
    log.head(late.tx, 2)
    assert late.reads == 2  # one to compare, one new


def test_tenants_have_their_own_logs_and_the_cache_is_bounded() -> None:
    log, jwks = new_log(tenants=1)
    a, b = Chain("a", 3), Chain("b", 3)
    b.rows[1:] = []
    b.grow(1, "b only")
    head = log.head(a.tx, 1)
    assert log.head(b.tx, 1)["body"]["log"] == "b"
    assert log.head(a.tx, 1) == head
    assert not verify_consistency(head, log.consistency(b.tx, 2, 1), jwks)
    with pytest.raises(PayError) as e:
        log.proof(a.tx, b.rows[-1].digest, 1)
    assert e.value.code == "not_found"


@pytest.mark.parametrize("old", [-1, 4])
def test_a_size_the_log_never_had_is_refused(old: int) -> None:
    with pytest.raises(PayError) as e:
        new_log()[0].consistency(Chain(size=3).tx, old, 1)
    assert e.value.code == "bad_size"


def test_a_changed_proof_fails_and_garbage_is_only_false() -> None:
    log, jwks = new_log()
    chain = Chain(size=6)
    good = log.proof(chain.tx, chain.rows[2].digest, 1)
    other = chain.rows[3].digest
    changes: list[dict[str, Any]] = [
        {"digest": other}, {"index": 3}, {"size": 5}, {"path": good["path"][:-1]},
        {"path": ["zz"]}, {"path": None}, {"head": None}, {"head": {}},
        {"head": {**good["head"], "body": {**good["head"]["body"], "size": 7}}},
    ]  # fmt: skip
    assert verify_proof(good, jwks)
    assert not any(verify_proof({**good, **c}, jwks) for c in changes)
    assert not verify_proof(good, {"keys": [SIGNER.jwk()]})
    assert not verify_proof({}, jwks)
    assert not verify_consistency({}, {}, jwks)
