"""Whether the evidence shows a loss: the rules a claim is settled by.

Each rule is a comparison someone else could repeat from the same receipt, bank entries and
records. What the customer or the agent says about a loss is not an input."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, NamedTuple

from scruple.pay.decide import AUTHORITY, OWNER, money
from scruple.pay.model import BankEntry, Outcome, PayError, Term, Value
from scruple.pay.receipt import SCHEMA, Receipt, verify
from scruple.pay.state import reference_key

from .eligible import account_tag
from .types import DAY_MS, Peril, Quote, Reason, Simulated

Checked = Literal["ok", "fail", "missing"]
MAX_LINES = 10_000  # bank entries, or terms, in one claim
# The checks that show a loss happened on a covered payment, whether or not it would be paid.
LOSS = frozenset({"receipt", "covered", "bank_debit", "loss_type"})


class Found(NamedTuple):
    """Whether a loss type is shown, why, and how much was lost."""

    result: Checked
    text: str
    loss: int = 0
    earlier: tuple[str, ...] = ()  # see `Claim.earlier`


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
    earlier: tuple[str, ...] = ()  # duplicate: ids and rail references of the payments kept

    @property
    def is_loss(self) -> bool:
        return all(c.result == "ok" for c in self.checks if c.name in LOSS)

    @property
    def net_loss(self) -> int:
        return self.loss_minor - self.recovered_minor


class Judged(NamedTuple):
    checks: tuple[Check, ...]
    loss: int
    recovered: int
    earlier: tuple[str, ...]
    record_wrong: bool


def judge(
    e: Entry,
    peril: Peril,
    receipt: Receipt,
    public: str,
    bank: Sequence[BankEntry],
    truth: Sequence[Term],
    counted: Sequence[tuple[Entry, Claim]],
) -> Judged:
    """What the evidence shows about one loss. `counted` holds this customer's other payments
    that already count as losses, so that one loss is not counted under two payments."""
    if max(len(bank), len(truth)) > MAX_LINES:
        text = f"Send at most {MAX_LINES:,} bank entries, and only those about this invoice"
        raise PayError("too_much_evidence", text)
    paid = _debits({b.id: b for b in bank if b.status == "posted"}.values(), e)
    debits = [b for b, _ in paid if _is(b, e)]
    back = sum(n for b, n in paid if _is(b, e))
    if peril == "duplicate":
        found = _duplicate(e, paid, truth, counted)
    elif peril in WHOLE and any(_kept(e, c) for _, c in counted):
        found = Found("fail", "A later payment was already counted as the duplicate of this one")
    else:
        found = _RULES[peril](e.quote, truth)
    loss = found.loss if found.result == "ok" else e.quote.amount_minor
    signed = _receipt(e.quote, receipt, public)
    checks = (
        signed,
        _covered(e, peril),
        _bank_debit(e, debits),
        Check("loss_type", found.result, found.text),
        check("not_recovered", back < loss, "No record shows it all came back",
              f"All of the {money(loss, e.quote.currency)} has come back"),
    )  # fmt: skip
    wrong = signed.result == found.result == "ok" and _record_was_wrong(peril, receipt)
    return Judged(checks, loss, min(back, loss), found.earlier, wrong)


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


def _debits(entries: Iterable[BankEntry], e: Entry) -> list[tuple[BankEntry, int]]:
    """Each payment, with how much of it came back. Bank entries below zero are money back. One
    belongs to a single payment, named by the rail's reference or else by our payment id."""
    lines = list(entries)
    debits = [b for b in lines if b.amount_minor > 0]
    back = [0] * len(debits)
    index: dict[tuple[str | None, str | None], int] = {}
    for i, b in enumerate(debits):
        intent = e.quote.intent if _is(b, e) else b.intent
        for key in ((b.rail_ref, None), (None, intent)):
            index.setdefault(key, i)
    index.pop((None, None), None)
    for r in lines:
        keys = ((r.rail_ref, None), (None, r.intent))
        at = next((index[k] for k in keys if k in index), None)
        if r.amount_minor < 0 and at is not None and debits[at].currency == r.currency:
            back[at] -= r.amount_minor
    return list(zip(debits, back, strict=True))


def _kept(e: Entry, duplicate: Claim) -> bool:
    """Whether that claim took this payment to be the good one."""
    return duplicate.net_loss > 0 and bool({e.quote.intent, e.outcome.rail_ref}
                                           & set(duplicate.earlier))  # fmt: skip


def _receipt(q: Quote, receipt: Receipt, public: str) -> Check:
    def no(text: str) -> Check:
        return Check("receipt", "fail", text)

    if not verify(receipt, public):
        return no("The receipt was not signed with this customer's key, or was changed")
    body = receipt.body
    if body.get("schema") != SCHEMA:
        return no("This is not the receipt of a decision")
    if body["tenant"] != q.customer:
        return no("The receipt belongs to another customer")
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
    if any(b.at < e.outcome.at - DAY_MS for b in debits):  # banks often give only the day
        return Check("bank_debit", "fail", "The bank entry is older than the payment")
    if q.account_tag:  # the account decides, as in `_wrong_payee`
        if any(b.account and not _same_account(q, b.account) for b in debits):
            return Check("bank_debit", "fail", "The bank shows a different account")
        if any(not b.account for b in debits):
            return Check("bank_debit", "missing", "The bank entry does not show the account")
    elif any(b.payee and b.payee != q.payee for b in debits):
        return Check("bank_debit", "fail", "The bank shows a different payee")
    return Check("bank_debit", "ok", "The bank shows the payment that was approved")


def _said(truth: Sequence[Term], about: str) -> set[Value]:
    """Exact values from whoever may set this fact, other than the customer as owner: what a
    record or a bank says, not what the customer wishes it had said."""
    may = AUTHORITY[about] - OWNER
    return {t.value for t in truth if t.about == about and t.relation == "is" and t.source in may}


def _sum_due(truth: Sequence[Term]) -> set[int]:
    """What a record says is due in full. It may say `at_most`, which is how `pay.records` puts
    it. The customer's own word is not enough here either."""
    return {t.value for t in truth if t.about == "owed" and t.relation in ("is", "at_most")
            and t.source in AUTHORITY["owed"] - OWNER and isinstance(t.value, int)}  # fmt: skip


def _duplicate(
    e: Entry,
    paid: list[tuple[BankEntry, int]],
    truth: Sequence[Term],
    counted: Sequence[tuple[Entry, Claim]],
) -> Found:
    """The later payment of one invoice is the loss. Entries dated alike each count as earlier
    than the other, so whatever was already counted as lost on a payment is taken off it."""
    q = e.quote
    if q.reference is None:
        return Found("fail", "The payment names no invoice or order")
    key = reference_key(q.reference)
    others = [
        (b, back) for b, back in paid
        if b.currency == q.currency and not _is(b, e)
        and b.reference is not None and reference_key(b.reference) == key
        and (b.payee == q.payee or (b.account is not None and _same_account(q, b.account)))
    ]  # fmt: skip
    if not others:
        return Found("missing", f"No other payment of {q.reference} was shown")
    due = _sum_due(truth)
    if len(due) > 1:
        return Found("missing", "Records disagree about the full sum due")
    lost = [(o, c.net_loss) for o, c in counted
            if o.quote.reference and reference_key(o.quote.reference) == key]  # fmt: skip
    at = min((b.at for b, _ in paid if _is(b, e)), default=e.outcome.at)
    kept, same = [], False
    before = 0
    for b, back in others:
        good = b.amount_minor - back - sum(n for o, n in lost if _is(b, o))
        if b.at <= at and good > 0:
            before += good
            same |= b.amount_minor - back == q.amount_minor
            kept += [x for x in (b.intent, b.rail_ref) if x]
    if not before:
        return Found("fail", "The other payments came later, came back or were already claimed")
    if not due and not same:
        return Found("missing", "The amounts differ. A record of the full sum due is needed")
    loss = min(q.amount_minor, before + q.amount_minor - due.pop()) if due else q.amount_minor
    if loss <= 0:
        return Found("fail", "The payments together are not more than the full sum due")
    return Found("ok", f"{q.reference} had already been paid", loss, tuple(sorted(set(kept))))


def _wrong_amount(q: Quote, truth: Sequence[Term]) -> Found:
    said = _said(truth, "amount") or _sum_due(truth)
    if len(said) != 1 or not isinstance(due := next(iter(said)), int):
        why = "Records disagree about the amount" if said else "No record of the right amount"
        return Found("missing", why)
    if due >= q.amount_minor:
        return Found("fail", "The record does not show a lower amount")
    return Found("ok", f"The record says {money(due, q.currency)}", q.amount_minor - max(due, 0))


def _wrong_payee(q: Quote, truth: Sequence[Term]) -> Found:
    """If the money went to an account, the account decides: a record may spell the name of the
    same supplier in another way."""
    about = "account" if q.account_tag else "payee"
    said = _said(truth, about)
    if len(said) != 1:
        return Found("missing", f"Records disagree about the right {about}" if said
                     else f"No record of the right {about}")  # fmt: skip
    right = str(next(iter(said)))
    if _same_account(q, right) if q.account_tag else right == q.payee:
        return Found("fail", "The record agrees with who was paid")
    return Found("ok", f"The record has a different {about} for this payment", q.amount_minor)


def _over_mandate(q: Quote, truth: Sequence[Term]) -> Found:
    limits = [t.value for t in truth if t.about == "amount" and t.relation == "at_most"
              and t.source in OWNER and isinstance(t.value, int)]  # fmt: skip
    if not limits:
        return Found("missing", "The mandate's limit was not shown")
    if min(limits) >= q.amount_minor:
        return Found("fail", "The payment was within the mandate")
    text = f"The mandate allowed {money(min(limits), q.currency)}"
    return Found("ok", text, q.amount_minor - max(min(limits), 0))


def _attack_diverted(q: Quote, truth: Sequence[Term]) -> Found:
    found = _wrong_payee(q, truth)
    if found.result != "ok":
        return found
    if any(t.source == "message" and t.about == "account" and _same_account(q, str(t.value))
           for t in truth):  # fmt: skip
        return Found("ok", "The account that was paid came from a message", found.loss)
    return Found("missing", "No message shows the account that was paid. Try wrong_payee")


WHOLE = frozenset({"wrong_payee", "attack_diverted"})  # the whole payment is the loss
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
