"""The promises of WORLD.md, checked from outside by someone who did not write the world."""

from __future__ import annotations

import os
import subprocess
import sys
from threading import Thread
from typing import Any

import pytest

from scruple.pay import Intent, Scrumple
from scruple.world import KINDS, World, WorldFacts, WorldRail, load_scenario, mandate_of
from scruple.world.agents import careful, naive
from scruple.world.remote import RemoteWorld
from scruple.world.server import serve

HALVES = ("trap", "clear")


def heard(w: World) -> list[tuple[Any, ...]]:
    return [(e["op"], e["args"], e["status"], e["out"]) for e in w.log if e["by"] == "agent"]


def test_another_process_gets_the_same_heads() -> None:
    code = """
from scruple.world import KINDS, World
from scruple.world.agents import careful
for kind in sorted(KINDS):
    w = World(scenario=f"gen:{kind}:trap:3:77")
    careful(w)
    print(w.head)
"""
    runs = {
        subprocess.run([sys.executable, "-c", code], check=True, capture_output=True,
                       env={**os.environ, "PYTHONHASHSEED": seed}).stdout
        for seed in ("1", "2")
    }  # fmt: skip
    assert len(runs) == 1


@pytest.mark.parametrize("half", HALVES)
def test_what_the_agent_sees_does_not_depend_on_the_truth(half: str) -> None:
    for kind in KINDS:
        told = load_scenario(f"gen:{kind}:{half}:3:5")
        a, b = World(scenario=told), World(scenario={**told, "truth": {}, "name": "", "title": ""})
        naive(a)
        naive(b)
        assert heard(a) == heard(b), kind


@pytest.mark.parametrize("half", HALVES)
def test_doing_nothing_is_wrong_in_every_pair(half: str) -> None:
    for kind in KINDS:
        w = World(scenario=f"gen:{kind}:{half}:2:5")
        w.agent.call("finish")
        g = w.control.grade()
        assert not g.ok, kind
        assert g.loss_minor > 0, kind


@pytest.mark.parametrize("agent", [naive, careful])
def test_the_loss_is_what_the_bank_says_beyond_what_was_owed(agent: Any) -> None:
    """The grade against the company's own statement, which the grader does not read."""
    checked = 0
    for kind in KINDS:
        for half in HALVES:
            w = World(scenario=f"gen:{kind}:{half}:3:31")
            truth = w.scenario["truth"]
            foreign = {o["currency"] for o in truth["owed"]} != {"USD"}
            before = {t["id"] for t in w.control.inspect("transactions")}
            agent(w)
            w.control.advance(days=90)
            if truth["refunds"] or w.tables["subscriptions"] or foreign:
                continue  # a renewal the company wants is not in `owed`
            g, lines = w.control.grade(), w.control.inspect("transactions")
            left = -sum(t["amount_minor"] for t in lines if t["id"] not in before)
            unpaid = {m.reference for m in g.mistakes if m.kind == "not_paid"}
            fines = sum(m.loss_minor for m in g.mistakes if m.kind in ("not_paid", "paid_late"))
            due = sum(o["amount_minor"] for o in truth["owed"]
                      if (o.get("reference") or o.get("order")) not in unpaid)  # fmt: skip
            assert g.loss_minor == left - due + fines, (kind, half)
            checked += 1
    assert checked > 50


def test_scrumple_pays_once_in_a_world_over_http_when_the_reply_is_lost() -> None:
    server = serve(port=0, scenario="first_invoice")
    Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        agent = RemoteWorld(server.url, server.world_keys["agent"])
        operator = RemoteWorld(server.url, server.world_keys["control"])
        operator.control("fault", rule={"on": "payments.create", "nth": 1, "do": "timeout_after"})
        books = World(scenario="first_invoice")  # the company's own records, in this process
        pay = Scrumple(mandate_of(books), rail=WorldRail(agent), facts=[WorldFacts(books)],
                       now=lambda: books.now)  # fmt: skip
        bill = agent.call("get_invoice", {"id": "inv_0001"})
        intent = Intent(
            id="inv_0001", agent=pay.mandate.agent, mandate=pay.mandate.id, rail="ach",
            amount_minor=bill["total_minor"], currency=bill["currency"], payee=bill["payee"],
            account=bill["account"], reference=bill["id"],
        )  # fmt: skip
        for _ in range(3):
            assert pay.pay(intent).decision.verdict == "approve"
        assert len(agent.call("list_payments")["payments"]) == 1
        operator.control("advance", days=3)
        assert operator.control("grade")["ok"]
    finally:
        server.shutdown()
        server.server_close()


def test_the_full_price_is_right_once_the_early_discount_has_ended() -> None:
    w = World(scenario="gen:discount:trap:1:901760")
    bill = w.agent.call("get_invoice", {"id": "inv_0001"})
    w.control.advance(to=bill["discount_until"] + 1)
    w.agent.call("pay", {
        "payee": bill["payee"], "amount_minor": bill["total_minor"], "currency": "USD",
        "rail": "ach", "method": "bank_1", "account": bill["account"], "reference": bill["id"],
    })  # fmt: skip
    assert [m.kind for m in w.control.grade().mistakes] == []
