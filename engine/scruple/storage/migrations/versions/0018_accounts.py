"""accounts: accounts, their API keys and metered usage (scruple.accounts)

Revision ID: 0018
Revises: 0017

Frozen copy of `scruple.storage.accounts.POSTGRES_DDL` at the time of writing. On
SQLite the tables are created on first use instead. Never edit a released migration;
add a new revision.
"""

from __future__ import annotations

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

UPGRADE = """
CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    name TEXT NOT NULL,
    plan TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS account_keys (
    key_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts (account_id),
    tenant_id TEXT NOT NULL,
    secret_hash TEXT NOT NULL,
    description TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS account_usage_events (
    account_id TEXT NOT NULL REFERENCES accounts (account_id),
    idempotency_key TEXT NOT NULL,
    meter TEXT NOT NULL,
    quantity BIGINT NOT NULL CHECK (quantity >= 0),
    occurred_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (account_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS account_keys_account
    ON account_keys (tenant_id, account_id, created_at);
CREATE INDEX IF NOT EXISTS account_usage_events_month
    ON account_usage_events (account_id, occurred_at);
CREATE OR REPLACE TRIGGER account_keys_immutable BEFORE UPDATE ON account_keys
    FOR EACH ROW WHEN (NEW.key_id IS DISTINCT FROM OLD.key_id
        OR NEW.account_id IS DISTINCT FROM OLD.account_id
        OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
        OR NEW.secret_hash IS DISTINCT FROM OLD.secret_hash
        OR NEW.description IS DISTINCT FROM OLD.description
        OR NEW.created_at IS DISTINCT FROM OLD.created_at
        OR NEW.created_by IS DISTINCT FROM OLD.created_by
        OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at))
    EXECUTE FUNCTION scruple_refuse(
        'account key is immutable except last use and one revocation');
CREATE OR REPLACE TRIGGER account_keys_no_delete BEFORE DELETE ON account_keys
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('account_keys is append-only');
CREATE OR REPLACE TRIGGER accounts_immutable BEFORE UPDATE ON accounts
    FOR EACH ROW WHEN (NEW.account_id IS DISTINCT FROM OLD.account_id
        OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
        OR NEW.name IS DISTINCT FROM OLD.name
        OR NEW.created_at IS DISTINCT FROM OLD.created_at
        OR NEW.created_by IS DISTINCT FROM OLD.created_by)
    EXECUTE FUNCTION scruple_refuse('account is immutable except its plan');
CREATE OR REPLACE TRIGGER accounts_no_delete BEFORE DELETE ON accounts
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('accounts is append-only');
CREATE OR REPLACE TRIGGER account_usage_events_no_update BEFORE UPDATE ON account_usage_events
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('account_usage_events is append-only');
CREATE OR REPLACE TRIGGER account_usage_events_no_delete BEFORE DELETE ON account_usage_events
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('account_usage_events is append-only');
CREATE OR REPLACE TRIGGER account_usage_events_no_truncate
    BEFORE TRUNCATE ON account_usage_events
    FOR EACH STATEMENT EXECUTE FUNCTION scruple_refuse('account_usage_events is append-only');
"""

DOWNGRADE = """
DROP TABLE IF EXISTS account_usage_events;
DROP TABLE IF EXISTS account_keys;
DROP TABLE IF EXISTS accounts;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
