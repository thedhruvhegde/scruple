"""Whole stories through the adapters and the command line, from bugs that were found by using
them."""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from scruple.pay import Intent, MemoryStore, Outcome, PayError, RemoteScrumple
from scruple.pay.adapters import Fields, Gate, mcp
from scruple.pay.cli.source import provider_calls, read, tools
from tests.pay_conformance import Ledger, gate, invoice
from tests.test_pay_remote import M, Service
from tests.test_pay_remote import service as service

FIELDS = Fields("amount_cents", "supplier", None, "invoice_id")


def remote(service: Service, **k: Any) -> Gate:
    return Gate(RemoteScrumple(service.url, "key", mandate=M), FIELDS, **k)


def pay(g: Gate, ledger: Ledger, call: dict[str, Any]) -> str:
    return str(g.call(call, lambda: ledger.pay_invoice(**call)).answer)


@pytest.fixture
def ledger(tmp_path: Path) -> Ledger:
    return Ledger(tmp_path / "sent.txt")


def test_a_declined_payment_can_be_made_later_and_once(ledger: Ledger) -> None:
    g = gate(MemoryStore())

    def declined() -> None:
        raise PayError("declined", "no funds")

    assert "Nothing was paid" in str(g.call(invoice(), declined).answer)
    assert "sent" in pay(g, ledger, invoice())
    assert "already paid" in pay(g, ledger, invoice())
    assert len(ledger.lines) == 1


def test_through_the_network_service_one_invoice_pays_once(
    service: Service, ledger: Ledger
) -> None:
    assert "sent" in pay(remote(service), ledger, invoice())
    pay(remote(service), ledger, invoice())
    assert len(ledger.lines) == 1


def test_an_unreachable_service_is_not_called_a_hold_for_a_person(ledger: Ledger) -> None:
    down = RemoteScrumple("http://127.0.0.1:1", "key", mandate=M, tries=1)
    r = Gate(down, FIELDS).call(invoice(), lambda: ledger.pay_invoice(**invoice()))
    assert (r.verdict, r.code, ledger.lines) == ("hold", "unreachable", [])
    assert "Try the same payment again" in r.text
    assert "approve" not in r.text


def test_two_identical_calls_at_once_through_the_service_pay_once(
    service: Service, ledger: Ledger
) -> None:
    done: dict[str, Outcome] = {}
    both_asked = threading.Barrier(2, timeout=1)

    def status(intent: Intent) -> Outcome | None:
        return done.get(intent.id)

    def tool() -> str:
        # the provider is slow: the other call comes while this one is being sent
        with contextlib.suppress(threading.BrokenBarrierError):
            both_asked.wait()
        ledger.pay_invoice(**invoice())
        return "sent"

    g = remote(service, status=status)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: g.call(invoice(), tool), range(2)))
    assert len(ledger.lines) == 1


def test_the_proxy_does_not_serve_when_a_named_tool_is_missing() -> None:
    """The model would otherwise pay through the real tool with no check, in enforce mode."""
    reached: list[dict[str, Any]] = []

    async def story() -> None:
        to_proxy: asyncio.Queue[bytes] = asyncio.Queue()
        from_server: asyncio.Queue[bytes] = asyncio.Queue()
        out: asyncio.Queue[bytes] = asyncio.Queue()

        async def up(line: bytes) -> None:
            reached.append(m := json.loads(line))
            result = {"tools": [{"name": "pay_invoice"}]} if m["method"] == "tools/list" else {}
            reply = {"jsonrpc": "2.0", "id": m["id"], "result": result}
            await from_server.put(json.dumps(reply).encode() + b"\n")

        proxy = asyncio.create_task(
            mcp.proxy({"pay_invoise": gate()}, to_proxy.get, out.put, from_server.get, up)
        )
        params = {"name": "pay_invoice", "arguments": invoice(account="US9")}
        for n, (method, p) in enumerate((("tools/list", {}), ("tools/call", params))):
            m = {"jsonrpc": "2.0", "id": n, "method": method, "params": p}
            await to_proxy.put(json.dumps(m).encode() + b"\n")
            with_reply = asyncio.create_task(out.get())
            await asyncio.wait([with_reply, proxy], return_when=asyncio.FIRST_COMPLETED)
            if proxy.done():
                break
        await to_proxy.put(b"")
        await asyncio.wait([proxy])

    asyncio.run(asyncio.wait_for(story(), 10))
    assert [m for m in reached if m["method"] == "tools/call"] == []


def test_every_signed_outcome_names_its_currency(ledger: Ledger) -> None:
    store, lost = MemoryStore(), invoice("INV-2")
    for _ in range(2):
        pay(gate(store), ledger, invoice())
        gate(store, status=lambda _: None).call(lost, lambda: 1 / 0)
    ids = {r.body["intent"]["id"] for r in store.receipts() if "intent" in r.body}
    outcomes = [o for i in ids for r in store.receipts(i) if (o := r.body.get("outcome"))]
    assert outcomes
    assert {o.get("currency") for o in outcomes} == {"USD"}


UNSEEN = {
    "a refund": "def give_back(charge, n):\n    return stripe.Refund.create(charge=charge)\n",
    "plain http": "def send(n):\n    return requests.post('https://api.stripe.com/v1/transfers')\n",
}


@pytest.mark.parametrize("code", UNSEEN.values(), ids=UNSEEN)
def test_doctor_sees_other_ways_to_send_money(code: str, tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("import requests, stripe\n\n" + code)
    (module,), _ = read(tmp_path)
    assert tools(module) or provider_calls(module)
