"""Self-serve billing routes, mounted by `scruple.api.app` with one line.

    POST /v1/billing/checkout   admin: a Stripe Checkout session for a plan  -> {url, ...}
    POST /v1/billing/portal     admin: a Stripe customer-portal session      -> {url, ...}
    POST /v1/billing/webhook    signed: Stripe events -> plan changes (PlanSink)

Checkout and portal need the `admin` permission, and the caller may act only for an
account `BillingAccounts.can_manage` allows (by default: its own tenant). The webhook
authenticates by Stripe's signature over the raw body (`scruple.billing.webhooks`).

Unconfigured is not an error at start: without `SCRUPLE_STRIPE_SECRET_KEY` checkout and
portal answer 503, and without `SCRUPLE_STRIPE_WEBHOOK_SECRET` the webhook answers 503
(Stripe retries a 503, so nothing is lost while the secret is being set). A Stripe
failure answers 502 with Stripe's error type, never the key or Stripe's raw body.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Sequence
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from scruple.api.strict import RAW_BODY
from scruple.auth import Permission, Principal, require, signed
from scruple.billing.checkout import (
    CheckoutError,
    NoCustomerError,
    PriceResolver,
    create_checkout,
    create_portal,
)
from scruple.billing.ports import (
    ACCOUNT_PATTERN,
    BillingAccounts,
    MemoryProcessedEvents,
    NoopPlanSink,
    PlanSink,
    ProcessedEvents,
    TenantBillingAccounts,
)
from scruple.billing.stripe import BillingError, StripeBillingAPIError, StripeBillingClient
from scruple.billing.webhooks import MAX_BODY_BYTES, BillingWebhookHandler, WebhookRejectedError
from scruple.ci.plans import Plan
from scruple.clock import Clock
from scruple.ingest.stripe.webhook import SIGNATURE_HEADER
from scruple.settings import Settings

log = logging.getLogger(__name__)
Admin = Annotated[Principal, require(Permission.ADMIN)]
_WHSEC = re.compile(r"^whsec_[A-Za-z0-9+/=_-]{8,255}$")
URL = Field(min_length=8, max_length=2048)


class BillingNotConfiguredError(RuntimeError):
    pass


class CheckoutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: Literal["startup", "growth"]
    account_id: str = Field(pattern=ACCOUNT_PATTERN)
    success_url: str = URL
    cancel_url: str = URL
    coupon: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


class CheckoutOut(BaseModel):
    url: str
    session_id: str
    customer_id: str
    livemode: bool


class PortalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: str = Field(pattern=ACCOUNT_PATTERN)
    return_url: str = URL


class PortalOut(BaseModel):
    url: str
    customer_id: str


class WebhookOut(BaseModel):
    received: bool
    event_id: str
    event_type: str
    duplicate: bool
    handled: bool
    account_id: str | None = None
    plan: str | None = None
    status: str | None = None
    note: str = ""


class BillingService:
    """Everything the routes need. Built from settings by `from_settings`; tests and the
    accounts module pass their own sink, accounts, event store and transport."""

    def __init__(
        self,
        *,
        secret_key: str | None = None,
        webhook_secrets: Sequence[str] = (),
        allow_live: bool = False,
        plan_sink: PlanSink | None = None,
        accounts: BillingAccounts | None = None,
        processed: ProcessedEvents | None = None,
        transport: httpx.BaseTransport | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._secret_key = secret_key
        self._allow_live = allow_live
        self._transport = transport
        self.accounts: BillingAccounts = accounts or TenantBillingAccounts()
        self.plan_sink: PlanSink = plan_sink or NoopPlanSink()
        self._client: StripeBillingClient | None = None
        self._prices: PriceResolver | None = None
        self._lock = threading.Lock()
        self.config_error: str | None = None
        bad = [s for s in webhook_secrets if not _WHSEC.match(s)]
        if bad:
            self.config_error = "the billing webhook secret must look like whsec_..."
        self.webhooks: BillingWebhookHandler | None = (
            BillingWebhookHandler(
                webhook_secrets,
                self.plan_sink,
                processed or MemoryProcessedEvents(),
                clock=clock,
                allow_live=allow_live,
            )
            if webhook_secrets and not bad
            else None
        )

    @classmethod
    def from_settings(cls, settings: Settings, **kw: object) -> BillingService:
        key = settings.stripe_secret_key
        wh = settings.stripe_webhook_secret
        secrets = [s.strip() for s in wh.get_secret_value().split(",") if s.strip()] if wh else []
        return cls(
            secret_key=key.get_secret_value() if key else None,
            webhook_secrets=secrets,
            allow_live=settings.stripe_allow_live,
            **kw,  # type: ignore[arg-type]
        )

    def stripe(self) -> tuple[StripeBillingClient, PriceResolver]:
        """The API client, made on first use. Raises `BillingNotConfiguredError`."""
        if not self._secret_key:
            raise BillingNotConfiguredError("Stripe is not configured (SCRUPLE_STRIPE_SECRET_KEY)")
        with self._lock:
            if self._client is None:
                try:
                    client = StripeBillingClient(
                        self._secret_key, transport=self._transport, allow_live=self._allow_live
                    )
                except BillingError as e:
                    # The message names the problem (test vs live, shape), never the key.
                    raise BillingNotConfiguredError(f"Stripe key refused: {e}") from None
                self._client, self._prices = client, PriceResolver(client)
            assert self._prices is not None
            return self._client, self._prices


def _stripe_failed(e: BillingError) -> HTTPException:
    if isinstance(e, StripeBillingAPIError):
        log.warning("billing: Stripe answered %s (%s)", e.status, e.error_type)
        return HTTPException(502, f"Stripe request failed ({e.error_type or e.status})")
    log.warning("billing: %s", e)
    return HTTPException(502, f"billing failed: {str(e)[:200]}")


def _may_manage(service: BillingService, principal: Principal, account_id: str) -> None:
    if not service.accounts.can_manage(principal.tenant, account_id):
        raise HTTPException(403, "the caller may not manage this account's billing")


def billing_router(service: BillingService) -> APIRouter:
    router = APIRouter(prefix="/v1/billing", tags=["billing"])

    @router.post("/checkout")
    def checkout(body: CheckoutIn, principal: Admin) -> CheckoutOut:
        """Start a self-serve upgrade: a Checkout session for the plan's subscription
        plus the metered Guard price. Send the user to `url`."""
        _may_manage(service, principal, body.account_id)
        try:
            client, prices = service.stripe()
            r = create_checkout(
                client,
                prices,
                service.accounts,
                account_id=body.account_id,
                plan=Plan(body.plan),
                success_url=body.success_url,
                cancel_url=body.cancel_url,
                coupon=body.coupon,
            )
        except BillingNotConfiguredError as e:
            raise HTTPException(503, str(e)) from None
        except CheckoutError as e:
            raise HTTPException(400, str(e)) from None
        except PermissionError as e:
            raise HTTPException(403, str(e)) from None
        except BillingError as e:
            raise _stripe_failed(e) from None
        return CheckoutOut(
            url=r.url, session_id=r.session_id, customer_id=r.customer_id, livemode=r.livemode
        )

    @router.post("/portal")
    def portal(body: PortalIn, principal: Admin) -> PortalOut:
        """A Stripe customer-portal session (change plan, payment method, invoices)."""
        _may_manage(service, principal, body.account_id)
        try:
            client, _ = service.stripe()
            r = create_portal(
                client, service.accounts, account_id=body.account_id, return_url=body.return_url
            )
        except BillingNotConfiguredError as e:
            raise HTTPException(503, str(e)) from None
        except CheckoutError as e:
            raise HTTPException(400, str(e)) from None
        except NoCustomerError as e:
            raise HTTPException(404, str(e)) from None
        except BillingError as e:
            raise _stripe_failed(e) from None
        return PortalOut(url=r.url, customer_id=r.customer_id)

    @router.post(
        "/webhook", openapi_extra={RAW_BODY: True}, dependencies=[signed("stripe-signature")]
    )
    async def webhook(request: Request) -> WebhookOut:
        """Stripe billing events (signed). 200 for every verified event, handled or not."""
        handler = service.webhooks
        if handler is None:
            raise HTTPException(
                503,
                service.config_error
                or "billing webhook secret is not configured (SCRUPLE_STRIPE_WEBHOOK_SECRET)",
            )
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > MAX_BODY_BYTES):
            raise HTTPException(413, "body too large")
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_BODY_BYTES:
                raise HTTPException(413, "body too large")
        try:
            out = handler.handle(bytes(body), request.headers.get(SIGNATURE_HEADER))
        except WebhookRejectedError as e:
            raise HTTPException(e.status, str(e)[:300]) from None
        except Exception:
            log.exception("billing webhook: the plan sink failed; Stripe will retry")
            raise HTTPException(503, "could not apply the event; retry later") from None
        c = out.change
        return WebhookOut(
            received=True,
            event_id=out.event_id,
            event_type=out.event_type,
            duplicate=out.duplicate,
            handled=out.handled,
            account_id=c.account_id if c else None,
            plan=c.plan.value if c and c.plan else None,
            status=c.status if c else None,
            note=out.note,
        )

    return router


__all__ = [
    "BillingNotConfiguredError",
    "BillingService",
    "CheckoutIn",
    "CheckoutOut",
    "PortalIn",
    "PortalOut",
    "WebhookOut",
    "billing_router",
]
