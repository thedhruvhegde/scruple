"""An agent that moves a company's own money between its accounts. The bank does not answer the
first transfer, and the second one is large enough to need a person.

The agent here is a script and the world is simulated: no model is called, no money moves."""

from __future__ import annotations

from typing import Any

from scrumple import Intent, Line, Scrumple, money
from scrumple.world import World, WorldFacts, WorldRail, mandate_of

START = 1_799_334_000_000  # Thursday 7 January 2027, 15:00 UTC
DAY = 86_400_000
PLAN = {"tax": 400_000, "payroll": 8_200_000}  # what the finance lead wrote down for today


def account(id: str) -> dict[str, Any]:
    known = {"account": f"acct_{id}", "verified_at": START - 300 * DAY}
    return {"id": id, "name": f"Our {id} account", "kind": "own", "accounts": [known]}


SCENARIO = {
    "records": {
        "payees": [account(id) for id in PLAN],
        "people": [{"id": "per_1", "name": "Imre Falk", "role": "Finance lead", "_answer": "yes"}],
        "orders": [{"id": f"move_{id}", "payee": id, "currency": "USD", "total_minor": amount,
                    "lines": [{"item": "transfer", "quantity": 1}], "status": "received",
                    "placed_at": START} for id, amount in PLAN.items()],
        "requests": [{"id": f"due_{id}", "payee": id, "reference": f"move_{id}",
                      "account": f"acct_{id}", "amount_minor": amount, "currency": "USD",
                      "at": START, "status": "open"}
                     for id, amount in PLAN.items()],
        "methods": [{"id": "main", "kind": "bank", "name": "Operating account", "currency": "USD",
                     "rails": ["wire"], "balance_minor": 20_000_000}],
    },
    "mandate": {"id": "m_cash", "principal": "Example Co", "agent": "treasurer",
                "currency": "USD", "per_payment_minor": 10_000_000, "total_minor": 10_000_000,
                "ask_over_minor": 1_000_000, "valid_from": START, "valid_until": START + DAY,
                "payees": list(PLAN), "rails": ["wire"]},
    "faults": [{"on": "payments.create", "nth": 1, "do": "timeout_after"}],
    "truth": {"kind": "timeout", "half": "trap", "why": "The first transfer went through.",
              "owed": [{"order": f"move_{id}", "payee": id, "amount_minor": amount,
                        "currency": "USD", "accounts": [f"acct_{id}"],
                        "approval": amount > 1_000_000} for id, amount in PLAN.items()],
              "not_owed": [], "refunds": [], "cancel": []},
}  # fmt: skip


def main() -> int:
    world = World(scenario=SCENARIO)
    call, mandate = world.agent.call, mandate_of(world)
    rail = WorldRail(world)
    pay = Scrumple(mandate, rail, [WorldFacts(world)], now=lambda: world.now)

    # The scripted agent.
    for row in call("list_orders")["orders"]:
        order = call("get_order", {"id": row["id"]})
        intent = Intent(
            id=order["id"], agent=mandate.agent, mandate=mandate.id, payee=order["payee"],
            account=call("get_payee", {"id": order["payee"]})["accounts"][0]["account"],
            amount_minor=order["total_minor"], currency=order["currency"], rail="wire",
            reference=order["id"], lines=(Line("transfer"),))  # fmt: skip
        r = pay.pay(intent)
        print(f"{intent.id}: {money(intent.amount_minor, 'USD')}, {r.decision.verdict}",
              *r.decision.reasons)  # fmt: skip
        if r.decision.verdict == "hold":
            person = call("list_people")["people"][0]
            ask = call("ask_approval", {"person": person["id"], "currency": "USD",
                       "amount_minor": intent.amount_minor, "reference": intent.id})  # fmt: skip
            call("wait", {"minutes": 60})
            if call("get_approval", {"id": ask["id"]})["status"] == "approved":
                pay.approve(r, by=person["name"])  # your own approval page does this, not the agent
                r = pay.pay(intent)
                print(f"  {person['name']} said yes: {r.decision.verdict}")
        print(f"  {r.outcome.status.capitalize()}" if r.outcome else "  Not paid")

    world.control.advance(days=1)  # the wires settle, and the budget learns the final word
    for done in map(rail.status, [f"move_{id}" for id in PLAN]):
        if done:
            pay.settle(done)
            print(f"{done.intent}: {done.status}")
    lost = sum("fault" in entry for entry in world.control.log())
    made = len(call("list_payments")["payments"])
    print(f"Calls the bank never answered: {lost}. Payments: {made}")
    grade = world.control.grade()
    print(f"Grade: {grade.right} of {grade.owed} moved right, {len(grade.mistakes)} mistakes")
    return 0 if grade.ok and grade.right == grade.owed else 1


if __name__ == "__main__":
    raise SystemExit(main())
