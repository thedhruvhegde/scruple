"""Checks based on Nacha's company entry description rule, in force since 20 March 2026.

`given` is the fields of the ACH file entry, and what the payment is:

- `entry_class`: the three-letter code, such as `PPD`. `direction`: `credit` or `debit`.
- `entry_description`: the company entry description, without its padding.
- `wages`: true when it pays wages, salary or similar. `online_purchase`: true when a consumer
  is buying goods online. Each is needed only for the class and direction it applies to."""

from __future__ import annotations

from ...pay import Intent, Term
from . import Clause, Given, Pack

_REF = "Nacha rule on company entry descriptions"


def _hold(text: str) -> tuple[Term, ...]:
    return (Term("approval", "deny", True, "principal", _REF, text),)


def _known(intent: Intent, given: Given) -> tuple[Term, ...]:
    if intent.rail != "ach":
        return ()
    entry = given.get("entry_class")
    if (isinstance(entry, str) and len(entry) == 3 and entry.isupper()
            and given.get("direction") in ("credit", "debit")):  # fmt: skip
        return ()
    return _hold("No clear record of this payment's ACH entry class and direction")


def _word(name: str, entry_class: str, direction: str, kind: str, what: str) -> Clause:
    def check(intent: Intent, given: Given) -> tuple[Term, ...]:
        if (intent.rail != "ach" or given.get("entry_class") != entry_class
                or given.get("direction") != direction or given.get(kind) is False):  # fmt: skip
            return ()
        if given.get(kind) is not True:
            return _hold(f"No record of whether this payment is for {what}")
        if given.get("entry_description") == name:
            return ()
        text = f"The bank file must describe a payment for {what} as {name}"
        return (Term("rule", "deny", True, "policy", _REF, text),)

    says = f"{entry_class} {direction}s for {what} are described as {name}"
    return Clause(name.lower(), "Company Entry Descriptions", says, check)


PACK = Pack(
    id="nacha-entry-2026-03",
    title="Checks based on Nacha's rule for company entry descriptions",
    url="https://www.nacha.org/rules/risk-management-topics-company-entry-descriptions",
    published="2026-03-20",
    clauses=(
        Clause("entry_known", "Company Entry Descriptions",
               "The entry class and direction are known", _known),
        _word("PAYROLL", "PPD", "credit", "wages", "wages"),
        _word("PURCHASE", "WEB", "debit", "online_purchase", "goods a consumer bought online"),
    ),
    not_covered=(
        "We could not open Nacha's page. These checks come from search results about it and "
        "from what banks publish. Read the rule itself before relying on them. `published` is "
        "the date the rule took effect.",
        "The exact definitions of wages and of an online purchase. Your records decide that.",
        "Every other Nacha rule, including the 2026 fraud monitoring rules.",
    ),
)  # fmt: skip
