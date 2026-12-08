#!/usr/bin/env python3
"""Smoke test the hosted Scrumple API (api.scrumple.org, staging, a local container).

    python3 scripts/smoke_api.py https://api.scrumple.org --admin-key "$SCRUMPLE_ADMIN_KEY"
    SCRUMPLE_ADMIN_KEY=... python3 scripts/smoke_api.py http://127.0.0.1:8000

Standard library only (no install needed), so the deploy workflow and a laptop run it
the same way. Steps, each printed as PASS/FAIL with the time it took:

  1. GET /healthz is 200; GET /readyz is 200 with every check ok (each check printed).
  2. GET /version names a build (and matches --expect-commit when given).
  3. POST /v1/keys (admin key) issues a key for a new throwaway account
     `smoke-<UTC time>-<random>` on the free plan.
  4. POST /v1/keys/verify with that key: valid, same account and key id.
  5. POST /v1/usage: one `ci_cases` event (quantity 1); posting the same batch again
     is counted as a duplicate (idempotency).
  6. GET /v1/usage: this month's `ci_cases` usage is 1.
  7. DELETE /v1/keys/{id} revokes the key; verify then answers 401.

With --cors-origin it also checks a browser preflight from that origin is allowed,
and one from https://evil.example is not.

It WRITES: one free account, one (revoked) key and one usage event per run. The
account has no Stripe customer, so nothing reaches Stripe. Keys are never printed:
only key ids. Exit status: 0 all passed, 1 a check failed, 2 usage error.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import ssl
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

ADMIN_KEY_ENV = "SCRUMPLE_ADMIN_KEY"
ACCOUNT_KEY_HEADER = "X-Scrumple-Key"
USER_AGENT = "scrumple-smoke/1"


class CheckFailedError(Exception):
    pass


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: Any


@dataclass
class Smoke:
    base: str
    admin_key: str
    timeout: float = 15.0
    out: Callable[[str], None] = print
    results: list[tuple[str, bool, str]] = field(default_factory=list)
    _ctx: ssl.SSLContext = field(default_factory=ssl.create_default_context)

    def call(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Response:
        data = None if body is None else json.dumps(body).encode()
        h = {"Accept": "application/json", "User-Agent": USER_AGENT, **(headers or {})}
        if data is not None:
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)  # noqa: S310 - http(s) checked in main
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ctx) as r:  # noqa: S310
                status, raw, hdrs = r.status, r.read(), dict(r.headers.items())
        except urllib.error.HTTPError as e:
            status, raw, hdrs = e.code, e.read(), dict(e.headers.items())
        try:
            parsed: Any = json.loads(raw) if raw else None
        except ValueError:
            parsed = raw.decode("utf-8", "replace")[:200]
        return Response(status, {k.lower(): v for k, v in hdrs.items()}, parsed)

    def admin(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.admin_key}"}

    def step(self, name: str, fn: Callable[[], str]) -> bool:
        started = time.perf_counter()
        try:
            detail = fn()
            ok = True
        except CheckFailedError as e:
            detail, ok = str(e), False
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            detail, ok = f"request failed: {type(e).__name__}: {e}", False
        ms = (time.perf_counter() - started) * 1000
        self.results.append((name, ok, detail))
        self.out(f"{'PASS' if ok else 'FAIL'}  {name:<28} {ms:7.1f} ms  {detail}")
        return ok


def expect(cond: bool, message: str) -> None:
    if not cond:
        raise CheckFailedError(message)


def _status(r: Response, want: int, what: str) -> None:
    detail = r.body.get("detail") if isinstance(r.body, dict) else r.body
    expect(r.status == want, f"{what}: HTTP {r.status} (want {want}): {detail}")


def run(
    s: Smoke,
    *,
    expect_commit: str | None = None,
    cors_origin: str | None = None,
    account_prefix: str = "smoke",
) -> bool:
    state: dict[str, Any] = {}

    def health() -> str:
        r = s.call("GET", "/healthz")
        _status(r, 200, "/healthz")
        return "/healthz ok"

    def ready() -> str:
        r = s.call("GET", "/readyz")
        checks = r.body.get("checks", {}) if isinstance(r.body, dict) else {}
        for name, c in checks.items():
            s.out(f"        {'ok ' if c.get('ok') else 'BAD'} {name}: {c.get('detail')}")
        _status(r, 200, "/readyz")
        return f"{len(checks)} checks ok"

    def version() -> str:
        r = s.call("GET", "/version")
        _status(r, 200, "/version")
        commit = str(r.body.get("commit", "")) if isinstance(r.body, dict) else ""
        if expect_commit:
            expect(commit.startswith(expect_commit), f"commit {commit!r} != {expect_commit!r}")
        return f"version {r.body.get('version')} commit {commit[:12] or '?'}"

    def cors() -> str:
        assert cors_origin is not None
        pre = {"Access-Control-Request-Method": "POST"}
        r = s.call("OPTIONS", "/v1/keys/verify", headers={"Origin": cors_origin, **pre})
        allowed = r.headers.get("access-control-allow-origin")
        expect(allowed == cors_origin, f"preflight from {cors_origin}: allow-origin={allowed}")
        bad = s.call(
            "OPTIONS", "/v1/keys/verify", headers={"Origin": "https://evil.example", **pre}
        )
        expect(
            "access-control-allow-origin" not in bad.headers,
            "a preflight from https://evil.example was allowed",
        )
        return f"{cors_origin} allowed, others refused"

    def create() -> str:
        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        account = f"{account_prefix}-{stamp}-{secrets.token_hex(3)}"
        r = s.call(
            "POST",
            "/v1/keys",
            body={"account": account, "plan": "free", "name": "smoke test", "description": "smoke"},
            headers=s.admin(),
        )
        _status(r, 201, "POST /v1/keys")
        state["secret"] = r.body["secret"]
        state["key_id"] = r.body["key"]["key_id"]
        state["account"] = r.body["account"]["account_id"]
        expect(state["account"] == account, "the key is for another account")
        return f"account {account}, key {state['key_id']}"

    def verify() -> str:
        r = s.call("POST", "/v1/keys/verify", body={"key": state["secret"]})
        _status(r, 200, "POST /v1/keys/verify")
        expect(r.body.get("valid") is True, "valid is not true")
        expect(r.body.get("account_id") == state["account"], "another account")
        expect(r.body.get("key_id") == state["key_id"], "another key id")
        return f"valid, plan {r.body.get('plan')}"

    def post_usage() -> str:
        event = {
            "meter": "ci_cases",
            "quantity": 1,
            "occurred_at": datetime.now(UTC).isoformat(),
            "idempotency_key": f"smoke-{state['key_id']}-1",
        }
        hdr = {ACCOUNT_KEY_HEADER: state["secret"]}
        r = s.call("POST", "/v1/usage", body={"events": [event]}, headers=hdr)
        _status(r, 200, "POST /v1/usage")
        expect(r.body == {"accepted": 1, "duplicates": 0}, f"first post: {r.body}")
        again = s.call("POST", "/v1/usage", body={"events": [event]}, headers=hdr)
        _status(again, 200, "POST /v1/usage (repeat)")
        expect(again.body == {"accepted": 0, "duplicates": 1}, f"repeat post: {again.body}")
        return "1 accepted, repeat counted as duplicate"

    def read_usage() -> str:
        r = s.call("GET", "/v1/usage", headers={ACCOUNT_KEY_HEADER: state["secret"]})
        _status(r, 200, "GET /v1/usage")
        meters = {m["meter"]: m for m in r.body.get("meters", [])}
        used = meters.get("ci_cases", {}).get("used")
        expect(used == 1, f"ci_cases used = {used}, want 1")
        return f"{r.body.get('month')}: ci_cases used 1 of {meters['ci_cases'].get('included')}"

    def revoke() -> str:
        r = s.call("DELETE", f"/v1/keys/{state['key_id']}", headers=s.admin())
        _status(r, 200, "DELETE /v1/keys")
        expect(r.body.get("revoked_at") is not None, "revoked_at not set")
        after = s.call("POST", "/v1/keys/verify", body={"key": state["secret"]})
        _status(after, 401, "verify after revoke")
        return "revoked; verify now 401"

    steps: list[tuple[str, Callable[[], str]]] = [
        ("healthz", health),
        ("readyz", ready),
        ("version", version),
    ]
    if cors_origin:
        steps.append(("cors", cors))
    steps += [
        ("create account + key", create),
        ("verify key", verify),
        ("post usage", post_usage),
        ("read usage", read_usage),
        ("revoke key", revoke),
    ]
    for name, fn in steps:
        if not s.step(name, fn) and name in ("create account + key", "verify key"):
            break  # later steps need the key
    failed = [n for n, ok, _ in s.results if not ok]
    s.out(
        f"{len(s.results) - len(failed)}/{len(s.results)} passed"
        + (f"; failed: {', '.join(failed)}" if failed else "")
    )
    return not failed and len(s.results) == len(steps)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    p.add_argument("base_url", help="e.g. https://api.scrumple.org or http://127.0.0.1:8000")
    p.add_argument("--admin-key", default=None, help=f"default ${ADMIN_KEY_ENV}")
    p.add_argument("--timeout", type=float, default=15.0)
    p.add_argument("--expect-commit", default=None, help="fail unless /version's commit starts so")
    p.add_argument("--cors-origin", default=None, help="check a preflight from this origin passes")
    p.add_argument("--account-prefix", default="smoke")
    p.add_argument(
        "--wait", type=float, default=0.0, help="seconds to wait for /healthz first (deploys)"
    )
    args = p.parse_args(argv)
    base = args.base_url.rstrip("/")
    if not base.startswith(("http://", "https://")):
        p.error("base_url must start with http:// or https://")
    admin_key = args.admin_key or os.environ.get(ADMIN_KEY_ENV, "")
    if not admin_key:
        p.error(f"an admin key is needed: --admin-key or ${ADMIN_KEY_ENV}")
    s = Smoke(base, admin_key, timeout=args.timeout)
    s.out(f"smoke test of {base}")
    deadline = time.monotonic() + args.wait
    while args.wait:
        try:
            if s.call("GET", "/healthz").status == 200:
                break
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        if time.monotonic() >= deadline:
            break
        time.sleep(2)
    ok = run(
        s,
        expect_commit=args.expect_commit,
        cors_origin=args.cors_origin,
        account_prefix=args.account_prefix,
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
