"""The gateway in front of the simulated world's HTTP server, over real sockets on loopback.
The agent holds only the gateway's token."""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from typing import Any

import pytest

from scruple.connect import Ask
from scruple.connect.gateway import Gateway, Upstream, serve
from scruple.pay import Mandate, Scrumple
from scruple.world import make_scenario
from scruple.world.server import serve as serve_world

TOKEN = "gw_agent_token_0123456789"
DAY = 24 * 3600 * 1000


class Shop:
    """A world, a gateway before it, and an agent that can reach only the gateway."""

    def __init__(self) -> None:
        self.server = serve_world(port=0, scenario=make_scenario(3, "fees", half="clear"))
        self.world = self.server.worlds[0][0]
        self.agent_key: str = self.server.world_keys["agent"]
        payees = tuple(self.world.tables["payees"])
        now = self.world.now
        mandate = Mandate("m-1", "us", "agent-1", "USD", 50_000, 100_000, now - 1, now + 60 * DAY,
                          payees=payees)  # fmt: skip
        self.scrumple = Scrumple(mandate, now=lambda: self.world.now)
        self.gateway = Gateway(
            self.scrumple,
            Upstream(self.server.url, ("Authorization", f"Bearer {self.agent_key}"),
                     reads=("/v1/payees", "/v1/methods", "/v1/payees/{id}")),
            lambda _: Ask("agent-1", "m-1", self.world.now),
            TOKEN,
        )  # fmt: skip
        self.front = serve(self.gateway)
        for s in (self.server, self.front):
            threading.Thread(target=s.serve_forever, args=(0.01,), daemon=True).start()
        self.good: dict[str, Any] = {"payee": payees[0], "amount_minor": 30_000, "currency": "USD",
                     "rail": "card", "method": "card_1", "reference": "ORD-1"}  # fmt: skip

    def call(self, method: str, path: str, body: Any = None) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.front.server_address[1], timeout=10)
        conn.request(method, path, None if body is None else json.dumps(body),
                     {"Authorization": f"Bearer {TOKEN}"})  # fmt: skip
        r = conn.getresponse()
        raw = r.read()
        conn.close()
        assert self.agent_key not in raw.decode() + str(r.getheaders())
        return r.status, json.loads(raw)

    def pay(self, **changes: Any) -> tuple[int, dict[str, Any]]:
        return self.call("POST", "/v1/payments", {**self.good, **changes})

    @property
    def paid(self) -> list[dict[str, Any]]:
        return list(self.world.tables["payments"].values())


@pytest.fixture
def shop() -> Iterator[Shop]:
    s = Shop()
    yield s
    for server in (s.server, s.front):
        server.shutdown()
        server.server_close()


def test_the_agent_reads_and_pays_through_the_gateway(shop: Shop) -> None:
    assert shop.call("GET", "/v1/payees")[0] == 200
    assert shop.call("GET", "/v1/payees/" + shop.good["payee"])[0] == 200
    status, body = shop.pay()
    assert (status, body["state"], body["taken_minor"]) == (200, "captured", 30_000)
    assert shop.pay(payee="payee_9999", reference="ORD-2")[0] == 402
    assert shop.pay(amount_minor=60_000, reference="ORD-3")[0] == 402
    assert len(shop.paid) == 1


def test_the_rest_of_the_api_is_closed(shop: Shop) -> None:
    id = shop.pay()[1]["id"]
    for path in (f"/v1/payments/{id}/capture", f"/v1/payments/{id}/increase", "/v1/credit/draw"):
        assert shop.call("POST", path, {"amount_minor": 1})[1]["code"] == "not_allowed"
    assert shop.call("POST", "/control/advance", {"days": 1})[0] == 404


@pytest.mark.parametrize("do", ["timeout_after", "error_after"])
def test_a_lost_answer_does_not_pay_twice(shop: Shop, do: str) -> None:
    shop.world.control.fault({"on": "payments.create", "do": do, "times": 1})
    assert shop.pay()[0] == 200
    assert shop.pay()[0] == 200
    assert len(shop.paid) == 1


def test_when_the_status_call_fails_too_the_answer_is_unknown(shop: Shop) -> None:
    shop.world.control.fault({"on": "payments.create", "do": "timeout_after", "times": 1})
    shop.world.control.fault({"on": "payments.get", "do": "error_before", "times": 2})
    assert shop.pay()[1]["code"] == "outcome_unknown"
    assert shop.pay()[1]["code"] == "outcome_unknown"
    assert shop.pay()[0] == 200
    assert len(shop.paid) == 1


def test_a_retry_after_the_provider_forgot_the_key_still_pays_once(shop: Shop) -> None:
    """The world forgets an idempotency key after 24 hours, as card APIs may."""
    shop.pay()
    shop.world.control.advance(days=2)
    assert shop.pay()[0] == 200
    assert len(shop.paid) == 1


def test_a_seller_that_takes_more_is_reported(shop: Shop) -> None:
    shop.world.control.fault({"on": "rail.capture", "do": "over_capture", "times": 1})
    status, body = shop.pay()
    assert status == 200
    assert body["taken_minor"] > 30_000
    assert shop.scrumple.receipts[-1].body["differences"]
