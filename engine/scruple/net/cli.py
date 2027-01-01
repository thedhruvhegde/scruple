"""`python -m scruple.net`: the network on your own machine, with one command.

It keeps a SQLite file, and beside it a file of signing keys that only you can read. The first
run prints one API key for each job. A server that others can reach needs its own keys in the
environment (`SCRUMPLE_RECEIPT_KEYS`), so that is refused without them."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from base64 import urlsafe_b64encode
from pathlib import Path
from typing import Any

from scruple.pay import PayError

from .keys import ENV

LINKS = "SCRUPLE_APPROVAL_LINK_KEYS"
PORT = 8789
JOBS = {  # role: (the name on the key, what it is for)
    "agent": ("agent", "asks before it pays"),
    "approver": ("approver", "answers holds"),
    "risk_admin": ("owner", "writes mandates and trust, also answers holds"),
    "records": ("records", "writes suppliers, orders and invoices"),
    "bank_feed": ("bank-feed", "sends what the bank says"),
}


def local_keys(path: Path) -> dict[str, str]:
    """Signing keys from a file made on the first run, readable by its owner only."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if path.stat().st_mode & 0o077:
            raise PayError("receipt_keys", f"Other users can read {path}: chmod 600 it") from None
        found: dict[str, str] = json.loads(path.read_text())
        return found
    made = {name: "local:" + urlsafe_b64encode(secrets.token_bytes(32)).decode()
            for name in (ENV, LINKS)}  # fmt: skip
    with os.fdopen(fd, "w") as f:
        json.dump(made, f)
    return made


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from scruple.net.app import from_env

    os.umask(0o077)  # the database holds account numbers
    if not os.environ.get(ENV):
        if args.host not in ("127.0.0.1", "localhost", "::1"):
            print(f"Set {ENV} before you serve on {args.host}.", file=sys.stderr)
            return 2
        for name, value in local_keys(Path(f"{args.db}.keys")).items():
            os.environ.setdefault(name, value)
    os.environ["SCRUPLE_DATABASE_URL"] = f"sqlite:///{Path(args.db).resolve()}"
    try:
        app = from_env()
    except PayError as e:
        print(e, file=sys.stderr)
        return 2
    _first_keys()
    print(f"Scrumple network on http://{args.host}:{args.port}  (API: /openapi.json)", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", access_log=False)
    return 0


def _first_keys() -> None:
    """One key per job, printed once. Later runs print nothing."""
    from scruple.auth.config import key_service
    from scruple.settings import load_settings
    from scruple.storage import open_storage

    settings = load_settings()
    storage = open_storage(settings.database_dsn())
    try:
        service = key_service(settings, storage)
        if service.list():
            return
        print("API keys for the tenant `default`. They are shown only this once.")
        for role, (name, what) in JOBS.items():
            _, token = service.create(name, [], "local-admin", roles=[role])
            print(f"  {name:10} {token.get_secret_value()}  {what}")
    finally:
        storage.close()


def _openapi(args: argparse.Namespace) -> int:
    from scruple.auth.authn import Authenticator
    from scruple.net.app import create_net_app, describe

    app = create_net_app(_NoNet(), Authenticator())  # type: ignore[arg-type]
    Path(args.out).write_text(json.dumps(describe(app), indent=1, sort_keys=True) + "\n")
    return 0


class _NoNet:
    """Stands in for the service when only the shape of the API is wanted."""


def add_net_parser(sub: Any) -> None:
    p = sub.add_parser("net", help="run the payment authorization network")
    of = p.add_subparsers(dest="net_command", required=True)
    _serve_flags(of.add_parser("serve", help="run it on this machine"))
    _openapi_flags(of)


def _serve_flags(p: argparse.ArgumentParser) -> None:
    p.set_defaults(fn=_serve)
    p.add_argument("--db", default="scrumple-net.db", help="SQLite file (default: %(default)s)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=PORT)


def _openapi_flags(sub: Any) -> None:
    o = sub.add_parser("openapi", help="write the OpenAPI file")
    o.add_argument("out")
    o.set_defaults(fn=_openapi)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m scruple.net", description=__doc__)
    _serve_flags(p)
    _openapi_flags(p.add_subparsers(title="other commands", metavar=""))
    args = p.parse_args(argv)
    code: int = args.fn(args)
    return code
