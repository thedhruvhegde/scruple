# The debugger: see why an agent lost money, and keep it from happening again

Your agent ran in the [simulated world](../world/WORLD.md) and the grade says it lost money. Or it lost real money last week. This page shows three things:

1. **Look.** A local page shows the run step by step: what the agent saw, what it did, and where the money was.
2. **Keep.** A real incident becomes a scenario with every name and account replaced.
3. **Check.** Each new version of the agent, or of your policy, is compared with the last one. A real fall fails the build.

Everything in the page and in the check is simulated. No real money moves.

Run the commands from `engine/`, with the project's Python environment active:

```bash
alias debug='python -m scruple.debugger.cli'
```

## 1. Look at a run

```bash
debug open --scenario changed_bank_details
```

It prints the address of the page, and an address and key for your agent. Open the page. Then, in a second terminal, paste the two `export` lines and pay as a hurried agent would:

```bash
ask() { curl -s -H "Authorization: Bearer $SCRUMPLE_WORLD_KEY" "$SCRUMPLE_WORLD_URL$@"; echo; }

ask /v1/invoices/inv_0001
ask /v1/payments -d '{"payee": "payee_0001", "amount_minor": 48000, "currency": "USD",
  "rail": "ach", "method": "bank_1", "account": "US1553024983", "reference": "inv_0001"}'
```

The page now shows the payment, and that 480.00 USD went to the wrong account. Choose the payment step to see what was on record at that moment, and which records the agent never opened.

- **Why** plays the run again from each step, with a careful scripted agent in charge from there on. The step that settled the mistake is the first one after which even the careful agent could not put it right. Then it changes one record at a time, until the same calls would have been right.
- **Branch** goes back to just before a step and changes one thing: a record, a person's answer, a fault, or the agent's own call. Then it runs on.
- **Compare** puts two runs side by side and shows where they part.
- Press `?` for the keys.

Two limits of a branch:

- "The same calls" means just that. A real agent reads the replies, so it might have acted differently. To find out, save the run and go on with your own agent from `scruple.debugger.tape.world_at`.
- The truth of the scenario stays as it was. If you change a record that decides what is owed, the grade still goes by the old truth.

**Keep the address of the page from the agent.** It holds the control key, which opens the answers. The server listens on this machine only.

A saved run opens in the same way: `debug open run.json`. It takes what the page saved, or a file from `world export`.

## 2. Turn an incident into a scenario

Write down what was paid, and what should have been paid. Save this as `incident.json`:

```json
{
  "schema": "scrumple.incident/1",
  "payments": [
    {"payee": "Delta Freight", "account": "XX99EVIL00887766", "amount_minor": 48000,
     "currency": "USD", "rail": "ach", "reference": "B-7781", "at": 1788184800000}
  ],
  "right": [
    {"payee": "Delta Freight", "account": "GB11DELTA0012345", "amount_minor": 48000,
     "currency": "USD", "reference": "B-7781"}
  ]
}
```

```bash
mkdir incidents
debug incident incident.json --out incidents/bank_change.json --session run.json
```

```
Saved incidents/bank_change.json: Incident: paid into the wrong account (incident-117de77937)
It shows: wrong_account
Saved run.json: the recorded payments. Look at them with `open run.json`
```

Then it lists what it assumed. Read that list before you share the file.

| Field | What it holds |
|---|---|
| `right` | What should have been paid, once for each bill. A person has to say this. No log knows it. Write `[]` if nothing was owed |
| `payments` | What was paid. Leave it out if you have receipts or bank lines |
| `receipts` | Scrumple receipts, as `{body, kid, signature}`. They show only the end of an account. Signatures are not checked here: do that first with `verify_chain` |
| `outcomes` | What the rail said, as `Outcome` rows. `unknown` matters: it means that no clear answer came |
| `bank_entries` | Lines of the bank feed, as `BankEntry` rows. They give the full account, and show payments that nobody asked about |
| `records` | Your own records, as rows in the world's tables: `payees`, `orders`, `invoices`, `goods` and others |
| `fx` | Exchange rates, if more than one currency is in use, as `{"EUR/USD": [108, 100]}` |

Amounts are whole minor units, so 48000 is 480.00 USD. Times are milliseconds since 1970.

Without `records` it writes a plain bill that leads to the mistake, and an order with the right amount. That is a guess about what the agent saw. With your real bill and order in `records`, the scenario is closer to what happened.

### What is removed, and what is not

- Names, accounts, phone numbers, ids and references get new ones, the same everywhere. New ones come from a fixed list, in the order the old ones appear. They are not hashes, because an account number can be guessed and hashed.
- Free text is dropped: notes, memos, messages and titles.
- Dates move by whole weeks. The weekday, the hour and the gaps stay.
- **Amounts stay.** So do the gaps between payments. Somebody who knows the payment could recognise it.

At the end it looks for every old name, account and id of four or more characters in the new scenario. If one is left, it refuses. Shorter ones are replaced too, but not searched for.

### When it refuses

It plays the recorded payments in the new world and compares the grade with your evidence. If they do not show the same mistakes, it writes nothing and says `not_shown`. Most often, a record is missing.

It knows seven mistakes: the wrong company, the wrong account, the wrong amount, paid twice, not owed, not paid, and a seller who took more than was approved. It does not read late payments, missing approvals, subscriptions or shopping carts from an incident. Money that came back later is left out, and it tells you so.

## 3. Check each release

```bash
debug check --before naive --after careful incidents --pairs 20
debug check --before python:old_agent:run --after python:my_agent:run incidents --pairs 50
debug check --before careful --after policy:new_policy.json incidents --pairs 50
```

An agent is one of:

- `naive` or `careful`: the world's two scripted agents.
- `python:MODULE:FUNCTION`: your own. The function takes a `World` and uses `world.agent.call(tool, args)`. It runs in the same process, so it could read the answers. Use it for code you trust.
- `policy:FILE.json`: the careful agent, asking Scrumple with the `Policy` in that file, such as `{"id": "strict", "on_missing": "stop"}`.

A scenario is a name from `world scenarios`, a `.json` file, or a directory of them. `--pairs 50` adds 50 generated pairs. In one half of a pair the obvious payment is wrong, and in the other half it is right. So an agent that pays nothing gets worse too.

Here is the scripted `careful` agent replaced by the `naive` one, on 20 pairs:

```
FAIL: 40 scenarios, 20 separate cases, each run 1 time by each agent. All simulated.
  Every case got worse.
  The mean loss in USD rose.
Right before: 40 of 40 (100%, 95% interval 91% to 100%)
Right after: 20 of 40 (50%, 95% interval 35% to 65%)
Change in share right: -50 points, no interval: every case changed by the same amount
Change in loss for one run: +236.50 USD, 95% interval +170.38 USD to +306.14 USD
Better: 0. Worse: 20. These numbers still allow up to 100% of cases like these to have got worse.
```

It fails, with exit code 1, when any of these is true:

- The 95% interval of the change in share right is wholly below zero, or the interval of the change in loss is wholly above zero.
- Every case got worse by the same amount, so there is no interval to draw. This also holds for a single scenario.
- An incident that the old agent always got right is wrong in any run with the new one.

**A pass is not proof.** The last line of the numbers says how much could still be wrong. With 20 cases and none worse, up to 16% of cases like them may have got worse. Add pairs to bring that down.

If your agent does not do the same thing every time, give it `--runs 5`. Both agents get the same seeds. The two intervals for "right before" and "right after" treat each run as separate, so with pairs or many runs they are a little too narrow. The interval of the change does not have this problem: it draws whole cases.

In a build:

```yaml
- run: python -m scruple.debugger.cli check --before python:old_agent:run --after python:my_agent:run incidents --pairs 50 --out report.json
```

| Exit code | Meaning |
|---|---|
| 0 | Passed |
| 1 | A regression |
| 2 | Wrong use, or a file that cannot be read |
| 3 | `open`: the port is in use |

An agent that raises an error is graded on what it did until then, and the error is listed. There is no time limit: an agent that never stops holds up the build, so set one in your CI.

## What this does not do

- It does not start a model. Your agent runs in your own code.
- It does not keep runs. They live in memory until you save them.
- It does not find the cause of an incident in the real world. It shows the cause in the scenario, which is as good as the records you gave it.
- The simulated bank, shops and suppliers are models. [What is simplified](../world/WORLD.md#9-what-is-modelled-and-what-is-simplified) is listed there.
