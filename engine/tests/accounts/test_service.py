"""The account service on SQLite: keys stored as salted hashes, revocation, tenancy,
idempotent metering, monthly (UTC) totals, allowances and the usage sink."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta, timezone

import pytest

from scruple.accounts.keys import ACCOUNT_KEY_RE, parse_account_key
from scruple.accounts.models import Account, UsageEvent, UsageIn
from scruple.accounts.plans import GROWTH, Meter, PlanName
from scruple.accounts.service import (
    AccountError,
    AccountService,
    InvalidAccountKeyError,
    UnknownAccountError,
    UnknownAccountKeyError,
)
from scruple.audit.log import AuditLog
from scruple.auth.keys import ScryptParams
from scruple.clock import SteppingClock
from scruple.storage import SQLiteStorage

T0 = datetime(2026, 12, 8, 12, tzinfo=UTC)


@pytest.fixture
def db() -> Iterator[SQLiteStorage]:
    s = SQLiteStorage(":memory:")
    yield s
    s.close()


def _svc(db: SQLiteStorage, **kw: object) -> AccountService:
    return AccountService(db, SteppingClock(T0), ScryptParams(n=1024), **kw)  # type: ignore[arg-type]


def ev(key: str, qty: int = 1, at: datetime = T0, meter: Meter = Meter.CI_CASES) -> UsageIn:
    return UsageIn(meter=meter, quantity=qty, occurred_at=at, idempotency_key=key)


def test_issue_stores_only_a_salted_hash(db: SQLiteStorage) -> None:
    svc = _svc(db)
    key, acct, secret = svc.issue_key("acme", "alice", plan=PlanName.STARTUP, name="Acme")
    token = secret.get_secret_value()
    assert ACCOUNT_KEY_RE.match(token) and token.startswith(key.key_id + "_")
    assert acct.plan is PlanName.STARTUP and acct.name == "Acme"
    assert key.key_id.startswith("scr_startup_")
    raw = db.connection.query("SELECT * FROM account_keys")
    assert len(raw) == 1
    dump = repr(raw)
    parsed = parse_account_key(token)
    assert parsed is not None and parsed[2] not in dump and token not in dump
    assert raw[0]["secret_hash"].startswith("scrypt$1024$")
    # Two keys for the same secret length never share a hash (salted).
    key2, _, _ = svc.issue_key("acme", "alice")
    hashes = {r["secret_hash"] for r in db.connection.query("SELECT * FROM account_keys")}
    assert len(hashes) == 2 and key2.key_id != key.key_id
    assert "secret" not in repr(svc.get_key(key.key_id))


def test_authenticate_revoke_and_last_used(db: SQLiteStorage) -> None:
    svc = _svc(db)
    key, _, secret = svc.issue_key("acme", "alice", plan=PlanName.GROWTH)
    token = secret.get_secret_value()
    acct, k = svc.authenticate(token)
    assert acct.account_id == "acme" and acct.plan is PlanName.GROWTH and k.key_id == key.key_id
    assert svc.get_key(key.key_id).last_used_at is not None  # type: ignore[union-attr]
    for bad in (
        "",
        "nope",
        token[:-1] + ("A" if token[-1] != "A" else "B"),  # wrong secret
        key.key_id.replace(key.key_id[-4:], "ffff") + token[len(key.key_id) :],  # unknown id
        "scr_0123456789abcdef_" + "A" * 43,  # a gate key, not an account key
    ):
        with pytest.raises(InvalidAccountKeyError, match="invalid account key"):
            svc.authenticate(bad)
    svc.authenticate(token)  # cached now
    revoked = svc.revoke_key(key.key_id, "alice")
    assert revoked.revoked_at is not None
    with pytest.raises(InvalidAccountKeyError):
        svc.authenticate(token)  # revocation beats the cache
    assert svc.revoke_key(key.key_id, "alice").revoked_at == revoked.revoked_at  # idempotent


def test_plan_comes_from_the_account_not_the_key(db: SQLiteStorage) -> None:
    svc = _svc(db)
    _, _, secret = svc.issue_key("acme", "alice", plan=PlanName.FREE)
    svc.set_plan("acme", PlanName.ENTERPRISE, "billing-bot")
    acct, _ = svc.authenticate(secret.get_secret_value())
    assert acct.plan is PlanName.ENTERPRISE
    # Issuing with a different plan changes the account's plan.
    _, acct2, _ = svc.issue_key("acme", "alice", plan=PlanName.STARTUP)
    assert acct2.plan is PlanName.STARTUP
    with pytest.raises(AccountError, match="already exists"):
        svc.create_account("acme", "alice")


def test_tenants_see_only_their_own_accounts(db: SQLiteStorage) -> None:
    svc = _svc(db)
    key, _, _ = svc.issue_key("acme", "alice", tenant="ops-a")
    assert [k.key_id for k in svc.list_keys("ops-a")] == [key.key_id]
    assert svc.list_keys("ops-b") == [] and svc.list_keys("ops-a", "other") == []
    with pytest.raises(UnknownAccountKeyError):
        svc.revoke_key(key.key_id, "mallory", "ops-b")
    with pytest.raises(UnknownAccountError):
        svc.issue_key("acme", "mallory", tenant="ops-b")
    with pytest.raises(UnknownAccountError):
        svc.set_plan("acme", PlanName.ENTERPRISE, "mallory", "ops-b")


def test_key_events_are_in_the_tenant_audit_chain(db: SQLiteStorage) -> None:
    svc = _svc(db)
    key, _, _ = svc.issue_key("acme", "alice", plan=PlanName.GROWTH)
    svc.set_plan("acme", PlanName.STARTUP, "alice")
    svc.revoke_key(key.key_id, "alice")
    events = [e.event_type for e in db.list_audit()]
    assert events == [
        "accounts.account_created",
        "accounts.key_created",
        "accounts.plan_set",
        "accounts.key_revoked",
    ]
    assert AuditLog(db, SteppingClock()).verify().ok


def test_ingest_is_idempotent(db: SQLiteStorage) -> None:
    svc = _svc(db)
    svc.create_account("acme", "alice")
    r = svc.ingest("acme", [ev("a", 5), ev("b", 7), ev("a", 5)])
    assert (r.accepted, r.duplicates) == (2, 1)
    r = svc.ingest("acme", [ev("a", 999), ev("c", 1)])  # same key, other payload: no-op
    assert (r.accepted, r.duplicates) == (1, 1)
    assert svc.totals("acme", "2026-12")[Meter.CI_CASES] == 13
    with pytest.raises(UnknownAccountError):
        svc.ingest("nobody", [ev("x")])
    with pytest.raises(AccountError, match="future"):
        svc.ingest("acme", [ev("f", at=T0 + timedelta(days=3))])


def test_monthly_totals_are_utc(db: SQLiteStorage) -> None:
    svc = _svc(db)
    svc.create_account("acme", "alice")
    ny = timezone(timedelta(hours=-5))
    svc.ingest(
        "acme",
        [
            ev("nov-last", 1, datetime(2026, 11, 30, 23, 59, 59, 999_999, tzinfo=UTC)),
            ev("dec-first", 10, datetime(2026, 12, 1, tzinfo=UTC)),
            # 20:00 on 30 Nov in New York is already December in UTC.
            ev("dec-ny", 100, datetime(2026, 11, 30, 20, tzinfo=ny)),
            ev("guard", 3, T0, Meter.GUARD_CHECKS),
        ],
    )
    nov = svc.totals("acme", "2026-11")
    dec = svc.totals("acme", "2026-12")
    assert nov[Meter.CI_CASES] == 1
    assert dec[Meter.CI_CASES] == 110 and dec[Meter.GUARD_CHECKS] == 3
    assert dec[Meter.REDTEAM_RUNS] == 0 and set(dec) == set(Meter)
    with pytest.raises(ValueError, match="YYYY-MM"):
        svc.totals("acme", "2026-13")


def test_usage_report_and_limit_checks(db: SQLiteStorage) -> None:
    svc = _svc(db)
    svc.create_account("acme", "alice", plan=PlanName.GROWTH)
    cap = GROWTH.included(Meter.CI_CASES)
    assert cap is not None
    svc.ingest("acme", [ev("a", cap - 10), ev("r", 2, meter=Meter.REDTEAM_RUNS)])
    rep = svc.usage("acme")  # the clock's month
    assert rep.month == "2026-12" and rep.plan is PlanName.GROWTH
    ci = rep.meter(Meter.CI_CASES)
    assert (ci.used, ci.included, ci.remaining, ci.over) == (cap - 10, cap, 10, 0)
    rt = rep.meter("redteam_runs")
    assert (rt.used, rt.included, rt.remaining, rt.over) == (2, 0, 0, 2)
    ok = svc.check_limit("acme", Meter.CI_CASES, 10)
    assert ok.within and ok.remaining == 0
    over = svc.check_limit("acme", Meter.CI_CASES, 11)
    assert not over.within and over.remaining == 0 and over.requested == 11
    svc.set_plan("acme", PlanName.ENTERPRISE, "alice")
    unlimited = svc.check_limit("acme", Meter.CI_CASES, 10**9)
    assert unlimited.within and unlimited.included is None and unlimited.remaining is None
    assert svc.usage("acme", "2026-11").meter(Meter.CI_CASES).used == 0


class RecordingSink:
    def __init__(self, fail: bool = False) -> None:
        self.batches: list[tuple[str, list[str]]] = []
        self.fail = fail

    def publish(self, account: Account, events: Sequence[UsageEvent]) -> None:
        self.batches.append((account.account_id, [e.idempotency_key for e in events]))
        if self.fail:
            raise RuntimeError("billing is down")


def test_sink_gets_only_new_events_and_cannot_break_ingest(db: SQLiteStorage) -> None:
    sink = RecordingSink()
    svc = _svc(db, sink=sink)
    svc.create_account("acme", "alice")
    svc.ingest("acme", [ev("a"), ev("b")])
    svc.ingest("acme", [ev("a"), ev("c")])
    svc.ingest("acme", [ev("a")])  # all duplicates: nothing published
    assert sink.batches == [("acme", ["a", "b"]), ("acme", ["c"])]
    failing = _svc(db, sink=RecordingSink(fail=True))
    assert failing.ingest("acme", [ev("d")]).accepted == 1
    assert failing.totals("acme", "2026-12")[Meter.CI_CASES] == 4


def test_null_sink_is_the_default(db: SQLiteStorage) -> None:
    from scruple.accounts.service import NullUsageSink

    assert isinstance(_svc(db).sink, NullUsageSink)
