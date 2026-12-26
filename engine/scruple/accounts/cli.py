"""Command line for account keys and usage, against the Scrumple API.

    scrumple keys create --api --account acme --plan growth   # admin; prints the key once
    scrumple keys list --api [--account acme]                 # admin; never the secrets
    scrumple keys revoke --api scr_growth_0123456789abcdef    # admin
    scrumple keys partner --api acme [--off]                  # admin; design-partner coupon
    scrumple usage [--month 2026-12]                          # the configured key's usage
    scrumple usage --statement [--month 2026-12]              # ... priced from the catalogue

`--api-url` is the API's base URL (default `$SCRUMPLE_API_URL`, else
https://api.scrumple.org). Key management authenticates with a gate API key that
holds `admin` (`$SCRUMPLE_ADMIN_KEY`, or `--admin-key`). `scrumple usage` uses the
account key in `$SCRUMPLE_API_KEY`. Without `--api`, `scrumple keys` manages the gate
API's own keys in the local database, as before (`scruple.auth.cli`).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from scruple.accounts.plans import PlanName

ADMIN_KEY_ENV = "SCRUMPLE_ADMIN_KEY"


def _plan(plan: PlanName) -> str:
    return "no subscription" if plan is PlanName.FREE else f"{plan.value} plan"


def _client(base_url: str, api_key: str | None) -> Any:
    from scruple.client import Client

    return Client(base_url, api_key=api_key, timeout=10.0)


def _base(args: argparse.Namespace) -> str:
    from scruple.accounts.remote import api_url

    given = getattr(args, "api_url", None)
    return given.rstrip("/") if given else api_url()


def _admin(args: argparse.Namespace) -> Any:
    key = getattr(args, "admin_key", None) or os.environ.get(ADMIN_KEY_ENV)
    if not key:
        raise ValueError(f"key management needs an admin key: set {ADMIN_KEY_ENV} or --admin-key")
    return _client(_base(args), key)


def _fail(exc: Exception) -> int:
    print(f"error: {exc}", file=sys.stderr)
    return 2


def cmd_keys_create(args: argparse.Namespace) -> int:
    from scruple.client import ScrupleError

    if not args.account:
        return _fail(ValueError("--api needs --account"))
    try:
        with _admin(args) as c:
            out = c.create_account_key(
                args.account, plan=args.plan, name=args.name, description=args.description
            )
    except ScrupleError as exc:
        return _fail(exc)
    if args.json:
        print(json.dumps(out.model_dump(mode="json"), sort_keys=True))
        return 0
    print(out.secret)
    print(
        f"created {out.key.key_id} for account {out.account.account_id} "
        f"({_plan(out.account.plan)}). This is the only time the key is shown; "
        "store it in a secret manager.",
        file=sys.stderr,
    )
    return 0


def cmd_keys_list(args: argparse.Namespace) -> int:
    from scruple.client import ScrupleError

    try:
        with _admin(args) as c:
            keys = c.account_keys(getattr(args, "account", None))
    except ScrupleError as exc:
        return _fail(exc)
    if args.json:
        print(json.dumps([k.model_dump(mode="json") for k in keys], sort_keys=True))
        return 0
    for k in keys:
        state = "revoked" if k.revoked_at else "active"
        used = k.last_used_at.isoformat() if k.last_used_at else "never"
        print(f"{k.key_id}  {state:7}  {k.account_id}  last used {used}")
    return 0


def cmd_keys_revoke(args: argparse.Namespace) -> int:
    from scruple.client import ScrupleError

    try:
        with _admin(args) as c:
            k = c.revoke_account_key(args.key_id)
    except ScrupleError as exc:
        return _fail(exc)
    print(f"revoked {k.key_id} ({k.account_id}) at {k.revoked_at}")
    return 0


def cmd_keys_partner(args: argparse.Namespace) -> int:
    """`scrumple keys partner --api ACCOUNT [--off]`: the design-partner flag (admin)."""
    from scruple.client import ScrupleError

    if not args.api:
        return _fail(ValueError("keys partner manages accounts on the Scrumple API: add --api"))
    try:
        with _admin(args) as c:
            b = c.set_design_partner(args.account_id, not args.off)
    except ScrupleError as exc:
        return _fail(exc)
    if args.json:
        print(json.dumps(b.model_dump(mode="json"), sort_keys=True))
        return 0
    state = "is a design partner" if b.design_partner else "is not a design partner"
    print(f"account {b.account_id} ({_plan(b.plan)}) {state}")
    return 0


def cmd_usage(args: argparse.Namespace) -> int:
    """`scrumple usage`: this month's usage for `$SCRUMPLE_API_KEY`'s account."""
    from scruple.accounts.keys import parse_account_key
    from scruple.accounts.remote import API_KEY_ENV
    from scruple.client import ScrupleError

    key = os.environ.get(API_KEY_ENV, "").strip()
    if not key or parse_account_key(key) is None:
        # Also what bare `scrumple usage` says with no key: nothing is sent anywhere.
        return _fail(
            ValueError(
                f"an account key is required: set {API_KEY_ENV} to scr_<plan>_..., "
                "or use `scrumple usage sync|report` for the gate's own metering"
            )
        )
    if getattr(args, "statement", False):
        return _statement(args, key)
    try:
        with _client(_base(args), None) as c:
            rep = c.account_usage(key, args.month)
    except ScrupleError as exc:
        return _fail(exc)
    if args.json:
        print(json.dumps(rep.model_dump(mode="json"), sort_keys=True))
        return 0
    print(f"usage for account {rep.account_id} ({_plan(rep.plan)}), {rep.month} (UTC)")
    for u in rep.meters:
        inc = "unlimited" if u.included is None else f"{u.included:,}"
        left = "" if u.remaining is None else f", {u.remaining:,} left"
        over = f", {u.over:,} metered past the allowance" if u.over else ""
        print(f"  {u.meter.value:13} {u.used:>12,} of {inc}{left}{over}")
    return 0


def _statement(args: argparse.Namespace, key: str) -> int:
    """`scrumple usage --statement`: the month's usage priced from the billing catalogue."""
    from scruple.client import ScrupleError

    try:
        with _client(_base(args), None) as c:
            st = c.usage_statement(key, args.month)
    except ScrupleError as exc:
        return _fail(exc)
    if args.json:
        print(json.dumps(st.model_dump(mode="json"), sort_keys=True))
        return 0

    def usd(v: object) -> str:
        return "by agreement" if v is None else f"${v:,}"

    print(f"statement for account {st.account_id} ({_plan(st.plan)}), {st.month} (UTC)")
    print(f"  {'plan fee':13} {usd(st.base_fee_usd):>16}")
    for x in st.lines:
        inc = "unlimited" if x.included is None else f"{x.included:,}"
        price = usd(x.estimate_usd) if x.priced else "-"
        over = f", {x.overage:,} over" if x.overage else ""
        print(f"  {x.meter.value:13} {price:>16}   {x.quantity:,} of {inc}{over}; {x.pricing}")
    print(f"  {'total':13} {usd(st.total_estimate_usd):>16}")
    print(st.note)
    return 0


def add_api_flags(p: argparse.ArgumentParser) -> None:
    """`--api [URL]` and `--admin-key` on a `scrumple keys` subcommand."""
    p.add_argument(
        "--api",
        action="store_true",
        help="manage account keys on the Scrumple API instead of gate keys in the local database",
    )
    p.add_argument(
        "--api-url", default=None, help="default: $SCRUMPLE_API_URL, else https://api.scrumple.org"
    )
    p.add_argument("--admin-key", default=None, help=f"admin gate key (default ${ADMIN_KEY_ENV})")


def add_usage_flags(p: argparse.ArgumentParser) -> None:
    """Flags for bare `scrumple usage` (the configured account key's usage)."""
    p.add_argument("--month", default=None, help="YYYY-MM (default: this month, UTC)")
    p.add_argument(
        "--statement",
        action="store_true",
        help="price the month's usage from the billing catalogue (an estimate)",
    )
    p.add_argument("--api-url", default=None, help="default: $SCRUMPLE_API_URL")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_usage)


__all__ = [
    "ADMIN_KEY_ENV",
    "add_api_flags",
    "add_usage_flags",
    "cmd_keys_create",
    "cmd_keys_list",
    "cmd_keys_partner",
    "cmd_keys_revoke",
    "cmd_usage",
]
