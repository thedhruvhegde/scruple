"""Per-caller request limits: rate (token buckets) and request body size.

- Each authenticated caller has a bucket keyed by its credential: an API key's own
  `rate_per_minute` / `burst` when set, else the default. Anonymous requests share
  one bucket per client address.
- Refused credentials are counted per client address in a separate, small bucket.
  Once it is empty, requests that carry credentials from that address get 429
  before any key is hashed, so guessing keys (or making the server pay scrypt for
  garbage) is throttled.
- Bodies over the caller's limit (the key's `max_body_bytes`, else the default)
  get 413: at once when `Content-Length` says so, else as soon as the streamed
  body passes the limit.
- Buckets live in memory per process unless `SCRUPLE_RATE_LIMIT_BACKEND=database`,
  which shares them through the gate database (`scruple.auth.ratelimit_db`).
- Routes that check a credential of their own in the body or a header the gate does
  not read (the account-key routes `POST /v1/keys/verify` and `/v1/usage`, listed in
  `paths`) have a second, per-address bucket of their own, on top of the caller's
  usual one. An account key they refuse (401) is counted in the refused-credentials
  bucket for that address, like a refused API key, so account keys cannot be guessed
  any faster than gate keys.
- Development-only `X-Actor` principals are not rate limited (the synthetic demo
  and test suites drive them hard); their bodies are still size limited.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from scruple.auth.ratelimit import InMemoryBuckets, Limit, RateLimitBackend

if TYPE_CHECKING:
    from scruple.settings import Settings


DEFAULT = Limit(per_minute=600, burst=100)
ANONYMOUS = Limit(per_minute=120, burst=30)
AUTH_FAILURES = Limit(per_minute=30, burst=10)
ACCOUNT_KEY = Limit(per_minute=60, burst=20)
# Routes authenticated by an account key (scruple.accounts.api), not by the gate.
ACCOUNT_KEY_PATHS = ("/v1/keys/verify", "/v1/usage")


@dataclass(frozen=True)
class Limits:
    default: Limit = DEFAULT
    anonymous: Limit = ANONYMOUS
    auth_failures: Limit = AUTH_FAILURES
    max_body_bytes: int = 2 * 1024 * 1024
    backend: RateLimitBackend = field(default_factory=InMemoryBuckets)
    paths: Mapping[str, Limit] = field(default_factory=dict)

    @classmethod
    def from_settings(
        cls,
        s: Settings,
        backend: RateLimitBackend | None = None,
        *,
        storage: object | None = None,
    ) -> Limits:
        """Limits from settings. With `rate_limit_backend = "database"` the buckets are
        shared through `storage`'s database (`scruple.auth.ratelimit_db`)."""
        if backend is None and s.rate_limit_backend == "database":
            if storage is None:
                raise ValueError("rate_limit_backend 'database' needs the gate storage")
            from scruple.auth.ratelimit_db import buckets_for

            backend = buckets_for(storage)
        return cls(
            default=Limit(s.rate_limit_per_minute, s.rate_limit_burst),
            anonymous=Limit(s.rate_limit_anonymous_per_minute, s.rate_limit_anonymous_burst),
            auth_failures=Limit(
                s.rate_limit_auth_failures_per_minute, s.rate_limit_auth_failures_burst
            ),
            max_body_bytes=s.max_body_bytes,
            backend=backend or InMemoryBuckets(),
            paths=dict.fromkeys(
                ACCOUNT_KEY_PATHS,
                Limit(s.rate_limit_account_per_minute, s.rate_limit_account_burst),
            ),
        )
