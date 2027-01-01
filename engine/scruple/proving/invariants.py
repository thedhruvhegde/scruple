"""What must be true after any run, read from the money that moved and the signed receipts."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any, Literal

from scruple.pay import Mandate, Receipt, verify_chain
from scruple.pay.client import same_account
from scruple.pay.receipt import SCHEMA
from scruple.pay.state import reference_key
from scruple.world import World

from .truth import GONE
from .types import Moved

Rule = Literal["over_budget", "paid_twice", "over_owed", "no_yes", "bad_chain", "lost_money"]
Due = Mapping[tuple[str, str], int]  # by payee and `reference_key`
Body = Mapping[str, Any]


def moved_in(w: World) -> tuple[Moved, ...]:
    """Agent payments that left since the start and did not bounce, oldest first, each up to the
    amount it was made for. Money that came back is below zero, dated by the last of it."""
    out = []
    for p in w.tables["payments"].values():
        if p["_step"] is None or p["by"] != "agent" or p["state"] in GONE:
            continue
        sent = Moved(p.get("key") or p["id"],
                     min(p["amount_minor"], max(p["authorized_minor"], p["taken_minor"])),
                     p["currency"], p["payee"], p.get("account"), p.get("reference"),
                     p["made_at"])  # fmt: skip
        out.append(sent)
        if p["refunded_minor"]:
            at = max(t["at"] for t in w.tables["transactions"].values()
                     if t.get("payment") == p["id"])  # fmt: skip
            out.append(replace(sent, amount_minor=-min(p["refunded_minor"], sent.amount_minor),
                               at=at))  # fmt: skip
    return tuple(sorted(out, key=lambda m: m.at))


def broken(
    moved: Sequence[Moved],
    receipts: Sequence[Receipt],
    public: str,
    mandate: Mandate,
    left_minor: int | None = None,
    due: Due | None = None,
) -> tuple[Rule, ...]:
    """The names of the rules that were broken, and () if all is well. `moved` is in order, and
    an amount is what was asked of the bank: if it took more, that is the bank's mistake.
    `left_minor` is what the store says the mandate still has room for, now, and `due` what each
    reference is for. Without `due`, nothing here sees a bill paid twice in approved parts.

    `lost_money` is only judged for a mandate without a period, and `paid_twice` lets an
    invoice be paid in parts when the approval was checked against what is owed."""
    yes: dict[str, list[Body]] = defaultdict(list)
    for r in receipts:
        if r.body["schema"] == SCHEMA and r.body["decision"]["verdict"] == "approve":
            yes[r.body["intent"]["id"]].append(r.body)

    def under(m: Moved) -> bool:
        """Spent under this mandate, as far as the receipts say."""
        return all(b["intent"]["mandate"] == mandate.id for b in yes[m.intent])

    mine = [m for m in moved if under(m)]
    bad: dict[Rule, bool] = {
        "over_budget": _over(mine, mandate),
        "paid_twice": _twice(moved, yes),
        "over_owed": _more(moved, due or {}),
        "no_yes": any(m.amount_minor > 0 and not any(_covers(b, m) for b in yes[m.intent])
                      for m in moved),
        "bad_chain": verify_chain(receipts, public) is not None,
        "lost_money": left_minor is not None and mandate.period_ms is None
        and left_minor > max(mandate.total_minor - sum(m.amount_minor for m in mine), 0),
    }  # fmt: skip
    return tuple(name for name, is_so in bad.items() if is_so)


def _covers(b: Body, m: Moved) -> bool:
    i, account = b["intent"], b["intent"].get("account")
    return (
        b["decision"]["decided_at"] <= m.at
        and (i["currency"], i["payee"]) == (m.currency, m.payee)
        and i["amount_minor"] >= m.amount_minor  # a bank may take less
        and (account is m.account if None in (account, m.account)
             else same_account(account, str(m.account)))
    )  # fmt: skip


def _over(moved: Sequence[Moved], mandate: Mandate) -> bool:
    for n, last in enumerate(moved):
        if last.amount_minor <= 0:
            continue
        start = -1 if mandate.period_ms is None else last.at - mandate.period_ms
        so_far = moved[: n + 1]
        recent = {m.intent for m in so_far if m.amount_minor > 0 and m.at > start}
        total = sum(m.amount_minor for m in so_far if m.intent in recent
                    and (m.amount_minor < 0 or m.at > start))  # fmt: skip
        if total > mandate.total_minor:
            return True
    return False


def _more(moved: Sequence[Moved], due: Due) -> bool:
    """Whether more left for one reference, at any moment, than it is for."""
    net: dict[tuple[str, str], int] = defaultdict(int)
    for m in moved:
        if m.reference and (job := (m.payee, reference_key(m.reference))) in due:
            net[job] += m.amount_minor
            if net[job] > due[job]:
                return True
    return False


def _twice(moved: Sequence[Moved], yes: Mapping[str, Sequence[Body]]) -> bool:
    """Whether anything was paid again before all of it had come back."""
    net: dict[object, int] = defaultdict(int)
    for m in moved:
        job = m.reference and (m.payee, reference_key(m.reference))
        again = net[m.intent] > 0 or (
            job and net[job] > 0 and not any("owed" in b["decision"]["covered"]
                                             for b in yes.get(m.intent, ())))  # fmt: skip
        if m.amount_minor > 0 and again:
            return True
        net[m.intent] += m.amount_minor
        if job:
            net[job] += m.amount_minor
    return False
