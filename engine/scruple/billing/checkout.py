"""Stripe Checkout and customer-portal sessions for self-serve upgrades.

Checkout (`create_checkout`): a subscription-mode session for the plan's base price
(quantity 1) plus its metered prices (the Guard checks price; a metered line takes no
quantity). Prices are found by lookup key (`scruple.billing.catalog`), so the code does
not hold Stripe ids. The session is tied to the account three ways, so a webhook can
always find it: `client_reference_id`, the session's `metadata[account_id]`, and the
subscription's `metadata[account_id]` (copied to every subscription event and to the
invoices' `parent.subscription_details.metadata`).

The Stripe customer is the account's existing one (`BillingAccounts.customer_id`, else
a customer search on `metadata['scrumple_account_id']`), or a new one created with that
metadata, so one account keeps one customer across checkouts and the portal finds it.

A coupon is applied only when `BillingAccounts.coupon_allowed` says so, and only a
catalogue coupon; without one the Checkout page offers a promotion-code box.

Changing plan (Startup to Growth) or cancelling happens in the customer portal
(`create_portal`); which changes it allows is set in the Stripe dashboard.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from scruple.billing.catalog import COUPONS, PLAN_SPECS
from scruple.billing.ports import ACCOUNT_PATTERN, BillingAccounts
from scruple.billing.stripe import BillingError, StripeBillingClient, encode_form
from scruple.ci.plans import Plan

ACCOUNT_KEY = "scrumple_account_id"
MAX_URL = 2048
PRICE_TTL_S = 600.0
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_CUSTOMER = re.compile(r"^cus_[A-Za-z0-9]{1,250}$")


class CheckoutError(BillingError):
    """A request billing refuses (400), as opposed to a Stripe failure."""


class NoCustomerError(BillingError):
    """The account has no Stripe customer yet (404 at the portal)."""


def check_redirect_url(url: str, what: str) -> str:
    """https URLs only, except http on localhost (test mode). Stripe's
    `{CHECKOUT_SESSION_ID}` placeholder is allowed."""
    if len(url) > MAX_URL or not url.isascii() or any(c in url for c in " \r\n\t"):
        raise CheckoutError(f"{what} is not a usable URL")
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host or parts.username or parts.password:
        raise CheckoutError(f"{what} needs a host and no credentials")
    if parts.scheme == "https" or (parts.scheme == "http" and host in _LOCAL_HOSTS):
        return url
    raise CheckoutError(f"{what} must be https (http only for localhost)")


def check_account(account_id: str) -> str:
    if not re.match(ACCOUNT_PATTERN, account_id):
        raise CheckoutError("account_id has unexpected characters or length")
    return account_id


class PriceResolver:
    """lookup key -> active Stripe price id, cached for `ttl_s` (a catalogue sync that
    replaces a price is picked up after at most that long)."""

    def __init__(
        self,
        client: StripeBillingClient,
        ttl_s: float = PRICE_TTL_S,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._ttl = ttl_s
        self._now = monotonic
        self._cache: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def resolve(self, lookup_keys: list[str]) -> dict[str, str]:
        now = self._now()
        with self._lock:
            hit = {k: v for k, (v, at) in self._cache.items() if now - at < self._ttl}
        missing = [k for k in lookup_keys if k not in hit]
        if missing:
            found = self._client.request(
                "GET", "/v1/prices", encode_form({"lookup_keys": missing, "active": True})
            )
            for p in found.get("data") or []:
                key, pid = p.get("lookup_key"), p.get("id")
                if isinstance(key, str) and isinstance(pid, str) and p.get("active", True):
                    hit[key] = pid
                    with self._lock:
                        self._cache[key] = (pid, now)
        absent = [k for k in lookup_keys if k not in hit]
        if absent:
            raise BillingError(
                f"no active Stripe price for {', '.join(absent)}: run "
                "`scrumple billing catalog sync`"
            )
        return {k: hit[k] for k in lookup_keys}


def find_customer(client: StripeBillingClient, account_id: str) -> str | None:
    check_account(account_id)  # the pattern keeps quotes out of the search query
    found = client.request(
        "GET",
        "/v1/customers/search",
        encode_form({"query": f"metadata['{ACCOUNT_KEY}']:'{account_id}'", "limit": 2}),
    )
    ids = sorted(
        c["id"]
        for c in found.get("data") or []
        if isinstance(c.get("id"), str) and not c.get("deleted")
    )
    return ids[0] if ids else None


def customer_for(
    client: StripeBillingClient, accounts: BillingAccounts, account_id: str, *, create: bool
) -> str | None:
    known = accounts.customer_id(account_id) or find_customer(client, account_id)
    if known is not None:
        if not _CUSTOMER.match(known):
            raise BillingError("the stored Stripe customer id is malformed")
        return known
    if not create:
        return None
    made = client.request(
        "POST",
        "/v1/customers",
        encode_form({"metadata": {ACCOUNT_KEY: account_id}}),
        # Two checkouts started together for a new account make one customer.
        idempotency_key=f"scrumple-customer-{account_id}",
    )
    cid = made.get("id")
    if not isinstance(cid, str) or not _CUSTOMER.match(cid):
        raise BillingError("Stripe created a customer without a usable id")
    return cid


@dataclass(frozen=True)
class CheckoutResult:
    session_id: str
    url: str
    customer_id: str
    livemode: bool


def create_checkout(
    client: StripeBillingClient,
    prices: PriceResolver,
    accounts: BillingAccounts,
    *,
    account_id: str,
    plan: Plan,
    success_url: str,
    cancel_url: str,
    coupon: str | None = None,
) -> CheckoutResult:
    check_account(account_id)
    spec = PLAN_SPECS.get(plan)
    if spec is None:
        raise CheckoutError(f"plan {plan.value} is not sold through checkout")
    check_redirect_url(success_url, "success_url")
    check_redirect_url(cancel_url, "cancel_url")
    if coupon is not None:
        if coupon not in COUPONS:
            raise CheckoutError(f"unknown coupon {coupon!r}")
        if not accounts.coupon_allowed(account_id, coupon):
            raise PermissionError(f"account {account_id} may not use coupon {coupon}")
    ids = prices.resolve([spec.base_price, *spec.metered_prices])
    customer = customer_for(client, accounts, account_id, create=True)
    assert customer is not None
    meta = {"account_id": account_id, "plan": plan.value}
    line_items: list[dict[str, Any]] = [{"price": ids[spec.base_price], "quantity": 1}]
    line_items += [{"price": ids[k]} for k in spec.metered_prices]
    form: dict[str, Any] = {
        "mode": "subscription",
        "customer": customer,
        "client_reference_id": account_id,
        "line_items": line_items,
        "success_url": success_url,
        "cancel_url": cancel_url,
        "metadata": meta,
        "subscription_data": {"metadata": meta},
    }
    if coupon is not None:
        form["discounts"] = [{"coupon": coupon}]
    else:
        form["allow_promotion_codes"] = True
    session = client.request(
        "POST",
        "/v1/checkout/sessions",
        encode_form(form),
        idempotency_key=f"scrumple-checkout-{uuid.uuid4().hex}",
    )
    sid, url = session.get("id"), session.get("url")
    if not isinstance(sid, str) or not isinstance(url, str):
        raise BillingError("Stripe answered without a checkout session id and url")
    if session.get("livemode") is True and not client.livemode:
        raise BillingError("Stripe answered in live mode to a test-mode key")
    return CheckoutResult(sid, url, customer, bool(session.get("livemode")))


@dataclass(frozen=True)
class PortalResult:
    url: str
    customer_id: str


def create_portal(
    client: StripeBillingClient,
    accounts: BillingAccounts,
    *,
    account_id: str,
    return_url: str,
) -> PortalResult:
    check_account(account_id)
    check_redirect_url(return_url, "return_url")
    customer = customer_for(client, accounts, account_id, create=False)
    if customer is None:
        raise NoCustomerError(f"account {account_id} has no billing customer; check out first")
    session = client.request(
        "POST",
        "/v1/billing_portal/sessions",
        encode_form({"customer": customer, "return_url": return_url}),
    )
    url = session.get("url")
    if not isinstance(url, str):
        raise BillingError("Stripe answered without a portal url")
    return PortalResult(url, customer)


__all__ = [
    "ACCOUNT_KEY",
    "CheckoutError",
    "CheckoutResult",
    "NoCustomerError",
    "PortalResult",
    "PriceResolver",
    "check_redirect_url",
    "create_checkout",
    "create_portal",
    "customer_for",
    "find_customer",
]
