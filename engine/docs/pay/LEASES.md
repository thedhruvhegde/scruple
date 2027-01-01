# Leases: thousands of small payments, one budget

An agent that pays per API call cannot wait for a full check each time. A lease settles the risk once. It sets aside part of a mandate's budget, for named payees, up to a fixed amount for each payment, for at most ten minutes. The holder then approves each payment in memory. Read [the core](CORE.md) first.

Use a lease for many small payments to payees you already know. Invoices, new payees, wires and instant transfers need the full decision. `path_for(intent, lease)` tells you which way to send a payment.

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
spender.start()  # refills, signing and revocation, in a thread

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

- **Reclaim lost leases.** Every minute or so, call `authority.reclaim(lease, charged)` for each of `authority.overdue()`. `charged` is the rail's own total, once it is final. Without it the whole lease counts as spent.
- **Keep the list of leases.** Pass `leases=` a mapping that lasts. Otherwise a crash of the authority's process leaves money set aside that nobody can name.
- **Give every change of a mandate a new version.** Holders then move to the new terms at their next `tick`. To revoke, return None for it.
- **Put the same limit on the rail.** `scruple.pay.lease_rails` has the settings for an x402 deposit, an MPP session and a card.

## What holds, and when it does not

Payments never pass the mandate's total while these are true:

1. A lease is live in one process. With k copies of a lease of size g, up to (k - 1) * g more can be spent. A fork is noticed. A copied container is noticed only when the copies close.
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
