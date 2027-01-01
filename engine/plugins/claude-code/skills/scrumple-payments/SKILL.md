---
name: scrumple-payments
description: Put a check in front of a function or tool that pays (invoice, card, bank transfer, checkout, top-up), then test it with simulated payments. Use when the user asks to protect, limit, guard or test payments made by an AI agent, or mentions Scrumple.
---

# Check an agent's payment before the money moves

Scrumple wraps the one tool that pays. Before each payment it answers approve, hold or stop,
with the reason in plain words, and signs a receipt.

## What only the user decides

Ask first, every time. A yes to one of these is not a yes to the next.

- Changing their code. Show the diff and wait.
- The limits and the payees in the mandate. Never guess them; the values `init` writes are
  placeholders.
- Moving from `watch` to `enforce`.
- Approving a held payment. Never call `approve`, and never type a name as the approver.
- Keys. Do not open, print, copy or replace anything in `.scrumple/`, `.env` or a secret store.

Never run the user's payment function to see whether it works. It may hold live keys.

## Steps

1. **Is it there?** Run `scrumple --help`. If the command is missing, say that the package is
   not published, and ask before you install it from git:
   `pip install "scrumple @ git+https://github.com/thedhruvhegde/scruple@site-redesign#subdirectory=engine/packaging/scrumple"`
2. **Look.** Run `scrumple init --dry-run` in the app's directory. It changes nothing. Show the
   user the diff, which tool it found, and which argument it takes as the amount, the payee,
   the account and the reference. Read the tool yourself and check three things:
   - Is the amount in minor units (1250) or major units (12.50)?
   - Is the reference the thing being paid, such as an invoice number? A tool call id or a
     random id is wrong: a retry would count as a new payment.
   - Is every function that can pay listed?
3. **Change.** When the user agrees, run `scrumple init --yes`. `scrumple init --undo` puts the
   files back. Then ask for the real limits and payees and write them in `scrumple_setup.py`.
4. **Test.** Run `scrumple test`. For each failure give the reason it prints and its replay
   command. Fix the field mapping or the mandate. Do not change a test to make it pass.
5. **Look for gaps.** Run `scrumple doctor`. It finds payment calls that are not wrapped and
   hooks that let a payment through when they crash.
6. **Report.** Say what you changed, the test results as printed, what `doctor` still finds,
   and that the mode is `watch`: it records what it would have done and stops nothing.

Exit codes: 0 good, 1 found a problem, 2 wrong use, 3 something could not be reached.

## Say this to the user

- The tests are simulated. They check the field mapping, the mandate and the check itself. They
  do not run the body of the payment function.
- A library inside the agent's process is not a security boundary. Code that can edit this
  repository, or that holds the payment key, can go around it. The stronger forms keep the
  payment key away from the agent, or have the rail refuse a payment without a valid receipt.
- A hold or a timeout is an answer. Do not pay again some other way.
