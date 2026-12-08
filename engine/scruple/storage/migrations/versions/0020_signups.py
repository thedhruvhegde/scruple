"""signups: self-serve signup requests and single-use email tokens (hashed)

Revision ID: 0020
Revises: 0019

Frozen copy of `scruple.storage.signups.POSTGRES_DDL` at the time of writing.
On SQLite the tables are created on first use instead. Never edit a released
migration; add a new revision.
"""

from __future__ import annotations

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

UPGRADE = """
CREATE TABLE IF NOT EXISTS signups (
    signup_id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    email_domain TEXT NOT NULL,
    org_name TEXT NOT NULL,
    terms_version TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    verified_at TEXT
);
CREATE TABLE IF NOT EXISTS signup_tokens (
    token_hash TEXT PRIMARY KEY,
    signup_id TEXT NOT NULL REFERENCES signups (signup_id),
    purpose TEXT NOT NULL CHECK (purpose IN ('verify', 'signin')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT
);
CREATE INDEX IF NOT EXISTS signups_email ON signups (email, created_at);
CREATE INDEX IF NOT EXISTS signups_account ON signups (account_id);
CREATE OR REPLACE TRIGGER signups_immutable BEFORE UPDATE ON signups
    FOR EACH ROW WHEN (NEW.signup_id IS DISTINCT FROM OLD.signup_id
        OR NEW.email IS DISTINCT FROM OLD.email
        OR NEW.email_domain IS DISTINCT FROM OLD.email_domain
        OR NEW.org_name IS DISTINCT FROM OLD.org_name
        OR NEW.terms_version IS DISTINCT FROM OLD.terms_version
        OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
        OR NEW.account_id IS DISTINCT FROM OLD.account_id
        OR NEW.created_at IS DISTINCT FROM OLD.created_at
        OR (OLD.verified_at IS NOT NULL AND NEW.verified_at IS DISTINCT FROM OLD.verified_at))
    EXECUTE FUNCTION scruple_refuse('signup is immutable except one verification');
CREATE OR REPLACE TRIGGER signups_no_delete BEFORE DELETE ON signups
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('signups is append-only');
CREATE OR REPLACE TRIGGER signup_tokens_immutable BEFORE UPDATE ON signup_tokens
    FOR EACH ROW WHEN (NEW.token_hash IS DISTINCT FROM OLD.token_hash
        OR NEW.signup_id IS DISTINCT FROM OLD.signup_id
        OR NEW.purpose IS DISTINCT FROM OLD.purpose
        OR NEW.created_at IS DISTINCT FROM OLD.created_at
        OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
        OR (OLD.used_at IS NOT NULL AND NEW.used_at IS DISTINCT FROM OLD.used_at))
    EXECUTE FUNCTION scruple_refuse('signup token is immutable except one use');
CREATE OR REPLACE TRIGGER signup_tokens_no_delete BEFORE DELETE ON signup_tokens
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('signup_tokens is append-only');
"""

DOWNGRADE = """
DROP TABLE IF EXISTS signup_tokens;
DROP TABLE IF EXISTS signups;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
