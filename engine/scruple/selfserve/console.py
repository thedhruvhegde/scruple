"""Console pages for self-serve accounts, mounted under /console next to the console.

Public (the signup and sign-in flow; each POST carries the console CSRF token):

    GET  /console/signup/verify?token=   confirm page for an emailed verification link
    POST /console/signup/confirm         use it: account, first key (shown once), session
    GET  /console/signin                 ask for a sign-in link by email
    POST /console/signin                 send it (same answer for any address)
    GET  /console/signin/verify?token=   confirm page for an emailed sign-in link
    POST /console/signin/confirm         use it: a console session, then the account page
    POST /console/signout                end the session in this browser

Signed in (any console credential: an email-link session, SAML, an API key; the
caller's tenant only, like every console page):

    GET  /console/account                plan, limits, this month's usage per meter (read)
    GET  /console/account/keys           the account's API keys (admin)
    POST /console/account/keys           create one; the secret is shown once (admin)
    POST /console/account/keys/{id}/revoke                                     (admin)
    GET  /console/account/billing        plan, subscription, upgrade and manage (read)
    POST /console/account/billing/upgrade  Stripe Checkout for Startup or Growth (admin)
    POST /console/account/billing/portal   the Stripe customer portal (admin)
    GET  /console/account/quickstart     `scrumple ci init`, the GitHub Action, Guard kit

A tenant normally has one account (self-serve makes one per tenant); an operator tenant
with several picks one with `?account=` (a hidden field on the forms). An account of
another tenant answers 404, the same as one that does not exist.

Confirm pages exist so that a mail scanner that fetches every link in an email cannot
use up a single-use token; only the button (a POST with this browser's CSRF token and,
when the browser sends one, a same-origin `Origin`) does. That also stops another site
from signing a visitor into the other site's account (login CSRF).

Upgrade calls the same checkout code as `POST /v1/billing/checkout`, with the
design-partner coupon applied when the account carries the flag
(`POST /v1/accounts/{id}/billing`), and redirects the browser to Stripe.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, HTTPException, Path, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jinja2 import Environment, PackageLoader, StrictUndefined, select_autoescape
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from scruple.accounts.models import ACCOUNT_ID_PATTERN, ACCOUNT_KEY_ID_PATTERN, Account
from scruple.accounts.plans import PLAN_TABLE, Meter, PlanName, plan_spec
from scruple.accounts.service import AccountService, UnknownAccountKeyError
from scruple.api.strict import RAW_BODY
from scruple.auth import public
from scruple.auth.session import COOKIE as SESSION_COOKIE
from scruple.auth.session import EMAIL_IDP, SCOPE_PREFIX, SessionSigner
from scruple.billing.catalog import DESIGN_PARTNER_COUPON
from scruple.ci.init import starter_workflow
from scruple.console import fmt
from scruple.console.permissions import Principal, requires
from scruple.console.security import Csrf, apply_headers, read_form
from scruple.selfserve.abuse import RateLimited
from scruple.selfserve.api import TOKEN_PATTERN, client_ip
from scruple.selfserve.mail import MailError
from scruple.selfserve.service import SIGNIN_ROLES, SignupError, SignupService

if TYPE_CHECKING:
    from scruple.accounts.billing_link import BillingLink
    from scruple.billing.api import BillingService

PREFIX = "/console"
ACCOUNT = f"{PREFIX}/account"
INSTALL = 'pip install "git+https://github.com/thedhruvhegde/scruple@main#subdirectory=engine"'
MESSAGES = {
    "revoked": "Key revoked. Requests with it are refused from now on.",
    "checkout_done": "Checkout finished. The plan changes as soon as Stripe confirms it.",
    "checkout_cancelled": "Checkout cancelled. Nothing was charged.",
}
AccountQ = Annotated[str | None, Query(pattern=ACCOUNT_ID_PATTERN)]
TokenQ = Annotated[str, Query(pattern=TOKEN_PATTERN)]
MsgQ = Annotated[str | None, Query(pattern=r"^[a-z_]{1,32}$")]
KeyId = Annotated[str, Path(pattern=ACCOUNT_KEY_ID_PATTERN)]
RAW = {RAW_BODY: True}  # the handler reads and checks the form body itself


class _Form(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    csrf: str = Field(min_length=64, max_length=64)


class TokenForm(_Form):
    token: str = Field(pattern=TOKEN_PATTERN)


class SigninForm(_Form):
    email: str = Field(min_length=3, max_length=254)


class AccountForm(_Form):
    account: str = Field(pattern=ACCOUNT_ID_PATTERN)


class KeyForm(AccountForm):
    description: str = Field(default="", max_length=200, pattern=r"^[^\x00-\x1f\x7f]*$")


class UpgradeForm(AccountForm):
    plan: PlanName


def environment() -> Environment:
    env = Environment(
        loader=PackageLoader("scruple.console", "templates"),
        autoescape=select_autoescape(default=True, default_for_string=True),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters.update(fmt.FILTERS)
    return env


GUARD_SNIPPET = """\
# export SCRUMPLE_API_KEY=...   checks past the free allowance are metered to your account
from scruple.guard.kit import Guard

guard = Guard(mandate, registry=merchants, key=user_key)  # docs/guard/QUICKSTART.md
decision = guard.check(payment_request)
if decision.verdict == "allow":
    pay()
elif decision.verdict == "step_up":
    ask_the_user(decision)
else:
    log(decision.reasons)
"""


def account_router(
    accounts: AccountService,
    signups: SignupService,
    link: BillingLink,
    billing: BillingService,
    *,
    secret: bytes,
    sessions: SessionSigner | None,
) -> APIRouter:
    router = APIRouter(prefix=PREFIX, include_in_schema=False)
    csrf = Csrf(secret)
    env = environment()

    def render(
        request: Request,
        template: str,
        principal: Principal | None,
        status: int = 200,
        **ctx: Any,
    ) -> HTMLResponse:
        sid, new = Csrf.session(request)
        html = env.get_template(template).render(
            P=PREFIX,
            csrf_token=csrf.token_for(sid),
            principal=principal,
            path=request.url.path,
            demo=False,
            demo_banner="",
            **ctx,
        )
        resp = HTMLResponse(html, status_code=status)
        if new:
            Csrf.set_cookie(request, resp, sid)
        return apply_headers(resp)

    def notice(
        request: Request, status: int, title: str, detail: str, p: Principal | None = None
    ) -> HTMLResponse:
        return render(request, "selfserve_notice.html", p, status, title=title, detail=detail)

    async def form_of[F: _Form](request: Request, model: type[F]) -> F:
        """The validated form; raises `_Refused` with the status and reason."""
        try:
            raw = await read_form(request)
            csrf.verify(request, raw.get("csrf"))
        except HTTPException as exc:
            raise _Refused(exc.status_code, str(exc.detail)) from None
        try:
            return model.model_validate(raw)
        except ValidationError as exc:
            why = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            raise _Refused(422, why) from None

    def session_cookie(request: Request, resp: Response, subject: str, tenant: str) -> None:
        if sessions is None:
            return
        token = sessions.issue(subject, tenant, SIGNIN_ROLES, EMAIL_IDP)
        secure = request.url.scheme == "https" or signups.config.base_url.startswith("https://")
        resp.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=sessions.ttl_seconds,
            httponly=True,
            samesite="lax",
            secure=secure,
            path=SCOPE_PREFIX,
        )

    # --- public: signup and sign-in -------------------------------------------------

    @router.get("/signup/verify", response_class=HTMLResponse, dependencies=[public()])
    def signup_verify(request: Request, token: TokenQ) -> HTMLResponse:
        return render(request, "selfserve_confirm.html", None, kind="signup", token=token)

    @router.post("/signup/confirm", openapi_extra=RAW, dependencies=[public()])
    async def signup_confirm(request: Request) -> Response:
        try:
            form = await form_of(request, TokenForm)
            done = signups.activate(form.token)
        except _Refused as r:
            return notice(request, r.status, "Not confirmed", r.detail)
        except SignupError as e:
            return notice(request, e.status, "Not confirmed", e.detail)
        resp = render(
            request,
            "selfserve_welcome.html",
            None,
            account=done.account,
            key=done.key,
            secret=done.secret.get_secret_value(),
            signed_in=sessions is not None,
        )
        session_cookie(request, resp, done.signup.subject, done.signup.tenant)
        return resp

    @router.get("/signin", response_class=HTMLResponse, dependencies=[public()])
    def signin_page(request: Request) -> HTMLResponse:
        return render(request, "selfserve_signin.html", None, sent=False, problem=None)

    @router.post("/signin", openapi_extra=RAW, dependencies=[public()])
    async def signin_send(request: Request) -> Response:
        try:
            form = await form_of(request, SigninForm)
            signups.request_signin(form.email, ip=client_ip(request))
        except _Refused as r:
            return render(
                request, "selfserve_signin.html", None, r.status, sent=False, problem=r.detail
            )
        except SignupError as e:
            return render(
                request, "selfserve_signin.html", None, e.status, sent=False, problem=e.detail
            )
        except RateLimited as e:
            resp = render(request, "selfserve_signin.html", None, 429, sent=False, problem=str(e))
            resp.headers["Retry-After"] = str(e.retry_after)
            return resp
        except MailError:
            problem = "the email could not be sent; try again shortly"
            return render(request, "selfserve_signin.html", None, 502, sent=False, problem=problem)
        return render(request, "selfserve_signin.html", None, sent=True, problem=None)

    @router.get("/signin/verify", response_class=HTMLResponse, dependencies=[public()])
    def signin_verify(request: Request, token: TokenQ) -> HTMLResponse:
        return render(request, "selfserve_confirm.html", None, kind="signin", token=token)

    @router.post("/signin/confirm", openapi_extra=RAW, dependencies=[public()])
    async def signin_confirm(request: Request) -> Response:
        try:
            form = await form_of(request, TokenForm)
            if sessions is None:
                raise SignupError("console sign-in is not configured on this server", 503)
            who = signups.signin(form.token)
        except _Refused as r:
            return notice(request, r.status, "Not signed in", r.detail)
        except SignupError as e:
            return notice(request, e.status, "Not signed in", e.detail)
        resp = apply_headers(RedirectResponse(ACCOUNT, status_code=303))
        session_cookie(request, resp, who.subject, who.tenant)
        return resp

    @router.post("/signout", openapi_extra=RAW, dependencies=[public()])
    async def signout(request: Request) -> Response:
        try:
            await form_of(request, _Form)
        except _Refused as r:
            return notice(request, r.status, "Not signed out", r.detail)
        resp = apply_headers(RedirectResponse(f"{PREFIX}/signin", status_code=303))
        resp.delete_cookie(SESSION_COOKIE, path=SCOPE_PREFIX)
        return resp

    # --- signed in: the account -----------------------------------------------------

    def pick(principal: Principal, account: str | None) -> tuple[Account | None, list[Account]]:
        mine = accounts.list_accounts(principal.tenant)
        if account is None:
            return (mine[0] if mine else None), mine
        found = next((a for a in mine if a.account_id == account), None)
        if found is None:
            raise HTTPException(404, "not found")
        return found, mine

    def page(
        request: Request,
        template: str,
        principal: Principal,
        account: str | None,
        status: int = 200,
        **ctx: Any,
    ) -> HTMLResponse:
        acct, mine = pick(principal, account)
        if acct is None:
            return notice(
                request,
                404,
                "No account yet",
                "This tenant manages no account. Sign up for a free API key, or ask an admin "
                "to issue one (POST /v1/keys).",
                principal,
            )
        return render(request, template, principal, status, account=acct, accounts=mine, **ctx)

    def owned(principal: Principal, account_id: str) -> Account:
        acct, _ = pick(principal, account_id)
        assert acct is not None
        return acct

    async def act[F: AccountForm](
        request: Request,
        principal: Principal,
        model: type[F],
        fn: Callable[[F, Account], Response],
    ) -> Response:
        try:
            form = await form_of(request, model)
        except _Refused as r:
            return notice(request, r.status, "Refused", r.detail, principal)
        return fn(form, owned(principal, form.account))

    @router.get("/account", response_class=HTMLResponse)
    def overview(
        request: Request,
        principal: Annotated[Principal, requires("read")],
        account: AccountQ = None,
        msg: MsgQ = None,
    ) -> HTMLResponse:
        acct, _ = pick(principal, account)
        usage = accounts.usage(acct.account_id) if acct is not None else None
        spec = plan_spec(acct.plan) if acct is not None else None
        return page(
            request,
            "account.html",
            principal,
            account,
            section="account",
            tab="overview",
            usage=usage,
            spec=spec,
            meters=METER_LABELS,
            message=MESSAGES.get(msg or ""),
        )

    def keys_page(
        request: Request,
        principal: Principal,
        account: str | None,
        status: int = 200,
        **ctx: Any,
    ) -> HTMLResponse:
        acct, _ = pick(principal, account)
        keys = accounts.list_keys(principal.tenant, acct.account_id) if acct else []
        ctx.setdefault("secret", None)
        ctx.setdefault("new_key", None)
        ctx.setdefault("message", None)
        return page(
            request,
            "account_keys.html",
            principal,
            account,
            status,
            section="account",
            tab="keys",
            keys=keys,
            **ctx,
        )

    @router.get("/account/keys", response_class=HTMLResponse)
    def keys(
        request: Request,
        principal: Annotated[Principal, requires("admin")],
        account: AccountQ = None,
        msg: MsgQ = None,
    ) -> HTMLResponse:
        return keys_page(request, principal, account, message=MESSAGES.get(msg or ""))

    @router.post("/account/keys", openapi_extra=RAW)
    async def create_key(
        request: Request, principal: Annotated[Principal, requires("admin")]
    ) -> Response:
        def run(form: KeyForm, acct: Account) -> Response:
            key, _, secret = accounts.issue_key(
                acct.account_id,
                principal.name,
                tenant=principal.tenant,
                description=form.description,
            )
            # Rendered, not redirected: the secret never goes into a URL or a history entry.
            return keys_page(
                request,
                principal,
                acct.account_id,
                201,
                secret=secret.get_secret_value(),
                new_key=key,
            )

        return await act(request, principal, KeyForm, run)

    @router.post("/account/keys/{key_id}/revoke", openapi_extra=RAW)
    async def revoke_key(
        request: Request, key_id: KeyId, principal: Annotated[Principal, requires("admin")]
    ) -> Response:
        def run(_form: AccountForm, acct: Account) -> Response:
            rec = accounts.get_key(key_id)
            if rec is None or rec.account_id != acct.account_id:
                raise HTTPException(404, "not found")
            try:
                accounts.revoke_key(key_id, principal.name, principal.tenant)
            except UnknownAccountKeyError:
                raise HTTPException(404, "not found") from None
            return apply_headers(
                RedirectResponse(
                    f"{ACCOUNT}/keys?account={acct.account_id}&msg=revoked", status_code=303
                )
            )

        return await act(request, principal, AccountForm, run)

    # --- billing --------------------------------------------------------------------

    def base_url(request: Request) -> str:
        return signups.config.base_url or str(request.base_url).rstrip("/")

    from scruple.billing.api import BillingNotConfiguredError

    def billing_page(
        request: Request,
        principal: Principal,
        account: str | None,
        status: int = 200,
        problem: str | None = None,
        message: str | None = None,
    ) -> HTMLResponse:
        acct, _ = pick(principal, account)
        state = link.get(acct.account_id) if acct is not None else None
        configured = True
        try:
            billing.stripe()
        except BillingNotConfiguredError:  # shown as a note, not an error
            configured = False
        return page(
            request,
            "account_billing.html",
            principal,
            account,
            status,
            section="account",
            tab="billing",
            billing=state,
            configured=configured,
            plans=[PLAN_TABLE[PlanName.STARTUP], PLAN_TABLE[PlanName.GROWTH]],
            partner_coupon=DESIGN_PARTNER_COUPON,
            problem=problem,
            message=message,
        )

    @router.get("/account/billing", response_class=HTMLResponse)
    def billing_view(
        request: Request,
        principal: Annotated[Principal, requires("read")],
        account: AccountQ = None,
        msg: MsgQ = None,
    ) -> HTMLResponse:
        return billing_page(request, principal, account, message=MESSAGES.get(msg or ""))

    def stripe_failed(
        request: Request, principal: Principal, acct: Account, e: Exception
    ) -> Response:
        from scruple.billing.api import BillingNotConfiguredError
        from scruple.billing.checkout import CheckoutError, NoCustomerError

        if isinstance(e, BillingNotConfiguredError):
            status, why = 503, "billing is not configured on this server"
        elif isinstance(e, NoCustomerError):
            status, why = 404, "no billing customer yet: upgrade first"
        elif isinstance(e, CheckoutError | PermissionError):
            status, why = 400, str(e)
        else:
            status, why = 502, "Stripe did not answer as expected; nothing was changed"
        return billing_page(request, principal, acct.account_id, status, problem=why)

    @router.post("/account/billing/upgrade", openapi_extra=RAW)
    async def upgrade(
        request: Request, principal: Annotated[Principal, requires("admin")]
    ) -> Response:
        from scruple.billing.checkout import create_checkout
        from scruple.billing.stripe import BillingError
        from scruple.ci.plans import Plan

        def run(form: UpgradeForm, acct: Account) -> Response:
            if form.plan not in (PlanName.STARTUP, PlanName.GROWTH):
                return billing_page(
                    request, principal, acct.account_id, 422, problem="choose Startup or Growth"
                )
            back = f"{base_url(request)}{ACCOUNT}/billing?account={acct.account_id}"
            coupon = (
                DESIGN_PARTNER_COUPON.id
                if link.coupon_allowed(acct.account_id, DESIGN_PARTNER_COUPON.id)
                else None
            )
            try:
                client, prices = billing.stripe()
                r = create_checkout(
                    client,
                    prices,
                    billing.accounts,
                    account_id=acct.account_id,
                    plan=Plan(form.plan.value),
                    success_url=f"{back}&msg=checkout_done",
                    cancel_url=f"{back}&msg=checkout_cancelled",
                    coupon=coupon,
                )
            except (BillingError, PermissionError, RuntimeError) as e:
                return stripe_failed(request, principal, acct, e)
            return apply_headers(RedirectResponse(r.url, status_code=303))

        return await act(request, principal, UpgradeForm, run)

    @router.post("/account/billing/portal", openapi_extra=RAW)
    async def portal(
        request: Request, principal: Annotated[Principal, requires("admin")]
    ) -> Response:
        from scruple.billing.checkout import create_portal
        from scruple.billing.stripe import BillingError

        def run(_form: AccountForm, acct: Account) -> Response:
            back = f"{base_url(request)}{ACCOUNT}/billing?account={acct.account_id}"
            try:
                client, _ = billing.stripe()
                r = create_portal(
                    client, billing.accounts, account_id=acct.account_id, return_url=back
                )
            except (BillingError, RuntimeError) as e:
                return stripe_failed(request, principal, acct, e)
            return apply_headers(RedirectResponse(r.url, status_code=303))

        return await act(request, principal, AccountForm, run)

    # --- quickstart -----------------------------------------------------------------

    @router.get("/account/quickstart", response_class=HTMLResponse)
    def quickstart(
        request: Request,
        principal: Annotated[Principal, requires("read")],
        account: AccountQ = None,
    ) -> HTMLResponse:
        acct, _ = pick(principal, account)
        prefix = f"scr_{acct.plan.value}_" if acct is not None else "scr_free_"
        return page(
            request,
            "account_quickstart.html",
            principal,
            account,
            section="account",
            tab="quickstart",
            install=INSTALL,
            workflow=starter_workflow(),
            guard=GUARD_SNIPPET,
            key_placeholder=f"{prefix}...",
            api_url=base_url(request),
        )

    return router


METER_LABELS: dict[Meter, str] = {
    Meter.CI_CASES: "CI gate cases",
    Meter.GUARD_CHECKS: "Guard checks",
    Meter.REDTEAM_RUNS: "Red-team runs",
    Meter.AUDIT_RUNS: "Agent audits",
    Meter.RATINGS: "Agent ratings",
}


class _Refused(Exception):  # noqa: N818 - internal control flow
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


__all__ = ["GUARD_SNIPPET", "METER_LABELS", "account_router"]
