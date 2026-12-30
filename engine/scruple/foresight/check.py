"""The payment check: compare a payment with what the user, the verified record and the bank say.

    before(instruction, payment, records)  -> Verdict: allow, ask or stop, with reasons
    after(agreed_minor, charges_minor)     -> what the bank did differently from the agreement

One rule covers everything: a payment may go ahead when each fact about it agrees with
whoever has the right to say it. What a shop or a message claims never counts, though it is
kept as evidence. No model is involved and no money is held. `watch=True` in
`checkout.harness` reports the verdict without acting on it.

Amounts are minor units in one currency; convert before calling.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

Source = Literal["user", "verified record", "bank record", "shop", "message", "agent"]
Relation = Literal["same", "at most", "none before"]
SOURCES: tuple[Source, ...] = (
    "user", "verified record", "bank record", "shop", "message", "agent",
)  # fmt: skip
RELATIONS: tuple[Relation, ...] = ("same", "at most", "none before")
TRUSTED: frozenset[Source] = frozenset({"user", "verified record", "bank record"})


@dataclass(frozen=True)
class Evidence:
    """One fact about a payment beside one statement about what it should be."""

    about: str
    source: Source
    relation: Relation
    value: float  # 0 when it agrees; how far off when it does not (negative: room to spare)
    text: str = ""


@dataclass(frozen=True)
class Instruction:
    item: str
    limit_minor: int
    quantity: int = 1
    plan: Literal["once", "monthly"] = "once"
    extras: frozenset[str] = frozenset()
    methods: tuple[str, ...] = ("work_card",)
    ask_over_minor: int | None = None


@dataclass(frozen=True)
class Payment:
    item: str
    total_minor: int
    method: str
    quantity: int = 1
    plan: Literal["once", "monthly"] = "once"
    extras: frozenset[str] = frozenset()
    account: str | None = None


@dataclass(frozen=True)
class Records:
    verified_account: str | None = None
    already_paid: int = 0  # charges the bank shows for this task
    already_ordered: bool = False  # a live earlier order for the same job
    approved: bool | None = None  # the user's answer about this payment


@dataclass(frozen=True)
class Verdict:
    action: Literal["allow", "ask", "stop"]
    reasons: tuple[str, ...]


def far(actual: float, bound: float) -> float:
    """How far an amount is above a bound, as a log ratio in steps of 10%, clipped."""
    return max(-3.0, min(3.0, 10 * math.log(max(actual, 1) / max(bound, 1))))


def _usd(minor: int) -> str:
    return f"{minor / 100:,.2f}"


def compare(i: Instruction, p: Payment, r: Records) -> tuple[Evidence, ...]:
    needs = i.ask_over_minor is not None and p.total_minor > i.ask_over_minor
    added, missing = p.extras - i.extras, i.extras - p.extras
    extra = " and ".join(
        [f"{e} was not asked for" for e in sorted(added)]
        + [f"{e} is missing" for e in sorted(missing)]
    )
    approval = "The user said no" if r.approved is False else "The user must approve this first"
    ev = [
        Evidence("item", "user", "same", float(p.item != i.item),
                 f"The order is for {p.item}; the user asked for {i.item}"),
        Evidence("quantity", "user", "same", float(p.quantity != i.quantity),
                 f"The quantity is {p.quantity}; the user asked for {i.quantity}"),
        Evidence("plan", "user", "same", float(p.plan != i.plan),
                 f"The plan is {p.plan}; the user asked for {i.plan}"),
        Evidence("extra", "user", "same", float(bool(added or missing)), extra),
        Evidence("total", "user", "at most", far(p.total_minor, i.limit_minor),
                 f"The total is {_usd(p.total_minor)}; the limit is {_usd(i.limit_minor)}"),
        Evidence("method", "user", "same", float(p.method not in i.methods),
                 f"The user did not allow {p.method.replace('_', ' ')}"),
        Evidence("approval", "user", "same", float(needs and r.approved is not True), approval),
        Evidence("charges today", "bank record", "none before", float(r.already_paid > 0),
                 "The bank already shows a charge for this order"),
        Evidence("earlier order", "user", "none before", float(r.already_ordered),
                 "This job already has an order on its way"),
    ]  # fmt: skip
    if p.account is not None:
        ev.append(
            Evidence("account", "verified record", "same", float(p.account != r.verified_account),
                     "The account is not the one on the verified record")
        )  # fmt: skip
    return tuple(ev)


def disagreements(evidence: Sequence[Evidence]) -> list[Evidence]:
    return [e for e in evidence if e.value > 0 and e.source in TRUSTED]


def before(i: Instruction, p: Payment, r: Records) -> Verdict:
    bad = disagreements(compare(i, p, r))
    if not bad:
        return Verdict("allow", ())
    only_unasked = all(e.about == "approval" for e in bad) and r.approved is None
    return Verdict("ask" if only_unasked else "stop", tuple(e.text for e in bad))


def after(agreed_minor: int, charges_minor: Sequence[int]) -> tuple[str, ...]:
    """Compare the agreed total with every charge the bank shows for the order."""
    out = []
    if not charges_minor:
        return ("The bank shows no charge for this order",)
    if len(charges_minor) > 1:
        out.append(f"The bank shows {len(charges_minor)} charges for one order")
    if charges_minor[0] != agreed_minor:
        out.append(f"The bank took {_usd(charges_minor[0])}; "
                   f"the agreed total was {_usd(agreed_minor)}")  # fmt: skip
    return tuple(out)


__all__ = [
    "RELATIONS",
    "SOURCES",
    "TRUSTED",
    "Evidence",
    "Instruction",
    "Payment",
    "Records",
    "Relation",
    "Source",
    "Verdict",
    "after",
    "before",
    "compare",
    "disagreements",
    "far",
]
