"""HTTP routes for accounts, keys and usage, mounted by `scruple.api.app` with one line.

    POST   /v1/keys           issue a key (admin); the secret is in the response, once
    GET    /v1/keys           the caller's tenant's account keys (admin; no secrets)
    DELETE /v1/keys/{key_id}  revoke a key (admin); takes effect on the next request
    POST   /v1/keys/verify    {"key": ...} -> plan, limits and this month's usage
    POST   /v1/usage          batch usage ingest for the presented key's account
    GET    /v1/usage          ?month=YYYY-MM: the presented key's account's usage
    GET    /v1/accounts/{account_id}/billing  the account's billing link (admin)
    POST   /v1/accounts/{account_id}/billing  {"design_partner": bool} (admin)

Key and billing-link management needs the gate API's `admin` permission and sees only the caller's
tenant's accounts. The other three are authenticated by the account key itself, not
by the gate's credentials: `verify` reads it from the body, the usage routes from the
`X-Scrumple-Key` header (`X-API-Key` and `Authorization` are the gate's own). A bad,
unknown or revoked account key answers 401 with the same message.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Path, Query

from scruple.accounts.billing_link import AccountBilling, BillingLink, DesignPartnerIn
from scruple.accounts.models import (
    ACCOUNT_ID_PATTERN,
    MONTH_PATTERN,
    AccountKey,
    IngestResult,
    KeyCreated,
    KeyCreateIn,
    PlanLimitsOut,
    UsageBatch,
    UsageReport,
    VerifyIn,
    VerifyOut,
)
from scruple.accounts.plans import plan_spec
from scruple.accounts.service import (
    AccountError,
    AccountService,
    InvalidAccountKeyError,
    UnknownAccountError,
    UnknownAccountKeyError,
)
from scruple.auth import Permission, Principal, require, signed

Admin = Annotated[Principal, require(Permission.ADMIN)]
AccountId = Annotated[str, Path(pattern=ACCOUNT_ID_PATTERN)]
ACCOUNT_KEY_HEADER = "X-Scrumple-Key"
SCHEME = "account-key"


def _unauthorized() -> HTTPException:
    return HTTPException(401, "invalid account key", headers={"WWW-Authenticate": SCHEME})


def accounts_router(service: AccountService, link: BillingLink | None = None) -> APIRouter:
    """The routes over `service`; `link` (default: one over `service`) backs the billing
    link routes, and is the one the billing webhook writes through."""
    router = APIRouter(prefix="/v1", tags=["accounts"])
    billing = link or BillingLink(service)

    def account_of(key: str | None) -> str:
        if not key:
            raise _unauthorized()
        try:
            account, _ = service.authenticate(key)
        except InvalidAccountKeyError:
            raise _unauthorized() from None
        return account.account_id

    @router.post("/keys", status_code=201)
    def create_key(body: KeyCreateIn, principal: Admin) -> KeyCreated:
        """Issue a key for `account` (created on `plan` if new). The response holds the
        whole key in `secret`; it is not stored and cannot be shown again."""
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
        except AccountError as exc:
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
        """The key's account, plan, plan limits and this month's usage (UTC)."""
        try:
            account, key = service.authenticate(body.key)
        except InvalidAccountKeyError:
            raise _unauthorized() from None
        return VerifyOut(
            valid=True,
            account_id=account.account_id,
            key_id=key.key_id,
            plan=account.plan,
            limits=PlanLimitsOut.of(plan_spec(account.plan)),
            usage=service.usage(account.account_id),
            checked_at=service.now(),
        )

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

    return router


__all__ = ["ACCOUNT_KEY_HEADER", "accounts_router"]
