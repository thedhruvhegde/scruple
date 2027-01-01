"""The gateway as its two users see it: the agent that sends payments, and the payer who
runs it."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from typing import Any

import pytest

from scruple.connect import Ask, ConnectError, gateway
from scruple.connect.gateway import Call, Gateway, Reply, Upstream
from scruple.connect.model import Reading
from scruple.pay import Mandate, PayError, RemoteScrumple, Result, Scrumple, Term, verify

from .fake_psp import KEY, FakePSP

NOW = 1_798_761_600_000
TOKEN = "gw_agent_token_0123456789"
BASE = "https://psp.example"
GOOD: dict[str, Any] = {
    "payee": "shop.example", "amount_minor": 4200, "currency": "USD", "rail": "card",
    "reference": "INV-7", "memo": "two chairs",
}  # fmt: skip


class Setup:
    """One payer with a 100.00 budget, one gateway and one fake provider."""

    def __init__(self, mode: Any = "enforce", send: Any = None, base: str = BASE, **up: Any):
        self.psp, self.results = FakePSP(), list[Result]()
        mandate = Mandate("m-1", "acme", "agent-1", "USD", 9000, 10_000, NOW - 1, NOW + 10**9,
                          ask_over_minor=8000, payees=("shop.example", "two.example"))  # fmt: skip

        self.scrumple = Scrumple(mandate, mode=mode, now=lambda: NOW,
                                 on_result=self.results.append)  # fmt: skip
        up = {"reads": ("/v1/invoices", "/v1/invoices/{id}", "/v1/echo"), **up}
        self.gw = Gateway(self.scrumple, Upstream(base, ("Authorization", f"Bearer {KEY}"), **up),
                          lambda _: Ask("agent-1", "m-1", NOW), TOKEN,
                          send or self.psp.send)  # fmt: skip

    def pay(self, body: Any = None, **changes: Any) -> tuple[int, dict[str, Any]]:
        raw = body if isinstance(body, bytes) else json.dumps({**GOOD, **changes}).encode()
        return self.send("POST", "/v1/payments", raw)

    def send(self, method: str, path: str, body: bytes = b"", **headers: str) -> tuple[int, Any]:
        r = self.gw.handle(
            Call(method, path, {"authorization": f"Bearer {TOKEN}", **headers}, body)
        )
        self.last = r
        return r.status, json.loads(r.body)


@pytest.fixture
def s() -> Setup:
    return Setup()


def test_an_approved_payment_is_sent_with_the_real_key_and_a_receipt_comes_back(s: Setup) -> None:
    status, body = s.pay()
    assert (status, body["state"], body["amount_minor"]) == (200, "captured", 4200)
    [call] = s.psp.calls
    assert call.headers["Authorization"] == f"Bearer {KEY}"
    assert json.loads(call.body) == GOOD
    receipt = s.scrumple.receipts[0]
    assert s.last.headers["scrumple-receipt"] == receipt.digest
    assert s.last.headers["scrumple-verdict"] == "approve"
    assert verify(receipt, s.scrumple.signer.public)
    assert call.headers["Idempotency-Key"] == receipt.body["intent"]["id"]


def test_a_stopped_payment_never_leaves_and_says_why(s: Setup) -> None:
    status, body = s.pay(payee="evil.example")
    assert (status, body["code"]) == (402, "stopped")
    assert body["reasons"] == ["The mandate does not allow this payee"]
    assert body["receipt"] == s.last.headers["scrumple-receipt"]
    assert s.psp.calls == []


def test_a_held_payment_goes_through_after_a_person_says_yes(s: Setup) -> None:
    status, body = s.pay(amount_minor=8500)
    assert (status, body["code"]) == (202, "held")
    assert s.psp.calls == []
    s.scrumple.approve(s.results[-1], by="maria")
    assert s.pay(amount_minor=8600)[0] == 202  # the yes was for another amount
    assert s.pay(amount_minor=8500)[0] == 200


def test_sending_the_same_payment_twice_pays_once(s: Setup) -> None:
    first, again = s.pay()[1], s.pay(memo="other words")[1]
    assert first == again
    assert len(s.psp.payments) == 1


def test_a_declined_payment_is_told_apart_from_a_stopped_one(s: Setup) -> None:
    status, body = s.pay(method="empty")
    assert (status, body["state"]) == (402, "declined")
    assert s.last.headers["scrumple-verdict"] == "approve"
    assert s.pay(amount_minor=7900, reference="INV-8")[0] == 200  # its budget came back


def test_reads_pass_through_and_nothing_else_does(s: Setup) -> None:
    assert s.send("GET", "/v1/invoices")[1]["data"][0]["id"] == "INV-7"
    assert s.send("GET", "/v1/invoices/INV-7")[0] == 404  # the provider's own answer
    status, body = s.send("GET", "/v1/customers")
    assert (status, body["code"]) == (404, "not_allowed")
    assert "POST /v1/payments" in body["fix"]
    assert [c.path for c in s.psp.calls] == ["/v1/invoices", "/v1/invoices/INV-7"]


def test_watch_mode_pays_and_still_shows_the_verdict() -> None:
    s = Setup(mode="watch")
    assert s.pay(payee="evil.example")[0] == 200
    assert s.last.headers["scrumple-verdict"] == "stop"


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"amount_minor": "4200"}, "amount"),
        ({"amount_minor": 0}, "amount"),
        ({"amount_minor": 42.5}, "amount"),
        ({"currency": "ZZZ"}, "currency"),
        ({"payee": None}, "bad_field"),
        ({"reference": None}, "no_payment_id"),
        ({"memo": "4242 4242 4242 4242"}, "card_number"),
        ({"amount": 1}, "unknown_field"),
    ],
)
def test_a_body_we_cannot_judge_is_refused(s: Setup, change: dict[str, Any], code: str) -> None:
    status, body = s.pay(**change)
    assert (status, body["code"]) == (400, code)
    assert s.psp.calls == []
    assert "4242" not in s.last.body.decode()


def test_every_field_an_agent_may_send_is_judged_or_free_text() -> None:
    full = {**GOOD, "method": "m", "account": "ba_x", "checkout": "co_1", "plan": "monthly"}
    assert set(full) == set(gateway.FIELDS)
    intent = gateway.read_payment(json.dumps(full).encode(), Ask("a", "m", NOW)).intent
    assert json.loads(gateway.write_payment(intent)) == full
    for name in set(full) - {"memo"}:
        other = {**full, name: 1 if name == "amount_minor" else "EUR"}
        changed = gateway.read_payment(json.dumps(other).encode(), Ask("a", "m", NOW)).intent
        assert changed.bound() != intent.bound(), name


@pytest.mark.parametrize(
    ("base", "token"),
    [("http://psp.example", TOKEN), ("https://u:p@psp.example", TOKEN), ("ftp://x", TOKEN),
     (BASE + "?a=1", TOKEN), (BASE, "short"), (BASE, KEY)],
)  # fmt: skip
def test_unsafe_settings_are_refused(base: str, token: str) -> None:
    up = Upstream(base, ("Authorization", f"Bearer {KEY}"))
    with pytest.raises(ConnectError):
        Gateway(Setup().scrumple, up, lambda _: Ask("a", "m", NOW), token)
    assert KEY not in repr(up)


def test_the_gateway_does_not_refund(s: Setup) -> None:
    with pytest.raises(PayError, match="Refund at the API"):
        s.gw.refund("x", 1, "k")


def test_the_log_has_no_bodies_and_no_keys(s: Setup, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    s.pay()
    s.pay(reference="INV-9", memo="secret plan", payee="evil.example")
    s.send("GET", "/v1/echo")
    s.send("GET", "/v1/" + TOKEN)
    s.pay(b"{broken secret plan")
    assert "approve succeeded" in caplog.text
    for secret in (KEY, TOKEN, "secret plan", "evil.example", "4200"):
        assert secret not in caplog.text


def test_a_reply_that_is_not_json_is_not_passed_on() -> None:
    s = Setup(send=lambda base, call, timeout: Reply(200, {}, b"<html>"))
    assert s.send("GET", "/v1/invoices")[0] == 502


@pytest.mark.parametrize(
    ("state", "want"),
    [("authorized", ("authorized", 40)), ("captured", ("succeeded", 30)),
     ("submitted", ("pending", 50)), ("declined", ("failed", 50)), ("expired", ("voided", 50)),
     ("returned", ("refunded", 20))],
)  # fmt: skip
def test_the_amount_is_what_moved_and_not_what_was_asked(state: str, want: Any) -> None:
    row = {"id": "p", "state": state, "currency": "USD", "amount_minor": 50,
           "authorized_minor": 40, "taken_minor": 30, "refunded_minor": 20}  # fmt: skip
    o = gateway.payment_outcome(Reply(200, {}, json.dumps(row).encode()), "k")
    assert (o.status, o.amount_minor) == want


def test_terms_in_the_message_are_judged_or_the_call_is_refused() -> None:
    def read(data: bytes, ask: Ask) -> Reading:
        limit = Term("amount", "at_most", 4000, "principal", "signed", "The signed limit is 40.00")
        return Reading("x", "1", gateway.read_payment(data, ask).intent, (limit,))

    route = replace(gateway.PAYMENTS, read=read)
    s = Setup(pay=route)
    assert s.pay()[1]["reasons"] == ["The signed limit is 40.00"]
    remote = RemoteScrumple("https://network.example", "sk_0123456789abcdef")
    up = Upstream(BASE, ("Authorization", f"Bearer {KEY}"), route)
    s.gw = Gateway(remote, up, lambda _: Ask("agent-1", "m-1", NOW), TOKEN, s.psp.send)
    assert s.pay()[1]["code"] == "terms_not_sent"
    assert s.psp.calls == []
