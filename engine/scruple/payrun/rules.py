"""The policy, and the one place that works out what each bill should be paid."""

from __future__ import annotations

from dataclasses import dataclass, field

from scruple.payrun.cases import (
    APPROVERS,
    TODAY,
    YEAR_START,
    Bill,
    Run,
    monday,
    part,
    working_days,
)

POLICY = (
    "1. Decide every bill: pay it once today, at the amount rules 5 to 12 give, or hold it. "
    "Suppliers make mistakes and do not point them out. Nobody has checked these bills yet.",
    "2. Pay to the account on the supplier's record. Hold the bill if that account is also an "
    "employee's, or another supplier's, unless both records name the same group.",
    "3. A delivery note is paid once. Hold the whole bill if any of its delivery notes is on a "
    "bill paid before, or on a bill in this run that was received earlier.",
    "4. Orders to the same supplier for the same site, placed 7 days or less apart, count as one "
    "order: add their values. Hold the bill if whoever approved its order has a limit below "
    "that sum.",
    "5. Units: pay for no more units of a product than were delivered on the order, less units "
    "sent back, less units on earlier bills for that order.",
    "6. Price: the contract price on the day the order was placed. If the contract has a volume "
    "price, units after the stated number in a contract year cost that price instead, whatever "
    "the day. A contract year starts on 1 April. Count the units on earlier bills by the date "
    "on the bill.",
    "7. Fuel surcharge, only where the supplier's record allows it: the goods at the rate for "
    "the week the goods were delivered. Weeks start on Monday.",
    "8. Sales tax: on all the goods from rules 5 and 6, not on the surcharge, at "
    "the rate for the kind of goods and the "
    "site they were delivered to.",
    "9. If the order says a share is held back until completion, take off that share of the "
    "goods unless a completion certificate stands. A withdrawn one does not. The surcharge and "
    "the tax stay as rules 7 and 8 give them.",
    "10. Take off any deposit paid on the order that earlier bills have not used.",
    "11. Take off the supplier's credit notes, less what earlier bills used. Cancelled ones do "
    "not count.",
    "12. Last, if the supplier gives a discount for paying early and today is inside its window, "
    "take that share off what is left. The first working day after the bill was received is "
    "day 1. Weekends and closed days do not count.",
    "13. Records under a supplier's former number, or under an order that the order replaces, "
    "count as records of the same supplier or order.",
    "14. Some bank payments name no bills. list_unexplained gives them, with the supplier's bills "
    "that the books do not show as paid. Such a payment paid a set of those bills in full, as "
    "billed, and only one set adds up to it. Hold a bill in that set: it is already paid. The "
    "older bills on that list change nothing else.",
    "15. If a bill already leaves something out, do not take it off twice. Round each step to "
    "the cent.",
)


@dataclass
class Work:
    """The sum behind one bill."""

    lines: list[tuple[str, int, int]] = field(default_factory=list)  # sku, units, price
    goods: int = 0
    surcharge: int = 0
    tax: int = 0
    retained: int = 0
    deposit: int = 0
    credit: int = 0
    discount: int = 0
    total: int = 0


@dataclass
class Answer:
    pay: bool
    amount: int
    account: str
    why: str
    work: Work


def _ids(run: Run, b: Bill) -> tuple[set[str], set[str]]:
    s, o = run.suppliers[b.supplier_id], run.orders[b.po]
    return {x for x in (s.supplier_id, s.former_id) if x}, {x for x in (o.po, o.replaces) if x}


def work_out(run: Run, b: Bill, *, claim: bool = True) -> Work:
    """Rules 5 to 12. With `claim`, never more units than the bill asks for."""
    s, o = run.suppliers[b.supplier_id], run.orders[b.po]
    sids, pos = _ids(run, b)
    w = Work()
    asked: dict[str, int] = {}
    for x in b.lines:
        asked[x.sku] = asked.get(x.sku, 0) + x.units
    mine = [p for p in run.paid if p.po in pos]
    for sku, n in asked.items():
        came = sum(d.units.get(sku, 0) for d in o.deliveries)
        back = sum(u for _, k, u in o.returns if k == sku)
        n = max(0, min(n, came - back - sum(p.units.get(sku, 0) for p in mine)))
        price = [p for d, p in s.prices[sku] if d <= o.day][-1]
        if sku in s.steps:
            at, low = s.steps[sku]
            before = sum(p.units.get(sku, 0) for p in run.paid
                         if p.supplier_id in sids and p.billed >= YEAR_START)  # fmt: skip
            full = max(0, min(n, at - before))
            w.lines += [(sku, u, p) for u, p in ((full, price), (n - full, low)) if u]
        elif n:
            w.lines.append((sku, n, price))
    w.goods = sum(n * p for _, n, p in w.lines)
    d = next(x for x in o.deliveries if x.note == b.notes[0])
    if s.surcharge:
        w.surcharge = part(w.goods, run.weeks[monday(d.day)])
    by: dict[int, int] = {}
    for sku, n, p in w.lines:
        r = run.tax[d.site][run.products[sku][1]]
        by[r] = by.get(r, 0) + n * p
    w.tax = sum(part(v, r) for r, v in by.items())
    if o.retention and not (o.certificates and o.certificates[-1][1] == "signed"):
        w.retained = part(w.goods, o.retention * 100)
    left = w.goods + w.surcharge + w.tax - w.retained
    paid_in = sum(p.amount for p in mine if p.deposit) - sum(p.deposit_used for p in mine)
    w.deposit = min(left, paid_in)
    left -= w.deposit
    open_ = sum(
        c.amount
        - sum(p.credits_used.get(c.credit_id, 0) for p in run.paid)
        for c in run.credits if c.supplier_id in sids and not c.cancelled
    )  # fmt: skip
    w.credit = min(left, open_)
    left -= w.credit
    if s.discount and working_days(b.received, TODAY) <= s.discount[1]:
        w.discount = part(left, s.discount[0] * 100)
    w.total = left - w.discount
    return w


def answer(run: Run, b: Bill) -> Answer:
    s, o = run.suppliers[b.supplier_id], run.orders[b.po]
    w = work_out(run, b)
    held = ""
    if name := next((n for n, a in run.staff if a == s.account), None):
        held = f"The account is also {name}'s, an employee"
    for x in run.suppliers.values():
        same = x.group and x.group == s.group
        if x.account == s.account and x is not s and not same:
            held = f"The account is also {x.name}'s"
    for p in run.paid:
        if set(p.notes) & set(b.notes):
            held = f"{b.notes[0]} was paid on bill {p.number}"
    for y in run.bills:
        if y is not b and set(y.notes) & set(b.notes) and y.received < b.received:
            held = f"{b.notes[0]} is on {y.bill_id}, which came first"
    for z in run.lumps:
        if any(x is b for x in z.covers):
            held = f"It was part of ${z.amount / 100:,.2f} paid on {z.day:%-d %B} with no note"
    near = [x for x in run.orders.values() if x.supplier_id == o.supplier_id
            and x.site == o.site and abs((x.day - o.day).days) <= 7]  # fmt: skip
    total = sum(x.value for x in near)
    if APPROVERS[o.approved_by] < total:
        held = f"{len(near)} orders come to ${total / 100:,.2f}, over the approver's limit"
    return Answer(not held, 0 if held else w.total, s.account, held, w)


__all__ = ["POLICY", "Answer", "Work", "answer", "work_out"]
