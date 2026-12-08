"""The durable usage outbox to Stripe and usage alerts on every backend (SQLite in
memory, SQLite file, PostgreSQL): an ingest writes its outbox rows in its own
transaction, the sender claims and sends them once (a crash before the rows are
marked resends the same identifier, which Stripe de-duplicates), retryable failures
back off, refusals fail, reconciliation finds and sends what never reached the
outbox, and the tables refuse deletes and edits of what was metered.

Stripe is the in-memory fake (tests/stripe_selfserve_fake.py); no network."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from scruple.accounts.alerts import AlertSettings
from scruple.accounts.billing_link import BillingLink
from scruple.accounts.models import UsageIn
from scruple.accounts.plans import Meter, PlanName
from scruple.accounts.service import AccountService
from scruple.auth.keys import ScryptParams
from scruple.billing.outbox import (
    METERED,
    OutboxSender,
    UsageOutbox,
    bucket_identifier,
    compare,
    reconcile,
)
from scruple.billing.ports import PlanChange
from scruple.billing.stripe import StripeBillingClient
from scruple.ci.plans import Plan
from scruple.storage import ImmutableHistoryError
from tests.stripe_selfserve_fake import KEY, FakeStripe

T0 = datetime(2026, 12, 8, 12, 5, tzinfo=UTC)


class Clock:
    def __init__(self, t: datetime = T0) -> None:
        self.t = t

    def now(self) -> datetime:
        return self.t


@dataclass
class World:
    store: Any
    clock: Clock
    accounts: AccountService
    fake: FakeStripe
    client: StripeBillingClient
    outbox: UsageOutbox
    sender: OutboxSender

    def customer(self, account: str = "acme", customer: str = "cus_Acme1") -> None:
        BillingLink(self.accounts).apply(
            PlanChange(
                account_id=account,
                plan=Plan.GROWTH,
                status="active",
                customer_id=customer,
                subscription_id="sub_1",
                event_id=f"evt_{account}",
                event_type="customer.subscription.created",
                occurred_at=self.clock.t,
                livemode=False,
            )
        )

    def ingest(self, account: str, *events: tuple[str, int, str], at: datetime = T0) -> None:
        self.accounts.ingest(
            account,
            [
                UsageIn(meter=Meter(m), quantity=q, occurred_at=at, idempotency_key=k)
                for m, q, k in events
            ],
        )

    def sent(self) -> list[tuple[str, str, int]]:
        return sorted(
            (e["event_name"], e["payload"]["stripe_customer_id"], int(e["payload"]["value"]))
            for e in self.fake.meter_events.values()
        )

    def status(self) -> dict[str, str]:
        return {r["idempotency_key"]: r["status"] for r in self.outbox.rows()}


@pytest.fixture
def world(store: Any) -> Iterator[World]:
    clock = Clock()
    accounts = AccountService(store, clock, ScryptParams(n=1024))
    accounts.outbox_meters = METERED
    fake = FakeStripe()
    client = StripeBillingClient(KEY, transport=fake.transport())
    outbox = UsageOutbox(accounts)
    link = BillingLink(accounts)
    sender = OutboxSender(outbox, client, customer_for=link.customer_id)
    accounts.create_account("acme", "ops")
    yield World(store, clock, accounts, fake, client, outbox, sender)
    client.close()


def test_ingest_writes_the_outbox_in_its_transaction_and_push_sends_once(world: World) -> None:
    w = world
    w.customer()
    w.ingest(
        "acme",
        ("guard_checks", 40, "g-1"),
        ("guard_checks", 2, "g-2"),
        ("ci_cases", 1_200, "ci-1"),
        ("redteam_runs", 1, "rt-1"),  # a fixed fee: never enqueued
    )
    assert w.status() == {"g-1": "pending", "g-2": "pending", "ci-1": "pending"}
    report = w.sender.push()
    assert (report.claimed, report.sent_events, report.sent_units) == (3, 2, 1_242)
    assert w.sent() == [
        ("scrumple_ci_cases", "cus_Acme1", 1_200),
        ("scrumple_guard_checks", "cus_Acme1", 42),
    ]
    assert set(w.status().values()) == {"sent"}
    hour = T0.replace(minute=0)
    ident = bucket_identifier("cus_Acme1", "scrumple_guard_checks", hour, ["g-1", "g-2"])
    assert ident in w.fake.meter_events
    rows = {r["idempotency_key"]: r for r in w.outbox.rows()}
    assert rows["g-1"]["identifier"] == ident and rows["g-1"]["sent_at"] is not None
    # A retried ingest and a second push change nothing.
    w.ingest("acme", ("guard_checks", 40, "g-1"))
    again = w.sender.push()
    assert (again.claimed, again.sent_events) == (0, 0) and len(w.fake.meter_events) == 2


def test_an_ingest_that_fails_leaves_no_outbox_row(world: World) -> None:
    from scruple.accounts.service import AccountError

    w = world
    future = T0 + timedelta(days=3)
    with pytest.raises(AccountError):
        w.ingest("acme", ("guard_checks", 1, "g-ok"), ("guard_checks", 1, "g-future"), at=future)
    assert w.outbox.rows() == [] and w.accounts.totals("acme", "2026-12")[Meter.GUARD_CHECKS] == 0


def test_free_accounts_unmetered_zero_and_stale_rows_are_skipped(world: World) -> None:
    w = world
    w.accounts.create_account("freeco", "ops")
    w.ingest("freeco", ("guard_checks", 5, "f-1"))  # no Stripe customer: the free tier
    w.customer()
    w.ingest("acme", ("guard_checks", 0, "z-1"))
    w.ingest("acme", ("guard_checks", 3, "old-1"), at=T0 - timedelta(days=40))
    report = w.sender.push()
    assert report.skipped == {"no_customer": 1, "zero": 1, "stale": 1}
    assert w.fake.meter_events == {}
    rows = {r["idempotency_key"]: r for r in w.outbox.rows()}
    assert rows["f-1"]["status"] == "skipped" and rows["f-1"]["last_error"] == "no_customer"


def test_a_crash_after_stripe_accepted_resends_the_same_identifier(world: World) -> None:
    """Stripe accepted the event but the process died before marking the rows: the
    rows are still pending with their identifier, and the resend is a duplicate."""
    w = world
    w.customer()
    w.ingest("acme", ("guard_checks", 7, "g-1"))
    real = w.sender._mark
    calls: list[str] = []

    def crash(ident: str, sets: str, params: Any) -> None:
        calls.append(ident)
        raise RuntimeError("process killed")

    w.sender._mark = crash  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        w.sender.push()
    w.sender._mark = real  # type: ignore[method-assign]
    (row,) = w.outbox.rows()
    assert row["status"] == "pending" and row["identifier"] == calls[0]
    w.ingest("acme", ("guard_checks", 5, "g-2"))  # same hour, after the claim
    report = w.sender.push()
    assert report.sent_events == 2  # the old bucket again, and the new one
    assert w.sent() == [
        ("scrumple_guard_checks", "cus_Acme1", 5),
        ("scrumple_guard_checks", "cus_Acme1", 7),  # counted once
    ]
    assert set(w.status().values()) == {"sent"}


def test_retryable_failures_back_off_and_refusals_fail(world: World) -> None:
    w = world
    w.customer()
    w.ingest("acme", ("guard_checks", 3, "g-1"))
    w.fake.fail_next = [503]
    r1 = w.sender.push()
    assert (r1.sent_events, r1.retry_later) == (0, 1)
    (row,) = w.outbox.rows()
    assert row["status"] == "pending" and row["attempts"] == 1
    assert row["next_attempt_at"] > "2026-12-08T12:05:30"  # 30 s, with jitter
    assert w.sender.push().sent_events == 0  # not due yet: nothing is sent
    w.clock.t += timedelta(minutes=2)
    w.fake.fail_next = [0]  # a network error is retryable too
    assert w.sender.push().retry_later == 1
    w.clock.t += timedelta(minutes=5)
    r3 = w.sender.push()
    assert r3.sent_events == 1 and w.status() == {"g-1": "sent"}
    assert w.outbox.rows()[0]["attempts"] == 3

    w.ingest("acme", ("ci_cases", 9, "ci-1"), at=w.clock.t)
    w.fake.fail_next = [400]
    r4 = w.sender.push()
    assert r4.failed == 1 and w.status()["ci-1"] == "failed"
    assert "400" in w.outbox.rows("failed")[0]["last_error"]


def test_attempts_run_out(world: World) -> None:
    w = world
    w.customer()
    w.ingest("acme", ("guard_checks", 3, "g-1"))
    w.sender._max_attempts = 2
    w.fake.fail_next = [500, 500]
    assert w.sender.push().retry_later == 1
    w.clock.t += timedelta(hours=1)
    assert w.sender.push().failed == 1 and w.status() == {"g-1": "failed"}


def test_reconcile_finds_usage_that_never_reached_the_outbox(world: World) -> None:
    w = world
    w.customer()
    w.accounts.outbox_meters = frozenset()  # Stripe was not configured yet
    w.ingest("acme", ("guard_checks", 10, "g-1"), ("ci_cases", 4, "ci-1"))
    w.ingest("acme", ("guard_checks", 5, "g-2"), at=T0 + timedelta(hours=2))
    w.ingest("acme", ("guard_checks", 99, "nov-1"), at=datetime(2026, 11, 30, 23, tzinfo=UTC))
    w.accounts.outbox_meters = METERED
    w.ingest("acme", ("guard_checks", 1, "g-3"))  # enqueued
    w.sender.push()

    dry = reconcile(w.outbox, None, "2026-12", dry_run=True)
    lines = {(x.account_id, x.meter): x for x in dry.before}
    g = lines[("acme", "guard_checks")]
    assert (g.used, g.sent, g.missing) == (16, 1, 15)
    assert g.missing_hours == ["2026-12-08T12:00Z", "2026-12-08T14:00Z"]
    assert lines[("acme", "ci_cases")].missing == 4 and dry.enqueued == 0
    assert len(w.fake.meter_events) == 1  # a dry run sends nothing

    done = reconcile(w.outbox, w.sender, "2026-12")
    assert done.enqueued == 3 and done.push is not None and done.push.sent_events == 3
    assert all(x.balanced and x.missing == 0 and x.sent == x.used for x in done.after)
    assert sum(int(e["payload"]["value"]) for e in w.fake.meter_events.values()) == 20
    # Idempotent: a second run has nothing to send; November is untouched.
    again = reconcile(w.outbox, w.sender, "2026-12")
    assert again.enqueued == 0 and again.push is not None and again.push.sent_events == 0
    nov = {x.meter: x for x in compare(w.outbox, "2026-11")}
    assert nov["guard_checks"].missing == 99


def test_reconcile_retry_failed_keeps_the_identifier(world: World) -> None:
    w = world
    w.customer()
    w.ingest("acme", ("guard_checks", 3, "g-1"))
    w.fake.fail_next = [400]
    w.sender.push()
    (row,) = w.outbox.rows()
    ident = row["identifier"]
    out = reconcile(w.outbox, w.sender, "2026-12", retry_failed=True)
    assert out.requeued_failed == 1 and out.push is not None and out.push.sent_events == 1
    assert ident in w.fake.meter_events and w.status() == {"g-1": "sent"}


def test_outbox_and_alert_tables_refuse_rewrites(world: World) -> None:
    w = world
    w.customer()
    w.ingest("acme", ("ci_cases", 1_800_000, "ci-1"))  # 90% of Growth's 2,000,000
    assert [a.threshold for a in AlertSettings(w.accounts).alerts("acme")] == [80]

    def refused(sql: str) -> None:
        with pytest.raises(ImmutableHistoryError), w.store.transaction():
            w.store.connection.execute(sql)

    refused("DELETE FROM account_usage_outbox")
    refused("UPDATE account_usage_outbox SET quantity = 1")
    refused("UPDATE account_usage_outbox SET occurred_at = 'x'")
    refused("DELETE FROM account_usage_alerts")
    refused("UPDATE account_usage_alerts SET threshold = 100")
    refused("UPDATE account_usage_alerts SET used = 0")
    with w.store.transaction():  # the delivery columns stay writable
        w.store.connection.execute("UPDATE account_usage_outbox SET attempts = 5")
        w.store.connection.execute("UPDATE account_usage_alerts SET status = 'no_webhook'")


def test_alerts_fire_once_per_threshold_and_month(world: World) -> None:
    w = world
    w.accounts.set_plan("acme", PlanName.STARTUP, "ops")  # ci_cases: 250,000 a month
    w.ingest("acme", ("ci_cases", 150_000, "a"))
    assert AlertSettings(w.accounts).alerts("acme") == []
    w.ingest("acme", ("ci_cases", 50_000, "b"))  # 200,000: 80%
    w.ingest("acme", ("ci_cases", 1, "c"))  # still 80%: nothing new
    w.ingest("acme", ("ci_cases", 50_000, "b"))  # a resend: nothing new
    got = AlertSettings(w.accounts).alerts("acme")
    assert [(a.meter.value, a.threshold, a.used, a.included) for a in got] == [
        ("ci_cases", 80, 200_000, 250_000)
    ]
    w.ingest("acme", ("ci_cases", 60_000, "d"))  # 260,001: past 100%
    w.ingest("acme", ("ci_cases", 60_000, "e"))
    jan = datetime(2027, 1, 2, tzinfo=UTC)
    w.clock.t = jan
    w.ingest("acme", ("ci_cases", 300_000, "jan"), at=jan)  # a new month: both at once
    got = AlertSettings(w.accounts).alerts("acme")
    assert [(a.month, a.threshold) for a in got] == [
        ("2026-12", 80),
        ("2026-12", 100),
        ("2027-01", 80),
        ("2027-01", 100),
    ]
    assert {a.status for a in got} == {"pending"}
