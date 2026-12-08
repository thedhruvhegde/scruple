"""account metering: the Stripe usage outbox, alert settings and usage alerts

Revision ID: 0021
Revises: 0020

Frozen copy of `scruple.storage.account_metering.POSTGRES_DDL` at the time of writing.
On SQLite the tables are created on first use instead. Never edit a released
migration; add a new revision.
"""

from __future__ import annotations

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

UPGRADE = """
CREATE TABLE IF NOT EXISTS account_usage_outbox (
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
);
CREATE TABLE IF NOT EXISTS account_alert_settings (
    account_id TEXT PRIMARY KEY REFERENCES accounts (account_id),
    webhook_url TEXT,
    secret_sealed TEXT,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS account_usage_alerts (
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
);
CREATE INDEX IF NOT EXISTS account_usage_outbox_due
    ON account_usage_outbox (status, next_attempt_at);
CREATE INDEX IF NOT EXISTS account_usage_outbox_identifier
    ON account_usage_outbox (identifier);
CREATE INDEX IF NOT EXISTS account_usage_outbox_month
    ON account_usage_outbox (account_id, occurred_at);
CREATE INDEX IF NOT EXISTS account_usage_alerts_due
    ON account_usage_alerts (status, next_attempt_at);
CREATE OR REPLACE TRIGGER account_usage_outbox_immutable
    BEFORE UPDATE ON account_usage_outbox
    FOR EACH ROW WHEN (NEW.account_id IS DISTINCT FROM OLD.account_id
        OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
        OR NEW.meter IS DISTINCT FROM OLD.meter
        OR NEW.quantity IS DISTINCT FROM OLD.quantity
        OR NEW.occurred_at IS DISTINCT FROM OLD.occurred_at
        OR NEW.created_at IS DISTINCT FROM OLD.created_at)
    EXECUTE FUNCTION scruple_refuse('usage outbox rows are immutable except their delivery state');
CREATE OR REPLACE TRIGGER account_usage_outbox_no_delete
    BEFORE DELETE ON account_usage_outbox
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse(
        'account_usage_outbox rows are immutable to delete');
CREATE OR REPLACE TRIGGER account_usage_alerts_immutable
    BEFORE UPDATE ON account_usage_alerts
    FOR EACH ROW WHEN (NEW.account_id IS DISTINCT FROM OLD.account_id
        OR NEW.month IS DISTINCT FROM OLD.month
        OR NEW.meter IS DISTINCT FROM OLD.meter
        OR NEW.threshold IS DISTINCT FROM OLD.threshold
        OR NEW.used IS DISTINCT FROM OLD.used
        OR NEW.included IS DISTINCT FROM OLD.included
        OR NEW.created_at IS DISTINCT FROM OLD.created_at)
    EXECUTE FUNCTION scruple_refuse('usage alerts are immutable except their delivery state');
CREATE OR REPLACE TRIGGER account_usage_alerts_no_delete
    BEFORE DELETE ON account_usage_alerts
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse(
        'account_usage_alerts rows are immutable to delete');
"""

DOWNGRADE = """
DROP TABLE IF EXISTS account_usage_alerts;
DROP TABLE IF EXISTS account_alert_settings;
DROP TABLE IF EXISTS account_usage_outbox;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
