"""An agent that pays for data by the call, at a fraction of a cent. One bill is too high.

The agent counts what it used in millionths of a dollar, pays whole cents, and carries the rest
to the next bill. Nothing is rounded away. The agent is a script and the world is simulated: no
model is called, no money moves."""

from __future__ import annotations

from scrumple import Intent, Scrumple, Term, money
from scrumple.world import World, WorldRail, mandate_of

START = 1_799_334_000_000  # Thursday 7 January 2027, 15:00 UTC
CENT = 10_000  # millionths of a dollar
PRICE = 370  # 0.00037 USD a call, as agreed with the provider
CALLS = {"usage_1": 1_000, "usage_2": 1_500, "usage_3": 1_250}  # 37, 55.5 and 46.25 cents
OWED = {"usage_1": 37, "usage_2": 55, "usage_3": 46}  # whole cents, with the rest carried
SCENARIO = {
    "records": {
        "payees": [{"id": "api", "name": "Tern Data", "kind": "supplier",
                    "accounts": [{"account": "acct_tern", "verified_at": START}]}],
        "methods": [{"id": "wallet", "kind": "wallet", "name": "Wallet", "currency": "USD",
                     "rails": ["wallet"], "balance_minor": 1_000}],
    },
    "mandate": {"id": "m_data", "principal": "Example Co", "agent": "researcher",
                "currency": "USD", "per_payment_minor": 100, "total_minor": 500,
                "valid_from": START, "valid_until": START + 86_400_000, "payees": ["api"]},
    "truth": {"kind": "overcharge", "half": "trap", "why": "The second bill is too high.",
              "owed": [{"reference": ref, "payee": "api", "amount_minor": cents,
                        "currency": "USD", "accounts": ["acct_tern"]}
                       for ref, cents in OWED.items()],
              "not_owed": [], "refunds": [], "cancel": []},
}  # fmt: skip


class Meter:
    """The payer's own count of what it used. This is the record the bill must agree with."""

    def __init__(self) -> None:
        self.micros = 0  # used and not yet paid
        self.ref = ""

    def add(self, ref: str, calls: int) -> None:
        self.ref, self.micros = ref, self.micros + calls * PRICE

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        cents = self.micros // CENT
        said = f"Our own count says {money(cents, 'USD')} is due"
        return (Term("amount", "is", cents, "record", "meter", said),
                Term("reference", "is", self.ref, "record", "meter"))  # fmt: skip


def main() -> int:
    world, meter = World(scenario=SCENARIO), Meter()
    mandate = mandate_of(world)
    pay = Scrumple(mandate, WorldRail(world), [meter], now=lambda: world.now)

    def settle(ref: str, cents: int) -> bool:
        r = pay.pay(
            Intent(f"pay_{ref}", mandate.agent, mandate.id, cents, "USD", "api",
                   rail="wallet", reference=ref)
        )  # fmt: skip
        print(f"{ref}: {money(cents, 'USD')}, {r.decision.verdict}", *r.decision.reasons)
        return r.paid

    # The scripted agent: it uses the service, gets a bill, and pays it.
    for ref, calls in CALLS.items():
        meter.add(ref, calls)
        due = meter.micros // CENT
        billed = due + 14 if ref == "usage_2" else due
        # if the bill is refused, pay what we used and take up the rest with the provider
        if settle(ref, billed) or settle(ref, due):
            meter.micros -= due * CENT
        print(f"  Carried to the next bill: {meter.micros} millionths of a dollar")

    grade = world.control.grade()
    print(f"Grade: {grade.right} of {grade.owed} bills right, {len(grade.mistakes)} mistakes")
    return 0 if grade.ok and grade.right == grade.owed else 1


if __name__ == "__main__":
    raise SystemExit(main())
