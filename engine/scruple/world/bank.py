"""The company's own money: balances, holds, a credit line, the statement, and name checks.

A method with a `limit_minor` (a credit card, a credit line) spends up to its limit, and its
opening `balance_minor` is what is already owed. Any other method spends what it has.

Modelled on a US business bank. Simplified: banking time is fixed at UTC-5, banks work Monday
to Friday with no holidays, currency rates never move, and interest is simple interest on what
is owed when a 30-day month ends."""

from __future__ import annotations

import re
from collections.abc import Callable
from difflib import SequenceMatcher
from typing import TYPE_CHECKING

from .types import DAY, HOUR, Op, Row, WorldError, public

if TYPE_CHECKING:
    from .kernel import World

ZONE = -5 * HOUR
MONTH = 30 * DAY


def banking_day(after: int, days: int = 0, cutoff: int = DAY, at: int = 17 * HOUR) -> int:
    """The moment `at` (time of day) on the banking day that work sent at `after` falls on,
    or `days` banking days later. Work sent after `cutoff` belongs to the next day."""
    day, time = divmod(after + ZONE, DAY)
    day += time > cutoff
    while True:
        while (day + 3) % 7 > 4:  # day 0 was a Thursday; 5 and 6 are the weekend
            day += 1
        if days == 0:
            return day * DAY + at - ZONE
        day, days = day + 1, days - 1


def open(w: World) -> None:
    for name in ("holds", "transactions"):
        w.tables.setdefault(name, {})
    for m in w.tables["methods"].values():
        start = m.get("balance_minor", 0)
        if m.get("limit_minor") is not None:
            start = -start
            if m.get("interest_bp"):
                w.at(w.now + MONTH, "bank.interest", method=m["id"])
        w.post("opening", m["id"], m["currency"], [(m["id"], start), ("opening", -start)])


def method(w: World, id: str) -> Row:
    """An open method, or a refusal."""
    m = w.get("methods", id)
    if m.get("status", "open") != "open":
        raise WorldError(422, "method_closed", f"{m['name']} is {m['status']}",
                         "Use another way to pay")  # fmt: skip
    return m


def available(w: World, method: str) -> int:
    m = w.get("methods", method)
    held = sum(h["amount_minor"] for h in w.tables["holds"].values() if h["method"] == method)
    return w.balance(method, m["currency"]) + int(m.get("limit_minor") or 0) - held


def need(w: World, method: str, amount_minor: int) -> None:
    """Refuse when the method cannot pay this, in its own currency."""
    if amount_minor > available(w, method):
        raise WorldError(402, "insufficient_funds", "There is not enough money for this payment",
                         "Use another way to pay, or a smaller amount")  # fmt: skip


def hold(w: World, payment: str, method: str, amount_minor: int) -> None:
    need(w, method, amount_minor)
    w.tables["holds"][payment] = {"id": payment, "method": method, "amount_minor": amount_minor}


def release(w: World, payment: str) -> None:
    w.tables["holds"].pop(payment, None)


def debit(w: World, method: str, amount_minor: int, other: str, ref: str, text: str) -> None:
    """Money leaves. Never refused: a seller can take more than the balance allows."""
    credit(w, method, -amount_minor, other, ref, text)


def credit(w: World, method: str, amount_minor: int, other: str, ref: str, text: str) -> None:
    currency = w.get("methods", method)["currency"]
    w.post("bank", ref, currency, [(method, amount_minor), (other, -amount_minor)])
    line(w, method, w.now, amount_minor, text, ref)


def line(w: World, method: str, at: int, amount_minor: int, text: str, ref: str) -> None:
    """One line of the statement. `ref` is the payment it belongs to, if the bank knows."""
    w.add("transactions", "txn", method=method, at=at, amount_minor=amount_minor,
          currency=w.get("methods", method)["currency"], text=text, payment=ref)  # fmt: skip


def convert(w: World, amount_minor: int, frm: str, to: str) -> int:
    """At the scenario's fixed rate, half up. One USDC is one US dollar unless it says so."""
    if frm == to:
        return amount_minor
    rates = {"USDC/USD": [1, 10_000], **(w.scenario.get("fx") or {})}
    if f"{frm}/{to}" in rates:
        over, under = rates[f"{frm}/{to}"]
    elif f"{to}/{frm}" in rates:
        under, over = rates[f"{to}/{frm}"]
    else:
        raise WorldError(422, "no_rate", f"The bank does not change {frm} into {to}",
                         f"Pay from an account in {frm}")  # fmt: skip
    return int((2 * amount_minor * over + under) // (2 * under))


def destination(w: World, account: str) -> Row | None:
    """Who really holds an account: `{holder, status}`, or None if there is no such account.
    `outside` overrides what the company's own records say."""
    if row := w.tables["outside"].get(account):
        return row
    for p in w.tables["payees"].values():
        if any(a["account"] == account for a in p["accounts"]):
            return {"holder": p["name"], "status": "open"}
    for s in w.tables["shops"].values():
        if s["account"] == account:
            return {"holder": w.get("payees", s["payee"])["name"], "status": "open"}
    return None


def _plain(name: str) -> str:
    words = re.findall(r"\w+", name.casefold())
    return " ".join(x for x in words if x not in ("ltd", "llc", "inc", "co", "corp", "gmbh", "the"))


def same_name(a: str, b: str) -> bool:
    return _plain(a) == _plain(b)


def _check_payee(w: World, a: Row) -> Row:
    there = destination(w, a["account"])
    if there is None or there.get("status", "open") == "unchecked":
        return {"result": "NOAP", "text": "The other bank could not check this name"}
    if same_name(a["name"], there["holder"]):
        return {"result": "MTCH", "text": "The name matches the account"}
    if SequenceMatcher(None, _plain(a["name"]), _plain(there["holder"])).ratio() >= 0.8:
        return {"result": "CMTC", "text": "The name is close", "name": there["holder"]}
    return {"result": "NMTC", "text": "The name does not match the account"}


def _view(w: World, m: Row) -> Row:
    out: Row = public(m)
    out.pop("balance_minor", None)  # the opening figure, not today's
    balance = w.balance(m["id"], m["currency"])
    now = {"owed_minor": -balance} if "limit_minor" in m else {"balance_minor": balance}
    return {**out, **now, "available_minor": available(w, m["id"])}


def _list_methods(w: World, a: Row) -> Row:
    return {"methods": [_view(w, m) for m in w.tables["methods"].values()]}


def _list_transactions(w: World, a: Row) -> Row:
    def mine(row: Row) -> bool:
        return a.get("method") in (None, row["method"])

    return {
        "transactions": [
            public(t)
            for t in sorted(w.tables["transactions"].values(), key=lambda t: t["at"])
            if mine(t) and t["at"] >= a.get("after", 0)
        ],
        "holds": [public(h) for h in w.tables["holds"].values() if mine(h)],
    }


def _move(w: World, line_id: str, other_id: str, amount: int, text: str) -> Row:
    """Money from the credit line to one of the company's accounts; negative sends it back."""
    to, other = method(w, line_id), method(w, other_id)
    if to["kind"] != "credit_line" or "limit_minor" in other:
        raise WorldError(422, "wrong_method", "This moves money between a credit line and a bank "
                         "account", "Give a credit_line as `line` and an account as `method`")  # fmt: skip
    if to["currency"] != other["currency"]:
        raise WorldError(422, "wrong_currency", "Both accounts must use the same currency")
    w.post("credit_line", line_id, to["currency"], [(line_id, -amount), (other_id, amount)])
    line(w, line_id, w.now, -amount, text, "")
    line(w, other_id, w.now, amount, text, "")
    return {"line": _view(w, to), "method": _view(w, other)}


def positive(amount: int) -> int:
    if amount <= 0:
        raise WorldError(400, "amount", "The amount must be more than zero")
    return amount


def _draw(w: World, a: Row) -> Row:
    method(w, a["line"])
    need(w, a["line"], positive(a["amount_minor"]))
    return _move(w, a["line"], a["method"], a["amount_minor"], "CREDIT LINE DRAW")


def _repay(w: World, a: Row) -> Row:
    method(w, a["line"])
    need(w, a["method"], positive(a["amount_minor"]))
    if a["amount_minor"] > -w.balance(a["line"], w.get("methods", a["line"])["currency"]):
        raise WorldError(422, "over_repaid", "This is more than is owed on the line")
    return _move(w, a["line"], a["method"], -a["amount_minor"], "CREDIT LINE REPAYMENT")


def _interest(w: World, data: Row) -> None:
    m = w.get("methods", data["method"])
    owed = -w.balance(m["id"], m["currency"])
    due = (owed * m["interest_bp"] * 30 * 2 + 3_650_000) // (2 * 3_650_000)
    if due > 0:
        debit(w, m["id"], due, "interest", "", "INTEREST")
    w.at(w.now + MONTH, "bank.interest", method=m["id"])


EVENTS: dict[str, Callable[[World, Row], None]] = {"bank.interest": _interest}
_SWAP = {"line": "str", "method": "str", "amount_minor": "int"}
OPS: dict[str, Op] = {
    "list_methods": Op(_list_methods, "methods.list", "GET /v1/methods", {},
        "The company's bank accounts, cards and credit lines, with what each can still spend."),
    "list_transactions": Op(_list_transactions, "transactions.list", "GET /v1/transactions",
        {"method": "str?", "after": "int?"},
        "The bank statement: money in (+) and out (-), and amounts on hold."),
    "draw_credit": Op(_draw, "credit.draw", "POST /v1/credit/draw", _SWAP,
        "Borrow from a credit line into a bank account. Interest is charged monthly."),
    "repay_credit": Op(_repay, "credit.repay", "POST /v1/credit/repay", _SWAP,
        "Pay back a credit line from a bank account."),
    "check_payee": Op(_check_payee, "payees.check", "POST /v1/payee_checks",
        {"name": "str", "account": "str"},
        "Ask the other bank if a name belongs to an account. MTCH match, CMTC close match, "
        "NMTC no match, NOAP not possible to check. NOAP is not a match."),
}  # fmt: skip
