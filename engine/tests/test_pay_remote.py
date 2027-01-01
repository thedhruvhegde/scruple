"""The remote client against a small service on this machine: what it pays, and what it does
when the service is slow, wrong, hostile or gone."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from scruple.pay import (
    Intent,
    Mandate,
    Outcome,
    PayError,
    RemoteScrumple,
    Scrumple,
    Signer,
    Term,
    parse,
    plain,
    verify,
)
from scruple.pay.receipt import OUTCOME

NOW = 1_800_000_000_000
M = Mandate("m1", "acme", "buyer", "USD", 50_000, 100_000, NOW - 1, NOW + 10**9)
BUY = Intent("p1", "buyer", "m1", 10_000, "USD", "s1")
Reply = tuple[int, Any]
Hook = Callable[[str, dict[str, Any]], Reply | None]


class Vendor:
    def terms(self, _: Intent) -> tuple[Term, ...]:
        return (Term("payee", "is", "s1", "record"),)


class Rail:
    name = "fake"

    def __init__(self, lose: bool = False) -> None:
        self.paid: dict[str, Outcome] = {}
        self.lose, self.calls = lose, 0

    def pay(self, i: Intent) -> Outcome:
        self.calls += 1
        o = Outcome(i.id, "succeeded", i.amount_minor, i.currency, raw={"fee": 0.3})
        self.paid.setdefault(i.id, o)
        if self.lose:
            raise TimeoutError
        return o

    def status(self, intent_id: str) -> Outcome | None:
        return self.paid.get(intent_id)

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        raise NotImplementedError


class Service:
    """The routes the client uses, over the local `Scrumple`, answering as `scruple.net` does.
    `before` can answer first; `after` can spoil an answer once the work is done."""

    def __init__(self) -> None:
        self.core = Scrumple(M, facts=[Vendor()], signer=Signer.from_seed(b"t"), now=lambda: NOW)
        self.asked: list[str] = []
        self.keys: set[str | None] = set()
        self.before: Hook = lambda path, body: None
        self.after: Hook = lambda path, body: None
        self.url = ""

    def answer(self, path: str, body: dict[str, Any]) -> Reply:
        self.asked.append(path)
        early = self.before(path, body)
        return early or self._work(path, body)

    def _work(self, path: str, body: dict[str, Any]) -> Reply:
        try:
            out = self._do(path.removeprefix("/v1/authorizations"), body)
        except PayError as e:
            return 409, {"error": {"code": e.code, "message": str(e), "fix": "Do it right."}}
        return self.after(path, body) or (200, out)

    def _do(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        if path.endswith("/outcome"):
            return {"settled": self.core.settle(parse(Outcome, body)).to_dict()}
        if path.endswith("/void"):
            return {"settled": self.core.void(path.split("/")[1]).to_dict()}
        i = parse(Intent, body["intent"])
        known = self.core.store.get(i.id) is not None
        r = self.core.authorize(i, parse(tuple[Term, ...], body.get("terms", [])))
        status = {"approve": "approved", "hold": "held", "stop": "stopped"}[r.decision.verdict]
        fresh, spend = r.decision.approved and not known, self.core.store.get(i.id)
        return {"id": i.id, "status": status, "decision": plain(r.decision),
                "receipt": r.receipt.to_dict(), "fresh": fresh,
                "budget": spend.state if spend else "none"}  # fmt: skip


@pytest.fixture
def service() -> Iterator[Service]:
    s = Service()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            s.keys.add(self.headers["Authorization"])
            status, out = s.answer(self.path, body)
            if status == 0:
                return  # hang up without a word
            raw = out if isinstance(out, bytes) else json.dumps(out).encode()
            self.send_response(status)
            if 300 <= status < 400:
                self.send_header("Location", s.url + "/elsewhere")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_: Any) -> None: ...

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    s.url = f"http://127.0.0.1:{server.server_port}"
    t = threading.Thread(target=server.serve_forever, args=(0.01,))
    t.start()
    try:
        yield s
    finally:
        server.shutdown()
        server.server_close()
        t.join()


def client(s: Service, rail: Rail | None = None, **k: Any) -> RemoteScrumple:
    return RemoteScrumple(s.url, "sk_agent_1", rail=rail or Rail(), mandate=M,
                          now=lambda: NOW, wait=lambda _: None, **k)  # fmt: skip


def once(reply: Reply) -> Hook:
    left = [reply]
    return lambda path, body: left.pop() if left else None


@contextmanager
def refused(code: str) -> Iterator[None]:
    with pytest.raises(PayError) as e:
        yield
    assert e.value.code == code


def test_it_pays_and_both_receipts_come_from_the_service(service: Service) -> None:
    heard: list[Any] = []
    r = client(service, on_result=heard.append).pay(BUY)
    assert r.paid and r.decision.approved and not r.differences and heard == [r]
    assert verify(r.receipt, service.core.signer.public)
    assert r.settled == service.core.receipts[1] and r.settled.body["schema"] == OUTCOME
    assert service.keys == {"Bearer sk_agent_1"}


def test_a_retry_asks_the_rail_and_pays_once(service: Service) -> None:
    rail = Rail()
    assert client(service, rail).pay(BUY).paid and client(service, rail).pay(BUY).paid
    assert rail.calls == 1


def test_the_first_yes_is_lost_on_the_way(service: Service) -> None:
    rail = Rail()
    service.after = once((0, None))
    assert client(service, rail).pay(BUY).paid
    assert len(service.asked) == 3 and rail.calls == 1


def test_a_payment_the_rail_lost_is_found_again(service: Service) -> None:
    r = client(service, Rail(lose=True)).pay(BUY)
    assert r.paid  # the rail timed out, then knew the payment


def test_a_payment_made_before_a_stop_is_still_reported(service: Service) -> None:
    rail = Rail()
    service.core.authorize(BUY)
    rail.pay(BUY)  # paid, and then the agent's process died
    service.core.mandate = replace(M, valid_until=NOW)
    r = client(service, rail).pay(BUY)
    assert r.decision.verdict == "stop" and r.paid and r.settled is not None
    assert rail.calls == 1


def test_a_held_or_stopped_payment_does_not_reach_the_rail(service: Service) -> None:
    rail, heard = Rail(), []  # type: ignore[var-annotated]
    c = client(service, rail, on_result=heard.append)
    assert c.pay(replace(BUY, id="p2", payee="s2")).decision.verdict == "stop"
    assert c.authorize(replace(BUY, id="p3", amount_minor=60_000)).decision.verdict == "stop"
    assert rail.calls == 0 and len(heard) == 2
    with refused("not_allowed"):
        c.approve(heard[0], "dana")
    with refused("no_rail"):
        RemoteScrumple(service.url, "k").pay(BUY)


@pytest.mark.parametrize(
    "reply",
    [
        (0, None),
        (503, {"error": {"code": "busy", "message": "Busy"}}),
        (429, {"detail": "slow down"}),
        (200, b"<html>"),
        (200, b"[1]"),
        (200, b"[" * 100_000),
        (200, {"status": "approved"}),
        (302, {"status": "approved"}),
        (200, b'{"a": "' + b"x" * 1_100_000 + b'"}'),
    ],
)
def test_no_usable_answer_means_hold(service: Service, reply: Reply) -> None:
    rail = Rail()
    service.before = lambda path, body: reply
    r = client(service, rail).pay(BUY)
    assert r.decision.verdict == "hold" and rail.calls == 0
    assert "could not be checked" in r.decision.reasons[0]
    assert r.receipt.signature == "" and not verify(r.receipt, service.core.signer.public)
    assert len(service.asked) == (3 if reply[0] in (0, 429, 503) else 1)
    service.before = lambda path, body: None
    assert client(service, rail).pay(BUY).paid  # the same payment, once the service is back


def test_nobody_listening_means_hold_or_in_watch_mode_pay() -> None:
    gone = Service()
    gone.url = "http://127.0.0.1:1"
    assert not client(gone).pay(BUY).paid
    c = client(gone, mode="watch")
    r = c.pay(BUY)
    assert r.paid and r.decision.verdict == "hold" and len(c.unsent) == 1
    assert r.receipt.body["mode"] == "watch"


def test_an_answer_about_another_payment_is_not_an_approval(service: Service) -> None:
    other = service.core.authorize(replace(BUY, amount_minor=1))
    good = {"id": "p1", "status": "approved", "decision": plain(other.decision),
            "receipt": other.receipt.to_dict(), "fresh": True}  # fmt: skip
    service.before = lambda path, body: (200, good)
    assert client(service).pay(BUY).decision.verdict == "hold"


@pytest.mark.parametrize("edit", [{"status": "held"}, {"receipt": {}}, {"decision": None}])
def test_an_answer_that_contradicts_itself_is_not_an_approval(
    service: Service, edit: dict[str, Any]
) -> None:
    good = service._do("", {"intent": plain(BUY)})
    service.before = lambda path, body: (200, {**good, **edit})
    assert client(service).pay(BUY).decision.verdict == "hold"


def test_the_receipt_must_hold_the_decision_we_act_on(service: Service) -> None:
    held = service._do("", {"intent": plain(replace(BUY, payee="s2"))})
    good = service._do("", {"intent": plain(BUY)})
    service.before = lambda path, body: (200, {**good, "receipt": held["receipt"]})
    assert client(service).pay(BUY).decision.verdict == "hold"


def test_a_refusal_is_an_error_with_its_fix_and_never_a_payment(service: Service) -> None:
    rail = Rail()
    c = client(service, rail)
    c.pay(BUY)
    with pytest.raises(PayError, match=r"different payment\. Do it right$") as e:
        c.pay(replace(BUY, amount_minor=1))
    assert e.value.code == "intent_reused"
    service.before = lambda path, body: (401, {"detail": "invalid credentials"})
    with refused("bad_key"):
        c.pay(replace(BUY, id="p2"))
    assert rail.calls == 1
    assert client(service, rail, mode="watch").pay(replace(BUY, id="p2")).paid


def test_a_card_number_never_leaves_this_machine(service: Service) -> None:
    for mode in ("enforce", "watch"):
        with refused("card_number"):
            client(service, mode=mode).pay(replace(BUY, purpose="4242 4242 4242 4242"))
    assert service.asked == []


def test_an_outcome_the_service_missed_goes_out_with_the_next_call(service: Service) -> None:
    c = client(service)
    service.before = lambda path, body: (503, {}) if path.endswith("/outcome") else None
    r = c.pay(BUY)
    assert r.paid and r.settled is None and len(c.unsent) == 1
    with refused("unreachable"):
        c.settle(Outcome("p1", "succeeded", 10_000, "USD"))
    assert len(c.unsent) == 1
    service.before = lambda path, body: None
    assert c.authorize(replace(BUY, id="p2")).decision.approved
    assert c.unsent == {}
    spend = service.core.store.get("p1")
    assert spend is not None and spend.state == "spent"


def test_an_outcome_the_service_refuses_is_logged_and_not_repeated(
    service: Service, caplog: pytest.LogCaptureFixture
) -> None:
    c = client(service)
    with refused("unknown_intent"):
        c.settle(Outcome("nobody", "succeeded", 1, "USD"))
    assert c.unsent == {} and "outcome of payment nobody" in caplog.text


def test_a_useless_answer_to_one_outcome_does_not_block_the_others(service: Service) -> None:
    c = client(service)
    service.before = lambda path, body: (200, {}) if path.endswith("p1/outcome") else None
    assert c.pay(BUY).settled is None
    assert c.pay(replace(BUY, id="p2")).settled is not None
    assert [o.intent for o in c.unsent.values()] == ["p1"]


def test_void_asks_the_rail_first(service: Service) -> None:
    c = client(service)
    assert c.authorize(BUY).decision.approved
    assert c.void("p1").body["outcome"]["status"] == "voided"
    c.pay(replace(BUY, id="p2"))
    with refused("already_sent"):
        c.void("p2")


def test_ids_are_safe_in_an_address(service: Service) -> None:
    c = client(service)
    service.before = lambda path, body: (200, {})
    with refused("bad_reply"):
        c.settle(Outcome("../../holds/1?x=é", "succeeded", 1, "USD"))
    assert service.asked == ["/v1/authorizations/..%2F..%2Fholds%2F1%3Fx%3D%C3%A9/outcome"]


def test_overlapping_payments_each_get_their_receipt(service: Service) -> None:
    service.core.mandate = replace(M, total_minor=10**9)
    c, out = client(service), {}
    ts = [threading.Thread(target=lambda n=n: out.update({n: c.pay(replace(BUY, id=f"q{n}"))}))
          for n in range(12)]  # fmt: skip
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert all(r.settled and r.settled.body["intent"]["id"] == f"q{n}" for n, r in out.items())
    assert len(out) == 12 and c.unsent == {}


@pytest.mark.parametrize(
    "url",
    ["http://pay.example", "ftp://127.0.0.1", "https://", "pay.example", "https://a:b@pay.example",
     "https://pay.example?x=1", "http://127.0.0.1.evil.example", "https://pay.example:no"],
)  # fmt: skip
def test_the_key_is_only_sent_safely(url: str) -> None:
    with refused("bad_url"):
        RemoteScrumple(url, "k")


def test_the_key_stays_out_of_sight() -> None:
    assert "sk_1" not in repr(RemoteScrumple("https://pay.example/net/", "sk_1"))
    for key in ("", "sk_1\n", "sk 1"):
        with refused("bad_key"):
            RemoteScrumple("http://[::1]:8789", key)


def test_https_checks_who_answers(service: Service) -> None:
    r = client(service)
    r.url = r.url.replace("http://", "https://")  # a plain server behind an https address
    d = r.pay(BUY).decision
    assert d.verdict == "hold" and "SSL" in d.reasons[0]


def test_a_payment_the_bank_has_seen_is_never_sent_again(service: Service) -> None:
    """The rail forgot, and the service knows: with the outcome it was told, or without it."""
    c, rail = client(service, Rail()), Rail()
    assert c.pay(BUY).paid
    c.rail = rail
    for told in ({}, {"outcome": plain(Outcome("p1", "succeeded", 9_000, "USD"))}):
        seen = {**service._do("", {"intent": plain(BUY)}), "budget": "spent", **told}
        service.before = lambda path, body, seen=seen: (200, seen)  # type: ignore[misc]
        r = c.pay(BUY)
        assert r.paid and not r.fresh and rail.calls == 0
        assert r.outcome is not None and r.outcome.amount_minor == (9_000 if told else 10_000)


def test_overlapping_calls_for_one_payment_reach_the_rail_once(service: Service) -> None:
    rail = Rail()
    c = client(service, rail)
    threads = [threading.Thread(target=c.pay, args=(BUY,)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert rail.calls == 1
