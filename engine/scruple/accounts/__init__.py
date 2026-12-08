"""Accounts, API keys, plans and usage metering (docs/ACCOUNTS.md).

- `plans`: the one plan table (free, startup, growth, enterprise) that the CI gate and
  the Guard kit read their limits from;
- `service`: accounts, keys (salted scrypt hashes) and idempotent monthly metering on
  the gate database, with a `UsageSink` seam for billing;
- `api`: the `/v1/keys` and `/v1/usage` routes;
- `remote`: the client side: key verification with a 24-hour signed cache and a safe
  fallback, and fire-and-forget usage reporting.

Only `plans` is imported here: it is cheap and has no engine dependencies.
"""

from __future__ import annotations

from scruple.accounts.plans import PLAN_TABLE, Meter, PlanName, PlanSpec, plan_spec

__all__ = ["PLAN_TABLE", "Meter", "PlanName", "PlanSpec", "plan_spec"]
