"""Tables for the payment network (`scruple.net.store`).

- `net_tenants`: one row per tenant. Locking it is what makes one write run at a time; it
  also holds the last document number and the head of the receipt chain.
- `net_docs`: every version of every document. Content never changes and rows are never
  deleted; only the mark `latest` is taken off when a newer version arrives.
- `net_spends`: one row per payment. What was paid to whom is fixed; its state is not.
- `net_totals`: what each mandate has spent, in hours and (`hour` = -1) for its whole life,
  so a budget check does not read old payments.
- `net_receipts`, `net_once`: append-only.
- `net_keys`: public signing keys. Only one retirement ever changes; never deleted.

Times are integer milliseconds. On SQLite the tables are created when the service first opens
the file (`scruple.storage.lazy`); on PostgreSQL they come from migration 0022.
"""

from __future__ import annotations

from scruple.storage.lazy import Dialect, append_only_triggers, postgres_ddl

_TABLES = (
    """CREATE TABLE IF NOT EXISTS net_tenants (
    tenant_id TEXT PRIMARY KEY,
    seq BIGINT NOT NULL DEFAULT 0,
    receipts BIGINT NOT NULL DEFAULT 0,
    head TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS net_docs (
    tenant_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    id TEXT NOT NULL,
    version BIGINT NOT NULL,
    seq BIGINT NOT NULL,
    body_json TEXT NOT NULL,
    at BIGINT NOT NULL,
    actor TEXT NOT NULL,
    state TEXT NOT NULL,
    ref TEXT NOT NULL,
    latest INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (tenant_id, kind, id, version)
)""",
    """CREATE TABLE IF NOT EXISTS net_spends (
    tenant_id TEXT NOT NULL,
    intent TEXT NOT NULL,
    digest TEXT NOT NULL,
    mandate TEXT NOT NULL,
    payee TEXT NOT NULL,
    reference TEXT,
    reference_key TEXT,
    currency TEXT NOT NULL,
    scale INTEGER,
    account TEXT,
    amount_minor BIGINT NOT NULL,
    approved_minor BIGINT NOT NULL,
    refunded_minor BIGINT NOT NULL,
    at BIGINT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('held', 'spent', 'released')),
    PRIMARY KEY (tenant_id, intent)
)""",
    """CREATE TABLE IF NOT EXISTS net_totals (
    tenant_id TEXT NOT NULL,
    mandate TEXT NOT NULL,
    hour BIGINT NOT NULL,
    minor BIGINT NOT NULL,
    payments BIGINT NOT NULL,
    PRIMARY KEY (tenant_id, mandate, hour)
)""",
    """CREATE TABLE IF NOT EXISTS net_receipts (
    tenant_id TEXT NOT NULL,
    seq BIGINT NOT NULL,
    digest TEXT NOT NULL,
    intent TEXT NOT NULL,
    body_json TEXT NOT NULL,
    kid TEXT NOT NULL,
    signature TEXT NOT NULL,
    PRIMARY KEY (tenant_id, seq)
)""",
    """CREATE TABLE IF NOT EXISTS net_once (
    tenant_id TEXT NOT NULL,
    purpose TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    at BIGINT NOT NULL,
    PRIMARY KEY (tenant_id, purpose, key)
)""",
    """CREATE TABLE IF NOT EXISTS net_keys (
    kid TEXT PRIMARY KEY,
    public TEXT NOT NULL,
    added_at BIGINT NOT NULL,
    retired_at BIGINT
)""",
)
_INDEXES = tuple(
    f"CREATE {unique}INDEX IF NOT EXISTS {name} ON {on}"
    for unique, name, on in (
        ("", "net_docs_seq", "net_docs (tenant_id, kind, seq) WHERE latest = 1"),
        ("", "net_docs_state", "net_docs (tenant_id, kind, state, seq) WHERE latest = 1"),
        ("", "net_docs_ref", "net_docs (tenant_id, kind, ref, seq) WHERE latest = 1"),
        ("", "net_spends_at", "net_spends (tenant_id, mandate, at)"),
        ("", "net_spends_held", "net_spends (tenant_id, mandate, at) WHERE state = 'held'"),
        ("", "net_spends_paid", "net_spends (tenant_id, payee, reference_key)"),
        ("UNIQUE ", "net_receipts_digest", "net_receipts (tenant_id, digest)"),
        ("", "net_receipts_intent", "net_receipts (tenant_id, intent, seq)"),
    )
)
# table -> (the columns that never change, one more update to refuse)
_FIXED = {
    "net_docs": (
        "tenant_id kind id version seq body_json at actor state ref",
        "NEW.latest <> 0",
    ),
    "net_spends": (
        "tenant_id intent digest mandate payee reference reference_key currency scale account",
        "",
    ),
    "net_keys": ("kid public added_at", "OLD.retired_at IS NOT NULL"),
}


def _fixed_triggers(table: str, dialect: Dialect) -> tuple[str, ...]:
    """Refuse DELETE (and TRUNCATE), and an UPDATE of anything that is fixed."""
    columns, also = _FIXED[table]
    differs = "IS NOT" if dialect == "sqlite" else "IS DISTINCT FROM"
    when = " OR ".join(
        [f"NEW.{c} {differs} OLD.{c}" for c in columns.split()] + [also] * bool(also)
    )
    update, *rest = append_only_triggers(table, dialect)
    before, after = (
        (f"ON {table}\n", f"ON {table}\nWHEN {when}\n")
        if dialect == "sqlite"
        else ("FOR EACH ROW ", f"FOR EACH ROW WHEN ({when})\n    ")
    )
    return (update.replace(before, after), *rest)


def statements(dialect: Dialect) -> tuple[str, ...]:
    return (
        *_TABLES,
        *_INDEXES,
        *(t for table in _FIXED for t in _fixed_triggers(table, dialect)),
        *append_only_triggers("net_receipts", dialect),
        *append_only_triggers("net_once", dialect),
    )


SQLITE_DDL = statements("sqlite")
# Keep in step with migration 0022 (a test compares the catalogs).
POSTGRES_DDL = postgres_ddl(statements("postgres"))

__all__ = ["POSTGRES_DDL", "SQLITE_DDL", "statements"]
