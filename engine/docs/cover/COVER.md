# The shadow guarantee

**Simulated. Not an offer of cover.** This package works out what a guarantee on an agent's payments would cost, and what it would have paid. Scrumple does not promise to pay for any loss. Every quote, entry, claim and reserve carries `binding: false`, and there is no setting that changes it. Never show a `Price` without its quote.

Why build it? Nobody has a loss history for payments made by AI agents. A price made up in advance would be a guess. So we record a price for every decision now, compare it with what goes wrong, and find out whether the price was any good.

The method, the simulations and where they fail are in the [paper](../paper/cover/cover.pdf). The result files are in `results/cover/`.

## See it work

From `engine/`, with the environment active:

    python -m scruple.cover.example

Two agents of one company pay the same invoice, one by bank transfer and one by card. The example prints the price of each payment, the claim before and after the bank statement arrives, and the reserve.

## Use it

```python
from scruple.cover import ShadowLedger, quote
from scruple.pay import Intent, Mandate, Outcome, Scrumple, Signer, Term
from scruple.pay.model import BankEntry

DAY, now = 86_400_000, 1_800_000_000_000


class Orders:
    def terms(self, intent):
        said = {"payee": "acme-paper", "amount": 64_000}
        return tuple(Term(k, "is", v, "record", "order PO-77") for k, v in said.items())


key = Signer()  # one key and one tenant for each customer
mandate = Mandate("m1", "northwind", "buyer", "USD", 100_000, 500_000, 0, now + 365 * DAY)
check = Scrumple(mandate, facts=[Orders()], signer=key, tenant="northwind", now=lambda: now)
payment = Intent("po-77", "buyer", "m1", 64_000, "USD", "acme-paper", reference="INV-1042")

# 1. Decide, then quote at the time of the decision.
ledger = ShadowLedger()
decided = check.authorize(payment)
book = ledger.view("northwind", "buyer-agent@4", check.mode, now)
q = quote(decided.decision, payment, book, now)

# 2. Say how the payment ended.
entry = ledger.record(q, Outcome("po-77", "succeeded", 64_000, "USD", rail_ref="ch_1", at=now))
assert entry.covered

# 3. Later, a loss is reported: the order was for 500.00.
claim = ledger.claim(
    q.id,
    "wrong_amount",
    discovered_at=now + 3 * DAY,
    reported_at=now + 4 * DAY,
    receipt=decided.receipt,
    public=key.public,
    bank=[BankEntry("b1", 64_000, "USD", now, rail_ref="ch_1")],
    truth=[Term("amount", "is", 50_000, "record", "order PO-77, corrected")],
)
assert claim.decision == "would_pay"
assert claim.would_pay_minor == 11_200  # 80% of the 140.00 excess
assert claim.record_wrong  # the order itself had said 640.00
```

## Which payments count

Scrumple was enforcing and approved the payment. Someone entitled confirmed the exact amount, currency and payee, and the account if the money goes to one. The payment went through unchanged and in time. There was room under the limits and no alarm was on. If any of this is not so, `entry.reasons` says which in plain words.

Two quotes for one payment are one covered payment.

## The price

    price = (expected loss + uncertainty + shared faults + capital) / (1 - expenses)

Uncertainty is the charge for not knowing the loss rate. Shared faults are those that hit many customers at once, such as a bad model update. Capital is the yearly cost of money kept ready for a very bad year. Expenses are a share of the price, 30%.

`quote.price` shows each part, in millionths of a cent. `quote.perils` shows the loss rate assumed for each kind of loss before any evidence, and how many payments that assumption counts as. **These rates are judgements.** With few payments they decide the price. Zero losses so far never means a price of zero.

A payment counts as clean only bit by bit, because losses are reported late. After one day, 50 payments count as 1. When the agent's version changes, its clean record counts for a tenth, and its losses count in full.

Size matters too. Clean payments never earn more credit than the same money would have at the size being priced. 3,000 payments of 0.02 add up to 60.00, so for a payment of 1,250.00 they count for nothing. Sandbox runs cost nothing to make, so they count for a tenth, and together for no more than the assumed rate does (500 payments).

## What a claim needs

The ledger fills in the checklist itself and applies fixed rules. What the customer or the agent says about the loss is not an input.

| Kind of loss | What must be shown | The loss |
|---|---|---|
| `duplicate` | The bank shows an earlier payment to the same payee for the same invoice, it did not come back, and it was not itself claimed as lost | This payment. If a record gives the full sum due, only what is over it |
| `wrong_amount` | A record or the bank gives a lower amount | The excess |
| `wrong_payee` | A record has another account. For a card, where there is no account, another payee | The payment |
| `attack_diverted` | The same, and the account that was paid came from a message | The payment |
| `over_mandate` | The mandate's limit is below the payment | The excess |

Each claim also needs the signed receipt for this customer and decision, a posted bank entry for the same amount and account, and all its evidence within 120 days of the payment. Pending and failed bank entries do not count, for a payment or for a return.

If one invoice was paid twice, one loss is counted, under one of the two payments. Once the second is claimed as the duplicate, the first stands as the good one and cannot be claimed as `wrong_payee`.

Money that came back is taken off. Then the customer's 20% share and the limits apply. All of these numbers are in `Terms`, and all are our judgement.

The answer is one of three:

- `would_pay`. Final. One payment pays once.
- `would_not_pay`. A check failed, and `claim.checks` says why. You can claim again with the right evidence.
- `needs_evidence`. Nothing failed, but something is missing. Claim again with more, inside the same 120 days. Until then the possible payout is held in reserve and uses up this customer's own limit. It does not use up the limits shared with others.

## Reserves and alarms

`ledger.reserve(now)` adds up the claims waiting for evidence and an estimate for losses nobody has reported yet. The estimate is the quoted expected loss times the chance that a report is still to come. It assumes reports take 30 days on average.

The ledger feeds every covered payment and loss to an alarm, for each customer and each agent version. When the alarm goes off, new quotes are not eligible. A named person restarts cover with `ledger.reopen("customer:northwind", by="...", at=now)`.

## What you must get right

The ledger cannot check where its inputs come from. You answer for these:

- `reported_at` is when this evidence reached you, by your clock. Do not reuse the date of an earlier report.
- `public` is the customer's receipt key from **your** store. A key that arrives with the claim proves nothing.
- `bank` comes from the bank. Money out is above zero and money back is below. A return must carry the rail reference of the payment it returns, or its payment id. One rail reference means one payment: if the bank sends several invoices as one batch, give each its own reference, or only the first is covered.
- `truth` is what the records said about **this** payment when it was made. If you pass today's records, a supplier that has since changed bank makes an old, correct payment look wrong. So does a customer who edits a record in order to claim.
- `customer`, `version` and `mode` come from your settings, not from the agent. `customer` must be the `tenant` in the customer's receipts.
- A `version` name must mean the same model, prompt and tools for every customer, because all who use it share a limit and an alarm. Two strangers who both write `v1` would stop each other's cover. Put the customer's name in it unless the agent really is the same one.

Ledger access is for the operator only. It has no login of its own. Do not show quotes to customers: `limit_minor` and version alarms follow other customers' losses.

## Where it is wrong or simple

- **Wrong records.** If the customer's own record was wrong, Scrumple did its job and a promise about *our* errors would not pay. This ledger counts the loss and marks it `record_wrong: true`. Report the two groups separately.
- **Equal instalments** against one invoice look like a duplicate unless a record gives the full sum due (`owed`).
- **A rail that charges twice** for one approved payment is not a loss here. Scrumple approved one payment. Reconciliation reports the second charge.
- **The alarm is slow when reports are late.** In simulation a shared fault that makes losses 20 times more common is stopped after 0.4 days if losses are reported at once, and after 28.8 days if reports take 60 days on average. That is longer than the 14 days our simulated faults last, and slower than a plain daily count of reported losses held to about 1% false alarms a year (13.6 days). Such a count is not built yet.
- **The alarm is stricter than our own prices.** It accepts 5 losses in 10,000 payments, and the assumed rates add up to 10. At 10, an agent version as busy as the one we simulated sets it off in 9.8% of years. Both numbers are judgements.
- **Made-up customers blunt the alarm.** Each new customer or version gets a smaller share of the false alarm budget. In a test with 200 payments, the first customer was stopped after 4 losses, and one that came after 1,000 others after 10. Only open accounts for customers you know.
- **Money that comes back after a claim was settled** is not taken off it.
- **One currency.** A payment in any other is recorded and never covered.
- **Speed.** `reserve` reads every payment and `view` every claim. A claim may bring at most 10,000 bank entries.
- **One process, in memory.** `ledger.events` is append-only and safe to store as JSON, and `ShadowLedger.replay(events)` rebuilds the ledger. Nothing stops someone who can edit the stored events from changing them.
- **Account numbers** are kept only masked and as a digest. The digest hides nothing from someone who can guess the account.
- No real payment has been priced, no real claim has been made, and no lawyer or insurer has reviewed these terms.
