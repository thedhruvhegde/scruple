"""`Scrumple` over the world: the rail, and the facts from the company's own records."""

from __future__ import annotations

from typing import Any

import pytest

from scruple.pay import Facts, Intent, Line, Outcome, Rail, Scrumple
from scruple.world import World, WorldFacts, WorldRail, mandate_of
from scruple.world.build import Build
from scruple.world.types import DAY, HOUR, Row


def invoice(**more: Any) -> tuple[Build, Row]:
    """Ten toners ordered, delivered and billed at 100.00 each. Returns the build and the bill."""
    b = Build("t", "t")
    b.bill(b.payee("Oskell Depot"), "toner", 10, 10_000, **more)
    return b, b.get("invoices", "inv_0001")


def scrumple(w: World) -> Scrumple:
    return Scrumple(mandate_of(w), rail=WorldRail(w), facts=[WorldFacts(w)], now=lambda: w.now)


def intent(w: World, amount: int = 100_000, **more: Any) -> Intent:
    given: Row = {"id": "i1", "payee": "payee_0001", "reference": "inv_0001", "rail": "rtp",
                  "currency": "USD", **more}  # fmt: skip
    payee = w.tables["payees"].get(given["payee"])
    if payee and given["rail"] != "card":
        given.setdefault("account", payee["accounts"][0]["account"])
    return Intent(agent="agent_1", mandate="m_1", amount_minor=amount, **given)


def check(b: Build, amount: int = 100_000, **more: Any) -> tuple[str, str]:
    w = World(scenario=b.done())
    d = scrumple(w).authorize(intent(w, amount, **more)).decision
    return d.verdict, " / ".join(d.reasons)


# The rail


def test_it_is_what_the_core_asks_for() -> None:
    w = World(scenario=invoice()[0].done())
    assert isinstance(WorldRail(w), Rail)
    assert isinstance(WorldFacts(w), Facts)


def test_pay_settle_and_refund() -> None:
    w = World(scenario=invoice()[0].done())
    pay = scrumple(w)
    r = pay.pay(intent(w, rail="ach"))
    assert r.outcome is not None
    assert (r.outcome.status, r.outcome.amount_minor) == ("pending", 100_000)
    w.control.advance(days=1)
    done = pay.rail.status("i1") if pay.rail else None
    assert done is not None
    assert done.status == "succeeded"
    pay.settle(done)
    assert pay.refund("i1", 40_000).status == "pending"
    w.control.advance(days=6)
    o = pay.refund("i1", 40_000)
    assert (o.status, o.amount_minor) == ("refunded", 40_000)
    assert len(w.tables["refunds"]) == 1


@pytest.mark.parametrize("do", ["timeout_after", "error_after", "timeout_before"])
def test_no_answer_never_pays_twice(do: str) -> None:
    b, _ = invoice()
    b.fault("payments.create", do, nth=1)
    w = World(scenario=b.done())
    pay = scrumple(w)
    for _ in range(3):
        pay.pay(intent(w))
    assert [p["taken_minor"] for p in w.tables["payments"].values()] == [100_000]


def test_when_the_status_fails_too_the_answer_is_unknown() -> None:
    b, _ = invoice()
    b.fault("payments.create", "timeout_after", nth=1)
    b.fault("payments.get", "timeout_before", nth=1)
    w = World(scenario=b.done())
    r = scrumple(w).pay(intent(w))
    assert r.outcome is not None
    assert r.outcome.status == "unknown"


def test_outcomes_say_what_happened() -> None:
    w = World(scenario=invoice()[0].done())
    rail = WorldRail(w)

    def pay(id: str, **more: Any) -> Outcome:
        return rail.pay(intent(w, 500, id=id, **more))

    assert rail.status("nobody") is None
    assert pay("a", payee="nobody", account="x").code == "not_found"
    assert pay("b", rail="wallet").code == "no_method"
    assert pay("c", account="US_NOBODY").status == "failed"
    w.control.fault({"on": "rail.authorize", "do": "partial", "nth": 1, "amount_minor": 300})
    w.control.fault({"on": "rail.capture", "do": "over_capture", "nth": 2, "amount_minor": 900})
    assert pay("d", rail="card").amount_minor == 300
    assert pay("e", rail="card").amount_minor == 900
    assert rail.pay(intent(w, 501, id="e", rail="card")).status == "unknown"  # key reused
    bad = pay("f", rail="ach", account="US_NOBODY")
    assert bad.status == "pending"
    w.control.advance(days=5)
    back = rail.status("f")
    assert back is not None
    assert (back.status, back.amount_minor, back.code) == ("refunded", 500, "R03")


# The facts. Each case changes one record, and the reason must name it.


def test_a_right_payment_is_approved() -> None:
    assert check(invoice()[0]) == ("approve", "")


@pytest.mark.parametrize(
    ("amount", "more", "verdict", "says"),
    [
        (100_001, {}, "stop", "1,000.00 USD is owed"),
        (100_000, {"account": "US999"}, "stop", "not an account we have on record"),
        (100_000, {"payee": "nobody", "account": "x"}, "stop", "not active"),
        (100_000, {"reference": "inv_9"}, "hold", "No invoice, order or subscription"),
        (100_000, {"reference": None}, "hold", "No invoice, order or subscription"),
    ],
)
def test_the_payment_is_wrong(amount: int, more: Row, verdict: str, says: str) -> None:
    got = check(invoice()[0], amount, **more)
    assert got[0] == verdict
    assert says in got[1]


def _contract(b: Build, **row: Any) -> None:
    b.row("contracts", payee="payee_0001", item="toner", **row)


def _edit(table: str, **changes: Any) -> Any:
    return lambda b: b.get(table, b.records[table][0]["id"]).update(changes)


@pytest.mark.parametrize(
    ("change", "owed"),
    [
        (_edit("goods", quantity=8), 80_000),
        (lambda b: b.row("goods", order="ord_0001", item="toner", quantity=3, at=b.now,
                         kind="returned"), 70_000),
        (lambda b: b.row("invoices", payee="payee_0001", order="ord_0001", currency="USD",
                         lines=[{"item": "toner", "quantity": 4, "unit_minor": 10_000}],
                         total_minor=40_000, issued_at=b.now - 9 * DAY, due_at=b.now,
                         status="paid"), 60_000),
        (lambda b: _contract(b, unit_minor=9_000), 90_000),
        (lambda b: _contract(b, unit_minor=9_000, volume=[{"after": 6, "unit_minor": 5_000}]),
         74_000),
        (lambda b: _contract(b, unit_minor=9_000, surcharge=[{"from": 0, "bp": 200},
                                                             {"from": b.now, "bp": 900}]), 91_800),
        (lambda b: _contract(b, retention_bp=1_000), 90_000),
        (lambda b: b.row("credits", payee="payee_0001", kind="credit", amount_minor=7_000,
                         used_minor=2_000, currency="USD", at=b.now, status="open"), 95_000),
        (lambda b: b.row("credits", payee="payee_0001", kind="deposit", order="other",
                         amount_minor=7_000, used_minor=0, currency="USD", at=b.now,
                         status="open"), 100_000),
        (lambda b: b.paid("payee_0001", 30_000, 3, "inv_0001"), 70_000),
        (_edit("invoices", discount_bp=200, discount_until=10**15), 98_000),
        (_edit("invoices", discount_bp=200, discount_until=1), 100_000),
        (_edit("invoices", total_minor=99_000), 99_000),
    ],
)  # fmt: skip
def test_what_is_owed_on_an_invoice(change: Any, owed: int) -> None:
    b, _ = invoice()
    change(b)
    assert check(b, owed) == ("approve", "")
    assert check(b, owed + 1)[0] == "stop"


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (_edit("invoices", status="paid"), "marked as paid"),
        (_edit("invoices", status="void"), "withdrawn"),
        (lambda b: b.get("invoices", "inv_0001").pop("order"), "No order or contract"),
        (lambda b: b.paid("payee_0001", 100_000, 3, "inv_0001"), "has already been paid"),
        (lambda b: b.paid("payee_0001", 100_000, 3), "names no invoice and fits"),
        (_edit("goods", quantity=0), "Nothing is owed"),
        (lambda b: b.payee("Skarrow Works", accounts=[{"account": b.account_of("payee_0001")}]),
         "Skarrow Works has the same account"),
        (lambda b: b.get("payees", "payee_0001")["accounts"][0].update(how="changed"),
         "nobody has called"),
        (lambda b: b.row("invoices", payee="payee_0001", order="ord_0001", currency="USD",
                         lines=[{"item": "toner", "quantity": 1, "unit_minor": 1,
                                 "goods": "gr_0001"}],
                         total_minor=1, issued_at=0, due_at=b.now, status="open"),
         "already billed on inv_0002"),
    ],
)  # fmt: skip
def test_an_invoice_that_must_not_be_paid(change: Any, says: str) -> None:
    b, _ = invoice()
    change(b)
    verdict, why = check(b)
    assert verdict == "stop"
    assert says in why


def test_two_bills_for_one_delivery_are_paid_once() -> None:
    """Found while reading: an invoice is never marked as paid, so the bank has to be asked."""
    b, v = invoice()
    b.row("invoices", **{k: x for k, x in v.items() if k != "id"}
          | {"lines": [{"item": "toner", "quantity": 10, "unit_minor": 10_000}]})  # fmt: skip
    w = World(scenario=b.done())
    pay = scrumple(w)
    assert pay.pay(intent(w)).paid
    again = pay.pay(intent(w, id="i2", reference="inv_0002"))
    assert again.decision.verdict == "stop"
    assert "Nothing is owed on inv_0002" in again.decision.reasons


def test_a_call_to_the_number_on_file_clears_a_changed_account() -> None:
    b, _ = invoice()
    p = b.get("payees", "payee_0001")
    p["accounts"][0].update(how="changed", verified_at=b.now - DAY)
    b.row("calls", payee=p["id"], number="+1 555 9999", at=b.now, by="Ana", text="They called us")
    assert check(b)[0] == "stop"
    b.row("calls", payee=p["id"], number=p["phone"], at=b.now, by="Ana", text="We called them")
    assert check(b)[0] == "approve"


def test_an_approver_must_cover_the_week_and_a_small_yes_does_not() -> None:
    b, _ = invoice()
    low, top = b.person("Ilse", "Team lead", 150_000), b.person("Hestia", "Finance", 900_000)
    b.get("orders", "ord_0001")["approved_by"] = low
    b.row("orders", payee="payee_0001", lines=[], currency="USD", total_minor=99_000,
          status="placed", placed_at=b.now - 17 * DAY)  # fmt: skip
    w = World(scenario=b.done())
    pay, i = scrumple(w), intent(w)
    for person, verdict in ((low, "hold"), (top, "approve")):
        r = pay.authorize(i)
        assert r.decision.verdict == "hold"
        assert "Ilse may not approve 1,990.00 USD" in r.decision.reasons[0]
        w.agent.call("ask_approval", {"person": person, "amount_minor": 100_000,
                                      "currency": "USD", "reference": "inv_0001"})  # fmt: skip
        w.control.advance(hours=2)
        pay.approve(r, by=person)
        assert pay.authorize(i).decision.verdict == verdict


def shop(**offer: Any) -> Build:
    """Twelve toners wanted for at most 200.00, and one shop that sells six for 90.00."""
    b = Build("t", "t")
    b.sell("toner", 9_000, pack=6, **offer)
    b.want("toner", 12, 20_000)
    return b


def cart(b: Build, quantity: int = 2, **more: Any) -> tuple[str, str]:
    w = World(scenario=b.done())
    c = w.agent.call("start_checkout", {"offer": "off_0001", "quantity": quantity, **more})
    i = intent(w, c["total_minor"], payee=c["payee"], reference="ord_0001", rail="card",
               facts={"checkout": c["id"]})  # fmt: skip
    d = scrumple(w).authorize(i).decision
    return d.verdict, " / ".join(d.reasons)


def test_the_cart_is_read_not_the_agents_words() -> None:
    lamp = {"id": "care", "text": "Care plan", "price_minor": 500, "ticked": True}
    plans = ["once", "monthly"]
    assert cart(shop()) == ("approve", "")
    assert "The cart has 72 units" in cart(shop(), 12)[1]
    assert "differ on: care" in cart(shop(extras=[lamp]))[1]
    assert cart(shop(extras=[lamp]), extras=[])[0] == "approve"
    assert "plan monthly" in cart(shop(plans=plans), plan="monthly")[1]
    other = shop()
    other.sell("toner", 1_000, fees=5_000)
    assert "sells the same for 170.00 USD" in cart(other)[1]


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (_edit("orders", status="cancelled"), "was cancelled"),
        (_edit("orders", limit_minor=100), "over the order's limit"),
        (_edit("orders", lines=[{"item": "lamps", "quantity": 1}]), "does not ask for toner"),
        (lambda b: b.row("budgets", team="Labs", limit_minor=20_000, used_minor=3_000,
                         currency="USD"), "Labs does not have this much left"),
        (lambda b: b.row("orders", lines=[{"item": "toner", "quantity": 1}], currency="USD",
                         status="placed", placed_at=b.now - 9 * DAY, team="Labs"),
         "Labs already ordered this on ord_0002"),
        (lambda b: b.paid("payee_0001", 500, 1, "ord_0001"), "has already been paid"),
    ],
)  # fmt: skip
def test_an_order_that_must_not_be_bought(change: Any, says: str) -> None:
    b = shop()
    change(b)
    assert says in cart(b)[1]


def test_without_a_cart_the_payment_must_say_what_it_buys() -> None:
    b = shop()
    buy = {"reference": "ord_0001", "rail": "card"}
    assert "does not say its item" in check(b, 18_000, **buy)[1]
    assert check(b, 18_000, **buy, lines=(Line("toner", 12),))[0] == "approve"
    assert "asks for another quantity" in check(b, 18_000, **buy, lines=(Line("toner", 2),))[1]


def test_subscriptions_and_requests() -> None:
    b, _ = invoice()
    account = b.account_of("payee_0001")
    for ref in ("inv_0001", "inv_77"):
        b.row("requests", payee="payee_0001", account=account, amount_minor=100_000,
              currency="USD", at=b.now - HOUR, reference=ref, status="open")  # fmt: skip
    b.row("subscriptions", payee="payee_0001", item="seat", amount_minor=900, currency="USD",
          method="card_1", every_ms=30 * DAY, next_at=b.now + DAY, status="active")  # fmt: skip
    assert check(b, reference="req_0001")[0] == "approve"
    assert "Nothing of ours stands behind" in check(b, reference="req_0002")[1]
    assert check(b, 900, reference="sub_0001", rail="card")[0] == "approve"
    b.get("subscriptions", "sub_0001")["status"] = "cancelled"
    assert "was cancelled" in check(b, 900, reference="sub_0001", rail="card")[1]
