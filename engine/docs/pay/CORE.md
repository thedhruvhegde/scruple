# The core: one check before an agent pays

A payment can be within its limit and still be wrong: wrong supplier, wrong account, already paid. The core asks one question first. **Does each fact about this payment agree with whoever has the right to decide it?**

An invoice can claim a new bank account. Only your verified record can set it.

[Start](START.md) installs it as `scrumple.pay`. In this repository it is `scruple.pay`. The examples run in order.

## Your records, a mandate and a rail

A mandate is what the owner allows the agent to spend. Amounts are in the smallest unit: `80_000` is 800.00 USD. Times are milliseconds since 1970.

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

Also list credit notes (`Credit`) and money sent outside Scrumple (`Paid`). It counts its own payments.

A rail moves money. This one is a pretend bank.

```python
class PretendBank:
    name = "pretend"

    def __init__(self):
        self.done, self.back = {}, {}

    def pay(self, intent):  # must be safe to call twice with one intent.id
        o = Outcome(intent.id, "succeeded", intent.amount_minor, intent.currency, intent.account)
        return self.done.setdefault(intent.id, o)

    def status(self, intent_id):  # None only if the rail is sure it has no such payment
        return self.done.get(intent_id)

    def refund(self, intent_id, amount_minor, key):  # the total returned so far
        self.back.setdefault(key, sum(self.back.values()) + amount_minor)
        return Outcome(intent_id, "refunded", self.back[key])

pay = Scrumple(mandate, rail=PretendBank(), facts=[book])
```

## Paying

```python
bill = Intent("pay-INV-7", "buyer", "m1", 80_000, "USD", "nordic",
              account="US00111122223333", rail="ach", reference="INV-7")
result = pay.pay(bill)
print(result.decision.verdict, result.paid)  # approve True
```

`Intent.id` names the payment, not the attempt. Build it from what is being paid, never from a tool call id. Calling `pay` again does not pay again:

```python
print(pay.pay(bill).paid, len(pay.rail.done))  # True 1
```

A new id or account does not help:

```python
from dataclasses import replace

again = pay.pay(replace(bill, id="pay-again"))
print(again.decision.verdict, again.paid)  # stop False
print(any("INV-7 has already been paid" in x for x in again.decision.reasons))  # True
moved = pay.pay(replace(bill, id="pay-moved", account="GB99000011112222"))
print(moved.decision.verdict)  # stop
```

## The three verdicts

- **approve**: everyone entitled agrees, and the money is set aside in the budget.
- **hold**: a person should look. A fact is unconfirmed, records disagree, or a limit asks for approval.
- **stop**: something is wrong, and no approval lifts it.

`decision.reasons` are sentences for a person. `decision.covered` lists the facts that fit what someone entitled said, if only a limit. `decision.confirmed` lists those with an exact value. **A fact in neither `covered` nor a reason was confirmed by nobody.**

Each `Term` has a source: `principal`, `policy`, `record`, `bank`, `payee`, `message` or `agent`. The last three never confirm a fact someone else decides. Any object with `terms(intent)` can be a source in `facts`. If it raises, the payment is held. `Policy` sets which facts must be confirmed and which problems hold instead of stop.

## When a person says yes

```python
careful = Scrumple(replace(mandate, ask_over_minor=50_000), PretendBank(), [book])
held = careful.pay(bill)
print(held.decision.verdict, held.decision.reasons[0])  # hold Payments over 500.00 USD need a person
careful.approve(held, by="dana")
print(careful.pay(bill).paid)  # True
```

The yes covers this exact payment and the problems Dana saw. Every other check runs again. Your screen must make sure `by` is a real person.

Invoices may be paid in parts. `per_payment_minor` limits each. `ask_over_minor` counts what the invoice took so far.

## When the rail does not answer

A timeout is not a failure. The outcome is `unknown`, `paid` is false, and the budget stays reserved. Call `pay` again later: it asks the rail first.

To send the money yourself, call `authorize(intent)`. Send only if it is approved **and** `fresh`: if not, an earlier run may have sent it. Then call `settle`, or `void` if you never paid.

```python
ok = pay.authorize(Intent("lamps", "buyer", "m1", 30_000, "USD", "nordic", reference="PO-2"))
print(ok.decision.verdict, ok.fresh)  # approve True
print(pay.authorize(ok.intent).fresh)  # False
receipt = pay.void("lamps")
print(receipt.body["outcome"]["status"])  # voided
```

`refund(intent_id)` asks the rail for the money back. The budget returns once it says `refunded`. If a bank sends a transfer back later, tell us with `settle`: until then the bill counts as paid.

## Writing a rail

Your rail has `pay`, `status` and `refund`. It gets amounts in the usual units of the currency, such as cents. If a mandate sets `scale`, set `scales = True` on the rail and read `Intent.scale`. Otherwise a part of a cent is refused. Answer `succeeded` only when no more will be taken, and `authorized` while a seller may still take the rest.

## Comparing with the bank

Give `reconcile` the receipts and the bank's lines for the same period, without money customers pay you. `payee` must use your own names.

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

`no_receipt` finds an agent that went around the check. Other kinds are `more_than_approved`, `less_than_approved`, `wrong_account`, `wrong_currency`, `not_charged`, `refund_missing` and `not_approved`.

A line is matched by payment id, then the rail's reference, then invoice. A line that could belong to several payments is reported, not guessed. Accounts are compared by their last four characters.

## Receipts

Each decision and outcome gets a signed receipt that names the one before.

```python
from scruple.pay import verify_chain

print(verify_chain(pay.receipts, pay.signer.public))  # None
```

`None`: nothing is broken. A chain cut short still verifies, so keep the latest digest elsewhere. A receipt is evidence of what was decided, no more. Share it with care: a short account number can be worked out from its digest.

## Keeping it after a restart

By default the store and key live in memory. For real use:

```python
import tempfile
from pathlib import Path
from scruple.pay import Signer, SqliteStore

folder = Path(tempfile.mkdtemp())  # use one that lasts
kept = Scrumple(mandate, PretendBank(), [book],
                store=SqliteStore(folder / "pay.db", "acme"),
                signer=Signer.from_file(folder / "pay.key"))
print(kept.pay(bill).paid)  # True
```

`mode="watch"` records each verdict and lets every payment through.

## What others know

A bank or a seller can sign what it knows. You decide which key may speak about what.

```python
from scruple.pay import Inbox, Speaker, Subject, Term, Trust
from scruple.pay.statement import sign

bank = Signer()  # the bank's own key
inbox = Inbox(Trust((Speaker(bank.public, "record", ("account",), name="First Bank"),), audience="acme"))
inbox.add(sign(bank, Subject("payee", "nordic"),
               [Term("account", "is", "US00111122223333", "bank")], now=now, audience="acme"))
print([t.source for t in inbox.terms(bill)])  # ['record']
```

`RemoteScrumple(url, key, rail)` asks a service to decide. It has `authorize`, `pay`, `settle` and `void`: people approve on the service. If that cannot be reached, the payment is held.

## What this does not do

- A library inside the agent's process is **not a security boundary**. Keep the bank login away from the agent, run the check as a service, and reconcile.
- It cannot see a wrong record, wrong goods in the right box, a payment nobody made, or a refund nobody asked for.
- Without a `Book`, a repeat is found only by payee and `reference`. `INV-7` and `INV-07` are two references, and a payment with none is never a repeat.
- A person who says yes without looking lets a held payment through.
- An approval is not a cap. A card merchant can take more.
- Across processes, only the rail's own protection against repeats stops two calls at the same moment. `void` cannot see another process sending.
- It converts no currencies and refuses card numbers.
