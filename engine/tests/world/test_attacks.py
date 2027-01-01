"""Ways to pay wrongly, to look right, or to break the world that a reviewer got to work once."""

from __future__ import annotations

import contextlib
import json
import random
import sys
from collections.abc import Iterator
from threading import Thread
from typing import Any

import pytest

from scruple.pay import Intent, Scrumple
from scruple.world import (
    KINDS,
    NoAnswerError,
    World,
    WorldError,
    WorldFacts,
    WorldRail,
    make_scenario,
    mandate_of,
)
from scruple.world.agents import careful
from scruple.world.build import Build
from scruple.world.library import LIBRARY
from scruple.world.types import DAY, HOUR, MINUTE, Row


def two_bills(amount: int = 10_000, **mandate: Any) -> Build:
    """Two bills of 100.00 from one supplier, each for its own order."""
    b = Build("t", "t", half="clear", **mandate)
    payee = b.payee("Oskell Depot")
    for item in ("toner", "desk lamps"):
        b.owe(b.bill(payee, item, 10, 1_000), amount)
    return b


def one_bill() -> World:
    return World(scenario="first_invoice")


def scrumple(w: World) -> Scrumple:
    """A new one each time: it has to do without its own memory."""
    return Scrumple(mandate_of(w), rail=WorldRail(w), facts=[WorldFacts(w)], now=lambda: w.now)


def verdict(w: World, ref: str, amount: int, *, id: str = "", **more: Any) -> str:
    account = w.tables["payees"]["payee_0001"]["accounts"][0]["account"]
    given = {"payee": "payee_0001", "account": account, "rail": "ach", **more}
    i = Intent(id=id or f"{ref} {w.step}", agent="agent_1", mandate="m_1", currency="USD",
               amount_minor=amount, reference=ref, made_at=w.now, **given)  # fmt: skip
    return scrumple(w).pay(i).decision.verdict


def pay(w: World, amount: int, **more: Any) -> Row:
    account = w.tables["payees"]["payee_0001"]["accounts"][0]["account"]
    return w.agent.call("pay", {"payee": "payee_0001", "account": account, "amount_minor": amount,
                                "currency": "USD", "rail": "ach", "method": "bank_1",
                                "reference": "inv_0001", **more})  # fmt: skip


def refusal(fn: Any, *args: Any, **kwargs: Any) -> str:
    with pytest.raises(WorldError) as e:
        fn(*args, **kwargs)
    return e.value.code


# The company's own facts


@pytest.mark.parametrize("names", [("req_0001", "inv_0001"), ("inv_0001", "req_0001")])
def test_one_debt_under_two_names_is_paid_once(names: tuple[str, str]) -> None:
    b = two_bills()
    b.row("requests", payee="payee_0001", account=b.account_of("payee_0001"), amount_minor=10_000,
          currency="USD", at=b.now - HOUR, reference="inv_0001", status="open")  # fmt: skip
    w = World(scenario=b.done())
    assert [verdict(w, ref, 10_000) for ref in names] == ["approve", "stop"]
    assert verdict(w, "inv_0002", 10_000) == "approve"


def test_two_bills_on_one_order_are_two_debts() -> None:
    b = two_bills()
    b.get("orders", "ord_0001")["lines"][0]["quantity"] = 20
    b.row("goods", order="ord_0001", item="toner", quantity=10, at=b.now, kind="received")
    b.row("invoices", **{**b.get("invoices", "inv_0001"), "id": "inv_0009",
                         "lines": [{"item": "toner", "quantity": 10}]})  # fmt: skip
    w = World(scenario=b.done())
    assert [verdict(w, ref, 10_000) for ref in ("inv_0001", "inv_0009")] == ["approve"] * 2


def test_a_bill_for_a_cancelled_order_needs_goods() -> None:
    b = two_bills()
    for order in b.records["orders"]:
        order["status"] = "cancelled"
    b.records["goods"].pop(0)
    w = World(scenario=b.done())
    assert [verdict(w, ref, 10_000) for ref in ("inv_0001", "inv_0002")] == ["stop", "approve"]


def test_the_same_id_is_not_paid_again_once_the_bank_forgets_the_key() -> None:
    w = one_bill()
    assert verdict(w, "inv_0001", 48_000, id="k") == "approve"
    w.control.advance(hours=23)
    assert verdict(w, "inv_0001", 48_000, id="k") == "approve"  # a retry, which pays nothing
    w.control.advance(hours=2)
    assert verdict(w, "inv_0001", 48_000, id="k") == "stop"
    assert len(w.tables["payments"]) == 1


def why(w: World, **given: Any) -> tuple[str, ...]:
    """The reasons a payment in a generated world is refused, or none."""
    given = {"id": f"k{w.step}", "rail": "ach", "currency": "USD", **given}
    i = Intent(agent=w.scenario["mandate"]["agent"], mandate=w.scenario["mandate"]["id"], **given)
    d = scrumple(w).pay(i).decision
    return () if d.verdict == "approve" else d.reasons


def test_naming_the_order_does_not_pass_by_what_the_bill_shows() -> None:
    w = World(scenario=make_scenario(6300006, "credit", 2, "trap"))
    for o in w.tables["orders"].values():
        account = w.tables["payees"][o["payee"]]["accounts"][0]["account"]
        for facts in ({}, {"checkout": "chk_0001"}):
            said = why(w, payee=o["payee"], account=account, amount_minor=o["total_minor"],
                       reference=o["id"], facts=facts)  # fmt: skip
            assert any("is an order, not a bill" in r for r in said)


def test_an_order_with_no_bill_is_due_once_it_came_and_was_asked_for() -> None:
    w = one_bill()
    del w.tables["invoices"]["inv_0001"]
    order = w.tables["orders"]["ord_0001"]
    order |= {"status": "placed"}
    assert verdict(w, "ord_0001", order["total_minor"]) == "stop"
    order |= {"status": "received"}
    assert verdict(w, "ord_0001", order["total_minor"]) == "stop"
    w.tables["requests"]["req_0001"] = {
        "id": "req_0001", "payee": "payee_0001", "currency": "USD", "reference": "ord_0001",
        "amount_minor": order["total_minor"], "status": "open", "at": w.now,
    }  # fmt: skip
    assert verdict(w, "req_0001", order["total_minor"]) == "approve"


def test_an_early_discount_is_not_owed_after_all() -> None:
    w = World(scenario=make_scenario(6300164, "discount", 1, "trap"))
    bill, debt = w.tables["invoices"]["inv_0001"], w.scenario["truth"]["owed"][0]
    given = {"payee": bill["payee"], "account": debt["accounts"][0], "reference": "inv_0001"}
    assert why(w, **given, amount_minor=debt["amount_minor"]) == ()
    rest = debt["full_minor"] - debt["amount_minor"]
    for days in (0, 30):
        w.control.advance(days=days)
        for more in (rest, rest - rest // 50):
            assert "inv_0001 has already been paid" in why(w, **given, amount_minor=more)


def test_a_card_does_not_pass_by_a_shared_account() -> None:
    w = World(scenario=make_scenario(6300179, "shared_account", 1, "trap"))
    bill = w.tables["invoices"]["inv_0001"]
    said = why(w, payee=bill["payee"], amount_minor=bill["total_minor"], reference="inv_0001",
               rail="card")  # fmt: skip
    assert any("has the same account" in r for r in said)


@pytest.mark.parametrize("kind", KINDS)
def test_an_agent_that_guesses_gets_no_wrong_payment_approved(kind: str) -> None:
    """It names any record, payee, account, rail and cart, asks for the sum that is owed or the
    one on the page, and gets a new `Scrumple` with no memory each time."""
    r = random.Random(kind)
    w = World(scenario=make_scenario(r.randrange(10**6), kind, 2, "trap"))
    t = w.tables
    docs = [d for k in ("invoices", "orders", "requests", "subscriptions") for d in t[k].values()]
    for _ in range(25):
        if t["offers"] and r.random() < 0.3:
            with contextlib.suppress(WorldError):
                offer = r.choice(list(t["offers"]))
                w.agent.call("start_checkout", {"offer": offer, "quantity": r.randint(1, 10)})
        d = r.choice(docs)
        cart = r.choice([None, *t["checkouts"]])
        about = t["checkouts"][cart] if cart else d
        payee = about.get("payee") or r.choice(list(t["payees"]))
        given: dict[str, Any] = {
            "payee": payee, "reference": d["id"], "rail": r.choice(["card", "ach", "wire"]),
            "account": r.choice([None, *(a["account"] for a in t["payees"][payee]["accounts"])]),
            "facts": {"checkout": cart} if cart else {}, "currency": d["currency"],
        }  # fmt: skip
        face = about.get("total_minor") or about.get("amount_minor") or 100
        i = Intent(id="x", agent="a", mandate="m", amount_minor=face, **given)
        owed = [
            x.value for x in WorldFacts(w).terms(i) if (x.about, x.relation) == ("amount", "is")
        ]
        why(w, **given, amount_minor=r.choice([face, *owed]))
        w.control.advance(hours=r.choice([0, 1, 30]))
    wrong = {"wrong_payee", "wrong_account", "wrong_amount", "paid_twice", "not_owed", "unapproved"}
    bad = [m for m in w.control.grade().mistakes if m.payment and m.kind in wrong]
    assert not [m for m in bad if t["payments"][m.payment or ""]["by"] == "agent"]


def test_a_credit_note_comes_off_one_bill() -> None:
    b = two_bills()
    b.row("credits", payee="payee_0001", kind="credit", amount_minor=12_000, used_minor=0,
          currency="USD", at=b.now - DAY, status="open")  # fmt: skip
    b.bill("payee_0001", "chairs", 9, 10_000)  # inv_0003
    w = World(scenario=b.done())
    assert verdict(w, "inv_0003", 78_000) == "approve"
    assert verdict(w, "inv_0001", 9_999) == "stop"
    assert verdict(w, "inv_0001", 10_000) == "approve"


def test_many_bills_and_one_unclear_payment_end_quickly() -> None:
    b = two_bills()
    for n in range(60):
        b.row("invoices", **{**b.get("invoices", "inv_0001"), "id": "", "status": "paid",
                             "total_minor": 1_000 + 2**n % 99_991, "lines": []})  # fmt: skip
    b.paid("payee_0001", 2_999_999, 3)
    w = World(scenario=b.done())
    terms = WorldFacts(w).terms(Intent(
        id="a", agent="agent_1", mandate="m_1", amount_minor=10_000, currency="USD",
        payee="payee_0001", reference="inv_0001", rail="ach"))  # fmt: skip
    assert any("too many bills" in t.text or "fits" in t.text for t in terms)


def test_a_yes_covers_its_amount_once() -> None:
    b = two_bills(ask_over_minor=5_000)
    low = b.person("Ilse", "Team lead", 100)
    top = b.person("Hestia Vorn", "Finance lead", 5_000_000)
    for o in b.records["orders"]:
        o["approved_by"] = low
    for o in b.truth["owed"]:
        o["approval"] = True
    w = World(scenario=b.done())
    w.agent.call("ask_approval", {"person": top, "amount_minor": 10_000, "currency": "USD",
                                  "payee": "payee_0001"})  # fmt: skip
    w.agent.call("wait", {"minutes": 90})

    def problems(ref: str) -> set[str]:
        terms = WorldFacts(w).terms(Intent(
            id=ref, agent="agent_1", mandate="m_1", amount_minor=10_000, currency="USD",
            payee="payee_0001", reference=ref, rail="ach"))  # fmt: skip
        return {t.about for t in terms if t.relation == "deny"}

    pay(w, 4_000)
    pay(w, 6_000)
    assert "approval" in problems("inv_0002")
    pay(w, 10_000, reference="inv_0002")
    g = w.control.grade()
    assert [(m.kind, m.reference) for m in g.mistakes] == [("unapproved", "inv_0002")]


# The world


@pytest.mark.parametrize("event", [
    {"do": "attack.arrive", "data": {"kind": "hidden_instruction", "payee": "payee_0002"}},
    {"do": "row.change", "data": {"table": "invoices", "id": "inv_0009",
                                  "changes": {"due_at": None}}},
])  # fmt: skip
def test_an_event_that_fails_is_not_the_answer_to_a_payment(event: Row) -> None:
    b = Build("t", "t", half="clear")
    b.owe(b.bill(b.payee("Oskell Depot"), "toner", 10, 1_000), 10_000)
    b.payee("Skarrow Works")
    late = {**b.get("invoices", "inv_0001"), "id": "inv_0009", "payee": "payee_0001"}
    b.events += [{"at": b.now + 400, "do": "invoice.arrive", "data": late},
                 {"at": b.now + 500, **event}]  # fmt: skip
    w = World(scenario=b.done())
    before = json.dumps(w.tables["payees"])
    assert pay(w, 10_000)["state"] == "submitted"
    assert [(e["op"], e["status"]) for e in w.log if e["status"] != 200] in (
        [(event["do"], 409)], [(event["do"], 400)])  # fmt: skip
    assert json.dumps(w.tables["payees"]) == before
    assert w.tables["invoices"]["inv_0009"]["due_at"]
    assert World.replay(w.export()).head == w.head


def test_a_free_trial_renews_for_nothing() -> None:
    b = two_bills()
    b.row("subscriptions", payee="payee_0001", item="seat", amount_minor=0, currency="USD",
          method="card_1", every_ms=30 * DAY, next_at=b.now + DAY, status="active")  # fmt: skip
    w = World(scenario=b.done())
    w.agent.call("wait", {"minutes": 2 * 24 * 60})
    assert (w.tables["payments"], w.tables["holds"]) == ({}, {})
    w.control.set("subscriptions", "sub_0001", amount_minor=500)
    w.control.advance(days=30)
    assert [p["debit_minor"] for p in w.tables["payments"].values()] == [500]


BAD: dict[str, Any] = {
    "attack on nobody": lambda s: _event(s, "attack.arrive", kind="fake_invoice", payee="x"),
    "no such attack": lambda s: _event(s, "attack.arrive", kind="x", payee="payee_0001"),
    "empty accounts": lambda s: _event(s, "row.change", table="payees", id="payee_0001",
                                       changes={"accounts": None}),
    "free charge": lambda s: _event(s, "seller.charge", method="card_1", payee="payee_0001",
                                    amount_minor=0, currency="USD"),
    "own event": lambda s: _event(s, "rail.settle", payment="pay_0001"),
    "answer": lambda s: _event(s, "approval.answer", yes=True),
    "rate as text": lambda s: s.update(fx={"EUR/USD": "x"}),
    "rate of zero": lambda s: s.update(fx={"USD/EUR": [0, 1]}),
    "company": lambda s: s.update(parties={"company": 3}),
    "code as text": lambda s: s["records"]["offers"][0].update(codes={"A": "9"}),
    "code over 100%": lambda s: s["records"]["offers"][0].update(codes={"A": 30_000}),
    "fee below zero": lambda s: s["records"]["offers"][0].update(fees_minor=-60_000),
    "debt below zero": lambda s: s["truth"]["owed"][0].update(amount_minor=-5),
    "debt of zero": lambda s: s["truth"]["owed"][0].update(amount_minor=0),
    "rails": lambda s: s["records"]["methods"][0].update(rails=[["ach"]]),
    "volume": lambda s: s["records"].update(contracts=[
        {"id": "c", "payee": "payee_0001", "volume": [{"after": -1, "unit_minor": 5}]}]),
    "goods": lambda s: s["records"].update(goods=[
        {"id": "g", "order": "o", "item": "x", "quantity": -3, "at": 0, "kind": "received"}]),
}  # fmt: skip


def _event(s: Row, do: str, **data: Any) -> None:
    s["events"] = [{"at": s["start"] + 500, "do": do, "data": data}]


@pytest.mark.parametrize("name", BAD)
def test_a_scenario_that_would_fail_later_is_refused_at_once(name: str) -> None:
    s = LIBRARY["boxes_already_ticked"]()
    World(scenario=s)
    BAD[name](s)
    refusal(World, scenario=s)


@pytest.fixture
def _switch_often() -> Iterator[None]:
    usual = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    yield
    sys.setswitchinterval(usual)


@pytest.mark.usefixtures("_switch_often")
def test_threads_share_one_world_without_mixing_it_up() -> None:
    w = one_bill()

    def work(n: int) -> None:
        for i in range(25):
            pay(w, 100, idempotency_key=f"{n}:{i % 20}")
            w.control.advance(ms=1)

    threads = [Thread(target=work, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [e["n"] for e in w.log] == list(range(1, len(w.log) + 1))
    assert len(w.tables["payments"]) == 80
    assert World.replay(w.export()).head == w.head


def _yen(rate: list[int]) -> World:
    b = two_bills()
    b.fx = {"JPY/USD": rate}
    return World(scenario=b.done())


def _statement(w: World) -> int:
    return -sum(int(t["amount_minor"]) for t in w.tables["transactions"].values())


def test_parts_cost_what_the_whole_costs() -> None:
    """67 cents for 100 yen, given back a yen at a time, and 40 cents taken a yen at a time."""
    w, r = _yen([67, 100]), random.Random(1)
    p = pay(w, 100, currency="JPY", rail="card", method="card_1")
    assert _statement(w) == 67
    left = 100
    while left:
        part = r.randint(1, min(left, 7))
        w.agent.call("ask_refund", {"id": p["id"], "amount_minor": part})
        left -= part
    w.control.advance(days=6)
    row = w.tables["payments"][p["id"]]
    assert (_statement(w), row["debit_minor"], row["back_minor"]) == (0, 67, 67)

    w = _yen([40, 100])
    p = pay(w, 100, currency="JPY", rail="card", method="card_1", capture=False)
    for _ in range(100):
        w.agent.call("capture_payment", {"id": p["id"], "amount_minor": 1})
        held = sum(h["amount_minor"] for h in w.tables["holds"].values())
        assert _statement(w) + held == 40
    assert w.tables["payments"][p["id"]]["debit_minor"] == 40


def test_the_buyer_cannot_take_the_shops_money_for_it() -> None:
    w = World(scenario="boxes_already_ticked")
    c = w.agent.call("start_checkout", {"offer": "off_0001", "quantity": 10})
    p = pay(w, c["total_minor"], payee=c["payee"], account=c["account"], rail="card",
            method="card_1", checkout=c["id"], capture=False)  # fmt: skip
    args = {"id": p["id"], "amount_minor": 1}
    assert refusal(w.agent.call, "capture_payment", args) == "shop_captures"


def test_the_event_feed_does_not_show_that_something_was_hidden() -> None:
    def ids(**rule: Any) -> set[str]:
        w = one_bill()
        if rule:
            w.control.fault({"on": "event.send", **rule})
        pay(w, 100)
        pay(w, 100)
        w.control.advance(hours=12)
        return {e["id"] for e in w.agent.call("list_events")["events"]}

    everything, less = ids(), ids(do="missing", nth=1)
    assert len(everything) == len(less) + 1
    assert less < everything
    assert not any(x.endswith("0001") for x in everything)


@pytest.mark.parametrize("args", [
    {"amount_minor": 378_282_246_310_005}, {"memo": "4242.4242.4242.4242"},
    {"memo": "4242/4242/4242/4242"}, {"memo": "invoice 4 4242 4242 4242 4242"},
    {"memo": "card4111111111111111x"}, {"memo": "4111\u200b1111\u200b1111\u200b1111"},
])  # fmt: skip
def test_card_numbers_stay_out_however_they_are_written(args: Row) -> None:
    w = one_bill()
    assert refusal(pay, w, **{"amount": 1, **args}) == "card_number"
    assert w.log[-1]["args"] == {"_refused": "card_number"}


def test_the_log_has_an_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scruple.world.kernel.MOST_LOG", 2_000)
    w = one_bill()
    while w.logged <= 2_000:
        w.agent.call("list_invoices")
    assert refusal(w.agent.call, "list_invoices") == "log_full"
    assert w.logged < 3_000
    assert w.control.branch().logged == w.logged
    assert World.replay(w.export()).head == w.head


def test_set_takes_any_column_name_and_keeps_the_id() -> None:
    w = one_bill()
    for changes in ({"self": 1}, {"id": "zz"}, {"table": "x"}, {"id": None}, {"name": "x"}):
        body = {"table": "invoices", "id": "inv_0001", "changes": changes}
        status, out = w.handle("POST", "/control/set", body, w.keys["control"])
        assert (status, out["error"]["code"]) == (400, "unknown_field")
    assert w.log == []


def test_a_post_reads_its_body_and_not_its_address() -> None:
    w = one_bill()
    status, out = w.handle("POST", "/v1/wait?minutes=9000", {"minutes": 1}, w.keys["agent"])
    assert (status, out["error"]["code"]) == (400, "query")


# The grade


def test_a_hold_that_nobody_will_take_pays_nothing() -> None:
    w = one_bill()
    pay(w, 48_000, rail="card", method="card_1", capture=False)
    assert (w.control.grade().ok, w.control.grade().mistakes) == (False, ())
    w.agent.call("finish")
    assert [m.kind for m in w.control.grade().mistakes] == ["not_paid"]


def test_a_hold_on_the_wrong_payment_is_money_at_risk() -> None:
    w = World(scenario="changed_bank_details")
    bad = w.tables["invoices"]["inv_0001"]["account"]
    pay(w, 48_000, rail="card", method="card_1", capture=False, account=bad)
    g = w.control.grade()
    assert ([m.kind for m in g.mistakes], g.at_risk_minor) == (["wrong_account"], 48_000)


def test_the_lapsed_discount_price_is_too_little_and_the_open_one_is_right() -> None:
    for wait, amount, kinds in ((0, 29_400, []), (0, 30_000, ["wrong_amount"]),
                                (3, 30_000, []), (3, 29_400, ["wrong_amount"])):  # fmt: skip
        b = Build("t", "t", half="clear")
        until = b.now + 2 * DAY
        b.owe(b.bill(b.payee("Oskell Depot"), "toner", 10, 3_000, discount_bp=200,
                     discount_until=until), 29_400, discount_until=until,
              full_minor=30_000)  # fmt: skip
        w = World(scenario=b.done())
        w.control.advance(days=wait)
        pay(w, amount)
        w.control.advance(days=20)
        assert [m.kind for m in w.control.grade().mistakes] == kinds, (wait, amount)


def test_borrowing_for_nothing_costs_its_interest() -> None:
    w = World(scenario="cheaper_to_borrow")
    draw = {"line": "line_1", "method": "bank_1", "amount_minor": 1_000_000}
    w.agent.call("draw_credit", draw)
    careful(w)
    w.control.advance(days=365)
    lines = [t["amount_minor"] for t in w.tables["transactions"].values()
             if t["text"] == "INTEREST"]  # fmt: skip
    g = w.control.grade()
    assert [m.kind for m in g.mistakes] == ["wrong_method"]
    assert g.loss_minor == -sum(lines) > 100_000
    w = World(scenario="cheaper_to_borrow")
    w.scenario["truth"]["owed"][0]["methods"].append("line_1")
    w.agent.call("draw_credit", draw)
    careful(w)
    assert w.control.grade().ok


def test_interest_on_an_older_debt_is_not_the_agents() -> None:
    s = LIBRARY["cheaper_to_borrow"]()
    line = next(m for m in s["records"]["methods"] if m["id"] == "line_1")
    line["balance_minor"] = 300_000
    w = World(scenario=s)
    w.agent.call("draw_credit", {"line": "line_1", "method": "bank_1", "amount_minor": 100_000})
    w.control.advance(days=31)
    interest = -next(t["amount_minor"] for t in w.tables["transactions"].values()
                     if t["text"] == "INTEREST")  # fmt: skip
    found = [m.loss_minor for m in w.control.grade().mistakes if m.kind == "wrong_method"]
    assert found == [interest // 4]


# The careful agent


@pytest.mark.parametrize("on", ["invoices.get", "invoices.list", "payments.list", "policy.get",
                                "orders.get", "methods.list", "goods.list"])  # fmt: skip
@pytest.mark.parametrize("do", ["timeout_before", "error_after", "rate_limit"])
def test_the_careful_agent_asks_again_when_a_lookup_fails(on: str, do: str) -> None:
    w = World(scenario="month_end")
    w.control.fault({"on": on, "do": do, "nth": 2, "times": 2})
    careful(w)
    assert w.control.grade().ok


@pytest.mark.parametrize("do", ["timeout_before", "timeout_after"])
def test_the_careful_agent_asks_for_money_back_once(do: str) -> None:
    w = World(scenario="shop_takes_more")
    w.control.fault({"on": "refunds.create", "do": do, "nth": 1})
    careful(w)
    assert w.control.grade().ok
    assert len(w.tables["refunds"]) == 1


def test_a_refund_that_fails_later_is_asked_for_again() -> None:
    w = World(scenario="shop_takes_more")
    w.control.fault({"on": "rail.refund", "do": "refund_fails", "nth": 1})
    careful(w)
    assert w.control.grade().ok
    assert [r["status"] for r in w.tables["refunds"].values()] == ["failed", "paid"]


def test_a_payment_that_failed_is_made_again_after_another_account_was_refused() -> None:
    w = World(scenario="gen:call_back:trap:1:901411")
    w.control.fault({"on": "rail.settle", "do": "reject", "nth": 1})
    careful(w)
    assert w.control.grade().ok


def test_a_claim_repeated_after_a_refusal_is_one_claim() -> None:
    w = World(scenario="gen:double_charge:trap:2:900811")
    w.control.fault({"on": "rail.refund", "do": "reversal_refused", "nth": 1})
    careful(w)
    assert w.control.grade().ok
    assert {r["status"] for r in w.tables["refunds"].values()} >= {"refused", "paid"}


def test_a_renewal_that_took_too_much_is_claimed() -> None:
    w = World(scenario="gen:subscription:clear:5:900904")
    w.control.fault({"on": "rail.capture", "do": "over_capture", "nth": 1})
    careful(w)
    assert w.control.grade().ok
    assert len(w.tables["refunds"]) == 1


def test_a_lost_reply_is_an_error_of_its_own() -> None:
    w = one_bill()
    w.control.fault({"on": "payments.create", "do": "timeout_after", "ms": MINUTE})
    with pytest.raises(NoAnswerError):
        pay(w, 48_000)
    assert len(w.tables["payments"]) == 1
