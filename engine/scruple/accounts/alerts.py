"""Usage alerts: one signed webhook event per account, month, meter and threshold.

    record_crossings(conn, account, months)     # in the ingest transaction (service)
    alerts = AlertSettings(accounts)
    cfg, secret = alerts.configure("acme", "https://hooks.example/usage", "ops")
    AlertDeliverer(accounts).deliver_due()      # the metering worker runs this

When an account's usage of a meter in a calendar month (UTC) reaches 80% and then
100% of its plan's monthly allowance, a row is added to `account_usage_alerts`
inside the transaction that recorded the usage. The row's key is (account, month,
meter, threshold), so each threshold fires once a month however often or however
concurrently usage arrives, and a resent batch changes nothing. Meters with no
allowance (0) or an unlimited one (enterprise) never alert.

Delivery is asynchronous (`AlertDeliverer`, run by the API's metering worker): each
pending alert is POSTed to the account's webhook, if one is configured, in the same
wire format as the Guard kit's decision webhook (`scruple.guard.kit.notify`):

    Scrumple-Event-Id:   evt_<24 hex>, stable for the alert (receivers de-duplicate)
    Scrumple-Timestamp:  unix seconds
    Scrumple-Signature:  v1=<hex HMAC-SHA256(secret, f"{timestamp}.{body}")>

so `scruple.guard.kit.notify.verify_signature` is the receiver's check. The URL is
the customer's, so the request goes through `scruple.integrations.safehttp`
(https only, no private or metadata addresses, no redirects). 2xx: delivered.
408/425/429/5xx and transport errors: retried with exponential backoff up to
`max_attempts`, then failed. Other answers and refused URLs: failed. An alert for an
account with no webhook is marked `no_webhook` (configuring one later does not
replay old alerts).

The signing secret is generated here, returned once by the admin endpoint, and
stored sealed (`SCRUPLE_FIELD_KEYS`, as integration webhook secrets are).
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from scruple.accounts.models import Account, month_bounds
from scruple.accounts.plans import Meter, plan_spec
from scruple.audit.log import AuditLog
from scruple.auth.models import DEFAULT_TENANT
from scruple.storage import account_metering as tables
from scruple.storage.lazy import Dialect, ensure_tables, table_exists
from scruple.storage.sql import Connection, Row

if TYPE_CHECKING:
    from scruple.accounts.service import AccountService
    from scruple.integrations.runtime import Runtime

LOG = logging.getLogger("scruple.accounts.alerts")

THRESHOLDS: Final = tables.THRESHOLDS  # percent of the monthly allowance
EVENT_KIND: Final = "scrumple.usage.alert"
EVENT_VERSION: Final = "1"
EVENT_ALERTS_CONFIGURED: Final = "accounts.alerts_configured"
RETRY_STATUS: Final = frozenset({408, 425, 429, 500, 502, 503, 504})
MAX_URL: Final = 2_048


def _ts(d: datetime) -> str:
    return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _dt(s: str | None) -> datetime | None:
    return None if s is None else datetime.fromisoformat(s.replace("Z", "+00:00"))


# --- recording (inside the ingest transaction) --------------------------------------------


def crossed(used: int, included: int | None) -> tuple[int, ...]:
    """The thresholds `used` has reached against `included` (none for 0 or unlimited)."""
    if included is None or included <= 0:
        return ()
    return tuple(t for t in THRESHOLDS if used * 100 >= included * t)


def record_crossings(
    conn: Connection, dialect: Dialect, account: Account, months: Iterable[str], now: datetime
) -> int:
    """Add an alert row for each threshold the account's usage has reached in `months`
    (on the plan it is on now). Idempotent. Call it in the transaction that recorded
    the usage, after the inserts; returns the number of new alerts."""
    spec = plan_spec(account.plan)
    if all(spec.included(m) in (None, 0) for m in Meter):
        return 0
    ensure_tables(conn, tables.statements(dialect), dialect)
    added = 0
    for month in sorted(set(months)):
        start, end = month_bounds(month)
        rows = conn.query(
            "SELECT meter, SUM(quantity) AS q FROM account_usage_events "
            "WHERE account_id=? AND occurred_at>=? AND occurred_at<? GROUP BY meter",
            (account.account_id, _ts(start), _ts(end)),
        )
        for r in rows:
            meter = Meter(r["meter"])
            used, inc = int(r["q"]), spec.included(meter)
            for t in crossed(used, inc):
                assert inc is not None
                exists = conn.query(
                    "SELECT 1 FROM account_usage_alerts WHERE account_id=? AND month=? "
                    "AND meter=? AND threshold=?",
                    (account.account_id, month, meter.value, t),
                )
                if exists:
                    continue
                conn.execute(
                    "INSERT INTO account_usage_alerts (account_id, month, meter, threshold, "
                    "used, included, created_at, status) VALUES (?,?,?,?,?,?,?,'pending') "
                    "ON CONFLICT (account_id, month, meter, threshold) DO NOTHING",
                    (account.account_id, month, meter.value, t, used, inc, _ts(now)),
                )
                added += 1
    return added


# --- settings (admin) ------------------------------------------------------------------------


class AlertConfigIn(BaseModel):
    """`POST /v1/accounts/{account_id}/alerts`: where alerts go (null: nowhere)."""

    model_config = ConfigDict(extra="forbid")

    webhook_url: str | None = Field(default=None, max_length=MAX_URL)
    rotate_secret: bool = False


class AlertConfig(BaseModel):
    """An account's alert settings. `secret` is present only in the answer that
    generated it (the first URL, or `rotate_secret`)."""

    model_config = ConfigDict(frozen=True)

    account_id: str
    webhook_url: str | None = None
    thresholds: tuple[int, ...] = THRESHOLDS
    updated_at: datetime | None = None
    secret: str | None = None


class UsageAlert(BaseModel):
    """One threshold crossing and its delivery state."""

    model_config = ConfigDict(frozen=True)

    account_id: str
    month: str
    meter: Meter
    threshold: int
    used: int
    included: int
    created_at: datetime
    status: str
    attempts: int
    delivered_at: datetime | None = None
    last_error: str | None = None


def check_url(url: str, *, allow_http: bool = False) -> str:
    """The URL's shape (the address check happens at delivery, on each request)."""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme != "https" and not (allow_http and scheme == "http"):
        raise ValueError("the alert webhook must be an https:// URL")
    if not parts.hostname or parts.username or parts.password or parts.fragment:
        raise ValueError("the alert webhook URL needs a host and no credentials or fragment")
    return url


def _runtime_from_env() -> Runtime:
    from scruple.integrations.runtime import Runtime

    return Runtime.from_env()


class AlertSettings:
    """Per-account webhook settings and the recorded alerts."""

    def __init__(
        self,
        accounts: AccountService,
        runtime: Callable[[], Runtime] = _runtime_from_env,
    ) -> None:
        self._accounts = accounts
        self._runtime_factory = runtime
        self._runtime: Runtime | None = None
        self._lock = threading.Lock()

    @property
    def runtime(self) -> Runtime:
        with self._lock:
            if self._runtime is None:
                self._runtime = self._runtime_factory()
            return self._runtime

    @property
    def _conn(self) -> tuple[Connection, Dialect]:
        from scruple.storage.lazy import connection_of

        return connection_of(self._accounts.storage)

    def _owned(self, account_id: str, tenant: str) -> Account:
        from scruple.accounts.service import UnknownAccountError

        acct = self._accounts.get_account(account_id)
        if acct is None or acct.tenant != tenant:
            raise UnknownAccountError(f"no account {account_id} in tenant {tenant}")
        return acct

    def _row(self, account_id: str) -> Row | None:
        conn, dialect = self._conn
        if not table_exists(conn, dialect, tables.ALERT_SETTINGS):
            return None
        rows = conn.query("SELECT * FROM account_alert_settings WHERE account_id=?", (account_id,))
        return rows[0] if rows else None

    def get(self, account_id: str, tenant: str = DEFAULT_TENANT) -> AlertConfig:
        self._owned(account_id, tenant)
        r = self._row(account_id)
        if r is None:
            return AlertConfig(account_id=account_id)
        return AlertConfig(
            account_id=account_id, webhook_url=r["webhook_url"], updated_at=_dt(r["updated_at"])
        )

    def configure(
        self,
        account_id: str,
        webhook_url: str | None,
        actor: str,
        tenant: str = DEFAULT_TENANT,
        *,
        rotate_secret: bool = False,
    ) -> AlertConfig:
        """Set (or clear) the account's alert webhook. A secret is generated with the
        first URL or on `rotate_secret`, and returned this once. Audited."""
        self._owned(account_id, tenant)
        rt = self.runtime
        if webhook_url is not None:
            check_url(webhook_url, allow_http=rt.dev)
        conn, dialect = self._conn
        ensure_tables(conn, tables.statements(dialect), dialect)
        now = _ts(self._accounts.now())
        secret: str | None = None
        with conn.transaction():
            r = self._row(account_id)
            sealed = None if r is None else r["secret_sealed"]
            if webhook_url is not None and (sealed is None or rotate_secret):
                secret = "whsec_" + secrets.token_urlsafe(32)
                sealed = rt.seal(secret, _context(account_id))  # SealError: not configured
            conn.execute(
                "INSERT INTO account_alert_settings (account_id, webhook_url, secret_sealed, "
                "updated_at, updated_by) VALUES (?,?,?,?,?) ON CONFLICT (account_id) DO UPDATE "
                "SET webhook_url=excluded.webhook_url, secret_sealed=excluded.secret_sealed, "
                "updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                (account_id, webhook_url, sealed, now, actor),
            )
            AuditLog(self._accounts.storage.for_tenant(tenant), self._accounts.clock).append(
                EVENT_ALERTS_CONFIGURED,
                actor,
                {
                    "account_id": account_id,
                    "webhook_host": urlsplit(webhook_url).hostname if webhook_url else None,
                    "secret_rotated": secret is not None,
                },
            )
        out = self.get(account_id, tenant)
        return out.model_copy(update={"secret": secret})

    def secret(self, account_id: str) -> tuple[str, str] | None:
        """(url, secret) for delivery, or None when no webhook is set."""
        r = self._row(account_id)
        if r is None or not r["webhook_url"] or not r["secret_sealed"]:
            return None
        return r["webhook_url"], self.runtime.open(r["secret_sealed"], _context(account_id))

    def alerts(self, account_id: str | None = None) -> list[UsageAlert]:
        conn, dialect = self._conn
        if not table_exists(conn, dialect, tables.ALERTS):
            return []
        sql = "SELECT * FROM account_usage_alerts"
        params: tuple[object, ...] = ()
        if account_id is not None:
            sql += " WHERE account_id=?"
            params = (account_id,)
        rows = conn.query(sql + " ORDER BY month, account_id, meter, threshold", params)
        return [
            UsageAlert(
                account_id=r["account_id"],
                month=r["month"],
                meter=Meter(r["meter"]),
                threshold=int(r["threshold"]),
                used=int(r["used"]),
                included=int(r["included"]),
                created_at=datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")),
                status=r["status"],
                attempts=int(r["attempts"]),
                delivered_at=_dt(r["delivered_at"]),
                last_error=r["last_error"],
            )
            for r in rows
        ]


def _context(account_id: str) -> str:
    return f"account-alerts:{account_id}"


def event_body(r: Row) -> dict[str, Any]:
    """The JSON body of one alert row (deterministic: no delivery time in it)."""
    return {
        "kind": EVENT_KIND,
        "version": EVENT_VERSION,
        "account_id": r["account_id"],
        "month": r["month"],
        "meter": r["meter"],
        "threshold_percent": int(r["threshold"]),
        "used": int(r["used"]),
        "included": int(r["included"]),
        "at": r["created_at"],
    }


def event_id(account_id: str, month: str, meter: str, threshold: int) -> str:
    digest = hashlib.sha256(f"{account_id}|{month}|{meter}|{threshold}".encode()).hexdigest()
    return "evt_" + digest[:24]


class AlertDeliverer:
    """Sends pending alerts to each account's webhook (see the module doc)."""

    def __init__(
        self,
        settings: AlertSettings,
        *,
        clock: Callable[[], float] | None = None,
        backoff_s: float = 30.0,
        max_backoff_s: float = 3_600.0,
        max_attempts: int = 8,
        limit: int = 200,
    ) -> None:
        self.settings = settings
        self._clock = clock
        self._backoff = backoff_s
        self._max_backoff = max_backoff_s
        self._max_attempts = max_attempts
        self._limit = limit
        self._lock = threading.Lock()

    def deliver_due(self) -> dict[str, int]:
        """One pass over due alerts; counts per outcome. Never raises for one alert."""
        accounts = self.settings._accounts
        conn, dialect = self.settings._conn
        out: dict[str, int] = {}
        if not table_exists(conn, dialect, tables.ALERTS):
            return out
        with self._lock:
            now = accounts.now()
            rows = conn.query(
                "SELECT * FROM account_usage_alerts WHERE status='pending' AND "
                "(next_attempt_at IS NULL OR next_attempt_at <= ?) "
                "ORDER BY created_at, account_id, meter, threshold LIMIT ?",
                (_ts(now), self._limit),
            )
            for r in rows:
                outcome = self._deliver(conn, r, now)
                out[outcome] = out.get(outcome, 0) + 1
        return out

    def _set(self, conn: Connection, r: Row, sets: str, params: tuple[object, ...]) -> None:
        with conn.transaction():
            conn.execute(
                f"UPDATE account_usage_alerts SET {sets} "  # noqa: S608  # nosec B608 - literal column lists
                "WHERE account_id=? AND month=? AND meter=? AND threshold=? AND status='pending'",
                (*params, r["account_id"], r["month"], r["meter"], r["threshold"]),
            )

    def _deliver(self, conn: Connection, r: Row, now: datetime) -> str:
        from scruple.guard.kit.notify import (
            EVENT_ID_HEADER,
            SIGNATURE_HEADER,
            TIMESTAMP_HEADER,
            sign,
        )

        attempts = int(r["attempts"]) + 1
        try:
            target = self.settings.secret(r["account_id"])
        except Exception as exc:  # a secret that cannot be opened (keys rotated away)
            self._set(conn, r, "status='failed', attempts=?, last_error=?", (attempts, str(exc)))
            return "failed"
        if target is None:
            self._set(conn, r, "status='no_webhook'", ())
            return "no_webhook"
        url, secret = target
        body = json.dumps(event_body(r), sort_keys=True, separators=(",", ":")).encode()
        ts = int(self._clock() if self._clock else now.timestamp())
        headers = {
            "Content-Type": "application/json",
            EVENT_ID_HEADER: event_id(r["account_id"], r["month"], r["meter"], r["threshold"]),
            TIMESTAMP_HEADER: str(ts),
            SIGNATURE_HEADER: sign(secret, ts, body),
        }
        from scruple.integrations.safehttp import UnsafeURLError

        status: int | None = None
        try:
            resp = self.settings.runtime.http.post(url, headers=headers, content=body)
            status = resp.status_code
            error = f"HTTP {status}"
        except UnsafeURLError as exc:
            self._set(conn, r, "status='failed', attempts=?, last_error=?", (attempts, str(exc)))
            return "failed"
        except Exception as exc:  # transport errors: retried
            error = f"{type(exc).__name__}: {exc}"[:300]
        if status is not None and 200 <= status < 300:
            self._set(
                conn,
                r,
                "status='delivered', attempts=?, delivered_at=?, last_error=NULL",
                (attempts, _ts(now)),
            )
            return "delivered"
        if (status is None or status in RETRY_STATUS) and attempts < self._max_attempts:
            delay = min(self._max_backoff, self._backoff * 2 ** (attempts - 1))
            self._set(
                conn,
                r,
                "attempts=?, next_attempt_at=?, last_error=?",
                (attempts, _ts(now + timedelta(seconds=delay)), error),
            )
            return "retry"
        self._set(conn, r, "status='failed', attempts=?, last_error=?", (attempts, error))
        LOG.warning("usage alert for %s not delivered: %s", r["account_id"], error)
        return "failed"


__all__ = [
    "EVENT_ALERTS_CONFIGURED",
    "EVENT_KIND",
    "THRESHOLDS",
    "AlertConfig",
    "AlertConfigIn",
    "AlertDeliverer",
    "AlertSettings",
    "UsageAlert",
    "check_url",
    "crossed",
    "event_body",
    "event_id",
    "record_crossings",
]
