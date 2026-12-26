"""`StripeUsageSink`: the accounts module's `UsageSink`, reporting to Stripe metered billing.

Not wired by the app any more: the API reports usage through the durable outbox
(`scruple.billing.outbox`, `scrumple billing usage push|reconcile`). This in-memory
sink remains for embedding where no database is at hand.

    sink = StripeUsageSink(client, customer_for=link.customer_id)
    AccountService(storage, sink=sink)        # every newly recorded batch -> publish()
    sink.record(UsageEvent(account_id="acme", meter="guard_checks", quantity=1,
                           occurred_at=now, idempotency_key="chk-123"))   # never raises
    sink.flush()                                                          # also on close()

`publish(account, events)` is the accounts module's `UsageSink` method: the account
service calls it after each ingest commits, on the request thread, so it only buffers
and never sends; a background thread (started on the first publish) sends what is due
every `flush_every_s` seconds, and as soon as a batch is full. `record` is the same
for one event, and flushes in the caller's thread when a batch is due.

How usage reaches Stripe:

- `record` drops an event it has seen (same `idempotency_key`), one for an account
  with no Stripe customer (no subscription), one whose meter has no Stripe meter in the
  catalogue (red-team and audit runs are fixed-fee), and one older than Stripe accepts
  (35 days; we stop at 34). Each drop is counted in `stats`, never raised.
- Kept events are summed per (customer, meter, UTC hour), so a busy account sends one
  meter event an hour per meter, not one per check. The hour keeps usage in the billing
  period it happened in (a period boundary falls inside at most one bucket's hour).
- A bucket is sent when `flush()` runs, when `batch_size` events are buffered, or when
  the oldest buffered event is `max_age_s` old (checked on each `record`). Each sent
  bucket is one `POST /v1/billing/meter_events` with `event_name`,
  `payload[stripe_customer_id]`, `payload[value]`, `timestamp` (the bucket's latest
  event) and `identifier`, a hash of the bucket's event keys; Stripe de-duplicates by
  identifier, and the same value goes in `Idempotency-Key`.
- A retryable failure (network, 429, 5xx) is retried `retries` times with exponential
  backoff and jitter; if it still fails, the bucket is kept, frozen with the same
  identifier, and retried at the next flush. A non-retryable failure (4xx) drops the
  bucket, logs it and counts it. Nothing propagates to the caller.

Usage is in memory until sent: a crash loses at most the unsent buckets. A durable
outbox belongs with the accounts module's usage table, which records every event
first; this sink can be fed from it again, and Stripe's identifier de-duplication
makes a replayed bucket with the same events harmless.
"""

from __future__ import annotations

import atexit
import hashlib
import logging
import random
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from scruple.accounts.models import Account, UsageEvent
from scruple.billing.catalog import METER_BY_USAGE, UsageMeter
from scruple.billing.stripe import BillingError, StripeBillingAPIError, StripeBillingClient

log = logging.getLogger(__name__)
MAX_AGE_DAYS = 34  # Stripe: meter event timestamps within the past 35 days


@dataclass
class _Bucket:
    customer: str
    event_name: str
    customer_key: str
    value_key: str
    hour: datetime
    value: int = 0
    latest: datetime | None = None
    keys: list[str] = field(default_factory=list)
    identifier: str | None = None  # frozen once a send was attempted
    attempts: int = 0

    def ident(self) -> str:
        if self.identifier is None:
            h = hashlib.sha256()
            h.update(f"{self.customer}|{self.event_name}|{self.hour.isoformat()}".encode())
            for k in sorted(self.keys):
                h.update(b"\x00" + k.encode())
            self.identifier = "scr-u-" + h.hexdigest()[:40]
        return self.identifier


@dataclass
class UsageSinkStats:
    recorded: int = 0
    duplicate: int = 0
    no_customer: int = 0
    unmetered: int = 0
    stale: int = 0
    invalid: int = 0
    sent_events: int = 0  # meter events Stripe accepted
    sent_units: int = 0
    failed_retryable: int = 0  # send attempts that will be retried at the next flush
    dropped: int = 0  # buckets refused by Stripe (non-retryable)


class StripeUsageSink:
    def __init__(
        self,
        client: StripeBillingClient,
        customer_for: Callable[[str], str | None],
        *,
        batch_size: int = 1_000,
        max_age_s: float = 300.0,
        retries: int = 3,
        backoff_s: float = 0.5,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        remember: int = 200_000,
        rng: random.Random | None = None,
        flush_every_s: float = 60.0,
    ) -> None:
        self._client = client
        self._customer_for = customer_for
        self._batch = batch_size
        self._max_age = max_age_s
        self._retries = retries
        self._backoff = backoff_s
        self._now = now
        self._sleep = sleep
        self._mono = monotonic
        self._rng = rng or random.Random(0)
        self._remember = remember
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._open: dict[tuple[str, str, datetime], _Bucket] = {}
        self._retry: list[_Bucket] = []
        self._buffered = 0
        self._oldest: float | None = None
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self.stats = UsageSinkStats()
        self._flush_every = flush_every_s
        self._wake = threading.Event()
        self._stopped = False
        self._thread: threading.Thread | None = None

    # --- UsageSink ---------------------------------------------------------------

    def publish(self, account: Account, events: Sequence[UsageEvent]) -> None:
        """The accounts module's `UsageSink`: buffer a newly recorded batch. Never sends
        on the caller's thread and never raises."""
        try:
            due = False
            for event in events:
                due = self._add(event) or due
            self._start()
            if due:
                self._wake.set()
        except Exception:  # never into ingestion
            log.exception("billing usage sink: could not buffer usage for %s", account.account_id)

    def record(self, event: UsageEvent) -> None:
        try:
            if self._add(event):
                self.flush()
        except Exception:  # never into the caller
            log.exception("billing usage sink: could not record a usage event")

    def _start(self) -> None:
        if self._thread is not None or self._stopped:
            return
        with self._lock:
            if self._thread is not None:
                return
            self._thread = threading.Thread(
                target=self._run, name="scrumple-stripe-usage", daemon=True
            )
            self._thread.start()
        atexit.register(self.close)

    def _run(self) -> None:
        while not self._stopped:
            self._wake.wait(self._flush_every)
            self._wake.clear()
            if not self._stopped:
                self.flush()

    def _add(self, event: UsageEvent) -> bool:
        """Buffer one event; True when it is time to flush."""
        s = self.stats
        if (
            not isinstance(event.quantity, int)
            or event.quantity <= 0
            or not event.idempotency_key
            or event.occurred_at.tzinfo is None
        ):
            s.invalid += 1
            return False
        try:
            spec = METER_BY_USAGE.get(UsageMeter(event.meter))
        except ValueError:
            spec = None
        with self._lock:
            if event.idempotency_key in self._seen:
                s.duplicate += 1
                return False
        if spec is None:
            s.unmetered += 1
            return False
        at = event.occurred_at.astimezone(UTC)
        if at < self._now() - timedelta(days=MAX_AGE_DAYS):
            s.stale += 1
            return False
        customer = self._customer_for(event.account_id)
        if not customer:
            s.no_customer += 1
            return False
        hour = at.replace(minute=0, second=0, microsecond=0)
        with self._lock:
            if event.idempotency_key in self._seen:  # raced with a twin
                s.duplicate += 1
                return False
            self._seen[event.idempotency_key] = None
            while len(self._seen) > self._remember:
                self._seen.popitem(last=False)
            key = (customer, spec.event_name, hour)
            b = self._open.get(key)
            if b is None:
                b = self._open[key] = _Bucket(
                    customer, spec.event_name, spec.customer_key, spec.value_key, hour
                )
            b.value += event.quantity
            b.latest = at if b.latest is None or at > b.latest else b.latest
            b.keys.append(event.idempotency_key)
            s.recorded += 1
            self._buffered += 1
            if self._oldest is None:
                self._oldest = self._mono()
            return self._buffered >= self._batch or self._mono() - self._oldest >= self._max_age

    # --- sending -----------------------------------------------------------------

    def flush(self) -> None:
        """Send every buffered bucket. Never raises."""
        try:
            with self._send_lock:
                with self._lock:
                    todo = self._retry + list(self._open.values())
                    self._retry, self._open = [], {}
                    self._buffered, self._oldest = 0, None
                keep = [b for b in todo if not self._send(b)]
                with self._lock:
                    self._retry = keep + self._retry
        except Exception:
            log.exception("billing usage sink: flush failed")

    def _send(self, b: _Bucket) -> bool:
        """True when the bucket is done (sent or dropped); False to retry later."""
        ident = b.ident()
        now = self._now()
        ts = min(b.latest or b.hour, now)
        if ts < now - timedelta(days=MAX_AGE_DAYS):
            self.stats.stale += len(b.keys)
            log.warning("billing usage sink: bucket %s too old for Stripe; dropped", ident)
            return True
        for attempt in range(self._retries + 1):
            b.attempts += 1
            try:
                self._client.create_meter_event(
                    event_name=b.event_name,
                    customer=b.customer,
                    value=b.value,
                    identifier=ident,
                    timestamp=int(ts.timestamp()),
                    customer_key=b.customer_key,
                    value_key=b.value_key,
                )
            except StripeBillingAPIError as e:
                if not (e.retryable or e.status == 0):
                    self.stats.dropped += 1
                    log.error("billing usage sink: Stripe refused %s: %s", ident, e)
                    return True
                if attempt < self._retries:
                    delay = self._backoff * (2**attempt) * (1 + self._rng.random())
                    self._sleep(delay)
                    continue
                self.stats.failed_retryable += 1
                log.warning("billing usage sink: %s not sent yet (%s); will retry", ident, e)
                return False
            except BillingError as e:
                self.stats.dropped += 1
                log.error("billing usage sink: %s dropped: %s", ident, e)
                return True
            self.stats.sent_events += 1
            self.stats.sent_units += b.value
            return True
        return False  # pragma: no cover - the loop always returns

    @property
    def pending(self) -> int:
        """Buckets not yet accepted by Stripe."""
        with self._lock:
            return len(self._retry) + len(self._open)

    def close(self) -> None:
        """Stop the background thread (if any) and send what is buffered."""
        self._stopped = True
        self._wake.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=5.0)
        self.flush()


__all__ = ["StripeUsageSink", "UsageSinkStats"]
