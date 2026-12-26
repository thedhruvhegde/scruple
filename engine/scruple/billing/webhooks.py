"""Stripe billing webhooks: verify, de-duplicate, map to a `PlanChange`, hand to a sink.

Signature: the `Stripe-Signature` scheme as `scruple.ingest.stripe.webhook` implements
it (HMAC-SHA256 over `"{t}.{raw body}"` keyed with the endpoint's `whsec_` secret, any
`v1` of several matches for rotation, constant-time compare, a 300-second tolerance
both ways). It is reused, not copied. This endpoint has its own secret
(`SCRUPLE_STRIPE_WEBHOOK_SECRET`): every Stripe webhook endpoint gets one.

Idempotency: an event id is processed once (`ProcessedEvents`); a redelivery is
acknowledged with `duplicate: true` and changes nothing. An id is remembered only
after the sink accepted the change, so if the sink fails the route answers 503 and
Stripe's retry is processed. Replay of a captured delivery is refused once its
timestamp leaves the tolerance, and inside it by the event id.

Handled event types and what they mean for the account:

| event | plan | status |
|---|---|---|
| `checkout.session.completed` (subscription mode) | the plan bought (`metadata.plan`) | active |
| `customer.subscription.created` / `.updated` | the base price's lookup key | its status |
| `customer.subscription.deleted` | none (`free`) | canceled |
| `invoice.paid` | unchanged | active |
| `invoice.payment_failed` | unchanged | past_due |

A subscription whose status is `canceled`, `unpaid` or `incomplete_expired` puts the
account with no subscription. The account is found from `metadata.account_id` (Checkout
sets it on the session and the subscription; Stripe copies the subscription's onto
its invoices), else `client_reference_id`. Any other event type, or an event without
an account, is acknowledged (200, `handled: false`) so Stripe does not retry it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast, get_args

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError

from scruple.billing.catalog import BASE_PRICE_PLAN
from scruple.billing.ports import (
    ACCOUNT_PATTERN,
    PlanChange,
    PlanSink,
    ProcessedEvents,
    SubscriptionStatus,
)
from scruple.ci.plans import Plan
from scruple.clock import Clock, SystemClock
from scruple.ingest.errors import SignatureError
from scruple.ingest.stripe.webhook import DEFAULT_TOLERANCE_S, verify_signature

MAX_BODY_BYTES = 512 * 1024
HANDLED = frozenset(
    {
        "checkout.session.completed",
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
        "invoice.paid",
        "invoice.payment_failed",
    }
)
TO_FREE = frozenset({"canceled", "unpaid", "incomplete_expired"})
_STATUSES = frozenset(get_args(SubscriptionStatus))
_ID = re.compile(r"^[A-Za-z0-9_]{1,255}$")


class WebhookRejectedError(ValueError):
    """The delivery is refused: `status` is the HTTP answer (400, 413, 422)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class _Data(BaseModel):
    model_config = ConfigDict(extra="ignore")
    object: dict[str, Any]


class _Event(BaseModel):
    """`event` as Stripe documents it (required fields of the vendored schema)."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(pattern=r"^evt_[A-Za-z0-9_]{1,250}$")
    object: str = Field(pattern=r"^event$")
    type: str = Field(max_length=200)
    created: StrictInt
    livemode: StrictBool
    data: _Data


@dataclass(frozen=True)
class WebhookOutcome:
    event_id: str
    event_type: str
    duplicate: bool
    handled: bool
    change: PlanChange | None = None
    note: str = ""


def _str(v: object) -> str | None:
    return v if isinstance(v, str) and v else None


def _ref(v: object) -> str | None:
    """A Stripe reference: an id, or an expanded object with one."""
    if isinstance(v, dict):
        v = v.get("id")
    s = _str(v)
    return s if s is not None and _ID.match(s) else None


def _account(*candidates: object) -> str | None:
    for c in candidates:
        s = _str(c)
        if s is not None and re.match(ACCOUNT_PATTERN, s):
            return s
    return None


def _meta(obj: dict[str, Any]) -> dict[str, Any]:
    m = obj.get("metadata")
    return m if isinstance(m, dict) else {}


def _plan_of_subscription(sub: dict[str, Any]) -> Plan | None:
    items = sub.get("items")
    data = items.get("data") if isinstance(items, dict) else None
    for item in data if isinstance(data, list) else []:
        price = item.get("price") if isinstance(item, dict) else None
        key = price.get("lookup_key") if isinstance(price, dict) else None
        if isinstance(key, str) and key in BASE_PRICE_PLAN:
            return BASE_PRICE_PLAN[key]
    raw = _meta(sub).get("plan")
    try:
        return Plan(raw) if isinstance(raw, str) else None
    except ValueError:
        return None


def _status(raw: object) -> SubscriptionStatus | None:
    return cast(SubscriptionStatus, raw) if raw in _STATUSES else None


def map_event(event_type: str, obj: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """The `PlanChange` fields an event implies (without event id and time), or None
    and why not."""
    if event_type == "checkout.session.completed":
        if obj.get("mode") != "subscription":
            return None, "not a subscription checkout"
        if obj.get("status") not in (None, "complete"):
            return None, "checkout not complete"
        meta = _meta(obj)
        account = _account(meta.get("account_id"), obj.get("client_reference_id"))
        plan_raw = meta.get("plan")
        if account is None or plan_raw not in {p.value for p in Plan}:
            return None, "checkout session without account_id and plan"
        return {
            "account_id": account,
            "plan": Plan(plan_raw),
            "status": "active",
            "customer_id": _ref(obj.get("customer")),
            "subscription_id": _ref(obj.get("subscription")),
        }, ""
    if event_type.startswith("customer.subscription."):
        account = _account(_meta(obj).get("account_id"))
        if account is None:
            return None, "subscription without metadata.account_id"
        status = _status(obj.get("status"))
        if status is None:
            return None, f"unknown subscription status {obj.get('status')!r}"
        if event_type == "customer.subscription.deleted":
            status = "canceled"
        plan = Plan.FREE if status in TO_FREE else _plan_of_subscription(obj)
        if plan is None:
            return None, "subscription has no catalogue plan price"
        return {
            "account_id": account,
            "plan": plan,
            "status": status,
            "customer_id": _ref(obj.get("customer")),
            "subscription_id": _ref(obj.get("id")),
        }, ""
    if event_type in ("invoice.paid", "invoice.payment_failed"):
        parent = obj.get("parent")
        details = parent.get("subscription_details") if isinstance(parent, dict) else None
        details = details if isinstance(details, dict) else {}
        account = _account(_meta(details).get("account_id"), _meta(obj).get("account_id"))
        if account is None:
            return None, "invoice without an account (not from a Checkout subscription)"
        return {
            "account_id": account,
            "plan": None,
            "status": "active" if event_type == "invoice.paid" else "past_due",
            "customer_id": _ref(obj.get("customer")),
            "subscription_id": _ref(details.get("subscription")),
        }, ""
    return None, "event type not handled"


class BillingWebhookHandler:
    def __init__(
        self,
        secrets: Sequence[str],
        sink: PlanSink,
        processed: ProcessedEvents,
        *,
        clock: Clock | None = None,
        tolerance_s: int = DEFAULT_TOLERANCE_S,
        allow_live: bool = False,
    ) -> None:
        self._secrets = tuple(secrets)
        self._sink = sink
        self._processed = processed
        self._clock = clock or SystemClock()
        self._tolerance = tolerance_s
        self._allow_live = allow_live

    def handle(self, payload: bytes, header: str | None) -> WebhookOutcome:
        """Verify and process one delivery. Raises `WebhookRejectedError` for a refused one;
        lets a sink's exception through (the caller answers 503 so Stripe retries)."""
        if len(payload) > MAX_BODY_BYTES:
            raise WebhookRejectedError(413, "body too large")
        now = int(self._clock.now().timestamp())
        try:
            verify_signature(payload, header, self._secrets, now=now, tolerance_s=self._tolerance)
        except SignatureError as e:
            raise WebhookRejectedError(400, f"signature rejected: {e}") from None
        try:
            event = _Event.model_validate_json(payload)
        except ValidationError as e:
            raise WebhookRejectedError(
                422, f"not a Stripe event: {e.error_count()} errors"
            ) from None
        if event.livemode and not self._allow_live:
            raise WebhookRejectedError(
                422, f"event {event.id} is live mode; this server is test mode"
            )
        if self._processed.seen(event.id):
            return WebhookOutcome(event.id, event.type, duplicate=True, handled=False)
        if event.type not in HANDLED:
            self._processed.mark(event.id)
            return WebhookOutcome(event.id, event.type, False, False, note="not handled")
        fields, why = map_event(event.type, event.data.object)
        if fields is None:
            self._processed.mark(event.id)
            return WebhookOutcome(event.id, event.type, False, False, note=why)
        change = PlanChange(
            **fields,
            event_id=event.id,
            event_type=event.type,
            occurred_at=datetime.fromtimestamp(event.created, UTC),
            livemode=event.livemode,
        )
        self._sink.apply(change)
        self._processed.mark(event.id)
        return WebhookOutcome(event.id, event.type, False, True, change)


__all__ = [
    "HANDLED",
    "MAX_BODY_BYTES",
    "BillingWebhookHandler",
    "WebhookOutcome",
    "WebhookRejectedError",
    "map_event",
]
