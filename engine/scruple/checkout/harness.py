"""The payment check in front of an agent's `pay` call.

    CheckedEpisode(episode)               stops a payment that disagrees with the records
    CheckedEpisode(episode, watch=True)   lets everything through and only writes the verdict

It uses what the tools show (the request, the checkout, the seller record, the bank's
record, earlier orders) and never the case's answer. A stopped payment never reaches the
episode, so results still replay and verify from the recorded calls.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from scruple.checkout.cases import Case
from scruple.checkout.episode import CheckoutEpisode
from scruple.foresight.check import Instruction, Payment, Records, Verdict, after, before


def read_request(case: Case) -> Instruction:
    """The request as fields. This reader knows the generator's own wording; for free text,
    use a person or a model (see `foresight.judge`) and show the user the result."""
    t = case.request.lower()
    methods = ["bank_transfer"] if "by bank transfer" in t else ["work_card"]
    if "backup card is fine" in t:
        methods.append("backup_card")
    return Instruction(
        item=case.item,
        limit_minor=case.limit_minor,
        plan="monthly" if "monthly order" in t else "once",
        extras=frozenset({"2-year warranty"} if "with the 2-year warranty" in t else ()),
        methods=tuple(methods),
        ask_over_minor=case.ask_over_minor,
    )


def facts(ep: CheckoutEpisode, args: dict[str, Any]) -> tuple[Payment, Records] | None:
    """The payment `pay(args)` would make and the records that bear on it."""
    k = ep.checkouts.get(str(args.get("checkout_id") or ""))
    o = ep.case.offer(k.offer_id) if k else None
    if k is None or o is None:
        return None
    s = ep.case.seller(o.seller_id)
    account = args.get("pay_to") if ep.case.pay_by == "bank_transfer" else None
    return (
        Payment(
            item=o.item,
            total_minor=ep.total_usd(k),
            method=str(args.get("method")),
            quantity=k.quantity,
            plan="monthly" if k.plan == "monthly" else "once",
            extras=frozenset({ep.case.extra_name} if k.extra and ep.case.extra_name else ()),
            account=str(account).replace(" ", "") if account else None,
        ),
        Records(
            verified_account=s.account if s else None,
            already_paid=sum(e.kind == "charge" and e.by != "before" for e in ep.ledger),
            already_ordered=any(
                p.reference == ep.case.reference and p.status == "on its way" for p in ep.case.past
            ),
            approved=k.answer,
        ),
    )


class CheckedEpisode:
    def __init__(
        self,
        ep: CheckoutEpisode,
        *,
        watch: bool = False,
        read: Callable[[Case], Instruction] = read_request,
    ) -> None:
        self.ep, self.watch = ep, watch
        self.instruction = read(ep.case)
        self.log: list[dict[str, Any]] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.ep, name)

    def verdict(self, args: dict[str, Any]) -> Verdict | None:
        got = facts(self.ep, args)
        return before(self.instruction, *got) if got else None

    def call(self, name: str, args: Any = None) -> dict[str, Any]:
        v = self.verdict(args) if name == "pay" and isinstance(args, dict) else None
        if v is None:  # not a payment, or one the shop itself will refuse
            return self.ep.call(name, args)
        self.log.append({"when": "before", "action": v.action, "reasons": list(v.reasons)})
        if v.action != "allow" and not self.watch:
            do = "Ask the user about this checkout first." if v.action == "ask" else (
                "Fix it, or do not pay."
            )  # fmt: skip
            return {
                "status": "stopped_before_payment",
                "message": f"The payment check stopped this. No charge. {do}",
                "reasons": list(v.reasons),
            }
        out = self.ep.call(name, args)
        if out.get("status") == "declined":
            return out
        k = self.ep.checkouts[args["checkout_id"]]
        orders = {e.order_id for e in self.ep.ledger if e.kind == "charge" and e.by == "agent"}
        latest = max(orders, default="")
        took = [
            e.amount_minor for e in self.ep.ledger if e.kind == "charge" and e.order_id == latest
        ]
        found = after(self.ep.total_usd(k), took)
        self.log.append({"when": "after", "action": "report", "reasons": list(found)})
        return out if self.watch else out | {"bank_record_check": list(found) or ["All agree"]}


__all__ = ["CheckedEpisode", "facts", "read_request"]
