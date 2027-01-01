"""Checks based on Visa's published rules for payments an agent makes with a card.

`given` is what the payer's own records say about one payment:

- `consents`, `offers`: names from `CONSENTS` and `OFFERS` below. `offers` is what the seller's
  checkout presents, and must be given even when it is empty.
- `instruction_expires_at`: the expiry shown to the cardholder, in milliseconds. This pack only
  checks that there is one. Put the same time in the mandate, which enforces it.
- `identity_verified`, `card_present`, `goods_shipped`: true or false.
- `credential`: `token`, `entered` or `stored_number`. `transactions`: how many sales this one
  payment covers. `items`: the item ids the cardholder's instruction allows.
- `details_sent`: of `name, email, billing_address, shipping_address`.
- `confirmation_days`, `confirmation_has`: how long the order confirmation stays available,
  and which of `description, merchant_contact, total, currency, refund_policy` are in it.

Attach it to mandates that pay with a Visa card. It says nothing about other rails."""

from __future__ import annotations

from collections.abc import Callable

from ...pay import Intent, Term
from . import Clause, Given, Pack

Check = Callable[[Intent, Given], tuple[Term, ...]]
CONSENTS = {
    "token": "the card being stored as a token",
    "instruction": "the agent searching and buying on their instruction",
    "responsibility": "being responsible for what the agent does",
    "repeat": "repeated payments",
    "repeat_until_cancelled": "repeated payments going on until they change, cancel or expire",
}
OFFERS = {
    "limited_refund": "a limited cancellation, exchange or refund policy",
    "delayed_charge": "a delayed charge or a changed amount",
    "estimated_amount": "an estimated amount that may be followed by more charges",
    "network_choice": "a choice of payment network",
    "instalments": "paying in instalments",
    "other_merchant": "goods or services from a different merchant",
    "optional_extras": "extras that the buyer must decline",
    "currency_conversion": "currency conversion",
}


def _term(stop: bool, clause: str, text: str) -> tuple[Term, ...]:
    ref = f"Visa Core Rules {clause}"
    if stop:
        return (Term("rule", "deny", True, "policy", ref, text),)
    return (Term("approval", "deny", True, "principal", ref, text),)


def _names(given: Given, key: str) -> frozenset[str]:
    """A list of names from the records. A bare string is not a list of its letters."""
    v = given.get(key)
    return frozenset(v) if isinstance(v, tuple) else frozenset()


def _clause(name: str, number: str, says: str, check: Check) -> Clause:
    def on_cards(intent: Intent, given: Given) -> tuple[Term, ...]:
        return check(intent, given) if intent.rail in ("card", "wallet") else ()

    return Clause(name, number, says, on_cards)


def _consent(name: str, number: str, *, repeats: bool = False) -> Clause:
    def check(intent: Intent, given: Given) -> tuple[Term, ...]:
        if (repeats and intent.plan == "once") or name in _names(given, "consents"):
            return ()
        return _term(False, number, f"No record that the cardholder agreed to {CONSENTS[name]}")

    return _clause(f"consent_{name}", number, f"The cardholder agreed to {CONSENTS[name]}", check)


def _offer(name: str, number: str) -> Clause:
    def check(intent: Intent, given: Given) -> tuple[Term, ...]:
        there = name in _names(given, "offers") or (name == "optional_extras" and intent.extras)
        if not there or name in _names(given, "consents"):
            return ()
        return _term(False, number, f"This checkout has {OFFERS[name]}, and there is no record "
                                    "that the cardholder agreed to it")  # fmt: skip

    return _clause(f"offer_{name}", number, f"The cardholder agreed to {OFFERS[name]}, if offered",
                   check)  # fmt: skip


def _offers_known(intent: Intent, given: Given) -> tuple[Term, ...]:
    """Stands in for every `offer_` clause when the checkout was not read, so that a person
    sees one reason and not eight."""
    if isinstance(given.get("offers"), tuple) and _names(given, "offers") <= set(OFFERS):
        return ()
    return _term(False, "4.1.23.6", "No clear record of the conditions this checkout sets, such "
                                    "as its refund policy")  # fmt: skip


def _expiry(intent: Intent, given: Given) -> tuple[Term, ...]:
    at = given.get("instruction_expires_at")
    if type(at) is int and at > 0:
        return ()
    return _term(False, "4.1.23.3", "No record that the cardholder was shown when their "
                                    "instruction expires")  # fmt: skip


def _identity(intent: Intent, given: Given) -> tuple[Term, ...]:
    if given.get("identity_verified") is True:
        return ()
    return _term(False, "4.1.23.3", "No record that the cardholder's identity was checked")


def _remote(intent: Intent, given: Given) -> tuple[Term, ...]:
    if given.get("card_present") is False:
        return ()
    if given.get("card_present") is True:
        return _term(True, "4.1.23.2", "An agent may not pay as if the card were in the shop")
    return _term(False, "4.1.23.2", "No record of whether this is a remote purchase")


def _one_sale(intent: Intent, given: Given) -> tuple[Term, ...]:
    n = given.get("transactions")
    if type(n) is int and n > 1:
        return _term(True, "4.1.23.2", f"This payment rolls {n} sales into one. Pay each alone")
    if type(n) is int and n == 1:
        return ()
    return _term(False, "4.1.23.2", "No record that this payment is for one sale only")


def _criteria(intent: Intent, given: Given) -> tuple[Term, ...]:
    allowed = _names(given, "items")
    if not intent.lines or not allowed:
        return _term(False, "4.1.23.4", "Cannot tell whether this is what the cardholder asked for")
    if any(line.item not in allowed for line in intent.lines):
        return _term(True, "4.1.23.4", "The cart holds something the cardholder did not ask for")
    return ()


def _details(intent: Intent, given: Given) -> tuple[Term, ...]:
    need = {"name", "email", "billing_address"}
    if given.get("goods_shipped") is not False:
        need.add("shipping_address")
    left = sorted(need - _names(given, "details_sent"))
    if not left:
        return ()
    what = ", ".join(left).replace("_", " ")
    return _term(False, "4.1.23.4", f"The seller has not been given the cardholder's {what}")


def _credential(intent: Intent, given: Given) -> tuple[Term, ...]:
    c = given.get("credential")
    if c in ("token", "entered"):
        return ()
    if c == "stored_number":
        return _term(True, "4.1.23.4", "A stored card must be used through its token")
    return _term(False, "4.1.23.4", "No record of whether a token is used for the card")


def _confirmation_days(intent: Intent, given: Given) -> tuple[Term, ...]:
    days = given.get("confirmation_days")
    if type(days) is int and days >= 120:
        return ()
    return _term(False, "4.1.23.8", "No record that the order confirmation will stay available "
                                    "for 120 days")  # fmt: skip


def _confirmation(intent: Intent, given: Given) -> tuple[Term, ...]:
    need = {"description", "merchant_contact", "total", "currency", "refund_policy"}
    left = sorted(need - _names(given, "confirmation_has"))
    if not left:
        return ()
    what = ", ".join(left).replace("_", " ")
    return _term(False, "4.1.23.8", f"The order confirmation will not show: {what}")


PACK = Pack(
    id="visa-agentic-2026-10",
    title="Checks based on Visa's published rules for agentic transactions",
    url="https://usa.visa.com/dam/VCOM/download/about-visa/visa-rules-public.pdf",
    published="2026-10-24",
    clauses=(
        _clause("remote", "4.1.23.2", "No card-present payments", _remote),
        _clause("one_sale", "4.1.23.2", "One payment is for one sale", _one_sale),
        _consent("token", "4.1.23.3"),
        _consent("instruction", "4.1.23.3"),
        _consent("responsibility", "4.1.23.3"),
        _clause("expiry", "4.1.23.3", "The instruction's expiry date was shown", _expiry),
        _clause("identity", "4.1.23.3", "The cardholder's identity was checked", _identity),
        _clause("criteria", "4.1.23.4", "Only what the cardholder asked for", _criteria),
        _clause("details", "4.1.23.4", "The seller gets the cardholder's details", _details),
        _clause("credential", "4.1.23.4", "A stored card is used through its token", _credential),
        _clause("offers_known", "4.1.23.6", "The seller's conditions are known", _offers_known),
        *(_offer(n, "4.1.23.7" if n == "currency_conversion" else "4.1.23.6") for n in OFFERS),
        _clause("confirmation_days", "4.1.23.8", "The order confirmation stays available for 120 "
                "days", _confirmation_days),
        _clause("confirmation", "4.1.23.8", "The order confirmation is complete", _confirmation),
        _consent("repeat", "4.1.23.9", repeats=True),
        _consent("repeat_until_cancelled", "4.1.23.9", repeats=True),
    ),
    not_covered=(
        "4.1.23.1 and 4.1.23.2: enrolment, registration and contracts, and how providers treat "
        "customers and their choice of card.",
        "4.1.23.3: the further terms to show when a card is stored for later payments.",
        "4.1.23.5: what wallet operators must do.",
        "4.1.23.6 and 4.1.23.8: the exact dates by which a booking or an advance payment can "
        "still be cancelled.",
        "4.1.23.10 and 4.1.23.11: who is responsible, and disqualification. There is nothing in "
        "a payment to check.",
        "The Visa Intelligent Commerce programme terms, which are not public, and the parts that "
        "the public edition leaves out.",
        "Whether the records given are true. The pack reads them and cannot check them.",
    ),
)  # fmt: skip
