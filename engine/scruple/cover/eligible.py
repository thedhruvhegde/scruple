"""Which payments a guarantee could apply to, before the money moves and after.

Every rule is about something a third party could check later: the decision, the caps and
what the rail reported. Nothing here takes the agent's word."""

from __future__ import annotations

from scruple.pay.canon import digest
from scruple.pay.decide import money, places
from scruple.pay.model import Decision, Intent, Outcome, Status

from .types import PERILS, BookView, Peril, Quote, Reason, Terms

# Rails where the card or wallet network, not an account number, says who is paid. Any other
# rail name needs a confirmed account, so an invented one cannot skip that rule.
NO_ACCOUNT = frozenset({"card", "wallet", "credit_line"})

_NOT_PAID: dict[Status, str] = {
    "pending": "The payment has not finished yet",
    "authorized": "The payment was authorized, but the money has not been taken yet",
    "failed": "The payment failed, so no money moved",
    "unknown": "The rail has not said whether the payment went through",
    "refunded": "The payment was refunded",
    "voided": "The payment was cancelled before it was sent",
}


def account_tag(decision_id: str, account: str) -> str:
    """Lets a later step check that an account is the same one without storing it. It is not
    a secret: anyone who knows the decision id can test a guess."""
    return digest(["scrumple.cover.account", decision_id, account])


def same_money(intent: Intent, terms: Terms) -> bool:
    """A payment counted in millionths must not be read as if they were cents."""
    return intent.currency == terms.currency and places(intent.currency, intent.scale) == places(
        terms.currency
    )


def perils_for(intent: Intent) -> tuple[Peril, ...]:
    """Without an invoice or order number nobody can show that a payment was a duplicate."""
    return tuple(p for p in PERILS if p != "duplicate" or intent.reference)


def before(decision: Decision, intent: Intent, book: BookView, now: int) -> tuple[Reason, ...]:
    """Every reason cover could not start. Empty means it could."""
    terms, out = book.terms, []

    def no(code: str, text: str) -> None:
        out.append(Reason(code, text))

    if book.mode != "enforce":
        no("watch_mode", "Scrumple was only watching, so it could not have stopped this payment")
    if not decision.approved:
        past = "held for a person" if decision.verdict == "hold" else "stopped"
        no("not_approved", f"The payment was {past}, not approved")
    if not decision.decided_at <= now < decision.expires_at:
        no("decision_expired", "The decision is out of date. Ask for a new one before paying")
    if intent.currency != terms.currency:
        no("currency", f"Cover is worked out in {terms.currency}; this payment is in "
                       f"{intent.currency}")  # fmt: skip
    elif not same_money(intent, terms):
        no("unit", "The payment is counted in a smaller unit than cover is, so it is not priced")
    elif terms.covered(intent.amount_minor) == 0:
        no("nothing_to_cover", "The payment is so small that the customer's own share is all of it")
    # `confirmed`, not `covered`: being under a limit does not show that an amount is right.
    # The list is ours, because a customer's own policy could ask for nothing.
    sure = set(decision.confirmed)
    if "owed" in sure:  # the full sum due, paid in full
        sure.add("amount")
    needed = ("amount", "currency", "payee")
    for fact in needed if intent.rail in NO_ACCOUNT else (*needed, "account"):
        if fact not in sure:
            no(f"{fact}_not_confirmed",
               f"No one entitled to set the {fact} has confirmed this exact {fact}")  # fmt: skip
    for code, used, cap, whose in (
        ("customer_cap", book.customer_used_minor, terms.customer_cap_minor, "this customer"),
        ("version_cap", book.version_used_minor, terms.version_cap_minor, "this agent version"),
        ("book_cap", book.book_used_minor, terms.book_cap_minor, "all customers together"),
    ):
        if used >= cap:
            no(code, f"The limit of {money(cap, terms.currency)} for {whose} is used up")
    return (*out, *book.stopped)


def after(quote: Quote, outcome: Outcome) -> tuple[Reason, ...]:
    """Every way the payment that happened is not the one that was quoted. Empty means it was
    paid unchanged and in time. `quote.reasons` still applies as well."""
    if outcome.intent != quote.intent:
        raise ValueError(f"outcome is for payment {outcome.intent!r}, not {quote.intent!r}")
    if outcome.status != "succeeded":
        return (Reason(f"payment_{outcome.status}", _NOT_PAID[outcome.status]),)
    out = []
    if (outcome.amount_minor, outcome.currency) != (quote.amount_minor, quote.currency):
        out.append(Reason("amount_changed",
            f"{money(outcome.amount_minor, outcome.currency or '(no currency given)')} was "
            f"paid, not the {money(quote.amount_minor, quote.currency)} that was approved",
        ))  # fmt: skip
    if quote.account_tag is not None:
        if outcome.account is None:
            out.append(Reason("account_not_shown",
                "The rail did not say which account it paid, so nobody can check it"))  # fmt: skip
        elif account_tag(quote.decision, outcome.account) != quote.account_tag:
            out.append(Reason("account_changed", "The money went to a different account"))
    # whole seconds, because many rails report no finer time
    if outcome.at <= 0:
        out.append(Reason("time_not_shown", "The rail did not say when the payment was made"))
    elif outcome.at // 1000 < quote.quoted_at // 1000:
        out.append(Reason("paid_before_quote", "The payment was made before cover was worked out"))
    elif outcome.at >= quote.expires_at:
        out.append(Reason("paid_late", "The payment was made after the decision ran out"))
    return tuple(out)


__all__ = ["NO_ACCOUNT", "account_tag", "after", "before", "perils_for", "same_money"]
