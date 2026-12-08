"""Self-serve signup settings, read from the environment (docs/SELF_SERVE.md).

    SCRUPLE_SIGNUP                      on | off (default off: the routes answer 503)
    SCRUPLE_SIGNUP_BASE_URL             the public base URL links in emails point at
                                        (required when on; https, or http on localhost)
    SCRUPLE_SIGNUP_TERMS_VERSION        the terms version a signup must accept
    SCRUPLE_SIGNUP_VERIFY_TTL_MINUTES   verification link lifetime (default 1440)
    SCRUPLE_SIGNUP_SIGNIN_TTL_MINUTES   sign-in link lifetime (default 15)
    SCRUPLE_SIGNUP_IP_PER_HOUR          signups per client address per hour (default 5)
    SCRUPLE_SIGNUP_DOMAIN_PER_HOUR      signups per email domain per hour (default 20)
    SCRUPLE_SIGNUP_EMAIL_PER_HOUR       emails sent to one address per hour (default 3)
    SCRUPLE_SIGNUP_BLOCKED_DOMAINS      extra domains to refuse, comma-separated
    SCRUPLE_SIGNUP_ALLOWED_ORIGINS      origins whose pages may post the signup form
                                        (CORS, e.g. https://www.scrumple.org)

The email backend is configured separately (`scruple.selfserve.mail`). Console sessions
after an email link are signed with `SCRUPLE_CONSOLE_SECRET` (at least 32 characters);
without it signup still works and shows the key, but the console cannot sign anyone in.

Links are built from `SCRUPLE_SIGNUP_BASE_URL`, never from the request's Host header:
a forged Host would otherwise put a link to another site, with a live token, into a
real user's inbox.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

ENABLED_ENV = "SCRUPLE_SIGNUP"
BASE_URL_ENV = "SCRUPLE_SIGNUP_BASE_URL"
TERMS_ENV = "SCRUPLE_SIGNUP_TERMS_VERSION"
CONSOLE_SECRET_ENV = "SCRUPLE_CONSOLE_SECRET"  # noqa: S105 - the variable's name, not a secret
DEFAULT_TERMS_VERSION = "2026-12-03"
_LOCAL = frozenset({"localhost", "127.0.0.1", "::1"})


class SelfServeConfigError(ValueError):
    pass


def _truthy(v: str | None) -> bool:
    return (v or "").strip().lower() in {"1", "true", "yes", "on"}


def _int(env: Mapping[str, str], name: str, default: int, lo: int, hi: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        v = int(raw)
    except ValueError:
        raise SelfServeConfigError(f"{name} must be a whole number") from None
    if not lo <= v <= hi:
        raise SelfServeConfigError(f"{name} must be between {lo} and {hi}")
    return v


def check_base_url(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host or parts.username or parts.password or parts.query or parts.fragment:
        raise SelfServeConfigError(f"{BASE_URL_ENV} must be a plain URL with a host")
    if parts.scheme == "https" or (parts.scheme == "http" and host in _LOCAL):
        return url.rstrip("/")
    raise SelfServeConfigError(f"{BASE_URL_ENV} must be https (http only for localhost)")


@dataclass(frozen=True)
class SelfServeConfig:
    enabled: bool = False
    base_url: str = ""
    terms_version: str = DEFAULT_TERMS_VERSION
    verify_ttl_minutes: int = 24 * 60
    signin_ttl_minutes: int = 15
    ip_per_hour: int = 5
    domain_per_hour: int = 20
    email_per_hour: int = 3
    blocked_domains: frozenset[str] = field(default_factory=frozenset)
    allowed_origins: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if self.enabled and not self.base_url:
            raise SelfServeConfigError(f"{ENABLED_ENV}=on needs {BASE_URL_ENV}")
        if self.base_url:
            object.__setattr__(self, "base_url", check_base_url(self.base_url))

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> SelfServeConfig:
        e = os.environ if env is None else env
        blocked = frozenset(
            d.strip().lower().lstrip("@")
            for d in e.get("SCRUPLE_SIGNUP_BLOCKED_DOMAINS", "").split(",")
            if d.strip()
        )
        return cls(
            enabled=_truthy(e.get(ENABLED_ENV)),
            base_url=e.get(BASE_URL_ENV, "").strip(),
            terms_version=e.get(TERMS_ENV, "").strip() or DEFAULT_TERMS_VERSION,
            verify_ttl_minutes=_int(
                e, "SCRUPLE_SIGNUP_VERIFY_TTL_MINUTES", 24 * 60, 5, 7 * 24 * 60
            ),
            signin_ttl_minutes=_int(e, "SCRUPLE_SIGNUP_SIGNIN_TTL_MINUTES", 15, 1, 24 * 60),
            ip_per_hour=_int(e, "SCRUPLE_SIGNUP_IP_PER_HOUR", 5, 1, 3_600),
            domain_per_hour=_int(e, "SCRUPLE_SIGNUP_DOMAIN_PER_HOUR", 20, 1, 3_600),
            email_per_hour=_int(e, "SCRUPLE_SIGNUP_EMAIL_PER_HOUR", 3, 1, 3_600),
            blocked_domains=blocked,
            allowed_origins=frozenset(
                o.strip().rstrip("/")
                for o in e.get("SCRUPLE_SIGNUP_ALLOWED_ORIGINS", "").split(",")
                if o.strip()
            ),
        )


def console_session_secret(env: Mapping[str, str] | None = None) -> bytes | None:
    """The console secret when self-serve signup is on and the secret is usable: what
    signs console sessions after an email link. None otherwise."""
    e = os.environ if env is None else env
    if not _truthy(e.get(ENABLED_ENV)):
        return None
    raw = e.get(CONSOLE_SECRET_ENV, "")
    return raw.encode() if len(raw) >= 32 else None


__all__ = [
    "BASE_URL_ENV",
    "DEFAULT_TERMS_VERSION",
    "ENABLED_ENV",
    "TERMS_ENV",
    "SelfServeConfig",
    "SelfServeConfigError",
    "check_base_url",
    "console_session_secret",
]
