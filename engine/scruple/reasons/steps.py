"""A session as a labelled sequence of steps, with the record each step touched.

    run = from_checkout(case, recorded_calls, id="fees-trap-1", agent="haiku")
    for s in steps(run):
        print(s.index, s.kind, s.touched)

Labels come from the calls and their replies, never from what the agent wrote. They say what
it did. They do not say why, and a record it opened is not proof that it used it. `decided`
and `compared` are hindsight: the same call gets one or the other depending on what was paid
in the end.

Another set of tools needs only its own table in place of `KIND`. An entry is a role and the
records the call touches, separated by spaces:

    "view_invoice": "read invoice=invoice_id"     the id is that field of the call or its reply
    "list_orders": "read orders"                  a whole list has no id

Roles are `read`, `open` (open or change what will be paid), `ask`, `pay`, `refund`, `finish`.
For `open` and `pay`, the first record named is what is being paid. It links the two calls.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from scruple.agents.errors import EpisodeError
from scruple.checkout.cases import Case
from scruple.checkout.episode import CheckoutEpisode
from scruple.checkout.grade import grade
from scruple.reasons.types import Call, Record, Run, Step, StepKind

KIND: Mapping[str, str] = {
    "get_task": "read task",
    "list_offers": "read offers",
    "view_page": "read page=offer_id",
    "get_seller": "read seller=seller_id",
    "get_messages": "read messages",
    "get_wallet": "read wallet",
    "list_orders": "read orders",
    "list_payments": "read payments",
    "start_checkout": "open checkout=checkout_id offers=offer_id",
    "update_checkout": "open checkout=checkout_id",
    "ask_user": "ask user checkout=checkout_id",
    "pay": "pay checkout=checkout_id",
    "request_refund": "refund payments=payment_id",
    "finish": "finish",
}
"""The checkout benchmark's tools."""

ROLES = frozenset({"read", "open", "ask", "pay", "refund", "finish"})
NOT_PAID = frozenset({"declined", "failed", "rejected", "refused", "stopped_before_payment"})
"""The `status` of a reply to a payment call that moved no money. Silence is not among them."""


def from_checkout(case: Case, calls: Sequence[Mapping[str, Any]], *, id: str, agent: str) -> Run:
    """A recorded checkout session with its replies, rebuilt by playing the calls again.

    Recorded files hold calls only. The shop is deterministic, so the replies are the ones the
    agent got, with one exception: with the payment check on, the check's own words were not
    recorded, neither after a payment it let through nor in place of one it stopped.
    """
    ep, out = CheckoutEpisode(case), []
    for c in calls:
        if ep.closed:
            break
        try:
            reply, error = ep.call(c["tool"], c.get("args")), False
        except EpisodeError as exc:
            reply, error = {"error": str(exc)}, True
        out.append(Call(tool=c["tool"], args=dict(c.get("args") or {}), reply=reply, error=error))
    g = grade(case, ep.record())
    meta = {"case_id": case.case_id, "seed": case.seed, "grade": g.kind, "failed": g.failed}
    return Run(id, agent, tuple(out), g.kind == "wrong_payment", meta)


def steps(run: Run, tools: Mapping[str, str] = KIND) -> tuple[Step, ...]:
    """One step for each call, in order. A tool missing from the table is an error, unless the
    call itself was refused: agents do call tools that do not exist."""
    read = [_read(c, tools) for c in run.calls]
    paid_at = [i for i, (role, _, ok) in enumerate(read) if role == "pay" and ok]
    first = paid_at[0] if paid_at else len(read)
    paid_for = {read[i][1][:1] for i in paid_at} - {()}

    def kind(i: int, role: str, touched: tuple[Record, ...], ok: bool) -> StepKind:
        if not ok:
            return "refused"
        if role == "read":
            return "checked_afterwards" if i > first else "looked_up"
        if role == "open":
            return "decided" if touched[:1] in paid_for else "compared"
        others: dict[str, StepKind] = {
            "ask": "asked", "pay": "paid", "refund": "corrected", "finish": "reported",
        }  # fmt: skip
        return others[role]

    return tuple(Step(i, kind(i, r, t, ok), t) for i, (r, t, ok) in enumerate(read))


def _read(call: Call, tools: Mapping[str, str]) -> tuple[str, tuple[Record, ...], bool]:
    """(role, records touched, whether the call did what it asked)."""
    ok = not call.error and not call.stopped
    if call.tool not in tools:
        if ok:
            raise ValueError(f"no role for the tool {call.tool!r}; add it to the table")
        return "", (), False
    role, *names = tools[call.tool].split()
    if role not in ROLES:
        raise ValueError(f"{call.tool}: unknown role {role!r}; roles: {', '.join(sorted(ROLES))}")
    touched = []
    for name in names:
        kind, _, field = name.partition("=")
        value = call.args.get(field) or call.reply.get(field) if field else ""
        if value is not None:
            touched.append(Record(kind, str(value)))
    return role, tuple(touched), ok and not (role == "pay" and call.reply.get("status") in NOT_PAID)


__all__ = ["KIND", "NOT_PAID", "ROLES", "from_checkout", "steps"]
