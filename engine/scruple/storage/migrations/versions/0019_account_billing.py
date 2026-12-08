"""account billing: Stripe customer, design-partner flag, plan event times, processed events

Revision ID: 0019
Revises: 0018

Frozen copy of `scruple.storage.account_billing.POSTGRES_DDL` at the time of writing.
On SQLite the tables are created on first use instead. Never edit a released
migration; add a new revision.
"""

from __future__ import annotations

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

UPGRADE = """
CREATE TABLE IF NOT EXISTS account_billing (
    account_id TEXT PRIMARY KEY REFERENCES accounts (account_id),
    stripe_customer_id TEXT,
    design_partner INTEGER NOT NULL DEFAULT 0 CHECK (design_partner IN (0, 1)),
    subscription_id TEXT,
    subscription_status TEXT,
    plan_event_at TEXT,
    plan_event_id TEXT,
    status_event_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS billing_webhook_events (
    event_id TEXT PRIMARY KEY,
    processed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS account_billing_customer
    ON account_billing (stripe_customer_id);
CREATE OR REPLACE TRIGGER account_billing_no_delete BEFORE DELETE ON account_billing
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('account_billing rows are immutable to delete');
CREATE OR REPLACE TRIGGER billing_webhook_events_no_update
    BEFORE UPDATE ON billing_webhook_events
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('billing_webhook_events is append-only');
CREATE OR REPLACE TRIGGER billing_webhook_events_no_delete
    BEFORE DELETE ON billing_webhook_events
    FOR EACH ROW EXECUTE FUNCTION scruple_refuse('billing_webhook_events is append-only');
CREATE OR REPLACE TRIGGER billing_webhook_events_no_truncate
    BEFORE TRUNCATE ON billing_webhook_events
    FOR EACH STATEMENT EXECUTE FUNCTION scruple_refuse('billing_webhook_events is append-only');
"""

DOWNGRADE = """
DROP TABLE IF EXISTS billing_webhook_events;
DROP TABLE IF EXISTS account_billing;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
