"""Self-serve: from the website to a free API key, then an upgrade, with nobody in the loop.

    POST /v1/signup -> email link -> /console/signup/verify -> account, free plan, first key
    /console/signin (email link) -> /console/account: usage, keys, billing, quickstart

See docs/SELF_SERVE.md. `install_self_serve` mounts both routers on the API app (one
call in `scruple.api.app`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

    from scruple.accounts.billing_link import BillingLink
    from scruple.accounts.service import AccountService
    from scruple.auth.authn import Authenticator
    from scruple.auth.ratelimit import RateLimitBackend
    from scruple.billing.api import BillingService
    from scruple.selfserve.config import SelfServeConfig
    from scruple.selfserve.mail import Mailer
    from scruple.selfserve.service import SignupService


def install_self_serve(
    app: FastAPI,
    accounts: AccountService,
    link: BillingLink,
    billing: BillingService,
    *,
    auth: Authenticator,
    backend: RateLimitBackend | None = None,
    config: SelfServeConfig | None = None,
    mailer: Mailer | None = None,
) -> SignupService:
    """Mount `/v1/signup*`, `/v1/signin` and the `/console` account pages. `config` and
    `mailer` default to the environment's (`SCRUPLE_SIGNUP*`, `SCRUPLE_MAIL_*`); the
    rate limits share `backend` with the API's own. Console sessions after an email link
    use `auth.sessions`; without it the key is still shown, but no one is signed in."""
    from scruple.console.security import load_secret
    from scruple.selfserve.abuse import Throttle
    from scruple.selfserve.api import signup_router
    from scruple.selfserve.config import SelfServeConfig
    from scruple.selfserve.console import account_router
    from scruple.selfserve.mail import mailer_from_env
    from scruple.selfserve.service import SignupService

    cfg = config or SelfServeConfig.from_env()
    service = SignupService(
        accounts,
        cfg,
        mailer or (mailer_from_env() if cfg.enabled else _off_mailer()),
        throttle=Throttle(backend),
    )
    app.include_router(signup_router(service))
    if cfg.allowed_origins:
        from scruple.selfserve.cors import SignupCors

        app.add_middleware(SignupCors, origins=cfg.allowed_origins)
    app.include_router(
        account_router(
            accounts, service, link, billing, secret=load_secret(), sessions=auth.sessions
        )
    )
    return service


def _off_mailer() -> Mailer:
    from scruple.selfserve.mail import LogMailer

    return LogMailer()


__all__ = ["install_self_serve"]
