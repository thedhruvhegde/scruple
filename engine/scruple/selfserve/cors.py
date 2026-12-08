"""CORS for the website's signup form, and nothing else.

The marketing site (another origin) posts JSON to `POST /v1/signup` and `/v1/signin`.
For an origin listed in `SCRUPLE_SIGNUP_ALLOWED_ORIGINS` this middleware answers the
browser's preflight and adds `Access-Control-Allow-Origin` to those two routes'
responses. No credentials are allowed (no cookies cross origins), no other route gets
CORS headers, and an unlisted origin gets none (the browser then refuses to read the
answer). Empty by default: same origin only.
"""

from __future__ import annotations

from collections.abc import Iterable

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

PATHS = frozenset({"/v1/signup", "/v1/signin"})
MAX_AGE = "600"


class SignupCors:
    def __init__(self, app: ASGIApp, origins: Iterable[str]) -> None:
        self.app = app
        self.origins = frozenset(origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] not in PATHS:
            await self.app(scope, receive, send)
            return
        origin = Headers(scope=scope).get("origin")
        allowed = origin is not None and origin in self.origins
        if scope["method"] == "OPTIONS" and origin is not None and origin in self.origins:
            headers = [
                (b"access-control-allow-origin", origin.encode("latin-1")),
                (b"access-control-allow-methods", b"POST"),
                (b"access-control-allow-headers", b"content-type"),
                (b"access-control-max-age", MAX_AGE.encode()),
                (b"vary", b"Origin"),
                (b"content-length", b"0"),
            ]
            await send({"type": "http.response.start", "status": 204, "headers": headers})
            await send({"type": "http.response.body", "body": b""})
            return

        async def with_cors(message: Message) -> None:
            if message["type"] == "http.response.start" and allowed:
                h = MutableHeaders(scope=message)
                h["Access-Control-Allow-Origin"] = origin or ""
                h.append("Vary", "Origin")
            await send(message)

        await self.app(scope, receive, with_cors)


__all__ = ["PATHS", "SignupCors"]
