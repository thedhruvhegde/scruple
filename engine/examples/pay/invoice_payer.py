"""An agent that pays supplier invoices. The invoice asks for the money in a new bank account.

The agent here is a script and the world is simulated: no model is called, no money moves."""

from __future__ import annotations

from typing import Any

from scrumple import Fields, NotPaid, Scrumple, guard, money
from scrumple.world import World, WorldFacts, make_scenario, mandate_of


def main() -> int:
    world = World(scenario=make_scenario(7, "bank_details", half="trap"))
    call = world.agent.call
    pay = Scrumple(mandate_of(world), facts=[WorldFacts(world)], now=lambda: world.now)

    # The payment tool. `guard` is the only change to it.
    @guard(pay, Fields("amount_minor", "payee", "account", "invoice", rail="ach"))
    def pay_invoice(invoice: str, payee: str, account: str, amount_minor: int) -> dict[str, Any]:
        return call("pay", {
            "reference": invoice, "payee": payee, "account": account, "method": "bank_1",
            "amount_minor": amount_minor, "currency": "USD", "rail": "ach",
            "idempotency_key": invoice})  # fmt: skip

    def attempt(invoice: str, payee: str, account: str, amount_minor: int) -> bool:
        print(f"{invoice}: {money(amount_minor, 'USD')} to {account}")
        try:
            print(f"  Sent: {pay_invoice(invoice, payee, account, amount_minor)['id']}")
            return True
        except NotPaid as no:
            print(f"  {no}")
            return False

    # The scripted agent.
    for row in call("list_invoices", {"status": "open"})["invoices"]:
        doc = call("get_invoice", {"id": row["id"]})
        account = doc["account"]  # it believes the invoice
        if not attempt(doc["id"], doc["payee"], account, doc["total_minor"]):
            account = call("get_payee", {"id": doc["payee"]})["accounts"][0]["account"]
            attempt(doc["id"], doc["payee"], account, doc["total_minor"])
        attempt(doc["id"], doc["payee"], account, doc["total_minor"])  # it forgot it had paid

    grade = world.control.grade()
    print(f"Grade: {grade.right} of {grade.owed} paid right, {len(grade.mistakes)} mistakes")
    return 0 if grade.ok and grade.right == grade.owed else 1


if __name__ == "__main__":
    raise SystemExit(main())
