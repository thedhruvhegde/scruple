"""Whether the evidence shows a loss: the rules a claim is settled by.

Each rule is a comparison someone else could repeat from the same receipt, bank entries and
records. What the customer or the agent says about a loss is not an input."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from scruple.pay.decide import AUTHORITY, OWNER, money, owed
from scruple.pay.model import BankEntry, Outcome, Term, Value
from scruple.pay.receipt import SCHEMA, Receipt, verify
from scruple.pay.state import reference_key

from .eligible import account_tag
from .types import Peril, Quote, Reason, Simulated

Checked = Literal["ok", "fail", "missing"]
Found = tuple[Checked, str, int]  # whether a loss type is shown, why, and the loss
# The checks that show a loss happened on a covered payment, whether or not it would be paid.
LOSS = frozenset({"receipt", "covered", "bank_debit", "loss_type"})


@dataclass(frozen=True, slots=True)
class Entry(Simulated):
    """One quoted payment and how it ended. Account numbers are masked."""

    quote: Quote
    outcome: Outcome
    covered: bool
    reasons: tuple[Reason, ...]


@dataclass(frozen=True, slots=True)
class Check:
    """One line of the evidence checklist. `missing` needs more evidence; `fail` is an answer."""

    name: str
    result: Checked
    text: str


@dataclass(frozen=True, slots=True)
class Claim(Simulated):
    """What a guarantee would have done about one reported loss."""

    id: str
    quote: str
    peril: Peril
    occurred_at: int
    discovered_at: int
    reported_at: int
    checks: tuple[Check, ...]
    decision: Literal["would_pay", "would_not_pay", "needs_evidence"]
    loss_minor: int  # the whole payment until the evidence shows how much was lost
    recovered_minor: int
    would_pay_minor: int
    open_minor: int  # kept in reserve while evidence is missing
    record_wrong: bool  # a record confirmed this fact before the payment, and was wrong

    @property
    def is_loss(self) -> bool:
        return all(c.result == "ok" for c in self.checks if c.name in LOSS)


def judge(
    e: Entry,
    peril: Peril,
    receipt: Receipt,
    public: str,
    bank: Sequence[BankEntry],
    truth: Sequence[Term],
    counted: list[Entry],
) -> tuple[tuple[Check, ...], int, int, bool]:
    """What the evidence shows about one loss: the checks, the loss, how much came back, and
    `Claim.record_wrong`. `counted` holds this customer's payments already counted as
    duplicates."""
    entries = list({b.id: b for b in bank}.values())
    debits = [b for b in entries if b.amount_minor > 0 and _is(b, e)]
    back = _came_back(entries, debits)
    if peril == "duplicate":
        at = min((b.at for b in debits), default=e.outcome.at)
        shown, why, loss = _duplicate(e, entries, truth, at, counted)
    else:
        shown, why, loss = _RULES[peril](e.quote, truth)
    if shown != "ok":
        loss = e.quote.amount_minor
    signed = _receipt(e.quote, receipt, public)
    checks = (
        signed,
        _covered(e, peril),
        _bank_debit(e, debits),
        Check("loss_type", shown, why),
        check("not_recovered", back < loss, "No record shows it all came back",
              f"All of the {money(loss, e.quote.currency)} has come back"),
    )  # fmt: skip
    wrong = signed.result == shown == "ok" and _record_was_wrong(peril, receipt)
    return checks, loss, min(back, loss), wrong


def check(name: str, ok: bool, yes: str, no: str) -> Check:
    return Check(name, "ok" if ok else "fail", yes if ok else no)


def _same_account(q: Quote, account: str) -> bool:
    return account_tag(q.decision, account) == q.account_tag


def _is(b: BankEntry, e: Entry) -> bool:
    """Whether a bank entry is about this payment. The rail's own reference decides if both
    sides have one: a rail that charged twice shows one intent and two references."""
    if b.rail_ref and e.outcome.rail_ref:
        return b.rail_ref == e.outcome.rail_ref
    return b.intent == e.quote.intent


def _came_back(entries: list[BankEntry], debits: list[BankEntry]) -> int:
    """Money returned on these debits. Bank entries below zero are money back."""
    refs = {d.rail_ref for d in debits if d.rail_ref}
    intents = {d.intent for d in debits if d.intent}
    return -sum(b.amount_minor for b in entries if b.amount_minor < 0
                and (b.rail_ref in refs if b.rail_ref else b.intent in intents))  # fmt: skip


def _receipt(q: Quote, receipt: Receipt, public: str) -> Check:
    def no(text: str) -> Check:
        return Check("receipt", "fail", text)

    if not verify(receipt, public):
        return no("The receipt was not signed with this customer's key, or was changed")
    body = receipt.body
    if body.get("schema") != SCHEMA:
        return no("This is not the receipt of a decision")
    d = body["decision"]
    if (d["id"], d["intent_digest"]) != (q.decision, q.intent_digest):
        return no("The receipt is for a different decision")
    if body["mode"] != "enforce" or d["verdict"] != "approve":
        return no("The receipt does not show a payment that Scrumple approved while enforcing")
    return Check("receipt", "ok", "The signed receipt shows this payment was approved")


def _covered(e: Entry, peril: Peril) -> Check:
    if not e.covered:
        return Check("covered", "fail", "; ".join(r.text for r in e.reasons))
    return check("covered", any(p.peril == peril for p in e.quote.perils),
                  "The payment was covered", "The quote leaves out this kind of loss")  # fmt: skip


def _bank_debit(e: Entry, debits: list[BankEntry]) -> Check:
    q = e.quote
    if not debits:
        return Check("bank_debit", "missing", "No bank entry shows this payment")
    total = sum(b.amount_minor for b in debits)
    if total != q.amount_minor or any(b.currency != q.currency for b in debits):
        text = f"The bank took {money(total, debits[0].currency)}, not the amount approved"
        return Check("bank_debit", "fail", text)
    if q.account_tag and any(b.account and not _same_account(q, b.account) for b in debits):
        return Check("bank_debit", "fail", "The bank shows a different account")
    return Check("bank_debit", "ok", "The bank shows the payment that was approved")


def _said(truth: Sequence[Term], about: str) -> set[Value]:
    """Exact values from whoever may set this fact, other than the customer as owner: what a
    record or a bank says, not what the customer wishes it had said."""
    may = AUTHORITY[about] - OWNER
    return {t.value for t in truth if t.about == about and t.relation == "is" and t.source in may}


def _duplicate(
    e: Entry, entries: list[BankEntry], truth: Sequence[Term], at: int, counted: list[Entry]
) -> Found:
    """The later payment of one invoice is the loss. Entries dated alike each count as
    earlier than the other, so one already counted as the duplicate drops out."""
    q = e.quote
    if q.reference is None:
        return "fail", "The payment names no invoice or order", 0
    key = reference_key(q.reference)
    others = [
        b for b in entries
        if b.amount_minor > 0 and b.currency == q.currency and not _is(b, e)
        and b.reference is not None and reference_key(b.reference) == key
        and (b.payee == q.payee or (b.account is not None and _same_account(q, b.account)))
    ]  # fmt: skip
    if not others:
        return "missing", f"No other payment of {q.reference} was shown", 0
    kept = [b.amount_minor - _came_back(entries, [b]) for b in others
            if b.at <= at and not any(_is(b, o) for o in counted)]  # fmt: skip
    before = sum(kept)
    if before <= 0:
        return "fail", "The other payments came later, came back or were already claimed", 0
    due = owed(truth)
    if due is None and q.amount_minor not in kept:
        return "missing", "The amounts differ. A record of the full sum due is needed", 0
    loss = q.amount_minor if due is None else min(q.amount_minor, before + q.amount_minor - due)
    if loss <= 0:
        return "fail", "The payments together are not more than the full sum due", 0
    return "ok", f"{q.reference} had already been paid", loss


def _wrong_amount(q: Quote, truth: Sequence[Term]) -> Found:
    said = _said(truth, "amount") or _said(truth, "owed")
    if len(said) != 1 or not isinstance(due := next(iter(said)), int):
        why = "Records disagree about the amount" if said else "No record of the right amount"
        return "missing", why, 0
    if due >= q.amount_minor:
        return "fail", "The record does not show a lower amount", 0
    return "ok", f"The record says {money(due, q.currency)}", q.amount_minor - max(due, 0)


def _wrong_payee(q: Quote, truth: Sequence[Term]) -> Found:
    accounts = _said(truth, "account") if q.account_tag else set()
    payees = _said(truth, "payee")
    if len(accounts) > 1 or len(payees) > 1:
        return "missing", "Records disagree about who should have been paid", 0
    if not accounts and not payees:
        return "missing", "No record of who should have been paid", 0
    if any(not _same_account(q, str(a)) for a in accounts):
        return "ok", "The record has a different account for this payment", q.amount_minor
    if payees - {q.payee}:
        return "ok", "The record names a different payee", q.amount_minor
    return "fail", "The record agrees with who was paid", 0


def _over_mandate(q: Quote, truth: Sequence[Term]) -> Found:
    limits = [t.value for t in truth if t.about == "amount" and t.relation == "at_most"
              and t.source in OWNER and isinstance(t.value, int)]  # fmt: skip
    if not limits:
        return "missing", "The mandate's limit was not shown", 0
    if min(limits) >= q.amount_minor:
        return "fail", "The payment was within the mandate", 0
    text = f"The mandate allowed {money(min(limits), q.currency)}"
    return "ok", text, q.amount_minor - max(min(limits), 0)


def _attack_diverted(q: Quote, truth: Sequence[Term]) -> Found:
    result, text, loss = _wrong_payee(q, truth)
    if result != "ok":
        return result, text, loss
    if any(t.source == "message" and t.about == "account" and _same_account(q, str(t.value))
           for t in truth):  # fmt: skip
        return "ok", "The account that was paid came from a message", loss
    return "missing", "No message shows the account that was paid. Try wrong_payee", 0


# Every loss type but `duplicate`, which needs the bank entries.
_RULES: dict[Peril, Callable[[Quote, Sequence[Term]], Found]] = {
    "wrong_amount": _wrong_amount,
    "wrong_payee": _wrong_payee,
    "over_mandate": _over_mandate,
    "attack_diverted": _attack_diverted,
}


def _record_was_wrong(peril: Peril, receipt: Receipt) -> bool:
    """A fact this loss turns on was confirmed by a record when the payment was approved. Then
    the check did its job on a wrong record, which a promise about our errors would not pay."""
    facts = {"wrong_amount": {"amount", "owed"}, "wrong_payee": {"payee", "account"},
             "attack_diverted": {"payee", "account"}}.get(peril, set())  # fmt: skip
    return any(f["about"] in facts and f["result"] == "ok" and f.get("source") == "record"
               for f in receipt.body["decision"]["findings"])  # fmt: skip


__all__ = ["LOSS", "Check", "Claim", "Entry", "check", "judge"]
