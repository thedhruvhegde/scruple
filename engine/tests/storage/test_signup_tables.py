"""Signup tables on every backend: signup and verification round-trip, the database
refuses deletes and edits outside the one-time columns, and SQLite creates the tables
only on first use."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from scruple.accounts.service import AccountService
from scruple.auth.keys import ScryptParams
from scruple.clock import SteppingClock
from scruple.selfserve.config import SelfServeConfig
from scruple.selfserve.mail import MemoryMailer
from scruple.selfserve.service import SignupService
from scruple.storage import ImmutableHistoryError, SQLiteStorage
from scruple.storage import signups as tables
from scruple.storage.lazy import table_exists

T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
CFG = SelfServeConfig(enabled=True, base_url="https://app.test")


def _svc(store: Any) -> tuple[SignupService, MemoryMailer]:
    mail = MemoryMailer()
    accounts = AccountService(store, SteppingClock(T0), ScryptParams(n=1024))
    return SignupService(accounts, CFG, mail), mail


def _refused(store: Any, sql: str) -> None:
    with pytest.raises(ImmutableHistoryError), store.transaction():
        store.connection.execute(sql)


def test_round_trip_and_guards(store: Any) -> None:
    svc, mail = _svc(store)
    svc.signup("ana@acme.dev", "Acme", CFG.terms_version, ip="198.51.100.1")
    token = mail.sent[-1].text.split("token=")[1].split()[0]
    done = svc.activate(token)
    assert done.account.plan.value == "free" and done.secret.get_secret_value().startswith("scr_")
    assert svc.for_account(done.account.account_id) is not None

    _refused(store, "DELETE FROM signup_tokens")
    _refused(store, "DELETE FROM signups")
    _refused(store, "UPDATE signups SET email = 'x@y.dev'")
    _refused(store, "UPDATE signups SET verified_at = NULL")  # verification is final
    _refused(store, "UPDATE signup_tokens SET used_at = NULL")  # use is final
    _refused(store, "UPDATE signup_tokens SET expires_at = '9999'")


def test_sqlite_creates_the_tables_only_on_first_use() -> None:
    s = SQLiteStorage(":memory:")
    svc, _ = _svc(s)
    assert svc.get("su-0") is None and svc.for_account("acme") is None
    assert not any(table_exists(s.connection, "sqlite", t) for t in tables.TABLES)
    svc.signup("ana@acme.dev", "Acme", CFG.terms_version, ip="198.51.100.1")
    assert all(table_exists(s.connection, "sqlite", t) for t in tables.TABLES)
    s.close()
