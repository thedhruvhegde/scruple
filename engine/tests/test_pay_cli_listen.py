"""Webhooks from `scrumple listen`, received by a real HTTP server on this machine."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from scruple.pay import Mandate, Scrumple
from scruple.pay.adapters import Fields, Gate
from scruple.pay.cli import listen
from scruple.pay.cli.project import CliError


class Hook(BaseHTTPRequestHandler):
    got: list[tuple[dict[str, str], bytes]]
    answers: list[int]

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["content-length"]))
        self.got.append(({k.lower(): v for k, v in self.headers.items()}, body))
        self.send_response(self.answers.pop(0) if self.answers else 204)
        self.send_header("location", "/elsewhere")
        self.end_headers()

    def log_message(self, *_: Any) -> None:
        pass


@pytest.fixture
def hook() -> Iterator[tuple[str, type[Hook]]]:
    class Mine(Hook):
        got, answers = [], []

    server = HTTPServer(("127.0.0.1", 0), Mine)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/hook", Mine
    server.shutdown()
    server.server_close()


def history() -> Scrumple:
    m = Mandate("m", "you", "bot", "USD", 1000, 5000, 0, 2**45, payees=("Acme",))
    pay = Scrumple(m)
    gate = Gate(pay, Fields("amount", "payee"))
    gate.call({"amount": 5, "payee": "Acme"}, lambda: "ok")
    gate.call({"amount": 5, "payee": "Else"}, lambda: "ok")
    return pay


KEY = "whsec_" + base64.b64encode(b"k" * 32).decode()


def test_each_receipt_arrives_signed_and_in_order(hook: tuple[str, type[Hook]]) -> None:
    url, server = hook
    pay = history()
    said: list[str] = []
    assert listen.deliver(pay.receipts, url, KEY, say=said.append)
    kinds = [json.loads(b)["type"] for _, b in server.got]
    assert kinds == ["authorization.approved", "outcome.recorded", "authorization.stopped"]
    for headers, body in server.got:
        text = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode() + body
        mac = hmac.new(b"k" * 32, text, hashlib.sha256).digest()
        assert headers["webhook-signature"] == "v1," + base64.b64encode(mac).decode()
    assert len({h["webhook-id"] for h, _ in server.got}) == 3
    assert json.loads(server.got[0][1])["data"]["receipt"] == pay.receipts[0].to_dict()


def test_the_signature_is_the_one_in_the_standard() -> None:
    # the worked example the Standard Webhooks libraries test themselves with
    key = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
    got = listen.sign(key, "msg_p5jXN8AQM9LWM0D4loKWxJek", 1614265330, b'{"test": 2432232314}')
    assert got == "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="


def test_it_tries_again_then_says_so(hook: tuple[str, type[Hook]]) -> None:
    url, server = hook
    one = history().receipts[:1]
    waits: list[float] = []
    server.answers.extend([500, 200])
    assert listen.deliver(one, url, KEY, sleep=waits.append, say=lambda _: None)
    assert waits == [1]
    server.answers.extend([302, 302, 302])  # a redirect is not followed
    said: list[str] = []
    assert not listen.deliver(one, url, KEY, sleep=waits.append, say=said.append)
    assert "302  gave up" in said[0]
    assert len(server.got) == 5
    assert listen.post("http://127.0.0.1:1/hook", {}, b"") == 0
    said.clear()
    many, nobody = history().receipts, "http://127.0.0.1:1/hook"
    assert not listen.deliver(many, nobody, KEY, sleep=waits.append, say=said.append)
    assert "3 receipt(s) were not sent" in said[-1]


@pytest.mark.parametrize("url", ["localhost:3000", "file:///etc/passwd", "http://"])
def test_only_web_addresses(url: str) -> None:
    with pytest.raises(CliError):
        listen.check_url(url)
