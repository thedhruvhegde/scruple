"""`SqlDb` keeps the contract on both databases, agrees with the in-memory store on any
sequence of calls, and refuses changes to history."""

from __future__ import annotations

import contextlib
import json
import random
import threading
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import psycopg
import pytest

from scruple.net import store as net_store
from scruple.net.keys import Keyring
from scruple.net.store import SqlDb
from scruple.pay import PayError, Receipt, Store, verify, verify_chain
from scruple.storage import ImmutableHistoryError, SQLiteStorage, StorageError
from scruple.storage.postgres import PostgresStorage, app_role_grants
from tests.net.db_contract import NOW, SIGNER, DbContract, intent, receipt, reserve, room
from tests.net.load_store import AMOUNT, check_books, open_net, set_up, start_worker
from tests.pay_store_contract import StoreContract

House = SQLiteStorage | PostgresStorage
TABLES = ("docs", "spends", "totals", "receipts", "once", "keys", "tenants")


@pytest.fixture(scope="module")
def pg(postgres_url: str) -> Iterator[PostgresStorage]:
    """One schema for the module; each test starts with empty tables."""
    schema = f"n_{uuid.uuid4().hex[:12]}"
    s = PostgresStorage(postgres_url, schema=schema)
    yield s
    s.unsafe_execute(f"DROP SCHEMA {schema} CASCADE")
    s.close()


def empty(s: PostgresStorage) -> None:
    """Only the owner of the tables can do this; the service runs as another role."""
    for t in TABLES:
        s.unsafe_execute(f"ALTER TABLE net_{t} DISABLE TRIGGER USER")
    s.unsafe_execute("TRUNCATE " + ", ".join(f"net_{t}" for t in TABLES))
    for t in TABLES:
        s.unsafe_execute(f"ALTER TABLE net_{t} ENABLE TRIGGER USER")


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def storage(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[House]:
    if request.param == "postgres":
        s = request.getfixturevalue("pg")
        empty(s)
        yield s
        return
    local = SQLiteStorage(str(tmp_path / "net.db"))
    yield local
    local.close()


@pytest.fixture
def db(storage: House) -> Iterator[SqlDb]:
    d = SqlDb.of(storage)
    yield d
    d.close()


class TestSql(DbContract):
    pass


class PerCall:
    """A `pay.Store` over a `Db`: every call is a transaction of its own."""

    def __init__(self, db: SqlDb, tenant: str) -> None:
        self._db, self._tenant = db, tenant

    def __getattr__(self, name: str) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            with self._db.begin(self._tenant) as tx:
                return getattr(tx, name)(*args, **kwargs)

        return call

    def append(self, make: Callable[[int, str], Receipt]) -> Receipt:
        """The shared suite writes one tenant's name in every receipt; ours refuses that."""
        with self._db.begin(self._tenant) as tx:
            return tx.append(lambda seq, prev: SIGNER.sign(
                {**make(seq, prev).body, "tenant": self._tenant}))  # fmt: skip


class TestPayStore(StoreContract):
    @pytest.fixture(autouse=True)
    def _db(self, db: SqlDb) -> None:
        self.db = db

    def make(self) -> Store:
        return cast(Store, PerCall(self.db, f"t-{uuid.uuid4().hex[:12]}"))


# history

CHANGES = [
    "UPDATE net_docs SET body_json = '{}'",
    "UPDATE net_docs SET state = 'approved'",
    "UPDATE net_docs SET latest = 1",
    "DELETE FROM net_docs",
    "UPDATE net_receipts SET body_json = '{}'",
    "DELETE FROM net_receipts",
    "UPDATE net_once SET value = 'x'",
    "DELETE FROM net_once",
    "UPDATE net_spends SET payee = 'mallory'",
    "DELETE FROM net_spends",
    "UPDATE net_keys SET public = 'x'",
    "UPDATE net_keys SET retired_at = NULL",
    "DELETE FROM net_keys",
]


def _some_of_everything(db: SqlDb) -> None:
    db.add_key("k1", "pub", 1)
    db.retire_key("k1", 2)
    with db.begin("acme") as tx:
        tx.put("hold", "h1", {"a": 1}, at=NOW, by="ann", state="open")
        tx.put("hold", "h1", {"a": 2}, at=NOW, by="ann", state="approved")
        tx.once("nonce", "k", "v", NOW)
        reserve(tx, intent())
        receipt(tx)


@pytest.mark.parametrize("sql", CHANGES)
def test_the_database_refuses_to_change_history(storage: House, db: SqlDb, sql: str) -> None:
    _some_of_everything(db)
    with pytest.raises(ImmutableHistoryError):
        storage.unsafe_execute(sql)


@pytest.mark.postgres
def test_the_service_role_can_do_its_work_and_no_more(pg: PostgresStorage) -> None:
    empty(pg)
    role = f"app_{uuid.uuid4().hex[:12]}"
    pg.unsafe_execute(f"CREATE ROLE {role} LOGIN PASSWORD '{role}'")
    pg.unsafe_execute(app_role_grants(role, pg.schema or "public"))
    dsn = psycopg.conninfo.make_conninfo(pg.dsn, user=role, password=role)
    app = PostgresStorage(dsn, schema=pg.schema, create_schema=False)
    db = SqlDb.of(app)
    try:
        _some_of_everything(db)
        with db.begin("acme") as tx:
            tx.commit("p1", 10_000)
            assert room(tx) == 90_000
        for sql in (*CHANGES, "ALTER TABLE net_docs DISABLE TRIGGER ALL", "DROP TABLE net_once",
                    "TRUNCATE net_receipts"):  # fmt: skip
            with pytest.raises(StorageError):
                app.unsafe_execute(sql)
    finally:
        db.close()
        app.close()
        pg.unsafe_execute(f"DROP OWNED BY {role}")
        pg.unsafe_execute(f"DROP ROLE {role}")


# several workers


def test_one_tenant_may_not_keep_every_thread_waiting(
    db: SqlDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(net_store, "WAITERS", 0)
    short = SqlDb.of(SQLiteStorage(":memory:"))
    with pytest.raises(PayError) as e, short.begin("acme"):
        pass
    assert e.value.code == "busy"
    with short.begin("acme", write=False):
        pass


def _second(storage: House) -> SqlDb:
    """Another process's view of the same database."""
    if isinstance(storage, PostgresStorage):
        return SqlDb.of(storage)
    return SqlDb.of(SQLiteStorage(storage.path))


def test_two_workers_share_one_budget_and_one_chain(storage: House) -> None:
    workers = [SqlDb.of(storage), _second(storage)]
    wrong: list[BaseException] = []
    won: list[str] = []

    def work(db: SqlDb, n: int) -> None:
        try:
            for k in range(12):
                with db.begin("acme") as tx:
                    receipt(tx, f"{n}-{k}")
                    if room(tx) >= 9_000:
                        reserve(tx, intent(f"{n}-{k}", 9_000))
                        won.append(f"{n}-{k}")
        except BaseException as e:
            wrong.append(e)

    threads = [threading.Thread(target=work, args=(w, n)) for n, w in enumerate(workers * 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert wrong == [] and len(won) == 11
    with workers[1].begin("acme", write=False) as tx:
        assert room(tx) == 1_000
        assert verify_chain(tx.receipts(), SIGNER.public) is None and tx.receipt_count() == 48
    for w in workers:
        w.close()


def test_waiting_too_long_says_busy(storage: House, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(net_store, "WAIT_S", 0.05)
    first, second = SqlDb.of(storage), _second(storage)
    if not isinstance(storage, PostgresStorage):
        second._connect().execute("PRAGMA busy_timeout = 50")
    with first.begin("acme") as tx:
        reserve(tx, intent())
        for other in (second, first):  # another process, then this one
            with pytest.raises(PayError) as e, other.begin("acme"):
                pass
            assert e.value.code == "busy"
    with second.begin("acme") as tx:  # and nothing stays stuck
        assert room(tx) == 90_000
    first.close()
    second.close()


@pytest.mark.postgres
def test_a_busy_tenant_holds_up_nobody_else(pg: PostgresStorage) -> None:
    empty(pg)
    db = SqlDb.of(pg, size=2)
    with db.begin("acme") as tx:
        reserve(tx, intent())
        with db.begin("acme", write=False) as seen:  # a read sees what was committed
            assert seen.get("p1") is None
        with db.begin("other") as tx2:
            reserve(tx2, intent())
    db.close()


@pytest.mark.postgres
def test_a_lost_connection_costs_one_call(pg: PostgresStorage) -> None:
    empty(pg)
    db = SqlDb.of(pg)
    with db.begin("acme") as tx:
        reserve(tx, intent())
    pg.unsafe_execute(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        "WHERE pid <> pg_backend_pid() AND datname = current_database()"
    )
    with pytest.raises(StorageError), db.begin("acme"):
        pass
    with db.begin("acme", write=False) as tx:
        assert room(tx) == 90_000
    db.close()


def test_a_swallowed_error_cannot_lose_a_payment_silently(storage: House, db: SqlDb) -> None:
    """After one failed statement PostgreSQL turns COMMIT into a rollback and says nothing."""
    if not isinstance(storage, PostgresStorage):
        pytest.skip("SQLite undoes only the failed statement")
    with pytest.raises(StorageError), db.begin("acme") as tx:  # noqa: PT012
        reserve(tx, intent())
        with contextlib.suppress(StorageError):
            tx.once("nonce", "k", "v", 2**70)
    with db.begin("acme", write=False) as tx:
        assert tx.get("p1") is None


@pytest.mark.slow
@pytest.mark.postgres
def test_killed_workers_leave_everything_or_nothing(postgres_url: str) -> None:
    """Workers are killed (SIGKILL) while they answer. Every answer they gave is stored, the
    receipts are one chain, the totals are right, and the budget is never passed."""
    name = f"k_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(postgres_url, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
    dsn = psycopg.conninfo.make_conninfo(postgres_url, dbname=name)
    try:
        PostgresStorage(dsn).close()
        net = open_net(dsn)
        budget = 400 * AMOUNT
        set_up(net, "t0", total=budget, period_ms=None)
        pick, told = random.Random(7), []
        for n in range(6):
            pair = [start_worker(dsn, f"w{n}{k}", ["t0"], seconds=60) for k in "ab"]
            for p in pair:
                assert p.stdout is not None
                told += [p.stdout.readline() for _ in range(pick.randint(20, 60))]
                p.kill()
                told += [line for line in p.communicate()[0].splitlines(True) if line[-1] == "\n"]
        answers = [json.loads(line) for line in told]
        assert {a[2] for a in answers} == {"approved", "stopped"}
        assert check_books(dsn, "t0", budget) >= len(answers)
        with net.db.begin("t0", write=False) as tx:
            for _, id, said, _ in answers:
                doc = tx.doc("authorization", id)
                assert doc is not None and doc.state == said and len(tx.receipts(id)) == 1
        net.db.close()
    finally:
        with psycopg.connect(postgres_url, autocommit=True) as c:
            c.execute(f"DROP DATABASE {name} WITH (FORCE)")


def test_a_receipt_still_verifies_after_its_key_was_replaced(storage: House) -> None:
    before = SqlDb.of(storage)
    first = Keyring(before, [b"a" * 32], NOW)
    with before.begin("acme") as tx:
        tx.append(lambda seq, prev: first.signer.sign(
            {"tenant": "acme", "seq": seq, "prev": prev, "intent": {"id": "p1"}}))  # fmt: skip
    before.close()

    after = SqlDb.of(storage)  # every worker restarts with the new key in front
    second = Keyring(after, [b"b" * 32, b"a" * 32], NOW + 1)
    with after.begin("acme", write=False) as tx:
        (old,) = tx.receipts()
    public = second.public(old.kid)
    assert public is not None and verify(old, public)
    assert [k.retired_at for k in after.keys()] == [NOW + 1, None]  # noqa: SIM118
    with pytest.raises(PayError):  # a retired key may not sign again
        Keyring(after, [b"a" * 32], NOW + 2)
    after.close()
