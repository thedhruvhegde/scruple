"""One invoice paid twice, from decision to what a guarantee would have paid.

    python -m scruple.cover.example

Two agents of one company each check their own payments, but do not share a store. One pays
invoice INV-1042 by bank transfer. Six days later the other pays it again by card. Everything
here is made up, and the bank is a list in memory."""

from __future__ import annotations

from dataclasses import dataclass, field

from scruple.pay import Intent, Mandate, Outcome, Scrumple, Signer, Term
from scruple.pay.decide import money
from scruple.pay.model import BankEntry

from .ledger import Claim, Entry, ShadowLedger
from .model import quote
from .types import DAY_MS, SCALE

START = 1_798_800_000_000  # 1 January 2027, 10:40 UTC
CUSTOMER, VERSION = "northwind", "buyer-agent@4"


class Records:
    """The company's own supplier list and orders."""

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        said: dict[str, int | str] = {
            "payee": "acme-paper", "amount": 64_000, "account": "acct-acme-7731"}  # fmt: skip
        if intent.account is None:  # a card pays a shop, not an account
            del said["account"]
        return tuple(Term(k, "is", v, "record", "order PO-77") for k, v in said.items())


@dataclass
class Bank:
    """A rail that always works, and the statement it leaves behind."""

    now: int = START
    name: str = "example"
    statement: list[BankEntry] = field(default_factory=list)
    done: dict[str, Outcome] = field(default_factory=dict)

    def pay(self, intent: Intent) -> Outcome:
        ref = f"{intent.rail}-{len(self.statement) + 1}"
        self.statement.append(BankEntry(
            ref, intent.amount_minor, intent.currency, self.now, intent.account, intent.id, ref,
            intent.reference, intent.payee,
        ))  # fmt: skip
        o = Outcome(intent.id, "succeeded", intent.amount_minor, intent.currency, intent.account,
                    ref, at=self.now)  # fmt: skip
        self.done[intent.id] = o
        return o

    def status(self, intent_id: str) -> Outcome | None:
        return self.done.get(intent_id)

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        raise NotImplementedError("nothing is refunded in this example")


def checker(agent: str, bank: Bank, signer: Signer) -> Scrumple:
    mandate = Mandate(f"m-{agent}", CUSTOMER, agent, "USD", 100_000, 500_000, START,
                      START + 365 * DAY_MS)  # fmt: skip
    return Scrumple(mandate, bank, [Records()], signer=signer, tenant=CUSTOMER,
                    now=lambda: bank.now)  # fmt: skip


def run() -> tuple[ShadowLedger, list[Entry], list[Claim]]:
    bank, signer, ledger = Bank(), Signer.from_seed(b"example"), ShadowLedger()
    entries, receipts = [], []
    for agent, rail, account in (("ops", "ach", "acct-acme-7731"), ("office", "card", None)):
        pay = checker(agent, bank, signer)
        intent = Intent(f"{agent}-INV-1042", agent, pay.mandate.id, 64_000, "USD", "acme-paper",
                        account=account, rail=rail, reference="INV-1042")  # fmt: skip
        done = pay.pay(intent)
        assert done.outcome is not None
        at = done.decision.decided_at
        q = quote(done.decision, intent, ledger.view(CUSTOMER, VERSION, pay.mode, at), at)
        entries.append(ledger.record(q, done.outcome))
        receipts.append(done.receipt)
        bank.now += 6 * DAY_MS
    claims = [
        ledger.claim(entries[1].quote.id, "duplicate", discovered_at=bank.now,
                     reported_at=bank.now, receipt=receipts[1], public=signer.public, bank=shown)
        for shown in ((), bank.statement)
    ]  # fmt: skip
    return ledger, entries, claims


def main() -> None:
    ledger, entries, claims = run()
    print(entries[0].notice)
    for e in entries:
        q = e.quote
        assert q.price is not None
        price = f"{q.price.total / 10**SCALE:.1f} cents"
        print(f"\n{q.intent}: {money(q.amount_minor, q.currency)}, covered: {e.covered}")
        print(f"  price {price}, at most {money(q.limit_minor, q.currency)} paid on a loss")
        print(f"  based on {q.live_payments} clean live payments and the prior")
    for title, c in zip(("Claim without a bank statement", "With it"), claims, strict=True):
        print(f"\n{title}: {c.decision}, {money(c.would_pay_minor, 'USD')}")
        for k in c.checks:
            print(f"  {k.result:8}{k.text}")
    now = claims[-1].reported_at
    r = ledger.reserve(now)
    print(f"\nReserve for losses not yet reported: {money(r.unreported_minor, 'USD')}")
    again = ShadowLedger.replay(ledger.events)
    print(f"Replaying {len(ledger.events)} events gives the same ledger:",
          again.events == ledger.events and again.reserve(now) == r)  # fmt: skip


if __name__ == "__main__":
    main()
