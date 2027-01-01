"""The same calls as `Scrumple`, answered by the network service over HTTP.

The service decides, reserves and signs. The rail stays here, with its credential.

    pay = RemoteScrumple("https://network.example", key, rail=rail)
    result = pay.pay(Intent(...))

Each call opens its own connection, straight to the service and not through a proxy."""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import ssl
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from functools import cache
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from typing import Any
from urllib.parse import quote, urlsplit

from .canon import canonical, card_number, digest, parse, plain
from .client import Result, clock, differences
from .model import Decision, Finding, Intent, Mandate, Mode, Outcome, PayError, Rail, Term
from .receipt import GENESIS, Receipt, body_for

MAX_REPLY = 1_048_576
STATUS = {"approve": "approved", "hold": "held", "stop": "stopped"}
NO_ANSWER = frozenset({"unreachable", "bad_reply"})  # the service may or may not have acted
log = logging.getLogger("scrumple")


@dataclass
class RemoteScrumple:
    """In enforce mode a service that cannot be reached means hold, never approve. Such a
    hold has a receipt without a signature, which never verifies.

    `timeout_s` is for each wait on the network, and there are up to `tries` attempts. Every
    call names its payment, so sending it again is safe.

    `unsent` holds what the rail said and the service has not recorded yet. It goes out with
    the next call. It is lost with the process; the service then keeps the budget reserved
    and learns the truth from the bank feed."""

    url: str
    key: str = field(repr=False)
    rail: Rail | None = None
    mandate: Mandate | None = None
    mode: Mode = "enforce"
    timeout_s: float = 5.0
    tries: int = 3
    now: Callable[[], int] = clock
    on_result: Callable[[Result], None] | None = None
    wait: Callable[[float], None] = time.sleep
    unsent: dict[str, Outcome] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        try:
            at = urlsplit(self.url)
            _ = at.port  # reading a port that is not a number raises
        except ValueError:
            raise PayError("bad_url", "The address looks like https://network.example") from None
        if not at.hostname or at.username is not None or at.query or at.fragment:
            raise PayError("bad_url", "The address looks like https://network.example")
        if at.scheme != "https" and not (at.scheme == "http" and _here(at.hostname)):
            raise PayError("bad_url", "Use https; http only works for a service on this machine")
        if not re.fullmatch(r"[!-~]+", self.key):
            raise PayError("bad_key", "The API key is empty or holds a space or a line break")

    def authorize(self, intent: Intent, terms: Iterable[Term] = ()) -> Result:
        """Ask, without paying. Afterwards call `settle` or `void`. This key is the agent's,
        so `terms` may only pass on what a payee, a message or the agent said."""
        return self._done(self._ask(intent, tuple(terms))[0])

    def pay(self, intent: Intent) -> Result:
        if self.rail is None:
            raise PayError("no_rail", "Give RemoteScrumple a rail to pay with")
        rail = self.rail
        r, a = self._ask(intent)
        allowed = r.decision.approved or self.mode == "watch"
        # an earlier try may have paid, and the caller has to know, whatever the answer is now
        seen = a.get("fresh") is not True and (allowed or a.get("budget") in ("held", "spent"))
        o = self._status(intent.id) if seen else None
        if allowed and (o is None or o.status == "failed"):
            o = self._hear(intent.id, lambda: rail.pay(intent))
            if o is None or o.status == "unknown":
                now = self._status(intent.id)
                o = now or o or Outcome(intent.id, "unknown", at=self.now())
        if o is None:
            return self._done(r)
        try:
            settled = self.settle(o)
        except PayError:
            settled = None  # the money has moved, so the caller needs the outcome all the same
        return self._done(
            replace(r, outcome=o, differences=differences(intent, o), settled=settled), again=True
        )

    def settle(self, o: Outcome) -> Receipt:
        """Tell the service what the rail said. If it cannot be reached this raises, keeps
        the outcome in `unsent` and sends it with the next call."""
        # the rail's raw answer can hold anything, so it stays here
        o = replace(o, raw={}, at=o.at or self.now())
        said = self._flush(o).get(digest(o)) or PayError(
            "unreachable", "The service did not hear this yet; it goes out with the next call"
        )
        if isinstance(said, PayError):
            raise said
        return said

    def void(self, intent_id: str) -> Receipt:
        """Say that an approved payment was never sent. The service records it and keeps the
        budget until the bank feed or a person agrees: this key is the agent's."""
        seen = self._status(intent_id) if self.rail is not None else None
        if seen is not None and seen.status not in ("failed", "voided"):
            raise PayError("already_sent", f"The rail says {seen.status}, so it cannot be voided")
        return _settled(self._send(f"/{quote(intent_id, safe='')}/void", {}))

    def approve(self, result: Result, by: str, facts: Iterable[str] | None = None) -> None:
        raise PayError("not_allowed", "The agent's key cannot approve; use the approval page")

    def _ask(self, intent: Intent, terms: tuple[Term, ...] = ()) -> tuple[Result, dict[str, Any]]:
        """The result, and the service's whole answer, empty if there was none."""
        if card_number((intent, terms)):
            raise PayError("card_number", "Never send a card number; use the rail's reference")
        try:
            a = self._send("", {"intent": intent, **({"terms": terms} if terms else {})})
            try:
                d, receipt = parse(Decision, a["decision"]), parse(Receipt, a["receipt"])
                agrees = (
                    d.intent_digest == digest(intent.bound())
                    and a["status"] == STATUS[d.verdict]
                    and receipt.body["decision"] == a["decision"]
                )
            except (KeyError, TypeError, PayError):
                agrees = False
            if not agrees:
                raise PayError("bad_reply", "The service's answer does not fit this payment")
        except PayError as e:
            if e.code not in NO_ANSWER and self.mode == "enforce":
                raise
            return self._unasked(intent, str(e)), {}
        if self.unsent:
            self._flush()
        return Result(intent, d, receipt), a

    def _unasked(self, intent: Intent, why: str) -> Result:
        now, key = self.now(), digest(intent.bound())
        text = f"This payment could not be checked. {why}. Try the same payment again"
        found = (Finding("service", "missing", text=text),)
        d = Decision("dec_" + digest([key, why, now])[:24], intent.id, key, "hold",
                     found, (), (), "none", now, now)  # fmt: skip
        body = body_for(intent, d, tenant="", seq=0, prev=GENESIS, mode=self.mode)
        return Result(intent, d, Receipt(body, "", ""))

    def _flush(self, *new: Outcome) -> dict[str, Receipt | PayError]:
        """Send every outcome in `unsent`, oldest first, until the service stops answering.
        One it refuses is logged and dropped: sending it again would change nothing."""
        mine = {digest(o): o for o in new}
        self.unsent.update(mine)
        said: dict[str, Receipt | PayError] = {}
        for name, o in {**self.unsent, **mine}.items():
            try:
                said[name] = _settled(self._send(f"/{quote(o.intent, safe='')}/outcome", plain(o)))
            except PayError as e:
                said[name] = e
                if e.code == "unreachable":
                    break
                if e.code == "bad_reply":
                    continue
                log.warning("The network refused the outcome of payment %s: %s", o.intent, e)
            self.unsent.pop(name, None)
        return said

    def _send(self, path: str, body: Any) -> dict[str, Any]:
        raw, why = canonical(body), ""
        for n in range(max(self.tries, 1)):
            if n:
                self.wait(0.1 * 2**n)
            try:
                status, data = self._once("/v1/authorizations" + path, raw)
            except (OSError, HTTPException) as e:
                why = type(e).__name__
                continue
            if status == 429 or status >= 500:
                why = f"HTTP {status}"
                continue
            return _read(status, data)
        raise PayError("unreachable", f"No answer from the network service ({why})")

    def _once(self, path: str, body: bytes) -> tuple[int, bytes]:
        at = urlsplit(self.url)
        assert at.hostname is not None
        line = (
            HTTPSConnection(at.hostname, at.port, timeout=self.timeout_s,
                            context=_tls())
            if at.scheme == "https"
            else HTTPConnection(at.hostname, at.port, timeout=self.timeout_s)
        )  # fmt: skip
        try:
            line.request("POST", at.path.rstrip("/") + path, body, {
                "Authorization": f"Bearer {self.key}", "Content-Type": "application/json",
            })  # fmt: skip
            reply = line.getresponse()
            return reply.status, reply.read(MAX_REPLY + 1)
        finally:
            line.close()

    def _status(self, intent_id: str) -> Outcome | None:
        assert self.rail is not None
        rail = self.rail
        return self._hear(intent_id, lambda: rail.status(intent_id))

    def _hear(self, intent_id: str, ask: Callable[[], Outcome | None]) -> Outcome | None:
        """The rail's answer, under our id. Any exception means we do not know."""
        try:
            o = ask()
        except Exception as e:
            return Outcome(intent_id, "unknown", code=type(e).__name__, at=self.now())
        return o if o is None or o.intent == intent_id else replace(o, intent=intent_id)

    def _done(self, r: Result, again: bool = False) -> Result:
        if self.on_result is not None and (again or not r.decision.approved):
            self.on_result(r)
        return r


@cache
def _tls() -> ssl.SSLContext:
    return ssl.create_default_context()


def _here(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _read(status: int, raw: bytes) -> dict[str, Any]:
    """The service's answer, or its refusal as a `PayError`. Redirects are not followed: the
    key would go to another address."""
    try:
        data = json.loads(raw) if len(raw) <= MAX_REPLY else None
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict) or 300 <= status < 400:
        raise PayError("bad_reply", f"The network service gave an unreadable answer ({status})")
    if status < 300:
        return data
    e = data.get("error")
    if not isinstance(e, dict):  # refused credentials answer {"detail"}
        code = {401: "bad_key", 403: "not_allowed"}.get(status, f"http_{status}")
        raise PayError(code, f"The network service refused: {data.get('detail')}"[:500])
    text = ". ".join(str(e[k]).rstrip(".") for k in ("message", "fix") if e.get(k))
    raise PayError(str(e.get("code", f"http_{status}")), text[:500])


def _settled(answer: dict[str, Any]) -> Receipt:
    try:
        return parse(Receipt, answer["settled"])
    except (KeyError, PayError):
        raise PayError("bad_reply", "The answer holds no outcome receipt") from None
