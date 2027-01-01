# The core: one check before an agent pays

An agent's payment can be signed, within its limit, and still wrong: wrong supplier, wrong account, already paid. The core asks one question before money moves. **Does each fact about this payment agree with whoever has the right to decide it?**

An invoice can claim a new bank account. Only your own verified record can set it.

The code is `engine/scruple/pay`. It needs Python 3.11, and `cryptography` is its only dependency. The examples below run in order, as one script.

## Your records, a limit and a rail

Amounts are whole numbers of the smallest unit, so `80_000` is 800.00 USD. Times are milliseconds since 1970.

```python
import time
from scruple.pay import (Account, Book, Goods, Intent, Invoice, Line, Mandate,
                         Order, Outcome, Payee, Scrumple)

DAY = 86_400_000
now = time.time_ns() // 1_000_000
chairs = (Line("chair", 10, 8_000),)

book = Book(
    payees=[Payee("nordic", "Nordic Chairs",
                  (Account("US00111122223333", verified_at=now - 90 * DAY, how="known_contact"),))],
    orders=[Order("PO-1", "nordic", "USD", chairs),
            Order("PO-2", "nordic", "USD", (Line("lamp", 4, 7_500),))],
    goods=[Goods("GR-1", "PO-1", chairs)],
    invoices=[Invoice("INV-7", "nordic", "USD", 80_000, chairs, order="PO-1")],
)
mandate = Mandate("m1", principal="acme", agent="buyer", currency="USD",
                  per_payment_minor=100_000, total_minor=150_000,
                  valid_from=now - DAY, valid_until=now + 30 * DAY)
```

A rail is anything that moves money. Three methods connect yours. This one is a pretend bank.

```python
class PretendBank:
    name = "pretend"

    def __init__(self):
        self.done = {}

    def pay(self, intent):  # must be safe to call twice with one intent.id
        o = Outcome(intent.id, "succeeded", intent.amount_minor, intent.currency, intent.account)
        return self.done.setdefault(intent.id, o)

    def status(self, intent_id):  # None only if the rail is sure it has no such payment
        return self.done.get(intent_id)

    def refund(self, intent_id, amount_minor, key):  # answers with the total returned so far
        return Outcome(intent_id, "refunded", amount_minor)

pay = Scrumple(mandate, rail=PretendBank(), facts=[book])
```

## Paying

```python
bill = Intent("pay-INV-7", "buyer", "m1", 80_000, "USD", "nordic",
              account="US00111122223333", rail="ach", reference="INV-7")
result = pay.pay(bill)
print(result.decision.verdict, result.paid)  # approve True
```

`Intent.id` names the payment, not the attempt. Build it from what is being paid, never from a tool call id. Calling `pay` again with the same payment does not pay again:

```python
print(pay.pay(bill).paid, len(pay.rail.done))  # True 1
```

A new id does not get past the records, and neither does a new account:

```python
from dataclasses import replace

again = pay.pay(replace(bill, id="pay-again"))
print(again.decision.verdict, again.paid)  # stop False
print("INV-7 has already been paid in full" in again.decision.reasons)  # True
moved = pay.pay(replace(bill, id="pay-moved", account="GB99000011112222"))
print(moved.decision.verdict)  # stop
```

## The three verdicts

- **approve**: everyone entitled agrees, and the money is set aside in the budget.
- **hold**: a person should look. A fact nobody confirmed, two records that disagree, or a limit that asks for approval.
- **stop**: something is wrong. No approval lifts it. Change the payment.

`decision.reasons` holds sentences for a person. `decision.covered` lists the facts someone entitled confirmed. **Nothing outside that list was checked.** If no record covers a fact, the core cannot know that it is wrong.

Each `Term` is one statement with a source: `principal`, `policy`, `record`, `bank`, `payee`, `message` or `agent`. The last three can never confirm a fact that someone else decides. Any object with `terms(intent)` can be a source in `facts`. If it raises, the payment is held.

## When a person says yes

```python
careful = Scrumple(replace(mandate, ask_over_minor=50_000), PretendBank(), [book])
held = careful.pay(bill)
print(held.decision.verdict, held.decision.reasons[0])  # hold Payments over 500.00 USD need a person
careful.approve(held, by="dana")
print(careful.pay(bill).paid)  # True
```

The yes covers this exact payment and the problems Dana saw. Every other check runs again. Your program must make sure that `by` is a real person: the core only refuses the agent's own name.

## When the rail does not answer

A timeout is not a failure. The outcome is `unknown`, the budget stays reserved, and nothing is paid again until the rail has been asked. Call `pay` again later, or `settle(outcome)` when you learn more.

To send the money yourself, call `authorize(intent)`. It sets the budget aside. Then call `settle` with what happened, or `void` if you never paid. Nothing lapses by itself, because the money may have moved.

```python
ok = pay.authorize(Intent("lamps", "buyer", "m1", 30_000, "USD", "nordic", reference="PO-2"))
print(ok.decision.verdict, ok.paid)  # approve False
receipt = pay.void("lamps")
print(receipt.body["outcome"]["status"])  # voided
```

`refund(intent_id)` asks the rail for the money back. The budget returns once the rail says `refunded`.

## Comparing with the bank

Give `reconcile` the receipts and the bank's lines for the same period. Leave out money your customers pay you.

```python
from scruple.pay import BankEntry, reconcile

lines = [
    BankEntry("b1", 80_000, "USD", now, intent="pay-INV-7"),
    BankEntry("b2", 80_000, "USD", now, reference="INV-7", payee="nordic"),
    BankEntry("b3", 9_900, "USD", now, payee="cloudhost"),
]
for d in reconcile(pay.receipts, lines, now=now):
    print(d.kind, d.ref, d.amount_minor)
# charged_twice b2 80000
# no_receipt b3 9900
```

`no_receipt` is how you find an agent that went around the check. The other kinds are `more_than_approved`, `less_than_approved`, `wrong_account`, `wrong_currency`, `not_charged`, `refund_missing` and `not_approved`.

A line is matched by payment id, then by the rail's reference, then by invoice. If it could belong to several different payments, it is reported, not guessed. One bank line that pays a batch of payments cannot be split, so it is reported too. Receipts hide most of each account number. Two accounts with the same last four characters look equal.

## Receipts

Each decision and each outcome gets a signed receipt that names the one before it.

```python
from scruple.pay import verify_chain

print(verify_chain(pay.receipts, pay.signer.public))  # None
```

`None` means nothing is broken. A number is the position of the first bad receipt. A chain cut short at the end still verifies, so keep the latest digest somewhere else. A receipt is evidence of what was decided and on what facts. It says nothing more.

## Keeping it after a restart

Without a store and a signer, both live in memory. For real use:

```python
import tempfile
from pathlib import Path
from scruple.pay import Signer, SqliteStore

folder = Path(tempfile.mkdtemp())  # use a folder that lasts
kept = Scrumple(mandate, PretendBank(), [book],
                store=SqliteStore(folder / "pay.db", "acme"),
                signer=Signer.from_file(folder / "pay.key"))
print(kept.pay(bill).paid)  # True
```

Start with `mode="watch"` if you like: it records each verdict and lets every payment through.

## What this does not do

- A library inside the agent's process is **not a security boundary**. An agent that holds the bank login can skip it. Keep the login away from the agent, run the check as a service, and reconcile.
- An approval is not a cap. A card merchant can take more than was approved. You find out afterwards.
- `void` waits for a payment being sent by the same `Scrumple` object. It cannot see one that another process is sending at that moment.
- It does not convert currencies, and it never accepts card numbers.
