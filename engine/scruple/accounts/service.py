"""Accounts, API keys, plans and usage metering on the gate database.

    svc = AccountService(storage)
    key, account, secret = svc.issue_key("acme", "local-admin", plan=PlanName.GROWTH)
    account, key = svc.authenticate(secret.get_secret_value())
    svc.ingest(account.account_id, [UsageIn(...)])     # idempotent per key
    svc.usage(account.account_id, "2026-12")           # monthly totals and allowances

Keys: only a salted scrypt hash is stored; lookup is by the public key id, then the
presented secret is hashed and compared with `hmac.compare_digest`. An unknown id
costs one scrypt too (against a decoy), so timing does not reveal which ids exist. A
successful check is cached in memory for `cache_seconds`, keyed by the SHA-256 of the
whole key; the record is re-read every time, so a revocation takes effect at once.

Usage: events are appended to `account_usage_events`, unique per (account,
idempotency key); a resend is counted as a duplicate and changes nothing. Monthly
totals are per calendar month (UTC) of each event's `occurred_at`. Allowances come
from the plan table (`scruple.accounts.plans`) and are never a hard stop.

`UsageSink` is the seam for billing: every newly recorded batch is published to the
sink after it is committed. The default sink does nothing. A sink that raises is
logged and ignored; ingestion never fails because of it. With `outbox_meters` set
(billing does it when Stripe is configured), each new event of those meters also gets
a pending row in `account_usage_outbox` in the same transaction as the event
(`scruple.billing.outbox`). After the commit, thresholds of the monthly allowance the
batch crossed are recorded once each (`scruple.accounts.alerts`).

Abuse control: a tenant may hold at most `max_free_keys` active keys on unsubscribed
accounts (`SCRUPLE_ACCOUNTS_MAX_FREE_KEYS`, default 100); issuing one more is refused
(`FreeKeyLimitError`).

Key creation, revocation and plan changes are appended to the managing tenant's
audit chain.
"""

from __future__ import annotations

import hashlib
import logging
import os
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from pydantic import SecretStr

from scruple.accounts.keys import new_account_key, parse_account_key
from scruple.accounts.models import (
    Account,
    AccountKey,
    AccountKeyRecord,
    IngestResult,
    LimitCheck,
    MeterUsage,
    UsageEvent,
    UsageIn,
    UsageReport,
    month_bounds,
    month_of,
)
from scruple.accounts.plans import Meter, PlanName, plan_spec
from scruple.audit.log import AuditLog
from scruple.auth.keys import ScryptParams, hash_secret, verify_secret
from scruple.auth.models import DEFAULT_TENANT
from scruple.clock import Clock, SystemClock
from scruple.storage import accounts as tables
from scruple.storage.lazy import Dialect, connection_of, ensure_tables, table_exists
from scruple.storage.sql import Connection, Row

if TYPE_CHECKING:
    from scruple.storage import Storage

LOG = logging.getLogger("scruple.accounts")

EVENT_ACCOUNT_CREATED = "accounts.account_created"
EVENT_PLAN_SET = "accounts.plan_set"
EVENT_KEY_CREATED = "accounts.key_created"
EVENT_KEY_REVOKED = "accounts.key_revoked"
# Events stamped further ahead than this are refused (clock skew allowance).
MAX_FUTURE = timedelta(days=1)
MAX_FREE_KEYS_ENV = "SCRUPLE_ACCOUNTS_MAX_FREE_KEYS"
DEFAULT_MAX_FREE_KEYS = 100


class AccountError(ValueError):
    """A request the service refuses (unknown account, wrong tenant, bad input)."""


class UnknownAccountError(AccountError, LookupError):
    pass


class UnknownAccountKeyError(AccountError, LookupError):
    pass


class FreeKeyLimitError(AccountError):
    """The tenant already holds the most active unsubscribed keys it may."""


class InvalidAccountKeyError(Exception):
    """The key is malformed, unknown or revoked. Same message for every case."""

    def __init__(self) -> None:
        super().__init__("invalid account key")


@runtime_checkable
class UsageSink(Protocol):
    """Receives each newly recorded batch of usage, after commit (billing subscribes
    here). Must not block for long; exceptions are logged and ignored."""

    def publish(self, account: Account, events: Sequence[UsageEvent]) -> None: ...


class NullUsageSink:
    """The default sink: does nothing."""

    def publish(self, account: Account, events: Sequence[UsageEvent]) -> None:
        return None


def _ts(d: datetime) -> str:
    if d.tzinfo is None:
        raise AccountError("times must be timezone-aware")
    return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _dt(s: str | None) -> datetime | None:
    return None if s is None else _at(s)


def _at(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _account(r: Row) -> Account:
    return Account(
        account_id=r["account_id"],
        tenant=r["tenant_id"],
        name=r["name"],
        plan=PlanName(r["plan"]),
        created_at=_at(r["created_at"]),
        created_by=r["created_by"],
        updated_at=_at(r["updated_at"]),
    )


def _key(r: Row) -> AccountKeyRecord:
    return AccountKeyRecord(
        key_id=r["key_id"],
        account_id=r["account_id"],
        tenant=r["tenant_id"],
        description=r["description"],
        created_at=_at(r["created_at"]),
        created_by=r["created_by"],
        last_used_at=_dt(r["last_used_at"]),
        revoked_at=_dt(r["revoked_at"]),
        secret_hash=r["secret_hash"],
    )


class AccountService:
    """Accounts, keys and usage over a gate `Storage` (SQLite or PostgreSQL)."""

    def __init__(
        self,
        storage: Storage,
        clock: Clock | None = None,
        params: ScryptParams | None = None,
        sink: UsageSink | None = None,
        *,
        cache_seconds: float = 300.0,
        cache_size: int = 10_000,
        touch_seconds: float = 60.0,
        monotonic: Callable[[], float] = time.monotonic,
        max_free_keys: int | None = None,
    ) -> None:
        self._storage = storage
        self._conn: Connection
        self._dialect: Dialect
        self._conn, self._dialect = connection_of(storage)
        self._clock = clock or SystemClock()
        self._params = params or ScryptParams()
        self.sink: UsageSink = sink or NullUsageSink()
        self._cache: OrderedDict[bytes, tuple[str, float]] = OrderedDict()
        self._cache_seconds = cache_seconds
        self._cache_size = cache_size
        self._touch_seconds = touch_seconds
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._decoy_hash: str | None = None  # made on first use: app start stays cheap
        if max_free_keys is None:
            raw = os.environ.get(MAX_FREE_KEYS_ENV, "").strip()
            max_free_keys = int(raw) if raw else DEFAULT_MAX_FREE_KEYS
        self.max_free_keys = max_free_keys
        # Meters whose new events also get a pending Stripe outbox row (billing sets it).
        self.outbox_meters: frozenset[Meter] = frozenset()

    def now(self) -> datetime:
        return self._clock.now()

    @property
    def storage(self) -> Storage:
        """The gate storage the accounts live in (the billing link shares it)."""
        return self._storage

    @property
    def clock(self) -> Clock:
        return self._clock

    def _decoy(self) -> str:
        """Hash of a random secret: what an unknown key id is checked against."""
        with self._lock:
            if self._decoy_hash is None:
                self._decoy_hash = hash_secret(secrets.token_urlsafe(32), self._params)
            return self._decoy_hash

    # --- tables ---------------------------------------------------------------------

    def _ensure(self) -> None:
        ensure_tables(self._conn, tables.statements(self._dialect), self._dialect)

    def _exists(self) -> bool:
        return table_exists(self._conn, self._dialect, tables.ACCOUNTS)

    def _audit(self, tenant: str, event: str, actor: str, payload: dict[str, object]) -> None:
        AuditLog(self._storage.for_tenant(tenant), self._clock).append(event, actor, payload)

    # --- accounts -------------------------------------------------------------------

    def get_account(self, account_id: str) -> Account | None:
        if not self._exists():
            return None
        rows = self._conn.query("SELECT * FROM accounts WHERE account_id=?", (account_id,))
        return _account(rows[0]) if rows else None

    def list_accounts(self, tenant: str = DEFAULT_TENANT) -> list[Account]:
        """The accounts `tenant` manages, oldest first."""
        if not self._exists():
            return []
        rows = self._conn.query(
            "SELECT * FROM accounts WHERE tenant_id=? ORDER BY created_at, account_id", (tenant,)
        )
        return [_account(r) for r in rows]

    def _owned(self, account_id: str, tenant: str) -> Account:
        acct = self.get_account(account_id)
        if acct is None or acct.tenant != tenant:
            raise UnknownAccountError(f"no account {account_id} in tenant {tenant}")
        return acct

    def create_account(
        self,
        account_id: str,
        actor: str,
        *,
        plan: PlanName = PlanName.FREE,
        tenant: str = DEFAULT_TENANT,
        name: str = "",
    ) -> Account:
        now = self._clock.now()
        acct = Account(
            account_id=account_id,
            tenant=tenant,
            name=name,
            plan=plan,
            created_at=now,
            created_by=actor,
            updated_at=now,
        )
        self._ensure()
        with self._conn.transaction():
            if self.get_account(account_id) is not None:
                raise AccountError(f"account {account_id} already exists")
            self._conn.execute(
                "INSERT INTO accounts (account_id, tenant_id, name, plan, created_at, "
                "created_by, updated_at) VALUES (?,?,?,?,?,?,?)",
                (account_id, tenant, name, plan.value, _ts(now), actor, _ts(now)),
            )
            self._audit(
                tenant, EVENT_ACCOUNT_CREATED, actor, {"account_id": account_id, "plan": plan.value}
            )
        return acct

    def set_plan(
        self,
        account_id: str,
        plan: PlanName,
        actor: str,
        tenant: str = DEFAULT_TENANT,
        *,
        detail: Mapping[str, object] | None = None,
    ) -> Account:
        """Change the account's plan (audited). `detail` is added to the audit entry
        (the billing link records the Stripe event that caused the change)."""
        acct = self._owned(account_id, tenant)
        if acct.plan is plan:
            return acct
        now = self._clock.now()
        with self._conn.transaction():
            self._conn.execute(
                "UPDATE accounts SET plan=?, updated_at=? WHERE account_id=?",
                (plan.value, _ts(now), account_id),
            )
            self._audit(
                tenant,
                EVENT_PLAN_SET,
                actor,
                {
                    **(detail or {}),
                    "account_id": account_id,
                    "from": acct.plan.value,
                    "to": plan.value,
                },
            )
        out = self.get_account(account_id)
        assert out is not None
        return out

    # --- keys -----------------------------------------------------------------------

    def issue_key(
        self,
        account_id: str,
        actor: str,
        *,
        tenant: str = DEFAULT_TENANT,
        plan: PlanName | None = None,
        name: str = "",
        description: str = "",
    ) -> tuple[AccountKey, Account, SecretStr]:
        """A new key for `account_id`. A new account is created on `plan` (default
        no subscription); for an existing one, a `plan` that differs changes its plan."""
        self._ensure()
        with self._conn.transaction():
            acct = self.get_account(account_id)
            if acct is None:
                acct = self.create_account(
                    account_id, actor, plan=plan or PlanName.FREE, tenant=tenant, name=name
                )
            elif acct.tenant != tenant:
                raise UnknownAccountError(f"no account {account_id} in tenant {tenant}")
            elif plan is not None and plan is not acct.plan:
                acct = self.set_plan(account_id, plan, actor, tenant)
            if acct.plan is PlanName.FREE and self.free_keys(tenant) >= self.max_free_keys:
                raise FreeKeyLimitError(
                    f"tenant {tenant} already holds {self.max_free_keys} active "
                    "unsubscribed keys; revoke one or subscribe an account"
                )
            key_id, secret, token = new_account_key(acct.plan)
            rec = AccountKeyRecord(
                key_id=key_id,
                account_id=account_id,
                tenant=tenant,
                description=description,
                created_at=self._clock.now(),
                created_by=actor,
                secret_hash=hash_secret(secret, self._params),
            )
            self._conn.execute(
                "INSERT INTO account_keys (key_id, account_id, tenant_id, secret_hash, "
                "description, created_at, created_by) VALUES (?,?,?,?,?,?,?)",
                (
                    rec.key_id,
                    rec.account_id,
                    rec.tenant,
                    rec.secret_hash,
                    rec.description,
                    _ts(rec.created_at),
                    rec.created_by,
                ),
            )
            self._audit(
                tenant,
                EVENT_KEY_CREATED,
                actor,
                {"key_id": key_id, "account_id": account_id, "plan": acct.plan.value},
            )
        return rec.public(), acct, SecretStr(token)

    def free_keys(self, tenant: str) -> int:
        """Active keys of the tenant's accounts with no subscription."""
        if not self._exists():
            return 0
        rows = self._conn.query(
            "SELECT COUNT(*) AS n FROM account_keys k JOIN accounts a "
            "ON a.account_id = k.account_id WHERE k.tenant_id=? AND a.plan=? "
            "AND k.revoked_at IS NULL",
            (tenant, PlanName.FREE.value),
        )
        return int(rows[0]["n"])

    def get_key(self, key_id: str) -> AccountKeyRecord | None:
        if not self._exists():
            return None
        rows = self._conn.query("SELECT * FROM account_keys WHERE key_id=?", (key_id,))
        return _key(rows[0]) if rows else None

    def list_keys(
        self, tenant: str = DEFAULT_TENANT, account_id: str | None = None
    ) -> list[AccountKey]:
        if not self._exists():
            return []
        sql = "SELECT * FROM account_keys WHERE tenant_id=?"
        params: list[object] = [tenant]
        if account_id is not None:
            sql += " AND account_id=?"
            params.append(account_id)
        rows = self._conn.query(sql + " ORDER BY created_at, key_id", params)
        return [_key(r).public() for r in rows]

    def revoke_key(self, key_id: str, actor: str, tenant: str = DEFAULT_TENANT) -> AccountKey:
        rec = self.get_key(key_id)
        if rec is None or rec.tenant != tenant:
            raise UnknownAccountKeyError(f"no account key {key_id} in tenant {tenant}")
        if rec.revoked_at is None:
            now = self._clock.now()
            with self._conn.transaction():
                self._conn.execute(
                    "UPDATE account_keys SET revoked_at=? WHERE key_id=?", (_ts(now), key_id)
                )
                self._audit(
                    tenant,
                    EVENT_KEY_REVOKED,
                    actor,
                    {"key_id": key_id, "account_id": rec.account_id},
                )
            with self._lock:
                for k in [k for k, (kid, _) in self._cache.items() if kid == key_id]:
                    del self._cache[k]
        out = self.get_key(key_id)
        assert out is not None
        return out.public()

    def authenticate(self, token: str) -> tuple[Account, AccountKey]:
        """The account and key for a presented key, or `InvalidAccountKeyError`."""
        parsed = parse_account_key(token)
        if parsed is None:
            verify_secret("x" * 43, self._decoy())  # same cost as a real check
            raise InvalidAccountKeyError
        key_id, _plan, secret = parsed
        rec = self.get_key(key_id)
        fingerprint = hashlib.sha256(token.encode("ascii")).digest()
        if not self._cached(fingerprint, key_id):
            ok = verify_secret(secret, rec.secret_hash if rec else self._decoy())
            if not ok or rec is None:
                raise InvalidAccountKeyError
            self._remember(fingerprint, key_id)
        if rec is None or rec.revoked_at is not None:
            raise InvalidAccountKeyError
        acct = self.get_account(rec.account_id)
        if acct is None:  # pragma: no cover - the foreign key prevents it
            raise InvalidAccountKeyError
        self._touch(rec)
        return acct, rec.public()

    def _cached(self, fingerprint: bytes, key_id: str) -> bool:
        with self._lock:
            hit = self._cache.get(fingerprint)
            if hit is None:
                return False
            kid, at = hit
            if kid != key_id or self._monotonic() - at > self._cache_seconds:
                del self._cache[fingerprint]
                return False
            self._cache.move_to_end(fingerprint)
            return True

    def _remember(self, fingerprint: bytes, key_id: str) -> None:
        with self._lock:
            self._cache[fingerprint] = (key_id, self._monotonic())
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)

    def _touch(self, rec: AccountKeyRecord) -> None:
        now = self._clock.now()
        last = rec.last_used_at
        if last is None or (now - last).total_seconds() >= self._touch_seconds:
            self._conn.execute(
                "UPDATE account_keys SET last_used_at=? WHERE key_id=?", (_ts(now), rec.key_id)
            )

    # --- usage ----------------------------------------------------------------------

    def ingest(self, account_id: str, events: Iterable[UsageIn]) -> IngestResult:
        """Record `events` for `account_id`; a known idempotency key is a duplicate."""
        acct = self.get_account(account_id)
        if acct is None:
            raise UnknownAccountError(f"no account {account_id}")
        now = self._clock.now()
        batch = [
            UsageEvent(
                account_id=account_id,
                meter=e.meter,
                quantity=e.quantity,
                occurred_at=e.occurred_at,
                idempotency_key=e.idempotency_key,
            )
            for e in events
        ]
        for e in batch:
            if e.occurred_at > now + MAX_FUTURE:
                raise AccountError(f"event {e.idempotency_key} is dated in the future")
        new: list[UsageEvent] = []
        seen: set[str] = set()
        with self._conn.transaction():
            for e in batch:
                if e.idempotency_key in seen or self._recorded(account_id, e.idempotency_key):
                    seen.add(e.idempotency_key)
                    continue
                seen.add(e.idempotency_key)
                self._conn.execute(
                    "INSERT INTO account_usage_events (account_id, idempotency_key, meter, "
                    "quantity, occurred_at, recorded_at) VALUES (?,?,?,?,?,?) "
                    "ON CONFLICT (account_id, idempotency_key) DO NOTHING",
                    (
                        account_id,
                        e.idempotency_key,
                        e.meter.value,
                        e.quantity,
                        _ts(e.occurred_at),
                        _ts(now),
                    ),
                )
                if e.meter in self.outbox_meters:
                    self._enqueue(e, now)
                new.append(e)
        if new:
            self._record_alerts(acct, new)
            try:
                self.sink.publish(acct, tuple(new))
            except Exception:
                LOG.exception("usage sink failed for account %s; usage is recorded", account_id)
        return IngestResult(accepted=len(new), duplicates=len(batch) - len(new))

    def _enqueue(self, e: UsageEvent, now: datetime) -> None:
        """A pending Stripe outbox row for `e`, in the caller's transaction."""
        from scruple.storage import account_metering

        ensure_tables(self._conn, account_metering.statements(self._dialect), self._dialect)
        self._conn.execute(
            "INSERT INTO account_usage_outbox (account_id, idempotency_key, meter, quantity, "
            "occurred_at, created_at, status) VALUES (?,?,?,?,?,?,'pending') "
            "ON CONFLICT (account_id, idempotency_key) DO NOTHING",
            (
                e.account_id,
                e.idempotency_key,
                e.meter.value,
                e.quantity,
                _ts(e.occurred_at),
                _ts(now),
            ),
        )

    def _record_alerts(self, acct: Account, events: Sequence[UsageEvent]) -> None:
        """Record the allowance thresholds this batch crossed (idempotent). Never raises."""
        from scruple.accounts.alerts import record_crossings

        try:
            with self._conn.transaction():
                record_crossings(
                    self._conn,
                    self._dialect,
                    acct,
                    {month_of(e.occurred_at) for e in events},
                    self._clock.now(),
                )
        except Exception:
            LOG.exception("usage alerts not recorded for account %s", acct.account_id)

    def _recorded(self, account_id: str, key: str) -> bool:
        rows = self._conn.query(
            "SELECT 1 FROM account_usage_events WHERE account_id=? AND idempotency_key=?",
            (account_id, key),
        )
        return bool(rows)

    def totals(self, account_id: str, month: str) -> dict[Meter, int]:
        """Usage per meter in `month` (`YYYY-MM`, UTC); every meter is present."""
        start, end = month_bounds(month)
        out = dict.fromkeys(Meter, 0)
        if not self._exists():
            return out
        rows = self._conn.query(
            "SELECT meter, SUM(quantity) AS q FROM account_usage_events "
            "WHERE account_id=? AND occurred_at>=? AND occurred_at<? GROUP BY meter",
            (account_id, _ts(start), _ts(end)),
        )
        for r in rows:
            out[Meter(r["meter"])] = int(r["q"])
        return out

    def usage(self, account_id: str, month: str | None = None) -> UsageReport:
        """This month's (or `month`'s) usage against the account's current plan."""
        acct = self.get_account(account_id)
        if acct is None:
            raise UnknownAccountError(f"no account {account_id}")
        month = month or month_of(self._clock.now())
        spec = plan_spec(acct.plan)
        used = self.totals(account_id, month)
        meters = []
        for m in Meter:
            inc = spec.included(m)
            meters.append(
                MeterUsage(
                    meter=m,
                    used=used[m],
                    included=inc,
                    remaining=None if inc is None else max(0, inc - used[m]),
                    over=0 if inc is None else max(0, used[m] - inc),
                )
            )
        return UsageReport(account_id=account_id, plan=acct.plan, month=month, meters=tuple(meters))

    def check_limit(
        self, account_id: str, meter: Meter, quantity: int = 1, month: str | None = None
    ) -> LimitCheck:
        """Whether `quantity` more of `meter` fits this month's allowance."""
        rep = self.usage(account_id, month)
        u = rep.meter(meter)
        remaining = None if u.included is None else u.included - u.used - quantity
        return LimitCheck(
            meter=Meter(meter),
            month=rep.month,
            used=u.used,
            requested=quantity,
            included=u.included,
            remaining=None if remaining is None else max(0, remaining),
            within=remaining is None or remaining >= 0,
        )


__all__ = [
    "AccountError",
    "AccountService",
    "FreeKeyLimitError",
    "InvalidAccountKeyError",
    "NullUsageSink",
    "UnknownAccountError",
    "UnknownAccountKeyError",
    "UsageSink",
]
