"""`scrumple listen`: send what happens here to the developer's own webhook handler.

Standard Webhooks headers and signature, the same as the hosted network will send, so the
handler that works here works there."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..adapters.local import secret
from ..receipt import SCHEMA, Receipt
from .project import CliError

NAMES = {"approve": "authorization.approved", "hold": "authorization.held",
         "stop": "authorization.stopped"}  # fmt: skip


def signing_secret(home: Path) -> str:
    return "whsec_" + base64.b64encode(secret(home / "webhook.key", 32)).decode()


def sign(key: str, id: str, timestamp: int, body: bytes) -> str:
    raw = base64.b64decode(key.removeprefix("whsec_"))
    mac = hmac.new(raw, f"{id}.{timestamp}.".encode() + body, hashlib.sha256)
    return "v1," + base64.b64encode(mac.digest()).decode()


def event(r: Receipt, at: int) -> dict[str, Any]:
    decided = r.body["schema"] == SCHEMA
    kind = NAMES[r.body["decision"]["verdict"]] if decided else "outcome.recorded"
    when = datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"type": kind, "timestamp": when, "data": {"receipt": r.to_dict()}}


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_: Any) -> None:
        return None  # a receipt goes where the developer said, and nowhere else


def check_url(url: str) -> str:
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise CliError("Give a full address, such as http://localhost:3000/hook")
    return url


def post(url: str, headers: dict[str, str], body: bytes) -> int:
    """The HTTP status, or 0 when nobody answered."""
    handlers: list[urllib.request.BaseHandler] = [_Stay()]
    if _is_here(urlsplit(url).hostname or ""):
        handlers.append(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, body, headers, method="POST")  # noqa: S310 - checked
    try:
        with urllib.request.build_opener(*handlers).open(request, timeout=15) as answer:
            return int(answer.status)
    except urllib.error.HTTPError as e:
        return e.code
    except OSError:
        return 0


def _is_here(host: str) -> bool:
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


Post = Callable[[str, dict[str, str], bytes], int]


def deliver(
    receipts: Iterable[Receipt],
    url: str,
    key: str,
    *,
    post: Post = post,
    now: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    say: Callable[[str], None] = print,
) -> bool:
    """Each receipt once, in order, with two more tries if the handler does not answer 2xx.
    Stops at the first that reaches nobody."""
    good, all = True, list(receipts)
    for n, r in enumerate(all):
        made, id = event(r, int(now())), f"msg_{r.digest[:24]}"
        body = json.dumps(made).encode()
        for wait in (1, 3, 0):
            at = int(now())
            status = post(url, {"content-type": "application/json", "webhook-id": id,
                                "webhook-timestamp": str(at),
                                "webhook-signature": sign(key, id, at, body)}, body)  # fmt: skip
            if 200 <= status < 300 or not wait:
                break
            sleep(wait)
        ok = 200 <= status < 300
        good = good and ok
        said = f"{status or 'no answer'}{'' if ok else '  gave up'}"
        say(f"{made['type']:<24} {r.digest[:12]}  {said}")
        if not status:
            say(f"Nobody answers at {url}, so {len(all) - n} receipt(s) were not sent.")
            break
    return good
