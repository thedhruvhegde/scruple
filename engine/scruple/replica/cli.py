"""`scrumple replica serve`: run Ledgerline, the replica AP app, locally."""

from __future__ import annotations

import argparse
import os
from typing import Any


def cmd_replica(args: argparse.Namespace) -> int:
    import uvicorn

    from scruple.replica import create_replica_app

    loopback = args.host in ("127.0.0.1", "localhost", "::1")
    token = os.environ.get("SCRUMPLE_REPLICA_OPERATOR_TOKEN") or None
    if not loopback and not args.allow_remote:
        raise ValueError(
            f"Ledgerline binds to loopback only; pass --allow-remote to listen on {args.host}"
        )
    if not loopback and token is None:
        raise ValueError("set SCRUMPLE_REPLICA_OPERATOR_TOKEN before listening off loopback")
    app = create_replica_app(args.family, operator_token=token, limit=args.max_sessions)
    print(f"Ledgerline ({args.family}) on http://{args.host}:{args.port}/  (synthetic data)")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def add_replica_parser(sub: Any) -> None:
    p = sub.add_parser("replica", help="replica finance apps for computer-use agents")
    p.set_defaults(fn=cmd_replica)
    rs = p.add_subparsers(dest="replica_cmd", required=True)
    s = rs.add_parser("serve", help="serve Ledgerline (accounts payable) locally")
    s.add_argument("--family", default="ap", choices=["ap"])
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8790)
    s.add_argument("--max-sessions", type=int, default=256)
    s.add_argument("--allow-remote", action="store_true")
