"""`StripeUsageSink`: aggregation, idempotency, retries with backoff, and that nothing
ever raises into the caller. Stripe is the in-memory fake; no network."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest

from scruple.accounts.models import Account
from scruple.accounts.models import UsageEvent as AccountsUsageEvent
from scruple.accounts.plans import PlanName
from scruple.accounts.service import UsageSink as AccountsUsageSink
from scruple.billing.ports import UsageEvent, UsageSink
from scruple.billing.stripe import StripeBillingClient
from scruple.billing.usage_sink import StripeUsageSink
from tests.stripe_selfserve_fake import KEY, FakeStripe

NOW = datetime(2026, 12, 8, 15, 42, tzinfo=UTC)
CUSTOMERS = {"acme": "cus_Acme1", "beta": "cus_Beta1"}


class Mono:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def make(fake: FakeStripe, **kw: object) -> tuple[StripeUsageSink, list[float], Mono]:
    sleeps: list[float] = []
    mono = Mono()
    sink = StripeUsageSink(
        StripeBillingClient(KEY, transport=fake.transport()),
        CUSTOMERS.get,
        now=lambda: NOW,
        sleep=sleeps.append,
        monotonic=mono,
        **kw,  # type: ignore[arg-type]
    )
    return sink, sleeps, mono


def ev(
    key: str, n: int = 1, account: str = "acme", meter: str = "guard_checks", at: datetime = NOW
) -> UsageEvent:
    # Unvalidated, so the sink's own defences against a malformed event are tested too
    # (an unknown meter, a naive time); valid events are what the account service sends.
    return UsageEvent.model_construct(
        account_id=account,
        meter=meter,  # type: ignore[arg-type]
        quantity=n,
        occurred_at=at,
        idempotency_key=key,
    )


def sent(fake: FakeStripe) -> list[tuple[str, str, int, int]]:
    return sorted(
        (
            e["event_name"],
            e["payload"]["stripe_customer_id"],
            int(e["payload"]["value"]),
            e["timestamp"],
        )
        for e in fake.meter_events.values()
    )


def test_it_is_a_usage_sink() -> None:
    sink, _, _ = make(FakeStripe())
    assert isinstance(sink, UsageSink)
    assert UsageSink is AccountsUsageSink and UsageEvent is AccountsUsageEvent  # one definition


def test_publish_buffers_on_the_callers_thread_and_the_background_thread_sends() -> None:
    fake = FakeStripe()
    sink, _, _ = make(fake, flush_every_s=3600.0, batch_size=2)
    acct = Account(
        account_id="acme",
        tenant="default",
        plan=PlanName.GROWTH,
        created_at=NOW,
        created_by="ops",
        updated_at=NOW,
    )
    sink.publish(acct, [ev("p1", 3)])
    assert fake.meter_events == {} and sink.pending == 1  # buffered, not sent inline
    sink.publish(acct, [ev("p2", 4), ev("p1", 3)])  # a full batch wakes the sender
    for _ in range(500):
        if fake.meter_events:
            break
        threading.Event().wait(0.01)
    assert sent(fake) == [("scrumple_guard_checks", "cus_Acme1", 7, int(NOW.timestamp()))]
    assert sink.stats.duplicate == 1
    sink.publish(acct, ["not an event"])  # type: ignore[list-item]  # never raises
    sink.close()


def test_events_are_summed_per_customer_meter_and_hour() -> None:
    fake = FakeStripe()
    sink, _, _ = make(fake)
    earlier = NOW - timedelta(hours=1)
    for i in range(5):
        sink.record(ev(f"g{i}", 2))
    sink.record(ev("g-early", 7, at=earlier))
    sink.record(ev("c1", 300, meter="ci_cases"))
    sink.record(ev("b1", 1, account="beta"))
    assert fake.meter_events == {}  # nothing sent before a flush
    sink.flush()
    assert sent(fake) == sorted(
        [
            ("scrumple_guard_checks", "cus_Acme1", 10, int(NOW.timestamp())),
            ("scrumple_guard_checks", "cus_Acme1", 7, int(earlier.timestamp())),
            ("scrumple_ci_cases", "cus_Acme1", 300, int(NOW.timestamp())),
            ("scrumple_guard_checks", "cus_Beta1", 1, int(NOW.timestamp())),
        ]
    )
    s = sink.stats
    assert (s.recorded, s.sent_events, s.sent_units, sink.pending) == (8, 4, 318, 0)
    posts = [r for r in fake.requests if r.url.path == "/v1/billing/meter_events"]
    assert all(r.headers["idempotency-key"].startswith("scr-u-") for r in posts)


def test_duplicates_free_accounts_unmetered_stale_and_invalid_are_dropped() -> None:
    fake = FakeStripe()
    sink, _, _ = make(fake)
    sink.record(ev("k1", 3))
    sink.record(ev("k1", 3))  # the same event again
    sink.record(ev("k2", 1, account="free-tier"))  # no Stripe customer
    sink.record(ev("k3", 1, meter="redteam_runs"))  # fixed fee, not metered
    sink.record(ev("k4", 1, meter="no_such_meter"))
    sink.record(ev("k5", 1, at=NOW - timedelta(days=40)))
    sink.record(ev("k6", 0))
    sink.record(ev("k7", 1, at=NOW.replace(tzinfo=None)))
    sink.flush()
    sink.record(ev("k1", 3))  # still a duplicate after it was sent
    sink.flush()
    s = sink.stats
    assert (s.recorded, s.duplicate, s.no_customer, s.unmetered, s.stale, s.invalid) == (
        1,
        2,
        1,
        2,
        1,
        2,
    )
    assert sent(fake) == [("scrumple_guard_checks", "cus_Acme1", 3, int(NOW.timestamp()))]


def test_batch_size_and_age_trigger_a_flush() -> None:
    fake = FakeStripe()
    sink, _, mono = make(fake, batch_size=3, max_age_s=60)
    sink.record(ev("a"))
    sink.record(ev("b"))
    assert fake.meter_events == {}
    sink.record(ev("c"))
    assert sent(fake) == [("scrumple_guard_checks", "cus_Acme1", 3, int(NOW.timestamp()))]
    sink.record(ev("d"))
    mono.t = 59
    sink.record(ev("e"))
    assert len(fake.meter_events) == 1
    mono.t = 61
    sink.record(ev("f"))
    assert len(fake.meter_events) == 2 and sink.pending == 0


def test_retryable_failures_back_off_then_succeed() -> None:
    fake = FakeStripe()
    sink, sleeps, _ = make(fake, retries=3, backoff_s=0.5)
    sink.record(ev("a", 4))
    fake.fail_next = [503, 0, 429]  # server error, network error, rate limited
    sink.flush()
    assert sent(fake) == [("scrumple_guard_checks", "cus_Acme1", 4, int(NOW.timestamp()))]
    assert len(sleeps) == 3
    assert [0.5 <= sleeps[0] < 1.0, 1.0 <= sleeps[1] < 2.0, 2.0 <= sleeps[2] < 4.0] == [True] * 3
    posts = [r for r in fake.requests if r.url.path == "/v1/billing/meter_events"]
    assert len({r.headers["idempotency-key"] for r in posts}) == 1  # one identifier, 4 tries


def test_exhausted_retries_keep_the_bucket_with_the_same_identifier() -> None:
    fake = FakeStripe()
    sink, _, _ = make(fake, retries=1)
    sink.record(ev("a", 2))
    fake.fail_next = [500, 500]
    sink.flush()  # never raises
    assert fake.meter_events == {} and sink.pending == 1
    assert sink.stats.failed_retryable == 1
    sink.record(ev("b", 5))  # lands in a new bucket: the failed one is frozen
    sink.flush()
    assert sorted(e["payload"]["value"] for e in fake.meter_events.values()) == ["2", "5"]
    posts = [r for r in fake.requests if r.url.path == "/v1/billing/meter_events"]
    first_ids = {r.headers["idempotency-key"] for r in posts[:3]}
    assert len(first_ids) == 1  # the two failed tries and the later success
    assert sink.pending == 0


def test_a_refused_bucket_is_dropped_and_logged_not_raised(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = FakeStripe()
    sink, sleeps, _ = make(fake)
    sink.record(ev("a"))
    fake.fail_next = [400]
    sink.flush()
    assert sink.stats.dropped == 1 and sink.pending == 0 and sleeps == []
    assert "Stripe refused" in caplog.text


def test_nothing_raises_into_the_caller(caplog: pytest.LogCaptureFixture) -> None:
    def broken(_: str) -> str | None:
        raise RuntimeError("accounts lookup is down")

    sink = StripeUsageSink(
        StripeBillingClient(KEY, transport=FakeStripe().transport()), broken, now=lambda: NOW
    )
    sink.record(ev("a"))  # must not raise
    assert "could not record" in caplog.text
    sink.record("not an event")  # type: ignore[arg-type]
    sink.flush()
    sink.close()


def test_concurrent_records_are_counted_once_each() -> None:
    fake = FakeStripe()
    sink, _, _ = make(fake, batch_size=10_000)

    def worker(w: int) -> None:
        for i in range(250):
            sink.record(ev(f"w{w}-{i}"))
            sink.record(ev(f"w{w}-{i}"))  # each twice

    threads = [threading.Thread(target=worker, args=(w,)) for w in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    sink.close()
    assert sink.stats.recorded == 1_000 and sink.stats.duplicate == 1_000
    assert sum(int(e["payload"]["value"]) for e in fake.meter_events.values()) == 1_000
