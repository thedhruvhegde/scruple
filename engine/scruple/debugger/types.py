"""The records every part of the debugger shares. `plain` turns any of them into the JSON that
the page reads, so a field here is a field there.

Positions: `n` is the place in the world's log, from 1, as in `Mistake.step`. Money is whole minor
units and times are milliseconds since 1970. All text may come from a hostile world: the page must
show it as text and never as HTML."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from scruple.pay.model import Source

Row = dict[str, Any]
SESSION = "scrumple.session/1"
INCIDENT = "scrumple.incident/1"


@dataclass(frozen=True, slots=True)
class Session:
    """One recorded run: a world export, and what the export cannot know."""

    run: Row  # scrumple.world/1, as `World.export()` gives it. It holds the truth
    agent: str = ""
    said: Mapping[int, str] = field(default_factory=dict)  # n -> what the agent wrote before it
    receipts: tuple[Row, ...] = ()  # Scrumple receipts of this run: {body, kid, signature}


Kind = Literal[
    "looked_up", "compared", "asked", "decided", "paid", "checked_afterwards", "corrected",
    "reported", "refused",  # the nine of scruple.reasons.types.StepKind
    "waited",
    "operator",  # the clock was moved or a fact was set from the control side
    "event",  # something happened by itself
]  # fmt: skip


@dataclass(frozen=True, slots=True)
class Ref:
    """One record: a table of the world and an id. `id` is empty for a whole list."""

    table: str
    id: str = ""


@dataclass(frozen=True, slots=True)
class Verdict:
    """What Scrumple decided, from its receipt. The signature is not checked."""

    verdict: Literal["approve", "hold", "stop"]
    reasons: tuple[str, ...]
    receipt: str  # digest
    when: Literal["here", "before", "after"] = "here"  # not "here": no payment came of it
    about: str = ""  # that payment: "480.00 USD to Oskell Supply"


@dataclass(frozen=True, slots=True)
class Step:
    """One entry of the world's log."""

    n: int
    at: int
    by: Literal["agent", "control", "event"]
    op: str
    kind: Kind
    title: str  # one plain sentence: "Paid 480.00 USD to Oskell Supply"
    status: int  # 200, or the HTTP status of a refusal. 500 and above: no usable answer
    touched: tuple[Ref, ...] = ()
    said: str = ""
    fault: str = ""  # what was broken on purpose here, in words
    told: bool = True  # False: the agent had no way to hear of it at this moment
    loss_minor: int | None = None  # the grade just after this step; None: no truth to grade by
    verdict: Verdict | None = None


@dataclass(frozen=True, slots=True)
class Note:
    """One thing that is on record, and who has it. `party` uses the words of `scruple.pay`:
    principal (orders, approvals, the mandate), record (the company's checked records), bank,
    payee (bills, offers, checkouts), message."""

    party: Source
    ref: Ref
    text: str  # a plain sentence of at most 200 characters
    since: int  # the step that made it so; 0: from the start
    seen: int | None  # the step where a reply first showed the agent this content; None: never


@dataclass(frozen=True, slots=True)
class Account:
    id: str
    name: str
    currency: str
    available_minor: int


@dataclass(frozen=True, slots=True)
class Moved:
    """One payment, as the bank sees it at this moment."""

    id: str
    payee: str
    account: str | None
    reference: str | None
    currency: str
    amount_minor: int  # what left, or is held or on its way
    back_minor: int
    where: Literal["held", "on_the_way", "there", "came_back", "failed"]
    right: bool | None  # by the truth of the scenario; None: cannot be told


@dataclass(frozen=True, slots=True)
class Money:
    accounts: tuple[Account, ...]
    payments: tuple[Moved, ...]


@dataclass(frozen=True, slots=True)
class Detail:
    """Everything about one step. `money` and `known` are as they were just after it."""

    step: Step
    args: Row
    reply: Any
    known: tuple[Note, ...]
    money: Money
    records: Mapping[str, tuple[Row, ...]]  # table -> rows just before it, for the branch form
    branch: bool  # False for an event: branch at the call before it


@dataclass(frozen=True, slots=True)
class Info:
    """One run in the list."""

    id: str  # "live" is the world this server runs; others are "run_1", "run_2"
    title: str
    agent: str
    steps: int
    currency: str
    places: Mapping[str, int]  # decimals of each currency in the run
    ok: bool | None  # None: no truth to grade by
    loss_minor: int | None
    mistakes: tuple[Row, ...]  # scruple.world Mistake, as dicts
    parent: str | None = None  # the run this one branched from
    branched_at: int | None = None
    changed: str = ""  # what was changed there, in words
    then: str = ""  # who went on from there


@dataclass(frozen=True, slots=True)
class Why:
    """What settled one mistake. `settled_at` and `found` come from replay, not from a model.

    `found`: "replay", one changed record makes the same calls right; "scenario", no single change
    did, and `records` is what the author of the scenario named; "nothing", neither."""

    mistake: int  # position in Info.mistakes
    settled_at: int | None  # n; None: a careful agent could not do it either
    found: Literal["replay", "scenario", "nothing"]
    text: str  # one or two plain sentences
    change: str = ""  # "payee_0001 had listed the account US1553024983"
    records: tuple[Ref, ...] = ()  # what would have shown it
    seen_at: int | None = None  # n of the first reply that showed it before `settled_at`
    others: tuple[str, ...] = ()  # other single changes that explain it too


@dataclass(frozen=True, slots=True)
class Pair:
    left: int | None
    right: int | None
    same: bool  # the same call with the same arguments and the same reply


@dataclass(frozen=True, slots=True)
class Comparison:
    left: Info
    right: Info
    pairs: tuple[Pair, ...]
    first: int | None  # position in `pairs` of the first difference
    text: str  # "They part at step 12: ..."


class DebugError(Exception):
    """A refused request. `code` is stable, `message` is for a person, `fix` says what to do."""

    def __init__(self, code: str, message: str, fix: str = "", status: int = 400) -> None:
        self.code, self.message, self.fix, self.status = code, message, fix, status
        super().__init__(message)


def plain(x: Any) -> Any:
    """Any record here as JSON-ready dicts and lists, None kept."""
    return asdict(x)
