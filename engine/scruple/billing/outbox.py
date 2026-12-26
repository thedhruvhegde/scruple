"""Durable usage reporting to Stripe: a transactional outbox, a sender, reconciliation.

    outbox = UsageOutbox(accounts)                  # accounts: an AccountService
    sender = OutboxSender(outbox, client, customer_for=link.customer_id)
    sender.push()                                   # one pass; `scrumple billing usage push`
    reconcile(outbox, sender, "2026-12")            # `scrumple billing usage reconcile`
    worker = MeteringWorker([sender.push])          # the API's background thread
    accounts.sink = worker                          # each ingest wakes it

How usage reaches Stripe's meters, and why none is lost or counted twice:

1. **Enqueue, in the ingest transaction.** With the outbox on
   (`AccountService.outbox_meters`, set by `wire_billing` when Stripe is configured),
   every newly recorded event of a metered meter (`guard_checks`, `ci_cases`) gets a
   `pending` row in `account_usage_outbox` in the same transaction as the usage row
   itself. Either both exist or neither does.
2. **Claim.** `push` claims unclaimed pending rows: rows that cannot be sent are
   `skipped` with a reason (no Stripe customer: no subscription; no Stripe meter:
   `redteam_runs`, `audit_runs`; quantity 0; older than Stripe accepts, 34 days);
   the rest are grouped per (Stripe customer, meter, UTC hour) and each group gets
   an `identifier`, a hash of its rows' idempotency keys. A claimed row's identifier
   never changes, so the bucket's content and value are fixed from then on (later
   events of the same hour form another bucket). On PostgreSQL the claim takes the
   rows `FOR UPDATE SKIP LOCKED`, so several API processes can push at once.
3. **Send.** Each claimed bucket that is due is one `POST /v1/billing/meter_events`
   with that identifier (also the `Idempotency-Key`). Accepted: the rows are `sent`.
   Network error, 429 or 5xx: the rows stay pending with `attempts` + 1 and
   `next_attempt_at` pushed back exponentially (with jitter, capped); after
   `max_attempts` they are `failed`. Any other refusal: `failed`, with the error.
   A crash between Stripe's answer and the update leaves the rows pending with the
   same identifier: the resend is de-duplicated by Stripe.
4. **Reconcile.** `reconcile(month)` compares, per account and meter, the month's
   usage table with the outbox (sent, pending, skipped, failed) and enqueues every
   event that has no outbox row (usage recorded while the outbox was off, or before
   it existed), then pushes. `retry_failed` puts failed rows back to pending with
   their identifier, so a bucket Stripe did receive is still not counted twice.

Nothing here raises into ingestion: the worker logs and carries on.
"""

from __future__ import annotations

import atexit
import hashlib
import logging
import random
import threading
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from scruple.accounts.models import Account, UsageEvent, month_bounds
from scruple.accounts.plans import Meter
from scruple.accounts.service import AccountService
from scruple.billing.catalog import METER_BY_USAGE, MeterSpec
from scruple.billing.stripe import BillingError, StripeBillingAPIError, StripeBillingClient
from scruple.storage import account_metering as tables
from scruple.storage.lazy import Dialect, connection_of, ensure_tables, table_exists
from scruple.storage.sql import Connection, Row

log = logging.getLogger(__name__)

MAX_AGE_DAYS = 34  # Stripe: meter event timestamps within the past 35 days
METERED: frozenset[Meter] = frozenset(METER_BY_USAGE)


def _ts(d: datetime) -> str:
    return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def bucket_identifier(customer: str, event_name: str, hour: datetime, keys: Iterable[str]) -> str:
    """The Stripe meter event identifier of a bucket: stable for the same events."""
    h = hashlib.sha256()
    h.update(f"{customer}|{event_name}|{hour.astimezone(UTC).isoformat()}".encode())
    for k in sorted(keys):
        h.update(b"\x00" + k.encode())
    return "scr-u-" + h.hexdigest()[:40]


class UsageOutbox:
    """The `account_usage_outbox` table over an `AccountService`'s database."""

    def __init__(self, accounts: AccountService) -> None:
        self.accounts = accounts
        self.conn: Connection
        self.dialect: Dialect
        self.conn, self.dialect = connection_of(accounts.storage)

    def ensure(self) -> None:
        ensure_tables(self.conn, tables.statements(self.dialect), self.dialect)

    def exists(self) -> bool:
        return table_exists(self.conn, self.dialect, tables.OUTBOX)

    def now(self) -> datetime:
        return self.accounts.now()

    def rows(self, status: str | None = None) -> list[Row]:
        """Every outbox row (or those with `status`), oldest first. For reports and tests."""
        if not self.exists():
            return []
        sql = "SELECT * FROM account_usage_outbox"
        params: tuple[object, ...] = ()
        if status is not None:
            sql += " WHERE status=?"
            params = (status,)
        return self.conn.query(sql + " ORDER BY occurred_at, account_id, idempotency_key", params)

    def enqueue_missing(self, month: str, account_id: str | None = None) -> int:
        """Add a pending row for every metered usage event of `month` that has none."""
        start, end = month_bounds(month)
        if not table_exists(self.conn, self.dialect, "account_usage_events"):
            return 0
        self.ensure()
        meters = sorted(m.value for m in METERED)
        sql = (
            "SELECT e.account_id, e.idempotency_key, e.meter, e.quantity, e.occurred_at "  # noqa: S608  # nosec B608 - placeholders only
            "FROM account_usage_events e LEFT JOIN account_usage_outbox o "
            "ON o.account_id = e.account_id AND o.idempotency_key = e.idempotency_key "
            "WHERE o.account_id IS NULL AND e.occurred_at >= ? AND e.occurred_at < ? "
            f"AND e.meter IN ({','.join('?' * len(meters))})"
        )
        params: list[object] = [_ts(start), _ts(end), *meters]
        if account_id is not None:
            sql += " AND e.account_id=?"
            params.append(account_id)
        now = _ts(self.now())
        added = 0
        with self.conn.transaction():
            for r in self.conn.query(sql, params):
                self.conn.execute(
                    "INSERT INTO account_usage_outbox (account_id, idempotency_key, meter, "
                    "quantity, occurred_at, created_at, status) VALUES (?,?,?,?,?,?,'pending') "
                    "ON CONFLICT (account_id, idempotency_key) DO NOTHING",
                    (
                        r["account_id"],
                        r["idempotency_key"],
                        r["meter"],
                        r["quantity"],
                        r["occurred_at"],
                        now,
                    ),
                )
                added += 1
        return added

    def retry_failed(self, month: str, account_id: str | None = None) -> int:
        """Put `failed` rows of `month` back to pending, keeping their identifiers."""
        if not self.exists():
            return 0
        start, end = month_bounds(month)
        sql = (
            "UPDATE account_usage_outbox SET status='pending', attempts=0, "
            "next_attempt_at=NULL, last_error=NULL "
            "WHERE status='failed' AND occurred_at >= ? AND occurred_at < ?"
        )
        params: list[object] = [_ts(start), _ts(end)]
        if account_id is not None:
            sql += " AND account_id=?"
            params.append(account_id)
        before = len(self._month_rows(month, account_id, "failed"))
        with self.conn.transaction():
            self.conn.execute(sql, params)
        return before

    def _month_rows(self, month: str, account_id: str | None, status: str) -> list[Row]:
        start, end = month_bounds(month)
        sql = (
            "SELECT * FROM account_usage_outbox WHERE status=? AND occurred_at >= ? "
            "AND occurred_at < ?"
        )
        params: list[object] = [status, _ts(start), _ts(end)]
        if account_id is not None:
            sql += " AND account_id=?"
            params.append(account_id)
        return self.conn.query(sql, params)


@dataclass
class PushReport:
    """What one `push` pass did."""

    claimed: int = 0  # rows given a bucket identifier
    skipped: dict[str, int] = field(default_factory=dict)  # reason -> rows
    sent_events: int = 0  # meter events Stripe accepted
    sent_units: int = 0
    sent_rows: int = 0
    retry_later: int = 0  # buckets left pending after a retryable failure
    failed: int = 0  # buckets refused by Stripe (or out of attempts)
    errors: list[str] = field(default_factory=list)

    def as_json(self) -> dict[str, object]:
        return {
            "claimed": self.claimed,
            "skipped": dict(sorted(self.skipped.items())),
            "sent_events": self.sent_events,
            "sent_units": self.sent_units,
            "sent_rows": self.sent_rows,
            "retry_later": self.retry_later,
            "failed": self.failed,
            "errors": self.errors,
        }


@dataclass(frozen=True)
class _Bucket:
    identifier: str
    customer: str
    spec: MeterSpec
    value: int
    latest: datetime
    rows: int
    attempts: int


class OutboxSender:
    """Claims and sends outbox rows to Stripe (see the module doc). Thread-safe."""

    def __init__(
        self,
        outbox: UsageOutbox,
        client: StripeBillingClient,
        customer_for: Callable[[str], str | None],
        *,
        claim_limit: int = 5_000,
        send_limit: int = 500,
        backoff_s: float = 30.0,
        max_backoff_s: float = 3_600.0,
        max_attempts: int = 12,
        rng: random.Random | None = None,
    ) -> None:
        self.outbox = outbox
        self._client = client
        self._customer_for = customer_for
        self._claim_limit = claim_limit
        self._send_limit = send_limit
        self._backoff = backoff_s
        self._max_backoff = max_backoff_s
        self._max_attempts = max_attempts
        self._rng = rng or random.Random(0)
        self._lock = threading.Lock()

    @property
    def _conn(self) -> Connection:
        return self.outbox.conn

    def push(self) -> PushReport:
        """Claim what is unclaimed, then send every bucket that is due. One pass."""
        report = PushReport()
        if not self.outbox.exists():
            return report
        with self._lock:
            now = self.outbox.now()
            self._claim(now, report)
            for ident in self._due(now):
                self._send(ident, now, report)
        return report

    # --- claim ------------------------------------------------------------------------

    def _claim(self, now: datetime, report: PushReport) -> None:
        sql = (
            "SELECT * FROM account_usage_outbox WHERE status='pending' AND identifier IS NULL "
            "ORDER BY occurred_at, account_id, idempotency_key LIMIT ?"
        )
        if self.outbox.dialect == "postgres":
            sql += " FOR UPDATE SKIP LOCKED"  # several processes push without collisions
        stale_before = now - timedelta(days=MAX_AGE_DAYS)
        customers: dict[str, str | None] = {}
        with self._conn.transaction():
            rows = self._conn.query(sql, (self._claim_limit,))
            groups: dict[tuple[str, str, datetime], list[Row]] = defaultdict(list)
            for r in rows:
                try:
                    spec = METER_BY_USAGE.get(Meter(r["meter"]))
                except ValueError:
                    spec = None
                at = _dt(r["occurred_at"])
                reason: str | None = None
                if spec is None:
                    reason = "unmetered"
                elif int(r["quantity"]) <= 0:
                    reason = "zero"
                elif at < stale_before:
                    reason = "stale"
                else:
                    acct = r["account_id"]
                    if acct not in customers:
                        customers[acct] = self._customer_for(acct)
                    if not customers[acct]:
                        reason = "no_customer"
                if reason is not None:
                    self._skip(r, reason)
                    report.skipped[reason] = report.skipped.get(reason, 0) + 1
                    continue
                assert spec is not None
                customer = customers[r["account_id"]]
                assert customer is not None
                hour = at.replace(minute=0, second=0, microsecond=0)
                groups[(customer, spec.event_name, hour)].append(r)
            for (customer, event_name, hour), members in groups.items():
                ident = bucket_identifier(
                    customer, event_name, hour, (m["idempotency_key"] for m in members)
                )
                for m in members:
                    self._conn.execute(
                        "UPDATE account_usage_outbox SET identifier=?, customer_id=? "
                        "WHERE account_id=? AND idempotency_key=? AND identifier IS NULL",
                        (ident, customer, m["account_id"], m["idempotency_key"]),
                    )
                report.claimed += len(members)

    def _skip(self, r: Row, reason: str) -> None:
        self._conn.execute(
            "UPDATE account_usage_outbox SET status='skipped', last_error=? "
            "WHERE account_id=? AND idempotency_key=?",
            (reason, r["account_id"], r["idempotency_key"]),
        )

    # --- send -------------------------------------------------------------------------

    def _due(self, now: datetime) -> list[str]:
        rows = self._conn.query(
            "SELECT identifier, MIN(occurred_at) AS first FROM account_usage_outbox "
            "WHERE status='pending' AND identifier IS NOT NULL "
            "AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
            "GROUP BY identifier ORDER BY MIN(occurred_at), identifier LIMIT ?",
            (_ts(now), self._send_limit),
        )
        return [r["identifier"] for r in rows]

    def _bucket(self, ident: str) -> _Bucket | None:
        rows = self._conn.query(
            "SELECT * FROM account_usage_outbox WHERE identifier=? AND status='pending'",
            (ident,),
        )
        if not rows:
            return None
        spec = METER_BY_USAGE[Meter(rows[0]["meter"])]
        return _Bucket(
            identifier=ident,
            customer=rows[0]["customer_id"],
            spec=spec,
            value=sum(int(r["quantity"]) for r in rows),
            latest=max(_dt(r["occurred_at"]) for r in rows),
            rows=len(rows),
            attempts=max(int(r["attempts"]) for r in rows),
        )

    def _mark(self, ident: str, sets: str, params: Sequence[object]) -> None:
        with self._conn.transaction():
            self._conn.execute(
                f"UPDATE account_usage_outbox SET {sets} "  # noqa: S608  # nosec B608 - literal column lists
                "WHERE identifier=? AND status='pending'",
                (*params, ident),
            )

    def _send(self, ident: str, now: datetime, report: PushReport) -> None:
        b = self._bucket(ident)
        if b is None:
            return
        ts = min(b.latest, now)
        if ts < now - timedelta(days=MAX_AGE_DAYS):
            self._mark(ident, "status='skipped', last_error=?", ("stale",))
            report.skipped["stale"] = report.skipped.get("stale", 0) + b.rows
            log.warning("billing usage outbox: bucket %s too old for Stripe; skipped", ident)
            return
        attempts = b.attempts + 1
        try:
            self._client.create_meter_event(
                event_name=b.spec.event_name,
                customer=b.customer,
                value=b.value,
                identifier=ident,
                timestamp=int(ts.timestamp()),
                customer_key=b.spec.customer_key,
                value_key=b.spec.value_key,
            )
        except StripeBillingAPIError as e:
            if (e.retryable or e.status == 0) and attempts < self._max_attempts:
                delay = min(self._max_backoff, self._backoff * 2 ** (attempts - 1))
                delay *= 1 + self._rng.random() / 2
                self._mark(
                    ident,
                    "attempts=?, next_attempt_at=?, last_error=?",
                    (attempts, _ts(now + timedelta(seconds=delay)), str(e)[:300]),
                )
                report.retry_later += 1
                log.warning("billing usage outbox: %s not sent yet (%s); will retry", ident, e)
                return
            self._fail(ident, attempts, e, report)
            return
        except BillingError as e:
            self._fail(ident, attempts, e, report)
            return
        self._mark(
            ident, "status='sent', attempts=?, sent_at=?, last_error=NULL", (attempts, _ts(now))
        )
        report.sent_events += 1
        report.sent_units += b.value
        report.sent_rows += b.rows

    def _fail(self, ident: str, attempts: int, e: Exception, report: PushReport) -> None:
        self._mark(ident, "status='failed', attempts=?, last_error=?", (attempts, str(e)[:300]))
        report.failed += 1
        report.errors.append(f"{ident}: {e}"[:300])
        log.error("billing usage outbox: Stripe refused %s: %s", ident, e)


# --- reconciliation ------------------------------------------------------------------------


@dataclass
class ReconcileLine:
    account_id: str
    meter: str
    used: int = 0  # the month's usage table total
    sent: int = 0
    pending: int = 0
    skipped: int = 0
    failed: int = 0
    missing: int = 0  # usage with no outbox row (before this run)
    missing_hours: list[str] = field(default_factory=list)

    def as_json(self) -> dict[str, object]:
        return {
            "account_id": self.account_id,
            "meter": self.meter,
            "used": self.used,
            "sent": self.sent,
            "pending": self.pending,
            "skipped": self.skipped,
            "failed": self.failed,
            "missing": self.missing,
            "missing_hours": self.missing_hours,
            "balanced": self.balanced,
        }

    @property
    def balanced(self) -> bool:
        """Every unit of usage is accounted for in the outbox."""
        return self.used == self.sent + self.pending + self.skipped + self.failed


@dataclass
class ReconcileReport:
    month: str
    dry_run: bool
    before: list[ReconcileLine]
    enqueued: int = 0
    requeued_failed: int = 0
    push: PushReport | None = None
    after: list[ReconcileLine] = field(default_factory=list)

    def as_json(self) -> dict[str, object]:
        return {
            "month": self.month,
            "dry_run": self.dry_run,
            "before": [x.as_json() for x in self.before],
            "enqueued": self.enqueued,
            "requeued_failed": self.requeued_failed,
            "push": None if self.push is None else self.push.as_json(),
            "after": [x.as_json() for x in self.after],
        }


def compare(outbox: UsageOutbox, month: str, account_id: str | None = None) -> list[ReconcileLine]:
    """Per (account, metered meter) in `month`: the usage table against the outbox."""
    conn = outbox.conn
    if not table_exists(conn, outbox.dialect, "account_usage_events"):
        return []
    start, end = month_bounds(month)
    meters = sorted(m.value for m in METERED)
    where = (
        f"e.occurred_at >= ? AND e.occurred_at < ? AND e.meter IN ({','.join('?' * len(meters))})"
    )
    params: list[object] = [_ts(start), _ts(end), *meters]
    if account_id is not None:
        where += " AND e.account_id=?"
        params.append(account_id)
    lines: dict[tuple[str, str], ReconcileLine] = {}

    def line(acct: str, meter: str) -> ReconcileLine:
        return lines.setdefault((acct, meter), ReconcileLine(acct, meter))

    for r in conn.query(
        f"SELECT e.account_id, e.meter, SUM(e.quantity) AS q FROM account_usage_events e "  # noqa: S608  # nosec B608 - placeholders only
        f"WHERE {where} GROUP BY e.account_id, e.meter",
        params,
    ):
        line(r["account_id"], r["meter"]).used = int(r["q"])
    if outbox.exists():
        for r in conn.query(
            f"SELECT e.account_id, e.meter, o.status, SUM(e.quantity) AS q "  # noqa: S608  # nosec B608
            f"FROM account_usage_events e JOIN account_usage_outbox o "
            f"ON o.account_id = e.account_id AND o.idempotency_key = e.idempotency_key "
            f"WHERE {where} GROUP BY e.account_id, e.meter, o.status",
            params,
        ):
            ln = line(r["account_id"], r["meter"])
            setattr(ln, r["status"], int(r["q"]))
        missing_sql = (
            f"SELECT e.account_id, e.meter, e.quantity, e.occurred_at "  # noqa: S608  # nosec B608
            f"FROM account_usage_events e LEFT JOIN account_usage_outbox o "
            f"ON o.account_id = e.account_id AND o.idempotency_key = e.idempotency_key "
            f"WHERE o.account_id IS NULL AND {where}"
        )
    else:
        missing_sql = (
            f"SELECT e.account_id, e.meter, e.quantity, e.occurred_at "  # noqa: S608  # nosec B608
            f"FROM account_usage_events e WHERE {where}"
        )
    hours: dict[tuple[str, str], set[str]] = defaultdict(set)
    for r in conn.query(missing_sql, params):
        ln = line(r["account_id"], r["meter"])
        ln.missing += int(r["quantity"])
        hours[(r["account_id"], r["meter"])].add(r["occurred_at"][:13] + ":00Z")
    for k, hs in hours.items():
        lines[k].missing_hours = sorted(hs)
    return [lines[k] for k in sorted(lines)]


def reconcile(
    outbox: UsageOutbox,
    sender: OutboxSender | None,
    month: str,
    *,
    account_id: str | None = None,
    dry_run: bool = False,
    retry_failed: bool = False,
) -> ReconcileReport:
    """Compare the month's usage with the outbox; unless `dry_run`, enqueue what is
    missing (and, with `retry_failed`, put failed rows back), then push with `sender`."""
    report = ReconcileReport(month, dry_run, compare(outbox, month, account_id))
    if dry_run:
        return report
    report.enqueued = outbox.enqueue_missing(month, account_id)
    if retry_failed:
        report.requeued_failed = outbox.retry_failed(month, account_id)
    if sender is not None:
        report.push = sender.push()
    report.after = compare(outbox, month, account_id)
    return report


# --- the background worker ------------------------------------------------------------------


class MeteringWorker:
    """The account service's `UsageSink` in the API process: each newly recorded batch
    wakes a daemon thread that runs `jobs` (the outbox sender, the alert deliverer);
    it also runs them every `every_s` seconds, so work left by a restart or a retry
    schedule is picked up. `publish` never blocks and never raises."""

    def __init__(self, jobs: Sequence[Callable[[], object]], *, every_s: float = 60.0) -> None:
        self.jobs = list(jobs)
        self._every = every_s
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._stopped = False
        self._thread: threading.Thread | None = None
        self.runs = 0

    def publish(self, account: Account, events: Sequence[UsageEvent]) -> None:
        del account, events  # the rows are in the database already
        try:
            self.start()
            self._wake.set()
        except Exception:  # pragma: no cover - never into ingestion
            log.exception("metering worker: could not wake")

    def start(self) -> None:
        if self._thread is not None or self._stopped:
            return
        with self._lock:
            if self._thread is not None:
                return
            self._thread = threading.Thread(
                target=self._loop, name="scrumple-metering", daemon=True
            )
            self._thread.start()
        atexit.register(self._at_exit)

    def _loop(self) -> None:
        while not self._stopped:
            self._wake.wait(self._every)
            self._wake.clear()
            if not self._stopped:
                self.run_once()

    def run_once(self, *, quiet: bool = False) -> None:
        """Run every job now, in this thread (after any run in progress). Never raises."""
        with self._run_lock:
            for job in self.jobs:
                try:
                    job()
                except Exception:
                    if quiet:  # at exit the database may be closed already
                        log.debug("metering worker: a job failed at exit", exc_info=True)
                    else:
                        log.exception("metering worker: a job failed; will run again")
            self.runs += 1

    def _at_exit(self) -> None:
        if not self._stopped:
            self._stop()
            self.run_once(quiet=True)

    def _stop(self) -> None:
        self._stopped = True
        self._wake.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=5.0)

    def close(self) -> None:
        """Stop the thread and make one last pass."""
        self._stop()
        self.run_once()


__all__ = [
    "MAX_AGE_DAYS",
    "METERED",
    "MeteringWorker",
    "OutboxSender",
    "PushReport",
    "ReconcileLine",
    "ReconcileReport",
    "UsageOutbox",
    "bucket_identifier",
    "compare",
    "reconcile",
]
