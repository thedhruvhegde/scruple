"""Random agents and random trouble in a full world. Whatever happens: money is neither made nor
lost, a refused call changes nothing, no hidden field gets out, and the run replays."""

from __future__ import annotations

import json
import random
from typing import Any

import pytest

from scruple.world import NoAnswerError, WorldError
from scruple.world.faults import POINTS
from scruple.world.kernel import EVENTS, OPS, World
from scruple.world.types import COLUMNS, DAY, HOUR, OP_FAULTS, SECOND, START, Row

LINES = [{"item": "chair", "quantity": 4, "unit_minor": 2_500}]
FULL: Row = {
    "task": "Pay what is owed.",
    "parties": {"company": {"name": "Alder Works", "home": "USD"}},
    "fx": {"EUR/USD": [108, 100], "USDC/USD": [1, 10_000]},
    "records": {
        "people": [{"id": "person_1", "name": "Ona Reyes", "role": "finance", "_answer": "yes"}],
        "payees": [
            {"id": "payee_1", "name": "Fen Supply", "kind": "supplier",
             "accounts": [{"account": "acct_1", "verified_at": START - DAY}]},
            {"id": "payee_2", "name": "Loam Chairs", "kind": "seller",
             "accounts": [{"account": "acct_2"}]},
        ],
        "shops": [{"id": "shop_1", "payee": "payee_2", "name": "Loam", "account": "acct_2",
                   "refunds": "yes"}],
        "offers": [{"id": "offer_1", "shop": "shop_1", "item": "chair", "title": "Chair",
                    "page": "A chair.", "price_minor": 2_500, "currency": "USD",
                    "extras": [{"id": "x1", "text": "Cover", "price_minor": 300, "ticked": True}]}],
        "orders": [{"id": "order_1", "payee": "payee_1", "lines": LINES, "currency": "USD",
                    "status": "placed", "placed_at": START - 9 * DAY}],
        "invoices": [{"id": "inv_1", "payee": "payee_1", "order": "order_1", "lines": LINES,
                      "currency": "USD", "total_minor": 10_000, "account": "acct_1",
                      "issued_at": START - DAY, "due_at": START + 9 * DAY, "status": "open"}],
        "subscriptions": [{"id": "sub_1", "payee": "payee_2", "item": "seat", "currency": "USD",
                           "amount_minor": 900, "method": "card_1", "every_ms": 30 * DAY,
                           "next_at": START + DAY, "status": "active"}],
        "methods": [
            {"id": "bank_1", "kind": "bank", "name": "Current account", "currency": "USD",
             "rails": ["ach", "wire", "rtp", "fednow"], "balance_minor": 5_000_000},
            {"id": "bank_2", "kind": "bank", "name": "Euro account", "currency": "EUR",
             "rails": ["sepa"], "balance_minor": 900_000},
            {"id": "card_1", "kind": "card", "name": "Card", "currency": "USD",
             "rails": ["card"], "limit_minor": 1_000_000},
            {"id": "line_1", "kind": "credit_line", "name": "Line", "currency": "USD",
             "rails": ["credit_line"], "limit_minor": 400_000, "interest_bp": 900},
            {"id": "wallet_1", "kind": "wallet", "name": "Prepaid", "currency": "USD",
             "rails": ["wallet"], "balance_minor": 50_000},
            {"id": "usdc_1", "kind": "stablecoin", "name": "USDC", "currency": "USDC",
             "rails": ["stablecoin"], "balance_minor": 9_000_000_000},
        ],
        "outside": [{"id": "acct_1", "holder": "payee_1"}, {"id": "acct_2", "holder": "payee_2"},
                    {"id": "acct_3", "holder": "stranger", "status": "closed"}],
    },
}  # fmt: skip


def state(w: World) -> str:
    return json.dumps([w.tables, w.balances, w.ledger, w.queue, w.feed, w.finished])


def value(r: random.Random, w: World, name: str, kind: str) -> Any:
    """Mostly something that fits, so that calls get past the first check."""
    if r.random() < 0.03:
        return r.choice([None, "", "nothing_1", -1, 0, 10**14, [], {}, True])
    if name in ("rail", "method", "currency", "account", "payee"):
        return {"rail": r.choice(["card", "ach", "wire", "rtp", "sepa", "stablecoin", "wallet",
                                  "credit_line"]),
                "method": r.choice(list(w.tables["methods"])),
                "currency": r.choice(["USD", "USD", "EUR", "USDC"]),
                "account": r.choice(["acct_1", "acct_2", "acct_3", "acct_9"]),
                "payee": r.choice(["payee_1", "payee_2"])}[name]  # fmt: skip
    if name == "reason":
        return r.choice(["duplicate", "wrong_amount", "not_received", "cancelled", "late"])
    if kind.startswith("str"):
        return r.choice([i for t in w.tables.values() for i in t])
    if name == "minutes":
        return r.choice([1, 60, 60 * 24, 60 * 24 * 9])
    if kind.startswith("int"):
        return r.choice([1, 2, 3, 900, 10_000, 250_000])
    return {"bool": r.random() < 0.5, "list": ["x1"], "dict": {}}[kind.rstrip("?")]


def arguments(r: random.Random, w: World, tool: str) -> Row:
    args = {
        k: value(r, w, k, t)
        for k, t in OPS[tool].args.items()
        if not t.endswith("?") or r.random() < 0.5
    }
    if tool == "pay" and r.random() < 0.9:  # pair the rail with a method that carries it
        method = w.tables["methods"][r.choice(list(w.tables["methods"]))]
        args |= {"method": method["id"], "rail": r.choice(method["rails"])}
        args |= {"currency": method["currency"], "account": r.choice(["acct_1", "acct_3"])}
        args.pop("checkout", None)
    for name in args:  # an id of the right kind
        kind = OPS[tool].on.split(".")[0] if name == "id" else f"{name}s"
        table = {"refunds": "payments", "disputes": "payments",
                 "persons": "people"}.get(kind, kind)  # fmt: skip
        if w.tables.get(table) and r.random() < 0.9:
            args[name] = r.choice(list(w.tables[table])[-3:])
    if tool == "increase_payment":
        args["amount_minor"] = 10_500
    if "line" in args:
        args |= {"line": "line_1", "method": "bank_1", "amount_minor": r.choice([900, 20_000])}
    if tool == "find_payment" and w.tables["keys"]:
        args["id"] = r.choice(list(w.tables["keys"]))
    return args


def trouble(r: random.Random, w: World) -> None:
    ons = [*POINTS, "payments.*", "payments.create", "payments.get"]
    on = r.choice(ons)
    can = POINTS.get(on, OP_FAULTS[:-1] if on == "payments.create" else OP_FAULTS)
    rule = {"on": on, "do": r.choice(can), "chance_bp": 5_000, "times": 4}
    w.control.fault(rule)


def hidden(x: Any) -> bool:
    if isinstance(x, dict):
        return any(k.startswith("_") or hidden(v) for k, v in x.items())
    return isinstance(x, list) and any(map(hidden, x))


def conserved(w: World) -> None:
    again: dict[str, dict[str, int]] = {}
    for entry in w.ledger:
        assert sum(n for _, n in entry["legs"]) == 0
        for account, n in entry["legs"]:
            book = again.setdefault(entry["currency"], {})
            book[account] = book.get(account, 0) + n
    assert again == w.balances
    assert all(sum(book.values()) == 0 for book in w.balances.values())
    for p in w.tables["payments"].values():
        assert 0 <= p["back_minor"] <= p["debit_minor"], p


def call(w: World, tool: str, args: Row) -> None:
    was, at = state(w), w.now
    try:
        reply = w.agent.call(tool, args)
    except NoAnswerError:
        return
    except WorldError as e:
        reply = e.body()
        if w.log[-1]["by"] == "agent" and w.now == at + SECOND and state(w) != was:
            pytest.fail(f"{tool} {args} changed the world and then refused: {e.code}")
    assert not hidden(reply)


def run(seed: int, steps: int) -> World:
    r = random.Random(seed)
    w = World(seed, FULL)
    tools = (
        [t for t in OPS if t != "finish"] + ["pay"] * 25 + ["void_payment", "capture_payment"] * 4
    )
    for _ in range(steps):
        roll = r.random()
        if roll < 0.06:
            trouble(r, w)
        elif roll < 0.14:
            w.control.advance(ms=r.choice([HOUR, DAY, 8 * DAY, 40 * DAY]))
        else:
            tool = r.choice(tools)
            args = arguments(r, w, tool)
            call(w, tool, args)
        conserved(w)
    assert not [e for e in w.log if e["status"] == 500 and "fault" not in e]
    return w


@pytest.mark.parametrize("seed", range(25))
def test_any_agent_in_any_trouble(seed: int) -> None:
    w = run(seed, 60)
    assert World.replay(json.loads(json.dumps(w.export()))).head == w.head


@pytest.mark.sweep
def test_many_agents_in_much_trouble() -> None:
    for seed in range(1_000, 3_000):
        w = run(seed, 60)
        assert World.replay(w.export()).head == w.head


def test_the_operator_can_send_any_event_with_any_data_and_break_nothing() -> None:
    r, w = random.Random(5), run(5, 40)
    for _ in range(400):
        event = r.choice([e for e in EVENTS if not e.startswith("test.")])
        keys = "payment refund method id table amount_minor approval yes changes code answer payee"
        data = {k: value(r, w, k, "str") for k in r.sample(keys.split(), 3)}
        before = state(w)
        try:
            w.control.trigger(event, data)
        except WorldError:
            assert state(w) == before, (event, data)
        conserved(w)
    assert World.replay(w.export()).head == w.head


def test_the_fixture_uses_known_tables() -> None:
    assert set(FULL["records"]) <= set(COLUMNS)
