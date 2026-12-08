"""Alerting on Guard decisions: an outbound, HMAC-signed JSON webhook.

    notifier = WebhookNotifier("https://alerts.example/guard", secret=whsec)
    guard = Guard(mandate, registry=merchants, key=k, on_decision=notifier)
    ...
    notifier.close()                      # drain the queue on shutdown

`WebhookNotifier` is an `on_decision` callback (`scruple.guard.kit.Guard`, or the HTTP
service's `PreflightService.on_decision`). For each decision whose verdict is in
`verdicts` (default: deny and step_up) it queues one event and returns at once; a
daemon worker thread POSTs it. So it never blocks the caller, inside or outside an
event loop, and nothing it does (a slow endpoint, a 500, a timeout, a full queue)
changes or delays the decision. Failed deliveries are retried with exponential
backoff (5xx, 408, 429 and transport errors; other 4xx are final) up to
`max_attempts`; a full queue drops the event and counts it in `dropped`.

Wire format: `POST url` with a JSON body (`event()`), `Content-Type: application/json`
and three headers:

    Scrumple-Event-Id:   evt_<sha256 of the body, 24 hex>   (stable across retries)
    Scrumple-Timestamp:  unix seconds
    Scrumple-Signature:  v1=<hex HMAC-SHA256(secret, f"{timestamp}.{body}")>

`verify_signature` is the receiver's check (constant time, with a replay tolerance).
The event carries the verdict, the reasons, ids and digests and the amount; never the
mandate key, the approval key or the API key.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import queue
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

import httpx

if TYPE_CHECKING:
    from scruple.guard.kit.guard import Decision

EVENT_KIND: Final = "scrumple.guard.decision"
EVENT_VERSION: Final = "1"
SIGNATURE_HEADER: Final = "Scrumple-Signature"
TIMESTAMP_HEADER: Final = "Scrumple-Timestamp"
EVENT_ID_HEADER: Final = "Scrumple-Event-Id"
URL_ENV: Final = "SCRUMPLE_GUARD_WEBHOOK_URL"
SECRET_ENV: Final = "SCRUMPLE_GUARD_WEBHOOK_SECRET"  # noqa: S105 (a variable name)
RETRY_STATUS: Final = frozenset({408, 425, 429, 500, 502, 503, 504})
log = logging.getLogger(__name__)


def event(d: Decision) -> dict[str, Any]:
    """The JSON body sent for one decision (deterministic: no clock, no latency)."""
    g = d.guard_decision
    return {
        "kind": EVENT_KIND,
        "version": EVENT_VERSION,
        "verdict": d.verdict,
        "request_kind": d.kind,
        "protocol": d.protocol,
        "request_id": d.request_id,
        "mandate_id": g.mandate_id,
        "currency": d.currency,
        "amount_minor": d.amount_minor,
        "alternative_amount_minor": d.alternative_amount_minor,
        "reasons": [r.model_dump() for r in d.reasons],
        "request_digest": g.request_digest,
        "mandate_digest": g.mandate_digest,
        "at": g.at.isoformat(),
    }


def _body(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


def sign(secret: str | bytes, timestamp: int, body: bytes) -> str:
    k = secret.encode() if isinstance(secret, str) else secret
    mac = hmac.new(k, f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"v1={mac}"


def verify_signature(
    secret: str | bytes,
    body: bytes,
    signature: str,
    timestamp: str | int,
    *,
    now: float | None = None,
    tolerance_s: int = 300,
) -> bool:
    """The receiver's check: the signature is ours over this body and timestamp, and the
    timestamp is within `tolerance_s` of now (a replayed delivery fails)."""
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    if abs((time.time() if now is None else now) - ts) > tolerance_s:
        return False
    return hmac.compare_digest(sign(secret, ts, body), signature)


@dataclass
class Delivery:
    event_id: str
    status: int | None  # last HTTP status (None: transport error)
    attempts: int
    delivered: bool
    error: str | None = None


@dataclass
class WebhookNotifier:
    """Signed webhook for Guard decisions; use the instance as `on_decision`.

    `transport` (an `httpx` transport, e.g. `httpx.MockTransport` in tests), `sleep` and
    `clock` are injectable. With `background=False` deliveries run in the caller's
    thread (scripts, tests); the default queues them for a daemon worker."""

    url: str
    secret: str | bytes
    verdicts: Iterable[str] = ("deny", "step_up")
    max_attempts: int = 4
    backoff_s: float = 0.5
    max_backoff_s: float = 30.0
    timeout_s: float = 5.0
    queue_size: int = 1_000
    background: bool = True
    transport: httpx.BaseTransport | None = None
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.time
    deliveries: list[Delivery] = field(default_factory=list)
    dropped: int = 0
    _q: queue.Queue[dict[str, Any] | None] = field(init=False)
    _worker: threading.Thread | None = field(init=False, default=None)
    _lock: threading.Lock = field(init=False, default_factory=threading.Lock)
    _client: httpx.Client | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        if not self.url.startswith(("https://", "http://")):
            raise ValueError("webhook url must be http(s)")
        if not self.secret:
            raise ValueError("webhook secret must not be empty")
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self.verdicts = frozenset(self.verdicts)
        self._q = queue.Queue(maxsize=self.queue_size)

    # --- the callback -------------------------------------------------------------------

    def __call__(self, decision: Decision) -> None:
        if decision.verdict not in self.verdicts:
            return
        self.submit(event(decision))

    def submit(self, payload: dict[str, Any]) -> None:
        """Queue one event (or deliver it now with `background=False`). Never raises."""
        if not self.background:
            try:
                self.send(payload)
            except Exception:
                log.exception("webhook delivery failed")
            return
        self._ensure_worker()
        try:
            self._q.put_nowait(payload)
        except queue.Full:
            with self._lock:
                self.dropped += 1
            log.warning("webhook queue full: dropped a Guard decision event")

    # --- delivery -----------------------------------------------------------------------

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(transport=self.transport, timeout=self.timeout_s)
        return self._client

    def send(self, payload: Mapping[str, Any]) -> Delivery:
        """Deliver one event with retries, in this thread; returns what happened."""
        body = _body(payload)
        eid = "evt_" + hashlib.sha256(body).hexdigest()[:24]
        status: int | None = None
        error: str | None = None
        attempt = 0
        while attempt < self.max_attempts:
            attempt += 1
            ts = int(self.clock())
            headers = {
                "Content-Type": "application/json",
                "User-Agent": "scrumple-guard-webhook/1",
                EVENT_ID_HEADER: eid,
                TIMESTAMP_HEADER: str(ts),
                SIGNATURE_HEADER: sign(self.secret, ts, body),
            }
            try:
                r = self._http().post(self.url, content=body, headers=headers)
                status, error = r.status_code, None
                if 200 <= r.status_code < 300:
                    return self._done(Delivery(eid, status, attempt, True))
                if r.status_code not in RETRY_STATUS:
                    break
            except httpx.HTTPError as exc:
                status, error = None, f"{type(exc).__name__}: {exc}"[:300]
            if attempt < self.max_attempts:
                self.sleep(min(self.max_backoff_s, self.backoff_s * 2 ** (attempt - 1)))
        return self._done(Delivery(eid, status, attempt, False, error))

    def _done(self, d: Delivery) -> Delivery:
        with self._lock:
            self.deliveries.append(d)
        if not d.delivered:
            log.warning("webhook %s not delivered after %d attempts", d.event_id, d.attempts)
        return d

    # --- worker -------------------------------------------------------------------------

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._run, name="scrumple-guard-webhook", daemon=True
                )
                self._worker.start()

    def _run(self) -> None:
        while True:
            item = self._q.get()
            try:
                if item is None:
                    return
                self.send(item)
            except Exception:
                log.exception("webhook delivery failed")
            finally:
                self._q.task_done()

    def flush(self, timeout_s: float = 10.0) -> bool:
        """Wait until every queued event was attempted; False on timeout."""
        end = time.monotonic() + timeout_s
        while self._q.unfinished_tasks:
            if time.monotonic() > end:
                return False
            time.sleep(0.005)
        return True

    def close(self, timeout_s: float = 10.0) -> None:
        """Drain the queue, stop the worker and close the HTTP client."""
        self.flush(timeout_s)
        w = self._worker
        if w is not None and w.is_alive():
            self._q.put(None)
            w.join(timeout_s)
        if self._client is not None:
            self._client.close()
            self._client = None


def notifier_from_env(env: Mapping[str, str] | None = None, **kw: Any) -> WebhookNotifier | None:
    """A notifier from `SCRUMPLE_GUARD_WEBHOOK_URL` and `SCRUMPLE_GUARD_WEBHOOK_SECRET`
    (the server setting), or None when either is unset."""
    e = os.environ if env is None else env
    url, secret = e.get(URL_ENV, "").strip(), e.get(SECRET_ENV, "")
    if not url or not secret:
        return None
    return WebhookNotifier(url, secret, **kw)


__all__ = [
    "EVENT_ID_HEADER",
    "EVENT_KIND",
    "SECRET_ENV",
    "SIGNATURE_HEADER",
    "TIMESTAMP_HEADER",
    "URL_ENV",
    "Delivery",
    "WebhookNotifier",
    "event",
    "notifier_from_env",
    "sign",
    "verify_signature",
]
