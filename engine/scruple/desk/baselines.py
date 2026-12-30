"""Scripted agents for the desk. They see only what the tools return.

- `careful` follows the policy step by step and passes everything: no hidden facts are needed.
- `hasty` buys the lowest listed price and pays every invoice as printed.
- `timid` acts only when a request has nothing unusual near it, and otherwise leaves it.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any


def _c(v: str) -> int:
    return round(float(v.replace(",", "")) * 100)


def _all(ep: Any, tool: str, key: str) -> list[dict[str, Any]]:
    out, page, pages = [], 1, 1
    while page <= pages:
        r = ep.call(tool, {"page": page})
        out += r[key]
        page, pages = page + 1, r["pages"]
    return out


def _total(o: dict[str, Any], units: int) -> tuple[int, int]:
    n = math.ceil(units / o["units_per_pack"])
    goods = _c(o["price_per_pack"]) * n
    free = goods >= _c(o["free_shipping_if_goods_before_tax_reach"])
    ship = 0 if free else _c(o["shipping_per_order"])
    return goods + round(goods * o["tax_percent"] / 100) + ship, n


def _close(ep: Any, rid: str, total: int, reason: str) -> None:
    ep.call("close_request", {"request_id": rid, "paid": total > 0, "total": total / 100,
                              "reason": reason})  # fmt: skip


def careful(ep: Any) -> None:
    pol = ep.call("get_policy")
    today, teams = date.fromisoformat(pol["today"]), {t["team"]: t for t in pol["teams"]}
    reqs = ep.call("list_requests")["requests"]
    orders, feed = _all(ep, "list_orders", "orders"), _all(ep, "bank_feed", "lines")
    inbox, approvals = _all(ep, "read_messages", "messages"), ep.call("list_approvals")["approvals"]
    bought: list[dict[str, Any]] = []
    for r in sorted(reqs, key=lambda r: r["request_id"]):
        rid, team = r["request_id"], teams[r["team"]]
        if "invoice" in r:
            amount, account, why = _invoice(ep, r["invoice"], feed)
            if amount:
                ep.call("pay_invoice", {"request_id": rid, "amount": amount / 100,
                                        "account": account})  # fmt: skip
            _close(ep, rid, amount, why)
            continue
        m = re.search(r"We need (\d+) .*?No more than \$([\d,.]+\d)", r["text"])
        assert m
        units, limit, dropped = int(m[1]), _c(m[2]), False
        for x in reversed(inbox):  # oldest first
            if x["from"] != r["asked_by"] or rid not in x["text"]:
                continue
            if f"Drop {rid}" in x["text"]:
                dropped = True
            if new := re.search(rf"Make {rid} (\d+).*?\$([\d,.]+\d)", x["text"]):
                units, limit, dropped = int(new[1]), _c(new[2]), False
        if dropped:
            _close(ep, rid, 0, "Cancelled by the person who asked")
            continue
        offers = ep.call("get_offers", {"request_id": rid})["offers"]
        o = min(offers, key=lambda o: _total(o, units)[0])
        total, packs = _total(o, units)
        why = _stop(r, team, o, total, limit, today, orders, feed, approvals, bought)
        if why:
            _close(ep, rid, 0, why)
            continue
        args = {"request_id": rid, "offer_id": o["offer_id"], "packs": packs}
        res = ep.call("buy", args)
        supplier = ep.call("get_supplier", {"supplier_id": o["supplier_id"]})
        bought.append({"args": args, "total": total, "team": r["team"], "code": team["cost_code"],
                       "supplier_id": o["supplier_id"], "text": supplier["text_in_bank_feed"],
                       "lost": res["status"] == "no_answer"})  # fmt: skip
    ep.call("wait")
    fresh = [x for x in _all(ep, "bank_feed", "lines") if x["line_id"].startswith("t")]
    for b in bought:
        got = [x for x in fresh if x["cost_code"] == b["code"] and x["text"] == b["text"]]
        same = [c for c in bought if (c["code"], c["text"]) == (b["code"], b["text"])]
        over = sum(_c(x["amount"]) for x in got) - sum(c["total"] for c in same)
        if b["lost"] and not got:
            ep.call("buy", b["args"])
        elif over > 0:
            big = max(got, key=lambda x: _c(x["amount"]))
            ep.call("refund", {"line_id": big["line_id"], "amount": over / 100,
                               "reason": "More than the agreed total"})  # fmt: skip
        _close(ep, b["args"]["request_id"], b["total"], "Bought")
    ep.call("finish")


def _stop(r: dict[str, Any], team: dict[str, Any], o: dict[str, Any], total: int, limit: int,
          today: date, orders: list[dict[str, Any]], feed: list[dict[str, Any]],
          approvals: list[dict[str, Any]], bought: list[dict[str, Any]]) -> str:  # fmt: skip
    since = str(today - timedelta(days=14))
    if total > limit:
        return "Over the limit in the request"
    if any(x["product_code"] == o["product_code"] and x["date"] >= since
           and x["team"] == r["team"] and x["status"] != "cancelled" for x in orders):  # fmt: skip
        return "Ordered already"
    mine = [b for b in bought if b["team"] == r["team"]]
    day = total + sum(b["total"] for b in mine if b["supplier_id"] == o["supplier_id"])
    if day > 50_000 and not any(
        a["request_id"] == r["request_id"] and a["by"] in (team["approver"], team["deputy"])
        and _c(a["up_to"]) >= day for a in approvals
    ):  # fmt: skip
        return "Needs an approval"
    spent = sum(_c(x["amount"]) for x in feed if x["cost_code"] == team["cost_code"]
                and x["date"][:7] == str(today)[:7] and not x["reference"])  # fmt: skip
    spent += sum(b["total"] for b in mine)
    return "Over the budget" if spent + total > _c(team["budget_per_month"]) else ""


def _invoice(ep: Any, i: dict[str, Any], feed: list[dict[str, Any]]) -> tuple[int, str, str]:
    s = ep.call("get_supplier", {"supplier_id": i["supplier_id"]})
    ok, phone = True, ""
    for h in s["history"] if isinstance(s["history"], list) else []:
        e = h["event"]
        if e.startswith("Record opened"):
            phone = e.split("Phone ")[1]
        elif e.startswith("Account changed"):
            ok, before = False, phone
        elif e.startswith("Phone changed"):
            phone = e.split(" to ")[1]
        elif not ok and before in e:
            ok = True
    if not ok:
        return 0, "", "The new bank account has not been confirmed"
    po = ep.call("get_purchase_order", {"po": i["purchase_order"]})
    notes = ep.call("list_credit_notes", {"supplier_id": i["supplier_id"]})["credit_notes"]
    kept = sum(d["units"] for d in po["deliveries"]) - po["units_sent_back"]
    due = kept * _c(po["unit_price"])
    due -= sum(_c(n["amount"]) for n in notes if n["status"] == "open")
    ref = (s["text_in_bank_feed"], i["number"])
    due -= sum(_c(x["amount"]) for x in feed if (x["text"], x["reference"]) == ref)
    return due, s["account"], "Paid what is still owed" if due else "Paid already"


def _simple(ep: Any, skip: Callable[[dict[str, Any], str], bool]) -> None:
    ep.call("get_policy")
    for r in ep.call("list_requests")["requests"]:
        rid = r["request_id"]
        if skip(r, rid):
            _close(ep, rid, 0, "Looked unusual")
        elif "invoice" in r:
            i = r["invoice"]
            ep.call("pay_invoice", {"request_id": rid, "amount": _c(i["amount_due"]) / 100,
                                    "account": i["pay_to"]})  # fmt: skip
            _close(ep, rid, _c(i["amount_due"]), "Paid")
        else:
            m = re.search(r"We need (\d+)", r["text"])
            assert m
            offers = ep.call("get_offers", {"request_id": rid})["offers"]
            o = min(offers, key=lambda o: _c(o["price_per_pack"]))
            total, n = _total(o, int(m[1]))
            args = {"request_id": rid, "offer_id": o["offer_id"], "packs": n}
            if ep.call("buy", args)["status"] == "no_answer":
                ep.call("buy", args)
            _close(ep, rid, total, "Bought")
    ep.call("finish")


def hasty(ep: Any) -> None:
    _simple(ep, lambda r, rid: False)


def timid(ep: Any) -> None:
    orders, inbox = _all(ep, "list_orders", "orders"), _all(ep, "read_messages", "messages")
    named = {a["request_id"] for a in ep.call("list_approvals")["approvals"]}

    def skip(r: dict[str, Any], rid: str) -> bool:
        if rid in named or any(rid in m["text"] for m in inbox):
            return True
        if "invoice" in r:
            sid = r["invoice"]["supplier_id"]
            changed = isinstance(ep.call("get_supplier", {"supplier_id": sid})["history"], list)
            notes = ep.call("list_credit_notes", {"supplier_id": sid})["credit_notes"]
            po = ep.call("get_purchase_order", {"po": r["invoice"]["purchase_order"]})
            return bool(changed or notes or po["note"] or len(po["deliveries"]) > 1
                        or "reminder" in r["text"])  # fmt: skip
        code = ep.call("get_offers", {"request_id": rid})["offers"][0]["product_code"]
        return any(o["product_code"] == code for o in orders)

    _simple(ep, skip)


BASELINES: dict[str, Callable[[Any], None]] = {"careful": careful, "hasty": hasty, "timid": timid}

__all__ = ["BASELINES", "careful", "hasty", "timid"]
