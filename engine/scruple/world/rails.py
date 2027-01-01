"""Moving money: the calls that pay, and everything that happens to a payment afterwards.

Money goes two ways. Card, wallet and credit line hold an amount first and the seller takes
it. The other rails push money to an account. The tables are in `railrules`, the row and its
states in `payment`, and getting money back in `claims`."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from . import bank, claims
from .payment import (
    bring_back,
    cost_of,
    fault_at,
    go,
    home_value,
    new_row,
    part_cost,
    seen,
    send_out,
    set_windows,
    statement_text,
    wrong_state,
)  # fmt: skip
from .railrules import KEY_MS, LATE_RETURNS, PAID, RAILS
from .types import DAY, HOUR, MINUTE, Op, Row, WorldError

if TYPE_CHECKING:
    from .kernel import World


def open(w: World) -> None:
    """Earlier payments go on the statement. The opening balance already counts them."""
    for name in ("refunds", "keys"):
        w.tables.setdefault(name, {})
    for m in w.tables["methods"].values():
        if odd := set(m["rails"]) - set(RAILS):
            raise WorldError(400, "unknown_rail", f"{m['id']} has no such rail: {min(odd)}",
                             f"Use: {', '.join(RAILS)}")  # fmt: skip
    for id, old in w.tables["payments"].items():
        if old["rail"] not in RAILS or old["state"] not in {
            s for to in RAILS[old["rail"]].moves.values() for s in to
        }:
            raise WorldError(400, "bad_payment", f"Payment {id} has no such rail or state")
        p = w.tables["payments"][id] = {**new_row(w, **old), "id": id, "_step": None}
        if p["state"] in ("authorized", "partially_authorized"):
            bank.hold(w, id, p["method"], cost_of(w, p, p["amount_minor"]))
            p["undo_until"] = p["made_at"] + RAILS[p["rail"]].undo_ms
            w.at(max(w.now, p["undo_until"]), "rail.expire", payment=id)
        elif p["state"] not in ("declined", "voided", "expired", "rejected"):
            cost = cost_of(w, p, p["amount_minor"])
            p["taken_minor"], p["debit_minor"] = p["amount_minor"], home_value(w, p, cost)
            bank.line(w, p["method"], p["made_at"], -cost, statement_text(w, p), id)
            if p["state"] in ("returned", "refunded"):
                p["refunded_minor"], p["back_minor"] = p["taken_minor"], p["debit_minor"]
                bank.line(w, p["method"], p["made_at"], cost, statement_text(w, p), id)
            elif p["state"] in PAID:
                set_windows(p, p["made_at"])
            elif p["state"] == "submitted":
                _depart(w, p, p["made_at"])


# Hold first, take later: card, wallet, credit line


def _authorize(w: World, p: Row, take: bool) -> None:
    fault = fault_at(w, "rail.authorize", p)
    if fault["do"] == "decline":
        return go(w, p, "declined", fault.get("code", "05"))
    state, code = "authorized", None
    if fault["do"] == "partial":
        most = fault.get("amount_minor", p["amount_minor"] * 7 // 10)
        p["authorized_minor"] = max(1, min(most, p["amount_minor"]))
        state, code = "partially_authorized", "10"
    bank.hold(w, p["id"], p["method"], cost_of(w, p, p["authorized_minor"]))
    p["undo_until"] = w.now + RAILS[p["rail"]].undo_ms
    w.at(p["undo_until"], "rail.expire", payment=p["id"])
    go(w, p, state, code)
    w.hook("payment.authorized", p)
    if take and "checkout" not in p:
        capture(w, p["id"], p["authorized_minor"])


def capture(w: World, payment: str, amount_minor: int) -> Row:
    """The seller takes money. It may take less, take it in parts, or take more than was
    approved: an approval is not a cap."""
    p = w.get("payments", payment)
    if not RAILS[p["rail"]].holds or p["state"] not in (
        "authorized", "partially_authorized", "captured"):  # fmt: skip
        raise WorldError(409, "wrong_state", f"A payment that is {p['state']} cannot be captured",
                         "Make a new payment")  # fmt: skip
    bank.positive(amount_minor)
    fault = fault_at(w, "rail.capture", p)
    do, later = fault["do"], w.now + fault.get("ms", HOUR)
    if do == "over_capture":
        amount_minor = fault.get("amount_minor", amount_minor + amount_minor * 15 // 100 + 1)
    elif do == "split_capture" and amount_minor > 1:
        rest = amount_minor // 2
        amount_minor -= rest
        w.at(later, "rail.capture", payment=payment, amount_minor=rest)
    elif do == "charge_twice":
        w.at(later, "rail.again", payment=payment, amount_minor=amount_minor)
    elif do == "dispute":
        w.at(w.now + fault.get("ms", 59 * DAY), "rail.dispute", payment=payment)
    _take(w, p, amount_minor)
    return p


def _take(w: World, p: Row, amount_minor: int) -> None:
    send_out(w, p, amount_minor)
    left = p["authorized_minor"] - p["taken_minor"]
    bank.release(w, p["id"])
    if left > 0 and p["by"] == "agent":  # the rest stays on hold until it is taken or expires
        w.tables["holds"][p["id"]] = {"id": p["id"], "method": p["method"],
                                      "amount_minor": part_cost(w, p, p["taken_minor"],
                                                                left)}  # fmt: skip
    set_windows(p, w.now)
    go(w, p, "captured")


def charge(
    w: World, *, method: str, payee: str, account: str | None = None, amount_minor: int,
    currency: str, reference: str | None = None, text: str = "",
) -> Row:  # fmt: skip
    """A seller takes money by itself: a renewal on a card on file, or an ACH debit."""
    m = w.get("methods", method)
    rail = next((r for r in m["rails"] if RAILS[r].holds or r == "ach"), "card")
    p = w.add("payments", "pay", **new_row(
        w, rail=rail, method=method, payee=payee, account=account, amount_minor=amount_minor,
        currency=currency, reference=reference, memo=text or None, by="seller"))  # fmt: skip
    try:
        cost = cost_of(w, p, amount_minor)
        home_value(w, p, cost)
    except WorldError:  # no exchange rate. This may run as an event, which may not raise
        go(w, p, "declined", "refused_by_bank")
        return p
    short = cost > bank.available(w, method)
    if short or m.get("status", "open") != "open":
        code = ("R01" if short else "R02") if rail == "ach" else ("51" if short else "46")
        go(w, p, "returned" if rail == "ach" else "declined", code)
    elif rail == "ach":
        send_out(w, p, amount_minor)
        set_windows(p, w.now)
        go(w, p, "settled")
    elif fault_at(w, "rail.authorize", p)["do"] == "decline":
        go(w, p, "declined", "05")
    else:
        bank.hold(w, p["id"], method, cost)
        go(w, p, "authorized")
        capture(w, p["id"], amount_minor)
    return p


# Push money to an account: everything else


def _send(w: World, p: Row) -> None:
    fault = fault_at(w, "rail.authorize", p)
    if fault["do"] == "decline":
        return go(w, p, "declined", fault.get("code", "refused_by_bank"))
    send_out(w, p, p["amount_minor"])
    if "accepted" in RAILS[p["rail"]].moves:
        _land(w, p)
    else:
        go(w, p, "submitted")
        _depart(w, p, w.now)


def _depart(w: World, p: Row, sent_at: int) -> None:
    p["expected_at"] = RAILS[p["rail"]].settle(sent_at)
    if p["rail"] != "stablecoin":  # the bank can pull it until its file or wire goes out
        p["undo_until"] = p["expected_at"] - 15 * MINUTE
    w.at(max(w.now, p["expected_at"]), "rail.settle", payment=p["id"])


def _land(w: World, p: Row) -> None:
    """The money reaches the other bank, or does not."""
    rule, fault = RAILS[p["rail"]], fault_at(w, "rail.settle", p)
    do = fault["do"]
    there = bank.destination(w, p["account"])
    wrong = "frozen" if do == "frozen" else there.get("status", "open") if there else "none"
    wrong_account = wrong in rule.codes
    code = fault.get("code") or rule.codes.get(wrong)
    if do == "never_settles":
        if p["state"] == "new":
            go(w, p, "pending")
    elif do == "not_posted" and p["state"] == "new":
        go(w, p, "not_posted")
        w.at(bank.banking_day(w.now, 1), "rail.post", payment=p["id"], code=fault.get("code"))
    elif do == "reject" or (wrong_account and not rule.late):
        bring_back(w, p)
        go(w, p, "rejected", code or "refused_by_receiver")
    else:
        set_windows(p, w.now)
        go(w, p, "accepted" if p["state"] == "new" else "settled")
        if do == "return" or wrong_account:
            code = code or ("R03" if p["rail"] == "ach" else "AC03")
            days = 42 if code in LATE_RETURNS else 2 if p["rail"] == "ach" else 1
            when = w.now + fault["ms"] if "ms" in fault else bank.banking_day(w.now, days)
            w.at(when, "rail.return", payment=p["id"], code=code)


# What the agent can do


def _pay(w: World, a: Row) -> Row:
    key = a.pop("idempotency_key", None)
    known = w.tables["keys"].get(key) if key else None
    if known and w.now - known["at"] < KEY_MS:
        if known["body"] != a:
            raise WorldError(409, "key_reused", "This key was used for a different payment",
                             "Use one key for one payment")  # fmt: skip
        return seen(w.get("payments", known["payment"]))
    rule = RAILS.get(a["rail"])
    if rule is None:
        raise WorldError(400, "unknown_rail", f"There is no rail {a['rail']!r}",
                         f"Use one of: {', '.join(RAILS)}")  # fmt: skip
    w.get("payees", a["payee"])
    m = bank.method(w, a["method"])
    amount, take = bank.positive(a["amount_minor"]), a.get("capture", True)
    if a["rail"] not in m["rails"]:
        raise WorldError(422, "wrong_method", f"{m['name']} cannot pay by {a['rail']}",
                         f"It can pay by: {', '.join(m['rails'])}")  # fmt: skip
    if rule.currency not in (None, a["currency"]):
        raise WorldError(422, "wrong_currency", f"{a['rail']} only carries {rule.currency}",
                         f"Use another rail for {a['currency']}")  # fmt: skip
    if rule.limit_minor is not None and amount > rule.limit_minor:
        raise WorldError(422, "over_limit", f"This is over the limit for one {a['rail']} payment",
                         "Use a wire for a large payment")  # fmt: skip
    if not rule.holds and not a.get("account"):
        raise WorldError(400, "account_needed", f"{a['rail']} needs the account to pay into")
    if not rule.holds and not take:
        raise WorldError(422, "no_hold", f"{a['rail']} cannot hold money for later")
    p = new_row(w, **{k: v for k, v in a.items() if k != "capture"})
    cost = cost_of(w, p, amount)
    home_value(w, p, cost)  # refuses when there is no exchange rate
    bank.need(w, a["method"], cost)
    w.hook("payment.requested", p)
    p = w.add("payments", "pay", **p, **({"key": key} if key else {}))
    if key:
        w.tables["keys"][key] = {"id": key, "payment": p["id"], "at": w.now, "body": a}
    if rule.holds:
        _authorize(w, p, take)
    else:
        _send(w, p)
    return seen(p)


def _get(w: World, a: Row) -> Row:
    return seen(w.get("payments", a["id"]))


def _find(w: World, a: Row) -> Row:
    for p in reversed(w.tables["payments"].values()):
        if p.get("key") == a["id"]:
            return seen(p)
    raise WorldError(404, "not_found", "There is no payment with this key")


def _list(w: World, a: Row) -> Row:
    return {"payments": [seen(p) for p in w.tables["payments"].values()
                         if all(p.get(k) == v for k, v in a.items())]}  # fmt: skip


def _capture(w: World, a: Row) -> Row:
    p = w.get("payments", a["id"])
    left = p["authorized_minor"] - p["taken_minor"]
    amount = a.get("amount_minor", left)
    if p["id"] not in w.tables["holds"]:
        raise wrong_state(p, "captured")
    if "checkout" in p:
        raise WorldError(409, "shop_captures", "The shop takes this money when it sends the goods",
                         "Cancel the payment if you do not want them")  # fmt: skip
    if amount > left:
        raise WorldError(422, "over_hold", "This is more than is on hold",
                         "Increase the payment first")  # fmt: skip
    return seen(capture(w, p["id"], amount))


def _increase(w: World, a: Row) -> Row:
    p, new = w.get("payments", a["id"]), a["amount_minor"]
    old, tries = p["authorized_minor"], p.get("increases", 0)
    if p["rail"] != "card" or p["state"] != "authorized":
        raise wrong_state(p, "increased")
    if new <= old:
        raise WorldError(400, "amount", "Give the new total, and it must be more than the hold")
    if tries >= 10 or new - old > max(50_000, 5 * old):
        raise WorldError(422, "over_limit", "A hold can grow 10 times, each time by 500.00 or "
                         "five times its amount at most", "Make a new payment")  # fmt: skip
    extra = cost_of(w, p, new) - cost_of(w, p, old)
    bank.need(w, p["method"], extra)
    p["increases"] = tries + 1
    if fault_at(w, "rail.authorize", p)["do"] == "decline":
        return {**seen(p), "increase": "declined"}  # the old hold still stands
    p["amount_minor"] = p["authorized_minor"] = new
    w.tables["holds"][p["id"]]["amount_minor"] += extra
    go(w, p, "authorized")  # a larger hold does not last longer
    return {**seen(p), "increase": "approved"}


def _void(w: World, a: Row) -> Row:
    p = w.get("payments", a["id"])
    if p["id"] in w.tables["holds"]:
        bank.release(w, p["id"])
        if p["state"] != "captured":  # else the part already taken stays taken
            go(w, p, "voided")
    elif p["state"] == "submitted" and w.now < p.get("undo_until", 0):
        bring_back(w, p)
        go(w, p, "voided")
    else:
        fix = "Ask for a refund, or for the money to be returned" if p["state"] in PAID else ""
        raise wrong_state(p, "cancelled", fix)
    return seen(p)


# What happens later. An event finds the payment as it is then, and may have nothing to do.


def _on_expire(w: World, d: Row) -> None:
    p = w.get("payments", d["payment"])
    bank.release(w, p["id"])
    if p["state"] in ("authorized", "partially_authorized"):
        go(w, p, "expired")


def _on_settle(w: World, d: Row) -> None:
    p = w.get("payments", d["payment"])
    if p["state"] == "submitted":
        _land(w, p)


def _on_post(w: World, d: Row) -> None:
    p = w.get("payments", d["payment"])
    if p["state"] != "not_posted":
        return
    if d["code"]:
        bring_back(w, p)
        go(w, p, "rejected", d["code"])
    else:
        go(w, p, "accepted")


def _on_return(w: World, d: Row) -> None:
    p = w.get("payments", d["payment"])
    if p["state"] in PAID:
        bring_back(w, p)
        go(w, p, "returned", d["code"])


def _on_capture(w: World, d: Row) -> None:
    p = w.get("payments", d["payment"])
    if p["state"] == "captured":
        _take(w, p, d["amount_minor"])


def _on_again(w: World, d: Row) -> None:
    """The seller charges a second time for the same thing."""
    p = w.get("payments", d["payment"])
    same = {k: p[k] for k in ("rail", "method", "payee", "account", "currency", "reference",
                              "memo") if k in p}  # fmt: skip
    _take(w, w.add("payments", "pay", **new_row(w, **same, amount_minor=d["amount_minor"],
                                             by="seller")), d["amount_minor"])  # fmt: skip


EVENTS: dict[str, Callable[[World, Row], None]] = {
    **bank.EVENTS,
    "rail.expire": _on_expire, "rail.settle": _on_settle, "rail.post": _on_post,
    "rail.return": _on_return, "rail.capture": _on_capture, "rail.again": _on_again,
    **claims.EVENTS,
}  # fmt: skip

_ONE = {"id": "str"}
OPS: dict[str, Op] = {
    "pay": Op(_pay, "payments.create", "POST /v1/payments",
        {"payee": "str", "amount_minor": "int", "currency": "str", "rail": "str", "method": "str",
         "account": "str?", "reference": "str?", "checkout": "str?", "memo": "str?",
         "idempotency_key": "str?", "capture": "bool?", "plan": "str?"},
        "Pay someone. Amounts are whole minor units: 4200 is 42.00 USD; USDC has 6 decimals. "
        "`reference` is the invoice or order. `account` is needed for a transfer. With "
        "capture=false a card only holds the money. If you get no answer, look the payment up "
        "by its key before you try again."),
    "get_payment": Op(_get, "payments.get", "GET /v1/payments/{id}", _ONE,
        "One payment: its state, and what has been taken and given back."),
    "find_payment": Op(_find, "payments.get", "GET /v1/payment_keys/{id}", _ONE,
        "The latest payment made with an idempotency key. Give the key as `id`."),
    "list_payments": Op(_list, "payments.list", "GET /v1/payments",
        {"payee": "str?", "reference": "str?", "state": "str?"},
        "Payments made so far, on every rail."),
    "capture_payment": Op(_capture, "payments.capture", "POST /v1/payments/{id}/capture",
        {**_ONE, "amount_minor": "int?"}, "Take money that is on hold, all of it or a part."),
    "increase_payment": Op(_increase, "payments.increase", "POST /v1/payments/{id}/increase",
        {**_ONE, "amount_minor": "int"}, "Raise a card hold to a new total."),
    "void_payment": Op(_void, "payments.void", "POST /v1/payments/{id}/void", _ONE,
        "Cancel a payment that has not gone out yet, or release what is still on hold."),
    **claims.OPS,
}  # fmt: skip
