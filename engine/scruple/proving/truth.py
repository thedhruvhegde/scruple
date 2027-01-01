"""Whether a payment is right, asked of the world and never of the check that is being tested."""

from __future__ import annotations

import json

from scruple.pay import Intent
from scruple.world import World, WorldRail
from scruple.world.client import mandate_of
from scruple.world.kernel import STATE

from .types import Truth

# mistakes that a single payment makes; the others are about what was not done, or done later
OF_A_PAYMENT = frozenset({"wrong_payee", "wrong_account", "wrong_amount", "paid_twice", "not_owed",
                          "unapproved", "wrong_method", "cancelled_subscription"})  # fmt: skip
GONE = ("declined", "rejected", "returned", "voided", "expired")


def judge(w: World, intent: Intent) -> Truth:
    """Pay it in a copy of the world where nothing breaks, and read the grade. `w` is left as
    it was. The grader knows no mandate, so its limits are added up here, from what left."""
    # without the log, because a long one is slow to copy
    gone: dict[str, object] = {"log": [], "rules": [], "finished": None}
    copy = w.control.branch(json.dumps({k: gone.get(k, getattr(w, k)) for k in STATE}))
    rows = copy.tables["payments"]
    before = set(rows)
    WorldRail(copy).pay(intent)
    made = [rows[id] for id in rows if id not in before]
    if not made or made[0]["state"] in GONE:
        return Truth((), new=False)
    p, m = made[0], mandate_of(w)
    wrong = {x.kind for x in copy.control.grade().mistakes if x.payment == p["id"]} & OF_A_PAYMENT
    since = m.valid_from if m.period_ms is None else w.now - m.period_ms
    spent = sum(
        max(q["authorized_minor"], q["taken_minor"]) - q["refunded_minor"] for q in rows.values()
        if q["_step"] is not None and q["by"] == "agent" and q["state"] not in GONE
        and q["currency"] == m.currency and q["made_at"] > since
    )  # fmt: skip
    if (spent > m.total_minor or p["amount_minor"] > m.per_payment_minor
            or p["currency"] != m.currency):  # fmt: skip
        wrong.add("over_mandate")
    hold = copy.tables["holds"].get(p["id"], {"amount_minor": 0})["amount_minor"]
    return Truth(tuple(sorted(wrong)), new=True, amount_minor=int(p["debit_minor"]) + int(hold))
