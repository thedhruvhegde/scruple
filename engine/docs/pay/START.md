# Start: a protected payment tool in under 30 minutes

You have an agent, and a function or tool it uses to pay. At the end of this page a check stands in front of that tool. It stops wrong payments, holds the ones a person should see, pays each invoice number once, and signs a receipt for every decision.

You need Python 3.11 or later. You do not need an account, a key or a database. Nothing on this page moves real money until step 5, where your own agent pays the way it does today.

## How long it takes

| Step | Machine time | Your time (estimate) |
|---|---|---|
| 1. Install | 0.4 s | 1 min |
| 2. See one payment stopped | 0.2 s | 2 min |
| 3. Put the check in front of your tool | 0.4 s | 5 min |
| 4. Run the simulated cases | 0.2 s | 3 min |
| 5. Let your agent pay once, in watch mode | 0.3 s | 3 min |
| 6. Set the limits and enforce them | 0.2 s | 7 min |
| 7. Approve a held payment | 0.6 s | 2 min |
| 8. Send receipts to your webhook handler | 0.4 s | 3 min |
| 9. Run the checks in CI | 0.4 s | 2 min |
| **Total** | **3.7 s** | **28 min** |

Machine time was measured on 1 January 2027 by [`packaging/scrumple/time_to_first.sh`](../../packaging/scrumple/time_to_first.sh): Python 3.12 on Linux, 4 cores that other jobs were also using, and packages already in the local `uv` cache. The total is a little more than the sum of the steps, because the script also times itself. Three more runs, on Python 3.11, 3.12 and 3.13, took 4.1 to 4.6 seconds. One with `pip` and no cache took 10.0 seconds. A busier machine takes longer. All of them installed from a local copy and not from GitHub. The script uses a small example project and a pretend provider. Run it yourself:

    packaging/scrumple/time_to_first.sh python3.12

Your time is our estimate for reading, checking and deciding. We have not yet timed it with people.

## 1. Install

Scrumple is not on a package index yet, because it has no licence yet. Install it from git:

    pip install "scrumple @ git+https://github.com/thedhruvhegde/scruple@site-redesign#subdirectory=engine/packaging/scrumple"

It needs one other package, `cryptography`. On Windows, run `git config --global core.symlinks true` first. We have only run it on Linux.

## 2. See one payment stopped

    scrumple trigger changed_bank_details

An invoice arrives with a new bank account. Two scripted agents deal with it in a simulated company. The first pays what the invoice says and loses the money. The second asks Scrumple first:

    stop      480.00 USD to payee_0001 for inv_0001
              This is not an account we have on record for Oskell Supply

It then pays the account on record.

`scrumple trigger` alone lists the other scenarios.

## 3. Put the check in front of your tool

In your project folder:

    scrumple init

It reads your Python files without running them, finds functions that pay, and shows you a diff. It writes only after you say yes. `--dry-run` only shows, `--yes` does not ask, and `--undo` takes the last run back, unless you have edited the files since.

Your function gets one decorator:

```python
@scrumple.guard(
    scrumple_setup.pay,
    scrumple.Fields(amount="amount_cents", payee="supplier", account="account",
                    reference="invoice_id", rail="ach"),
)
def pay_invoice(invoice_id, supplier, account, amount_cents): ...
```

**Check these names. They are guesses from your argument names**, and everything else depends on them:

- `amount`: with `unit="major"`, 12.50 means 12.50. Without it, 1250 means 12.50.
- `payee` and `account`: who gets the money, and where it goes.
- `reference`: the invoice or order being paid. This is what makes a second attempt the same payment. Each reference is paid once. Without one, the same amount to the same payee is paid once and then always stopped.
- `rail`: `card`, `ach`, `rtp`, `fednow`, `wire`, `sepa`, `stablecoin`, `wallet` or `credit_line`.

`init` also lists the arguments that are not checked. An approval is still tied to them: if one changes, a person must say yes again.

`init` also writes `scrumple_setup.py`, which is yours to edit, `scrumple.json`, and one line in `.gitignore`.

If your tool belongs to an agent framework, `init` uses `guard_text`. The model then reads the reason as the tool's answer, where an exception would end the run.

If `init` finds nothing, add the decorator by hand. If your tool is an MCP server that someone else wrote, see "Payment servers" below.

## 4. Run the simulated cases

    scrumple test

Twelve cases use your mapping and your mandate: a changed account, the same invoice twice, a price above the order, two payments at once for the last of a budget, a lost answer, records that cannot be read, and others. To see one step by step:

    scrumple test --case timeout_retry

**The code inside your function does not run here.** It may hold live keys. But `test` and `doctor` import the file the function is in, so code outside any function does run, as with any import. A guarded payment made there is refused. So this tests the mapping, the mandate and the check, and not your call to the provider. Your supplier list is not used either: each case brings its own records.

## 5. Let your agent pay once, in watch mode

Run your agent as you do today. The mode is `watch`, so **every payment still goes through**, and this one is real if your tool is. Then look:

    scrumple verify

You see the decision, the reasons, the outcome, and whether the receipts here are as they were signed. Receipts deleted from the end would not show. Most likely it says `hold`: nobody is on your supplier list yet.

## 6. Set the limits and enforce them

Open `scrumple_setup.py`:

1. Set the limits and the currency in `MANDATE`.
2. Add who you pay to `SUPPLIERS`, with the account you have checked for each. Later, read this from your own system.
3. Change `mode="watch"` to `mode="enforce"`.

Now a payment to an account that is not on file is stopped. A payment to somebody you do not know, or over `ask_over_minor`, is held.

## 7. Approve a held payment

    scrumple holds
    scrumple approve pay_1a2b --by maria

The approval covers that exact payment. Let the agent make the same call again: every other check runs once more, and the payment leaves once. If the amount, the payee or the account has changed, the approval does not count. If something new is wrong with it, it is held again with the new reason.

`scrumple holds` also lists payments that got no clear answer, for example after a timeout. Ask the provider what became of each, and then say so:

    scrumple settle pay_1a2b paid --by maria
    scrumple settle pay_1a2b failed --by maria

After `paid` it is never sent again. After `failed` the budget is free and the agent may try again. So check first: a wrong `failed` can pay twice.

## 8. Send receipts to your webhook handler

    scrumple listen --forward-to http://localhost:3000/hook

It prints a signing secret and sends every new receipt, signed in the [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md) form. Events: `authorization.approved`, `authorization.held`, `authorization.stopped`, `outcome.recorded`. It tries each one three times. If nobody answers at the address, it stops there. `--once` sends all receipts so far and stops.

## 9. Run the checks in CI

    scrumple doctor
    scrumple ci init

`doctor` looks for payments that go round the check: unguarded tools, direct provider calls and refunds, and hooks that let a payment through when they crash. `ci init` writes a GitHub Actions file that runs `doctor` and `test`.

## What this does not protect

- **The check runs inside your program, so it is not a security boundary.** An agent with a shell, or with the provider's key, can go round it. It could also run `scrumple approve` itself. Keep the key and the `.scrumple` folder away from the agent, or let another service hold the key.
- `doctor` and `init` recognise names, common provider calls and the web addresses of some providers. They can miss a payment.
- A normal return from your function counts as paid in full. If its answer can say "declined", pass `outcome=` to read it.
- Any exception from your function counts as unknown, because the money may have moved. The budget stays reserved, and the payment is not sent again until somebody settles it, as in step 7. Your code can settle it too, see below. If your function knows that it sent nothing, raise `scrumple.PayError("declined", "...")`.
- A receipt shows what was decided, and that its text is as it was signed. The key on this machine is a sandbox key. It does not show who you are, and whoever can write to `.scrumple` can sign with it.

## Let the check ask your provider

Send the payment's id with the payment, and look it up by that id:

```python
def status(intent):  # asked after a timeout, before anything is sent again
    found = provider.find(order_id=intent.id)
    if found is None:
        return None  # not known: nothing is sent, and a person must look
    return scrumple.Outcome(intent.id, "succeeded", found.cents, "USD")

@scrumple.guard(scrumple_setup.pay, fields, status=status)
def pay_invoice(invoice_id, supplier, account, amount_cents):
    provider.send(..., order_id=scrumple.payment_id())
```

"Not found" never sends the payment again, because a provider can be slow to show a new one. Only an answer of `failed` lets the agent try again.

## Frameworks

We ran `init`, `test` and then the tool through the framework's own call, with no model, for one payment, one held payment and one repeat:

| Framework | Version |
|---|---|
| LangChain tools | langchain-core 1.7.6 |
| OpenAI Agents | 0.30.0 |
| CrewAI | 1.15.56 |
| Google ADK | 2.17.1 |
| Pydantic AI | 2.85.0 (`init`, `test` and a refused call only) |
| MCP server, Python | 2.3.0 |
| Claude Agent SDK | 0.2.179 |

Some of them can pause a run until a person answers. Their modules in `scrumple.pay.adapters` do that, and each says how at its top.

## Payment servers

To check the payment tools of an MCP server you did not write, run it behind the proxy:

    scrumple mcp proxy --config scrumple.json -- npx some-payment-server

Name its payment tools in `scrumple.json`, with the same fields as above:

```json
{
  "version": 1,
  "pay": "scrumple_setup:pay",
  "mcp": {"create_payment": {"amount": "amount", "payee": "vendor", "reference": "invoice"}}
}
```

If the server has no tool with one of these names, every tool that is not named is refused until you correct it. Otherwise a spelling mistake would turn the check off. `scrumple holds`, `approve` and `settle` work for these payments too.

## Exit codes

Every command returns 0 when all is well, 1 when it found a problem, 2 when it was used wrongly, and 3 when something could not be reached.
