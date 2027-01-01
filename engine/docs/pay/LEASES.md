# Leases: thousands of small payments, one budget

An agent that pays for every API call should not wait for a full check each time. A lease does the check once, for many payments. It sets aside part of a budget, for named payees, up to a fixed amount for each payment, for at most ten minutes. After that, each payment is approved in memory. Read [the core](CORE.md) first.

Five words used here:

- **Mandate**: what the owner allows the agent to spend. Its total is the budget.
- **Authority**: the code that keeps the budget in a database and grants leases.
- **Holder**: the one process that spends a lease.
- **Rail**: whatever moves the money, such as a card or a stablecoin.
- **Unit**: the smallest amount in a lease. With `scale=2`, 100 units are one cent.

## Do you need one?

Use a lease when one caller makes many small payments, one after another, to payees you already know. Invoices, new payees, wires and instant transfers need the full decision. Do not lease to a supplier who also sends you bills: a bill paid through the lease could be paid again under its own number. `path_for(intent, lease)` tells you which way to send a payment.

If many payments wait at the same moment next to one database, deciding them together in one transaction is simpler, and every approval is then on disk.

In our test of 20,000 payments a second, the median approval took 5.1 microseconds and the 99.9th percentile 1.2 milliseconds, counted from when each payment was due. Its signed record was on disk after a median of 4.3 milliseconds. That was one shared machine with 4 cores, no network and no real money. [The paper](../paper/leases/leases.pdf) has the method, the proof and the comparisons.

## An example

```python
from scruple.pay import (Batcher, FileSink, Intent, LeaseAuthority, LocalSpender, Mandate,
                         SqliteStore, Signer, Term, Ticket)
from pathlib import Path
import tempfile, time

now = time.time_ns() // 1_000_000
folder = Path(tempfile.mkdtemp())
mandates = {"m1": Mandate("m1", "acme", "buyer", "USD", per_payment_minor=5, total_minor=1_000,
                          valid_from=now - 1_000, valid_until=now + 86_400_000)}

class Vendors:  # your own records: who may be paid, and where
    def terms(self, intent):
        return (Term("payee", "is", "weather", "record"),
                Term("account", "is", "0x00112233", "record"))

authority = LeaseAuthority(SqliteStore(folder / "pay.db"), mandates.get, facts=[Vendors()])
holder = Signer()  # a new key in every process, never saved
lease = authority.grant("m1", holder_key=holder.public, payees={"weather": "0x00112233"},
                        limit_minor=100, per_payment=500, scale=2)
spender = LocalSpender(lease, holder, authority_key=authority.signer.public, source=authority,
                       log=Batcher(holder, "worker-1", FileSink(folder / "worker-1.log")))
spender.start()  # a thread that fetches the next lease, signs the log and notices a revocation

answer = spender.spend("weather", 12, "call-1")  # 0.0012 USD: units are 100 times smaller than a cent
print(isinstance(answer, Ticket), answer.fresh)
# True True
print(spender.spend("stranger", 12, "call-2").message)
# The lease does not cover this payee and account
spender.close()
print(authority.store.get(lease.id).amount_minor)
# 1
```

That last line is one cent: what was used goes back to the mandate rounded up.

## What to do with the answer

| Answer | Do this |
|---|---|
| `Ticket` with `fresh` true | Charge the rail. Use the ticket's `id` as its idempotency key. |
| `Ticket` with `fresh` false | Do not charge. Ask the rail what happened to this `id`. |
| `Refusal` with `then="full"` | Put it through `Scrumple.pay`, with the same id. |
| `Refusal` with `then="never"` | Do not pay it. The request is wrong, or may have been paid. |

If your rail takes an `Intent`, pass the same one to `spend_intent` and to the rail.

## What you must run

- **Reclaim lost leases.** If a holder crashes, its money stays set aside until you act. Every minute or so, call `authority.reclaim(lease, charged)` for each of `authority.overdue()`. `charged` is the rail's own total, once it is final. Without it the whole lease counts as spent.
- **Keep the list of leases.** Pass `leases=` a mapping that lasts. Otherwise a crash of the authority's process leaves money set aside that nobody can name.
- **Give every change of a mandate a new version.** Holders then move to the new terms at their next `tick`. To revoke, return None for it.
- **End a lease with `close` or `reclaim`.** `Scrumple.void` refuses a lease, because the holder may have spent its money already.
- **Put the same limit on the rail.** `scruple.pay.lease_rails` has the settings for an x402 deposit, a Machine Payments Protocol (MPP) session and a card. x402 and MPP are protocols for payments by software.

## What holds, and when it does not

Payments never pass the mandate's total while these are true:

1. A lease is live in one process. If k copies of a lease of size g run, up to (k - 1) * g more can be spent. A fork is noticed, and the child's copy stops. A copied container is noticed only when the copies close.
2. The rail takes no more than was approved.
3. One approval leads to at most one charge.
4. The holder reports all that it used, or you give the rail's total to `close`.
5. The holder's clock is at most `skew_ms` behind the authority's.
6. A charge reaches the rail within `rail_ms` of its approval. x402 vouchers and card captures can be much later. Set `rail_ms` to fit your rail if the budget is for a rolling period, or if you reclaim.

Other limits:

- After a revocation a holder can go on until its next `tick`, or until the lease ends if it cannot reach the authority.
- A changed supplier record reaches a holder at its next refill, at most ten minutes later.
- An id is remembered for two leases, in one process. Older repeats, and repeats elsewhere, are stopped only by the rail.
- Lease payments have no receipt of their own. They are in the holder's signed log, and `reconcile` reports them as `no_receipt`.
- Records written since the last `tick` are lost if the process dies.
- The library runs inside the agent's process. It is not a security boundary.
