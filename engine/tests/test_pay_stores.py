"""The store contract on both stores of the light package, and what only a file can do."""

from __future__ import annotations

import multiprocessing
import os
import sqlite3
import stat
import tempfile
from contextlib import suppress
from dataclasses import replace
from multiprocessing.synchronize import Barrier
from pathlib import Path
from typing import Any

import pytest

from scruple.pay import (
    Intent,
    MemoryStore,
    Outcome,
    PayError,
    Scrumple,
    Signer,
    Term,
    sqlite,
    verify_chain,
)
from scruple.pay.sqlite import SqliteStore
from tests.pay_store_contract import (
    NOW,
    M,
    StoreContract,
    left,
    paid,
    pay,
    receipt,
    refused,
    reserve,
)


class TestMemory(StoreContract):
    def make(self) -> MemoryStore:
        return MemoryStore()


class TestSqlite(StoreContract):
    def setup_method(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.n = 0

    def teardown_method(self) -> None:
        self.dir.cleanup()

    def make(self) -> SqliteStore:
        self.n += 1
        return SqliteStore(Path(self.dir.name) / f"{self.n}.db")


class Known:
    def terms(self, i: Intent) -> tuple[Term, ...]:
        return (Term("payee", "is", "s1", "record", "vendor master"),)


class Rail:
    """Loses the answer of its first payment, as a bank with a bad line would."""

    name = "test"

    def __init__(self) -> None:
        self.paid: dict[str, int] = {}
        self.down = True

    def pay(self, i: Intent) -> Outcome:
        self.paid[i.id] = self.paid.get(i.id, 0) + 1
        if self.down:
            raise TimeoutError
        return Outcome(i.id, "succeeded", i.amount_minor, i.currency)

    def status(self, intent_id: str) -> Outcome | None:
        if self.down:
            raise TimeoutError
        return Outcome(intent_id, "succeeded", 10_000, "USD") if intent_id in self.paid else None

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        return Outcome(intent_id, "refunded", amount_minor)


def test_a_restart_goes_on_where_it_stopped(tmp_path: Path) -> None:
    rail = Rail()

    def start() -> Scrumple:
        return Scrumple(replace(M, ask_over_minor=20_000), rail, [Known()],
                        store=SqliteStore(tmp_path / "p.db"), now=lambda: NOW,
                        signer=Signer.from_file(tmp_path / "key"))  # fmt: skip

    first = start().pay(pay())
    assert first.outcome is not None and first.outcome.status == "unknown"
    held = start().pay(pay("big", 30_000))
    start().approve(held, "dana")
    rail.down = False
    assert start().pay(pay()).paid and rail.paid == {"p1": 1}  # asked, did not pay again
    assert start().pay(pay("big", 30_000)).receipt.body["approved_by"] == "dana"
    c = start()
    assert left(c.store) == 60_000
    assert verify_chain(c.receipts, c.signer.public) is None
    assert [r.body["seq"] for r in c.receipts] == list(range(len(c.receipts)))


def test_tenants_in_one_file_never_see_each_other(tmp_path: Path) -> None:
    a, b = (SqliteStore(tmp_path / "p.db", t) for t in ("a", "b"))
    paid(a, pay(reference="INV-1"))
    a.append(receipt("p1"))
    assert b.get("p1") is None and b.receipts() == () and left(b) == 100_000
    assert reserve(b, pay("p1", 5, reference="INV-1")).fresh
    assert b.append(receipt("p1")).body["seq"] == 0
    assert left(a) == 90_000


def _spend(path: Path, n: int, shared: SqliteStore | None) -> None:
    s = shared or SqliteStore(path)
    for k in range(40):
        with suppress(PayError):  # the budget ends before the payments do
            if reserve(s, pay(f"{n}-{k}", 1_000)).fresh:
                s.append(receipt(f"{n}-{k}"))


@pytest.mark.parametrize("how", ["fork", "spawn"])
def test_processes_share_one_budget_and_one_chain(
    tmp_path: Path, how: str
) -> None:
    """With fork the children also use the store object their parent had open."""
    path = tmp_path / "p.db"
    shared = SqliteStore(path) if how == "fork" else None
    if shared:
        reserve(shared, pay("parent", 1_000))
    ctx: Any = multiprocessing.get_context(how)
    children = [ctx.Process(target=_spend, args=(path, n, shared)) for n in range(3)]
    for p in children:
        p.start()
    _spend(path, 9, shared)
    for p in children:
        p.join()
    assert [p.exitcode for p in children] == [0, 0, 0]
    s = SqliteStore(path)
    assert left(s) == 0 and len(s.receipts()) == (99 if shared else 100)
    assert verify_chain(s.receipts(), Signer.from_seed(b"contract").public) is None


def _open(path: Path, start: Barrier) -> None:
    start.wait()
    SqliteStore(path).close()


def test_processes_may_open_a_new_file_at_the_same_moment(tmp_path: Path) -> None:
    ctx = multiprocessing.get_context("fork")
    for n in range(8):
        start = ctx.Barrier(4)
        children = [ctx.Process(target=_open, args=(tmp_path / f"{n}", start)) for _ in range(4)]
        for p in children:
            p.start()
        for p in children:
            p.join()
        assert [p.exitcode for p in children] == [0] * 4


def test_a_file_held_by_someone_else_is_busy_not_broken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sqlite, "WAIT_S", 0.0)
    s = SqliteStore(tmp_path / "p.db")
    other = sqlite3.connect(tmp_path / "p.db", isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    refused("store_busy", lambda: reserve(s, pay()))
    assert left(s) == 100_000  # reading does not wait
    other.execute("ROLLBACK")
    assert reserve(s, pay()).fresh
    other.close()


def test_the_file_is_private_closes_and_has_a_version(tmp_path: Path) -> None:
    path = tmp_path / "p.db"
    s = SqliteStore(path)
    reserve(s, pay())
    assert {stat.S_IMODE(f.stat().st_mode) for f in tmp_path.iterdir()} == {0o600}
    s.close()
    assert [f.name for f in tmp_path.iterdir()] == ["p.db"]
    assert s.get("p1") is not None  # opens again by itself
    s.close()
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version=99")
    db.close()
    refused("store_version", lambda: SqliteStore(path))
    refused("store_open", lambda: SqliteStore(tmp_path / "missing" / "p.db"))
    (tmp_path / "note").write_text("not a database, only a long enough text file " * 20)
    refused("store_open", lambda: SqliteStore(tmp_path / "note"))


def test_a_key_file_is_made_once_and_kept_private(tmp_path: Path) -> None:
    path = tmp_path / "key"
    assert Signer.from_file(path).kid == Signer.from_file(path).kid
    assert [f.name for f in tmp_path.iterdir()] == ["key"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    os.chmod(path, 0o644)
    refused("open_key", lambda: Signer.from_file(path))
    os.chmod(path, 0o600)
    path.write_bytes(b"short")
    refused("bad_key", lambda: Signer.from_file(path))


def test_watch_mode_counts_what_it_lets_through() -> None:
    rail = Rail()
    rail.down = False
    c = Scrumple(replace(M, total_minor=15_000), rail, [Known()], mode="watch", now=lambda: NOW)
    assert c.pay(pay()).paid and c.pay(pay("p2")).paid
    spend = c.store.get("p2")
    assert spend is not None and spend.state == "spent"
