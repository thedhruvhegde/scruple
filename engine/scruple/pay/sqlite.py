"""The store for one machine: one SQLite file, safe with several threads and processes.

    Scrumple(mandate, store=SqliteStore("payments.db"), signer=Signer.from_file("receipts.key"))

Every change is on disk before the call returns, so a crash or a power cut loses nothing that
was answered. Use a local disk: SQLite's locks do not work on most network drives. Keep the
file private. It holds full account references, which receipts only show masked."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from .canon import canonical, parse
from .model import Intent, Mandate, PayError, Term
from .receipt import GENESIS, Receipt
from .state import (
    FOREVER,
    NEVER,
    NONE,
    Approval,
    Spend,
    moved,
    opened,
    reference_key,
    refuse,
    repeated,
    returned,
    spending_terms,
    units,
)

WAIT_S = 10.0
VERSION = 2
SPEND = ("intent", "digest", "mandate", "payee", "reference", "amount_minor", "at", "state",
         "approved_minor", "refunded_minor", "currency", "account", "scale")  # fmt: skip
# added in version 2. Payments a person let through although no record fitted their reference
UNNAMED = """CREATE TABLE unnamed (
    tenant TEXT, payee TEXT, intent TEXT, PRIMARY KEY (tenant, payee, intent)) WITHOUT ROWID"""
TABLES = (
    UNNAMED,
    """CREATE TABLE spends (
    tenant TEXT, intent TEXT, digest TEXT, mandate TEXT, payee TEXT, reference TEXT,
    amount_minor INTEGER, at INTEGER, state TEXT, approved_minor INTEGER,
    refunded_minor INTEGER, currency TEXT, account TEXT, scale INTEGER,
    reference_key TEXT, net INTEGER, counts_at INTEGER,
    PRIMARY KEY (tenant, intent)) WITHOUT ROWID""",
    "CREATE INDEX spends_line ON spends (tenant, mandate, counts_at, net)",
    "CREATE INDEX spends_paid ON spends (tenant, payee, reference_key, net)",
    # the running total of everything in `spends` with counts_at > start, for one period
    """CREATE TABLE windows (
    tenant TEXT, mandate TEXT, period INTEGER, start INTEGER, money INTEGER, payments INTEGER,
    PRIMARY KEY (tenant, mandate, period)) WITHOUT ROWID""",
    """CREATE TABLE approvals (
    tenant TEXT, intent_digest TEXT, body TEXT, PRIMARY KEY (tenant, intent_digest))""",
    """CREATE TABLE receipts (
    tenant TEXT, seq INTEGER, intent TEXT, digest TEXT, body TEXT, kid TEXT, signature TEXT,
    PRIMARY KEY (tenant, seq))""",
    "CREATE INDEX receipts_intent ON receipts (tenant, intent, seq)",
)


class SqliteStore:
    """Keeps every promise `MemoryStore` keeps, and keeps them after a crash. Several tenants
    may share a file and never see each other. Raises `store_busy` when other processes hold
    the file for too long: nothing was changed, so try again with the same payment id."""

    def __init__(self, path: str | Path, tenant: str = "local") -> None:
        self._path, self._tenant = os.path.abspath(path), tenant
        self._lock = threading.Lock()  # SQLite has one writer, so one connection is enough
        self._db: sqlite3.Connection | None = None
        _stores.add(self)
        with self._tx():
            pass

    def _open(self) -> sqlite3.Connection:
        try:
            return _connect(self._path)
        except sqlite3.Error as e:
            if _busy(e):
                raise
            raise PayError("store_open", f"Cannot keep payments in {self._path}: {e}") from e

    @contextmanager
    def _tx(self, write: bool = True) -> Iterator[sqlite3.Connection]:
        busy = PayError("store_busy", "The payment store is busy; try again with the same id")
        if not self._lock.acquire(timeout=WAIT_S):
            raise busy
        try:
            db = self._db = self._db or self._open()
            with _transaction(db, write):
                yield db
        except sqlite3.OperationalError as e:
            if _busy(e):
                raise busy from e
            raise
        finally:
            self._lock.release()

    def _get(self, db: sqlite3.Connection, intent_id: str) -> Spend | None:
        row = db.execute(
            "SELECT * FROM spends WHERE tenant=? AND intent=?", (self._tenant, intent_id)
        ).fetchone()
        return None if row is None else Spend(**dict(zip(SPEND, row[1:], strict=False)))

    def _save(self, db: sqlite3.Connection, old: Spend | None, new: Spend) -> Spend:
        key = None if new.reference is None else reference_key(new.reference)
        db.execute("INSERT OR REPLACE INTO spends VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (self._tenant, *(getattr(new, c) for c in SPEND),
                    key, new.net_minor, new.counts_at))  # fmt: skip
        for s, sign in ((old, -1), (new, 1)):
            if s is not None and s.counts_at is not None:
                db.execute("UPDATE windows SET money=money+?, payments=payments+? "
                           "WHERE tenant=? AND mandate=? AND start<?",
                           (sign * s.net_minor, sign, self._tenant, s.mandate,
                            s.counts_at))  # fmt: skip
        return new

    def _terms(
        self, db: sqlite3.Connection, m: Mandate, i: Intent, now: int, owed: int | None,
        me: Spend | None, keep: bool = False,
    ) -> tuple[Term, ...]:  # fmt: skip
        who, period = (self._tenant, m.id), -1 if m.period_ms is None else m.period_ms
        since = NEVER if m.period_ms is None else now - m.period_ms
        was, spent, count = db.execute(
            "SELECT start, money, payments FROM windows WHERE tenant=? AND mandate=? AND period=?",
            (*who, period)).fetchone() or (FOREVER, 0, 0)  # fmt: skip
        if since != was:  # move the start, and count only what passes it
            money, n = db.execute(
                "SELECT COALESCE(SUM(net), 0), COUNT(*) FROM spends "
                "WHERE tenant=? AND mandate=? AND counts_at>? AND counts_at<=?",
                (*who, min(was, since), max(was, since))).fetchone()  # fmt: skip
            sign = 1 if since < was else -1
            spent, count = spent + sign * money, count + sign * n
            if keep:
                db.execute("INSERT OR REPLACE INTO windows VALUES (?,?,?,?,?,?)",
                           (*who, period, since, spent, count))  # fmt: skip
        if me and me.mandate == m.id and me.counts_at is not None and me.counts_at > since:
            spent, count = spent - me.net_minor, count - 1  # leave this payment out
        paid = other = 0
        if i.reference is not None:
            unit = units(i.currency, i.scale)
            for net, currency, scale in db.execute(
                "SELECT SUM(net), currency, scale FROM spends WHERE tenant=? AND payee=? "
                "AND reference_key=? AND intent<>? GROUP BY currency, scale",
                (self._tenant, i.payee, reference_key(i.reference), i.id),
            ):
                if units(currency, scale) == unit:
                    paid += net
                else:
                    other += net
        return spending_terms(m, i, spent=spent, count=count, paid=paid, owed=owed, other=other)

    def terms(
        self, mandate: Mandate, intent: Intent, now: int, *, owed: int | None = None
    ) -> tuple[Term, ...]:
        with self._tx(write=False) as db:
            return self._terms(db, mandate, intent, now, owed, self._get(db, intent.id))

    def reserve(
        self,
        mandate: Mandate,
        intent: Intent,
        digest: str,
        now: int,
        *,
        owed: int | None = None,
        waived: frozenset[str] = NONE,
    ) -> Spend:
        with self._tx() as db:
            old = self._get(db, intent.id)
            if (again := repeated(old, digest)) is not None:
                return again
            refuse(mandate, intent, self._terms(db, mandate, intent, now, owed, old, True), waived)
            if "reference" in waived:
                db.execute("INSERT OR IGNORE INTO unnamed VALUES (?,?,?)",
                           (self._tenant, intent.payee, intent.id))  # fmt: skip
            return self._save(db, old, opened(mandate, intent, digest, now, fresh=old is None))

    def _change(self, intent_id: str, change: Callable[[Spend], Spend]) -> Spend:
        with self._tx() as db:
            s = self._get(db, intent_id)
            if s is None:
                raise PayError("unknown_intent", "Nothing was reserved for this payment")
            return self._save(db, s, change(s))

    def commit(self, intent_id: str, amount_minor: int, at: int | None = None) -> Spend:
        return self._change(intent_id, lambda s: moved(s, "spent", amount_minor, at))

    def refund(self, intent_id: str, total_minor: int) -> Spend:
        return self._change(intent_id, lambda s: returned(s, total_minor))

    def release(self, intent_id: str) -> Spend:
        return self._change(intent_id, lambda s: moved(s, "released"))

    def get(self, intent_id: str) -> Spend | None:
        with self._tx(write=False) as db:
            return self._get(db, intent_id)

    def paid(self, payee: str, reference: str) -> int:
        """What this payee got or is getting for this reference, less what came back."""
        with self._tx(write=False) as db:
            total: int = db.execute(
                "SELECT COALESCE(SUM(net), 0) FROM spends "
                "WHERE tenant=? AND payee=? AND reference_key=?",
                (self._tenant, payee, reference_key(reference)),
            ).fetchone()[0]
            return total

    def unnamed(self, payee: str) -> tuple[Spend, ...]:
        """Payments a person let through although no record fitted their reference."""
        with self._tx(write=False) as db:
            ids = db.execute("SELECT intent FROM unnamed WHERE tenant=? AND payee=?",
                             (self._tenant, payee)).fetchall()  # fmt: skip
            found = [self._get(db, id) for (id,) in ids]
        return tuple(s for s in found if s is not None and s.net_minor > 0)

    def approve(self, approval: Approval) -> None:
        with self._tx() as db:
            db.execute(
                "INSERT OR REPLACE INTO approvals VALUES (?,?,?)",
                (self._tenant, approval.intent_digest, canonical(approval).decode()),
            )

    def approval(self, intent_digest: str) -> Approval | None:
        with self._tx(write=False) as db:
            row = db.execute("SELECT body FROM approvals WHERE tenant=? AND intent_digest=?",
                             (self._tenant, intent_digest)).fetchone()  # fmt: skip
        return None if row is None else parse(Approval, json.loads(row[0]))

    def append(self, make: Callable[[int, str], Receipt]) -> Receipt:
        with self._tx() as db:
            last = db.execute("SELECT seq, digest FROM receipts WHERE tenant=? "
                              "ORDER BY seq DESC LIMIT 1", (self._tenant,)).fetchone()  # fmt: skip
            seq, prev = (last[0] + 1, last[1]) if last else (0, GENESIS)
            r = make(seq, prev)
            body = canonical(r.body)
            db.execute("INSERT INTO receipts VALUES (?,?,?,?,?,?,?)",
                       (self._tenant, seq, r.body["intent"]["id"], hashlib.sha256(body).hexdigest(),
                        body.decode(), r.kid, r.signature))  # fmt: skip
            return r

    def receipts(self, intent_id: str | None = None) -> tuple[Receipt, ...]:
        what = "SELECT body, kid, signature FROM receipts WHERE tenant=?"
        with self._tx(write=False) as db:
            rows = (
                db.execute(what + " ORDER BY seq", (self._tenant,))
                if intent_id is None
                else db.execute(what + " AND intent=? ORDER BY seq", (self._tenant, intent_id))
            ).fetchall()
        return tuple(Receipt(json.loads(body), kid, sig) for body, kid, sig in rows)

    def close(self) -> None:
        """Let go of the file. The next call opens it again."""
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None


def _busy(e: sqlite3.Error) -> bool:
    return getattr(e, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_BUSY


def _connect(path: str) -> sqlite3.Connection:
    new = not os.path.exists(path)
    db = sqlite3.connect(path, timeout=WAIT_S, isolation_level=None, check_same_thread=False)
    try:
        if new:
            os.chmod(path, 0o600)
        _use_wal(db)
        db.execute("PRAGMA synchronous=FULL")
        if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
            _create(db, path)
    except BaseException:
        db.close()
        raise
    return db


def _use_wal(db: sqlite3.Connection) -> None:
    """When several processes open a new file at once, SQLite fails here without waiting."""
    end = time.monotonic() + WAIT_S
    while True:
        try:
            db.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as e:
            if not _busy(e) or time.monotonic() > end:
                raise
        time.sleep(0.005)


@contextmanager
def _transaction(db: sqlite3.Connection, write: bool) -> Iterator[None]:
    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def _create(db: sqlite3.Connection, path: str) -> None:
    with _transaction(db, True):
        found = db.execute("PRAGMA user_version").fetchone()[0]  # another process may be first
        if found == 1:
            db.execute(UNNAMED)
        elif found not in (0, VERSION):
            raise PayError("store_version", f"{path} was written by another version of Scrumple")
        if found == 0:
            for sql in TABLES:
                db.execute(sql)
        db.execute(f"PRAGMA user_version={VERSION}")


# SQLite must not be open across a fork: the child would believe it holds its parent's locks.
# So every store lets go of its file first, and each side opens it again when it needs it. This
# follows SQLite's documentation: our fork test passes without it, so it proves nothing here.
_stores: weakref.WeakSet[SqliteStore] = weakref.WeakSet()
_paused: list[SqliteStore] = []


def _pause() -> None:
    for s in list(_stores):
        s._lock.acquire()
        _paused.append(s)
        if s._db is not None:
            s._db.close()
            s._db = None


def _resume() -> None:
    while _paused:
        _paused.pop()._lock.release()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(before=_pause, after_in_parent=_resume, after_in_child=_resume)
