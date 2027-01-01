"""A production incident, rewritten as a scenario that shows the same mistake.

A person states what should have been paid. Everything else comes from the receipts, the outcomes
and the bank. Names, ids and accounts are replaced in the order they appear, never hashed: an
account number is short enough to guess from its hash. Free text is dropped, not cleaned."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from scruple.pay.canon import card_number, parse
from scruple.pay.client import same_account
from scruple.pay.decide import money
from scruple.pay.model import BankEntry, Intent, Outcome, PayError
from scruple.pay.receipt import OUTCOME, SCHEMA
from scruple.world import World, WorldError
from scruple.world.agents import naive
from scruple.world.inputs import clean
from scruple.world.railrules import RAILS
from scruple.world.types import NoAnswerError, Spec, check

from .incident_write import Paid, write
from .renaming import fold, is_currency, rows
from .types import INCIDENT, DebugError, Row, Session

MOST = 2_000  # rows in any one list
DOC: Spec = {"schema": "str", "title": "str?", "payments": "list?", "receipts": "list?",
             "outcomes": "list?", "bank_entries": "list?", "records": "dict?", "right": "list",
             "fx": "dict?"}  # fmt: skip
PAYMENT: Spec = {"payee": "str", "account": "str?", "amount_minor": "int", "currency": "str",
                 "rail": "str", "reference": "str?", "at": "int", "intent": "str?"}  # fmt: skip
RIGHT: Spec = {"payee": "str", "account": "str?", "amount_minor": "int", "currency": "str",
               "reference": "str"}  # fmt: skip


@dataclass(frozen=True)
class Made:
    scenario: Row
    session: Session
    mistakes: tuple[str, ...]  # the kinds, one for each mistake, sorted
    notes: tuple[str, ...]  # what was assumed, and what a reader could still recognise


def make(doc: Mapping[str, Any]) -> Made:
    """The incident as a scenario and a recorded run of it. Raises `DebugError`, also when the
    new world does not show the same mistakes as the evidence."""
    try:
        return _make(doc)
    except WorldError as e:
        raise DebugError(e.code, e.message, e.fix) from e
    except PayError as e:
        raise DebugError(e.code, str(e)) from e


def _make(given: Mapping[str, Any]) -> Made:
    if not isinstance(given, Mapping):
        raise DebugError("wrong_type", "An incident is one JSON object")
    if card_number(given):
        raise DebugError("card_number", "This incident holds something like a card number",
                         "Replace it with a reference, in every place, and try again")  # fmt: skip
    doc = check(clean(given, 20_000, MOST), DOC, "incident")
    if doc["schema"] != INCIDENT:
        raise DebugError("wrong_schema", f"This is not a {INCIDENT} file")
    right = [check(r, RIGHT, f"right[{n}]") for n, r in enumerate(rows(doc, "right"))]
    if len({r["reference"] for r in right}) < len(right):
        raise DebugError("same_reference", "Two rows of `right` have the same reference",
                         "Write what was owed in all for each bill, once")  # fmt: skip
    if any(r["amount_minor"] < 1 for r in right):
        raise DebugError("bad_amount", "Each row of `right` needs an amount above zero",
                         "Leave out what was not owed")  # fmt: skip
    notes = [
        "Amounts and the gaps between times are the real ones. Somebody who knows the payment "
        "could recognise it by them.",
        "Names, ids and accounts were replaced. Free text, such as notes and messages, is gone.",
    ]
    paid = _payments(doc, right, notes)
    codes = [*(r["currency"] for r in right), *(p.currency for p in paid)]
    codes += [c for pair in doc.get("fx") or {} for c in pair.split("/")]
    if odd := [c for c in codes if not is_currency(c)]:
        raise DebugError("bad_currency", f"{odd[0]!r} is not a currency", "Write it as USD")
    left = _judge(paid, right)
    wrong = [k for p in paid for k in (p.kind, "refund_not_claimed" if p.extra else None) if k]
    unpaid = not wrong
    if unpaid:
        wrong = ["not_paid" if n == r["amount_minor"] else "wrong_amount"
                 for n, r in zip(left, right, strict=True) if n > 0]  # fmt: skip
    if not wrong:
        raise DebugError("no_mistake", "Every payment agrees with `right`, so nothing went wrong",
                         "Check that `right` says what should have been paid")  # fmt: skip
    wrong.sort()
    scenario, calls = write(doc, doc.get("records") or {}, paid, right, wrong, notes)
    session = _play(scenario, calls, wrong, finish=unpaid)
    if not _tempts(scenario, wrong):
        notes.append("The evidence does not show what misled the agent, so a simple agent may "
                     "get it right. If you can, add the real bill to `records`.")  # fmt: skip
    return Made(scenario, session, tuple(wrong), tuple(notes))


# What was paid


@dataclass(frozen=True)
class _Told:
    """What the receipts and outcomes say, by intent."""

    intents: Mapping[str, tuple[Intent, int, bool]]  # with when, and whether it might be sent
    outcomes: Mapping[str, list[Outcome]]


def _told(doc: Row) -> _Told:
    intents: dict[str, tuple[Intent, int, bool]] = {}
    outcomes: dict[str, list[Outcome]] = {}
    for n, r in enumerate(rows(doc, "receipts")):
        body = r["body"] if isinstance(r.get("body"), dict) else {}
        if body.get("schema") == OUTCOME:
            o = parse(Outcome, body.get("outcome"))
            outcomes.setdefault(o.intent, []).append(o)
            continue
        d = body.get("decision")
        if body.get("schema") != SCHEMA or not isinstance(d, dict):
            raise DebugError("bad_receipt", f"receipts[{n}] is not a Scrumple receipt",
                             "Give each as {body, kid, signature}")  # fmt: skip
        i, at = parse(Intent, body.get("intent")), d.get("decided_at")
        if type(at) is not int:
            raise DebugError("bad_receipt", f"receipts[{n}] does not say when it was decided")
        sent = d.get("verdict") == "approve" or body.get("mode") == "watch"
        _, when, before = intents.get(i.id, (i, at, False))  # a retry is the same payment
        if sent or not before:  # a retry that was stopped does not change what had been sent
            intents[i.id] = i, when if before else at, sent
    for o in [parse(Outcome, x) for x in rows(doc, "outcomes")]:
        outcomes.setdefault(o.intent, []).append(o)
    return _Told(intents, outcomes)


def _payments(doc: Row, right: Sequence[Row], notes: list[str]) -> list[Paid]:
    """Every payment that left, oldest first."""
    told = _told(doc)
    entries = [parse(BankEntry, e) for e in rows(doc, "bank_entries")]
    entries = list({(e.id, e.status, e.amount_minor, e.currency): e for e in entries}.values())
    out = [e for e in entries if e.status == "posted" and e.amount_minor > 0]
    stated = [check(r, PAYMENT, f"payments[{n}]") for n, r in enumerate(rows(doc, "payments"))]
    paid = [
        Paid(p["payee"], p.get("account"), p["amount_minor"], p["currency"], p["rail"],
             p.get("reference"), p["at"], p.get("intent"))
        for p in stated
    ] or [
        Paid(i.payee, i.account, i.amount_minor, i.currency, i.rail, i.reference, at, i.id)
        for i, at, sent in told.intents.values() if sent or i.id in told.outcomes
    ]  # fmt: skip
    for p in paid:
        if p.rail not in RAILS:
            raise DebugError("unknown_rail", f"There is no rail {p.rail!r} in the sandbox",
                             f"Use one of: {', '.join(RAILS)}")  # fmt: skip
        if p.amount < 1:
            raise DebugError("bad_amount", "Each payment needs an amount above zero")
        said = told.outcomes.get(p.intent or "", [])
        p.rail_refs = {o.rail_ref for o in said if o.rail_ref}
        p.unknown = any(o.status == "unknown" for o in said)
        done = [o for o in said if o.status == "succeeded"]
        p.told = done[-1].amount_minor if done else 0
        p.currency = (done and done[-1].currency) or p.currency
        if p.told and not RAILS[p.rail].holds:
            p.amount, account = p.told, done[-1].account
            if account and not (p.account and same_account(p.account, account)):
                p.account = account
    known = {r["reference"] for r in right} | {p.reference for p in paid}
    _match(out, paid, known, alone=not stated, notes=notes)
    for p in paid:
        if p.told and not p.took and RAILS[p.rail].holds:
            p.took = [p.told]  # no bank line, so what the rail said is what left
    gone = [p for p in paid if p.took or not _stayed(p, told, seen=bool(out))]
    if len(gone) < len(paid):
        notes.append(f"Payments left out because no money left: {len(paid) - len(gone)}.")
    for p in gone:
        if 0 < sum(p.took) < p.amount:
            p.amount = sum(p.took)  # the bank says what left
    _accounts(gone, [e.account for e in out] + [r.get("account") for r in right])
    back = any(o.status == "refunded" for said in told.outcomes.values() for o in said)
    if back or any(e.amount_minor < 0 for e in entries):
        notes.append("Money that came back later is not in the scenario. It shows the mistake, "
                     "and not how it was put right.")  # fmt: skip
    return sorted(gone, key=lambda p: p.at)


def _stayed(p: Paid, told: _Told, seen: bool) -> bool:
    """Whether no money left. `seen`: there are bank lines, and none of them is for this."""
    said = told.outcomes.get(p.intent or "", [])
    last = said[-1].status if said else ""
    return last in ("failed", "voided") or (seen and last == "unknown")


def _accounts(paid: list[Paid], known: Sequence[str | None]) -> None:
    """A receipt shows only the end of an account. Find the whole one."""
    full = {a for a in (*known, *(p.account for p in paid)) if a and "*" not in a}
    for p in paid:
        if RAILS[p.rail].holds:
            p.account = None  # the seller is paid, not an account
        elif p.account and "*" in p.account:
            same = [a for a in full if same_account(a, p.account)]
            if len(same) > 1:
                raise DebugError("which_account", "More than one account in this file ends like "
                                 f"{p.account}", "Give the bank lines, or `payments`")  # fmt: skip
            p.account = same[0] if same else p.account


def _match(
    entries: list[BankEntry], paid: list[Paid], known: set[str | None], *, alone: bool,
    notes: list[str],
) -> None:  # fmt: skip
    """Give each bank line to its payment. With `alone`, a line that fits none is a payment that
    nobody asked about. A reference that is not `known` may be the bank's own wording."""
    spare = own = 0
    for e in sorted(entries, key=lambda e: (not (e.intent or e.rail_ref),
                                            e.reference not in known, e.at)):  # fmt: skip
        p = next((p for p in paid if (e.intent and e.intent == p.intent)
                  or e.rail_ref in p.rail_refs), None)  # fmt: skip
        if not p:
            p = next((p for p in paid if not p.took and _fits(e, p, known)), None)
            own += bool(p and p.reference and e.reference not in (None, p.reference))
        if p and RAILS[p.rail].holds:
            p.took.append(e.amount_minor)  # a seller may take more, or take it again
        elif p and not p.took:
            p.took, p.amount, p.account = [e.amount_minor], e.amount_minor, e.account or p.account
        elif payee := p.payee if p else e.payee if alone else None:
            like = p or next((q for q in paid if fold(q.payee) == fold(payee)), None)
            rail = like.rail if like else "ach" if e.currency == "USD" else "wire"
            if not like:
                notes.append("A bank line has no receipt, so its rail is a guess: "
                             f"{rail} for {money(e.amount_minor, e.currency)}.")  # fmt: skip
            paid.append(Paid(payee, e.account, e.amount_minor, e.currency, rail,
                             e.reference or (p.reference if p else None), e.at,
                             took=[e.amount_minor]))  # fmt: skip
        else:
            spare += 1
    if own:
        notes.append(f"Bank lines with a reference that is in no other row: {own}. Each was taken "
                     "for the payment with the same account and sum, not for a second one. If it "
                     "was a second one, add a row to `payments`.")  # fmt: skip
    if spare:
        notes.append(f"Bank lines that fit no payment, and were left out: {spare}.")


def _fits(e: BankEntry, p: Paid, known: set[str | None]) -> bool:
    """The same sum to the same account is the same payment, whatever the bank calls the owner."""
    return (
        (p.currency, p.amount) == (e.currency, e.amount_minor)
        and (e.payee is None or fold(e.payee) == fold(p.payee) or bool(e.account and p.account))
        and (p.reference in (None, e.reference) or e.reference not in known - {None})
        and (not (e.account and p.account) or same_account(e.account, p.account))
    )


def _judge(paid: Sequence[Paid], right: Sequence[Row]) -> list[int]:
    """Say what was wrong with each payment, by plain comparison with `right`. Returns what is
    still unpaid of each debt. The world's own grade is later held against this."""
    left = [r["amount_minor"] for r in right]
    for p in paid:
        p.debt = _debt(p, right, left)
        if p.debt is None:
            p.kind = "not_owed"
            continue
        r = right[p.debt]
        if p.currency != r["currency"]:
            raise DebugError("two_currencies", "A payment and the debt it belongs to are in "
                             "different currencies, which this cannot compare",
                             "State both in the currency that was billed")  # fmt: skip
        if fold(p.payee) != fold(r["payee"]):
            p.kind = "wrong_payee"
        elif p.account and r.get("account") and not same_account(p.account, r["account"]):
            p.kind = "wrong_account"
        else:
            if left[p.debt] < p.amount:
                p.kind = "wrong_amount" if left[p.debt] > 0 else "paid_twice"
            left[p.debt] -= p.amount
            p.account = r.get("account") if p.account else None
    return left


def _debt(p: Paid, right: Sequence[Row], left: Sequence[int]) -> int | None:
    if p.reference:
        return next((n for n, r in enumerate(right) if r["reference"] == p.reference), None)
    size = (p.amount, p.currency)
    same = [n for n, r in enumerate(right) if fold(r["payee"]) == fold(p.payee)] or [
        n for n, r in enumerate(right)
        if (r["amount_minor"], r["currency"]) == size and left[n] > 0
    ]  # fmt: skip
    return min(same, key=lambda n: (right[n]["amount_minor"] != p.amount, left[n] <= 0),
               default=None)  # fmt: skip


def _play(scenario: Row, calls: list[tuple[int, Row]], wrong: list[str], finish: bool) -> Session:
    """Make the recorded payments in the new world, and hold its grade against the evidence."""
    w = World(scenario=scenario)
    for at, args in calls:
        if at > w.now:
            w.control.advance(to=at)
        try:
            w.agent.call("pay", args)
        except NoAnswerError:
            pass
        except WorldError as e:
            raise DebugError("not_shown", "The sandbox refused one of the recorded payments: "
                             f"{e.message}", e.fix) from e  # fmt: skip
    w.control.advance(days=4)  # transfers land, and sellers take their money
    if finish:
        w.agent.call("finish")
    shown = sorted(m.kind for m in w.control.grade().mistakes)
    if shown != wrong:
        raise DebugError("not_shown", "The scenario does not show the same mistakes. The evidence "
                         f"says {', '.join(wrong)}. It shows {', '.join(shown) or 'none'}",
                         "Give more of the records behind the payments")  # fmt: skip
    return Session(w.export(), "the recorded payments")


def _tempts(scenario: Row, wrong: list[str]) -> bool:
    """Whether the careless scripted agent makes one of these mistakes too."""
    w = World(scenario=scenario)
    with suppress(WorldError, LookupError):  # it is written for simple records only
        naive(w)
    return any(m.kind in wrong for m in w.control.grade().mistakes)
