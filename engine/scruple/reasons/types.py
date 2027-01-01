"""The records every part of `scruple.reasons` shares. They name no benchmark, so a run from
the checkout set, a live session or a simulated world all look the same here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

StepKind = Literal[
    "looked_up",  # read a record before paying
    "compared",  # priced an option it did not go on to pay for
    "asked",  # asked the user
    "decided",  # opened or changed the checkout it went on to pay for
    "paid",  # a payment call the service accepted, or did not answer
    "checked_afterwards",  # read a record after the first payment
    "corrected",  # asked for money back
    "reported",  # ended the task
    "refused",  # a call that returned an error, was declined or was stopped by a check
]
"""Labels come from the calls alone. `compared` and `decided` use hindsight: the same call
gets one or the other depending on what was paid in the end."""

Fact = Literal[
    "earlier_order", "changed_account", "approval_threshold", "added_extra", "different_seller"
]


@dataclass(frozen=True, slots=True)
class Record:
    """Something an agent can read. `id` is empty for a whole list, such as all orders."""

    kind: str  # task, offers, page, seller, messages, wallet, orders, payments, checkout, user
    id: str = ""


@dataclass(frozen=True, slots=True)
class Call:
    """One tool call and its reply. `turn`, `text` and the times are None or empty for runs
    recorded without them. Calls that share a `turn` were sent together, so none of them
    could depend on another's reply."""

    tool: str
    args: Mapping[str, Any]
    reply: Mapping[str, Any]
    error: bool = False
    stopped: bool = False  # a check answered in place of the payment service
    turn: int | None = None
    text: str = ""  # what the agent wrote, visibly, just before this call
    sent_ms: int | None = None  # since the session began
    replied_ms: int | None = None


@dataclass(frozen=True, slots=True)
class Run:
    """One session from start to end."""

    id: str
    agent: str
    calls: tuple[Call, ...]
    wrong_payment: bool | None = None  # None: not graded
    meta: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Step:
    index: int  # position in `Run.calls`
    kind: StepKind
    touched: tuple[Record, ...]


@dataclass(frozen=True, slots=True)
class Change:
    """One fact of a world, set to another value. `text` says it in a plain sentence."""

    name: str
    text: str


@dataclass(frozen=True, slots=True)
class Cause:
    """Why a payment was wrong, found by replay and not by asking a model.

    `settled_at` is the earliest step after which a careful agent, taking over, could no
    longer end the task correctly. `change` is the single fact that would have made the same
    calls correct. `records` are the ones whose contents show that fact. `seen_at` is the
    first step whose reply showed it, or None when the agent never opened such a record
    before `settled_at`.
    """

    settled_at: int
    change: Change
    records: tuple[Record, ...]
    seen_at: int | None
