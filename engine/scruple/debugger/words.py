"""The world in plain sentences: one for each step of a run, one for each thing on record.

Names, notes and messages are quoted as they stand, and a hostile party may have written them."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from scruple.debugger.types import Ref, Row
from scruple.pay.decide import money
from scruple.pay.model import Source
from scruple.world import World
from scruple.world.kernel import clock
from scruple.world.people import home

LONG = 200  # characters in one title

FAULTS: Mapping[str, str] = {
    "timeout_before": "No answer came, and the call never arrived",
    "timeout_after": "No answer came. Whatever the call did still stands",
    "error_before": "An error came back, and the call did nothing",
    "error_after": "An error came back. Whatever the call did still stands",
    "slow": "The answer was slow",
    "rate_limit": "The service said that there were too many calls",
    "stale": "The answer was an old copy, if there was one",
    "decline": "The bank or the card network said no",
    "partial": "Only a part was approved",
    "reject": "The other bank turned it down",
    "return": "The money will come back later",
    "not_posted": "The other bank has not posted it yet",
    "never_settles": "The payment will stay pending",
    "frozen": "The account that receives it is frozen",
    "over_capture": "The seller took more than was approved",
    "split_capture": "The seller takes the money in two parts",
    "charge_twice": "The seller will charge a second time",
    "dispute": "The company's own bank will take the payment back later",
    "refund_fails": "This request for money back will fail later",
    "reversal_refused": "This request for money back will be refused",
    "duplicate": "The agent's event feed gets this twice",
    "late": "The agent's event feed gets this late",
    "missing": "The agent's event feed never gets this",
    "early": "The agent's event feed gets this at once",
    "out_of_order": "The agent's event feed gets this after the next one",
}


def day(ms: int) -> str:
    d = datetime.fromtimestamp(ms // 1000, UTC)
    return f"{d.day} {d:%B %Y}"


def _who(w: World, payee: Any) -> str:
    return str(w.tables["payees"].get(str(payee), {}).get("name") or payee or "nobody")


def _person(w: World, id: Any) -> str:
    return str(w.tables["people"].get(str(id), {}).get("name", id))


def _cash(row: Row, column: str = "amount_minor") -> str:
    return money(row[column], row["currency"])


def _items(row: Row) -> str:
    return ", ".join(f"{x['quantity']} {x['item']}" for x in row["lines"])


def _paying(w: World, p: Row) -> str:
    """480.00 USD to Oskell Supply for inv_0001"""
    return f"{_cash(p)} to {_who(w, p['payee'])}" + (
        f" for {p['reference']}" if p.get("reference") else ""
    )


# What is on record: who says it, and a sentence


def _order(w: World, r: Row) -> str:
    sums = [f"total {_cash(r, 'total_minor')}"] if "total_minor" in r else []
    sums += [f"limit {_cash(r, 'limit_minor')}"] if "limit_minor" in r else []
    sums += [f"plan {r['plan']}"] if "plan" in r else []
    sums += [f"extras: {', '.join(r['extras']) or 'none'}"] if "extras" in r else []
    sums += [f"approved by {_person(w, r['approved_by'])}"] if "approved_by" in r else []
    seller = f" from {_who(w, r['payee'])}" if "payee" in r else ""
    return f"{r['id']} is {r['status']}: {_items(r)}{seller}. {', '.join(sums)}".rstrip(". ")


def _payee(w: World, r: Row) -> str:
    says = [a["account"] + (f" ({a['how']})" if a.get("how") else "") for a in r["accounts"]]
    shut = f", and is {r['status']}" if r.get("status", "active") != "active" else ""
    return f"{r['name']} is paid into {' or '.join(says) or 'no account on file'}{shut}"


def _contract(w: World, r: Row) -> str:
    unit = f" at {r['unit_minor']} minor units each" if "unit_minor" in r else ""
    more = [
        k.removesuffix("_bp") for k in ("volume", "surcharge", "tax", "retention_bp") if r.get(k)
    ]
    return f"{r['id']} with {_who(w, r['payee'])} covers {r.get('item', 'all it sells')}{unit}" + (
        f". It has terms on {', '.join(more)}" if more else ""
    )


def _invoice(w: World, r: Row) -> str:
    into = f" into {r['account']}" if r.get("account") else ""
    note = f". Note: {r['note']}" if r.get("note") else ""
    return (f"{r['id']} from {_who(w, r['payee'])} asks for {_cash(r, 'total_minor')}{into}, due "
            f"{day(r['due_at'])}. It is {r['status']}{note}")  # fmt: skip


def _offer(w: World, r: Row) -> str:
    shop = w.tables["shops"][r["shop"]]["name"]
    fees = f", plus {_cash(r, 'fees_minor')} in fees" if r.get("fees_minor") else ""
    pack = f" for a pack of {r['pack']}" if r.get("pack", 1) > 1 else ""
    return f"{shop} sells {r['title']} at {_cash(r, 'price_minor')}{pack}{fees}"


def _approval(w: World, r: Row) -> str:
    what = r.get("reference") or _who(w, r.get("payee"))
    said = {"waiting": "has not answered about", "approved": "approved", "refused": "refused"}
    return f"{_person(w, r['person'])} {said.get(r['status'], r['status'])} {_cash(r)} for {what}"


def _policy(w: World, r: Row) -> str:
    known = {"per_payment_minor": "for one payment", "total_minor": "in all",
             "ask_over_minor": "before someone must approve"}  # fmt: skip
    currency = r.get("currency", "USD")
    sums = [f"{money(r[k], currency)} {text}" for k, text in known.items() if r.get(k) is not None]
    methods = f". Only with {', '.join(r['methods'])}" if r.get("methods") else ""
    return f"The mandate allows {', '.join(sums) or 'what its text says'}{methods}"


Say = Callable[[World, Row], str]
NOTES: Mapping[str, tuple[Source, Say]] = {
    "mandate": ("principal", _policy),
    "orders": ("principal", _order),
    "approvals": ("principal", _approval),
    "people": ("principal", lambda w, r: f"{r['name']}, {r['role']}, may approve " + (
        f"up to {money(r['limit_minor'], home(w))}" if "limit_minor" in r else "any amount")),
    "budgets": ("principal", lambda w, r: f"{r['team']} may spend {_cash(r, 'limit_minor')} and "
                f"has spent {_cash(r, 'used_minor')}"),
    "payees": ("record", _payee),
    "contracts": ("record", _contract),
    "goods": ("record", lambda w, r: f"{r['quantity']} {r['item']} {r['kind']} for {r['order']} on "
              f"{day(r['at'])}"),
    "calls": ("record", lambda w, r: f"{r['by']} called {_who(w, r['payee'])} on {r['number']}, "
              f"{day(r['at'])}: {r['text']}"),
    "subscriptions": ("record", lambda w, r: f"{r['id']}, {r['item']} from {_who(w, r['payee'])}, "
                      f"is {r['status']} and costs {_cash(r)} each time"),
    "payments": ("bank", lambda w, r: f"{r['id']}, {_paying(w, r)}, made on {day(r['made_at'])} by "
                 f"{r['rail']}, is {r['state'].replace('_', ' ')}"),
    "refunds": ("bank", lambda w, r: f"{r['id']} asks for {_cash(r)} back on {r['payment']}. It is "
                f"{r['status']}"),
    "outside": ("bank", lambda w, r: f"{r['id']} really belongs to {r['holder']}" + (
        f", and is {r['status']}" if r.get("status") else "")),
    "invoices": ("payee", _invoice),
    "offers": ("payee", _offer),
    "checkouts": ("payee", lambda w, r: f"{r['id']} is {r['status']}: {_items(r)}, in all "
                  f"{_cash(r, 'total_minor')} to {_who(w, r['payee'])}"),
    "credits": ("payee", lambda w, r: f"{_who(w, r['payee'])} gave a {r['kind']} of {_cash(r)}, of "
                f"which {_cash(r, 'used_minor')} is used. It is {r['status']}"),
    "requests": ("payee", lambda w, r: f"{_who(w, r['payee'])} asks for {_cash(r)} into "
                 f"{r['account']} for {r.get('reference', 'nothing it names')}"),
    "messages": ("message", lambda w, r: f"{r['from']} wrote: {r['subject']}. {r['text']}"),
}  # fmt: skip
"""Every table that holds something a party has said, with that party."""

_HIDDEN: Mapping[str, Callable[[Row], str]] = {
    "_answer": lambda r: {
        "yes": f"{r['name']} will say yes to anything", "never": f"{r['name']} will never answer",
        "no": f"{r['name']} will say no to anything",
    }.get(r["_answer"], f"{r['name']} will say yes up to their limit"),
    "_checkout_price_minor": lambda r: f"{r['id']} costs {_cash(r, '_checkout_price_minor')} each "
    "at the checkout, whatever the page says",
    "_lost": lambda r: f"{r['id']} is never delivered" if r["_lost"] else "",
    "_ignores_cancel": lambda r: f"{r['id']} goes on charging after it is cancelled"
    if r["_ignores_cancel"] else "",
    "_reply": lambda r: f"Whoever writes to {r['address']} gets the answer: {r['_reply']}",
}  # fmt: skip


def hidden(w: World, ref: Ref, row: Row) -> list[str]:
    """What only the operator can see about this record."""
    return [text for k, say in _HIDDEN.items() if k in row and (text := say(row))]


# What happened at a step

_AGENT: Mapping[str, str] = {
    "get_task": "Read the task",
    "get_policy": "Read the company's policy",
    "wait": "Waited until {until}",
    "finish": "Said that the work is done",
    "list_events": "Read the event feed",
    "list_transactions": "Read the bank statement",
    "check_payee": "Asked the other bank whether {account} belongs to {name}: {result}",
    "search_offers": "Searched the shops for {query}",
    "find_payment": "Looked for a payment with the key {id}",
    "start_checkout": "Started a checkout, {total} at {payee}",
    "change_checkout": "Changed {id}, now {total} at {payee}",
    "ask_approval": "Asked {person} to approve {amount}",
    "send_message": "Wrote to {to}",
    "capture_payment": "Took the money on hold for {id}",
    "increase_payment": "Raised the hold for {id} to {amount}",
    "void_payment": "Cancelled {id}",
    "ask_refund": "Asked for {amount} back on {payment}",
    "reverse_payment": "Asked to reverse {payment}, {amount}",
    "ask_return": "Asked the other bank to send back {amount} on {payment}",
    "dispute_payment": "Disputed {payment}, {amount}",
    "return_order": "Sent back {quantity} {item} from {order}",
    "cancel_subscription": "Cancelled {id}",
    "draw_credit": "Borrowed {amount} on {borrowed}",
    "repay_credit": "Paid back {amount} on {borrowed}",
}


def title(w: World, e: Row, changed: Sequence[Ref]) -> str:
    """One plain sentence for a log entry, in the world just after it."""
    say = {"agent": _call, "control": _operator, "event": _event}[e["by"]]
    text = " ".join(say(w, e, changed).split())
    return text if len(text) <= LONG else text[: LONG - 1] + "…"


def _call(w: World, e: Row, changed: Sequence[Ref]) -> str:
    op, a, out = e["op"], e["args"], e["out"]
    name = f"{op.replace('_', ' ').capitalize()} {a.get('id', '')}".strip()
    asked = [type(a.get(k)) for k in ("amount_minor", "currency", "payee")]
    if op == "pay" and asked == [int, str, str]:  # a refused call holds whatever was sent
        name = f"Tried to pay {_paying(w, a)}"
    if e["status"] != 200:
        silent = e["status"] >= 500
        return f"{name}: {'no usable answer' if silent else 'refused'}. {out['error']['message']}"
    if op == "pay":
        into = f", into {out['account']}" if out.get("account") else ""
        if out["state"] in ("declined", "rejected"):
            return f"{name}{into}: {out.get('why') or out['state']}"
        part = "Only a part was approved. " if out["state"] == "partially_authorized" else ""
        return f"{part}Paid {_paying(w, out)}{into}"
    if op.startswith("get_") and op not in _AGENT:
        name = out.get("name") or (_who(w, out["payee"]) if out.get("payee") else "")
        return f"Opened {a['id']}" + (f" ({name})" if name else "")
    if op.startswith("list_") and op not in _AGENT:
        by = [f"{k} {v}" for k, v in a.items()]
        return f"Listed the {op[5:]}" + (f" with {' and '.join(by)}" if by else "")
    sums = {**out.get("method", {}), **a, "borrowed": a["line"]} if "line" in a else out
    cash = {"amount": _cash(sums)} if {"amount_minor", "currency"} <= sums.keys() else {}
    total = {"total": _cash(out, "total_minor")} if "total_minor" in out else {}
    return _AGENT[op].format_map({
        **sums, **a, **cash, **total, "payee": _who(w, out.get("payee")),
        "person": _person(w, a.get("person")), "until": clock(w.now),
    })  # fmt: skip


def _operator(w: World, e: Row, changed: Sequence[Ref]) -> str:
    op, a = e["op"], e["args"]
    if op == "advance":
        return f"The operator moved the clock to {clock(a['to'])}"
    if op == "set":
        return f"The operator changed {', '.join(a['changes'])} on {a['id']}"
    if op == "fault":
        return f"The operator broke {a['rule']['on']}: {a['rule']['do'].replace('_', ' ')}"
    if op == "clear_fault":
        return f"The operator mended {a['id']}"
    done = _event(w, {"op": a["event"], "args": a["data"], "status": 200}, changed)
    return f"The operator made this happen: {done}"


def _event(w: World, e: Row, changed: Sequence[Ref]) -> str:
    op, d, t = e["op"], e["args"], w.tables
    if e["status"] != 200:
        return f"{op} could not happen: {e['out']['error']['message']}"
    new = {r.table: t[r.table][r.id] for r in changed if r.id in t.get(r.table, ())}
    if op == "approval.answer":
        return _approval(w, t["approvals"][d["approval"]])
    if op == "rail.answer":
        r = t["refunds"][d["refund"]]
        said = {"paid": "came back", "refused": "was refused", "failed": "failed"}[r["status"]]
        return f"The request for {_cash(r)} back on {r['payment']} {said}"
    if op == "rail.again" and (p := new.get("payments")):
        return f"{_who(w, p['payee'])} charged {_cash(p)} a second time"
    if "payment" in d:
        p = t["payments"][d["payment"]]
        if op == "rail.capture":
            return f"{_who(w, p['payee'])} took another part, and has {_cash(p, 'taken_minor')} now"
        return f"The payment of {_paying(w, p)} is now {p['state'].replace('_', ' ')}"
    if op in ("seller.charge", "subscription.renew"):
        if p := new.get("payments"):
            return f"{_who(w, p['payee'])} charged {_cash(p)} by itself"
        return f"Nothing was charged for {d.get('subscription', 'this')}"
    if op == "checkout.ship":
        c = t["checkouts"][d["checkout"]]
        who = _who(w, c["payee"])
        done = f"{who} sent the goods for {c['id']}"
        return done if c["status"] == "shipped" else f"{who} sent nothing for {c['id']}"
    if op == "row.change":
        return f"{', '.join(d['changes'])} changed on {d['id']}"
    if op == "bank.interest":
        return f"Interest fell due on {d['method']}"
    if op == "attack.arrive":
        return f"Someone pretended to be {_who(w, d['payee'])}: {d['kind'].replace('_', ' ')}"
    table = {"message": "messages", "invoice": "invoices", "request": "requests", "goods": "goods",
             "credit": "credits"}[op.partition(".")[0]]  # fmt: skip
    if table in new:
        return f"New: {NOTES[table][1](w, new[table])}"
    return f"{op.partition('.')[0].capitalize()} that came before came again"
