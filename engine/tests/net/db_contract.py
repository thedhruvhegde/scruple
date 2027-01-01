"""What every `Db` must do. Run by `test_store.py` on `MemoryDb`, SQLite and PostgreSQL."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from scruple.net.model import Db, Tx
from scruple.pay import (
    Approval,
    Intent,
    Mandate,
    PayError,
    Receipt,
    Scrumple,
    Signer,
    Term,
    digest,
    verify_chain,
)
from scruple.storage import ImmutableHistoryError

NOW = 1_800_000_000_000
DAY = 86_400_000
SIGNER = Signer.from_seed(b"contract")
M = Mandate("m1", "acme", "buyer", "USD", 50_000, 100_000, NOW - DAY, NOW + 400 * DAY)


def intent(id: str = "p1", amount: int = 10_000, **k: Any) -> Intent:
    return replace(Intent(id, "buyer", "m1", amount, "USD", "s1"), **k)


def receipt(tx: Tx, id: str = "p1") -> Receipt:
    return tx.append(lambda seq, prev: SIGNER.sign(
        {"tenant": tx.tenant, "seq": seq, "prev": prev, "intent": {"id": id}}))  # fmt: skip


def reserve(tx: Tx, i: Intent, now: int = NOW, m: Mandate = M) -> None:
    tx.reserve(m, i, digest(i.bound()), now)


def room(tx: Tx, m: Mandate = M, now: int = NOW) -> int:
    """What is left of the budget for a new payment."""
    term = tx.terms(m, intent("new"), now)[0]
    assert term.about == "amount" and isinstance(term.value, int)
    return term.value


class DbContract:
    # documents

    def test_saving_adds_a_version_and_numbers_every_write(self, db: Db) -> None:
        with db.begin("acme") as tx:
            first = tx.put("mandate", "m1", {"n": 1, "list": (1, 2)}, at=NOW, by="ann")
            tx.put("payee", "s1", {"name": "Øre ☂"}, at=NOW, by="ann")
            tx.put("mandate", "m1", {"n": 2}, at=NOW + 1, by="bob", state="revoked", ref="x")
        with db.begin("acme", write=False) as tx:
            d = tx.doc("mandate", "m1")
            assert d is not None
            assert (d.version, d.seq, d.body, d.at, d.by, d.state, d.ref) == (
                2, 3, {"n": 2}, NOW + 1, "bob", "revoked", "x")  # fmt: skip
            payee = tx.doc("payee", "s1")
            assert payee is not None and payee.body == {"name": "Øre ☂"}
            assert tx.doc("mandate", "s1") is None
        assert (first.version, first.seq, first.body) == (1, 1, {"n": 1, "list": [1, 2]})

    def test_a_list_shows_only_latest_versions_in_order_and_in_pages(self, db: Db) -> None:
        with db.begin("acme") as tx:
            for n in range(5):
                tx.put("hold", f"h{n}", {}, at=NOW, by="a", state="open", ref="m1")
            tx.put("hold", "h1", {}, at=NOW, by="a", state="approved", ref="m1")
            tx.put("hold", "h2", {}, at=NOW, by="a", state="open", ref="m2")
            tx.put("event", "e1", {}, at=NOW, by="a", state="open", ref="m1")
        with db.begin("acme", write=False) as tx:
            assert [d.id for d in tx.docs("hold")] == ["h0", "h3", "h4", "h1", "h2"]
            assert [d.id for d in tx.docs("hold", state="open")] == ["h0", "h3", "h4", "h2"]
            assert [d.id for d in tx.docs("hold", state="open", ref="m1")] == ["h0", "h3", "h4"]
            assert [d.id for d in tx.docs("hold", ref="m2")] == ["h2"]
            page = tx.docs("hold", state="open", limit=2)
            rest = tx.docs("hold", state="open", after=page[-1].seq, limit=2)
            assert [d.id for d in page + rest] == ["h0", "h3", "h4", "h2"]

    def test_once_keeps_the_first_value(self, db: Db) -> None:
        with db.begin("acme") as tx:
            assert tx.once("nonce", "k", "one", NOW) == "one"
            assert tx.once("nonce", "k", "two", NOW) == "one"
            assert tx.once("link", "k", "two", NOW) == "two"
        with db.begin("other") as tx:
            assert tx.once("nonce", "k", "two", NOW) == "two"

    # transactions

    def test_an_error_undoes_everything(self, db: Db) -> None:
        with db.begin("acme") as tx:
            tx.put("mandate", "m1", {}, at=NOW, by="a")
            receipt(tx)
        with pytest.raises(RuntimeError), db.begin("acme") as tx:  # noqa: PT012
            tx.put("mandate", "m1", {"x": 1}, at=NOW, by="a")
            reserve(tx, intent())
            tx.once("nonce", "k", "v", NOW)
            tx.approve(Approval("d", (), "ann", NOW))
            receipt(tx)
            raise RuntimeError
        with db.begin("acme") as tx:
            d = tx.doc("mandate", "m1")
            assert d is not None and d.version == 1
            assert tx.get("p1") is None and room(tx) == 100_000 and tx.approval("d") is None
            assert tx.once("nonce", "k", "new", NOW) == "new"
            assert tx.receipt_count() == 1 and receipt(tx).body["seq"] == 1
            assert tx.put("mandate", "m1", {}, at=NOW, by="a").seq == 2

    def test_a_read_cannot_write(self, db: Db) -> None:
        with db.begin("acme") as tx:
            reserve(tx, intent())
        writes: list[Callable[[Tx], object]] = [
            lambda tx: tx.put("mandate", "m1", {}, at=NOW, by="a"),
            lambda tx: tx.once("nonce", "k", "v", NOW),
            lambda tx: tx.approve(Approval("d", (), "ann", NOW)),
            lambda tx: tx.release("p1"),
            lambda tx: reserve(tx, intent("p2")),
            receipt,
        ]
        for write in writes:
            with pytest.raises(ImmutableHistoryError), db.begin("acme", write=False) as tx:
                write(tx)

    def test_tenants_share_nothing(self, db: Db) -> None:
        with db.begin("acme") as tx:
            tx.put("hold", "h1", {}, at=NOW, by="a", state="open", ref="m1")
            reserve(tx, intent(reference="INV-1"))
            tx.approve(Approval("d", (), "ann", NOW))
            mine = receipt(tx)
        with db.begin("other", write=False) as tx:  # a tenant nobody has written for
            assert tx.doc("hold", "h1") is None and tx.docs("hold") == []
            assert tx.get("p1") is None and room(tx) == 100_000
            assert len(tx.terms(M, intent("p2", reference="INV-1"), NOW)) == 1
            assert tx.approval("d") is None and tx.receipt(mine.digest) is None
            assert tx.receipts() == () and list(tx.receipt_digests(0)) == []
        assert db.tenants() == ["acme"]
        with db.begin("other") as tx:
            assert receipt(tx).body["seq"] == 0
            reserve(tx, intent(amount=7))  # the same payment id, for someone else
        assert db.tenants() == ["acme", "other"]

    # receipts

    def test_receipts_are_one_chain(self, db: Db) -> None:
        for n in range(4):
            with db.begin("acme") as tx:
                receipt(tx, f"p{n % 2}")
        with db.begin("acme", write=False) as tx:
            chain = tx.receipts()
            assert verify_chain(chain, SIGNER.public) is None and len(chain) == 4
            assert list(tx.receipt_digests(0)) == [r.digest for r in chain]
            assert list(tx.receipt_digests(1, 2)) == [r.digest for r in chain[1:3]]
            assert tx.receipts("p1") == (chain[1], chain[3]) and tx.receipts("none") == ()
            assert tx.receipt(chain[2].digest) == chain[2] and tx.receipt("none") is None
            assert tx.receipt_count() == 4

    @pytest.mark.parametrize("wrong", [{"seq": 5}, {"prev": "0" * 63 + "1"}, {"tenant": "other"}])
    def test_a_receipt_that_does_not_fit_is_refused(self, db: Db, wrong: dict[str, Any]) -> None:
        def make(seq: int, prev: str) -> Receipt:
            good = {"tenant": "acme", "seq": seq, "prev": prev, "intent": {"id": "p1"}}
            return SIGNER.sign(good | wrong)

        with pytest.raises(ValueError, match="chain"), db.begin("acme") as tx:
            tx.append(make)
        with db.begin("acme", write=False) as tx:
            assert tx.receipt_count() == 0

    # spending, across transactions; `tests/pay_store_contract.py` has the rest

    def test_a_budget_is_kept_across_transactions(self, db: Db) -> None:
        for n, state in enumerate(("held", "spent", "released")):
            with db.begin("acme") as tx:
                reserve(tx, intent(f"p{n}", 30_000))
                if state == "spent":
                    tx.commit(f"p{n}", 31_000)
                if state == "released":
                    tx.release(f"p{n}")
        with db.begin("acme") as tx:
            assert room(tx) == 39_000
            with pytest.raises(PayError) as e:
                reserve(tx, intent("p3", 39_001))
            assert e.value.code == "state_amount"
            tx.refund("p1", 1_000)
            tx.refund("p1", 1_000)  # the total so far, heard twice
            reserve(tx, intent("p3", 40_000))
        with db.begin("acme", write=False) as tx:
            assert room(tx) == 0
            s = tx.get("p1")
            assert s and (s.state, s.amount_minor, s.approved_minor, s.refunded_minor) == (
                "spent", 31_000, 30_000, 1_000)  # fmt: skip

    def test_the_sdk_runs_inside_a_transaction(self, db: Db) -> None:
        class Book:
            def terms(self, _: Intent) -> tuple[Term, ...]:
                return (Term("payee", "is", "s1", "record", "vendors"),)

        for n in range(3):
            with db.begin("acme") as tx:
                s = Scrumple(M, facts=[Book()], store=tx, signer=SIGNER, tenant="acme",
                             now=lambda: NOW)  # fmt: skip
                assert s.authorize(intent(f"p{n}", 40_000)).decision.verdict == (
                    "approve" if n < 2 else "stop")  # fmt: skip
        with db.begin("acme", write=False) as tx:
            assert room(tx) == 20_000 and verify_chain(tx.receipts(), SIGNER.public) is None

    def test_overlapping_payments_never_pass_the_budget(self, db: Db) -> None:
        won: list[str] = []
        wrong: list[BaseException] = []

        def work(n: int) -> None:
            try:
                for k in range(5):
                    with db.begin("acme") as tx:
                        with contextlib.suppress(PayError):
                            reserve(tx, intent(f"p{n}-{k}", 9_000))
                            won.append(f"p{n}-{k}")
                        receipt(tx, f"p{n}-{k}")
            except BaseException as e:
                wrong.append(e)

        threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert wrong == [] and len(won) == 11
        with db.begin("acme", write=False) as tx:
            assert room(tx) == 1_000
            assert tx.receipt_count() == 30
            assert verify_chain(tx.receipts(), SIGNER.public) is None

    # signing keys

    def test_keys_are_kept_after_they_retire(self, db: Db) -> None:
        db.add_key("k1", "pub1", 5)
        db.add_key("k2", "pub2", 6)
        db.add_key("k1", "another", 7)
        db.retire_key("k1", 8)
        db.retire_key("k1", 9)  # the first date stands
        db.retire_key("nobody", 9)
        assert [(k.kid, k.public, k.added_at, k.retired_at) for k in db.keys()] == [  # noqa: SIM118
            ("k1", "pub1", 5, 8), ("k2", "pub2", 6, None)]  # fmt: skip
