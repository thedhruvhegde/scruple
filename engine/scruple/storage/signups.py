"""Tables for self-serve signup and email sign-in (`scruple.selfserve`).

- `signups`: one row per signup request: the normalised email, its domain, the
  organisation name, the terms version accepted, and the tenant and account ids
  reserved for it. The tenant and account themselves are created only when the email
  is verified (`verified_at`), so an unverified request leaves nothing in the
  append-only account tables. Only `verified_at` ever changes, once; rows are never
  deleted.
- `signup_tokens`: the single-use links sent by email (`verify` a signup, `signin` to
  the console). Only the SHA-256 of a token is stored; the token itself exists only in
  the email. Only `used_at` ever changes, once; rows are never deleted.

Timestamps are ISO 8601 UTC text with microseconds, so they order lexicographically
on both backends. On SQLite the tables are created on first use
(`scruple.storage.lazy`); on PostgreSQL they are part of the schema (migration 0020).
"""

from __future__ import annotations

from scruple.storage.lazy import Dialect, postgres_ddl

SIGNUPS = "signups"
TOKENS = "signup_tokens"
TABLES = (SIGNUPS, TOKENS)

_SIGNUPS = f"""CREATE TABLE IF NOT EXISTS {SIGNUPS} (
    signup_id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    email_domain TEXT NOT NULL,
    org_name TEXT NOT NULL,
    terms_version TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    verified_at TEXT
)"""
_TOKENS = f"""CREATE TABLE IF NOT EXISTS {TOKENS} (
    token_hash TEXT PRIMARY KEY,
    signup_id TEXT NOT NULL REFERENCES {SIGNUPS} (signup_id),
    purpose TEXT NOT NULL CHECK (purpose IN ('verify', 'signin')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT
)"""
_INDEXES = (
    f"CREATE INDEX IF NOT EXISTS {SIGNUPS}_email ON {SIGNUPS} (email, created_at)",
    f"CREATE INDEX IF NOT EXISTS {SIGNUPS}_account ON {SIGNUPS} (account_id)",
)

_SIGNUPS_CHANGED = " OR ".join(
    f"NEW.{c} IS DISTINCT FROM OLD.{c}"
    for c in (
        "signup_id",
        "email",
        "email_domain",
        "org_name",
        "terms_version",
        "tenant_id",
        "account_id",
        "created_at",
    )
)
_TOKENS_CHANGED = " OR ".join(
    f"NEW.{c} IS DISTINCT FROM OLD.{c}"
    for c in ("token_hash", "signup_id", "purpose", "created_at", "expires_at")
)
_SIGNUP_MSG = "signup is immutable except one verification"
_TOKEN_MSG = "signup token is immutable except one use"  # noqa: S105 - an error message


def _guards(dialect: Dialect) -> tuple[str, ...]:
    signup_when = (
        f"{_SIGNUPS_CHANGED} OR (OLD.verified_at IS NOT NULL"
        " AND NEW.verified_at IS DISTINCT FROM OLD.verified_at)"
    )
    token_when = (
        f"{_TOKENS_CHANGED} OR (OLD.used_at IS NOT NULL"
        " AND NEW.used_at IS DISTINCT FROM OLD.used_at)"
    )
    out: list[str] = []
    for table, when, msg in ((SIGNUPS, signup_when, _SIGNUP_MSG), (TOKENS, token_when, _TOKEN_MSG)):
        if dialect == "sqlite":
            out += [
                f"CREATE TRIGGER IF NOT EXISTS {table}_immutable BEFORE UPDATE ON {table}\n"
                f"WHEN {when.replace('IS DISTINCT FROM', 'IS NOT')}\n"
                f"BEGIN SELECT RAISE(ABORT, '{msg}'); END",
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_delete BEFORE DELETE ON {table}\n"
                f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END",
            ]
        else:
            out += [
                f"CREATE OR REPLACE TRIGGER {table}_immutable BEFORE UPDATE ON {table}\n"
                f"    FOR EACH ROW WHEN ({when})\n"
                f"    EXECUTE FUNCTION scruple_refuse('{msg}')",
                f"CREATE OR REPLACE TRIGGER {table}_no_delete BEFORE DELETE ON {table}\n"
                f"    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('{table} is append-only')",
            ]
    return tuple(out)


def statements(dialect: Dialect) -> tuple[str, ...]:
    return (_SIGNUPS, _TOKENS, *_INDEXES, *_guards(dialect))


SQLITE_DDL = statements("sqlite")
# Keep in step with migration 0020 (a test compares the catalogs).
POSTGRES_DDL = postgres_ddl(statements("postgres"))

__all__ = ["POSTGRES_DDL", "SIGNUPS", "SQLITE_DDL", "TABLES", "TOKENS", "statements"]
