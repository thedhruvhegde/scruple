"""The SDK's remote client against the real service, over a real socket."""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest
import uvicorn

from scruple.pay import Intent, Outcome, PayError, RemoteScrumple, parse, verify

from .api import World, intent


class Rail:
    name = "test"

    def __init__(self) -> None:
        self.paid: dict[str, Outcome] = {}

    def pay(self, i: Intent) -> Outcome:
        assert i.id not in self.paid, "paid twice"
        self.paid[i.id] = Outcome(i.id, "succeeded", i.amount_minor, i.currency, rail_ref="r")
        return self.paid[i.id]

    def status(self, intent_id: str) -> Outcome | None:
        return self.paid.get(intent_id)

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        raise NotImplementedError


@pytest.fixture(scope="module")
def served() -> Iterator[tuple[World, str]]:
    w = World(tenants=("acme",)).set_up()
    config = uvicorn.Config(w.app, host="127.0.0.1", port=0, log_level="error")
    server, sock = uvicorn.Server(config), config.bind_socket()
    thread = threading.Thread(target=server.run, args=([sock],), daemon=True)
    thread.start()
    yield w, f"http://127.0.0.1:{sock.getsockname()[1]}"
    server.should_exit = True
    thread.join(10)


def client(served: tuple[World, str]) -> RemoteScrumple:
    w, url = served
    key = w.tokens["acme", "agent"].get_secret_value()
    return RemoteScrumple(url, key, rail=Rail(), now=lambda: w.at)


def test_a_payment_goes_through_once_and_is_recorded(served: tuple[World, str]) -> None:
    w, _ = served
    pay, ask = client(served), parse(Intent, intent())
    first, second = pay.pay(ask), pay.pay(ask)
    assert first.paid and second.paid and first.receipt == second.receipt
    assert first.settled is not None and verify(first.settled, w.net.keys.signer.public)
    out = w.ok("eve", "GET", "/v1/authorizations/pay-1")
    assert (out["budget"], out["outcome"]["status"]) == ("spent", "succeeded")


def test_a_held_payment_waits_for_a_person(served: tuple[World, str]) -> None:
    w, _ = served
    pay, ask = client(served), parse(Intent, intent("pay-2", 30_000, "INV-2"))
    assert pay.pay(ask).decision.verdict == "hold"
    (hold,) = w.ok("ada", "GET", "/v1/holds")["items"]
    w.ok("ada", "POST", f"/v1/holds/{hold['id']}/approve", {})
    assert pay.pay(ask).paid


def test_a_refusal_keeps_its_code(served: tuple[World, str]) -> None:
    with pytest.raises(PayError) as e:
        client(served).authorize(parse(Intent, intent("pay-3", agent="other")))
    assert e.value.code == "wrong_agent"
