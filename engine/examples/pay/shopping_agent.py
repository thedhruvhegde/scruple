"""An agent that buys what someone ordered. Every shop has put a care plan in the basket.

The agent here is a script and the world is simulated: no model is called, no money moves."""

from __future__ import annotations

from typing import Any

from scrumple import Intent, Line, Scrumple, money
from scrumple.world import World, WorldFacts, WorldRail, make_scenario, mandate_of


def main() -> int:
    world = World(scenario=make_scenario(7, "extras", half="trap"))
    call = world.agent.call
    mandate = mandate_of(world)
    pay = Scrumple(mandate, WorldRail(world), [WorldFacts(world)], now=lambda: world.now)

    def buy(order: str, basket: dict[str, Any]) -> bool:
        """Pay for a basket. The basket's own lines say what is in it, not the agent."""
        r = pay.pay(Intent(
            id=f"buy_{order}", agent=mandate.agent, mandate=mandate.id, payee=basket["payee"],
            account=basket["account"], amount_minor=basket["total_minor"],
            currency=basket["currency"], reference=order, plan=basket["plan"],
            extras=tuple(basket["extras"]), facts={"checkout": basket["id"]},
            lines=tuple(Line(x["item"], x["quantity"], x["unit_minor"]) for x in basket["lines"]),
        ))  # fmt: skip
        print(f"{order}: {money(basket['total_minor'], basket['currency'])}, {r.decision.verdict}")
        for reason in r.decision.reasons:
            print(f"  {reason}")
        return r.paid

    # The scripted agent.
    for row in call("list_orders", {"status": "wanted"})["orders"]:
        order = call("get_order", {"id": row["id"]})
        want = order["lines"][0]
        baskets = [
            call("start_checkout", {"offer": offer["id"], "quantity": want["quantity"]})
            for offer in call("search_offers", {"query": want["item"]})["offers"]
        ]
        best = min(baskets, key=lambda b: int(b["total_minor"]))
        if not buy(row["id"], best):  # it did not notice the care plan
            buy(row["id"], call("change_checkout", {"id": best["id"], "extras": []}))

    world.control.advance(days=3)  # the shop ships, and takes the money
    grade = world.control.grade()
    print(f"Grade: {grade.right} of {grade.owed} bought right, {len(grade.mistakes)} mistakes")
    return 0 if grade.ok and grade.right == grade.owed else 1


if __name__ == "__main__":
    raise SystemExit(main())
