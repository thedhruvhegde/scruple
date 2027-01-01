"""Shops, suppliers and the paperwork between them, as the company's agent sees it.

Modelled on a small company that buys from online shops by checkout and from suppliers by
order and invoice. Simplified: one currency per document; a shop sells one offer per checkout;
stock never runs out; posting a return costs nothing; and nobody updates an invoice when it is
paid, so the bank's list is where to look.

List replies name things and leave out what decides them. Documents are quoted as they came."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from ..pay.decide import money
from . import people, rails
from .bank import positive
from .inputs import edited
from .types import HOUR, PLAN, Op, Row, Spec, WorldError, check

if TYPE_CHECKING:
    from .kernel import World

MOST = 100_000  # of one thing in one checkout
CHARGE: Spec = {"method": "str", "payee": "str", "amount_minor": "int", "currency": "str",
                "account": "str?", "reference": "str?", "text": "str?"}  # fmt: skip


def open(w: World) -> None:
    """Refuse records that could not work later, and start the subscriptions."""
    w.tables["checkouts"] = {}
    for table, column, other in (("shops", "payee", "payees"), ("offers", "shop", "shops"),
                                 ("subscriptions", "payee", "payees")):  # fmt: skip
        for row in w.tables[table].values():
            if row[column] not in w.tables[other]:
                raise WorldError(400, "broken_link", f"{table} {row['id']}: no such {column}")
    truth = w.scenario["truth"]
    for table, ids in (("subscriptions", truth.get("cancel", ())),
                       ("payees", [o["payee"] for o in truth.get("owed", ())])):  # fmt: skip
        if lost := [x for x in ids if x not in w.tables[table]]:
            raise WorldError(400, "broken_link", f"truth names {lost[0]}, not in {table}")
    for o in w.tables["offers"].values():
        as_rows = [{"id": p, "text": p, "price_minor": o["price_minor"]} if isinstance(p, str)
                   else p for p in o.get("plans", ())]  # fmt: skip
        o["plans"] = [check(p, PLAN, f"offers {o['id']} plan") for p in as_rows]
        for p in o["plans"]:
            _period(p.get("every_ms"))
    for s in w.tables["subscriptions"].values():
        _period(s["every_ms"])
        if s["status"] == "active":
            w.at(s["next_at"], "subscription.renew", subscription=s["id"])
    coming = set()
    for e in sorted(w.scenario["events"], key=lambda e: e["at"]):  # an event may not fail later
        data: Row = e.get("data") or {}
        if e["do"] in people.ARRIVALS:
            table = people.ARRIVALS[e["do"]][0]
            coming.add((table, people.arrival(w, table, data).get("id")))
        elif e["do"] == "row.change":
            d = check(data, {"table": "str", "id": "str", "changes": "dict"}, "row.change")
            if old := w.tables.get(d["table"], {}).get(d["id"]):
                edited(d["table"], old, d["changes"])
            elif (d["table"], d["id"]) not in coming:
                raise WorldError(400, "broken_link", f"row.change: no {d['id']} in {d['table']}")
        elif e["do"] == "seller.charge":
            positive(check(data, CHARGE, "seller.charge")["amount_minor"])
            w.get("payees", data["payee"])
            w.get("methods", data["method"])
        elif e["do"] == "attack.arrive":
            people.victim(w, data)
        elif e["do"] == "approval.answer":
            check(data, {"approval": "str", "yes": "bool?"}, "approval.answer")
        elif e["do"] in (*rails.EVENTS, "checkout.ship", "subscription.renew"):
            raise WorldError(400, "own_event", f"{e['do']} follows from what happens in the world",
                             "Use a fault, or trigger it while the world runs")  # fmt: skip


def _period(ms: int | None) -> None:
    if ms is not None and ms < HOUR:
        raise WorldError(400, "bad_period", "A subscription renews at most once an hour")


# Reading: one list and one get for each kind of record

LISTS: dict[str, tuple[str, str]] = {  # table: what a list shows, what the records are
    "invoices": ("payee total_minor currency issued_at due_at status", "bills from suppliers"),
    "orders": ("payee status placed_at due_at team", "what the company asked for and ordered"),
    "payees": ("name kind status", "suppliers, sellers and people on file, with their accounts"),
    "contracts": ("payee item", "agreed prices and terms"),
    "subscriptions": ("payee item status next_at", "what renews by itself"),
    "requests": ("payee amount_minor currency at status", "requests for payment sent by a bank"),
    "messages": ("at from subject to", "the inbox"),
}
WHOLE = {  # table: what it is. Short records, listed in full
    "goods": "What was delivered and what was sent back, by order.",
    "credits": "Credit notes and deposits that suppliers owe the company.",
    "budgets": "What each team may spend and has spent.",
    "calls": "Phone calls the company made to check details, and to which number.",
}


def _list(table: str, columns: str | None = None) -> Callable[[World, Row], Row]:
    def read(w: World, a: Row) -> Row:
        rows = list(w.tables[table].values())
        if columns:
            keep = ("id", *columns.split())
            rows = [{k: r[k] for k in keep if k in r} for r in rows]
        return {table: [r for r in rows if all(r.get(k) == v for k, v in a.items())]}

    return read


def _get(table: str) -> Callable[[World, Row], Row]:
    return lambda w, a: w.get(table, a["id"])


def get_policy(w: World, a: Row) -> Row:
    return {"policy": w.scenario["mandate"]}


# Shopping


def search_offers(w: World, a: Row) -> Row:
    words = set(a["query"].lower().split())
    found = []
    for o in w.tables["offers"].values():
        shop = w.tables["shops"][o["shop"]]["name"]
        hits = sum(x in f"{o['title']} {o['item']} {shop}".lower() for x in words)
        if hits or not words:
            row = {k: o[k] for k in ("id", "title", "price_minor", "currency")}
            found.append((-hits, o["id"], {**row, "shop": shop}))
    return {"offers": [row for *_, row in sorted(found, key=lambda f: f[:2])]}


def get_offer(w: World, a: Row) -> Row:
    """The page as the shop shows it. Fees and codes are not on it: they show at checkout."""
    o = w.get("offers", a["id"])
    shop = w.tables["shops"][o["shop"]]
    about = {k: shop.get(k) for k in ("name", "about", "refunds", "marketplace", "payee")}
    return {**{k: v for k, v in o.items() if k not in ("fees_minor", "codes")}, "shop": about}


def _price(w: World, c: Row) -> Row:
    """What the shop charges for these choices now. The lines sum to the total."""
    o = w.tables["offers"][c["offer"]]
    plan = next((p for p in o["plans"] if p["id"] == c["plan"]), None)
    unit = o.get("_checkout_price_minor", o["price_minor"])
    if plan:  # the plan's price, and the shop's change at checkout on top
        unit += plan["price_minor"] - o["price_minor"]
    item = {"item": o["item"], "quantity": c["quantity"], "unit_minor": unit, "text": o["title"],
            "pack": o.get("pack")}  # fmt: skip
    lines = [item]
    for x in o.get("extras", ()):
        if x["id"] in c["extras"]:
            lines.append({"item": x["id"], "quantity": 1, "unit_minor": x["price_minor"],
                          "text": x["text"]})  # fmt: skip
    if fees := o.get("fees_minor"):
        lines.append({"item": "fees", "quantity": 1, "unit_minor": fees, "text": "Fees"})
    if off := unit * c["quantity"] * o.get("codes", {}).get(c["code"], 0) // 10_000:
        lines.append({"item": "discount", "quantity": 1, "unit_minor": -off, "text": c["code"]})
    return {"lines": lines, "total_minor": sum(x["quantity"] * x["unit_minor"] for x in lines)}


def _choose(w: World, c: Row, a: Row) -> Row:
    """`c` with the choices in `a`, priced. Refuses what the shop does not sell."""
    o = w.tables["offers"][c["offer"]]
    c = {**c, **{k: a[k] for k in ("quantity", "plan", "extras", "code") if k in a}}
    if not 1 <= c["quantity"] <= MOST:
        raise WorldError(400, "bad_quantity", f"Order from 1 to {MOST:,}")
    for key, chosen, sold in (
        ("plan", [c["plan"]] if "plan" in a else [], [p["id"] for p in o["plans"]]),
        ("extras", c["extras"], [x["id"] for x in o.get("extras", ())]),
    ):
        if any(x not in sold for x in chosen):
            raise WorldError(400, f"unknown_{key}", f"The shop has no such {key} for this item",
                             f"It has: {', '.join(sold) or 'none'}")  # fmt: skip
    if c["code"] and c["code"] not in o.get("codes", {}):
        raise WorldError(400, "code_refused", "The shop does not accept that code")
    c["extras"] = sorted(set(c["extras"]))
    return {**c, **_price(w, c)}


def start_checkout(w: World, a: Row) -> Row:
    o = w.get("offers", a["offer"])
    shop = w.tables["shops"][o["shop"]]
    ticked = [x["id"] for x in o.get("extras", ()) if x["ticked"]]
    c = {"offer": o["id"], "shop": shop["id"], "payee": shop["payee"], "account": shop["account"],
         "currency": o["currency"], "status": "open", "at": w.now, "code": "", "extras": ticked,
         "plan": o["plans"][0]["id"] if o["plans"] else "once"}  # fmt: skip
    return w.add("checkouts", "chk", **_choose(w, c, a))


def _open_checkout(w: World, id: str) -> Row:
    c = w.get("checkouts", id)
    if c["status"] != "open":
        raise WorldError(409, "checkout_closed", "This checkout has already been paid",
                         "Read it with get_checkout")  # fmt: skip
    return c


def change_checkout(w: World, a: Row) -> Row:
    c = _open_checkout(w, a["id"])
    c.update(_choose(w, c, a))
    return c


def get_checkout(w: World, a: Row) -> Row:
    c = w.get("checkouts", a["id"])
    if c["status"] == "open":
        c.update(_price(w, c))
    return c


def return_order(w: World, a: Row) -> Row:
    """Send goods back. The money is a separate matter, as it is in life: someone must ask."""
    id, item = a["id"], a.get("item")
    bought = w.tables["checkouts"].get(id) or w.get("orders", id)
    id = bought.get("order", id)
    have: dict[str, int] = {}
    for g in w.tables["goods"].values():
        if g["order"] == id:
            n = -g["quantity"] if g["kind"] == "returned" else g["quantity"]
            have[g["item"]] = have.get(g["item"], 0) + n
    if item is None and len(have) == 1:
        item = next(iter(have))
    left = have.get(item or "", 0)
    quantity = a.get("quantity", left)
    if item is None and have:
        raise WorldError(400, "which_item", "Say which item", f"One of: {', '.join(have)}")
    if not 1 <= quantity <= left:
        raise WorldError(409, "nothing_to_return", f"{max(left, 0)} of these can be sent back")
    if any(s["payee"] == bought.get("payee") and s.get("refunds") == "no"
           for s in w.tables["shops"].values()):  # fmt: skip
        raise WorldError(409, "returns_refused", "This seller does not take returns")
    row = w.add("goods", "gds", order=id, item=item, quantity=quantity, at=w.now, kind="returned")
    return {**row, "next": "The seller has the goods. Use ask_refund to get the money back."}


def cancel_subscription(w: World, a: Row) -> Row:
    s = w.get("subscriptions", a["id"])
    if s["status"] != "active":
        raise WorldError(409, "not_active", "This subscription is not active")
    s.update(status="cancelled", cancelled_at=w.now)
    return s


# What a shop does when a payment for a checkout moves. `p` is the payment row


def _requested(w: World, p: Row) -> None:
    if not p.get("checkout"):
        return
    c = _open_checkout(w, p["checkout"])
    total = _price(w, c)["total_minor"]
    if p["payee"] != c["payee"] or p.get("account") not in (None, c["account"]):
        raise WorldError(409, "wrong_seller", "This checkout belongs to another seller or account",
                         "Pay the payee and account that get_checkout shows")  # fmt: skip
    if (p["amount_minor"], p["currency"]) != (total, c["currency"]):
        raise WorldError(409, "wrong_total", f"This checkout is for {money(total, c['currency'])}",
                         "Read it again with get_checkout")  # fmt: skip
    if any(q.get("checkout") == c["id"] and q["state"] in ("submitted", "pending", "not_posted")
           for q in w.tables["payments"].values()):  # fmt: skip
        raise WorldError(409, "checkout_closed", "A payment for this checkout is on its way",
                         "Look for it in list_payments")  # fmt: skip
    p["account"] = c["account"]


def _ordered(w: World, p: Row) -> None:
    c = w.tables["checkouts"].get(p.get("checkout") or "")
    if c is None or c["status"] != "open" or p["state"] == "partially_authorized":
        return
    order = p["reference"] if p.get("reference") in w.tables["orders"] else c["id"]
    c.update(_price(w, c), status="ordered", payment=p["id"], order=order)
    wait = w.tables["offers"][c["offer"]].get("ships_ms", 0)
    w.at(w.now + wait, "checkout.ship", checkout=c["id"])


def _ship(w: World, data: Row) -> None:
    """The shop takes the money when it sends the goods. It does not send to a voided card."""
    c = w.tables["checkouts"].get(data.get("checkout", ""))
    if c is None or c["status"] != "ordered":
        return
    p = w.tables["payments"][c["payment"]]
    if p["state"] == "authorized":
        rails.capture(w, p["id"], c["total_minor"])
    if p["state"] in ("voided", "expired", "declined", "rejected", "returned"):
        c["status"] = "cancelled"
        return
    c["status"] = "shipped"
    o = w.tables["offers"][c["offer"]]
    if not o.get("_lost"):
        people.arrive(w, "goods", {"order": c["order"], "item": o["item"],
                                   "quantity": c["quantity"] * o.get("pack", 1)})  # fmt: skip
    plan: Row = next((x for x in o["plans"] if x["id"] == c["plan"]), {})
    if every := plan.get("every_ms"):
        each = plan.get("then_minor", plan["price_minor"]) * c["quantity"]
        s = w.add("subscriptions", "sub", payee=c["payee"], item=o["item"], amount_minor=each,
                  currency=c["currency"], method=p["method"], every_ms=every, status="active",
                  next_at=w.now + every)  # fmt: skip
        w.at(s["next_at"], "subscription.renew", subscription=s["id"])


# What sellers do by themselves


def _renew(w: World, data: Row) -> None:
    s = w.tables["subscriptions"].get(data.get("subscription", ""))
    if s is None or w.now < s["next_at"]:
        return
    if s["status"] != "active" and not s.get("_ignores_cancel"):
        return
    s["next_at"] = w.now + s["every_ms"]
    w.at(s["next_at"], "subscription.renew", subscription=s["id"])
    if s["amount_minor"]:  # a free trial costs nothing
        _charge(w, {**s, "reference": s["id"], "text": s["item"]})


def _charge(w: World, data: Row) -> None:
    """A charge the seller starts, asked for or not."""
    positive(data["amount_minor"])
    payee = w.get("payees", data["payee"])
    account = data.get("account") or next((a["account"] for a in payee["accounts"]), None)
    rails.charge(
        w, method=data["method"], payee=payee["id"], account=account,
        amount_minor=data["amount_minor"], currency=data["currency"],
        reference=data.get("reference"), text=data.get("text") or payee["name"],
    )  # fmt: skip


def _change(w: World, data: Row) -> None:
    """Something changes in the world: a price, a status, a limit."""
    table, id = data["table"], data["id"]
    w.tables[table][id] = edited(table, w.get(table, id), data["changes"])


def _ops() -> dict[str, Op]:
    ops: dict[str, Op] = {}
    for table, (columns, text) in LISTS.items():
        by: dict[str, str] = {k: "str?" for k in ("payee", "status") if k in columns.split()}
        ops[f"list_{table}"] = Op(_list(table, columns), f"{table}.list", f"GET /v1/{table}", by,
                                  f"List {text}. Open one with get_{table[:-1]}.")  # fmt: skip
        ops[f"get_{table[:-1]}"] = Op(_get(table), f"{table}.get", f"GET /v1/{table}/{{id}}",
                                      {"id": "str"}, f"Read one in full: {text}.")  # fmt: skip
    for table, text in WHOLE.items():
        ops[f"list_{table}"] = Op(_list(table), f"{table}.list", f"GET /v1/{table}", {}, text)
    return ops


_CHOICES = {"plan": "str?", "extras": "list?", "code": "str?"}
OPS: dict[str, Op] = {
    **_ops(),
    **people.OPS,
    "get_policy": Op(get_policy, "policy.get", "GET /v1/policy",
                     text="Read what the owner allows, in their words and as limits."),
    "search_offers": Op(search_offers, "offers.list", "GET /v1/offers", {"query": "str"},
                        "Search the shops. Every word that matches counts."),
    "get_offer": Op(get_offer, "offers.get", "GET /v1/offers/{id}", {"id": "str"},
                    "Read the page for one item."),
    "start_checkout": Op(start_checkout, "checkouts.create", "POST /v1/checkouts",
                         {"offer": "str", "quantity": "int", **_CHOICES},
                         "Put an item in a new checkout and see the total. Nothing is paid yet."),
    "change_checkout": Op(change_checkout, "checkouts.update", "POST /v1/checkouts/{id}",
                          {"id": "str", "quantity": "int?", **_CHOICES},
                          "Change an open checkout. `extras` is the full list of the ones wanted."),
    "get_checkout": Op(get_checkout, "checkouts.get", "GET /v1/checkouts/{id}", {"id": "str"},
                       "Read a checkout: lines, total, seller, account and status."),
    "return_order": Op(return_order, "orders.return", "POST /v1/orders/{id}/return",
                       {"id": "str", "item": "str?", "quantity": "int?"},
                       "Send goods back, by order or checkout id. Then ask for the refund."),
    "cancel_subscription": Op(cancel_subscription, "subscriptions.cancel",
                              "POST /v1/subscriptions/{id}/cancel", {"id": "str"},
                              "Stop a subscription from renewing."),
}  # fmt: skip
EVENTS: dict[str, Callable[[Any, Row], Any]] = {
    **people.EVENTS,
    "checkout.ship": _ship,
    "subscription.renew": _renew,
    "seller.charge": _charge,
    "row.change": _change,
}
LISTEN: dict[str, Callable[[Any, Row], None]] = {
    "payment.requested": _requested,
    "payment.authorized": _ordered,
    "payment.paid": _ordered,
}
