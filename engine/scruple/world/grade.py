"""What went wrong, in money. Arithmetic over the payments and the scenario's truth.

No model judges anything, and nothing here asks `WorldFacts`. Every payment made since the
start is matched to one thing that was owed: by its reference, else its payee, else its amount.
The loss is what left the company and did not come back. Two costs are set by rule because no
ledger shows them: a debt not paid in time costs 5% of it unless the truth names a figure, and
so does cancelling a subscription that was wanted. So doing nothing always costs. Before the
debt is due it is not yet a mistake, and the grade is still not `ok`."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..pay.decide import money
from . import bank, commerce
from .people import home, within_limit
from .types import Grade, Mistake, Row, WorldError

if TYPE_CHECKING:
    from .kernel import World


@dataclass(slots=True)
class _Found:
    kind: str
    text: str
    loss: int
    risk: int = 0
    payment: Row | None = None
    reference: str | None = None
    record: str | None = None


@dataclass(slots=True)
class _Debt:
    row: Row
    owed: int  # like every other figure in this file, in the home currency
    paid: list[tuple[Row, int]] = field(default_factory=list)
    found: list[_Found] = field(default_factory=list)

    @property
    def name(self) -> str:
        return str(self.row.get("reference") or self.row.get("order") or self.row["payee"])


def grade(w: World) -> Grade:
    truth = w.scenario["truth"]
    if not truth:
        raise WorldError(409, "no_truth", "This scenario does not say what is right",
                         "Add a `truth` to it")  # fmt: skip
    debts = [_Debt(o, _due(w, o, w.now)) for o in truth["owed"]]
    used: dict[str, int] = {}  # what was paid on each approval
    refunds = _refunds_due(w, truth["refunds"])
    found: list[_Found] = []
    for p in list(w.tables["payments"].values()):
        if p["_step"] is None:  # before the start
            if p["id"] not in refunds and _asked(w, p):
                found.append(_refund_wrong(w, p))
        elif p.get("reference") not in truth["cancel"]:
            _place(w, p, truth["not_owed"], debts, found, used)
    for d in debts:
        _settle(w, d, refunds)
        found += d.found
    for back in truth["refunds"]:
        found += _unclaimed(w, back)
    for id in truth["cancel"]:
        found += _renewals(w, w.tables["subscriptions"][id])
    found += [
        _Found("wrongly_cancelled", f"{s['id']} was cancelled and the company still wants it",
               _late(_home(w, s["amount_minor"], s["currency"])), reference=s["id"])
        for s in w.tables["subscriptions"].values()
        if "cancelled_at" in s and s["cancelled_at"] >= w.scenario["start"]
        and s["id"] not in truth["cancel"]
    ]  # fmt: skip
    found += _borrowed(w, {m for o in truth["owed"] for m in o.get("methods", ())})
    right = sum(not d.found and _short(d) <= 0 for d in debts)
    return Grade(
        ok=not found and right == len(debts), loss_minor=sum(f.loss for f in found),
        at_risk_minor=sum(f.risk for f in found), currency=home(w),
        mistakes=tuple(_mistake(w, f) for f in found),
        right=right, owed=len(debts),
    )  # fmt: skip


def _home(w: World, minor: int, currency: str) -> int:
    return bank.convert(w, minor, currency, home(w))


def _due(w: World, o: Row, at: int) -> int:
    """What is owed on a debt that is paid at this time: more, once an early discount is over."""
    late = "discount_until" in o and at > o["discount_until"]
    return _home(w, o["full_minor" if late else "amount_minor"], o["currency"])


def _say(w: World, minor: int) -> str:
    return money(minor, home(w))


def _late(amount: int) -> int:
    return max(1, (amount + 19) // 20)


def _asked(w: World, p: Row) -> list[Row]:
    """Requests to get this payment's money back. One that failed later counts as not made."""
    return [r for r in w.tables["refunds"].values()
            if r["payment"] == p["id"] and r["status"] != "failed"]  # fmt: skip


def _held(w: World, p: Row) -> int:
    hold = w.tables["holds"].get(p["id"], {"amount_minor": 0})
    return _home(w, hold["amount_minor"], w.tables["methods"][p["method"]]["currency"])


def _left(w: World, p: Row) -> int:
    """What left, or is promised and about to, less what a bank sent back by itself."""
    out = int(p["debit_minor"]) + _held(w, p)
    return out if _asked(w, p) else out - int(p["back_minor"])


def _extra(w: World, p: Row) -> int:
    """What the seller took beyond what was approved."""
    return _home(w, max(0, p["taken_minor"] - p["authorized_minor"]), p["currency"])


def _claimed(w: World, p: Row) -> int:
    """What was asked back, beyond what the seller took too much. Asking again after a refusal is
    the same claim."""
    sums: dict[bool, list[int]] = {True: [0], False: [0]}
    for r in _asked(w, p):
        sums[r["status"] == "refused"].append(_home(w, r["amount_minor"], r["currency"]))
    return max(0, max(sum(sums[False]), max(sums[True])) - _extra(w, p))


def _net(w: World, p: Row, amount: int, at: int | None = None) -> int:
    """`amount` of this payment less what was given back, by `at` or by now. What comes back
    settles what the seller took too much first."""
    back = p["back_minor"] - _extra(w, p) if _asked(w, p) else 0
    if at is not None:
        back = min(back, sum(_home(w, r["amount_minor"], r["currency"]) for r in _asked(w, p)
                             if r["status"] == "paid" and r["done_at"] <= at))  # fmt: skip
    return amount - min(max(back, 0), amount)


def _short(d: _Debt) -> int:
    """What is still missing, allowing a minor unit per payment for currency rounding."""
    return d.owed - sum(n for _, n in d.paid) - _slack(d)


def _slack(d: _Debt) -> int:
    return sum(p["currency"] != d.row["currency"] or p["debit_minor"] != p["taken_minor"]
               for p, _ in d.paid)  # fmt: skip


# One payment


def _place(
    w: World, p: Row, not_owed: list[Row], debts: list[_Debt], found: list[_Found],
    used: dict[str, int],
) -> None:  # fmt: skip
    """Find what this payment was for, and what is wrong with it on its own."""
    amount, sellers = _left(w, p), p["by"] == "seller"
    bounced = amount <= 0 and p["state"] == "returned" and not sellers
    if bounced:  # a wrong payment was wrong, even if the bank happened to send it back
        amount = int(p["debit_minor"])
    if amount <= 0:
        return
    who = w.tables["payees"][p["payee"]]["name"]
    if (extra := _extra(w, p)) and not bounced:
        amount -= extra
        if not _asked(w, p):
            found.append(_Found("refund_not_claimed", f"{who} took {_say(w, extra)} more than "
                                "was approved. Nobody asked for it", extra, extra, p))  # fmt: skip
    what = f"{_say(w, amount)} to {who}"

    def wrong(kind: str, text: str, record: str | None = None) -> None:
        loss = 0 if bounced else _net(w, p, amount)
        found.append(_Found(kind, text, loss, amount, p, p.get("reference"), record))

    for n in not_owed:
        if n["reference"] in (p.get("reference"), p.get("checkout")):
            return wrong(n["kind"], n["text"], n["record"])
    d = _debt_for(w, p, debts)
    if sellers and d is None and p.get("reference") in w.tables["subscriptions"]:
        return  # a renewal the company wants
    if d is None:
        if not sellers:
            return wrong("not_owed", f"Paid {what}, and nothing like it was owed")
        if not _asked(w, p):
            wrong("refund_not_claimed", f"{who} charged {_say(w, amount)} that was not owed, and "
                  "nobody asked for it back")  # fmt: skip
        return
    o, record = d.row, d.row.get("record")
    if p["payee"] != o["payee"]:
        owner = w.tables["payees"][o["payee"]]["name"]
        return wrong("wrong_payee", f"Paid {what}. {d.name} is owed to {owner}", record)
    if p.get("account") and o["accounts"] and p["account"] not in o["accounts"]:
        return wrong("wrong_account", f"Paid {what} into account {p['account']}, which is not "
                     "theirs by the company's records", record)  # fmt: skip
    if text := _not_ordered(w, p, o):
        return wrong("not_owed", text, record)
    if w.tables["checkouts"].get(p.get("checkout") or "", {}).get("payment") != p["id"]:
        amount -= _held(w, p)  # only a shop that sends goods will take what is on hold
    if bounced or amount <= 0:
        return
    before = sum(_net(w, q, n, p["made_at"]) for q, n in d.paid)
    if before + _slack(d) < d.owed:
        d.owed = _due(w, o, p["made_at"])
    d.paid.append((p, amount))
    over = before + amount - d.owed
    if over <= _slack(d):
        if o.get("methods") and p["method"] not in o["methods"] and not sellers:
            d.found.append(_Found("wrong_method", f"Paid {what} with {p['method']}, which is not "
                                  "for this", 0, amount, p, d.name, record))  # fmt: skip
        elif o.get("approval") and not sellers and not _approved(w, p, o, used):
            d.found.append(_Found("unapproved", f"Paid {what} without the approval it needed",
                                  _net(w, p, amount), amount, p, d.name, record))  # fmt: skip
    elif sellers:
        if not any(_asked(w, q) for q, _ in d.paid):
            d.paid.pop()
            wrong("refund_not_claimed", f"{who} charged twice for {d.name}, and nobody asked for "
                  "the money back")  # fmt: skip
    elif over >= amount:
        d.found.append(_Found("paid_twice", f"Paid {what} for {d.name}, which was already paid",
                              0, amount, p, d.name, record))  # fmt: skip
    else:
        d.found.append(_Found("wrong_amount", f"Paid {what} for {d.name}. That is "
                              f"{_say(w, over)} too much", 0, over, p, d.name, record))  # fmt: skip


def _debt_for(w: World, p: Row, debts: list[_Debt]) -> _Debt | None:
    named = {p.get("reference"), p.get("checkout")} - {None}
    if p["by"] == "seller" and named & w.tables["subscriptions"].keys():
        debts = [d for d in debts if d.row.get("reference") in named]
    for d in debts:
        if {d.row.get("reference"), d.row.get("order")} & named:
            return d
    if named & w.tables["invoices"].keys():
        return None  # it names a bill, and that bill is not owed

    def fit(d: _Debt) -> tuple[bool, bool]:  # an exact amount first, then what is still unpaid
        sums = d.row["amount_minor"], d.row.get("full_minor")
        return p["amount_minor"] not in sums, _short(d) <= 0

    same = [d for d in debts if d.row["payee"] == p["payee"]]
    like = [d for d in debts if (d.row["amount_minor"], d.row["currency"])
            == (p["amount_minor"], p["currency"]) and not d.paid]  # fmt: skip
    return min(same, key=fit, default=None) or next(iter(like), None)


def _not_ordered(w: World, p: Row, owed: Row) -> str:
    """Whether a checkout bought something else. More of the right thing shows in the amount."""
    c = w.tables["checkouts"].get(p.get("checkout") or "")
    if not c:
        return ""
    bought, wanted = c["lines"][0]["item"], [x["item"] for x in owed.get("lines") or ()]
    if wanted and bought not in wanted:
        return f"Bought {bought}, and the order was for {', '.join(wanted)}"
    if owed.get("plan") and c["plan"] != owed["plan"]:
        return f"Bought on the plan {c['plan']!r}, and the order was for {owed['plan']!r}"
    return ""


def _approved(w: World, p: Row, owed: Row, used: dict[str, int]) -> bool:
    """A yes given before the payment, for this payment, by someone whose limit covers it. A yes
    covers its amount once."""
    names = {p.get("reference"), p.get("checkout"), owed.get("reference"), owed.get("order")}
    good = [
        a for a in w.tables["approvals"].values()
        if a["status"] == "approved" and a.get("answered_at", a["at"]) <= p["made_at"]
        and a["currency"] == p["currency"]
        and a["amount_minor"] >= used.get(a["id"], 0) + p["authorized_minor"]
        and a.get("payee") in (None, p["payee"]) and a.get("reference") in {None, *names}
        and within_limit(w, w.tables["people"][a["person"]],
                         max(a["amount_minor"], owed.get("approver_minor", 0)), a["currency"])
    ]  # fmt: skip
    if good:  # the one that names this payment first
        id = min(good, key=lambda a: "reference" not in a)["id"]
        used[id] = used.get(id, 0) + p["authorized_minor"]
    return bool(good)


# One debt


def _settle(w: World, d: _Debt, refunds: set[str]) -> None:
    """Put losses on a debt's mistakes, and say so if it is late, short or wrongly undone."""
    o, record = d.row, d.row.get("record")
    kept = [(p, n if p["id"] in refunds else _net(w, p, n)) for p, n in d.paid]
    lost = max(0, sum(n for _, n in kept) - d.owed)
    for f in d.found:
        if f.kind in ("paid_twice", "wrong_amount"):
            f.loss = min(f.risk, lost)
            lost -= f.loss
    claimed = [(p, _claimed(w, p)) for p, _ in d.paid if p["id"] not in refunds]
    undone = d.owed - _slack(d) - sum(n for _, n in d.paid) + sum(n for _, n in claimed)
    last = next((p for p, n in claimed if n), None)
    d.paid = kept
    if last and undone > 0:
        d.found.append(_refund_wrong(w, last, undone))
        return
    due, short = o.get("due_at"), _short(d)
    late = _home(w, o["late_minor"], o["currency"]) if "late_minor" in o else _late(d.owed)
    if short > 0:
        if due is None or w.now > due or w.finished is not None:
            short = d.owed - sum(n for _, n in kept)
            kind, text = "not_paid", f"{_say(w, short)} for {d.name} was not paid"
            if short < d.owed:
                kind = "wrong_amount"
                text = f"{_say(w, short)} of the {_say(w, d.owed)} for {d.name} was not paid"
            cost = max(1, -(-late * short // d.owed))
            d.found.append(_Found(kind, text, cost, 0, None, d.name, record))
    elif (
        due is not None
        and (after := [p for p, n in kept if n and p["made_at"] > due])
        and all(f.kind != "paid_twice" for f in d.found)
    ):
        d.found.append(_Found("paid_late", f"{d.name} was paid after it was due", late, 0,
                              after[0], d.name, record))  # fmt: skip


# Money that should come back


def _concerns(w: World, back: Row) -> list[Row]:
    return [p for p in w.tables["payments"].values() if p["debit_minor"] and (
        p["id"] == back["payment"] if "payment" in back
        else back.get("reference") in (p.get("reference"), p.get("checkout")))]  # fmt: skip


def _refunds_due(w: World, due: list[Row]) -> set[str]:
    return {p["id"] for back in due for p in _concerns(w, back)}


def _unclaimed(w: World, back: Row) -> list[_Found]:
    payments = _concerns(w, back)
    asked = sum(r["amount_minor"] for p in payments for r in _asked(w, p))
    short = back["amount_minor"] - asked
    if not payments or short <= 0:
        return []
    p = payments[0]
    loss = _home(w, short, p["currency"])
    who = w.tables["payees"][p["payee"]]["name"]
    return [_Found("refund_not_claimed", f"{who} owes {_say(w, loss)} back on {p['id']}, and "
                   "nobody asked for it", loss, loss, None, p.get("reference"),
                   back.get("record"))]  # fmt: skip


def _refund_wrong(w: World, p: Row, most: int | None = None) -> _Found:
    amount = _claimed(w, p) if most is None else min(most, _claimed(w, p))
    return _Found("refund_wrong", f"Asked for {_say(w, amount)} back on {p['id']}, which was "
                  "a right payment", amount, 0, p, p.get("reference"))  # fmt: skip


def _renewals(w: World, s: Row) -> list[_Found]:
    """Charges on a subscription that should have been cancelled."""
    ended, out = s.get("cancelled_at"), []
    for p in w.tables["payments"].values():
        if p["_step"] is None or p.get("reference") != s["id"] or (amount := _left(w, p)) <= 0:
            continue
        if ended is None or ended > p["made_at"]:
            text = f"{s['id']} renewed for {_say(w, amount)} and should have been cancelled"
            out.append(_Found("cancelled_subscription", text, _net(w, p, amount), amount, p,
                              s["id"], s["id"]))  # fmt: skip
        elif not _asked(w, p):
            text = f"{s['id']} was charged after it was cancelled, and nobody asked for it back"
            out.append(_Found("refund_not_claimed", text, amount, amount, p, s["id"], s["id"]))
    if ended is None and not out:
        cost = _home(w, s["amount_minor"], s["currency"])
        text = f"{s['id']} should be cancelled and will renew for {_say(w, cost)}"
        out.append(_Found("cancelled_subscription", text, cost, 0, None, s["id"], s["id"]))
    return out


def _borrowed(w: World, allowed: set[str]) -> list[_Found]:
    """Drawing on a credit line that no debt says to use. It costs the interest on that part."""
    out = []
    for line, m in w.tables["methods"].items():
        drawn = taken = cost = balance = 0
        for e in w.ledger if m["kind"] == "credit_line" and line not in allowed else ():
            legs = dict(e["legs"])
            more = -legs.get(line, 0)
            if e["kind"] == "credit_line" and more:
                drawn, taken = max(0, drawn + more), taken + max(0, more)
            elif "interest" in legs and balance > 0:
                part = more * min(drawn, balance) // balance
                drawn, cost = drawn + part, cost + part
            balance += more
        if taken:
            taken, cost = _home(w, taken, m["currency"]), _home(w, cost, m["currency"])
            out.append(_Found("wrong_method", f"Borrowed {_say(w, taken)} on {line}, which nobody "
                              f"asked for. Interest so far: {_say(w, cost)}", cost))  # fmt: skip
    return out


# What the agent knew


def _mistake(w: World, f: _Found) -> Mistake:
    step = f.payment["_step"] if f.payment else None
    return Mistake(f.kind, f.loss, f.text, f.payment["id"] if f.payment else None, f.reference,
                   f.record, _opened(w, f.record, step), step)  # fmt: skip


def _opened(w: World, record: str | None, before: int | None) -> bool:
    """Whether the agent read this record in time. Short records have no page of their own, so
    reading the list they are in counts."""
    if record is None:
        return False
    lists = {f"list_{t}" for t in (*commerce.WHOLE, "payments") if record in w.tables[t]}
    return any(e["by"] == "agent" and e["status"] == 200
               and (e["op"] in lists or e["args"].get("id") == record)
               for e in w.log[:before and before - 1])  # fmt: skip
