"""Account tables on every backend: the service round-trips, the database refuses
deletes and edits outside the mutable columns, and SQLite creates the tables only on
first write."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from scruple.accounts.models import UsageIn
from scruple.accounts.plans import Meter, PlanName
from scruple.accounts.service import AccountService
from scruple.auth.keys import ScryptParams
from scruple.clock import SteppingClock
from scruple.storage import ImmutableHistoryError, SQLiteStorage
from scruple.storage import accounts as tables
from scruple.storage.lazy import table_exists

T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)


def _svc(store: Any) -> AccountService:
    return AccountService(store, SteppingClock(T0), ScryptParams(n=1024))


def _refused(store: Any, sql: str) -> None:
    with pytest.raises(ImmutableHistoryError), store.transaction():
        store.connection.execute(sql)


def test_round_trip_and_guards(store: Any) -> None:
    svc = _svc(store)
    key, _acct, secret = svc.issue_key("acme", "alice", plan=PlanName.GROWTH)
    got, k = svc.authenticate(secret.get_secret_value())
    assert got.plan is PlanName.GROWTH and k.key_id == key.key_id
    ev = UsageIn(meter=Meter.CI_CASES, quantity=7, occurred_at=T0, idempotency_key="e-1")
    assert svc.ingest("acme", [ev, ev]).accepted == 1
    assert svc.usage("acme", "2026-12").meter(Meter.CI_CASES).used == 7
    svc.set_plan("acme", PlanName.STARTUP, "alice")
    svc.revoke_key(key.key_id, "alice")

    _refused(store, "DELETE FROM account_usage_events")
    _refused(store, "UPDATE account_usage_events SET quantity = 0")
    _refused(store, "DELETE FROM account_keys")
    _refused(store, "UPDATE account_keys SET secret_hash = 'x'")
    _refused(store, "UPDATE account_keys SET revoked_at = NULL")  # revocation is final
    _refused(store, "DELETE FROM accounts")
    _refused(store, "UPDATE accounts SET tenant_id = 'other'")
    # The mutable columns stay mutable.
    with store.transaction():
        store.connection.execute("UPDATE account_keys SET last_used_at = 'x'")
        store.connection.execute("UPDATE accounts SET plan = 'free'")
    assert svc.get_account("acme") is not None
    assert svc.get_account("acme").plan is PlanName.FREE  # type: ignore[union-attr]


def test_sqlite_creates_the_tables_only_on_first_write() -> None:
    s = SQLiteStorage(":memory:")
    svc = _svc(s)
    assert svc.list_keys() == [] and svc.get_account("acme") is None
    assert svc.totals("acme", "2026-12") == dict.fromkeys(Meter, 0)
    assert not any(table_exists(s.connection, "sqlite", t) for t in tables.TABLES)
    svc.create_account("acme", "alice")
    assert all(table_exists(s.connection, "sqlite", t) for t in tables.TABLES)
    s.close()
