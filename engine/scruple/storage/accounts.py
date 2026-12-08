"""Tables for accounts, their API keys and their metered usage (`scruple.accounts`).

- `accounts`: one row per account (an organisation that holds keys and a plan). The
  plan and `updated_at` change when the plan does; nothing else is ever updated and a
  row is never deleted.
- `account_keys`: one row per issued key. Only a salted scrypt hash of the secret is
  stored (`scrypt$n$r$p$salt$hash`); `key_id` is the public prefix used for lookup.
  Only `last_used_at` and one revocation ever change; rows are never deleted.
- `account_usage_events`: append-only usage, unique per (account, idempotency key),
  so ingesting the same event twice is a no-op.

Timestamps are ISO 8601 UTC text with microseconds, so they order lexicographically
on both backends. On SQLite the tables are created on first write
(`scruple.storage.lazy`); on PostgreSQL they are part of the schema (migration 0018).
"""

from __future__ import annotations

from scruple.storage.lazy import Dialect, append_only_triggers, postgres_ddl

ACCOUNTS = "accounts"
KEYS = "account_keys"
EVENTS = "account_usage_events"
TABLES = (ACCOUNTS, KEYS, EVENTS)

_ACCOUNTS = f"""CREATE TABLE IF NOT EXISTS {ACCOUNTS} (
    account_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    name TEXT NOT NULL,
    plan TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
)"""
_KEYS = f"""CREATE TABLE IF NOT EXISTS {KEYS} (
    key_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES {ACCOUNTS} (account_id),
    tenant_id TEXT NOT NULL,
    secret_hash TEXT NOT NULL,
    description TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT
)"""
_EVENTS = f"""CREATE TABLE IF NOT EXISTS {EVENTS} (
    account_id TEXT NOT NULL REFERENCES {ACCOUNTS} (account_id),
    idempotency_key TEXT NOT NULL,
    meter TEXT NOT NULL,
    quantity BIGINT NOT NULL CHECK (quantity >= 0),
    occurred_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (account_id, idempotency_key)
)"""
_INDEXES = (
    f"CREATE INDEX IF NOT EXISTS {KEYS}_account ON {KEYS} (tenant_id, account_id, created_at)",
    f"CREATE INDEX IF NOT EXISTS {EVENTS}_month ON {EVENTS} (account_id, occurred_at)",
)

_KEYS_CHANGED = " OR ".join(
    f"NEW.{c} IS DISTINCT FROM OLD.{c}"
    for c in (
        "key_id",
        "account_id",
        "tenant_id",
        "secret_hash",
        "description",
        "created_at",
        "created_by",
    )
)
_ACCOUNTS_CHANGED = " OR ".join(
    f"NEW.{c} IS DISTINCT FROM OLD.{c}"
    for c in ("account_id", "tenant_id", "name", "created_at", "created_by")
)
_KEY_MSG = "account key is immutable except last use and one revocation"
_ACCOUNT_MSG = "account is immutable except its plan"


def _guards(dialect: Dialect) -> tuple[str, ...]:
    key_when = (
        f"{_KEYS_CHANGED} OR (OLD.revoked_at IS NOT NULL"
        " AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at)"
    )
    if dialect == "sqlite":
        sqlite_key_when = key_when.replace("IS DISTINCT FROM", "IS NOT")
        sqlite_acct_when = _ACCOUNTS_CHANGED.replace("IS DISTINCT FROM", "IS NOT")
        return (
            f"CREATE TRIGGER IF NOT EXISTS {KEYS}_immutable BEFORE UPDATE ON {KEYS}\n"
            f"WHEN {sqlite_key_when}\nBEGIN SELECT RAISE(ABORT, '{_KEY_MSG}'); END",
            f"CREATE TRIGGER IF NOT EXISTS {KEYS}_no_delete BEFORE DELETE ON {KEYS}\n"
            f"BEGIN SELECT RAISE(ABORT, '{KEYS} is append-only'); END",
            f"CREATE TRIGGER IF NOT EXISTS {ACCOUNTS}_immutable BEFORE UPDATE ON {ACCOUNTS}\n"
            f"WHEN {sqlite_acct_when}\nBEGIN SELECT RAISE(ABORT, '{_ACCOUNT_MSG}'); END",
            f"CREATE TRIGGER IF NOT EXISTS {ACCOUNTS}_no_delete BEFORE DELETE ON {ACCOUNTS}\n"
            f"BEGIN SELECT RAISE(ABORT, '{ACCOUNTS} is append-only'); END",
        )
    return (
        f"CREATE OR REPLACE TRIGGER {KEYS}_immutable BEFORE UPDATE ON {KEYS}\n"
        f"    FOR EACH ROW WHEN ({key_when})\n"
        f"    EXECUTE FUNCTION scruple_refuse('{_KEY_MSG}')",
        f"CREATE OR REPLACE TRIGGER {KEYS}_no_delete BEFORE DELETE ON {KEYS}\n"
        f"    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('{KEYS} is append-only')",
        f"CREATE OR REPLACE TRIGGER {ACCOUNTS}_immutable BEFORE UPDATE ON {ACCOUNTS}\n"
        f"    FOR EACH ROW WHEN ({_ACCOUNTS_CHANGED})\n"
        f"    EXECUTE FUNCTION scruple_refuse('{_ACCOUNT_MSG}')",
        f"CREATE OR REPLACE TRIGGER {ACCOUNTS}_no_delete BEFORE DELETE ON {ACCOUNTS}\n"
        f"    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('{ACCOUNTS} is append-only')",
    )


def statements(dialect: Dialect) -> tuple[str, ...]:
    return (
        _ACCOUNTS,
        _KEYS,
        _EVENTS,
        *_INDEXES,
        *_guards(dialect),
        *append_only_triggers(EVENTS, dialect),
    )


SQLITE_DDL = statements("sqlite")
# Keep in step with migration 0018 (a test compares the catalogs).
POSTGRES_DDL = postgres_ddl(statements("postgres"))

__all__ = ["ACCOUNTS", "EVENTS", "KEYS", "POSTGRES_DDL", "SQLITE_DDL", "TABLES", "statements"]
