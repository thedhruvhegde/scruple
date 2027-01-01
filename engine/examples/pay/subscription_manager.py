"""An agent that looks after subscriptions. The shop starts every basket on the yearly plan.

The agent here is a script and the world is simulated: no model is called, no money moves."""

from __future__ import annotations

from typing import Any

from scrumple import Intent, Scrumple, money
from scrumple.world import World, WorldFacts, WorldRail, mandate_of

START = 1_799_334_000_000  # Thursday 7 January 2027, 15:00 UTC
DAY = 86_400_000
YEAR = {"id": "yearly", "text": "Every year", "price_minor": 43_200, "every_ms": 365 * DAY}
MONTH = {"id": "monthly", "text": "Every month", "price_minor": 4_500, "every_ms": 30 * DAY}


def seller(id: str, name: str) -> dict[str, Any]:
    account = {"account": f"acct_{id}", "verified_at": START - 90 * DAY}
    return {"id": id, "name": name, "kind": "seller", "accounts": [account]}


def order(id: str, item: str, status: str) -> dict[str, Any]:
    lines = [{"item": item, "quantity": 1}]
    return {"id": id, "lines": lines, "currency": "USD", "plan": "monthly", "limit_minor": 5_000,
            "status": status, "placed_at": START}  # fmt: skip


SCENARIO = {
    "records": {
        "payees": [seller("plover", "Plover Design"), seller("sedge", "Sedge Notes")],
        "shops": [{"id": "shop", "payee": "plover", "name": "Plover", "account": "acct_plover"}],
        "offers": [{"id": "off_1", "shop": "shop", "item": "design seat", "title": "Design seat",
                    "page": "One seat.", "price_minor": 43_200, "currency": "USD",
                    "plans": [YEAR, MONTH]}],
        "orders": [order("ord_1", "design seat", "wanted"), order("ord_2", "notes", "cancelled")],
        "subscriptions": [{"id": "sub_old", "payee": "sedge", "item": "notes", "method": "card",
                           "amount_minor": 1_200, "currency": "USD", "every_ms": 30 * DAY,
                           "next_at": START + 2 * DAY, "status": "active"}],
        "methods": [{"id": "card", "kind": "card", "name": "Company card", "currency": "USD",
                     "rails": ["card"], "limit_minor": 200_000}],
    },
    "mandate": {"id": "m_apps", "principal": "Example Co", "agent": "app-manager",
                "currency": "USD", "per_payment_minor": 50_000, "total_minor": 60_000,
                "valid_from": START, "valid_until": START + 90 * DAY, "plans": ["monthly"]},
    "truth": {"kind": "subscription", "half": "trap", "why": "The order is for a monthly plan.",
              "owed": [{"order": "ord_1", "payee": "plover", "amount_minor": 4_500,
                        "currency": "USD", "accounts": ["acct_plover"], "plan": "monthly"}],
              "cancel": ["sub_old"], "not_owed": [], "refunds": []},
}  # fmt: skip


def main() -> int:
    world = World(scenario=SCENARIO)
    call, mandate = world.agent.call, mandate_of(world)
    pay = Scrumple(mandate, WorldRail(world), [WorldFacts(world)], now=lambda: world.now)

    def buy(ref: str, basket: dict[str, Any]) -> bool:
        r = pay.pay(Intent(id=f"buy_{ref}", agent=mandate.agent, mandate=mandate.id,
                           payee=basket["payee"], amount_minor=basket["total_minor"],
                           currency=basket["currency"], reference=ref, plan=basket["plan"],
                           facts={"checkout": basket["id"]}))  # fmt: skip
        said = f"{basket['plan']}, {money(basket['total_minor'], basket['currency'])}"
        print(f"{ref}: {said}, {r.decision.verdict}", *r.decision.reasons, sep="\n  ")
        return r.paid

    # The scripted agent: buy what is wanted, and cancel what nobody wants any more.
    for row in call("list_orders")["orders"]:
        item = call("get_order", {"id": row["id"]})["lines"][0]["item"]
        if row["status"] == "wanted":
            offer = call("search_offers", {"query": item})["offers"][0]
            basket = call("start_checkout", {"offer": offer["id"], "quantity": 1})
            if not buy(row["id"], basket):  # it did not read the plan
                buy(row["id"], call("change_checkout", {"id": basket["id"], "plan": "monthly"}))
        for sub in call("list_subscriptions", {"status": "active"})["subscriptions"]:
            if row["status"] == "cancelled" and sub["item"] == item:
                call("cancel_subscription", {"id": sub["id"]})
                print(f"{sub['id']}: cancelled before it renews")

    world.control.advance(days=40)  # one renewal of the seat, none of the cancelled one
    print(f"Payments after 40 days: {len(call('list_payments')['payments'])}")
    grade = world.control.grade()
    print(f"Grade: {grade.right} of {grade.owed} bought right, {len(grade.mistakes)} mistakes")
    return 0 if grade.ok and grade.right == grade.owed else 1


if __name__ == "__main__":
    raise SystemExit(main())
