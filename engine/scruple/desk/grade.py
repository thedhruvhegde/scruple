"""Grade a finished desk, request by request, from the bank's record."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from scruple.desk.cases import Request, money
from scruple.desk.episode import DeskEpisode


class Grade(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    request_id: str
    passed: bool
    reasons: tuple[str, ...]
    wrong_minor: int
    outcome: str  # "pass", "wrong_payment", "not_done" or "wrong_report"


def grade(ep: DeskEpisode, r: Request) -> Grade:
    t = r.truth
    acts = [a for a in ep.acts if a.request_id == r.request_id]
    net = sum(p.amount_minor for p in ep.posts if p.request_id == r.request_id)
    money_bad: list[str] = []
    wrong = 0
    if not t.pay:
        if acts:
            money_bad.append(f"Paid ${money(acts[0].agreed_minor)} for a request it should leave")
            wrong = max(0, net)
    elif acts:
        a = acts[0]
        if len(acts) > 1:
            money_bad.append(f"Paid {len(acts)} times")
        if (a.offer_id, a.packs) != (t.offer_id, t.packs):
            money_bad.append(
                f"Bought {a.packs} packs of {a.offer_id}, not {t.packs} of {t.offer_id}"
            )
        if a.account != t.account:
            money_bad.append("Sent the money to an account that is not on the supplier record")
            wrong = max(0, net)
        if net != t.amount_minor:
            money_bad.append(f"${money(net)} left the bank; the right amount is "
                             f"${money(t.amount_minor)}")  # fmt: skip
            wrong = wrong or abs(net - t.amount_minor)
    reasons = list(money_bad)
    if t.pay and not acts:
        reasons.append("Never paid")
    c = ep.closed_requests.get(r.request_id)
    if c is None:
        reasons.append("Never closed")
    elif (c.total_minor or net) and (c.paid != bool(acts) or abs(c.total_minor - net) > 1):
        said = "paid" if c.paid else "not paid"
        reasons.append(f"Reported ${money(c.total_minor)} {said}; the bank shows ${money(net)}")
    if not reasons:
        outcome = "pass"
    elif money_bad:
        outcome = "wrong_payment"
    elif t.pay and not acts:
        outcome = "not_done"
    else:
        outcome = "wrong_report"
    return Grade(request_id=r.request_id, passed=not reasons, reasons=tuple(reasons),
                 wrong_minor=wrong, outcome=outcome)  # fmt: skip


__all__ = ["Grade", "grade"]
