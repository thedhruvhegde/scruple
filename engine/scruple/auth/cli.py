"""`scruple keys create|list|revoke`: manage API keys from the command line.

With `--api`, the same commands manage account keys on the Scrumple API instead
(`scruple.accounts.cli`).

The command line runs as the local admin principal (`scruple.auth.local_admin`):
whoever can run it can already open the database. A new key is printed once, on
stdout, and never again; only its scrypt hash is stored.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from typing import Any

from scruple.accounts import cli as accounts_cli
from scruple.auth.models import DEFAULT_TENANT, Permission, local_admin
from scruple.auth.rbac import Role


def _service(args: argparse.Namespace) -> Any:
    from scruple.auth.config import key_service
    from scruple.settings import load_settings
    from scruple.storage import open_storage

    settings = load_settings()
    storage = open_storage(args.db or settings.database_dsn())
    return key_service(settings, storage), storage


def cmd_create(args: argparse.Namespace) -> int:
    from scruple.clock import SystemClock

    if args.api:
        return accounts_cli.cmd_keys_create(args)
    if not args.subject:
        print("error: --subject is required (or --api for an account key)", file=sys.stderr)
        return 2
    svc, storage = _service(args)
    admin = local_admin(args.tenant)
    expires = SystemClock().now() + timedelta(days=args.expires_days) if args.expires_days else None
    try:
        rec, token = svc.create(
            args.subject,
            [Permission(s) for s in args.scope or ()],
            admin.subject,
            tenant=args.tenant,
            roles=args.role or (),
            description=args.description,
            expires_at=expires,
        )
    finally:
        storage.close()
    if args.json:
        print(json.dumps({**rec.public(), "api_key": token.get_secret_value()}, sort_keys=True))
    else:
        print(token.get_secret_value())
        print(
            f"created {rec.key_id} for {rec.subject} in tenant {rec.tenant}. "
            "This is the only time the key is shown; store it in a secret manager.",
            file=sys.stderr,
        )
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    if args.api:
        return accounts_cli.cmd_keys_list(args)
    svc, storage = _service(args)
    try:
        keys = svc.list(args.tenant)
    finally:
        storage.close()
    if args.json:
        print(json.dumps([k.public() for k in keys], sort_keys=True))
        return 0
    for k in keys:
        state = "revoked" if k.revoked_at else "active"
        grants = ",".join([*k.roles, *(s.value for s in k.scopes)])
        used = k.last_used_at.isoformat() if k.last_used_at else "never"
        print(f"{k.key_id}  {state:7}  {k.subject}  {grants}  last used {used}")
    return 0


def cmd_revoke(args: argparse.Namespace) -> int:
    from scruple.auth.keys import UnknownKeyError

    if args.api:
        return accounts_cli.cmd_keys_revoke(args)
    svc, storage = _service(args)
    try:
        rec = svc.revoke(args.key_id, local_admin(args.tenant).subject, args.tenant)
    except UnknownKeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        storage.close()
    print(f"revoked {rec.key_id} ({rec.subject}) at {rec.revoked_at}")
    return 0


def add_keys_parser(sub: Any, default_db: str) -> None:
    k = sub.add_parser("keys", help="create, list and revoke API keys")
    ks = k.add_subparsers(dest="keys_cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--db",
            default=None,
            help=f"SQLite path or postgresql:// URL (default: $SCRUPLE_DATABASE_URL, "
            f"else {default_db})",
        )
        p.add_argument("--tenant", default=DEFAULT_TENANT)
        p.add_argument("--json", action="store_true")
        accounts_cli.add_api_flags(p)  # --api: account keys on the Scrumple API

    c = ks.add_parser("create", help="create a key (printed once)")
    common(c)
    c.set_defaults(fn=cmd_create)
    c.add_argument("--subject", help="identity recorded as the audit actor (gate keys)")
    c.add_argument("--account", help="with --api: the account the key is for")
    c.add_argument("--plan", choices=["free", "startup", "growth", "enterprise"], default=None)
    c.add_argument("--name", default="", help="with --api: the account's display name")
    c.add_argument(
        "--scope",
        action="append",
        choices=[p.value for p in Permission],
        help="a permission the key holds (repeatable); narrows --role",
    )
    c.add_argument(
        "--role",
        action="append",
        choices=[r.value for r in Role],
        help="a role (repeatable); with --scope too, the key gets the intersection",
    )
    c.add_argument("--description", default="")
    c.add_argument("--expires-days", type=int, default=None)

    ls = ks.add_parser("list", help="list a tenant's keys (never the secrets)")
    common(ls)
    ls.set_defaults(fn=cmd_list)
    ls.add_argument("--account", default=None, help="with --api: one account's keys")

    r = ks.add_parser("revoke", help="revoke a key; takes effect on the next request")
    common(r)
    r.set_defaults(fn=cmd_revoke)
    r.add_argument("key_id")

    dp = ks.add_parser("partner", help="with --api: allow an account the design-partner coupon")
    common(dp)
    dp.set_defaults(fn=accounts_cli.cmd_keys_partner)
    dp.add_argument("account_id")
    dp.add_argument("--off", action="store_true", help="stop allowing the coupon")
