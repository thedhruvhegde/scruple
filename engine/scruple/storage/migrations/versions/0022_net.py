"""the payment network: documents, spends, totals, receipts, once-keys and signing keys

Revision ID: 0022
Revises: 0021

Frozen copy of `scruple.storage.net.POSTGRES_DDL` at the time of writing. It only adds new
tables, so it takes no lock on a table in use. On SQLite the tables are created on first use
instead. Never edit a released migration; add a new revision.
"""

from __future__ import annotations

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

UPGRADE = """
CREATE TABLE IF NOT EXISTS net_tenants (
    tenant_id TEXT PRIMARY KEY,
    seq BIGINT NOT NULL DEFAULT 0,
    receipts BIGINT NOT NULL DEFAULT 0,
    head TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS net_docs (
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
);
CREATE TABLE IF NOT EXISTS net_spends (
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
);
CREATE TABLE IF NOT EXISTS net_totals (
    tenant_id TEXT NOT NULL,
    mandate TEXT NOT NULL,
    hour BIGINT NOT NULL,
    minor BIGINT NOT NULL,
    payments BIGINT NOT NULL,
    PRIMARY KEY (tenant_id, mandate, hour)
);
CREATE TABLE IF NOT EXISTS net_receipts (
    tenant_id TEXT NOT NULL,
    seq BIGINT NOT NULL,
    digest TEXT NOT NULL,
    intent TEXT NOT NULL,
    body_json TEXT NOT NULL,
    kid TEXT NOT NULL,
    signature TEXT NOT NULL,
    PRIMARY KEY (tenant_id, seq)
);
CREATE TABLE IF NOT EXISTS net_once (
    tenant_id TEXT NOT NULL,
    purpose TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    at BIGINT NOT NULL,
    PRIMARY KEY (tenant_id, purpose, key)
);
CREATE TABLE IF NOT EXISTS net_keys (
    kid TEXT PRIMARY KEY,
    public TEXT NOT NULL,
    added_at BIGINT NOT NULL,
    retired_at BIGINT
);
CREATE INDEX IF NOT EXISTS net_docs_seq ON net_docs (tenant_id, kind, seq) WHERE latest = 1;
CREATE INDEX IF NOT EXISTS net_docs_state
    ON net_docs (tenant_id, kind, state, seq) WHERE latest = 1;
CREATE INDEX IF NOT EXISTS net_docs_ref ON net_docs (tenant_id, kind, ref, seq) WHERE latest = 1;
CREATE INDEX IF NOT EXISTS net_spends_at ON net_spends (tenant_id, mandate, at);
CREATE INDEX IF NOT EXISTS net_spends_held
    ON net_spends (tenant_id, mandate, at) WHERE state = 'held';
CREATE INDEX IF NOT EXISTS net_spends_paid ON net_spends (tenant_id, payee, reference_key);
CREATE UNIQUE INDEX IF NOT EXISTS net_receipts_digest ON net_receipts (tenant_id, digest);
CREATE INDEX IF NOT EXISTS net_receipts_intent ON net_receipts (tenant_id, intent, seq);
CREATE OR REPLACE TRIGGER net_docs_no_update BEFORE UPDATE ON net_docs
    FOR EACH ROW WHEN (NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
        OR NEW.kind IS DISTINCT FROM OLD.kind
        OR NEW.id IS DISTINCT FROM OLD.id
        OR NEW.version IS DISTINCT FROM OLD.version
        OR NEW.seq IS DISTINCT FROM OLD.seq
        OR NEW.body_json IS DISTINCT FROM OLD.body_json
        OR NEW.at IS DISTINCT FROM OLD.at
        OR NEW.actor IS DISTINCT FROM OLD.actor
        OR NEW.state IS DISTINCT FROM OLD.state
        OR NEW.ref IS DISTINCT FROM OLD.ref
        OR NEW.latest <> 0)
    EXECUTE FUNCTION scruple_refuse('net_docs is append-only');
CREATE OR REPLACE TRIGGER net_docs_no_delete BEFORE DELETE ON net_docs
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('net_docs is append-only');
CREATE OR REPLACE TRIGGER net_docs_no_truncate BEFORE TRUNCATE ON net_docs
    FOR EACH STATEMENT EXECUTE FUNCTION scruple_refuse('net_docs is append-only');
CREATE OR REPLACE TRIGGER net_spends_no_update BEFORE UPDATE ON net_spends
    FOR EACH ROW WHEN (NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
        OR NEW.intent IS DISTINCT FROM OLD.intent
        OR NEW.digest IS DISTINCT FROM OLD.digest
        OR NEW.mandate IS DISTINCT FROM OLD.mandate
        OR NEW.payee IS DISTINCT FROM OLD.payee
        OR NEW.reference IS DISTINCT FROM OLD.reference
        OR NEW.reference_key IS DISTINCT FROM OLD.reference_key
        OR NEW.currency IS DISTINCT FROM OLD.currency
        OR NEW.scale IS DISTINCT FROM OLD.scale
        OR NEW.account IS DISTINCT FROM OLD.account)
    EXECUTE FUNCTION scruple_refuse('net_spends is append-only');
CREATE OR REPLACE TRIGGER net_spends_no_delete BEFORE DELETE ON net_spends
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('net_spends is append-only');
CREATE OR REPLACE TRIGGER net_spends_no_truncate BEFORE TRUNCATE ON net_spends
    FOR EACH STATEMENT EXECUTE FUNCTION scruple_refuse('net_spends is append-only');
CREATE OR REPLACE TRIGGER net_keys_no_update BEFORE UPDATE ON net_keys
    FOR EACH ROW WHEN (NEW.kid IS DISTINCT FROM OLD.kid
        OR NEW.public IS DISTINCT FROM OLD.public
        OR NEW.added_at IS DISTINCT FROM OLD.added_at
        OR OLD.retired_at IS NOT NULL)
    EXECUTE FUNCTION scruple_refuse('net_keys is append-only');
CREATE OR REPLACE TRIGGER net_keys_no_delete BEFORE DELETE ON net_keys
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('net_keys is append-only');
CREATE OR REPLACE TRIGGER net_keys_no_truncate BEFORE TRUNCATE ON net_keys
    FOR EACH STATEMENT EXECUTE FUNCTION scruple_refuse('net_keys is append-only');
CREATE OR REPLACE TRIGGER net_receipts_no_update BEFORE UPDATE ON net_receipts
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('net_receipts is append-only');
CREATE OR REPLACE TRIGGER net_receipts_no_delete BEFORE DELETE ON net_receipts
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('net_receipts is append-only');
CREATE OR REPLACE TRIGGER net_receipts_no_truncate BEFORE TRUNCATE ON net_receipts
    FOR EACH STATEMENT EXECUTE FUNCTION scruple_refuse('net_receipts is append-only');
CREATE OR REPLACE TRIGGER net_once_no_update BEFORE UPDATE ON net_once
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('net_once is append-only');
CREATE OR REPLACE TRIGGER net_once_no_delete BEFORE DELETE ON net_once
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('net_once is append-only');
CREATE OR REPLACE TRIGGER net_once_no_truncate BEFORE TRUNCATE ON net_once
    FOR EACH STATEMENT EXECUTE FUNCTION scruple_refuse('net_once is append-only');
"""

DOWNGRADE = """
DROP TABLE IF EXISTS net_keys, net_once, net_receipts, net_totals, net_spends, net_docs,
    net_tenants;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
