"""What the hosted API needs at its edge: the real client address behind a proxy, CORS
for the website, and flushing buffered usage on shutdown.

Client address (`TrustedProxyMiddleware`). Behind a load balancer every request's
socket peer is the proxy, so per-address rate limits would count every client in one
bucket. Two settings say where the real address is, and only what the proxy in front
sets is believed (a client can send any header it likes):

- `client_ip_header` (e.g. `Fly-Client-IP`, `True-Client-IP`, `CF-Connecting-IP`): one
  header the proxy overwrites on every request. Its first comma-separated value wins.
- `forwarded_trusted_hops = n`: `n` proxies each append the address they received the
  request from to `X-Forwarded-For`; the client is the `n`-th entry from the right.
  Entries to the left of it were written by the client and are ignored. With `n` set,
  `X-Forwarded-Proto` from the nearest proxy sets the request scheme (https), so
  redirects and HSTS see what the browser used.

With neither set the socket peer is used, as before. A value that does not parse as
an IP address is ignored (the peer is kept), never trusted.

CORS (`install_cors`). Only the exact origins in `cors_origins` (the website and the
console) get CORS headers; there is no wildcard, and credentials (cookies) are never
allowed cross-origin. The API's callers outside a browser (CI, the Guard kit, Stripe)
do not use CORS at all.

Shutdown (`shutdown_lifespan`). Usage bound for Stripe is buffered in memory
(`scruple.billing.usage_sink.StripeUsageSink`); on SIGTERM gunicorn stops the worker,
uvicorn runs the app's lifespan shutdown, and every hook in `app.state.shutdown_hooks`
runs (off the event loop) before the worker exits, inside `web_graceful_timeout`.
"""

from __future__ import annotations

import ipaddress
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import anyio
from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

log = logging.getLogger("scruple.api.edge")

CORS_METHODS = ("GET", "POST", "DELETE")
CORS_HEADERS = (
    "Authorization",
    "Content-Type",
    "Idempotency-Key",
    "X-API-Key",
    "X-Request-ID",
    "X-Scrumple-Key",
)


def _ip(value: str) -> str | None:
    value = value.strip()
    if not value or len(value) > 64:
        return None
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


class TrustedProxyMiddleware:
    """Rewrite `scope["client"]` (and the scheme) from headers the proxy in front sets."""

    def __init__(self, app: ASGIApp, *, header: str | None = None, hops: int = 0) -> None:
        self.app = app
        self.header = header.lower().encode("latin-1") if header else None
        self.hops = hops

    def client_of(self, headers: list[tuple[bytes, bytes]]) -> tuple[str | None, str | None]:
        """(client address, forwarded scheme) from the trusted headers, None when absent."""
        address: str | None = None
        scheme: str | None = None
        forwarded: list[str] = []
        for name, value in headers:
            if self.header is not None and name == self.header and address is None:
                address = _ip(value.decode("latin-1").split(",")[0])
            elif self.hops and name == b"x-forwarded-for":
                forwarded.extend(value.decode("latin-1").split(","))
            elif self.hops and name == b"x-forwarded-proto":
                last = value.decode("latin-1").split(",")[-1].strip().lower()
                scheme = last if last in ("http", "https") else None
        if address is None and self.hops and len(forwarded) >= self.hops:
            address = _ip(forwarded[-self.hops])
        return address, scheme

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and (self.header is not None or self.hops):
            address, scheme = self.client_of(list(scope.get("headers") or ()))
            if address is not None or scheme is not None:
                scope = dict(scope)
                if address is not None:
                    port = (scope.get("client") or ("", 0))[1]
                    scope["client"] = (address, port)
                if scheme is not None:
                    scope["scheme"] = scheme
        await self.app(scope, receive, send)


def cors_origins(raw: str) -> tuple[str, ...]:
    return tuple(o.strip().rstrip("/") for o in raw.split(",") if o.strip())


def install_cors(app: FastAPI, raw_origins: str) -> tuple[str, ...]:
    """CORS for exactly `raw_origins` (comma separated); nothing when it is empty."""
    origins = cors_origins(raw_origins)
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(origins),
            allow_methods=list(CORS_METHODS),
            allow_headers=list(CORS_HEADERS),
            expose_headers=["Retry-After", "X-Request-ID", "X-Total-Count"],
            allow_credentials=False,
            max_age=600,
        )
    return origins


ShutdownHook = Callable[[], object]


def run_shutdown_hooks(hooks: list[ShutdownHook]) -> None:
    """Run every hook; one failing never stops the others (or the worker's exit)."""
    for hook in hooks:
        try:
            hook()
        except Exception:
            log.exception("shutdown hook failed", extra={"hook": getattr(hook, "__name__", "?")})


@asynccontextmanager
async def shutdown_lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    hooks: list[ShutdownHook] = list(getattr(app.state, "shutdown_hooks", []))
    if hooks:
        log.info("flushing before exit", extra={"hooks": len(hooks)})
        await anyio.to_thread.run_sync(run_shutdown_hooks, hooks)


__all__ = [
    "CORS_HEADERS",
    "CORS_METHODS",
    "TrustedProxyMiddleware",
    "cors_origins",
    "install_cors",
    "run_shutdown_hooks",
    "shutdown_lifespan",
]
