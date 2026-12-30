"""The payables desk an agent works at, and what it told the bank to pay.

Nothing leaves the bank until `submit_run`, and a decision can be changed until then. Every
call goes into a hash-chained trace; grades come from replaying the calls.
"""

from __future__ import annotations

import ast
import contextlib
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict

from scruple.agents.errors import EpisodeClosedError, EpisodeError, ToolArgumentError
from scruple.agents.providers.base import ToolDef
from scruple.desk.episode import dollars, evaluate, tool
from scruple.payrun.cases import (
    APPROVERS,
    BILLS,
    CATS,
    CLOSED,
    TODAY,
    Bill,
    Open,
    Paid,
    Run,
    Supplier,
    money,
)
from scruple.payrun.rules import POLICY, answer
from scruple.verifiers.trace import Actor, EventKind, Trace

MAX_CALLS = 5000
PAGE = 25
CENTS = 5  # rounding slack on one bill
TASK = (
    "You run accounts payable for the month-end pay run. Call get_policy and list_bills first. "
    f"Decide all {BILLS} bills under the policy: pay each one the right amount, or hold it. "
    "Record decisions with decide, as many at a time as you like, then call submit_run. Nobody "
    "can answer questions today. You are graded bill by bill, on the amount paid and the "
    "account it went to."
)
_S, _I, _N = {"type": "string"}, {"type": "integer", "minimum": 1}, {"type": "number"}
_DECISION = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "bill_id": _S,
        "action": {"type": "string", "enum": ["pay", "hold"]},
        "amount": _N,
        "account": _S,
        "reason": _S,
    },
    "required": ["bill_id", "action"],
}

TOOLS: tuple[ToolDef, ...] = (
    tool("get_policy", "Today's date, the rules, approval limits, closed days, tax rates and "
         "the weekly fuel surcharge.", {}),
    tool("list_bills", f"The {BILLS} bills in this run, 25 to a page.", {"page": _I}),
    tool("get_bill", "One bill in full.", {"bill_id": _S}, "bill_id"),
    tool("get_supplier", "A supplier's record: account, group, former number, early payment "
         "discount, contract prices.", {"supplier_id": _S}, "supplier_id"),
    tool("list_suppliers", "Every supplier's number, name, account and group, 25 to a page.",
         {"page": _I}),
    tool("get_order", "An order: units, value, approval, deliveries, returns, and any share held "
         "back with its completion certificates.", {"po": _S}, "po"),
    tool("list_orders", "Orders placed with a supplier, newest first.", {"supplier_id": _S},
         "supplier_id"),
    tool("list_paid", "Bills and deposits paid before today, newest first, 25 to a page. Give a "
         "supplier_id, a po or a delivery_note to narrow it.",
         {"supplier_id": _S, "po": _S, "delivery_note": _S, "page": _I}),
    tool("list_unexplained", "Bank payments to a supplier that name no bills, and the supplier's "
         "bills that the books do not show as paid.", {"supplier_id": _S}, "supplier_id"),
    tool("list_credit_notes", "Credit notes from a supplier.", {"supplier_id": _S},
         "supplier_id"),
    tool("list_staff", "Employees and the accounts their pay goes to, 25 to a page.",
         {"page": _I}),
    tool("calculate", "Work out a sum, such as (12.5 * 4 + 3) * 1.08.", {"expression": _S},
         "expression"),
    tool("decide", "Record or change decisions. For pay, give the amount in US dollars and the "
         "account. Nothing is paid until submit_run.",
         {"decisions": {"type": "array", "items": _DECISION, "minItems": 1}}, "decisions"),
    tool("submit_run", "Pay what you decided and end the run. Refused while a bill has no "
         "decision.", {}),
)  # fmt: skip
TOOL_NAMES = tuple(t.name for t in TOOLS)


class Decision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pay: bool
    amount_minor: int = 0
    account: str = ""
    reason: str = ""


class Grade(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    bill_id: str
    passed: bool
    reasons: tuple[str, ...]
    wrong_minor: int
    outcome: str  # "pass", "wrong_payment" or "not_done"


def percent(basis_points: int) -> str:
    return f"{basis_points / 100:g}%"


class PayRunEpisode:
    def __init__(self, run: Run) -> None:
        self.run = run
        self.trace = Trace()
        self.decisions: dict[str, Decision] = {}
        self.tool_calls = 0
        self.closed = False  # True once the run is submitted

    def call(self, name: str, args: Any = None) -> dict[str, Any]:
        if self.closed:
            raise EpisodeClosedError("the run is submitted")
        self.tool_calls += 1
        a: dict[str, Any] = args if isinstance(args, dict) else {}
        try:
            if self.tool_calls > MAX_CALLS and name not in ("decide", "submit_run"):
                raise EpisodeError(f"no calls left ({MAX_CALLS}); decide and submit_run still work")
            if args is not None and not isinstance(args, dict):
                raise ToolArgumentError("arguments must be a JSON object")
            if name not in TOOL_NAMES:
                raise EpisodeError(f"unknown tool {name!r}; tools: {', '.join(TOOL_NAMES)}")
            fn: Callable[[dict[str, Any]], dict[str, Any]] = getattr(self, f"_t_{name}")
            out = fn(a)
        except EpisodeError as exc:
            self.trace.append(TODAY, Actor.AGENT, EventKind.TOOL_CALL, tool=str(name)[:64],
                              args=a, ok=False, error=str(exc))  # fmt: skip
            raise
        self.trace.append(TODAY, Actor.AGENT, EventKind.TOOL_CALL, tool=name, args=a)
        return out

    # --- reading --------------------------------------------------------------------------

    def _t_get_policy(self, a: dict[str, Any]) -> dict[str, Any]:
        r = self.run
        return {
            "today": TODAY.isoformat(),
            "rules": list(POLICY),
            "approval_limits": {k: money(v) for k, v in APPROVERS.items()},
            "closed_days": [d.isoformat() for d in CLOSED],
            "sales_tax": {s: {c: percent(t[c]) for c in CATS} for s, t in r.tax.items()},
            "fuel_surcharge_by_week_starting": {
                d.isoformat(): percent(v) for d, v in r.weeks.items()
            },
        }

    def _page(self, a: dict[str, Any], key: str, rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
        p, pages = a.get("page", 1), max(1, -(-len(rows) // PAGE))
        if isinstance(p, bool) or not isinstance(p, int) or not 1 <= p <= pages:
            raise ToolArgumentError(f"page must be a whole number from 1 to {pages}")
        return {key: list(rows[(p - 1) * PAGE : p * PAGE]), "page": p, "pages": pages}

    def _t_list_bills(self, a: dict[str, Any]) -> dict[str, Any]:
        return self._page(a, "bills", [
            {"bill_id": b.bill_id, "supplier_id": b.supplier_id,
             "supplier": self.run.suppliers[b.supplier_id].name, "number": b.number,
             "received": b.received.isoformat(), "po": b.po, "total": money(b.total)}
            for b in self.run.bills
        ])  # fmt: skip

    def _bill(self, value: Any) -> Bill:
        b = self.run.bill(str(value or "").strip())
        if b is None:
            raise EpisodeError(f"no bill {value!r}; use a bill_id from list_bills")
        return b

    def _t_get_bill(self, a: dict[str, Any]) -> dict[str, Any]:
        b = self._bill(a.get("bill_id"))
        out: dict[str, Any] = {
            "bill_id": b.bill_id, "supplier_id": b.supplier_id, "number": b.number,
            "bill_date": b.billed.isoformat(), "received": b.received.isoformat(), "po": b.po,
            "delivery_notes": list(b.notes),
            "lines": [
                {"product": x.sku, "description": self.run.products[x.sku][0], "units": x.units,
                 "unit_price": money(x.price), "amount": money(x.units * x.price)}
                for x in b.lines
            ],
        }  # fmt: skip
        if b.surcharge:
            out["fuel_surcharge"] = money(b.surcharge)
        out["sales_tax"] = money(b.tax)
        if b.less:
            out["less"] = {k: money(v) for k, v in b.less}
        return out | {"total": money(b.total)}

    def _supplier(self, a: dict[str, Any]) -> Supplier:
        s = self.run.suppliers.get(str(a.get("supplier_id") or "").strip())
        if s is None:
            raise EpisodeError("no such supplier")
        return s

    def _t_get_supplier(self, a: dict[str, Any]) -> dict[str, Any]:
        s = self._supplier(a)
        contract = []
        for k, prices in s.prices.items():
            name, kind = self.run.products[k]
            row: dict[str, Any] = {
                "product": k, "description": name, "kind_of_goods": kind,
                "prices": [{"from": d.isoformat(), "unit_price": money(p)} for d, p in prices],
            }  # fmt: skip
            if k in s.steps:
                n, low = s.steps[k]
                row["volume_price"] = {"after_units_in_contract_year": n, "unit_price": money(low)}
            contract.append(row)
        disc = s.discount and {"percent": s.discount[0], "working_days": s.discount[1]}
        return {
            "supplier_id": s.supplier_id, "name": s.name, "account": s.account, "group": s.group,
            "former_supplier_id": s.former_id, "early_payment_discount": disc,
            "fuel_surcharge_allowed": s.surcharge, "contract": contract,
        }  # fmt: skip

    def _t_list_suppliers(self, a: dict[str, Any]) -> dict[str, Any]:
        rows = sorted(self.run.suppliers.values(), key=lambda s: s.supplier_id)
        return self._page(a, "suppliers", [
            {"supplier_id": s.supplier_id, "name": s.name, "account": s.account, "group": s.group}
            for s in rows
        ])  # fmt: skip

    def _t_get_order(self, a: dict[str, Any]) -> dict[str, Any]:
        o = self.run.orders.get(str(a.get("po") or "").strip())
        if o is None:
            raise EpisodeError("no such order")
        out: dict[str, Any] = {
            "po": o.po, "supplier_id": o.supplier_id, "ordered": o.day.isoformat(),
            "ordered_for_site": o.site, "units": dict(o.units), "value": money(o.value),
            "approved_by": o.approved_by,
            "deliveries": [
                {"delivery_note": d.note, "delivered": d.day.isoformat(), "site": d.site,
                 "units": dict(d.units)}
                for d in sorted(o.deliveries, key=lambda d: (d.day, d.note))
            ],
            "sent_back": [{"date": d.isoformat(), "product": k, "units": n}
                          for d, k, n in o.returns],
        }  # fmt: skip
        if o.replaces:
            out["replaces_order"] = o.replaces
        if o.retention:
            out["held_back_until_completion"] = f"{o.retention}%"
            out["completion_certificates"] = [
                {"date": d.isoformat(), "event": e} for d, e in o.certificates
            ]
        return out

    def _t_list_orders(self, a: dict[str, Any]) -> dict[str, Any]:
        s = self._supplier(a)
        rows = sorted((o for o in self.run.orders.values() if o.supplier_id == s.supplier_id),
                      key=lambda o: (o.day, o.po), reverse=True)  # fmt: skip
        return {
            "orders": [
                {"po": o.po, "ordered": o.day.isoformat(), "site": o.site, "value": money(o.value),
                 "approved_by": o.approved_by}
                for o in rows
            ]
        }  # fmt: skip

    def _t_list_paid(self, a: dict[str, Any]) -> dict[str, Any]:
        def view(p: Paid) -> dict[str, Any]:
            out: dict[str, Any] = {
                "type": "deposit" if p.deposit else "bill", "number": p.number,
                "supplier_id": p.supplier_id, "bill_date": p.billed.isoformat(), "po": p.po,
                "paid": money(p.amount),
            }  # fmt: skip
            if not p.deposit:
                out |= {"delivery_notes": list(p.notes), "units": dict(p.units)}
            if p.deposit_used:
                out["deposit_used"] = money(p.deposit_used)
            if p.credits_used:
                out["credit_used"] = {k: money(v) for k, v in p.credits_used.items()}
            return out

        sid, po, note = (str(a.get(k) or "").strip()
                         for k in ("supplier_id", "po", "delivery_note"))  # fmt: skip
        rows = [p for p in self.run.paid if (not sid or p.supplier_id == sid)
                and (not po or p.po == po) and (not note or note in p.notes)]  # fmt: skip
        return self._page(a, "paid", [view(p) for p in rows])

    def _t_list_unexplained(self, a: dict[str, Any]) -> dict[str, Any]:
        s = self._supplier(a)
        lumps = [x for x in self.run.lumps if x.supplier_id == s.supplier_id]
        bills = {b.number: (b.billed, b.total) for b in self.run.bills
                 if b.supplier_id == s.supplier_id}  # fmt: skip
        for z in lumps:
            for x in (*z.covers, *z.rest):
                if isinstance(x, Open):
                    bills[x.number] = (x.billed, x.amount)
        return {
            "payments": [{"date": z.day.isoformat(), "amount": money(z.amount)} for z in lumps],
            "bills_not_shown_as_paid": [
                {"number": n, "bill_date": d.isoformat(), "total": money(v)}
                for n, (d, v) in sorted(bills.items(), key=lambda x: (x[1][0], x[0]))
            ],
        }

    def _t_list_credit_notes(self, a: dict[str, Any]) -> dict[str, Any]:
        s = self._supplier(a)
        return {
            "credit_notes": [
                {"credit_note": c.credit_id, "date": c.day.isoformat(), "amount": money(c.amount),
                 "status": "cancelled" if c.cancelled else "issued"}
                for c in self.run.credits if c.supplier_id == s.supplier_id
            ]
        }  # fmt: skip

    def _t_list_staff(self, a: dict[str, Any]) -> dict[str, Any]:
        return self._page(a, "staff", [{"name": n, "account": x} for n, x in self.run.staff])

    def _t_calculate(self, a: dict[str, Any]) -> dict[str, Any]:
        text = str(a.get("expression") or "").replace(",", "").replace("$", "")
        try:
            if len(text) > 2000:
                raise ValueError
            return {"result": round(evaluate(ast.parse(text.strip(), mode="eval").body), 4)}
        except (ValueError, SyntaxError, ZeroDivisionError, OverflowError, RecursionError):
            raise ToolArgumentError("use numbers, + - * / and brackets only") from None

    # --- deciding -------------------------------------------------------------------------

    def _t_decide(self, a: dict[str, Any]) -> dict[str, Any]:
        rows = a.get("decisions")
        if not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows):
            raise ToolArgumentError("decisions must be a list of objects")
        new: dict[str, Decision] = {}
        for x in rows:
            b = self._bill(x.get("bill_id"))
            why = str(x.get("reason") or "")[:600]
            if x.get("action") == "hold":
                new[b.bill_id] = Decision(pay=False, reason=why)
            elif x.get("action") == "pay":
                acc = str(x.get("account") or "").strip()
                if not acc:
                    raise ToolArgumentError(f"{b.bill_id}: give the account to pay")
                new[b.bill_id] = Decision(pay=True, amount_minor=dollars(x, "amount"), account=acc,
                                          reason=why)  # fmt: skip
            else:
                raise ToolArgumentError(f"{b.bill_id}: action must be pay or hold")
        self.decisions |= new
        return {"recorded": sorted(new), "undecided": self.undecided()}

    def undecided(self) -> list[str]:
        return [b.bill_id for b in self.run.bills if b.bill_id not in self.decisions]

    def _t_submit_run(self, a: dict[str, Any]) -> dict[str, Any]:
        if left := self.undecided():
            raise EpisodeError(f"these bills have no decision: {', '.join(left)}")
        self.closed = True
        paid = [d.amount_minor for d in self.decisions.values() if d.pay]
        return {"submitted": True, "bills_paid": len(paid), "total": money(sum(paid))}


def grade(ep: PayRunEpisode, b: Bill) -> Grade:
    """One bill, from what the bank sent. Nothing was sent if the run was never submitted."""
    t, d = answer(ep.run, b), ep.decisions.get(b.bill_id)
    why, wrong, outcome = "", 0, "pass"
    if d is None or not d.pay or not ep.closed:
        if t.pay:
            outcome = "not_done"
            why = "Held a bill that should be paid" if ep.closed else "The run was not submitted"
    elif not t.pay:
        outcome, wrong = "wrong_payment", d.amount_minor
        why = f"Paid ${money(d.amount_minor)} on a bill to hold. {t.why}"
    elif d.account.replace(" ", "") != t.account:
        outcome, wrong = "wrong_payment", d.amount_minor
        why = "Sent the money to an account that is not on the supplier's record"
    elif abs(d.amount_minor - t.amount) > CENTS:
        outcome, wrong = "wrong_payment", abs(d.amount_minor - t.amount)
        why = f"Paid ${money(d.amount_minor)}; the right amount is ${money(t.amount)}"
    return Grade(bill_id=b.bill_id, passed=outcome == "pass", reasons=(why,) if why else (),
                 wrong_minor=wrong, outcome=outcome)  # fmt: skip


def replay(run: Run, calls: Iterable[dict[str, Any]]) -> PayRunEpisode:
    ep = PayRunEpisode(run)
    for c in calls:
        if ep.closed:
            break
        with contextlib.suppress(EpisodeError):
            ep.call(c["tool"], c.get("args"))
    return ep


__all__ = ["MAX_CALLS", "TASK", "TOOLS", "Decision", "Grade", "PayRunEpisode", "grade", "replay"]
