"""Named sets of checks based on published rules, each with its source and date.

A pack is a set of checks and nothing more. Passing one does not make a payment, or a
company, compliant with the rules it is based on."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from ...pay import Intent, Term
from ...pay.model import Value

Given = Mapping[str, Value]  # what the payer's own records say: consents, notices, file fields


@dataclass(frozen=True, slots=True)
class Clause:
    """One check. It returns the objections it has, and nothing when it is satisfied. A
    clause it has too little information to judge is an objection, not a pass."""

    id: str
    source: str  # the clause number in the published text
    says: str  # our plain summary, never presented as a quotation
    check: Callable[[Intent, Given], tuple[Term, ...]]


@dataclass(frozen=True, slots=True)
class Pack:
    id: str
    title: str  # starts with "Checks based on"
    url: str
    published: str  # the date of the edition that was read
    clauses: tuple[Clause, ...]
    not_covered: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PackFacts:
    """A pack as a `Facts` source. `given` looks up the payer's records for a payment."""

    pack: Pack
    given: Callable[[Intent], Given]

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        given = self.given(intent)
        return tuple(t for c in self.pack.clauses for t in c.check(intent, given))
