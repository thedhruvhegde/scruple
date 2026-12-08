"""Tables for the durable side of account metering: the Stripe usage outbox and usage
alerts (`scruple.billing.outbox`, `scruple.accounts.alerts`).

- `account_usage_outbox`: one row per usage event that is to reach Stripe's meters,
  written in the same transaction as the event itself (`account_usage_events`), or
  later by `scrumple billing usage reconcile`. `status` is `pending` (not yet accepted
  by Stripe), `sent`, `skipped` (no Stripe customer, no Stripe meter, too old for
  Stripe) or `failed` (Stripe refused it). `identifier` is the Stripe meter event the
  row was claimed into: once set it never changes, so a resend after a crash carries
  the same identifier and Stripe de-duplicates it. The event's identity and quantity
  are immutable; only the delivery columns change. Rows are never deleted.
- `account_alert_settings`: per account, the webhook usage alerts go to and its
  signing secret, sealed (`scruple.security.crypto`). Updated in place.
- `account_usage_alerts`: one row per (account, month, meter, threshold) crossed, so
  each threshold fires once a month however often usage is ingested. The identity
  and the usage that crossed it are immutable; only delivery columns change; rows are
  never deleted.

Timestamps are ISO 8601 UTC text with microseconds, so they order lexicographically
on both backends. On SQLite the tables are created on first use
(`scruple.storage.lazy`); on PostgreSQL they are part of the schema (migration 0020).
"""

from __future__ import annotations

from scruple.storage.lazy import Dialect, postgres_ddl

OUTBOX = "account_usage_outbox"
ALERT_SETTINGS = "account_alert_settings"
ALERTS = "account_usage_alerts"
TABLES = (OUTBOX, ALERT_SETTINGS, ALERTS)

OUTBOX_STATUSES = ("pending", "sent", "skipped", "failed")
ALERT_STATUSES = ("pending", "delivered", "failed", "no_webhook")
THRESHOLDS = (80, 100)

_OUTBOX = f"""CREATE TABLE IF NOT EXISTS {OUTBOX} (
    account_id TEXT NOT NULL REFERENCES accounts (account_id),
    idempotency_key TEXT NOT NULL,
    meter TEXT NOT NULL,
    quantity BIGINT NOT NULL CHECK (quantity >= 0),
    occurred_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'sent', 'skipped', 'failed')),
    identifier TEXT,
    customer_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    last_error TEXT,
    sent_at TEXT,
    PRIMARY KEY (account_id, idempotency_key)
)"""
_ALERT_SETTINGS = f"""CREATE TABLE IF NOT EXISTS {ALERT_SETTINGS} (
    account_id TEXT PRIMARY KEY REFERENCES accounts (account_id),
    webhook_url TEXT,
    secret_sealed TEXT,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
)"""
_ALERTS = f"""CREATE TABLE IF NOT EXISTS {ALERTS} (
    account_id TEXT NOT NULL REFERENCES accounts (account_id),
    month TEXT NOT NULL,
    meter TEXT NOT NULL,
    threshold INTEGER NOT NULL CHECK (threshold IN (80, 100)),
    used BIGINT NOT NULL,
    included BIGINT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'delivered', 'failed', 'no_webhook')),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    last_error TEXT,
    delivered_at TEXT,
    PRIMARY KEY (account_id, month, meter, threshold)
)"""
_INDEXES = (
    f"CREATE INDEX IF NOT EXISTS {OUTBOX}_due ON {OUTBOX} (status, next_attempt_at)",
    f"CREATE INDEX IF NOT EXISTS {OUTBOX}_identifier ON {OUTBOX} (identifier)",
    f"CREATE INDEX IF NOT EXISTS {OUTBOX}_month ON {OUTBOX} (account_id, occurred_at)",
    f"CREATE INDEX IF NOT EXISTS {ALERTS}_due ON {ALERTS} (status, next_attempt_at)",
)

_OUTBOX_FIXED = (
    "account_id",
    "idempotency_key",
    "meter",
    "quantity",
    "occurred_at",
    "created_at",
)
_ALERTS_FIXED = ("account_id", "month", "meter", "threshold", "used", "included", "created_at")
_OUTBOX_MSG = "usage outbox rows are immutable except their delivery state"
_ALERTS_MSG = "usage alerts are immutable except their delivery state"


def _changed(cols: tuple[str, ...], op: str) -> str:
    return " OR ".join(f"NEW.{c} {op} OLD.{c}" for c in cols)


def _guards(dialect: Dialect) -> tuple[str, ...]:
    out: list[str] = []
    for table, cols, msg in (
        (OUTBOX, _OUTBOX_FIXED, _OUTBOX_MSG),
        (ALERTS, _ALERTS_FIXED, _ALERTS_MSG),
    ):
        no_delete = f"'{table} rows are immutable to delete'"
        if dialect == "sqlite":
            out += [
                f"CREATE TRIGGER IF NOT EXISTS {table}_immutable BEFORE UPDATE ON {table}\n"
                f"WHEN {_changed(cols, 'IS NOT')}\nBEGIN SELECT RAISE(ABORT, '{msg}'); END",
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_delete BEFORE DELETE ON {table}\n"
                f"BEGIN SELECT RAISE(ABORT, {no_delete}); END",
            ]
        else:
            out += [
                f"CREATE OR REPLACE TRIGGER {table}_immutable BEFORE UPDATE ON {table}\n"
                f"    FOR EACH ROW WHEN ({_changed(cols, 'IS DISTINCT FROM')})\n"
                f"    EXECUTE FUNCTION scruple_refuse('{msg}')",
                f"CREATE OR REPLACE TRIGGER {table}_no_delete BEFORE DELETE ON {table}\n"
                f"    FOR EACH ROW EXECUTE FUNCTION scruple_refuse({no_delete})",
            ]
    return tuple(out)


def statements(dialect: Dialect) -> tuple[str, ...]:
    return (_OUTBOX, _ALERT_SETTINGS, _ALERTS, *_INDEXES, *_guards(dialect))


SQLITE_DDL = statements("sqlite")
# Keep in step with migration 0020 (a test compares the catalogs).
POSTGRES_DDL = postgres_ddl(statements("postgres"))

__all__ = [
    "ALERTS",
    "ALERT_SETTINGS",
    "ALERT_STATUSES",
    "OUTBOX",
    "OUTBOX_STATUSES",
    "POSTGRES_DDL",
    "SQLITE_DDL",
    "TABLES",
    "THRESHOLDS",
    "statements",
]
