"""HTTP routes for accounts, keys and usage, mounted by `scruple.api.app` with one line.

    POST   /v1/keys           issue a key (admin); the secret is in the response, once
    GET    /v1/keys           the caller's tenant's account keys (admin; no secrets)
    DELETE /v1/keys/{key_id}  revoke a key (admin); takes effect on the next request
    POST   /v1/keys/verify    {"key": ...} -> plan, limits, this month's usage, signed
    GET    /v1/keys/jwks      the public key verification answers are signed with
    POST   /v1/usage          batch usage ingest for the presented key's account
    GET    /v1/usage          ?month=YYYY-MM: the presented key's account's usage
    GET    /v1/usage/statement  ?month=YYYY-MM: that usage priced from the catalogue
    GET    /v1/accounts/{account_id}/billing  the account's billing link (admin)
    POST   /v1/accounts/{account_id}/billing  {"design_partner": bool} (admin)
    GET    /v1/accounts/{account_id}/alerts   the account's usage-alert webhook (admin)
    POST   /v1/accounts/{account_id}/alerts   {"webhook_url", "rotate_secret"} (admin)

Key, billing-link and alert management needs the gate API's `admin` permission and
sees only the caller's tenant's accounts. The key-authenticated routes are
authenticated by the account key itself, not by the gate's credentials: `verify`
reads it from the body, the usage routes from the `X-Scrumple-Key` header
(`X-API-Key` and `Authorization` are the gate's own). A bad, unknown or revoked
account key answers 401 with the same message.

Abuse control: once authenticated, each account key has its own token bucket for
`verify` and one for the usage routes (`KEY_LIMITS`; unsubscribed keys get the smaller
ones); an empty bucket answers 429 with `Retry-After`. The buckets live in the gate's
rate-limit backend (`scruple.auth.ratelimit`), shared through the database when the
gate's limits are. Issuing a key past the tenant's free-key cap answers 409
(`AccountService.max_free_keys`).
"""

from __future__ import annotations

from typing import Annotated, Final, Literal

from fastapi import APIRouter, Header, HTTPException, Path, Query

from scruple.accounts.alerts import AlertConfig, AlertConfigIn, AlertSettings
from scruple.accounts.billing_link import AccountBilling, BillingLink, DesignPartnerIn
from scruple.accounts.models import (
    ACCOUNT_ID_PATTERN,
    MONTH_PATTERN,
    AccountKey,
    IngestResult,
    KeyCreated,
    KeyCreateIn,
    PlanLimitsOut,
    SigningKeysOut,
    UsageBatch,
    UsageReport,
    UsageStatement,
    VerifyIn,
    VerifyOut,
)
from scruple.accounts.plans import PlanName, plan_spec
from scruple.accounts.service import (
    AccountError,
    AccountService,
    InvalidAccountKeyError,
    UnknownAccountError,
    UnknownAccountKeyError,
)
from scruple.accounts.signing import ResponseSigner
from scruple.accounts.statement import statement as usage_statement
from scruple.auth import Permission, Principal, public, require, signed
from scruple.auth.ratelimit import InMemoryBuckets, Limit, RateLimitBackend

Admin = Annotated[Principal, require(Permission.ADMIN)]
AccountId = Annotated[str, Path(pattern=ACCOUNT_ID_PATTERN)]
ACCOUNT_KEY_HEADER = "X-Scrumple-Key"
SCHEME = "account-key"
Route = Literal["verify", "usage"]
# Per account key and route, after the key is authenticated: (no subscription, paid plans).
KEY_LIMITS: Final[dict[Route, tuple[Limit, Limit]]] = {
    "verify": (Limit(per_minute=30, burst=10), Limit(per_minute=300, burst=60)),
    "usage": (Limit(per_minute=120, burst=60), Limit(per_minute=1_200, burst=300)),
}


def _unauthorized() -> HTTPException:
    return HTTPException(401, "invalid account key", headers={"WWW-Authenticate": SCHEME})


def accounts_router(
    service: AccountService,
    link: BillingLink | None = None,
    *,
    signer: ResponseSigner | None = None,
    rate_backend: RateLimitBackend | None = None,
    alerts: AlertSettings | None = None,
) -> APIRouter:
    """The routes over `service`; `link` (default: one over `service`) backs the billing
    link routes, and is the one the billing webhook writes through. `signer` signs
    verification answers (default: `$SCRUPLE_KEYS_SIGNING_KEY`); `rate_backend` holds
    the per-key buckets (default: in memory); `alerts` keeps the alert webhooks."""
    router = APIRouter(prefix="/v1", tags=["accounts"])
    billing = link or BillingLink(service)
    sign = signer or ResponseSigner.from_env()
    buckets = rate_backend or InMemoryBuckets()
    alert_settings = alerts or AlertSettings(service)

    def limited(key_id: str, plan: PlanName, route: Route) -> None:
        free, paid = KEY_LIMITS[route]
        limit = free if plan is PlanName.FREE else paid
        taken = buckets.take(f"account-key:{route}:{key_id}", limit)
        if not taken.allowed:
            raise HTTPException(
                429,
                "too many requests for this account key",
                headers={"Retry-After": str(taken.retry_after)},
            )

    def account_of(key: str | None) -> str:
        if not key:
            raise _unauthorized()
        try:
            account, k = service.authenticate(key)
        except InvalidAccountKeyError:
            raise _unauthorized() from None
        limited(k.key_id, account.plan, "usage")
        return account.account_id

    @router.post("/keys", status_code=201)
    def create_key(body: KeyCreateIn, principal: Admin) -> KeyCreated:
        """Issue a key for `account` (created on `plan` if new). The response holds the
        whole key in `secret`; it is not stored and cannot be shown again. A tenant
        holds a bounded number of active unsubscribed keys (409 past it)."""
        try:
            key, account, secret = service.issue_key(
                body.account,
                principal.subject,
                tenant=principal.tenant,
                plan=body.plan,
                name=body.name,
                description=body.description,
            )
        except UnknownAccountError:
            raise HTTPException(404, f"unknown account {body.account}") from None
        except AccountError as exc:  # includes the free-key cap (FreeKeyLimitError)
            raise HTTPException(409, str(exc)) from None
        return KeyCreated(key=key, account=account, secret=secret.get_secret_value())

    @router.get("/keys")
    def list_keys(
        principal: Admin,
        account: Annotated[str | None, Query(max_length=63)] = None,
    ) -> list[AccountKey]:
        """The caller's tenant's account keys, oldest first, without secrets."""
        return service.list_keys(principal.tenant, account)

    @router.delete("/keys/{key_id}")
    def revoke_key(key_id: str, principal: Admin) -> AccountKey:
        try:
            return service.revoke_key(key_id, principal.subject, principal.tenant)
        except UnknownAccountKeyError:
            raise HTTPException(404, "unknown account key") from None

    @router.post("/keys/verify", dependencies=[signed(SCHEME)])
    def verify_key(body: VerifyIn) -> VerifyOut:
        """The key's account, plan, plan limits and this month's usage (UTC), with a
        server signature over what a client acts on (`signature`, a compact JWS)."""
        try:
            account, key = service.authenticate(body.key)
        except InvalidAccountKeyError:
            raise _unauthorized() from None
        limited(key.key_id, account.plan, "verify")
        usage = service.usage(account.account_id)
        now = service.now()
        return VerifyOut(
            valid=True,
            account_id=account.account_id,
            key_id=key.key_id,
            plan=account.plan,
            limits=PlanLimitsOut.of(plan_spec(account.plan)),
            usage=usage,
            checked_at=now,
            signature=sign.sign(
                account_id=account.account_id,
                key_id=key.key_id,
                plan=account.plan.value,
                remaining={u.meter.value: u.remaining for u in usage.meters},
                issued_at=now,
            ),
        )

    @router.get("/keys/jwks", dependencies=[public()])
    def signing_keys() -> SigningKeysOut:
        """The public key (JWKS) this server signs key verifications with. Clients pin
        keys ahead of time; this is for configuring a self-hosted server's clients."""
        return SigningKeysOut(keys=(sign.jwk(),))

    @router.post("/usage", dependencies=[signed(SCHEME)])
    def ingest_usage(
        body: UsageBatch,
        x_scrumple_key: Annotated[str | None, Header()] = None,
    ) -> IngestResult:
        """Record a batch of usage. Idempotent: an `idempotency_key` already recorded
        for the account is counted in `duplicates` and changes nothing."""
        account_id = account_of(x_scrumple_key)
        try:
            return service.ingest(account_id, body.events)
        except AccountError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.get("/usage", dependencies=[signed(SCHEME)])
    def usage(
        x_scrumple_key: Annotated[str | None, Header()] = None,
        month: Annotated[str | None, Query(pattern=MONTH_PATTERN)] = None,
    ) -> UsageReport:
        """Usage per meter for `month` (default: the current UTC month), with the plan's
        allowance and what remains of it."""
        return service.usage(account_of(x_scrumple_key), month)

    @router.get("/usage/statement", dependencies=[signed(SCHEME)])
    def statement(
        x_scrumple_key: Annotated[str | None, Header()] = None,
        month: Annotated[str | None, Query(pattern=MONTH_PATTERN)] = None,
    ) -> UsageStatement:
        """The month's usage per meter with allowance, overage and a list-price estimate
        from the billing catalogue (graduated Guard tiers). The invoice is the bill."""
        return usage_statement(service, account_of(x_scrumple_key), month)

    @router.get("/accounts/{account_id}/billing")
    def account_billing(account_id: AccountId, principal: Admin) -> AccountBilling:
        """The account's plan, Stripe customer and subscription as the billing webhook
        last set them, and whether it is a design partner."""
        try:
            return billing.get(account_id, principal.tenant)
        except UnknownAccountError:
            raise HTTPException(404, "unknown account") from None

    @router.post("/accounts/{account_id}/billing")
    def set_account_billing(
        account_id: AccountId, body: DesignPartnerIn, principal: Admin
    ) -> AccountBilling:
        """Mark the account a design partner (allowed the design-partner coupon at
        checkout), or stop. Audited in the caller's tenant."""
        try:
            return billing.set_design_partner(
                account_id, body.design_partner, principal.subject, principal.tenant
            )
        except UnknownAccountError:
            raise HTTPException(404, "unknown account") from None

    @router.get("/accounts/{account_id}/alerts")
    def account_alerts(account_id: AccountId, principal: Admin) -> AlertConfig:
        """Where the account's usage alerts (80% and 100% of a monthly allowance) go."""
        try:
            return alert_settings.get(account_id, principal.tenant)
        except UnknownAccountError:
            raise HTTPException(404, "unknown account") from None

    @router.post("/accounts/{account_id}/alerts")
    def set_account_alerts(
        account_id: AccountId, body: AlertConfigIn, principal: Admin
    ) -> AlertConfig:
        """Set (or clear, with `webhook_url: null`) the account's usage-alert webhook.
        The signing `secret` is in the answer that generates it (the first URL, or
        `rotate_secret`), never again. Audited in the caller's tenant."""
        from scruple.integrations.runtime import SealError

        try:
            return alert_settings.configure(
                account_id,
                body.webhook_url,
                principal.subject,
                principal.tenant,
                rotate_secret=body.rotate_secret,
            )
        except UnknownAccountError:
            raise HTTPException(404, "unknown account") from None
        except SealError as exc:
            raise HTTPException(503, str(exc)) from None
        except ValueError as exc:  # the URL's shape; 422 is kept for schema validation
            raise HTTPException(400, str(exc)) from None

    return router


__all__ = ["ACCOUNT_KEY_HEADER", "KEY_LIMITS", "accounts_router"]
