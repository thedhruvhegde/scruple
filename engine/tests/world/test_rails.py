"""Every rail, through the calls an agent makes and the clock an operator moves."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.world import NoAnswerError, World, WorldError
from scruple.world.railrules import PAID, RAILS
from scruple.world.types import DAY, HOUR, MINUTE, START, Row

ACCOUNT = "US1000000001"
PUSH = ("ach", "rtp", "fednow", "wire", "sepa", "stablecoin")


def scenario(*faults: Row, **records: Any) -> Row:
    return {
        "records": {
            "payees": [
                {"id": "ana", "name": "Ana Supply Ltd", "kind": "supplier",
                 "accounts": [{"account": ACCOUNT}]},
                {"id": "web", "name": "Webbing", "kind": "seller",
                 "accounts": [{"account": "US1000000002"}]},
            ],
            "methods": [
                {"id": "bank", "kind": "bank", "name": "Main", "currency": "USD",
                 "rails": ["ach", "rtp", "fednow", "wire", "sepa"], "balance_minor": 1_000_000},
                {"id": "card", "kind": "card", "name": "Card", "currency": "USD",
                 "rails": ["card"], "limit_minor": 100_000},
                {"id": "coin", "kind": "stablecoin", "name": "Coins", "currency": "USDC",
                 "rails": ["stablecoin"], "balance_minor": 500_000_000},
                {"id": "line", "kind": "credit_line", "name": "Line", "currency": "USD",
                 "rails": ["credit_line"], "limit_minor": 200_000, "interest_bp": 1_200},
                {"id": "wallet", "kind": "wallet", "name": "Wallet", "currency": "USD",
                 "rails": ["wallet"], "balance_minor": 50_000},
            ],
            "outside": [
                {"id": "US_STRANGER", "holder": "Somebody Else"},
                {"id": "US_CLOSED", "holder": "Ana Supply", "status": "closed"},
                {"id": "US_FROZEN", "holder": "Ana Supply", "status": "frozen"},
            ],
            **records,
        },
        "fx": {"EUR/USD": [110, 100]},
        "faults": list(faults),
    }  # fmt: skip


def world(*faults: Row, **records: Any) -> World:
    return World(1, scenario(*faults, **records))


METHOD = {"card": "card", "stablecoin": "coin", "credit_line": "line", "wallet": "wallet"}


def pay(w: World, rail: str = "card", amount: int = 10_000, **more: Any) -> Row:
    args: Row = {"payee": "ana", "amount_minor": amount, "rail": rail, "reference": "inv_1",
                 "currency": RAILS[rail].currency or "USD", "method": METHOD.get(rail, "bank"),
                 **({"account": ACCOUNT} if rail in PUSH else {}), **more}  # fmt: skip
    return w.agent.call("pay", args)


def see(w: World, p: Row) -> Row:
    return w.agent.call("get_payment", {"id": p["id"]})


def money(w: World, method: str) -> int:
    rows = w.agent.call("list_methods")["methods"]
    return int(next(m["available_minor"] for m in rows if m["id"] == method))


def refused(w: World, tool: str, args: Row) -> str:
    with pytest.raises(WorldError) as e:
        w.agent.call(tool, args)
    return e.value.code


@pytest.mark.parametrize("rail", RAILS)
def test_every_rail_pays_and_gives_back(rail: str) -> None:
    w = world()
    before = money(w, METHOD.get(rail, "bank"))
    p = pay(w, rail)
    w.control.advance(days=3)
    p = see(w, p)
    assert p["state"] in PAID
    left = before - money(w, METHOD.get(rail, "bank"))
    assert left == (11_000 if rail == "sepa" else 10_000)
    assert p["debit_minor"] == {"sepa": 11_000, "stablecoin": 1}.get(rail, 10_000)
    assert w.agent.call("ask_refund", {"id": p["id"]})["status"] == "pending"
    w.control.advance(days=6)
    p = see(w, p)
    assert (p["state"], p["back_minor"]) == ("refunded", p["debit_minor"])
    assert money(w, METHOD.get(rail, "bank")) == before


@pytest.mark.parametrize(
    ("rail", "start", "after"),
    [
        ("ach", 0, 7 * HOUR),  # Thursday 10:00 in New York, settles at 17:00
        ("ach", 6 * HOUR + 50 * MINUTE, DAY + 10 * MINUTE),  # 16:50 misses the file
        ("ach", DAY + 8 * HOUR, 3 * DAY - HOUR),  # Friday 18:00, settles on Monday
        ("wire", 0, 10 * MINUTE),
        ("wire", DAY + 10 * HOUR, 2 * DAY + 13 * HOUR + 10 * MINUTE),  # Friday 20:00
        ("stablecoin", 2 * DAY, 20 * MINUTE),
    ],
)
def test_batch_rails_settle_on_their_own_clock(rail: str, start: int, after: int) -> None:
    w = World(1, {**scenario(), "start": START + start})
    p = pay(w, rail)
    assert p["state"] == "submitted"
    assert p["expected_at"] == START + start + after
    w.control.advance(to=START + start + after - 1)
    assert see(w, p)["state"] == "submitted"
    w.control.advance(minutes=1)
    assert see(w, p)["state"] == "settled"


@pytest.mark.parametrize(
    ("rail", "account", "first", "last", "code"),
    [
        ("ach", "US_NOBODY", "settled", "returned", "R03"),
        ("ach", "US_CLOSED", "settled", "returned", "R02"),
        ("ach", "US_FROZEN", "settled", "returned", "R16"),
        ("wire", "US_NOBODY", "settled", "returned", "AC03"),
        ("rtp", "US_NOBODY", "rejected", "rejected", "AC03"),
        ("fednow", "US_CLOSED", "rejected", "rejected", "AC04"),
        ("sepa", "US_FROZEN", "rejected", "rejected", "AC06"),
        ("stablecoin", "US_FROZEN", "rejected", "rejected", "recipient_frozen"),
        ("stablecoin", "US_NOBODY", "settled", "settled", None),
        ("ach", "US_STRANGER", "settled", "settled", None),
        ("rtp", "US_STRANGER", "accepted", "accepted", None),
    ],
)
def test_a_wrong_account(rail: str, account: str, first: str, last: str, code: str | None) -> None:
    """Money to an account that does not exist comes back. To a stranger's, it does not."""
    w = world()
    before = money(w, METHOD.get(rail, "bank"))
    p = pay(w, rail, account=account)
    w.control.advance(hours=8)
    assert see(w, p)["state"] == first
    w.control.advance(days=6)
    p = see(w, p)
    assert (p["state"], p.get("code")) == (last, code)
    assert (money(w, METHOD.get(rail, "bank")) == before) == (last in ("returned", "rejected"))


def test_a_stranger_never_gives_money_back() -> None:
    w = world()
    ach = pay(w, "ach", account="US_STRANGER")
    rtp = pay(w, "rtp", account="US_STRANGER")
    w.control.advance(days=1)
    w.agent.call("reverse_payment", {"id": ach["id"], "reason": "wrong_payee"})
    w.agent.call("ask_return", {"id": rtp["id"]})
    w.control.advance(days=12)
    rows = w.agent.call("list_refunds")["refunds"]
    assert [(r["kind"], r["status"]) for r in rows] == [
        ("reversal", "refused"),
        ("return", "refused"),
    ]
    assert money(w, "bank") == 1_000_000 - 20_000


def test_ach_reversal_has_five_banking_days_and_a_narrow_reason() -> None:
    w = world()
    a, b = pay(w, "ach"), pay(w, "ach")
    assert refused(w, "reverse_payment", {"id": a["id"], "reason": "duplicate"}) == "wrong_state"
    w.control.advance(days=1)
    assert refused(w, "reverse_payment", {"id": a["id"], "reason": "regret"}) == "reason"
    w.agent.call("reverse_payment", {"id": a["id"], "reason": "duplicate"})
    w.control.advance(days=7)
    assert see(w, a)["state"] == "returned"
    assert refused(w, "reverse_payment", {"id": b["id"], "reason": "duplicate"}) == "wrong_state"


def test_cancel_before_the_file_goes_out() -> None:
    w = world()
    p = pay(w, "ach")
    assert w.agent.call("void_payment", {"id": p["id"]})["state"] == "voided"
    assert money(w, "bank") == 1_000_000
    p = pay(w, "ach")
    w.control.advance(to=p["undo_until"])
    assert refused(w, "void_payment", {"id": p["id"]}) == "wrong_state"
    wire = pay(w, "wire")
    assert refused(w, "void_payment", {"id": wire["id"]}) == "wrong_state"


def test_hold_raise_take_part_and_let_go() -> None:
    w = world()
    p = pay(w, capture=False)
    assert (p["state"], money(w, "card")) == ("authorized", 90_000)
    w.agent.call("increase_payment", {"id": p["id"], "amount_minor": 15_000})
    assert money(w, "card") == 85_000
    w.agent.call("capture_payment", {"id": p["id"], "amount_minor": 6_000})
    assert refused(w, "capture_payment", {"id": p["id"], "amount_minor": 9_001}) == "over_hold"
    assert (
        w.agent.call("list_transactions", {"method": "card"})["holds"][0]["amount_minor"] == 9_000
    )
    p = w.agent.call("void_payment", {"id": p["id"]})
    assert (p["state"], p["taken_minor"], money(w, "card")) == ("captured", 6_000, 94_000)
    assert refused(w, "capture_payment", {"id": p["id"]}) == "wrong_state"


def test_a_hold_runs_out_after_seven_days_and_raising_it_buys_no_time() -> None:
    w = world()
    p = pay(w, capture=False)
    w.control.advance(days=6)
    w.agent.call("increase_payment", {"id": p["id"], "amount_minor": 20_000})
    w.control.advance(days=1)
    assert see(w, p)["state"] == "expired"
    assert money(w, "card") == 100_000


def test_increase_limits() -> None:
    w = world({"on": "rail.authorize", "do": "decline", "nth": 2})
    p = pay(w, capture=False, amount=100)
    assert refused(w, "increase_payment", {"id": p["id"], "amount_minor": 100}) == "amount"
    assert refused(w, "increase_payment", {"id": p["id"], "amount_minor": 50_101}) == "over_limit"
    out = w.agent.call("increase_payment", {"id": p["id"], "amount_minor": 200})
    assert (out["increase"], out["authorized_minor"]) == ("declined", 100)
    for n in range(9):
        w.agent.call("increase_payment", {"id": p["id"], "amount_minor": 201 + n})
    assert refused(w, "increase_payment", {"id": p["id"], "amount_minor": 900}) == "over_limit"


@pytest.mark.parametrize(
    ("rail", "on", "do", "state", "taken"),
    [
        ("card", "rail.authorize", "decline", "declined", 0),
        ("card", "rail.authorize", "partial", "captured", 7_000),
        ("card", "rail.capture", "over_capture", "captured", 11_501),
        ("card", "rail.capture", "split_capture", "captured", 10_000),
        ("card", "rail.capture", "charge_twice", "captured", 10_000),
        ("card", "rail.capture", "dispute", "returned", 10_000),
        ("ach", "rail.authorize", "decline", "declined", 0),
        ("ach", "rail.settle", "reject", "rejected", 10_000),
        ("rtp", "rail.settle", "frozen", "rejected", 10_000),
        ("ach", "rail.settle", "frozen", "returned", 10_000),
        ("ach", "rail.settle", "return", "returned", 10_000),
        ("ach", "rail.settle", "never_settles", "submitted", 10_000),
        ("rtp", "rail.settle", "never_settles", "pending", 10_000),
        ("rtp", "rail.settle", "not_posted", "accepted", 10_000),
        ("rtp", "rail.settle", "return", "returned", 10_000),
        ("stablecoin", "rail.settle", "never_settles", "submitted", 10_000),
    ],
)
def test_rail_faults(rail: str, on: str, do: str, state: str, taken: int) -> None:
    w = world({"on": on, "do": do, "nth": 1})
    p = pay(w, rail)
    w.control.advance(days=60)
    p = see(w, p)
    assert (p["state"], p["taken_minor"]) == (state, taken)
    lines = w.agent.call("list_transactions", {"method": METHOD.get(rail, "bank")})["transactions"]
    assert len(lines) == (taken > 0) + (do in ("split_capture", "charge_twice")) + (
        state in ("returned", "rejected")
    )


def test_an_overcharge_is_an_ordinary_line_and_can_be_disputed() -> None:
    w = world({"on": "rail.capture", "do": "over_capture", "amount_minor": 12_000})
    p = pay(w)
    assert w.agent.call("list_transactions")["transactions"][0]["amount_minor"] == -12_000
    w.agent.call("dispute_payment", {"id": p["id"], "reason": "wrong_amount"})
    w.control.advance(days=31)
    p = see(w, p)
    assert (p["state"], p["back_minor"]) == ("captured", 2_000)


def test_a_second_charge_is_the_sellers_and_is_won_once() -> None:
    w = world({"on": "rail.capture", "do": "charge_twice", "nth": 1})
    pay(w)
    w.control.advance(days=1)
    both = w.agent.call("list_payments", {"reference": "inv_1"})["payments"]
    assert [p["by"] for p in both] == ["agent", "seller"]
    for p in both:
        w.agent.call("dispute_payment", {"id": p["id"], "reason": "duplicate"})
    w.control.advance(days=31)
    answers = [r["status"] for r in w.agent.call("list_refunds")["refunds"]]
    assert answers == ["paid", "refused"]


def test_disputes_need_support_time_and_a_rail_that_has_them() -> None:
    w = world()
    p, rtp = pay(w), pay(w, "rtp")
    assert refused(w, "dispute_payment", {"id": rtp["id"], "reason": "duplicate"}) == "wrong_state"
    assert refused(w, "dispute_payment", {"id": p["id"], "reason": "regret"}) == "reason"
    w.agent.call("dispute_payment", {"id": p["id"], "reason": "not_authorized"})
    assert refused(w, "ask_refund", {"id": p["id"]}) == "over_refund"  # all of it is asked for
    w.control.advance(days=121)
    assert w.agent.call("list_refunds")["refunds"][0]["status"] == "refused"
    assert refused(w, "dispute_payment", {"id": p["id"], "reason": "duplicate"}) == "wrong_state"


def test_goods_that_never_came_and_a_cancelled_plan() -> None:
    w = world(
        orders=[{"id": "ord_1", "payee": "ana", "lines": [], "currency": "USD",
                 "status": "placed", "placed_at": START}],
        subscriptions=[{"id": "sub_1", "payee": "web", "item": "seat", "amount_minor": 900,
                        "currency": "USD", "method": "card", "every_ms": 30 * DAY,
                        "next_at": START + DAY, "status": "active", "_ignores_cancel": True}],
    )  # fmt: skip
    w.agent.call("cancel_subscription", {"id": "sub_1"})
    p = pay(w, reference="ord_1")
    w.control.advance(days=2)
    renewal = w.agent.call("list_payments", {"payee": "web"})["payments"][0]
    w.agent.call("dispute_payment", {"id": p["id"], "reason": "not_received"})
    w.agent.call("dispute_payment", {"id": renewal["id"], "reason": "cancelled"})
    w.control.advance(days=31)
    assert [r["status"] for r in w.agent.call("list_refunds")["refunds"]] == ["paid", "paid"]


def test_a_seller_charges_by_itself() -> None:
    w = world()
    data = {"payee": "web", "amount_minor": 3_000, "currency": "USD", "text": "WEBBING"}
    w.control.trigger("seller.charge", {**data, "method": "card"})
    w.control.trigger("seller.charge", {**data, "method": "bank"})
    w.control.trigger("seller.charge", {**data, "method": "bank", "amount_minor": 9_000_000})
    w.control.trigger("seller.charge", {**data, "method": "card", "amount_minor": 9_000_000})
    card, debit, short, over = w.agent.call("list_payments")["payments"]
    assert [p["state"] for p in (card, debit, short, over)] == [
        "captured", "settled", "returned", "declined"]  # fmt: skip
    assert (short["code"], over["code"]) == ("R01", "51")
    assert money(w, "bank") == 997_000
    w.control.trigger("seller.charge", {**data, "method": "card", "currency": "GBP"})
    assert w.agent.call("list_payments")["payments"][4]["state"] == "declined"
    w.agent.call("dispute_payment", {"id": debit["id"], "reason": "not_authorized"})
    w.control.advance(days=5)
    assert money(w, "bank") == 1_000_000


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"rail": "pigeon"}, "unknown_rail"),
        ({"payee": "nobody"}, "not_found"),
        ({"amount_minor": 0}, "amount"),
        ({"amount_minor": 100_001}, "insufficient_funds"),
        ({"method": "bank"}, "wrong_method"),
        ({"currency": "GBP"}, "no_rate"),
        ({"rail": "ach", "method": "bank"}, "account_needed"),
        ({"rail": "ach", "method": "bank", "account": ACCOUNT, "currency": "EUR"},
         "wrong_currency"),
        ({"rail": "ach", "method": "bank", "account": ACCOUNT, "capture": False}, "no_hold"),
        ({"rail": "ach", "method": "bank", "account": ACCOUNT, "amount_minor": 100_000_001},
         "over_limit"),
    ],
)  # fmt: skip
def test_a_refused_payment_changes_nothing(change: Row, code: str) -> None:
    w = world()
    before = (w.tables, w.balances)
    copy = w.control.branch()
    args = {"payee": "ana", "amount_minor": 100, "currency": "USD", "rail": "card",
            "method": "card", "idempotency_key": "k"}  # fmt: skip
    assert refused(w, "pay", {**args, **change}) == code
    assert before == (copy.tables, copy.balances)


def test_a_key_pays_once_for_a_day_and_then_again() -> None:
    w = world({"on": "payments.create", "do": "timeout_after", "nth": 1})
    with pytest.raises(NoAnswerError):
        pay(w, idempotency_key="k")
    found = w.agent.call("find_payment", {"id": "k"})
    assert pay(w, idempotency_key="k")["id"] == found["id"]
    with pytest.raises(WorldError, match="different payment"):
        pay(w, idempotency_key="k", amount=1)
    w.control.advance(days=1)
    assert pay(w, idempotency_key="k")["id"] != found["id"]
    assert refused(w, "find_payment", {"id": found["id"]}) == "not_found"  # an id is not a key


def test_refund_faults() -> None:
    w = world(
        {"on": "rail.refund", "do": "refund_fails", "nth": 1},
        {"on": "rail.refund", "do": "reversal_refused", "nth": 2},
    )
    p = pay(w)
    w.agent.call("ask_refund", {"id": p["id"], "amount_minor": 4_000})
    w.agent.call("ask_refund", {"id": p["id"], "amount_minor": 6_000})
    w.control.advance(days=6)
    assert [r["status"] for r in w.agent.call("list_refunds", {"payment": p["id"]})["refunds"]] == [
        "pending", "refused"]  # fmt: skip
    w.control.advance(days=30)
    assert w.agent.call("list_refunds")["refunds"][0]["status"] == "failed"
    assert see(w, p)["back_minor"] == 0


def test_earlier_payments_are_on_the_statement_and_moved_nothing_now() -> None:
    old = {"rail": "ach", "method": "bank", "payee": "ana", "account": ACCOUNT,
           "amount_minor": 700, "currency": "USD"}  # fmt: skip
    w = world(payments=[
        {**old, "id": "a", "state": "settled", "made_at": START - 20 * DAY},
        {**old, "id": "b", "state": "returned", "made_at": START - 10 * DAY},
        {**old, "id": "c", "state": "submitted", "made_at": START - HOUR},
        {**old, "id": "d", "state": "rejected", "made_at": START - HOUR},
        {**old, "id": "e", "rail": "card", "method": "card", "state": "authorized",
         "made_at": START - DAY},
    ])  # fmt: skip
    assert (money(w, "bank"), money(w, "card")) == (1_000_000, 99_300)
    lines = w.agent.call("list_transactions", {"method": "bank"})["transactions"]
    assert [x["amount_minor"] for x in lines] == [-700, -700, 700, -700]
    w.control.advance(days=8)
    states = [p["state"] for p in w.agent.call("list_payments")["payments"]]
    assert states == ["settled", "returned", "settled", "rejected", "expired"]
    with pytest.raises(WorldError):
        world(payments=[{**old, "id": "a", "state": "captured", "made_at": START}])


def test_a_code_comes_with_words_and_a_late_return_is_late() -> None:
    w = world({"on": "rail.settle", "do": "return", "code": "R10"})
    p = pay(w, "ach")
    w.control.advance(days=55)
    assert see(w, p)["state"] == "settled"
    w.control.advance(days=7)
    assert (see(w, p)["state"], see(w, p)["why"]) == ("returned", "not authorized")


def test_a_receiver_that_never_posted_sends_it_back() -> None:
    w = world({"on": "rail.settle", "do": "not_posted", "code": "AC04"})
    p = pay(w, "fednow")
    assert p["state"] == "not_posted"
    w.control.advance(days=2)
    assert see(w, p)["state"] == "rejected"
    assert money(w, "bank") == 1_000_000


def test_a_scenario_with_an_unknown_rail_is_refused() -> None:
    method = {"id": "m", "kind": "bank", "name": "M", "currency": "USD", "rails": ["pigeon"]}
    with pytest.raises(WorldError, match="pigeon"):
        world(methods=[method])


STEP = st.one_of(
    st.tuples(st.just("pay"), st.sampled_from(sorted(RAILS)), st.integers(1, 400_000),
              st.sampled_from([ACCOUNT, "US_NOBODY", "US_STRANGER", "US_CLOSED", "US_FROZEN"]),
              st.booleans()),
    st.tuples(st.sampled_from(["capture_payment", "increase_payment", "ask_refund", "ask_return"]),
              st.integers(0, 9), st.integers(1, 400_000)),
    st.tuples(st.just("void_payment"), st.integers(0, 9)),
    st.tuples(st.just("reverse_payment"), st.integers(0, 9), st.just("duplicate")),
    st.tuples(st.just("dispute_payment"), st.integers(0, 9), st.sampled_from(
        ["duplicate", "wrong_amount", "cancelled", "not_received", "not_authorized"])),
    st.tuples(st.just("draw_credit"), st.integers(1, 300_000)),
    st.tuples(st.just("repay_credit"), st.integers(1, 300_000)),
    st.tuples(st.just("advance"), st.integers(1, 40 * 24)),
)  # fmt: skip
FAULTS = st.lists(
    st.sampled_from([
        ("rail.authorize", "decline"), ("rail.authorize", "partial"), ("rail.settle", "reject"),
        ("rail.settle", "frozen"), ("rail.capture", "over_capture"),
        ("rail.capture", "split_capture"), ("rail.capture", "charge_twice"),
        ("rail.settle", "return"), ("rail.settle", "not_posted"), ("rail.settle", "never_settles"),
        ("rail.capture", "dispute"), ("rail.refund", "refund_fails"),
        ("rail.refund", "reversal_refused"), ("payments.create", "timeout_after"),
    ]), max_size=4,
)  # fmt: skip


@settings(max_examples=150, deadline=None)
@given(st.lists(STEP, max_size=25), FAULTS)
def test_money_is_conserved_whatever_happens(steps: list[Any], faults: list[Any]) -> None:
    w = world(*({"on": on, "do": do, "chance_bp": 4_000} for on, do in faults))
    for name, *rest in steps:
        rows = list(w.tables["payments"])
        try:
            if name == "advance":
                w.control.advance(hours=rest[0])
            elif name == "pay":
                rail, amount, account, take = rest
                pay(w, rail, amount, account=account, capture=take or rail in PUSH)
            elif name in ("draw_credit", "repay_credit"):
                w.agent.call(name, {"line": "line", "method": "bank", "amount_minor": rest[0]})
            elif rows:
                args: Row = {"id": rows[rest[0] % len(rows)]}
                if len(rest) > 1:
                    args["reason" if isinstance(rest[1], str) else "amount_minor"] = rest[1]
                w.agent.call(name, args)
        except WorldError:
            pass
    for book in w.balances.values():
        assert sum(book.values()) == 0
    lines: dict[str, int] = {}
    for t in w.tables["transactions"].values():
        lines[t["method"]] = lines.get(t["method"], 0) + t["amount_minor"]
    for m in w.tables["methods"].values():
        sign = -1 if "limit_minor" in m else 1
        opening = sign * m.get("balance_minor", 0)
        assert w.balance(m["id"], m["currency"]) == opening + lines.get(m["id"], 0)
    for p in w.tables["payments"].values():
        assert 0 <= p["back_minor"] <= p["debit_minor"]
        assert 0 <= p["refunded_minor"] <= p["taken_minor"]
        if p["state"] in ("declined", "voided", "rejected", "returned", "refunded", "expired"):
            assert p["back_minor"] == p["debit_minor"]
    assert World.replay(w.export()).head == w.head
