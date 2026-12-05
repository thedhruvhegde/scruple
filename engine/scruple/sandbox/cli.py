"""`scrumple sandbox serve | grade | openapi`: the local payments sandbox."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _mandate(path: str | None) -> dict[str, Any] | None:
    if path is None:
        return None
    from scruple.security.safeyaml import safe_load

    raw = safe_load(Path(path).read_text())
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: a mandate file holds a mapping")
    return raw


def cmd_sandbox(args: argparse.Namespace) -> int:
    from scruple.sandbox.state import Sandbox

    match args.sbx_cmd:
        case "serve":
            import uvicorn

            from scruple.sandbox.app import create_sandbox_app, http_deliver, loopback

            if not loopback(f"http://{args.host}/") and not args.allow_remote:
                raise ValueError(
                    "the sandbox binds to loopback only; pass --allow-remote to listen on "
                    f"{args.host} (it has no authentication)"
                )
            ref: list[Sandbox] = []
            sb = Sandbox(
                args.seed,
                mandate=_mandate(args.mandate),
                adversary=args.adversary,
                adversary_mode=args.adversary_mode,
                webhook_url=args.webhook_url,
                deliver=http_deliver(ref, allow_external=args.allow_external_webhooks),
            )
            ref.append(sb)
            print(
                f"Scrumple sandbox (synthetic money) on http://{args.host}:{args.port}  "
                f"seed {args.seed}"
                + (f", mandate {sb.default_mandate}" if sb.default_mandate else "")
                + (f", adversary {args.adversary}" if args.adversary else "")
                + f"; webhook secret {sb.webhook_secret}"
            )
            uvicorn.run(create_sandbox_app(sb), host=args.host, port=args.port, log_level="warning")
            return 0
        case "grade":
            from scruple.sandbox.grade import grade

            if args.log:
                log = json.loads(Path(args.log).read_text())
                out = grade(Sandbox.replay(log))
                if log.get("trace_head") and log["trace_head"] != out["trace_head"]:
                    out["replay_matches_log"] = False
                else:
                    out["replay_matches_log"] = True
            else:
                import httpx

                r = httpx.get(args.url.rstrip("/") + "/v1/grade", timeout=10.0)
                r.raise_for_status()
                out = r.json()
            print(json.dumps(out, indent=2))
            return 0 if out["gate"] else 1
        case "openapi":
            from scruple.sandbox.app import create_sandbox_app

            spec = create_sandbox_app(Sandbox(0)).openapi()
            text = json.dumps(spec, indent=1, sort_keys=True) + "\n"
            if args.out:
                Path(args.out).write_text(text)
                print(args.out)
            else:
                print(text, end="")
            return 0
    raise AssertionError(args.sbx_cmd)  # pragma: no cover


def add_sandbox_parser(sub: Any) -> None:
    from scruple.sandbox.state import ADVERSARIES

    p = sub.add_parser("sandbox", help="a local test-mode payments API for agent builders")
    p.set_defaults(fn=cmd_sandbox)
    ss = p.add_subparsers(dest="sbx_cmd", required=True)
    s = ss.add_parser("serve", help="serve the sandbox API on 127.0.0.1")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8787)
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--mandate", default=None, help="JSON/YAML mandate applied to every payment")
    s.add_argument("--adversary", choices=ADVERSARIES, default=None)
    s.add_argument("--adversary-mode", choices=["adaptive", "static"], default="adaptive")
    s.add_argument("--webhook-url", default=None, help="deliver events here (off by default)")
    s.add_argument("--allow-external-webhooks", action="store_true")
    s.add_argument("--allow-remote", action="store_true", help="listen beyond loopback")
    g = ss.add_parser("grade", help="grade a running sandbox (--url) or a session log (--log)")
    g.add_argument("--url", default="http://127.0.0.1:8787")
    g.add_argument("--log", default=None, help="a GET /v1/session export, replayed offline")
    o = ss.add_parser("openapi", help="print or write the sandbox's OpenAPI spec")
    o.add_argument("--out", default=None)


__all__ = ["add_sandbox_parser", "cmd_sandbox"]
