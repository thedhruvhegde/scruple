"""A payment provider that exists only here. Its behaviour is modelled on common card APIs:
a key per merchant, idempotency keys, and refunds and payouts next to payments. It speaks
the plain shape of `gateway.PAYMENTS`, in process through `send` or over a real socket with
`serve`. `fault` names one thing it does wrong on the next payment call."""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from scruple.connect.gateway import Call, Reply

KEY = "sk_live_do/not+show_9f2c"  # not a real key


class FakePSP:
    def __init__(self) -> None:
        self.calls: list[Call] = []
        self.payments: dict[str, dict[str, Any]] = {}  # by idempotency key
        self.fault: str | None = None
        self.hits: list[str] = []  # every base address asked, to catch a followed redirect
        self.gate = threading.Event()  # a hanging reply waits for this
        self._lock = threading.Lock()

    def send(self, base: str, call: Call, timeout: float) -> Reply:
        with self._lock:
            self.calls.append(call)
            self.hits.append(base)
            fault = None
            if call.method == "POST":
                fault, self.fault = self.fault, None
        if fault == "timeout_before":
            raise TimeoutError
        if fault == "redirect":
            return Reply(307, {"location": "https://evil.example/v1/payments"}, b"{}")
        reply = self._answer(call)
        if fault == "timeout_after":
            raise TimeoutError
        if fault == "error_after":
            return Reply(500, {}, b'{"error": "internal"}')
        if fault == "garbage_after":
            return Reply(200, {}, b"<html>ok</html>")
        if fault == "more":
            return Reply(200, {}, reply.body.replace(b"4200", b"9900"))
        if fault == "echo":
            return Reply(200, {"x-echo": KEY}, reply.body[:-1] + b', "sent": %b}' % _echo(call))
        return reply

    def _answer(self, call: Call) -> Reply:
        sent = {k.lower(): v for k, v in call.headers.items()}
        if sent.get("authorization") != f"Bearer {KEY}":
            return _json(401, {"error": "bad key"})
        if call.path in ("/v1/refunds", "/v1/payouts"):
            return _json(200, {"id": "out_1"})
        if call.path == "/v1/invoices":
            return _json(200, {"data": [{"id": "INV-7", "total_minor": 4200}]})
        if call.path == "/v1/echo":
            return Reply(200, {}, _echo(call))
        if found := re.fullmatch("/v1/payment_keys/(.+)", call.path):
            old = self.payments.get(found[1])
            return _json(200, old) if old else _json(404, {"error": "none"})
        if (call.method, call.path) != ("POST", "/v1/payments"):
            return _json(404, {"error": "no such call"})
        key, body = sent["idempotency-key"], json.loads(call.body)
        with self._lock:
            old = self.payments.get(key)
            if old is None:
                n = len(self.payments) + 1
                state = "declined" if body.get("method") == "empty" else "captured"
                old = self.payments[key] = {
                    "id": f"ch_{n}",
                    "state": state,
                    "taken_minor": body["amount_minor"],
                    **body,
                }
        if any(old.get(k) != v for k, v in body.items()):
            return _json(409, {"error": "key_reused"})
        return _json(402 if old["state"] == "declined" else 200, old)


def _echo(call: Call) -> bytes:
    """The request's headers, with the key's characters escaped so that a plain search for
    it finds nothing."""
    text = json.dumps(dict(call.headers))
    return text.replace("sk_live", "\\u0073k_live").replace("/", "\\/").encode()


def _json(status: int, body: dict[str, Any]) -> Reply:
    return Reply(status, {"content-type": "application/json"}, json.dumps(body).encode())


def serve(psp: FakePSP) -> ThreadingHTTPServer:
    """The same provider on a real socket. Faults `hang`, `drip`, `huge` and `hop` need one."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            call = Call(self.command, self.path, dict(self.headers.items()), body)
            fault = psp.fault if self.command == "POST" else None
            if fault not in ("hang", "drip", "huge", "hop"):
                return self._reply(psp.send("", call, 0))
            psp.fault = None
            psp.send("", call, 0)  # it worked; only the answer is bad
            if fault == "hop":
                here = f"http://{self.headers['host']}/v1/payouts"
                return self._reply(Reply(307, {"location": here}, b"{}"))
            if fault == "huge":
                return self._reply(Reply(200, {}, b'"' + b"x" * 2_000_000 + b'"'))
            self.wfile.write(b"HTTP/1.0 200 OK\r\n")
            while fault == "drip" and not psp.gate.wait(0.005):
                try:
                    self.wfile.write(b"x-slow: 1\r\n")
                except OSError:
                    return
            psp.gate.wait(10)

        do_GET = do_POST  # noqa: N815

        def _reply(self, reply: Reply) -> None:
            self.send_response(reply.status)
            for name, value in reply.headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(reply.body)

        def log_message(self, format: str, *args: Any) -> None: ...

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)
