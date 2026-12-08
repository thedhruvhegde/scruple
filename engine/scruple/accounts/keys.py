"""Account key format: `scr_<plan>_<16 hex>_<43 url-safe chars>`.

`scr_<plan>_<16 hex>` is the key id: public, the lookup prefix, safe to log and show.
`<plan>` is the account's plan when the key was issued, for people reading a config;
the service's record of the account is what counts. The rest is 256 bits from
`secrets`, shown once and stored only as a salted scrypt hash
(`scruple.auth.keys.hash_secret`), compared in constant time.

The gate API's own keys (`scr_<16 hex>_<43>`, `scruple.auth.keys`) have no plan part,
so the two kinds cannot be mistaken for each other.
"""

from __future__ import annotations

import re
import secrets
from typing import Final

from scruple.accounts.plans import PlanName

ACCOUNT_KEY_RE: Final = re.compile(
    r"^(scr_(free|startup|growth|enterprise)_[0-9a-f]{16})_([A-Za-z0-9_-]{43})$"
)


def new_account_key(plan: PlanName) -> tuple[str, str, str]:
    """(key id, secret, full key)."""
    key_id = f"scr_{plan.value}_{secrets.token_hex(8)}"
    secret = secrets.token_urlsafe(32)
    return key_id, secret, f"{key_id}_{secret}"


def parse_account_key(token: str) -> tuple[str, PlanName, str] | None:
    """(key id, plan at issue, secret), or None if `token` is not an account key."""
    m = ACCOUNT_KEY_RE.match(token)
    return (m.group(1), PlanName(m.group(2)), m.group(3)) if m else None


__all__ = ["ACCOUNT_KEY_RE", "new_account_key", "parse_account_key"]
