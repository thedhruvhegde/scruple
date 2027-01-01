"""One payment: its row, its states, and the two ways its money moves, out and back.

Three facts are kept apart for every payment: what the sender was told (`state`), what really
left (`debit_minor`, and the statement), and what can still be undone (`undo_until`,
`claims_until`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from . import bank
from .railrules import CODES, PAID, RAILS
from .types import Row, WorldError, public

if TYPE_CHECKING:
    from .kernel import World


def new_row(w: World, **given: Any) -> Row:
    return {"taken_minor": 0, "debit_minor": 0, "back_minor": 0, "refunded_minor": 0,
            "authorized_minor": given["amount_minor"], "by": "agent", "made_at": w.now,
            "state": "new", "_step": w.step, **given}  # fmt: skip


def cost_of(w: World, p: Row, amount_minor: int) -> int:
    """An amount of the payment in the currency of the account that pays it."""
    return bank.convert(w, amount_minor, p["currency"], w.get("methods", p["method"])["currency"])


def part_cost(w: World, p: Row, before: int, amount_minor: int) -> int:
    """What a part adds to the cost of the parts before it, so that rounding each part neither
    makes nor loses money."""
    return cost_of(w, p, before + amount_minor) - cost_of(w, p, before)


def home_value(w: World, p: Row, cost: int) -> int:
    from .people import home

    return bank.convert(w, cost, w.get("methods", p["method"])["currency"], home(w))


def statement_text(w: World, p: Row) -> str:
    name = w.get("payees", p["payee"])["name"].upper()
    return " ".join(x for x in (p["rail"].upper(), name, p.get("memo") or p.get("reference")) if x)


def _other(p: Row) -> str:
    return f"to:{p.get('account') or p['payee']}"


def go(w: World, p: Row, state: str, code: str | None = None) -> None:
    """Every change of state passes here, so nothing can move in a way its rail does not."""
    if state not in RAILS[p["rail"]].moves.get(p["state"], ()):
        raise RuntimeError(f"{p['rail']} cannot go from {p['state']} to {state}")
    p["state"] = state
    if code is not None:
        p["code"], p["why"] = code, CODES.get(code)
    w.emit(f"payment.{state}", p)
    if state in PAID:
        w.hook("payment.paid", p)


def set_windows(p: Row, paid_at: int) -> None:
    """What can still be undone once the money has moved."""
    rule = RAILS[p["rail"]]
    p.pop("undo_until", None)
    if p["rail"] == "ach":  # the payer may reverse its own push, or return a seller's debit
        if p["by"] == "agent":
            p["undo_until"] = paid_at + rule.undo_ms
        else:
            p["claims_until"] = bank.banking_day(paid_at, 2)
    elif rule.claims_ms:
        p["claims_until"] = paid_at + rule.claims_ms


def fault_at(w: World, on: str, p: Row) -> Row:
    from .faults import strike

    return strike(w, on, rail=p["rail"], payee=p["payee"]) or {"do": ""}


def send_out(w: World, p: Row, amount_minor: int) -> None:
    cost = part_cost(w, p, p["taken_minor"], amount_minor)
    p["taken_minor"] += amount_minor
    p["debit_minor"] = home_value(w, p, cost_of(w, p, p["taken_minor"]))
    bank.debit(w, p["method"], cost, _other(p), p["id"], statement_text(w, p))


def bring_back(w: World, p: Row, amount_minor: int | None = None) -> bool:
    """Money comes back, never more than left. True when nothing is left to come back."""
    left = p["taken_minor"] - p["refunded_minor"]
    amount = left if amount_minor is None else min(amount_minor, left)
    if amount > 0:
        cost = part_cost(w, p, p["refunded_minor"], amount)
        p["refunded_minor"] += amount
        p["back_minor"] = home_value(w, p, cost_of(w, p, p["refunded_minor"]))
        bank.credit(w, p["method"], cost, _other(p), p["id"], statement_text(w, p))
    return bool(amount >= left)


def seen(p: Row) -> Row:
    out: Row = public(p)
    return out


def wrong_state(p: Row, what: str, fix: str = "") -> WorldError:
    return WorldError(409, "wrong_state", f"A {p['rail']} payment that is {p['state']} "
                      f"cannot be {what} now", fix)  # fmt: skip
