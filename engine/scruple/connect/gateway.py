"""A small proxy between an agent and a payment API. The agent never has the API's key.

    upstream = Upstream("https://api.psp.example", ("Authorization", "Bearer sk_..."),
                        reads=("/v1/invoices", "/v1/invoices/{id}"))
    scrumple = Scrumple(mandate, facts=[records], store=SqliteStore("payments.db"),
                        signer=Signer(key), on_result=show_held_payments_to_a_person)
    ask = lambda call: Ask(mandate.agent, mandate.id, time.time_ns() // 1_000_000)
    gateway = Gateway(scrumple, upstream, ask, token)
    serve(gateway, 8790).serve_forever()

The agent sends its payment to the gateway with `token`. The gateway reads it into an
`Intent`, asks `Scrumple`, and sends on only what was approved, as a body written again from
the intent. So the API gets exactly what was judged, in whatever words the agent used. The
agent's free text (`memo`) is shown to the person who approves and is not sent on, because no
check covers it. Any call that is not listed is refused, and so is any query string.

Keep the store and the signing key on disk, as above. A store in memory forgets the budget and the
list of paid debts on every restart, so it is refused for an API that is not on this machine.

A held payment reaches `on_result`. After a person has looked, call
`scrumple.approve(result, by="maria")`, and the agent's next try goes through.

This is a boundary only if the agent cannot read the gateway's memory or reach the API some
other way with its own key. The payer runs it, as another process under another user. It speaks
plain HTTP on 127.0.0.1 and does not encrypt. Replies that hold the API's key as it is,
escaped, URL-quoted or as the base64 of the key alone are withheld. An API that wants to leak
its own key can always find another disguise."""

from __future__ import annotations

import base64
import contextlib
import hmac
import http.client
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import quote, urlsplit

from ..pay import (
    Intent,
    MemoryStore,
    Outcome,
    PayError,
    RemoteScrumple,
    Result,
    Scrumple,
    canonical,
    parse,
    plain,
)
from . import wire
from .model import Ask, ConnectError, Reader, Reading, Readings, intent_for, next_try

MAX_REPLY = 1024 * 1024
_ID = "[A-Za-z0-9_-]{1,64}"
_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,200}")
_LOOPBACK = ("127.0.0.1", "::1", "localhost")
# Answers after which the money may or may not have moved. A redirect is never followed.
# 409 and 422 are how an API says that it has already seen this key.
_UNCLEAR = (408, 409, 422, 425, 429)
_log = logging.getLogger("scrumple.gateway")


@dataclass(frozen=True)
class Call:
    method: str
    path: str
    headers: Mapping[str, str] = field(default_factory=dict)  # names in lower case
    body: bytes = b""


@dataclass(frozen=True)
class Reply:
    status: int
    headers: Mapping[str, str] = field(default_factory=dict)  # names in lower case
    body: bytes = b""


Send = Callable[[str, Call, float], Reply]  # raises OSError when there is no usable answer


@dataclass(frozen=True)
class Route:
    """The API's payment call. `write` makes the body from the judged intent alone, so what
    it leaves out never reaches the API and cannot slip past the decision. Leave out
    `intent.purpose`: an approval does not cover it. `outcome` reads
    a reply to either call. `status` is a GET path that finds a payment by our key, in place
    of `{id}`. It must answer 404 only when there is no such payment. Without it, a payment
    that timed out stays unknown until someone calls `Scrumple.settle`."""

    path: str
    read: Reader
    write: Callable[[Intent], bytes]
    outcome: Callable[[Reply, str], Outcome]
    status: str | None = None


def read_payment(data: bytes, ask: Ask) -> Reading:
    """The plain JSON payment body. Every field is the agent's own word, so no terms."""
    obj = wire.load(data)
    if extra := set(obj) - set(FIELDS):
        raise ConnectError("unknown_field", f"The payment has {len(extra)} unknown field(s)",
                           "Use only: " + ", ".join(FIELDS))  # fmt: skip
    got = {k: wire.text(obj, k) for k in FIELDS if k != "amount_minor" and obj.get(k) is not None}
    for name in ("payee", "currency", "rail"):
        wire.text(obj, name)
    if "reference" not in got and ask.reference is None and ask.id is None:
        raise ConnectError("no_payment_id", "The payment does not say what it is for",
                           "Put the invoice or order number in reference")  # fmt: skip
    intent = intent_for(
        ask, amount_minor=wire.minor(obj.get("amount_minor")), payee=got["payee"],
        currency=wire.currency(got["currency"]), rail=got["rail"], account=got.get("account"),
        method=got.get("method"), reference=got.get("reference"), plan=got.get("plan", "once"),
        purpose=got.get("memo", ""),
        facts={"checkout": got["checkout"]} if "checkout" in got else None,
    )  # fmt: skip
    return Reading("payment", "1", intent)


def write_payment(i: Intent) -> bytes:
    """The same body again, without the memo. An API that knows payees or accounts by other names
    than the payer's records needs its own writer."""
    body = {
        "payee": i.payee, "amount_minor": i.amount_minor, "currency": i.currency,
        "rail": i.rail, "method": i.method, "account": i.account, "reference": i.reference,
        "checkout": i.facts.get("checkout"),
        "plan": None if i.plan == "once" else i.plan,
    }  # fmt: skip
    return canonical({k: v for k, v in body.items() if v is not None})


FIELDS = ("payee", "amount_minor", "currency", "rail", "method", "account", "reference",
          "checkout", "memo", "plan")  # fmt: skip
# the API's state -> ours, and the field that says how much money that is
_STATES: Mapping[str, tuple[Any, str]] = {
    **dict.fromkeys(("authorized", "partially_authorized"), ("authorized", "authorized_minor")),
    **dict.fromkeys(("captured", "settled", "accepted"), ("succeeded", "taken_minor")),
    **dict.fromkeys(("pending", "submitted", "not_posted"), ("pending", "amount_minor")),
    **dict.fromkeys(("declined", "rejected"), ("failed", "amount_minor")),
    **dict.fromkeys(("voided", "expired"), ("voided", "amount_minor")),
    # a bank's return is money that came back, not a payment to try again
    **dict.fromkeys(("refunded", "returned"), ("refunded", "refunded_minor")),
}


def payment_outcome(reply: Reply, key: str) -> Outcome:
    """A refusal is `failed`. Anything else must be a payment whose state we know."""
    if reply.status >= 400:
        return Outcome(key, "failed", code=f"http_{reply.status}")
    obj = wire.load(reply.body, skip=frozenset(("account", "id")))
    if obj.get("state") not in _STATES:
        raise ConnectError("bad_field", "The payment is in a state we do not know")
    status, amount = _STATES[obj["state"]]
    approved, taken = obj.get("authorized_minor"), obj.get("taken_minor")
    both = approved is not None and taken is not None
    if obj["state"] == "captured" and both and wire.minor(taken) < wire.minor(approved):
        status, amount = "authorized", "authorized_minor"  # the seller may still take the rest
    return Outcome(
        key, status, wire.minor(obj.get(amount)), wire.currency(obj.get("currency")),
        account=obj.get("account"), rail_ref=wire.text(obj, "id"), code=obj.get("code"),
    )  # fmt: skip


# The payment call of `scruple.world`. A real provider needs its own route.
PAYMENTS = Route("/v1/payments", read_payment, write_payment, payment_outcome,
                 "/v1/payment_keys/{id}")  # fmt: skip


@dataclass(frozen=True)
class Upstream:
    """One API. `credential` is the header that carries its key. `reads` are the GET paths
    the agent may use; `{id}` stands for one path segment."""

    base: str
    credential: tuple[str, str] = field(repr=False)
    pay: Route = PAYMENTS
    reads: tuple[str, ...] = ()
    timeout: float = 30.0  # seconds for one whole call, not for each packet


class Gateway:
    """It makes itself the rail of the `Scrumple` it is given: there is one payment loop, in
    `Scrumple.pay`. So each gateway needs a `Scrumple` of its own, and two that share a budget
    share the store. Approve a held payment on that same `Scrumple`. `ask` gets the agent's
    call, which the agent controls: take the mandate and the time from your own side, never
    from the call."""

    name = "gateway"

    def __init__(
        self,
        scrumple: Scrumple | RemoteScrumple,
        upstream: Upstream,
        ask: Callable[[Call], Ask],
        token: str,
        send: Send | None = None,
    ) -> None:
        if scrumple.rail is not None:
            raise ConnectError("rail_taken", "This Scrumple already pays another way",
                               "Make a second one with the same store")  # fmt: skip
        name, value = upstream.credential
        url = urlsplit(upstream.base)
        if url.scheme != "https" and not (url.scheme == "http" and url.hostname in _LOOPBACK):
            raise ConnectError("upstream", "The upstream must use https")
        if not url.hostname or url.username or url.query or url.fragment:
            raise ConnectError("upstream", "The upstream must be a plain https://host address")
        if (
            url.scheme == "https"
            and send is None
            and isinstance(getattr(scrumple, "store", None), MemoryStore)
        ):
            raise ConnectError("store", "A restart would forget what was already spent",
                               'Give Scrumple store=SqliteStore("payments.db")')  # fmt: skip
        secret = value.split()[-1] if value.split() else ""
        if min(len(secret), len(token)) < 16 or not (name + value).isprintable():
            raise ConnectError("weak_key", "The credential and the token need 16 characters")
        if hmac.compare_digest(token.encode(), secret.encode()):
            raise ConnectError("weak_key", "The agent's token must not be the API's key")
        self._up, self._ask, self._token, self._send = upstream, ask, token, send or _http
        self._secret = _finder(secret)
        self._reads = [
            (p, re.compile(re.escape(p).replace(r"\{id\}", _ID))) for p in upstream.reads
        ]
        self._readings = Readings()
        self._here = threading.local()  # what this thread's call has sent and heard
        self._scrumple = scrumple
        scrumple.rail = self
        if isinstance(scrumple, Scrumple):
            scrumple.facts = (*scrumple.facts, self._readings)

    # The agent's side

    def handle(self, call: Call) -> Reply:
        """Answer one call. Never raises: a fault in here must not look like a refusal when
        the payment has already been sent."""
        self._here.sent, self._here.reply = False, None
        try:
            return self._handle(call)
        except PayError as e:
            if not self._here.sent:
                status = (
                    409 if e.code == "intent_reused" else 402 if e.code[:6] == "state_" else 400
                )
                fix = getattr(e, "fix", "")
                if e.code == "intent_reused":
                    fix = ("Send the payment exactly as it was sent first. To pay another debt, "
                           "give its own reference")  # fmt: skip
                return _say(status, e.code, str(e), fix=fix)
            _log.error("the payment was sent, but recording it failed: %s", e.code)
        except Exception as e:  # its text may hold the agent's input or a key
            _log.error("the gateway failed: %s", type(e).__name__)
            if not self._here.sent:
                return _say(500, "gateway_error", "The gateway failed. This call sent nothing, and "
                            "we cannot say whether this was paid before",
                            fix="Send the same payment again. Do not make a new one")  # fmt: skip
        return _unknown()

    def _handle(self, call: Call) -> Reply:
        given = {k.lower(): v for k, v in call.headers.items()}.get("authorization", "")
        if not hmac.compare_digest(
            given.encode(errors="replace"), f"Bearer {self._token}".encode()
        ):
            return _say(401, "bad_token", "The gateway does not know this token")
        if call.method == "POST" and call.path == self._up.pay.path:
            return self._pay(call)
        for name, path in self._reads:
            if call.method == "GET" and path.fullmatch(call.path):
                return self._read(name, call.path)
        allowed = [f"POST {self._up.pay.path}", *(f"GET {p}" for p in self._up.reads)]
        return _say(404, "not_allowed", "The gateway does not pass on this call",
                    fix="Use one of: " + ", ".join(allowed))  # fmt: skip

    def _read(self, name: str, path: str) -> Reply:
        try:
            reply = self._call("GET", path)
        except OSError as e:
            _log.info("GET %s no answer: %s", name, type(e).__name__)
            return _say(502, "no_answer", "The payment API gave no usable answer")
        _log.info("GET %s %d", name, reply.status)
        return self._clean(reply)

    def _pay(self, call: Call) -> Reply:
        if len(call.body) > wire.MAX_BYTES:
            raise ConnectError("too_large", f"The message is over {wire.MAX_BYTES} bytes")
        reading = self._up.pay.read(call.body, self._ask(call))
        if reading.terms and not isinstance(self._scrumple, Scrumple):
            raise ConnectError("terms_not_sent", "The message sets limits that the service "
                               "would not see", "Use a local Scrumple")  # fmt: skip
        if isinstance(self._scrumple, Scrumple):
            reading = replace(reading, intent=next_try(self._scrumple.store, reading.intent))
        intent = self._readings.add(reading)
        if not _KEY.fullmatch(intent.id):  # it becomes a header and part of a path
            raise ConnectError("bad_id", "The payment's id has characters we cannot send")
        self._up.pay.write(intent)  # a writer that fails must fail before budget is reserved
        r = self._scrumple.pay(intent)
        status = r.outcome.status if r.outcome else "not sent"
        _log.info("POST %s %s %s %s", self._up.pay.path, intent.id, r.decision.verdict, status)
        if r.differences:
            _log.warning("%s: the API did not do what was decided", intent.id)
        seal = {"scrumple-receipt": r.receipt.digest, "scrumple-verdict": r.decision.verdict}
        if r.outcome is None:
            return _refused(r, seal)
        reply: Reply | None = self._here.reply
        if r.outcome.status == "unknown" or reply is None:
            return _unknown(seal)
        return self._clean(reply, seal)

    def _clean(self, reply: Reply, seal: Mapping[str, str] | None = None) -> Reply:
        """Only the status and a JSON body come back, and no body that holds the key."""
        try:  # pairs, so a name given twice cannot hide the first value
            text = json.dumps(json.loads(reply.body or b"null", object_pairs_hook=list),
                              ensure_ascii=False)  # fmt: skip
        except (ValueError, RecursionError):
            return _say(reply.status if reply.status >= 400 else 502, "bad_reply",
                        "The payment API's answer was not JSON", seal=seal)  # fmt: skip
        raw = reply.body.decode("utf-8", "replace")
        if self._secret.search(text) or self._secret.search(raw):
            _log.warning("a reply held the API's key and was withheld")
            return _say(reply.status, "withheld", "The answer held a secret and was withheld",
                        seal=seal)  # fmt: skip
        return Reply(reply.status, {"content-type": "application/json", **(seal or {})}, reply.body)

    # The Rail

    def pay(self, intent: Intent) -> Outcome:
        body = self._up.pay.write(intent)
        self._here.sent = True
        out = self._heard(self._call("POST", self._up.pay.path, body, intent.id), intent.id)
        if out.status == "failed" and self._up.pay.status:
            # this try was refused, but an earlier one may have arrived late
            reply, seen = self._here.reply, self.status(intent.id)
            if seen is not None and seen.status != "failed":
                return seen
            self._here.reply = reply
        return out

    def status(self, intent_id: str) -> Outcome | None:
        unknown = Outcome(intent_id, "unknown")
        if self._up.pay.status is None:
            return unknown
        try:
            reply = self._call("GET", self._up.pay.status.replace("{id}", quote(intent_id, "")))
            if reply.status == 404:
                return None
            return self._heard(reply, intent_id) if reply.status < 300 else unknown
        except OSError:
            return unknown

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        raise PayError("not_supported", "The gateway sends payments only. Refund at the API")

    def _heard(self, reply: Reply, key: str) -> Outcome:
        if 300 <= reply.status < 400 or reply.status >= 500 or reply.status in _UNCLEAR:
            raise ConnectionError("the payment API gave no clear answer")
        try:
            # through `parse`, because a field of the wrong type would fail later, when we sign
            out = parse(Outcome, plain(self._up.pay.outcome(reply, key)))
        except Exception:  # a reply we cannot read says nothing about the money
            raise ConnectionError("the payment API's answer could not be read") from None
        self._here.reply = reply
        return out

    def _call(self, method: str, path: str, body: bytes = b"", key: str = "") -> Reply:
        """Nothing from the agent's headers is ever passed on."""
        name, value = self._up.credential
        headers = {name: value, "Accept": "application/json", "Accept-Encoding": "identity"}
        if body:
            headers |= {"Content-Type": "application/json", "Idempotency-Key": key}
        return self._send(self._up.base, Call(method, path, headers, body), self._up.timeout)


def _finder(secret: str) -> re.Pattern[str]:
    """The key as it might be echoed: plain, URL-quoted or in base64, and for a base64 key
    (HTTP Basic) what is inside it."""
    forms = {secret, quote(secret, ""), base64.b64encode(secret.encode()).decode().rstrip("=")}
    try:
        inside = base64.b64decode(secret, validate=True).decode()
        forms |= {p for p in (inside, *inside.split(":")) if len(p) >= 8}
    except ValueError:
        pass
    return re.compile("|".join(map(re.escape, forms)), re.IGNORECASE)


def _say(
    status: int, code: str, message: str, *, seal: Mapping[str, str] | None = None, **more: Any
) -> Reply:
    body = {"code": code, "message": message, **{k: v for k, v in more.items() if v}}
    return Reply(status, {"content-type": "application/json", **(seal or {})}, canonical(body))


def _refused(r: Result, seal: Mapping[str, str]) -> Reply:
    status, code, message = 402, "stopped", "This payment was stopped. Nothing was sent"
    if r.decision.verdict == "hold":
        status, code = 202, "held"
        message = "A person must approve this payment. Send it again after that"
    return _say(status, code, message, reasons=r.decision.reasons, receipt=r.receipt.digest,
                seal=seal)  # fmt: skip


def _unknown(seal: Mapping[str, str] | None = None) -> Reply:
    return _say(504, "outcome_unknown", "The payment may have gone through",
                fix="Send the same payment again. Do not make a new one", seal=seal)  # fmt: skip


def _http(base: str, call: Call, timeout: float) -> Reply:
    """One HTTP call with one deadline for all of it, so a slow drip of bytes cannot hold it
    open. It does not follow redirects or use a proxy."""
    url, end = urlsplit(base), time.monotonic() + timeout
    kind = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = kind(url.hostname or "", url.port, timeout=timeout)
    done, live = threading.Event(), list[Any]()

    def hang_up() -> None:
        """Again and again, because there may be no socket yet: a name can be slow to look up."""
        wait = timeout
        while not done.wait(wait):
            wait = 0.05
            with contextlib.suppress(OSError, AttributeError):
                (live[0] if live else conn.sock).shutdown(2)

    threading.Thread(target=hang_up, daemon=True).start()
    try:
        conn.connect()
        live.append(conn.sock)  # `conn` lets go of it once the answer starts
        conn.request(call.method, url.path.rstrip("/") + call.path, call.body or None,
                     dict(call.headers))  # fmt: skip
        got = conn.getresponse()
        body = got.read(MAX_REPLY + 1)
        if time.monotonic() >= end:
            raise TimeoutError("the payment API was too slow")
        if len(body) > MAX_REPLY:
            raise ConnectionError("the payment API's answer was too large")
        return Reply(got.status, {k.lower(): v for k, v in got.getheaders()}, body)
    except http.client.HTTPException as e:
        raise ConnectionError(type(e).__name__) from None
    finally:
        done.set()
        conn.close()


def serve(gateway: Gateway, port: int = 0) -> ThreadingHTTPServer:
    """A server on 127.0.0.1, not started. One request per connection, so no leftover bytes
    can be read as a second request."""

    class Handler(BaseHTTPRequestHandler):
        timeout = 30
        server_version, sys_version = "scrumple-gateway", ""

        def do_POST(self) -> None:
            sizes = self.headers.get_all("content-length") or ["0"]
            if "transfer-encoding" in self.headers or len(sizes) != 1 or not re.fullmatch(
                "[0-9]{1,9}", sizes[0]):  # fmt: skip
                return self._answer(_say(400, "bad_length", "Send one Content-Length"))
            if int(sizes[0]) > wire.MAX_BYTES:
                return self._answer(_say(413, "too_large", "The body is too large"))
            body = self.rfile.read(int(sizes[0]))
            if len(body) != int(sizes[0]):
                return self._answer(_say(400, "bad_length", "The body was cut short"))
            headers = {k.lower(): v for k, v in self.headers.items()}
            self._answer(gateway.handle(Call(self.command, self.path, headers, body)))

        do_GET = do_PUT = do_PATCH = do_DELETE = do_POST  # noqa: N815

        def _answer(self, reply: Reply) -> None:
            self.send_response(reply.status)
            for name, value in {**reply.headers, "content-length": str(len(reply.body))}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(reply.body)

        def log_message(self, format: str, *args: Any) -> None:
            """The request line may hold anything. `Gateway` logs what matters."""

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
