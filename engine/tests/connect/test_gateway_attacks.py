"""A hostile agent, and a payment API that fails at the worst moment. Each test runs the
attack and then looks at what reached the provider."""

from __future__ import annotations

import http.client
import json
import socket
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from http.server import ThreadingHTTPServer
from typing import Any

import pytest

from scruple.connect import gateway
from scruple.connect.gateway import Reply, serve
from scruple.pay import PayError

from . import fake_psp
from .fake_psp import KEY
from .test_gateway import GOOD, NOW, SENT, TOKEN, Setup

BODY = json.dumps(GOOD).encode()


@pytest.fixture
def s() -> Setup:
    return Setup()


@contextmanager
def running(server: ThreadingHTTPServer) -> Iterator[int]:
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


# What the agent writes


@pytest.mark.parametrize(
    "body",
    [
        BODY[:-1] + b', "amount_minor": 990000}',
        BODY[:-1] + b', "amount_minor": 1}',
        BODY[:-1] + b', "Amount_Minor": 990000}',
        BODY + b"{}",
        b"\xef\xbb\xbf" + BODY,
        b"[" + BODY + b"]",
        b"",
        b"[" * 200_000,
        b"x" * 300_000,
    ],
)
def test_a_body_two_parsers_could_read_differently_is_refused(s: Setup, body: bytes) -> None:
    assert s.pay(body)[0] == 400
    assert s.psp.calls == []


def test_the_provider_gets_our_body_and_our_headers_only(s: Setup) -> None:
    spaced = BODY.replace(b'"shop', b'"\\u0073hop').replace(b":", b" : ")
    s.send("POST", "/v1/payments", spaced, **{
        "host": "evil.example", "idempotency-key": "mine", "transfer-encoding": "chunked",
        "x-forwarded-host": "evil.example", "x-http-method-override": "DELETE", "cookie": "a=b",
    })  # fmt: skip
    [call] = s.psp.calls
    ours = "Authorization Accept Accept-Encoding Content-Type Idempotency-Key"
    assert set(call.headers) == set(ours.split())
    assert "mine" not in call.headers.values()
    assert b"\\u0073" not in call.body
    assert json.loads(call.body) == SENT


@pytest.mark.parametrize(
    "path",
    [
        "/v1/refunds", "/v1/payouts", "/v1/payments/", "/v1//payments", "/v1/payments?x=1",
        "/v1/payments%2f", "/v1/invoices/../payouts", "/v1/invoices/%2e%2e", "/v1/invoices/a/b",
        "/v1/invoices/a?b=c", "/v1/invoices/a\r\nX: y", "/v1/invoices/a\n", "/v1/invoices/..",
        "https://evil.example/v1/invoices", "//evil.example/v1/invoices", "/V1/payments", "", "*",
    ],
)  # fmt: skip
def test_no_other_call_gets_through(s: Setup, path: str) -> None:
    for method in ("GET", "POST", "PUT", "DELETE", "HEAD", "get"):
        assert s.send(method, path, BODY)[0] == 404
    assert s.psp.calls == []


@pytest.mark.parametrize(
    "given", ["", TOKEN, f"Bearer {TOKEN}x", f"Bearer {KEY}", "Bearer \u00e9", "\ud800"]
)
def test_the_wrong_token_gets_nothing(s: Setup, given: str) -> None:
    assert s.send("POST", "/v1/payments", BODY, authorization=given)[0] == 401
    assert s.psp.calls == []


def test_one_debt_cannot_be_paid_again_for_another_amount_or_by_another_name(s: Setup) -> None:
    assert s.pay()[0] == 200
    status, body = s.pay(amount_minor=4300)
    assert (status, body["code"]) == (409, "intent_reused")
    assert s.pay(reference="inv 7")[0] == 402
    assert len(s.psp.payments) == 1


def test_a_retry_after_the_mandate_ended_does_not_read_as_unpaid(s: Setup) -> None:
    s.pay()
    s.scrumple.now = lambda: NOW + 10**10
    status, body = s.pay()
    assert (status, body["state"]) == (200, "captured")
    assert s.last.headers["scrumple-verdict"] == "stop"
    assert s.pay(reference="INV-8")[1]["code"] == "stopped"


def test_twenty_payments_at_once_cannot_pass_one_budget(s: Setup) -> None:
    """The budget is 100.00 and each payment is 30.00, so three fit."""
    start = threading.Barrier(20)

    def one(n: int) -> int:
        start.wait(10)
        body = json.dumps({**GOOD, "amount_minor": 3000, "reference": f"INV-{n}"}).encode()
        auth = {"authorization": f"Bearer {TOKEN}"}
        return s.gw.handle(gateway.Call("POST", "/v1/payments", auth, body)).status

    with ThreadPoolExecutor(20) as pool:
        got = sorted(pool.map(one, range(20)))
    assert got == [200] * 3 + [402] * 17
    assert sum(p["amount_minor"] for p in s.psp.payments.values()) == 9000


def test_one_payment_sent_twenty_times_at_once_is_paid_once(s: Setup) -> None:
    auth = {"authorization": f"Bearer {TOKEN}"}
    call = gateway.Call("POST", "/v1/payments", auth, BODY)
    with ThreadPoolExecutor(20) as pool:
        got = {r.status for r in pool.map(lambda _: s.gw.handle(call), range(20))}
    assert got == {200}
    assert len(s.psp.payments) == 1


# What the provider does


@pytest.mark.parametrize("fault", ["timeout_after", "error_after", "garbage_after"])
def test_a_payment_that_worked_without_an_answer_is_found(s: Setup, fault: str) -> None:
    s.psp.fault = fault
    status, body = s.pay()
    assert (status, body["state"]) == (200, "captured")
    assert len(s.psp.payments) == 1


@pytest.mark.parametrize("status", [400, 422])
def test_a_refused_retry_does_not_release_a_payment_that_arrived_late(status: int) -> None:
    """The first try timed out and the API did not know it yet. Then it landed, and the API
    answers the retry with an error for a key it has seen."""
    posts, s = 0, Setup()

    def send(base: str, call: gateway.Call, timeout: float) -> Reply:
        nonlocal posts
        if call.method == "GET":
            return s.psp.send(base, call, timeout) if posts == 2 else Reply(404, {}, b"{}")
        posts += 1
        if posts == 1:
            s.psp.send(base, call, timeout)
            raise TimeoutError
        return Reply(status, {}, b"{}")

    s.gw._send = send
    assert s.pay()[0] == 504
    status_, body = s.pay()
    assert (status_, body["state"]) == (200, "captured")
    [spend] = [s.scrumple.store.get(r.intent.id) for r in s.results[:1]]
    assert spend and spend.state == "spent"


def test_an_answer_we_cannot_record_is_unclear_and_never_told_as_unpaid(s: Setup) -> None:
    def send(base: str, call: gateway.Call, timeout: float) -> Reply:
        r = s.psp.send(base, call, timeout)
        return Reply(r.status, {}, r.body[:-1] + b', "code": 1.5}')

    s.gw._send = send
    for _ in range(2):
        status, body = s.pay()
        assert (status, body["code"]) == (504, "outcome_unknown")
    assert len(s.psp.payments) == 1


@pytest.mark.parametrize("fault", ["timeout_after", "error_after", "garbage_after", "redirect"])
def test_without_a_status_call_it_stays_unknown_and_keeps_its_budget(fault: str) -> None:
    route = gateway.Route("/v1/payments", gateway.read_payment, gateway.write_payment,
                          gateway.payment_outcome)  # fmt: skip
    s = Setup(pay=route)
    s.psp.fault = fault
    for _ in range(3):
        status, body = s.pay(amount_minor=7000)
        assert (status, body["code"]) == (504, "outcome_unknown")
    assert len([c for c in s.psp.calls if c.method == "POST"]) == 1
    assert s.pay(amount_minor=7000, reference="INV-8")[0] == 402


def test_a_timeout_before_the_payment_is_unknown_and_then_safe_to_repeat(s: Setup) -> None:
    s.psp.fault = "timeout_before"
    assert s.pay()[0] == 504
    assert s.pay()[0] == 200
    assert len(s.psp.payments) == 1


def test_a_redirect_is_never_followed(s: Setup) -> None:
    s.psp.fault = "redirect"
    assert s.pay()[0] == 504
    assert set(s.psp.hits) == {"https://psp.example"}
    assert "location" not in s.last.headers


def test_an_echoed_key_never_reaches_the_agent(s: Setup) -> None:
    s.psp.fault = "echo"
    status, body = s.pay()
    assert (status, body["code"]) == (200, "withheld")
    assert s.last.headers["scrumple-receipt"]  # the agent still learns that it was paid
    assert s.send("GET", "/v1/echo")[1]["code"] == "withheld"


@pytest.mark.parametrize(
    "body",
    [
        '{"a": "sk_live_do/not+show_9f2c", "a": 1}',
        '{"sk_live_do/not+show_9f2c": 1}',
        '{"a": "SK_LIVE_DO/NOT+SHOW_9F2C"}',
        '{"a": "sk_live_do%2Fnot%2Bshow_9f2c"}',
        '{"a": "c2tfbGl2ZV9kby9ub3Qrc2hvd185ZjJj"}',
        '{"a": ["\\u0073k_live_do\\/not+show_9f2c"], "a": 1}',
    ],
)
def test_ways_to_hide_the_key_in_a_reply(body: str) -> None:
    s = Setup(send=lambda base, call, timeout: Reply(200, {}, body.encode()))
    assert s.send("GET", "/v1/invoices")[1]["code"] == "withheld"


def test_a_writer_that_fails_reserves_nothing() -> None:
    def write(_: object) -> bytes:
        raise KeyError("no such payee")

    s = Setup(pay=replace(gateway.PAYMENTS, write=write))
    assert s.pay()[1]["code"] == "gateway_error"
    assert s.scrumple.receipts == []


def test_a_charge_above_the_decision_is_counted_and_reported(
    s: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    s.psp.fault = "more"
    assert s.pay()[0] == 200
    assert s.results[-1].differences[0].amount_minor == 5700
    assert "did not do what was decided" in caplog.text
    assert s.pay(reference="INV-8", amount_minor=200)[0] == 402  # 99.00 of 100.00 is gone


@pytest.mark.parametrize("error", [RuntimeError(f"password {KEY}"), PayError("busy", "Try again")])
def test_a_fault_after_sending_is_never_told_as_a_refusal(
    s: Setup, error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> Any:
        raise error

    monkeypatch.setattr(s.scrumple.store, "commit", broken)
    status, body = s.pay()
    assert (status, body["code"]) == (504, "outcome_unknown")
    monkeypatch.setattr(s.scrumple.store, "append", broken)
    status, body = s.pay(reference="INV-8")  # nothing was sent this time
    assert (status, body["code"]) in ((500, "gateway_error"), (400, "busy"))
    assert KEY not in s.last.body.decode()


# The same over real sockets


@pytest.mark.parametrize("fault", ["hang", "drip", "huge", "hop"])
def test_a_provider_that_hangs_floods_or_redirects(fault: str) -> None:
    """The short deadline is the thing under test. The provider never answers within it."""
    s = Setup()
    with running(fake_psp.serve(s.psp)) as port:
        up = gateway.Upstream(f"http://127.0.0.1:{port}", s.gw._up.credential, timeout=0.25)
        s.gw._up, s.gw._send = up, gateway._http
        s.psp.fault = fault
        status, body = s.pay()
        s.psp.gate.set()
    assert (status, body["state"]) == (200, "captured")  # found again through the status call
    assert len(s.psp.payments) == 1
    assert "/v1/payouts" not in [c.path for c in s.psp.calls]


def test_the_deadline_holds_when_connecting_was_slow(monkeypatch: pytest.MonkeyPatch) -> None:
    """Connecting takes longer than the deadline, and then the answer's body never ends."""
    over, real = threading.Event(), socket.create_connection
    monkeypatch.setattr(http.client.socket, "create_connection",  # type: ignore[attr-defined]
                        lambda *a, **k: (over.wait(0.1), real(a[0], 5))[1])  # fmt: skip
    with socket.create_server(("127.0.0.1", 0)) as server:

        def answer() -> None:
            c, _ = server.accept()
            with c:
                c.sendall(b"HTTP/1.0 200 OK\r\n\r\n")
                while not over.wait(0.01):
                    try:
                        c.sendall(b"x")
                    except OSError:
                        return

        threading.Thread(target=answer, daemon=True).start()
        base = f"http://127.0.0.1:{server.getsockname()[1]}"
        cut = threading.Timer(10, over.set)  # without the fix, only this ends the call
        cut.start()
        with pytest.raises(OSError):
            gateway._http(base, gateway.Call("GET", "/"), 0.05)
        assert not over.is_set()
        over.set()
        cut.cancel()


def test_an_agent_over_http(s: Setup) -> None:
    with running(serve(s.gw)) as port:
        for body, want in ((BODY, 200), (BODY.replace(b"shop", b"evil"), 402)):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("POST", "/v1/payments", body, {"Authorization": f"Bearer {TOKEN}"})
            r = conn.getresponse()
            assert r.status == want
            assert r.getheader("Scrumple-Receipt")
            assert json.loads(r.read())
            conn.close()


@pytest.mark.parametrize(
    ("head", "want"),
    [
        ("Content-Length: 5\r\nContent-Length: 6", b" 400 "),
        ("Transfer-Encoding: chunked", b" 400 "),
        ("Content-Length: 5\r\nTransfer-Encoding: chunked", b" 400 "),
        ("Content-Length: -1", b" 400 "),
        ("Content-Length: +5", b" 400 "),
        ("Content-Length: 99999999", b" 413 "),
        ("Content-Length: 0", b" 400 "),
    ],
)
def test_requests_cannot_be_smuggled(s: Setup, head: str, want: bytes) -> None:
    """A second request follows each bad one. It must never be answered."""
    with running(serve(s.gw)) as port, socket.create_connection(("127.0.0.1", port), 5) as c:
        auth = f"Authorization: Bearer {TOKEN}"
        second = f"POST /v1/payments HTTP/1.1\r\n{auth}\r\nContent-Length: {len(BODY)}\r\n\r\n"
        first = f"POST /v1/payments HTTP/1.1\r\n{auth}\r\n{head}\r\nConnection: keep-alive\r\n\r\n"
        c.sendall(first.encode() + second.encode() + BODY)
        got = b""
        try:
            while part := c.recv(65536):
                got += part
        except ConnectionResetError:  # it closed with our second request unread
            pass
    assert want in got
    assert got.count(b"HTTP/1.0 ") == 1
    assert s.psp.calls == []
