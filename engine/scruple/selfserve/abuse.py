"""Abuse controls for self-serve signup: address checks, disposable domains, rate limits.

- An address is checked for shape only (`local@domain.tld`, at most 254 characters, no
  spaces or line breaks) and lower-cased. Whether it can receive mail is
  proved by the verification link, not here.
- A small built-in list of disposable-mail domains is refused, subdomains included,
  plus any listed in `SCRUPLE_SIGNUP_BLOCKED_DOMAINS`. The list is deliberately short:
  it stops the casual case; the per-domain rate limit and email verification do the rest.
- Rate limits are token buckets on the API's own backend (in memory, or shared through
  the database with `SCRUPLE_RATE_LIMIT_BACKEND=database`), keyed by client address, by
  email domain and by address. "N per hour" is a bucket that refills one token a minute
  and charges 60/N tokens per request, so a burst of N is allowed and then one every
  60/N minutes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from scruple.auth.ratelimit import InMemoryBuckets, Limit, RateLimitBackend

MAX_EMAIL = 254
_EMAIL = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@"
    r"(?=.{4,253}$)([A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}"
)

DISPOSABLE_DOMAINS: Final = frozenset(
    {
        "10minutemail.com",
        "20minutemail.com",
        "33mail.com",
        "burnermail.io",
        "discard.email",
        "dispostable.com",
        "emailondeck.com",
        "fakeinbox.com",
        "getairmail.com",
        "getnada.com",
        "guerrillamail.com",
        "guerrillamail.net",
        "guerrillamailblock.com",
        "harakirimail.com",
        "mailcatch.com",
        "maildrop.cc",
        "mailinator.com",
        "mailnesia.com",
        "mintemail.com",
        "mohmal.com",
        "moakt.com",
        "mytemp.email",
        "sharklasers.com",
        "spamgourmet.com",
        "temp-mail.org",
        "tempail.com",
        "tempmail.dev",
        "tempmailo.com",
        "tempr.email",
        "throwawaymail.com",
        "trashmail.com",
        "yopmail.com",
    }
)


class AddressError(ValueError):
    pass


def normalize_email(raw: str) -> tuple[str, str]:
    """(address, domain): trimmed and lower-cased (one account per mailbox, whatever the
    case typed); `AddressError` if malformed."""
    email = raw.strip()
    if len(email) > MAX_EMAIL or not _EMAIL.fullmatch(email):
        raise AddressError("enter a valid email address")
    email = email.lower()
    return email, email.rpartition("@")[2]


def is_blocked(domain: str, extra: frozenset[str] = frozenset()) -> bool:
    """Whether `domain` (or a parent of it) is a disposable or blocked domain."""
    parts = domain.lower().split(".")
    candidates = {".".join(parts[i:]) for i in range(len(parts) - 1)}
    return bool(candidates & (DISPOSABLE_DOMAINS | extra))


@dataclass(frozen=True)
class RateLimited(Exception):  # noqa: N818 - reads as a state, like `Taken`
    what: str
    retry_after: int

    def __str__(self) -> str:
        return f"too many {self.what}; try again in {self.retry_after} seconds"


_HOURLY = Limit(per_minute=1, burst=60)


class Throttle:
    """`n per hour` limits over a `RateLimitBackend`."""

    def __init__(self, backend: RateLimitBackend | None = None) -> None:
        self.backend: RateLimitBackend = backend or InMemoryBuckets()

    def take(self, key: str, per_hour: int, what: str) -> None:
        got = self.backend.take(f"selfserve:{key}", _HOURLY, cost=60.0 / per_hour)
        if not got.allowed:
            raise RateLimited(what, got.retry_after)


__all__ = [
    "DISPOSABLE_DOMAINS",
    "AddressError",
    "RateLimited",
    "Throttle",
    "is_blocked",
    "normalize_email",
]
