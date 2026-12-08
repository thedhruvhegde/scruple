"""Tables that link accounts to Stripe billing (`scruple.accounts.billing_link`).

- `account_billing`: one row per account that billing has touched: its Stripe customer
  id, whether it is a design partner (allowed the design-partner coupon), its
  subscription id and status, and the Stripe event time of the last plan change and
  of the last status change applied, so an older event delivered late never undoes a
  newer one. Rows change in place (the audit chain records each change) and are
  never deleted.
- `billing_webhook_events`: the Stripe event ids the billing webhook has processed,
  so a redelivery, even after a restart, changes nothing. Append-only.

Timestamps are ISO 8601 UTC text with microseconds, so they order lexicographically
on both backends. On SQLite the tables are created on first use
(`scruple.storage.lazy`); on PostgreSQL they are part of the schema (migration 0019).
"""

from __future__ import annotations

from scruple.storage.lazy import Dialect, append_only_triggers, postgres_ddl

BILLING = "account_billing"
EVENTS = "billing_webhook_events"
TABLES = (BILLING, EVENTS)

_BILLING = f"""CREATE TABLE IF NOT EXISTS {BILLING} (
    account_id TEXT PRIMARY KEY REFERENCES accounts (account_id),
    stripe_customer_id TEXT,
    design_partner INTEGER NOT NULL DEFAULT 0 CHECK (design_partner IN (0, 1)),
    subscription_id TEXT,
    subscription_status TEXT,
    plan_event_at TEXT,
    plan_event_id TEXT,
    status_event_at TEXT,
    updated_at TEXT NOT NULL
)"""
_EVENTS = f"""CREATE TABLE IF NOT EXISTS {EVENTS} (
    event_id TEXT PRIMARY KEY,
    processed_at TEXT NOT NULL
)"""
_INDEXES = (f"CREATE INDEX IF NOT EXISTS {BILLING}_customer ON {BILLING} (stripe_customer_id)",)
_NO_DELETE = f"'{BILLING} rows are immutable to delete'"


def _guards(dialect: Dialect) -> tuple[str, ...]:
    if dialect == "sqlite":
        return (
            f"CREATE TRIGGER IF NOT EXISTS {BILLING}_no_delete BEFORE DELETE ON {BILLING}\n"
            f"BEGIN SELECT RAISE(ABORT, {_NO_DELETE}); END",
        )
    return (
        f"CREATE OR REPLACE TRIGGER {BILLING}_no_delete BEFORE DELETE ON {BILLING}\n"
        f"    FOR EACH ROW EXECUTE FUNCTION scruple_refuse({_NO_DELETE})",
    )


def statements(dialect: Dialect) -> tuple[str, ...]:
    return (
        _BILLING,
        _EVENTS,
        *_INDEXES,
        *_guards(dialect),
        *append_only_triggers(EVENTS, dialect),
    )


SQLITE_DDL = statements("sqlite")
# Keep in step with migration 0019 (a test compares the catalogs).
POSTGRES_DDL = postgres_ddl(statements("postgres"))

__all__ = ["BILLING", "EVENTS", "POSTGRES_DDL", "SQLITE_DDL", "TABLES", "statements"]
