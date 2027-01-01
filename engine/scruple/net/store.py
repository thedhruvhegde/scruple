"""`Db` on PostgreSQL and SQLite. Tables: `scruple.storage.net`.

A write locks its tenant's row before it reads anything, so what it read is still true when it
commits: two payments cannot both take the last of a budget, and the receipts form one chain.
Writes for different tenants do not wait for each other on PostgreSQL. On SQLite, which is for
local use, every write waits for the one before.

A `StorageError` during commit can mean that the commit happened. Ask again with the same
payment id, and the stored answer comes back."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import replace
from typing import Any, cast

from scruple.pay import Approval, Intent, Mandate, PayError, Receipt, Spend, Term, parse, plain
from scruple.pay.decide import places
from scruple.pay.receipt import GENESIS
from scruple.pay.state import (
    NONE,
    moved,
    opened,
    reference_key,
    refuse,
    repeated,
    returned,
    spending_terms,
)
from scruple.storage.base import ImmutableHistoryError, StorageError
from scruple.storage.lazy import Dialect, connection_of, ensure_tables
from scruple.storage.net import SQLITE_DDL
from scruple.storage.sql import Connection, Params, Row

from .facts import link, linked
from .model import Body, Doc, Kind, PublicKey

WAIT_S = 5
WAITERS = 10  # a web server answers on about 40 threads, and one tenant may not take them all
HOUR = 3_600_000
LIFE = -1  # the row of `net_totals` that covers every hour
_SPEND = ("intent", "digest", "mandate", "payee", "reference", "amount_minor", "at", "state",
          "approved_minor", "refunded_minor", "currency", "scale", "account")  # fmt: skip


def _json(x: Any) -> str:
    return json.dumps(plain(x), separators=(",", ":"))


class SqlTx:
    """Every statement names the tenant, so a caller cannot reach another tenant's rows."""

    def __init__(self, conn: Connection, tenant: str, dialect: Dialect, write: bool) -> None:
        self._conn, self.tenant, self._write = conn, tenant, write
        # nobody else changes what this transaction has read, so it reads each row once
        self._docs: dict[tuple[str, str], Doc | None] = {}
        self._spends: dict[str, Spend | None] = {}
        self._signed: dict[str, Receipt] = {}
        if dialect == "postgres" and not write:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        lock = " FOR UPDATE" if dialect == "postgres" and write else ""
        find = f"SELECT seq, receipts, head FROM net_tenants WHERE tenant_id=?{lock}"  # noqa: S608  # constant text; values are bound  # nosec B608
        rows = self._all(find, tenant)
        if not rows and write:
            self._do("INSERT INTO net_tenants (tenant_id, head) VALUES (?,?) "
                     "ON CONFLICT DO NOTHING", tenant, GENESIS)  # fmt: skip
            rows = self._all(find, tenant)
        row: Row = rows[0] if rows else {"seq": 0, "receipts": 0, "head": GENESIS}
        self._seq, self._count, self._head = row["seq"], row["receipts"], row["head"]

    def finish(self) -> None:
        """Runs even when nothing changed: if a caller swallowed a failed statement, this one
        fails too, where PostgreSQL would answer the COMMIT with a silent rollback."""
        self._do("UPDATE net_tenants SET seq=?, receipts=?, head=? WHERE tenant_id=?",
                 self._seq, self._count, self._head, self.tenant)  # fmt: skip

    def _all(self, sql: str, *params: object) -> list[Row]:
        return self._conn.query(sql, params)

    def _do(self, sql: str, *params: object) -> None:
        if not self._write:
            raise ImmutableHistoryError("this transaction only reads")
        self._conn.execute(sql, params)

    # documents

    def put(
        self, kind: Kind, id: str, body: Body, *, at: int, by: str, state: str = "", ref: str = ""
    ) -> Doc:
        old = self.doc(kind, id)
        if old is not None:
            self._do("UPDATE net_docs SET latest=0 WHERE tenant_id=? AND kind=? AND id=? "
                     "AND version=?", self.tenant, kind, id, old.version)  # fmt: skip
        version, text = old.version + 1 if old else 1, _json(body)
        self._do("INSERT INTO net_docs (tenant_id, kind, id, version, seq, body_json, at, actor, "
                 "state, ref) VALUES (?,?,?,?,?,?,?,?,?,?)", self.tenant, kind, id, version,
                 self._seq + 1, text, at, by, state, ref)  # fmt: skip
        self._seq += 1
        d = Doc(kind, id, version, self._seq, json.loads(text), at, by, state, ref)
        self._docs[kind, id] = d
        return d

    def doc(self, kind: Kind, id: str) -> Doc | None:
        if (kind, id) not in self._docs:
            rows = self._all("SELECT * FROM net_docs WHERE tenant_id=? AND kind=? AND id=? "
                             "ORDER BY version DESC LIMIT 1", self.tenant, kind, id)  # fmt: skip
            self._docs[kind, id] = _doc(rows[0]) if rows else None
        return self._docs[kind, id]

    def docs(
        self,
        kind: Kind,
        *,
        state: str | None = None,
        ref: str | None = None,
        after: int = 0,
        limit: int = 100,
    ) -> list[Doc]:
        given = [(c, v) for c, v in (("state", state), ("ref", ref)) if v is not None]
        also = "".join(f" AND {c}=?" for c, _ in given)
        rows = self._all(
            f"SELECT * FROM net_docs WHERE latest=1 AND tenant_id=? AND kind=?{also} "  # noqa: S608  # column names are the two above; values are bound  # nosec B608
            "AND seq>? ORDER BY seq LIMIT ?",
            self.tenant, kind, *(v for _, v in given), after, limit)  # fmt: skip
        return [_doc(r) for r in rows]

    def once(self, purpose: str, key: str, value: str, at: int) -> str:
        self._do("INSERT INTO net_once (tenant_id, purpose, key, value, at) VALUES (?,?,?,?,?) "
                 "ON CONFLICT DO NOTHING", self.tenant, purpose, key, value, at)  # fmt: skip
        rows = self._all("SELECT value FROM net_once WHERE tenant_id=? AND purpose=? AND key=?",
                         self.tenant, purpose, key)  # fmt: skip
        return cast(str, rows[0]["value"])

    def approve(self, approval: Approval) -> None:
        self.put("approval", approval.intent_digest, plain(approval), at=approval.at,
                 by=approval.by)  # fmt: skip

    def approval(self, intent_digest: str) -> Approval | None:
        d = self.doc("approval", intent_digest)
        return parse(Approval, d.body) if d else None

    # receipts

    def append(self, make: Callable[[int, str], Receipt]) -> Receipt:
        r = make(self._count, self._head)
        if [r.body.get(k) for k in ("seq", "prev", "tenant")] != [
            self._count, self._head, self.tenant]:  # fmt: skip
            raise ValueError("this receipt does not belong at the end of this tenant's chain")
        head = r.digest
        self._do("INSERT INTO net_receipts (tenant_id, seq, digest, intent, body_json, kid, "
                 "signature) VALUES (?,?,?,?,?,?,?)", self.tenant, self._count, head,
                 r.body["intent"]["id"], _json(r.body), r.kid, r.signature)  # fmt: skip
        self._count, self._head, self._signed[head] = self._count + 1, head, r
        return r

    def _receipts(self, where: str = "", *params: object) -> tuple[Receipt, ...]:
        rows = self._all(
            f"SELECT body_json, kid, signature FROM net_receipts WHERE tenant_id=?{where} "  # noqa: S608  # constant text; values are bound  # nosec B608
            "ORDER BY seq", self.tenant, *params)  # fmt: skip
        return tuple(Receipt(json.loads(r["body_json"]), r["kid"], r["signature"]) for r in rows)

    def receipts(self, intent_id: str | None = None) -> tuple[Receipt, ...]:
        return self._receipts() if intent_id is None else self._receipts(" AND intent=?", intent_id)

    def receipt(self, digest: str) -> Receipt | None:
        found = self._signed.get(digest)
        return found or next(iter(self._receipts(" AND digest=?", digest)), None)

    def receipt_count(self) -> int:
        return cast(int, self._count)

    def receipt_digests(self, start: int, limit: int = 10_000) -> Sequence[str]:
        rows = self._all("SELECT digest FROM net_receipts WHERE tenant_id=? AND seq>=? "
                         "ORDER BY seq LIMIT ?", self.tenant, start, limit)  # fmt: skip
        return [r["digest"] for r in rows]

    # spending

    def get(self, intent_id: str) -> Spend | None:
        if intent_id not in self._spends:
            rows = self._all("SELECT * FROM net_spends WHERE tenant_id=? AND intent=?",
                             self.tenant, intent_id)  # fmt: skip
            self._spends[intent_id] = Spend(**{c: rows[0][c] for c in _SPEND}) if rows else None
        return self._spends[intent_id]

    def terms(
        self, mandate: Mandate, intent: Intent, now: int, *, owed: int | None = None
    ) -> tuple[Term, ...]:
        m, i, t = mandate, intent, self.tenant
        totals = ("SELECT minor, payments AS n, 0 AS paid, 0 AS other FROM net_totals "
                  "WHERE tenant_id=? AND ")  # fmt: skip
        net = "amount_minor - refunded_minor"
        live = "FROM net_spends WHERE tenant_id=? AND intent<>? AND state<>'released' AND "
        since = -1 if m.period_ms is None else max(now - m.period_ms, -1)
        hour = since // HOUR
        if m.period_ms is None:
            parts = [(totals + "mandate=? AND hour=?", [t, m.id, LIFE])]
        else:
            # whole hours from the totals, then the first, cut hour, then older open payments
            parts = [
                (totals + "mandate=? AND hour>?", [t, m.id, hour]),
                (f"SELECT {net}, 1, 0, 0 {live} mandate=? AND at>? AND at<?",
                 [t, i.id, m.id, since, (hour + 1) * HOUR]),
                (f"SELECT {net}, 1, 0, 0 {live} mandate=? AND at<=? AND state='held'",
                 [t, i.id, m.id, since]),
            ]  # fmt: skip
        if i.reference is not None:
            # what was paid in other units cannot be added, only noticed
            same = "currency=? AND COALESCE(scale, ?)=?"
            usual, unit = places(i.currency), places(i.currency, i.scale)
            for columns, where in (("0, 0, {}, 0", same), ("0, 0, 0, {}", f"NOT ({same})")):
                parts.append((
                    f"SELECT {columns.format(net)} {live} payee=? AND reference_key=? AND {where}",
                    [t, i.id, i.payee, reference_key(i.reference), i.currency, usual, unit],
                ))  # fmt: skip
        found = self._all(
            "SELECT SUM(minor) AS minor, SUM(n) AS n, SUM(paid) AS paid, SUM(other) AS other FROM ("  # noqa: S608  # constant text; values are bound  # nosec B608
            + " UNION ALL ".join(sql for sql, _ in parts) + ") x",
            *(p for _, params in parts for p in params))[0]  # fmt: skip
        spent, count, paid, other = (int(found[c] or 0) for c in ("minor", "n", "paid", "other"))
        me = self.get(i.id)
        # the totals cannot leave this payment out, so take it off again
        if me and me.state != "released" and me.mandate == m.id and (
            m.period_ms is None or me.at // HOUR > hour):  # fmt: skip
            spent, count = spent - me.net_minor, count - 1
        return spending_terms(m, i, spent=spent, count=count, paid=paid, owed=owed, other=other)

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
        old = self.get(intent.id)
        if (again := repeated(old, digest)) is not None:
            return again
        refuse(mandate, intent, self.terms(mandate, intent, now, owed=owed), waived)
        if "reference" in waived:
            link(self, f"unnamed:{intent.payee}", intent.id, now)
        return self._save(old, opened(mandate, intent, digest, now, fresh=old is None))

    def unnamed(self, payee: str) -> tuple[Spend, ...]:
        """Payments a person let through although no record fitted their reference."""
        found = (self.get(id) for id in linked(self, f"unnamed:{payee}"))
        return tuple(s for s in found if s is not None and s.net_minor > 0)

    def _change(self, intent_id: str, change: Callable[[Spend], Spend]) -> Spend:
        s = self.get(intent_id)
        if s is None:
            raise PayError("unknown_intent", "Nothing was reserved for this payment")
        return self._save(s, change(s))

    def commit(self, intent_id: str, amount_minor: int, at: int | None = None) -> Spend:
        return self._change(intent_id, lambda s: moved(s, "spent", amount_minor, at))

    def refund(self, intent_id: str, total_minor: int) -> Spend:
        return self._change(intent_id, lambda s: returned(s, total_minor))

    def release(self, intent_id: str) -> Spend:
        return self._change(intent_id, lambda s: moved(s, "released"))

    def _save(self, old: Spend | None, new: Spend) -> Spend:
        key = None if new.reference is None else reference_key(new.reference)
        self._do(f"INSERT INTO net_spends (tenant_id, reference_key, {', '.join(_SPEND)}) "  # noqa: S608  # column names are constants; values are bound  # nosec B608
                 "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT (tenant_id, intent) DO UPDATE "
                 "SET amount_minor=excluded.amount_minor, approved_minor=excluded.approved_minor, "
                 "refunded_minor=excluded.refunded_minor, at=excluded.at, state=excluded.state",
                 self.tenant, key, *(getattr(new, c) for c in _SPEND))  # fmt: skip
        self._spends[new.intent] = replace(new, fresh=True)  # as a later read would give it
        change: dict[int, list[int]] = {}
        for s, sign in ((old, -1), (new, 1)):
            if s is not None and s.state != "released":
                for hour in (LIFE, s.at // HOUR):
                    total = change.setdefault(hour, [0, 0])
                    total[0] += sign * s.net_minor
                    total[1] += sign
        for hour, (minor, n) in change.items():
            if minor or n:
                self._do("INSERT INTO net_totals (tenant_id, mandate, hour, minor, payments) "
                         "VALUES (?,?,?,?,?) ON CONFLICT (tenant_id, mandate, hour) DO UPDATE SET "
                         "minor=net_totals.minor+excluded.minor, "
                         "payments=net_totals.payments+excluded.payments",
                         self.tenant, new.mandate, hour, minor, n)  # fmt: skip
        return new


def _doc(r: Row) -> Doc:
    return Doc(r["kind"], r["id"], r["version"], r["seq"], json.loads(r["body_json"]), r["at"],
               r["actor"], r["state"], r["ref"])  # fmt: skip


def _busy(e: Exception) -> bool:
    cause = e.__cause__ or e
    return (getattr(cause, "sqlstate", None) == "55P03"  # lock_not_available
            or getattr(cause, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_BUSY)  # fmt: skip


class SqlDb:
    """`size` is how many PostgreSQL connections this process may hold. Writes for one tenant
    queue here before they take a connection, so a busy tenant cannot use up all of them. The
    queue is short: a thread that waits here answers nobody else."""

    def __init__(
        self, connect: Callable[[], Connection], dialect: Dialect, size: int = 4
    ) -> None:  # fmt: skip
        self._connect, self._dialect = connect, dialect
        self._slots = threading.BoundedSemaphore(size)
        self._idle: list[Connection] = []
        self._turns = [(threading.Lock(), threading.Semaphore(WAITERS)) for _ in range(256)]
        if dialect == "sqlite":
            ensure_tables(connect(), SQLITE_DDL, dialect)

    @classmethod
    def of(cls, storage: object, size: int = 4) -> SqlDb:
        """On the same database as the house `Storage`. SQLite also shares its connection."""
        from scruple.storage.postgres import PostgresConnection, PostgresStorage

        if not isinstance(storage, PostgresStorage):
            shared, dialect = connection_of(storage)
            return cls(lambda: shared, dialect, 1)
        dsn, schema = storage.dsn, storage.schema

        def connect() -> Connection:
            c = PostgresConnection(dsn, schema, create_schema=False, serialise_writes=False)
            # a worker that hangs inside a transaction must not hold its tenant for ever
            c.execute(
                f"SET lock_timeout='{WAIT_S}s'; SET idle_in_transaction_session_timeout='30s'"
            )
            return c

        return cls(connect, "postgres", size)

    @contextmanager
    def _connection(self) -> Iterator[Connection]:
        if not self._slots.acquire(timeout=WAIT_S):
            raise PayError("busy", "The service is busy; try again with the same id")
        try:
            try:
                conn = self._idle.pop()
            except IndexError:
                conn = self._connect()
            try:
                yield conn
            except StorageError:
                # the server may have gone away: start again with new connections
                self._shut(conn)
                self.close()
                raise
            except BaseException:
                self._idle.append(conn)
                raise
            self._idle.append(conn)
        finally:
            self._slots.release()

    def _shut(self, conn: Connection) -> None:
        if self._dialect == "postgres":  # on SQLite the connection belongs to the storage
            conn.close()

    @contextmanager
    def begin(self, tenant: str, *, write: bool = True) -> Iterator[SqlTx]:
        turn, queue = self._turns[hash(tenant) % len(self._turns)]
        busy = PayError("busy", "Other payments are being decided; try again with the same id")
        if write:
            if not queue.acquire(blocking=False):
                raise busy
            try:
                if not turn.acquire(timeout=WAIT_S):
                    raise busy
            finally:
                queue.release()
        try:
            with self._connection() as conn:
                try:
                    with conn.transaction():
                        tx = SqlTx(conn, tenant, self._dialect, write)
                        yield tx
                        if write:
                            tx.finish()
                except (StorageError, sqlite3.OperationalError) as e:
                    if _busy(e):
                        raise busy from e
                    raise
        finally:
            if write:
                turn.release()

    def _query(self, sql: str, params: Params = ()) -> list[Row]:
        with self._connection() as conn:
            return conn.query(sql, params)

    def tenants(self) -> list[str]:
        return [r["tenant_id"] for r in self._query("SELECT tenant_id FROM net_tenants ORDER BY 1")]

    def keys(self) -> list[PublicKey]:
        rows = self._query("SELECT kid, public, added_at, retired_at FROM net_keys ORDER BY 3, 1")
        return [PublicKey(**r) for r in rows]

    def add_key(self, kid: str, public: str, at: int) -> None:
        self._query("INSERT INTO net_keys (kid, public, added_at) VALUES (?,?,?) "
                    "ON CONFLICT DO NOTHING RETURNING kid", (kid, public, at))  # fmt: skip

    def retire_key(self, kid: str, at: int) -> None:
        self._query("UPDATE net_keys SET retired_at=? WHERE kid=? AND retired_at IS NULL "
                    "RETURNING kid", (at, kid))  # fmt: skip

    def close(self) -> None:
        with suppress(IndexError):
            while True:
                self._shut(self._idle.pop())
