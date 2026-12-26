"""HTTP routes for self-serve signup (public; each has its own abuse controls).

    POST /v1/signup          {email, org_name, accepted_terms_version} -> 202; emails a link
    GET  /v1/signup/verify   ?token= -> 303 to the console's confirm page (uses nothing)
    POST /v1/signup/verify   {token} -> 201: the new account and its first key, once
    POST /v1/signin          {email} -> 202; emails a console sign-in link if known

The emailed link opens a confirm page (`/console/signup/verify`) whose button does the
work, so a mail scanner that fetches every link cannot use up a single-use token. API
clients can verify directly with `POST /v1/signup/verify`.

Every route is `public()`. Signup is off until `SCRUPLE_SIGNUP=on` (503 before). Refusals:
422 for a body that does not match the schema; 400 for input refused after that (address,
organisation name, terms version, disposable domain) and for a bad link; 429 with
`Retry-After` past a rate limit; 502 when the email cannot be sent.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from scruple.accounts.plans import PlanName
from scruple.auth import public
from scruple.selfserve.abuse import RateLimited
from scruple.selfserve.mail import MailError
from scruple.selfserve.service import SignupError, SignupService

TOKEN_PATTERN = r"^[A-Za-z0-9_-]{20,128}$"  # noqa: S105 - a pattern, not a secret
ACCEPTED = (
    "If the address can receive mail, a link is on its way. It works once and expires; "
    "nothing is created until it is used."
)


class SignupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=254)
    org_name: str = Field(min_length=2, max_length=120)
    accepted_terms_version: str = Field(min_length=1, max_length=40)


class SigninIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=254)


class TokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(pattern=TOKEN_PATTERN, repr=False)


class SignupAccepted(BaseModel):
    status: str = "pending"
    detail: str = ACCEPTED


class SignupActivated(BaseModel):
    """The verified signup's account and first key. `secret` is the whole key, returned
    this once and never again."""

    account_id: str
    tenant: str
    plan: PlanName
    key_id: str
    secret: str
    console_url: str


def client_ip(request: Request) -> str:
    """The direct peer's address (the same one the API's anonymous rate limit uses)."""
    return request.client.host if request.client else "unknown"


def refusal(e: Exception) -> HTTPException:
    if isinstance(e, RateLimited):
        return HTTPException(429, str(e), headers={"Retry-After": str(e.retry_after)})
    if isinstance(e, MailError):
        return HTTPException(502, "the email could not be sent; try again shortly")
    assert isinstance(e, SignupError)
    return HTTPException(e.status, e.detail)


def signup_router(service: SignupService) -> APIRouter:
    router = APIRouter(prefix="/v1", tags=["signup"])

    @router.post("/signup", status_code=202, dependencies=[public()])
    def signup(body: SignupIn, request: Request) -> SignupAccepted:
        """Ask for an account: a verification link is emailed to `email`. The same
        answer whether or not the address already has an account."""
        try:
            service.signup(
                body.email, body.org_name, body.accepted_terms_version, ip=client_ip(request)
            )
        except (SignupError, RateLimited, MailError) as e:
            raise refusal(e) from None
        return SignupAccepted()

    @router.get(
        "/signup/verify",
        status_code=303,
        response_class=RedirectResponse,
        dependencies=[public()],
    )
    def verify_page(token: Annotated[str, Query(pattern=TOKEN_PATTERN)]) -> RedirectResponse:
        """The emailed link's landing: redirects to the console page that confirms it.
        Does not use the token."""
        return RedirectResponse(f"/console/signup/verify?token={token}", status_code=303)

    @router.post("/signup/verify", status_code=201, dependencies=[public()])
    def verify(body: TokenIn) -> SignupActivated:
        """Use a verification token: creates the account (no subscription yet) and returns
        its first key in `secret`, once."""
        try:
            done = service.activate(body.token)
        except SignupError as e:
            raise refusal(e) from None
        return SignupActivated(
            account_id=done.account.account_id,
            tenant=done.account.tenant,
            plan=done.account.plan,
            key_id=done.key.key_id,
            secret=done.secret.get_secret_value(),
            console_url=f"{service.config.base_url}/console/signin",
        )

    @router.post("/signin", status_code=202, dependencies=[public()])
    def signin(body: SigninIn, request: Request) -> SignupAccepted:
        """Email a console sign-in link to an address that has an account. The same
        answer for any address."""
        try:
            service.request_signin(body.email, ip=client_ip(request))
        except (SignupError, RateLimited, MailError) as e:
            raise refusal(e) from None
        return SignupAccepted()

    return router


__all__ = [
    "SigninIn",
    "SignupAccepted",
    "SignupActivated",
    "SignupIn",
    "TokenIn",
    "client_ip",
    "refusal",
    "signup_router",
]
