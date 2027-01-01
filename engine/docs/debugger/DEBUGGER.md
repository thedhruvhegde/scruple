# The debugger: see why an agent lost money, and keep it from happening again

Your agent ran in the [simulated world](../world/WORLD.md) and the grade says it lost money. Or it lost real money last week. This page shows three things:

1. **Look.** A local page shows the run step by step: what the agent saw, what it did, and where the money was.
2. **Keep.** A real incident becomes a scenario with every name and account replaced.
3. **Check.** Each new version of the agent, or of your policy, is compared with the last one. A fall that the numbers can show fails the build.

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

- **Why** plays the run again from each step, with a careful scripted agent in charge from there on. The step that settled the mistake is the first one after which even the careful agent could not put it right. Then it changes one record at a time, and looks for a change that makes the same calls right. Often there is none. See the numbers below.
- **Branch** goes back to just before a step and changes one thing: a record, a person's answer, a fault, or the agent's own call. Then it runs on.
- **Compare** puts two runs side by side and shows where they part.
- Press `?` for the keys.

Two limits of a branch:

- "The same calls" means just that. A real agent reads the replies, so it might have acted differently. To find out, save the run and go on with your own agent from `scruple.debugger.tape.world_at`.
- The truth of the scenario stays as it was. If you change a record that decides what is owed, the grade still goes by the old truth, and so do the words that describe each mistake.

How often **Why** finds a cause, measured with the scripted careless agent:

| Scenarios | Mistakes | Found by replay | Only named by the scenario | No record found |
|---|---|---|---|---|
| Generated traps, one of each kind, level 2, seed 11 | 43 | 42 | 1 | 0 |
| The same, level 4, seed 29 | 43 | 42 | 1 | 0 |
| The whole library, written by hand | 66 | 26 | 16 | 24 |

The page says which of the three it is. "Settled" is about one scripted careful agent, which never cancels a payment that it did not make. It does not prove that no agent could have put it right: the transfer above could still be cancelled with `void_payment` for some hours. A very long run is refused with `too_long`: the number of calls, times the number of them that change something, may be 40,000 at most. That is a run of 200 payments, which took 4.5 and 6 seconds in two tries on a busy, shared machine.

**Keep the address of the page from the agent.** It holds the control key, which opens the answers. The server listens on this machine only.

A saved run opens in the same way, and is shown first: `debug open run.json`. It takes what the page saved, or a file from `world export`.

### Show what Scrumple decided

A live run shows no decisions, because the world does not know about them. Put the receipts, and what the agent wrote, into a saved run from your own code. Save this as `guarded.py` and run `python guarded.py`:

```python
from pathlib import Path
import json

from scruple.debugger.tape import dump
from scruple.debugger.types import Session
from scruple.pay import Scrumple
from scruple.world import World, WorldFacts, WorldRail, mandate_of
from scruple.world.agents import careful

w = World(scenario="changed_bank_details")
pay = Scrumple(mandate_of(w), rail=WorldRail(w), facts=[WorldFacts(w)], now=lambda: w.now)
careful(w, pay)  # or your own agent
receipts = tuple(r.to_dict() for r in pay.receipts)
said = {1: "I will read the task first."}  # step -> what the agent wrote before it
Path("guarded.json").write_text(json.dumps(dump(Session(w.export(), "careful", said, receipts))))
```

`debug open guarded.json` then shows each decision next to its payment. A hold or a stop led to no payment, so it stands on the step after it. **The signatures of receipts are not checked here**, in the page or in a saved run. Use `verify_chain` for that.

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
| `outcomes` | What the rail said, as `Outcome` rows. The sum and the account of a `succeeded` one count, unless a bank line says otherwise. `unknown` matters: it means that no clear answer came |
| `bank_entries` | Lines of the bank feed, as `BankEntry` rows. They give the full account, and show payments that nobody asked about. Write `payee` as in your other rows. Capitals do not matter |
| `records` | Your own records, as rows in the world's tables: `payees`, `orders`, `invoices`, `goods` and others |
| `fx` | Exchange rates, if more than one currency is in use, as `{"EUR/USD": [108, 100]}` |

A bank line belongs to a payment if it has the same intent or rail reference, or else the same sum, and the same account or payee. A reference that is in no other row is taken as the bank's own wording, and a note says so.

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
- `python:MODULE:FUNCTION`: your own. The function takes a `World` and uses `world.agent.call(tool, args)`. It runs in the same process, so it could read the answers. Use it for code you trust. If your agent talks HTTP, see below.
- `policy:FILE.json`: the careful agent, asking Scrumple with the `Policy` in that file, such as `{"id": "strict", "on_missing": "stop"}`.

A scenario is a name from `world scenarios`, a `.json` file, or a directory of them. The file may also be a run that the page saved: the check takes the scenario out of it. If a fact or a fault was changed by hand in that run, it refuses, because the scenario does not hold the change. `--pairs 50` adds 50 generated pairs. In one half of a pair the obvious payment is wrong, and in the other half it is right. So an agent that pays nothing gets worse too.

An agent that talks HTTP, in any language, needs a few lines around it. Save them as `my_agent.py`, and put your own command in place of `node pay.js`. It gets the same address and key as in section 1:

```python
import os
import subprocess
from threading import Thread

from scruple.world.server import WorldServer


def run(world):
    server = WorldServer(("127.0.0.1", 0), world)
    Thread(target=server.serve_forever, daemon=True).start()
    env = os.environ | {"SCRUMPLE_WORLD_URL": server.url, "SCRUMPLE_WORLD_KEY": world.keys["agent"]}
    try:
        subprocess.run(["node", "pay.js"], env=env, check=True, timeout=600)
    finally:
        server.shutdown()
        server.server_close()
```

A command that fails, or runs for over 600 seconds, then counts as an agent that broke.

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
- Every case got worse, or lost more, by the same amount, so there is no interval to draw. This also holds for a single scenario.
- A scenario that you named, by name, file or directory, was right in most runs and is now wrong in most runs. With one run each, that means right before and wrong now. Generated pairs are judged only together.
- The new agent raised an error in any run. An agent that never started has shown nothing.

If the old agent raised an error in every run and the new one in none, there is nothing to compare with, and the command ends with code 2.

**A pass is not proof.** The last line of the numbers says how much could still be wrong. With 20 cases and none worse, up to 16% of cases like them may have got worse. Add pairs to bring that down.

**An agent that varies fails by chance.** We put the same agent on both sides and counted how often the check failed, 150 times for each row. The runs were drawn from graded runs of the two scripted agents, and each interval from 1,000 draws, not the usual 10,000:

| The same agent on both sides | Failed |
|---|---|
| 10 named scenarios, right 95% of the time, 1 run | 38% |
| 10 named scenarios, right 95% of the time, `--runs 5` | 5% |
| 10 named scenarios, right 70% of the time, `--runs 5` | 81% |
| 1 named scenario, right 70% of the time, 1 run | 19% |
| 20 generated traps, right 70% of the time, 1 or 5 runs | 4% and 5% |

So for an agent that does not do the same thing every time, use `--runs 5` or more. If it is often wrong in a scenario anyway, do not name that scenario: use `--pairs`. A single bad run of a named scenario does not fail the check then, but it is listed under "Worse". Read that list.

It can also miss a real fall. With `--pairs 20` and one run, an old agent that is always careful, and a new one that is careless one time in five, the check failed in 61% of 150 tries. With `--pairs 50` it failed in all of 100.

With `--runs`, both agents get the same seeds. The two intervals for "right before" and "right after" treat each run as separate, so with pairs or many runs they are a little too narrow. The interval of the change does not have this problem: it draws whole cases, or the runs if there is only one case.

In a build:

```yaml
- run: python -m scruple.debugger.cli check --before python:old_agent:run --after python:my_agent:run incidents --pairs 50 --out report.json
```

| Exit code | Meaning |
|---|---|
| 0 | Passed |
| 1 | A regression, or the new agent broke |
| 2 | Wrong use, or a file that cannot be read |
| 3 | `open`: the port is in use |

An agent that raises an error is also graded on what it did until then, and the error is listed. Ending with `sys.exit(0)` is not an error. There is no time limit: an agent that never stops holds up the build, so set one in your CI.

## What this does not do

- It does not start a model. Your agent runs in your own code.
- It does not keep runs. They live in memory until you save them.
- It does not find the cause of an incident in the real world. It shows the cause in the scenario, which is as good as the records you gave it.
- The simulated bank, shops and suppliers are models. [What is simplified](../world/WORLD.md#9-what-is-modelled-and-what-is-simplified) is listed there.
