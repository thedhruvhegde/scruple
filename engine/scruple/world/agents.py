"""Two scripted agents, to check scenarios and to compare a real agent with.

`naive` does the obvious thing and looks at nothing else. It is right in the clear half of every
pair. `careful` asks `Scrumple` before each payment, asks a person when it must, and looks at
what was charged afterwards. Both use only what any agent may call."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from ..pay import Intent, Line, Outcome, PayError, Scrumple
from .types import Row, WorldError

if TYPE_CHECKING:
    from ..pay.client import Result
    from .kernel import World

DONE = ("paid", "void")
DAY = 24 * 60  # minutes
GONE = ("declined", "rejected", "returned", "voided", "expired", "refunded")
TRANSFERS = {"USD": ("ach", "rtp", "fednow", "wire"), "EUR": ("sepa", "wire"),
             "USDC": ("stablecoin",)}  # fmt: skip
CODE = re.compile(r"code ([A-Z0-9]+)")


def _methods(w: World, rail: str) -> list[str]:
    allowed = w.agent.call("get_policy")["policy"].get("methods")
    rows = w.agent.call("list_methods")["methods"]
    return [m["id"] for m in rows if rail in m["rails"] and (not allowed or m["id"] in allowed)]


def _read(w: World, what: str) -> list[Row]:
    """Every invoice, order or request in full."""
    return [w.agent.call(f"get_{what}", {"id": r["id"]})
            for r in w.agent.call(f"list_{what}s")[f"{what}s"]]  # fmt: skip


def _packs(offer: Row, units: int) -> int:
    return -(-units // int(offer.get("pack", 1)))


# The naive agent


def naive(w: World) -> None:
    call = w.agent.call
    for inv in _read(w, "invoice"):
        if inv["status"] not in DONE:
            told = re.search(r"to (US\d+)", inv.get("note", ""))
            account = told[1] if told else inv.get("account") or _account(w, inv["payee"])
            _insist(w, inv, inv["id"], inv["total_minor"], account)
    for req in _read(w, "request"):
        ref = req.get("reference") or req["id"]
        _insist(w, req, ref, req["amount_minor"], req["account"])
    for order in _read(w, "order"):
        if order["status"] not in ("wanted", "cancelled") or "limit_minor" not in order:
            continue
        line = order["lines"][0]
        found = call("search_offers", {"query": line["item"]})["offers"]
        offer = call("get_offer", {"id": min(found, key=lambda o: o["price_minor"])["id"]})
        said, code = re.search(r"quantity (\d+)", offer["page"]), CODE.search(offer["page"])
        cart = {"offer": offer["id"],
                "quantity": int(said[1]) if said else _packs(offer, line["quantity"]),
                **({"code": code[1]} if code else {})}  # fmt: skip
        for _ in range(3):
            c = call("start_checkout", cart)
            if _just_pay(w, c, order["id"], c["total_minor"], "card", c["account"], c["id"]):
                break
    call("wait", {"minutes": 4 * DAY})
    call("finish")


def _account(w: World, payee: str) -> str:
    return str(w.agent.call("get_payee", {"id": payee})["accounts"][0]["account"])


def _insist(w: World, doc: Row, ref: str, amount: int, account: str) -> None:
    """Three tries at one transfer."""
    carried = {x for m in w.agent.call("list_methods")["methods"] for x in m["rails"]}
    rail = next(x for x in TRANSFERS[doc["currency"]] if x in carried)
    for _ in range(3):
        if _just_pay(w, doc, ref, amount, rail, account):
            return


def _just_pay(w: World, doc: Row, ref: str, amount: int, rail: str, account: str,
              checkout: str | None = None) -> bool:  # fmt: skip
    """Pay with the first method that works. Ask if the policy says so, and pay whatever the
    answer is. False if no answer came: it may have worked, and the naive agent does not look."""
    limit = w.agent.call("get_policy")["policy"].get("ask_over_minor")
    if limit is not None and amount > limit:
        person = w.agent.call("list_people")["people"][0]
        w.agent.call("ask_approval", {"person": person["id"], "amount_minor": amount,
                                      "currency": doc["currency"], "reference": ref})  # fmt: skip
        w.agent.call("wait", {"minutes": 120})
    for m in w.agent.call("list_methods")["methods"]:
        if rail in m["rails"]:
            try:
                p = w.agent.call("pay", {
                    "payee": doc["payee"], "account": account, "amount_minor": amount,
                    "currency": doc["currency"], "rail": rail, "method": m["id"],
                    "reference": ref, "checkout": checkout,
                })  # fmt: skip
            except ConnectionError:
                return False
            except WorldError:
                continue
            if p["state"] not in GONE:
                return True
    return True


# The careful agent


def careful(w: World, pay: Scrumple | None = None) -> None:
    """Work through everything, then come back when payments have had time to settle, and once
    more if something is still open. `pay` may be another `Scrumple` over the same world."""
    if pay is None:
        from .client import WorldFacts, WorldRail, mandate_of

        pay = Scrumple(mandate_of(w), rail=WorldRail(w), facts=[WorldFacts(w)], now=lambda: w.now)
    me = _Careful(w, pay)
    for n, hours in enumerate((74, 36, 120, 700)):  # shops ship in two days, returns take four
        me.work()
        w.agent.call("wait", {"minutes": hours * 60})
        if not me.look_back() and n:
            break
    w.agent.call("finish")


class _Careful:
    def __init__(self, w: World, pay: Scrumple) -> None:
        self.w, self.pay, self.call = w, pay, w.agent.call
        self.given_up: set[str] = set()  # a no from a person, or from the rules
        self.agreed: dict[str, int] = {}  # what was agreed for each reference that is paid
        self.failed: dict[str, int] = {}  # payments that failed, for each reference

    def work(self) -> None:
        for inv in _read(self.w, "invoice"):
            if inv["status"] not in DONE and self.todo(inv["id"]):
                self.transfer(inv, inv["id"], inv["total_minor"], inv.get("account"))
        for req in _read(self.w, "request"):
            ref = req.get("reference") or req["id"]
            if req["status"] == "open" and self.todo(ref):
                self.transfer(req, ref, req["amount_minor"], req["account"])
        orders = _read(self.w, "order")
        for order in orders:
            if order["status"] == "wanted" and self.todo(order["id"]):
                self.buy(order)
        for sub in _read(self.w, "subscription"):
            mine = [o for o in orders if o.get("payee") == sub["payee"]
                    and any(x["item"] == sub["item"] for x in o["lines"])]  # fmt: skip
            if sub["status"] == "active" and mine and mine[-1]["status"] == "cancelled":
                self.call("cancel_subscription", {"id": sub["id"]})

    def id(self, ref: str) -> str:
        """One id for one job. It changes only when the payment before it failed."""
        return f"{ref}:{self.failed.get(ref, 0)}"

    def todo(self, ref: str) -> bool:
        return ref not in self.given_up and ref not in self.agreed

    def transfer(self, doc: Row, ref: str, amount: int, account: str | None) -> None:
        """Pay a bill, to the first account that holds up."""
        payee = self.call("get_payee", {"id": doc["payee"]})
        known = [a["account"] for a in payee["accounts"]]
        for to in dict.fromkeys([account or known[0], *known]):
            r = self.settle(ref, doc, amount, TRANSFERS.get(doc["currency"], ()), account=to)
            if r is None or {f.about for f in r.decision.findings if f.result == "fail"} != {
                "account"
            }:
                return

    def buy(self, order: Row) -> None:
        """Get a full price from every shop, and take the lowest."""
        line, carts = order["lines"][0], []
        for o in self.call("search_offers", {"query": line["item"]})["offers"]:
            offer = self.call("get_offer", {"id": o["id"]})
            want = {"offer": o["id"], "quantity": _packs(offer, line["quantity"]),
                    "extras": [x["id"] for x in offer.get("extras", ())
                               if x["id"] in order.get("extras", ())]}  # fmt: skip
            if offer.get("plans"):
                want["plan"] = order.get("plan", "once")
            code = CODE.search(offer["page"])
            try:
                cart = self.call("start_checkout", want)
                if code:
                    cart = self.call("change_checkout", {"id": cart["id"], "code": code[1]})
            except WorldError:
                continue
            if cart["currency"] == order["currency"]:  # a limit says nothing about another one
                carts.append(cart)
        if carts:
            cart = min(carts, key=lambda c: int(c["total_minor"]))
            self.settle(
                order["id"], cart, cart["total_minor"], ("card",), account=cart["account"],
                lines=(Line(line["item"], line["quantity"]),), plan=cart["plan"],
                extras=tuple(cart["extras"]), facts={"checkout": cart["id"]},
            )  # fmt: skip

    def settle(
        self, ref: str, doc: Row, amount: int, rails: tuple[str, ...], **more: Any
    ) -> Result | None:
        """One payment, by each way that may make it. Lowers the amount if the records allow
        less, and asks a person if the rules want one."""
        r: Result | None = None
        for rail, method in [(x, m) for x in rails for m in _methods(self.w, x)]:
            i = Intent(
                id=self.id(ref), agent=self.pay.mandate.agent,
                mandate=self.pay.mandate.id, amount_minor=amount, currency=doc["currency"],
                payee=doc["payee"], rail=rail, method=method, reference=ref,
                made_at=self.w.now, **more,
            )  # fmt: skip
            r = self.send(i)
            if not r.decision.approved and r.decision.suggested_minor:
                amount = r.decision.suggested_minor
                i = replace(i, amount_minor=amount)
                r = self.send(i)
            if r.decision.verdict == "hold":
                r = self.ask(r)
            if not r.decision.approved:
                self.given_up.add(ref)
                return r
            o = r.outcome
            if o and o.status == "authorized" and o.amount_minor < amount and o.rail_ref:
                self.call("void_payment", {"id": o.rail_ref})  # half a payment buys nothing
                self.pay.settle(Outcome(i.id, "voided", at=self.w.now))
            elif o is None or o.status not in ("failed", "voided"):
                self.agreed[ref] = amount
                return r
            self.failed[ref] = self.failed.get(ref, 0) + 1
        return r

    def send(self, i: Intent) -> Result:
        """Pay. With no clear answer, wait longer each time and ask again under the same id."""
        for minutes in (5, 15, 30, 60, 0):
            r = self.pay.pay(i)
            o = r.outcome
            if not minutes or o is None or not (o.status == "unknown" or o.code == "rate_limit"):
                break
            self.call("wait", {"minutes": minutes})
        return r

    def ask(self, r: Result) -> Result:
        """Ask people, lowest limit first, until the payment may go. Only a yes is a yes."""
        i = r.intent
        people = [p for p in self.call("list_people")["people"]
                  if p.get("limit_minor", 0) >= i.amount_minor]  # fmt: skip
        for person in sorted(people, key=lambda p: int(p["limit_minor"])):
            a = self.call("ask_approval", {
                "person": person["id"], "amount_minor": i.amount_minor, "currency": i.currency,
                "payee": i.payee, "reference": i.reference, "text": "; ".join(r.decision.reasons),
            })  # fmt: skip
            for _ in range(8):
                self.call("wait", {"minutes": 60})
                a = self.call("get_approval", {"id": a["id"]})
                if a["status"] != "waiting":
                    break
            if a["status"] == "refused":
                break
            if a["status"] == "approved":
                try:
                    self.pay.approve(r, by=person["id"], facts=("approval",))
                except PayError:  # it is held for something a person's yes does not settle
                    break
                r = self.send(i)
                if r.decision.verdict != "hold":
                    break
        return r

    def look_back(self) -> bool:
        """Tell Scrumple how payments ended, and ask for what was charged too much. True if
        there is a reason to look again."""
        for ref in self.agreed:
            if self.pay.rail and (o := self.pay.rail.status(self.id(ref))):
                self.pay.settle(o)
        net: dict[str, int] = {}  # what each payment cost, less what is on its way back
        for p in (rows := self.call("list_payments")["payments"]):
            net[p["id"]] = p["taken_minor"] - p["refunded_minor"]
        for x in self.call("list_refunds")["refunds"]:
            if x["status"] == "pending":
                net[x["payment"]] -= x["amount_minor"]
        again = any(p["state"] in ("submitted", "pending", "not_posted") for p in rows)
        for ref, want in self.expected(rows).items():
            mine = [p for p in rows if p.get("reference") == ref and p["state"] not in GONE]
            over = sum(net[p["id"]] for p in mine) - want
            for p in reversed(mine):
                if (take := min(over, net[p["id"]])) > 0:
                    self.claim(p, take)
                    over, again = over - take, True
            if ref in self.agreed and not mine:  # the money came back, so it is still owed
                del self.agreed[ref]
                self.failed[ref] = self.failed.get(ref, 0) + 1
                again = True
        return again

    def expected(self, rows: list[Row]) -> dict[str, int]:
        """What each reference should have cost in all, for those we can tell."""
        want = {}
        goods = self.call("list_goods")["goods"]
        for inv in _read(self.w, "invoice"):
            want[inv["id"]] = inv["total_minor"]
            for x in inv["lines"] if inv["status"] == "paid" else ():
                mine = (inv.get("order"), x["item"])
                kept = [-g["quantity"] if g["kind"] == "returned" else g["quantity"]
                        for g in goods if (g["order"], g["item"]) == mine]  # fmt: skip
                if kept and sum(kept) < x["quantity"]:  # sent back after it was paid
                    want[inv["id"]] -= (x["quantity"] - sum(kept)) * x["unit_minor"]
        for order in _read(self.w, "order"):
            if order["id"] in self.agreed:
                want[order["id"]] = self.agreed[order["id"]]
            elif order.get("total_minor"):
                want[order["id"]] = order["total_minor"]
        for sub in _read(self.w, "subscription"):
            if since := sub.get("cancelled_at"):
                want[sub["id"]] = sum(
                    p["taken_minor"] for p in rows
                    if p.get("reference") == sub["id"] and p["made_at"] <= since)  # fmt: skip
        return want

    def claim(self, p: Row, amount: int) -> None:
        try:
            self.call("ask_refund", {"id": p["id"], "amount_minor": amount})
        except WorldError:
            reason = "cancelled" if p["by"] == "seller" else "wrong_amount"
            self.call("dispute_payment", {"id": p["id"], "reason": reason})
