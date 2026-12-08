"""The seams between billing and the accounts module (built on another branch).

Billing does not own accounts, API keys or plans. It talks to them through the small
Protocols here, each with a default that works without the accounts module:

- `UsageEvent` / `UsageSink`: the accounts module's usage shape (`record(event)`).
  `StripeUsageSink` (`scruple.billing.usage_sink`) implements it. WIRE: once the
  accounts branch lands, delete the local `UsageEvent` and `UsageSink` here and import
  the accounts module's own; the field names and meters are the same.
- `PlanSink`: billing reports a plan or payment-status change from a Stripe webhook
  (`apply(change)`); the accounts module updates the account. Default: `NoopPlanSink`.
  WIRE: pass the accounts module's implementation to `BillingService(plan_sink=...)`.
- `BillingAccounts`: who may manage an account's billing, its Stripe customer id if
  the accounts module stores one, and whether it may use a coupon. Default:
  `TenantBillingAccounts` (an account id is the caller's tenant; no stored customer;
  no coupons). WIRE: pass the accounts module's implementation the same way.
- `ProcessedEvents`: webhook event ids already handled. Default: in memory, bounded
  (`MemoryProcessedEvents`); a restart forgets them, so a redelivery after a restart
  is applied again, which is harmless because a `PlanChange` is a state, not a delta,
  and carries the event time for ordering. WIRE: a table in the accounts database.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Collection
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from scruple.billing.catalog import UsageMeter
from scruple.ci.plans import Plan

ACCOUNT_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"


@dataclass(frozen=True)
class UsageEvent:
    """One metered use, as the accounts module records it (same shape and names)."""

    account_id: str
    meter: UsageMeter | str
    quantity: int
    occurred_at: datetime
    idempotency_key: str


@runtime_checkable
class UsageSink(Protocol):
    def record(self, event: UsageEvent) -> None: ...


SubscriptionStatus = Literal[
    "active",
    "trialing",
    "past_due",
    "unpaid",
    "canceled",
    "incomplete",
    "incomplete_expired",
    "paused",
]


@dataclass(frozen=True)
class PlanChange:
    """What a Stripe event says about an account's plan.

    `plan` is the plan the account is on after the event, or None when the event
    says nothing about the plan (an invoice paid or failed). `status` is the
    subscription's status. A sink should ignore a change older (`occurred_at`) than
    the last one it applied for the account: Stripe does not deliver in order."""

    account_id: str
    plan: Plan | None
    status: SubscriptionStatus
    customer_id: str | None
    subscription_id: str | None
    event_id: str
    event_type: str
    occurred_at: datetime
    livemode: bool


@runtime_checkable
class PlanSink(Protocol):
    def apply(self, change: PlanChange) -> None: ...


class NoopPlanSink:
    """Accepts every change and does nothing (until the accounts module is wired)."""

    def apply(self, change: PlanChange) -> None:
        return None


class MemoryPlanSink:
    """Keeps each account's latest change, ignoring older ones (tests, local runs)."""

    def __init__(self) -> None:
        self.latest: dict[str, PlanChange] = {}
        self.applied: list[PlanChange] = []

    def apply(self, change: PlanChange) -> None:
        last = self.latest.get(change.account_id)
        if last is not None and last.occurred_at > change.occurred_at:
            return
        if change.plan is None and last is not None:  # payment status only: keep the plan
            change = replace(change, plan=last.plan)
        self.latest[change.account_id] = change
        self.applied.append(change)


@runtime_checkable
class BillingAccounts(Protocol):
    def can_manage(self, tenant: str, account_id: str) -> bool:
        """Whether a caller of `tenant` with the admin permission may buy for or manage
        the billing of `account_id`."""
        ...

    def customer_id(self, account_id: str) -> str | None:
        """The account's Stripe customer id, if the accounts module stores one."""
        ...

    def coupon_allowed(self, account_id: str, coupon_id: str) -> bool:
        """Whether `account_id` may apply `coupon_id` at checkout."""
        ...


class TenantBillingAccounts:
    """Default: an account id is a tenant id, and a caller manages only its own.

    `design_partners` are the account ids allowed the design-partner coupon. Everyone
    else gets Checkout's promotion-code box instead, so a partner can redeem a
    promotion code made for the coupon in the Stripe dashboard."""

    def __init__(self, design_partners: Collection[str] = ()) -> None:
        self._partners = frozenset(design_partners)

    def can_manage(self, tenant: str, account_id: str) -> bool:
        return tenant == account_id

    def customer_id(self, account_id: str) -> str | None:
        return None

    def coupon_allowed(self, account_id: str, coupon_id: str) -> bool:
        return account_id in self._partners


@runtime_checkable
class ProcessedEvents(Protocol):
    def seen(self, event_id: str) -> bool: ...

    def mark(self, event_id: str) -> None: ...


class MemoryProcessedEvents:
    def __init__(self, remember: int = 100_000) -> None:
        self._ids: OrderedDict[str, None] = OrderedDict()
        self._remember = remember
        self._lock = threading.Lock()

    def seen(self, event_id: str) -> bool:
        with self._lock:
            return event_id in self._ids

    def mark(self, event_id: str) -> None:
        with self._lock:
            self._ids[event_id] = None
            self._ids.move_to_end(event_id)
            while len(self._ids) > self._remember:
                self._ids.popitem(last=False)


__all__ = [
    "ACCOUNT_PATTERN",
    "BillingAccounts",
    "MemoryPlanSink",
    "MemoryProcessedEvents",
    "NoopPlanSink",
    "PlanChange",
    "PlanSink",
    "ProcessedEvents",
    "SubscriptionStatus",
    "TenantBillingAccounts",
    "UsageEvent",
    "UsageSink",
]
