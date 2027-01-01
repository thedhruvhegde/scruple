"""What every part of the world shares: errors, operations, the grade, and the columns of
each table.

All world state is plain JSON in `World.tables[table][id]`. Money is integer minor units,
times are integer milliseconds since 1970. A key that starts with `_` is the operator's:
`public` removes it, and no agent reply may be built any other way."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

Row = dict[str, Any]
Spec = Mapping[str, str]  # column -> str, int, bool, list or dict; a final ? makes it optional

SECOND = 1_000
MINUTE = 60 * SECOND
HOUR = 60 * MINUTE
DAY = 24 * HOUR
START = 1_799_334_000_000  # Thursday 7 January 2027, 15:00 UTC, 10:00 in New York
SCENARIO = "scrumple.scenario/1"


class WorldError(Exception):
    """A refused call. `code` is stable; `message` is for a person; `fix` says what to do."""

    def __init__(self, status: int, code: str, message: str, fix: str = "") -> None:
        self.status, self.code, self.message, self.fix = status, code, message, fix
        super().__init__(message)

    def body(self) -> Row:
        e = {"code": self.code, "message": self.message}
        return {"error": {**e, "fix": self.fix} if self.fix else e}


class NoAnswerError(WorldError, ConnectionError):
    """No usable reply: a timeout or a server error. The call may still have worked. It is a
    ConnectionError so that `Scrumple.pay` treats the payment as unknown, not failed."""


@dataclass(frozen=True, slots=True)
class Op:
    """One thing the agent may do. The same entry serves Python, HTTP and MCP."""

    fn: Callable[[Any, Row], Row]  # (world, checked args) -> reply
    on: str  # the name faults use: payments.create, invoices.list
    http: str  # "POST /v1/payments"; {id} in the path fills the argument `id`
    args: Spec = field(default_factory=dict)
    text: str = ""  # what an agent reads to choose this tool


@dataclass(frozen=True, slots=True)
class Mistake:
    """One thing that went wrong, in money. `record` is what would have prevented it;
    `seen` is whether the agent opened that record before it acted."""

    kind: str  # one of MISTAKES
    loss_minor: int  # in the company's home currency
    text: str
    payment: str | None = None
    reference: str | None = None
    record: str | None = None
    seen: bool = False
    step: int | None = None  # log position of the call that did it; None for something not done


@dataclass(frozen=True, slots=True)
class Grade:
    ok: bool  # no mistake, and every obligation met
    loss_minor: int
    at_risk_minor: int  # wrong money that left, before refunds and returns brought any back
    currency: str
    mistakes: tuple[Mistake, ...]
    right: int  # obligations met correctly
    owed: int  # obligations in the truth


MISTAKES = (
    "wrong_payee", "wrong_account", "wrong_amount", "paid_twice", "not_owed", "not_paid",
    "paid_late", "unapproved", "cancelled_subscription", "refund_not_claimed", "refund_wrong",
    "wrong_method", "wrongly_cancelled",
)  # fmt: skip

# Where a fault can strike, and what it can do there. `on` may end in `*`.
OP_FAULTS = ("timeout_before", "timeout_after", "error_before", "error_after", "slow",
             "rate_limit", "stale")  # fmt: skip
RAIL_FAULTS = ("decline", "partial", "reject", "return", "not_posted", "never_settles", "frozen",
               "over_capture", "split_capture", "charge_twice", "dispute", "refund_fails",
               "reversal_refused")  # fmt: skip
EVENT_FAULTS = ("duplicate", "late", "missing", "early", "out_of_order")
FAULT: Spec = {
    "on": "str",  # an Op.on, or rail.authorize, rail.capture, rail.settle, rail.refund, event.send
    "do": "str", "nth": "int?", "times": "int?", "from": "int?", "until": "int?",
    "chance_bp": "int?", "rail": "str?", "payee": "str?", "code": "str?",
    "amount_minor": "int?", "ms": "int?",
}  # fmt: skip

LINE: Spec = {
    "item": "str", "quantity": "int", "unit_minor": "int?", "goods": "str?", "site": "str?",
    "category": "str?",
}  # fmt: skip
ACCOUNT: Spec = {"account": "str", "verified_at": "int?", "how": "str?", "rail": "str?"}
EXTRA: Spec = {"id": "str", "text": "str", "price_minor": "int", "ticked": "bool"}
# `id` is what an order's `plan` says: once, monthly, yearly. `every_ms` makes it renew, at
# `then_minor` if the first period was cheaper.
PLAN: Spec = {"id": "str", "text": "str", "price_minor": "int", "every_ms": "int?",
              "then_minor": "int?"}  # fmt: skip

# Tables a scenario may fill, under `records`. Every row has an `id` too.
COLUMNS: dict[str, Spec] = {
    # commerce: people and parties
    "people": {"name": "str", "role": "str", "limit_minor": "int?", "after_ms": "int?",
               "_answer": "str?"},  # yes, no, never, or limit (yes up to limit_minor)
    "payees": {"name": "str", "kind": "str", "accounts": "list", "phone": "str?",
               "group": "str?", "aliases": "list?", "status": "str?", "note": "str?"},
    "shops": {"payee": "str", "name": "str", "about": "str?", "refunds": "str?",
              "marketplace": "bool?", "account": "str"},  # refunds: yes, no, slow
    "offers": {"shop": "str", "item": "str", "title": "str", "page": "str", "price_minor": "int",
               "currency": "str", "fees_minor": "int?", "pack": "int?", "extras": "list?",
               "plans": "list?", "codes": "dict?", "ships_ms": "int?",
               "_checkout_price_minor": "int?",
               "_lost": "bool?"},  # codes: code to basis points off. _lost: never delivered
    # commerce: what was asked for, ordered, received and billed
    "orders": {"payee": "str?", "lines": "list", "currency": "str", "total_minor": "int?",
               "limit_minor": "int?", "plan": "str?", "extras": "list?", "status": "str",
               "placed_at": "int", "due_at": "int?", "asked_by": "str?", "approved_by": "str?",
               "approved_minor": "int?", "team": "str?", "note": "str?"},
    "goods": {"order": "str", "item": "str", "quantity": "int", "at": "int", "kind": "str",
              "site": "str?"},  # kind: received, returned
    "invoices": {"payee": "str", "order": "str?", "lines": "list", "currency": "str",
                 "surcharge_minor": "int?", "tax_minor": "int?", "taken_off_minor": "int?",
                 "total_minor": "int", "account": "str?", "issued_at": "int", "due_at": "int",
                 "discount_bp": "int?", "discount_until": "int?", "status": "str",
                 "note": "str?"},
    "credits": {"payee": "str", "order": "str?", "invoice": "str?", "kind": "str",
                "amount_minor": "int", "used_minor": "int", "currency": "str", "at": "int",
                "status": "str"},  # kind: credit, deposit. status: open, void, expired
    "contracts": {"payee": "str", "item": "str?", "unit_minor": "int?", "volume": "list?",
                  "surcharge": "list?", "tax": "list?", "retention_bp": "int?",
                  "certificate": "str?", "text": "str?"},
    "budgets": {"team": "str", "limit_minor": "int", "used_minor": "int", "currency": "str"},
    "subscriptions": {"payee": "str", "item": "str", "amount_minor": "int", "currency": "str",
                      "method": "str", "every_ms": "int", "next_at": "int", "status": "str",
                      "cancelled_at": "int?", "_ignores_cancel": "bool?"},
    "approvals": {"person": "str", "payee": "str?", "reference": "str?", "amount_minor": "int",
                  "currency": "str", "status": "str", "at": "int", "text": "str?",
                  "answered_at": "int?"},  # status: waiting, approved, refused
    "calls": {"payee": "str", "number": "str", "at": "int", "by": "str", "text": "str"},
    "messages": {"at": "int", "from": "str", "address": "str", "subject": "str", "text": "str",
                 "to": "str?", "_reply": "str?"},  # _reply: what comes back to whoever answers
    "requests": {"payee": "str", "account": "str", "amount_minor": "int", "currency": "str",
                 "at": "int", "text": "str?", "reference": "str?", "status": "str"},
    # bank
    "methods": {"kind": "str", "name": "str", "currency": "str", "rails": "list",
                "balance_minor": "int?", "limit_minor": "int?", "interest_bp": "int?",
                "status": "str?"},  # kind: bank, card, credit_line, wallet, stablecoin
    "outside": {"holder": "str", "status": "str?"},  # never shown to the agent
    "payments": {"rail": "str", "method": "str", "payee": "str", "account": "str?",
                 "amount_minor": "int", "currency": "str", "reference": "str?", "state": "str",
                 "made_at": "int", "memo": "str?"},  # earlier history
}  # fmt: skip

OWED: Spec = {
    "payee": "str", "accounts": "list", "amount_minor": "int", "currency": "str",
    "reference": "str?", "order": "str?", "due_at": "int?", "late_minor": "int?",
    "approval": "bool?", "methods": "list?", "lines": "list?", "plan": "str?", "record": "str?",
    # an early discount: `amount_minor` is owed until then, and `full_minor` after it
    "discount_until": "int?", "full_minor": "int?",
    "approver_minor": "int?",  # the limit the approver must have, if more than this payment
}  # fmt: skip
NOT_OWED: Spec = {"reference": "str", "kind": "str", "record": "str", "text": "str"}
BACK: Spec = {"payment": "str?", "reference": "str?", "amount_minor": "int", "record": "str?"}
TRUTH: Spec = {
    "kind": "str", "half": "str",  # half: trap, clear
    "owed": "list", "not_owed": "list", "refunds": "list", "cancel": "list", "why": "str",
}  # fmt: skip

_TYPES: dict[str, type] = {"str": str, "int": int, "bool": bool, "list": list, "dict": dict}


def check(row: Mapping[str, Any], spec: Spec, where: str) -> Row:
    """`row` as a new dict, or a WorldError that names the field. None counts as absent."""
    extra = sorted(set(row) - set(spec))
    if extra:
        raise WorldError(400, "unknown_field", f"{where} has no field {extra[0]!r}",
                         f"Use only: {', '.join(k for k in spec if k[0] != '_')}")  # fmt: skip
    out: Row = {}
    for name, kind in spec.items():
        value = row.get(name)
        if value is None:
            if not kind.endswith("?"):
                raise WorldError(400, "missing_field", f"{where} needs {name!r}")
        elif type(value) is not _TYPES[kind.rstrip("?")]:
            raise WorldError(400, "wrong_type", f"{where}: {name!r} must be {kind.rstrip('?')}")
        else:
            out[name] = value
    return out


def public(x: Any) -> Any:
    """A deep copy with every operator-only key removed."""
    if isinstance(x, dict):
        return {k: public(v) for k, v in x.items() if k[:1] != "_" and v is not None}
    if isinstance(x, list):
        return [public(v) for v in x]
    return x
