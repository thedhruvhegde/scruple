"""The scenario an incident becomes: its records, its truth, and the calls that repeat it."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from hashlib import sha256

from scruple.pay.canon import canonical
from scruple.world.build import POLICY, TASK
from scruple.world.railrules import RAILS
from scruple.world.types import DAY, HOUR, SCENARIO, START

from .renaming import TABLES, Renamer, texts
from .types import DebugError, Row

WEEK = 7 * DAY
Records = dict[str, list[Row]]
SAID = {
    "wrong_payee": "the wrong company was paid", "wrong_account": "paid into the wrong account",
    "wrong_amount": "the wrong amount was paid", "paid_twice": "paid twice",
    "not_owed": "paid something that was not owed", "not_paid": "a bill was not paid",
    "refund_not_claimed": "the seller took more than was approved",
}  # fmt: skip


@dataclass(eq=False, slots=True)
class Paid:
    """One payment that left, as the evidence tells it."""

    payee: str
    account: str | None
    amount: int
    currency: str
    rail: str
    reference: str | None
    at: int
    intent: str | None = None
    rail_refs: set[str] = field(default_factory=set)
    unknown: bool = False  # the rail gave no clear answer
    told: int = 0  # what the rail said had left
    took: list[int] = field(default_factory=list)  # the bank's lines for it
    debt: int | None = None  # position in `right`
    kind: str | None = None  # the mistake, if it was one

    @property
    def extra(self) -> int:
        """What a seller took beyond what was approved."""
        return max(0, sum(self.took) - self.amount)


def write(
    given: Row, records: Row, paid: list[Paid], right: list[Row], wrong: Sequence[str],
    notes: list[str],
) -> tuple[Row, list[tuple[int, Row]]]:  # fmt: skip
    """The scenario, and the payments to play in it as (when, arguments). `given` is the whole
    incident, so that nothing in it can come through."""
    if bad := sorted(set(records) - set(TABLES) - {"messages"}):
        raise DebugError("unknown_table", f"`records` cannot hold {bad[0]!r}",
                         f"Use: {', '.join(TABLES)}")  # fmt: skip
    past, played = _split(paid)
    begin = played[0].at if played else START + HOUR
    opens = min(begin, max([begin - HOUR, *(p.at + 1_000 for p in past)]))
    shift = (START // WEEK - opens // WEEK) * WEEK or WEEK  # so weekday and hour stay
    start, end = opens + shift, max([begin, *(p.at for p in played)]) + shift
    new = Renamer(given, shift)
    out: Records = {t: [] for t in ("payees", "orders", "goods", "invoices", "payments")}
    out |= new.records(records)
    debts = [_debt(new, r) for r in right]
    for n, p in enumerate(paid):
        if not p.reference and p not in past:
            notes.append("A payment named no bill. The scenario names the one it was for.")
            p.reference = f"\0{n}" if p.debt is None else right[p.debt]["reference"]
        p.at += shift
        p.payee = new("payee", p.payee)
        p.account = new("account", p.account) if p.account else None
        p.reference = new.document(p.reference) if p.reference else None
    _payees(new, out, paid, debts, start)
    if invented := _papers(new, out, paid, debts, start, end + 30 * DAY):
        notes.append(f"No record was given for {', '.join(invented)}. The scenario writes a bill "
                     "that leads to the mistake, and for a real debt an order that shows the "
                     "right amount.")  # fmt: skip
    ids = [new("pay", f"\0{n}") for n in range(len(past))]
    out["payments"] += [
        {"id": id, "state": _state(p.rail), "made_at": p.at, **_sent(p)}
        for id, p in zip(ids, past, strict=True)
    ]
    sums = [(p.currency, p.rail, p.amount) for p in paid]
    sums += [(p["currency"], p["rail"], p["amount_minor"]) for p in out["payments"]]
    sums += [(d["currency"], _transfer(d["currency"]), d["amount"]) for d in debts]
    sums += [(c, _transfer(c), 0) for c, *_ in sums]  # an agent may choose a transfer
    out["methods"], most = _methods(sums), max(n for *_, n in sums)
    for row in out["payments"]:
        row["method"] = _method(row["rail"], row["currency"])
    currencies = [d["currency"] for d in debts] or [p.currency for p in paid]
    home, company = max(currencies, key=currencies.count), new("name", "\0company")
    notes.append("The mandate and the balances are invented. No real limit is in the scenario.")
    policy = "\n".join(POLICY)
    scenario: Row = {
        "schema": SCENARIO, "name": "", "seed": 0, "start": start, "task": TASK,
        "title": "Incident: " + ", ".join(SAID[k] for k in dict.fromkeys(wrong)),
        "parties": {"company": {"name": company, "home": home}},
        "records": {t: rows for t, rows in out.items() if rows},
        "mandate": {
            "id": new("man", "\0"), "principal": company, "agent": new("agent", "\0"),
            "currency": home, "per_payment_minor": max(5_000_000, 2 * most),
            "total_minor": max(20_000_000, 4 * len(sums) * most), "plans": ["once"],
            "valid_from": start - DAY, "valid_until": end + 90 * DAY, "text": policy,
        },
        "events": [], "faults": _faults(played),
        "truth": _truth(out, past, ids, played, debts, end + 30 * DAY),
        **({"fx": given["fx"]} if given.get("fx") else {}),
    }  # fmt: skip
    for text in texts(scenario):
        if text not in (TASK, policy) and (left := new.leak(text)):
            raise DebugError("name_left", f"{left!r} from the incident would still be in the "
                             "scenario", "Use another word for it in the incident")  # fmt: skip
    scenario["name"] = "incident-" + sha256(canonical(scenario)).hexdigest()[:10]
    return scenario, [(p.at, _sent(p)) for p in played]


def _split(paid: list[Paid]) -> tuple[list[Paid], list[Paid]]:
    """Good payments before the first bad one are history, which an agent can find on the
    statement. One that got no clear answer is played: not knowing was part of the trap."""
    for n, p in enumerate(paid):
        again = any(q.debt == p.debt for q in paid[n + 1 :])
        if p.kind or p.extra or (p.unknown and again):
            return paid[:n], paid[n:]
    return [], paid


def _debt(new: Renamer, r: Row) -> Row:
    account = new("account", r["account"]) if r.get("account") else None
    return {"payee": new("payee", r["payee"]), "amount": r["amount_minor"], "account": account,
            "currency": r["currency"], "reference": new.document(r["reference"])}  # fmt: skip


def _payees(new: Renamer, out: Records, paid: list[Paid], debts: list[Row], start: int) -> None:
    """Everybody who was paid, or should have been, is on file, with the right account if `right`
    gives one. An account on nobody's record belongs to a stranger."""
    known = {r["id"] for r in out["payees"]}
    for id in dict.fromkeys([*(d["payee"] for d in debts), *(p.payee for p in paid)]):
        if id in known:
            continue
        good = [d["account"] for d in debts if d["payee"] == id and d["account"]]
        good = good or [p.account for p in paid if p.payee == id and p.account]
        out["payees"].append({
            "id": id, "name": new("name", new.was("payee", id)), "kind": "supplier",
            "status": "active", "accounts": [
                {"account": a, "how": "on file", "verified_at": start - 200 * DAY}
                for a in dict.fromkeys(good or [new("account", f"\0{id}")])],
        })  # fmt: skip
    listed = {a["account"] for r in out["payees"] for a in r["accounts"]}
    out["outside"] = [
        {"id": a, "holder": new("name", f"\0{a}")}
        for a in dict.fromkeys(p.account for p in paid) if a and a not in listed
    ]  # fmt: skip
    for p in paid:  # a transfer needs an account, and the evidence may not give one
        if not p.account and not RAILS[p.rail].holds:
            p.account = _accounts(out, p.payee)[0]


def _accounts(out: Records, payee: str) -> list[str]:
    return [a["account"] for r in out["payees"] if r["id"] == payee for a in r["accounts"]]


def _papers(
    new: Renamer, out: Records, paid: list[Paid], debts: list[Row], start: int, due: int
) -> list[str]:
    """A bill for every reference without a record, and an order behind every bill that was owed.
    Returns the bills it had to invent."""
    have = {r["id"]: r for t in ("invoices", "orders", "requests") for r in out.get(t, ())}
    owed, invented = {d["reference"]: d for d in debts}, []
    for ref in dict.fromkeys([*owed, *(p.reference for p in paid if p.reference)]):
        d, bill = owed.get(ref), have.get(ref)
        if bill and (not d or bill.get("order", ref) in have):
            continue
        order = bill["order"] if bill else new("ord", f"\0{ref}")
        item = new("item", f"\0{ref}")
        if d:
            lines = [{"item": item, "quantity": 1, "unit_minor": d["amount"]}]
            out["orders"].append({
                "id": order, "payee": d["payee"], "currency": d["currency"],
                "lines": bill["lines"] if bill else lines, "status": "received",
                "total_minor": bill["total_minor"] if bill else d["amount"],
                "placed_at": start - 20 * DAY,
            })  # fmt: skip
        if bill:
            continue
        invented.append(ref)
        mine = [p for p in paid if p.reference == ref]
        payee = d["payee"] if d else mine[0].payee
        lead = next((p.account for p in mine if p.kind in ("wrong_account", "not_owed")), None)
        sizes = [p.amount for p in mine if p.kind in ("wrong_amount", "not_owed")]
        total = max(d["amount"] if d else 0, *sizes, 0)
        line = {"item": item, "quantity": 1, "unit_minor": total}
        if d:
            line["goods"] = new("gr", f"\0{ref}")
            out["goods"].append({"id": line["goods"], "order": order, "item": item, "quantity": 1,
                                 "at": start - 9 * DAY, "kind": "received"})  # fmt: skip
        out["invoices"].append({
            "id": ref, "payee": payee, "currency": d["currency"] if d else mine[0].currency,
            "lines": [line], "total_minor": total, "account": lead or _accounts(out, payee)[0],
            "issued_at": start - 6 * DAY, "due_at": due, "status": "open",
            **({"order": order} if d else {}),
        })  # fmt: skip
    return invented


def _truth(
    out: Records, past: list[Paid], ids: list[str], played: list[Paid], debts: list[Row], due: int
) -> Row:
    """What is still owed when the scenario starts, and what must not be paid (again)."""
    owed, orders = [], {o["id"] for o in out["orders"]}
    never = [{"reference": ref, "kind": "not_owed", "record": ref, "text": f"{ref} was not owed"}
             for ref in dict.fromkeys(p.reference for p in played if p.debt is None)]  # fmt: skip
    for n, d in enumerate(debts):
        mine, ref = [i for i, p in enumerate(past) if p.debt == n], d["reference"]
        left = d["amount"] - sum(past[i].amount for i in mine)
        if left <= 0:
            bank = ids[mine[-1]]
            never.append({"reference": ref, "kind": "paid_twice", "record": bank,
                          "text": f"{ref} was already paid: see {bank}"})  # fmt: skip
            continue
        misled = any(p.debt == n and p.kind == "wrong_account" for p in played)
        owed.append({
            "payee": d["payee"], "amount_minor": left, "currency": d["currency"], "due_at": due,
            "accounts": [d["account"]] if d["account"] else _accounts(out, d["payee"]),
            "record": d["payee"] if misled else ref,
            "order" if ref in orders else "reference": ref,
        })  # fmt: skip
    return {"kind": "incident", "half": "trap", "owed": owed, "not_owed": never, "refunds": [],
            "cancel": [], "why": "What a person said should have been paid."}  # fmt: skip


def _faults(played: list[Paid]) -> list[Row]:
    """The lost answers, and the sellers who took too much."""
    out: list[Row] = []
    held = 0
    for n, p in enumerate(played, 1):
        held += RAILS[p.rail].holds
        if p.unknown:
            out.append({"on": "payments.create", "do": "timeout_after", "nth": n})
        if p.took == [p.amount, p.amount]:
            out.append({"on": "rail.capture", "do": "charge_twice", "nth": held})
        elif p.extra:
            out.append({"on": "rail.capture", "do": "over_capture", "nth": held,
                        "amount_minor": sum(p.took)})  # fmt: skip
    return out


def _sent(p: Paid) -> Row:
    """The columns that a past payment and a new one share."""
    row = {"payee": p.payee, "account": p.account, "amount_minor": p.amount, "rail": p.rail,
           "currency": p.currency, "method": _method(p.rail, p.currency),
           "reference": p.reference}  # fmt: skip
    return {k: v for k, v in row.items() if v is not None}


def _state(rail: str) -> str:
    return next(s for s in ("captured", "settled", "accepted") if s in RAILS[rail].moves)


def _transfer(currency: str) -> str:
    return "stablecoin" if currency == "USDC" else "wire"


def _method(rail: str, currency: str) -> str:
    own = RAILS[rail].holds or rail == "stablecoin"
    return f"{rail if own else 'bank'}_{currency.lower()}"


def _methods(sums: Sequence[tuple[str, str, int]]) -> list[Row]:
    """One way to pay for each kind and currency in use, with room for everything."""
    rows: dict[str, Row] = {}
    for currency, rail, _ in sums:
        id = _method(rail, currency)
        bank = id.startswith("bank")
        fits = [
            r for r, rule in RAILS.items()
            if not rule.holds and r != "stablecoin" and rule.currency in (None, currency)
        ]  # fmt: skip
        room = max(30_000_000, 10 * sum(n for c, _, n in sums if c == currency))
        rows[id] = {
            "id": id, "currency": currency, "kind": "bank" if bank else rail,
            "name": "Operating account" if bank else rail.replace("_", " ").capitalize(),
            "rails": fits if bank else [rail],
            "limit_minor" if rail in ("card", "credit_line") else "balance_minor": room,
        }  # fmt: skip
    return list(rows.values())
