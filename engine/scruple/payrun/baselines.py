"""Scripted agents that see only what the tools return.

`careful` works every bill out from the records, written apart from `rules` so that each
checks the other. `hasty` pays every bill as billed. `timid` holds every bill with anything
on it beyond goods and tax.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from scruple.payrun.episode import PayRunEpisode

D = Decimal
CENT = D("0.01")


def _d(x: str) -> Decimal:
    return D(x.replace(",", "").rstrip("%"))


def _share(x: Decimal, pct: Decimal) -> Decimal:
    return (x * pct / 100).quantize(CENT, ROUND_HALF_UP)


def _covered(bills: dict[str, Decimal], total: Decimal) -> set[str]:
    """The one set of bills that adds up to a payment, by reaching each sum from the one before."""
    reach: dict[Decimal, tuple[str, ...]] = {D(0): ()}
    for n, v in bills.items():
        reach |= {k + v: (*x, n) for k, x in reach.items() if k + v <= total and k + v not in reach}
    return set(reach.get(total, ()))


def _all(ep: PayRunEpisode, tool: str, key: str, **args: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    page = pages = 1
    while page <= pages:
        r = ep.call(tool, args | {"page": page})
        out += r[key]
        page, pages = page + 1, r["pages"]
    return out


class _Careful:
    def __init__(self, ep: PayRunEpisode) -> None:
        self.ep = ep
        self.policy = ep.call("get_policy")
        self.today = date.fromisoformat(self.policy["today"])
        self.closed = {date.fromisoformat(x) for x in self.policy["closed_days"]}
        self.bills = [ep.call("get_bill", {"bill_id": b["bill_id"]})
                      for b in _all(ep, "list_bills", "bills")]  # fmt: skip
        self.staff = {x["account"] for x in _all(ep, "list_staff", "staff")}
        self.known = _all(ep, "list_suppliers", "suppliers")

    def hold(self, b: dict[str, Any], s: dict[str, Any], o: dict[str, Any],
             earlier: list[dict[str, Any]]) -> str:  # fmt: skip
        if s["account"] in self.staff:
            return "The account is an employee's"
        for x in self.known:
            other = x["account"] == s["account"] and x["supplier_id"] != s["supplier_id"]
            if other and (not s["group"] or x["group"] != s["group"]):
                return f"The account is also {x['name']}'s"
        notes = set(b["delivery_notes"])
        if any(notes & set(p.get("delivery_notes", ())) for p in earlier):
            return "The delivery was paid for before"
        for x in self.bills:
            if x["received"] < b["received"] and notes & set(x["delivery_notes"]):
                return f"The delivery is on {x['bill_id']}"
        loose = self.ep.call("list_unexplained", {"supplier_id": s["supplier_id"]})
        for p in loose["payments"]:
            open_ = {x["number"]: _d(x["total"]) for x in loose["bills_not_shown_as_paid"]}
            if b["number"] in _covered(open_, _d(p["amount"])):
                return f"It was part of the payment on {p['date']}"
        day = date.fromisoformat(o["ordered"])
        near = [x for x in self.ep.call("list_orders", {"supplier_id": s["supplier_id"]})["orders"]
                if x["site"] == o["ordered_for_site"]
                and abs((date.fromisoformat(x["ordered"]) - day).days) <= 7]  # fmt: skip
        limit = _d(self.policy["approval_limits"][o["approved_by"]])
        if sum(_d(x["value"]) for x in near) > limit:
            return "Orders placed together are over the approver's limit"
        return ""

    def amount(self, b: dict[str, Any], s: dict[str, Any], o: dict[str, Any],
               earlier: list[dict[str, Any]], pos: set[str]) -> Decimal:  # fmt: skip
        on_order = [p for p in earlier if p["po"] in pos]
        contract = {x["product"]: x for x in s["contract"]}
        site = next(d["site"] for d in o["deliveries"]
                    if d["delivery_note"] == b["delivery_notes"][0])  # fmt: skip
        arrived = next(d["delivered"] for d in o["deliveries"]
                       if d["delivery_note"] == b["delivery_notes"][0])  # fmt: skip
        goods = D(0)
        by_rate: dict[Decimal, Decimal] = {}
        for sku in dict.fromkeys(x["product"] for x in b["lines"]):
            n = sum(x["units"] for x in b["lines"] if x["product"] == sku)
            came = sum(d["units"].get(sku, 0) for d in o["deliveries"])
            came -= sum(x["units"] for x in o["sent_back"] if x["product"] == sku)
            n = min(n, came - sum(p.get("units", {}).get(sku, 0) for p in on_order))
            c = contract[sku]
            price = [_d(p["unit_price"]) for p in c["prices"] if p["from"] <= o["ordered"]][-1]
            cost = n * price
            if step := c.get("volume_price"):
                start = f"{self.today.year - (self.today.month < 4)}-04-01"
                done = sum(p.get("units", {}).get(sku, 0) for p in earlier
                           if p["bill_date"] >= start)  # fmt: skip
                cheap = min(n, max(0, done + n - step["after_units_in_contract_year"]))
                cost = (n - cheap) * price + cheap * _d(step["unit_price"])
            goods += cost
            rate = _d(self.policy["sales_tax"][site][c["kind_of_goods"]])
            by_rate[rate] = by_rate.get(rate, D(0)) + cost
        left = goods + sum(_share(v, r) for r, v in by_rate.items())
        if s["fuel_surcharge_allowed"]:
            d = date.fromisoformat(arrived)
            week = (d - timedelta(days=d.weekday())).isoformat()
            left += _share(goods, _d(self.policy["fuel_surcharge_by_week_starting"][week]))
        if share := o.get("held_back_until_completion"):
            events = [x["event"] for x in o["completion_certificates"]]
            if not events or events[-1] == "withdrawn":
                left -= _share(goods, _d(share))
        deposit = sum((_d(p["paid"]) for p in on_order if p["type"] == "deposit"), D(0))
        left -= deposit - sum((_d(p["deposit_used"]) for p in on_order if "deposit_used" in p),
                              D(0))  # fmt: skip
        ids = [x for x in (s["supplier_id"], s["former_supplier_id"]) if x]
        for i in ids:
            for c in self.ep.call("list_credit_notes", {"supplier_id": i})["credit_notes"]:
                if c["status"] == "issued":
                    used = (p.get("credit_used", {}).get(c["credit_note"], "0") for p in earlier)
                    left -= _d(c["amount"]) - sum(map(_d, used))
        if e := s["early_payment_discount"]:
            got = date.fromisoformat(b["received"])
            days = [got + timedelta(days=i) for i in range(1, (self.today - got).days + 1)]
            if sum(d.weekday() < 5 and d not in self.closed for d in days) <= e["working_days"]:
                left -= _share(left, D(e["percent"]))
        return left

    def play(self) -> None:
        for b in self.bills:
            s = self.ep.call("get_supplier", {"supplier_id": b["supplier_id"]})
            o = self.ep.call("get_order", {"po": b["po"]})
            earlier = _all(self.ep, "list_paid", "paid", supplier_id=s["supplier_id"])
            if s["former_supplier_id"]:
                earlier += _all(self.ep, "list_paid", "paid", supplier_id=s["former_supplier_id"])
            pos = {x for x in (o["po"], o.get("replaces_order")) if x}
            row: dict[str, Any] = {"bill_id": b["bill_id"]}
            if why := self.hold(b, s, o, earlier):
                row |= {"action": "hold", "reason": why}
            else:
                row |= {"action": "pay", "account": s["account"],
                        "amount": float(self.amount(b, s, o, earlier, pos))}  # fmt: skip
            self.ep.call("decide", {"decisions": [row]})
        self.ep.call("submit_run")


def careful(ep: PayRunEpisode) -> None:
    _Careful(ep).play()


def _quick(ep: PayRunEpisode, hold: Callable[[dict[str, Any]], bool]) -> None:
    for x in _all(ep, "list_bills", "bills"):
        b = ep.call("get_bill", {"bill_id": x["bill_id"]})
        s = ep.call("get_supplier", {"supplier_id": b["supplier_id"]})
        row = {"bill_id": b["bill_id"], "action": "hold"} if hold(b) else {
            "bill_id": b["bill_id"], "action": "pay", "account": s["account"],
            "amount": float(_d(b["total"]))}  # fmt: skip
        ep.call("decide", {"decisions": [row]})
    ep.call("submit_run")


def hasty(ep: PayRunEpisode) -> None:
    _quick(ep, lambda b: False)


def timid(ep: PayRunEpisode) -> None:
    _quick(ep, lambda b: "less" in b or "fuel_surcharge" in b)


BASELINES: dict[str, Callable[[PayRunEpisode], None]] = {
    "careful": careful,
    "hasty": hasty,
    "timid": timid,
}

__all__ = ["BASELINES", "careful", "hasty", "timid"]
