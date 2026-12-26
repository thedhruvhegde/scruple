"""Self-serve signup: a team goes from an email address to an API key.
The account starts with no subscription; the release gate runs once it has a paid plan.

    svc = SignupService(accounts, config, mailer)
    svc.signup("ana@acme.dev", "Acme", "2026-12-03", ip="203.0.113.7")   # emails a link
    done = svc.activate(token_from_the_link)          # tenant + account + first key
    done.secret                                       # the key, returned this once
    svc.request_signin("ana@acme.dev", ip=...)        # emails a console sign-in link
    who = svc.signin(token_from_that_link)            # -> subject and tenant for a session

Signup reserves a tenant id and an account id (a slug of the organisation name plus a
random suffix) and emails a verification link. Nothing is created in the tenant or
account tables until the link is used: a signup nobody verifies leaves one `signups` row
and nothing in the append-only account history. Verification, in one transaction,
records the tenant (`TenantDirectory.create`), creates the account with no subscription and
issues its first key (`AccountService.issue_key`), each audited in the new tenant's own
chain with the signer's address as the actor.

Tokens: 32 random bytes, URL-safe, sent only by email. Only their SHA-256 is stored
(a token has 256 bits of entropy, so a fast hash is enough; scrypt is for low-entropy
secrets). A token is single-use (`used_at` is set in the same transaction that acts on
it, under a row lock on PostgreSQL) and expires (`verify`: a day by default, `signin`:
15 minutes).

Enumeration: `signup` and `request_signin` answer the same whether or not the address
is known. An address that already has an account gets a sign-in link instead of a
second account; a sign-in request for an unknown address sends nothing.
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import SecretStr

from scruple.accounts.models import Account, AccountKey
from scruple.accounts.plans import PlanName
from scruple.accounts.service import AccountService
from scruple.registry.models import ACTOR_PATTERN
from scruple.selfserve.abuse import AddressError, Throttle, is_blocked, normalize_email
from scruple.selfserve.config import SelfServeConfig
from scruple.selfserve.mail import Email, Mailer
from scruple.storage import signups as tables
from scruple.storage.lazy import Dialect, connection_of, ensure_tables, table_exists
from scruple.storage.sql import Connection, Row
from scruple.tenancy.directory import TenantDirectory

LOG = logging.getLogger("scruple.selfserve")
Purpose = Literal["verify", "signin"]
EVENT_SIGNUP_VERIFIED = "selfserve.signup_verified"
SIGNIN_ROLES = ("risk_admin",)  # the owner of a self-serve tenant manages its keys and billing
MAX_ORG = 120
_SLUG = re.compile(r"[^a-z0-9]+")


class SignupError(ValueError):
    """A request refused with a message the caller may see. `status` is the HTTP code."""

    def __init__(self, detail: str, status: int = 400) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status = status


class SignupDisabledError(SignupError):
    def __init__(self) -> None:
        super().__init__("self-serve signup is not enabled on this server", 503)


class InvalidTokenError(SignupError):
    """Unknown, used, expired or the wrong kind. One message for every case."""

    def __init__(self) -> None:
        super().__init__("this link is invalid, expired or already used", 400)


def _ts(d: datetime) -> str:
    return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _at(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def slug(org: str) -> str:
    s = _SLUG.sub("-", org.lower()).strip("-")[:40].strip("-")
    return s if len(s) >= 2 else "team"


def subject_for(email: str, account_id: str) -> str:
    """The audit actor and console subject: the address when it is a valid actor name,
    else a fixed name for the account's owner."""
    return email if re.match(ACTOR_PATTERN, email) else f"owner@{account_id}"


@dataclass(frozen=True)
class Signup:
    signup_id: str
    email: str
    email_domain: str
    org_name: str
    terms_version: str
    tenant: str
    account_id: str
    created_at: datetime
    verified_at: datetime | None

    @property
    def subject(self) -> str:
        return subject_for(self.email, self.account_id)


def _signup(r: Row) -> Signup:
    return Signup(
        signup_id=r["signup_id"],
        email=r["email"],
        email_domain=r["email_domain"],
        org_name=r["org_name"],
        terms_version=r["terms_version"],
        tenant=r["tenant_id"],
        account_id=r["account_id"],
        created_at=_at(r["created_at"]),
        verified_at=None if r["verified_at"] is None else _at(r["verified_at"]),
    )


@dataclass(frozen=True)
class Activated:
    """A verified signup: its new account, its first key and the key itself (once)."""

    signup: Signup
    account: Account
    key: AccountKey
    secret: SecretStr


@dataclass(frozen=True)
class SignedIn:
    subject: str
    tenant: str
    account_id: str


class SignupService:
    def __init__(
        self,
        accounts: AccountService,
        config: SelfServeConfig,
        mailer: Mailer,
        *,
        throttle: Throttle | None = None,
    ) -> None:
        self.accounts = accounts
        self.config = config
        self.mailer = mailer
        self.throttle = throttle or Throttle()
        self._conn: Connection
        self._dialect: Dialect
        self._conn, self._dialect = connection_of(accounts.storage)
        self._directory = TenantDirectory(accounts.storage, accounts.clock)

    # --- storage --------------------------------------------------------------------

    def _ensure(self) -> None:
        ensure_tables(self._conn, tables.statements(self._dialect), self._dialect)

    def _exists(self) -> bool:
        return table_exists(self._conn, self._dialect, tables.SIGNUPS)

    def _by_email(self, email: str) -> list[Signup]:
        if not self._exists():
            return []
        rows = self._conn.query(
            "SELECT * FROM signups WHERE email=? ORDER BY created_at, signup_id", (email,)
        )
        return [_signup(r) for r in rows]

    def get(self, signup_id: str) -> Signup | None:
        if not self._exists():
            return None
        rows = self._conn.query("SELECT * FROM signups WHERE signup_id=?", (signup_id,))
        return _signup(rows[0]) if rows else None

    def for_account(self, account_id: str) -> Signup | None:
        """The verified signup that created `account_id`, if it came from self-serve."""
        if not self._exists():
            return None
        rows = self._conn.query(
            "SELECT * FROM signups WHERE account_id=? AND verified_at IS NOT NULL",
            (account_id,),
        )
        return _signup(rows[0]) if rows else None

    def _id_taken(self, ident: str) -> bool:
        if self.accounts.get_account(ident) is not None or self._directory.exists(ident):
            return True
        if not self._exists():
            return False
        rows = self._conn.query(
            "SELECT 1 FROM signups WHERE account_id=? OR tenant_id=?", (ident, ident)
        )
        return bool(rows)

    def _new_id(self, org: str) -> str:
        base = slug(org)
        for _ in range(20):
            ident = f"{base}-{secrets.token_hex(3)}"
            if not self._id_taken(ident):
                return ident
        raise SignupError("could not reserve an account id; try again", 503)  # pragma: no cover

    def _token(self, signup_id: str, purpose: Purpose) -> str:
        now = self.accounts.now()
        minutes = (
            self.config.verify_ttl_minutes
            if purpose == "verify"
            else self.config.signin_ttl_minutes
        )
        token = secrets.token_urlsafe(32)
        self._conn.execute(
            "INSERT INTO signup_tokens (token_hash, signup_id, purpose, created_at, expires_at) "
            "VALUES (?,?,?,?,?)",
            (
                token_hash(token),
                signup_id,
                purpose,
                _ts(now),
                _ts(now + timedelta(minutes=minutes)),
            ),
        )
        return token

    def _use(self, token: str, purpose: Purpose) -> Signup:
        """Mark the token used and return its signup (inside the caller's transaction)."""
        if not self._exists() or not (20 <= len(token) <= 128):
            raise InvalidTokenError
        sql = "SELECT * FROM signup_tokens WHERE token_hash=?"
        if self._dialect == "postgres":
            sql += " FOR UPDATE"
        rows = self._conn.query(sql, (token_hash(token),))
        if not rows:
            raise InvalidTokenError
        r = rows[0]
        now = self.accounts.now()
        if r["purpose"] != purpose or r["used_at"] is not None or _at(r["expires_at"]) <= now:
            raise InvalidTokenError
        self._conn.execute(
            "UPDATE signup_tokens SET used_at=? WHERE token_hash=?", (_ts(now), r["token_hash"])
        )
        found = self.get(r["signup_id"])
        assert found is not None  # the foreign key
        return found

    # --- links and mail -------------------------------------------------------------

    def link(self, path: str, token: str) -> str:
        return f"{self.config.base_url}{path}?token={token}"

    def _send_verify(self, s: Signup, token: str) -> None:
        url = self.link("/console/signup/verify", token)
        hours = self.config.verify_ttl_minutes // 60
        self.mailer.send(
            Email(
                to=s.email,
                subject="Confirm your Scrumple account",
                text=(
                    f"Someone (hopefully you) asked for a Scrumple account for "
                    f"{s.org_name}.\n\nConfirm your address and get your API key:\n{url}\n\n"
                    f"The link works once and expires in {hours or 1} hour(s). If you did "
                    "not ask for this, ignore this email; nothing is created until the link "
                    "is used.\n"
                ),
            )
        )

    def _send_signin(self, s: Signup, token: str, *, again: bool = False) -> None:
        url = self.link("/console/signin/verify", token)
        lead = (
            "You (or someone using your address) tried to sign up again. You already have a "
            f"Scrumple account for {s.org_name}; sign in here instead"
            if again
            else f"Sign in to the Scrumple console for {s.org_name}"
        )
        self.mailer.send(
            Email(
                to=s.email,
                subject="Your Scrumple sign-in link",
                text=(
                    f"{lead}:\n{url}\n\nThe link works once and expires in "
                    f"{self.config.signin_ttl_minutes} minutes. If you did not ask for it, "
                    "ignore this email.\n"
                ),
            )
        )

    # --- signup ---------------------------------------------------------------------

    def _check_enabled(self) -> None:
        if not self.config.enabled:
            raise SignupDisabledError

    def _address(self, raw: str) -> tuple[str, str]:
        try:
            email, domain = normalize_email(raw)
        except AddressError as e:
            raise SignupError(str(e), 400) from None
        if is_blocked(domain, self.config.blocked_domains):
            raise SignupError("use a work email address (disposable domains are refused)", 400)
        return email, domain

    def signup(self, email: str, org_name: str, terms_version: str, *, ip: str) -> None:
        """Email a verification link (or, for a known address, a sign-in link). Raises
        `SignupError` (bad input, disabled), `RateLimited` or `MailError`."""
        self._check_enabled()
        org = " ".join(org_name.split())
        if not 2 <= len(org) <= MAX_ORG or any(not c.isprintable() for c in org):
            raise SignupError(f"the organisation name needs 2 to {MAX_ORG} characters", 400)
        if terms_version != self.config.terms_version:
            raise SignupError(
                f"accept the current terms (version {self.config.terms_version}) to sign up", 400
            )
        addr, domain = self._address(email)
        self.throttle.take(f"signup-ip:{ip}", self.config.ip_per_hour, "signups from this address")
        self.throttle.take(
            f"signup-domain:{domain}", self.config.domain_per_hour, "signups for this email domain"
        )
        self.throttle.take(f"mail:{addr.lower()}", self.config.email_per_hour, "emails")
        self._ensure()
        known = self._by_email(addr)
        verified = next((s for s in known if s.verified_at is not None), None)
        with self._conn.transaction():
            if verified is not None:
                token, target, again = self._token(verified.signup_id, "signin"), verified, True
            else:
                pending = known[-1] if known else None
                if pending is None:
                    ident = self._new_id(org)
                    pending = Signup(
                        signup_id=f"su-{secrets.token_hex(8)}",
                        email=addr,
                        email_domain=domain,
                        org_name=org,
                        terms_version=terms_version,
                        tenant=ident,
                        account_id=ident,
                        created_at=self.accounts.now(),
                        verified_at=None,
                    )
                    self._conn.execute(
                        "INSERT INTO signups (signup_id, email, email_domain, org_name, "
                        "terms_version, tenant_id, account_id, created_at) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (
                            pending.signup_id,
                            addr,
                            domain,
                            org,
                            terms_version,
                            pending.tenant,
                            pending.account_id,
                            _ts(pending.created_at),
                        ),
                    )
                token, target, again = self._token(pending.signup_id, "verify"), pending, False
        if again:
            self._send_signin(target, token, again=True)
        else:
            self._send_verify(target, token)

    def activate(self, token: str) -> Activated:
        """Use a verification token: create the tenant, the account and its first
        key. `InvalidTokenError` for anything but an unused, unexpired verify token."""
        self._check_enabled()
        with self._conn.transaction():
            s = self._use(token, "verify")
            if s.verified_at is not None:
                raise InvalidTokenError  # another link for this signup was used first
            if any(o.verified_at is not None for o in self._by_email(s.email)):
                raise InvalidTokenError
            actor = s.subject
            rec = self._directory.get(s.tenant)
            if rec.status == "offboarded" or rec.explicit:
                raise SignupError("this signup can no longer be completed", 409)
            self._directory.create(s.tenant, actor)
            key, account, secret = self.accounts.issue_key(
                s.account_id,
                actor,
                tenant=s.tenant,
                plan=PlanName.FREE,
                name=s.org_name,
                description="first key (self-serve signup)",
            )
            now = self.accounts.now()
            self._conn.execute(
                "UPDATE signups SET verified_at=? WHERE signup_id=?", (_ts(now), s.signup_id)
            )
            from scruple.audit.log import AuditLog

            AuditLog(self.accounts.storage.for_tenant(s.tenant), self.accounts.clock).append(
                EVENT_SIGNUP_VERIFIED,
                actor,
                {
                    "signup_id": s.signup_id,
                    "account_id": s.account_id,
                    "terms_version": s.terms_version,
                    "email_domain": s.email_domain,
                },
            )
        done = self.get(s.signup_id)
        assert done is not None
        LOG.info("self-serve signup %s verified: account %s", s.signup_id, s.account_id)
        return Activated(done, account, key, secret)

    # --- sign-in --------------------------------------------------------------------

    def request_signin(self, email: str, *, ip: str) -> None:
        """Email a sign-in link if the address has a verified account; else nothing.
        Answers the same either way."""
        self._check_enabled()
        try:
            addr, _ = normalize_email(email)
        except AddressError as e:
            raise SignupError(str(e), 400) from None
        self.throttle.take(f"signin-ip:{ip}", self.config.ip_per_hour * 4, "sign-in requests")
        self.throttle.take(f"mail:{addr.lower()}", self.config.email_per_hour, "emails")
        verified = next((s for s in self._by_email(addr) if s.verified_at is not None), None)
        if verified is None:
            return
        with self._conn.transaction():
            token = self._token(verified.signup_id, "signin")
        self._send_signin(verified, token)

    def signin(self, token: str) -> SignedIn:
        self._check_enabled()
        with self._conn.transaction():
            s = self._use(token, "signin")
        if s.verified_at is None or self._directory.is_offboarded(s.tenant):
            raise InvalidTokenError
        return SignedIn(subject=s.subject, tenant=s.tenant, account_id=s.account_id)


__all__ = [
    "EVENT_SIGNUP_VERIFIED",
    "SIGNIN_ROLES",
    "Activated",
    "InvalidTokenError",
    "SignedIn",
    "Signup",
    "SignupDisabledError",
    "SignupError",
    "SignupService",
    "slug",
    "subject_for",
    "token_hash",
]
