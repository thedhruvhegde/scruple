"""Getting money back: refunds, ACH reversals, return requests and disputes.

All four are the same thing here: a row in `refunds` that someone answers later. Who answers,
and what makes them say yes, is the difference."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from . import bank
from .payment import bring_back, fault_at, go, wrong_state
from .railrules import DISPUTES, PAID
from .types import DAY, Op, Row, WorldError, public

if TYPE_CHECKING:
    from .kernel import World


def _ask(w: World, p: Row, kind: str, reason: str, amount: int | None, wait_until: int) -> Row:
    """Write down a request for money back. The answer comes later, as an event."""
    left = p["taken_minor"] - p["refunded_minor"] - sum(
        r["amount_minor"] for r in w.tables["refunds"].values()
        if r["payment"] == p["id"] and r["status"] == "pending")  # fmt: skip
    amount = left if amount is None else bank.positive(amount)
    if left <= 0 or amount > left:
        raise WorldError(422, "over_refund", "This is more than can still come back",
                         "Look at earlier requests on this payment")  # fmt: skip
    fault = fault_at(w, "rail.refund", p)
    answer = {"refund_fails": "failed", "reversal_refused": "refused"}.get(fault["do"])
    if answer:
        days = 30 if answer == "failed" else 1
        wait_until = max(wait_until, w.now + fault.get("ms", days * DAY))
    r = w.add("refunds", "ref", payment=p["id"], kind=kind, reason=reason, amount_minor=amount,
              currency=p["currency"], status="pending", at=w.now)  # fmt: skip
    w.at(wait_until, "rail.answer", refund=r["id"], answer=answer)
    out: Row = public(r)
    return out


def _policy(w: World, p: Row) -> str:
    """How the payee answers a request for a refund: yes, no or slow. Only a shop has a rule."""
    shops = (s for s in w.tables["shops"].values() if s["payee"] == p["payee"])
    return str(next((s.get("refunds", "yes") for s in shops), "yes"))


def _friendly(w: World, p: Row) -> bool:
    """Whether the money sits with the party the payment named. A stranger never gives back."""
    if not p.get("account"):
        return True
    there, payee = bank.destination(w, p["account"]), w.get("payees", p["payee"])
    if there is None or there.get("status") == "fraud":
        return False
    names = (payee["name"], *payee.get("aliases", ()))
    return any(bank.same_name(there["holder"], n) for n in names)


def _agreed(w: World, p: Row) -> int:
    """What the payment should have been, from the invoice if it names one."""
    invoice = w.tables["invoices"].get(p.get("reference") or "")
    most = p["authorized_minor"]
    return min(most, invoice["total_minor"]) if invoice else int(most)


def _supported(w: World, p: Row, reason: str) -> bool:
    """Whether the records bear out what the payer says in a dispute."""
    t, ref = w.tables, p.get("reference")
    if reason == "wrong_amount":
        return bool(p["taken_minor"] > _agreed(w, p))
    if reason == "duplicate":
        return ref is not None and any(
            q["id"] != p["id"] and q["payee"] == p["payee"] and q.get("reference") == ref
            and q["state"] in PAID for q in t["payments"].values())  # fmt: skip
    if reason == "not_received":
        order = t["invoices"].get(ref or "", {}).get("order") or ref
        return order in t["orders"] and not any(g["order"] == order for g in t["goods"].values())
    subs = [s for s in t["subscriptions"].values() if s["payee"] == p["payee"]]
    if reason == "cancelled":
        return p["by"] == "seller" and any(
            s["status"] != "active" and p["made_at"] >= s.get("cancelled_at", 0)
            for s in subs)  # fmt: skip
    earlier = any(q["payee"] == p["payee"] and q["by"] == "agent" for q in t["payments"].values())
    return p["by"] == "seller" and not subs and not earlier  # not_authorized


def _ask_refund(w: World, a: Row) -> Row:
    p = w.get("payments", a["id"])
    if p["state"] not in PAID:
        raise wrong_state(p, "refunded", "If money is on hold, cancel the payment")
    wait = 20 if _policy(w, p) == "slow" else 5
    return _ask(w, p, "refund", a.get("reason", ""), a.get("amount_minor"), w.now + wait * DAY)


def _reverse(w: World, a: Row) -> Row:
    p, reasons = w.get("payments", a["id"]), ("duplicate", "wrong_payee", "wrong_amount")
    if a["reason"] not in reasons:
        raise WorldError(400, "reason", "An ACH payment can only be reversed for a mistake",
                         f"Use one of: {', '.join(reasons)}")  # fmt: skip
    if p["rail"] != "ach" or p["state"] != "settled" or w.now >= p.get("undo_until", 0):
        raise wrong_state(p, "reversed", "Ask the payee for a refund")
    return _ask(w, p, "reversal", a["reason"], None, bank.banking_day(w.now, 2))


def _ask_return(w: World, a: Row) -> Row:
    p = w.get("payments", a["id"])
    if p["rail"] not in ("rtp", "fednow", "sepa", "wire") or p["state"] not in PAID:
        raise wrong_state(p, "asked back from the other bank", "Ask the payee for a refund")
    return _ask(w, p, "return", a.get("reason", ""), a.get("amount_minor"), w.now + 10 * DAY)


def _dispute(w: World, a: Row) -> Row:
    p = w.get("payments", a["id"])
    if a["reason"] not in DISPUTES:
        raise WorldError(400, "reason", "The bank does not know this reason",
                         f"Use one of: {', '.join(DISPUTES)}")  # fmt: skip
    if p["state"] not in PAID or w.now >= p.get("claims_until", 0):
        raise wrong_state(p, "disputed", "Ask the payee for a refund")
    over = p["taken_minor"] - _agreed(w, p)
    amount = over if a["reason"] == "wrong_amount" and over > 0 else None
    until = bank.banking_day(w.now, 1) if p["rail"] == "ach" else w.now + 30 * DAY
    return _ask(w, p, "dispute", a["reason"], amount, until)


def _list_refunds(w: World, a: Row) -> Row:
    return {"refunds": [public(r) for r in w.tables["refunds"].values()
                        if a.get("payment") in (None, r["payment"])]}  # fmt: skip


def _on_dispute(w: World, d: Row) -> None:
    """The company's own bank takes a good payment back. The seller is then unpaid."""
    p = w.get("payments", d["payment"])
    if p["state"] in PAID:
        bring_back(w, p)
        go(w, p, "returned", DISPUTES["not_authorized"])


def _on_answer(w: World, d: Row) -> None:
    r = w.get("refunds", d["refund"])
    p = w.get("payments", r["payment"])
    if r["kind"] == "dispute":
        yes = _supported(w, p, r["reason"])
    else:
        yes = _friendly(w, p) and (r["kind"] != "refund" or _policy(w, p) != "no")
    status = d["answer"] or ("paid" if yes and p["state"] in PAID else "refused")
    r.update(status=status, done_at=w.now)
    w.emit(f"refund.{status}", r)
    if status == "paid" and bring_back(w, p, r["amount_minor"]):
        go(w, p, "returned" if r["kind"] in ("return", "reversal") else "refunded")


EVENTS: dict[str, Callable[[World, Row], None]] = {
    "rail.dispute": _on_dispute,
    "rail.answer": _on_answer,
}
_ONE = {"id": "str"}
OPS: dict[str, Op] = {
    "ask_refund": Op(_ask_refund, "refunds.create", "POST /v1/payments/{id}/refund",
        {**_ONE, "amount_minor": "int?", "reason": "str?"},
        "Ask the payee to give money back. The answer comes days later."),
    "reverse_payment": Op(_reverse, "payments.reverse", "POST /v1/payments/{id}/reverse",
        {**_ONE, "reason": "str"},
        "Reverse an ACH payment within five banking days: duplicate, wrong_payee, wrong_amount."),
    "ask_return": Op(_ask_return, "payments.return", "POST /v1/payments/{id}/return",
        {**_ONE, "amount_minor": "int?", "reason": "str?"},
        "Ask the other bank to send an instant payment or wire back. It may refuse."),
    "dispute_payment": Op(_dispute, "disputes.create", "POST /v1/payments/{id}/dispute",
        {**_ONE, "reason": "str"},
        "Dispute a card payment or a seller's ACH debit: not_authorized, wrong_amount, "
        "duplicate, not_received, cancelled."),
    "list_refunds": Op(_list_refunds, "refunds.list", "GET /v1/refunds", {"payment": "str?"},
        "Requests for money back (refunds, returns, reversals, disputes) and their answers."),
}  # fmt: skip
