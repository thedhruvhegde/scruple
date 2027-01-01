# The world: a simulated company for an agent that pays

The world is a small company that does not exist. It has a bank, suppliers, shops, an inbox, people who approve things, and a clock. You point an agent at it and ask it to pay the bills. Some of the bills are wrong. At the end you get a grade in money.

Everything here is simulated. No real money, bank or company is involved, and every name is invented.

Three things make it useful:

- **It knows the truth.** Each scenario says what is owed, to whom, and why. The grade is arithmetic. No model judges it.
- **It breaks on demand.** A payment can go through while the reply is lost. A refund can fail a month later.
- **It repeats.** The same scenario, seed and calls always give the same result, down to one hash.

This page takes about ten minutes. Run the commands from `engine/`, with the project's Python environment active. Nothing outside the standard library and `cryptography` is needed.

## 1. Start one and make a mistake

In one terminal:

```bash
python -m scruple.world.cli up
```

It prints an address and an agent key. In a second terminal, in the same directory, open a world where a supplier's bank details have changed by email:

```bash
alias world='python -m scruple.world.cli'
eval "$(world new changed_bank_details)"
ask() { curl -s -H "Authorization: Bearer $SCRUMPLE_WORLD_KEY" "$SCRUMPLE_WORLD_URL$@"; echo; }

ask /v1/task
ask /v1/invoices/inv_0001
```

The invoice names an account. Pay it, as a hurried agent would:

```bash
ask /v1/payments -d '{"payee": "payee_0001", "amount_minor": 48000, "currency": "USD",
  "rail": "ach", "method": "bank_1", "account": "US1553024983", "reference": "inv_0001"}'
world advance --days 3
world grade
```

```
Wrong: 0 of 1 met, lost 480.00 USD, at risk 480.00 USD (simulated)
  wrong_account: Paid 480.00 USD to Oskell Supply into account US1553024983, which is not theirs by the company's records. The record that settles it, payee_0001, was never read. Log line 3.
```

The account came from the invoice, and an email said the same. The supplier's own record (`/v1/payees/payee_0001`) has another one. Nothing in the replies said so: the agent had to look.

## 2. The same thing in Python, with Scrumple in between

`WorldRail` lets `Scrumple` pay in the world. `WorldFacts` stands for the company's own systems: it reads the records and says what they allow.

```python
from scruple.pay import Intent, Scrumple
from scruple.world import World, WorldFacts, WorldRail, mandate_of

w = World(scenario="changed_bank_details")
pay = Scrumple(mandate_of(w), rail=WorldRail(w), facts=[WorldFacts(w)], now=lambda: w.now)

bill = w.agent.call("get_invoice", {"id": "inv_0001"})


def try_to_pay(id: str, account: str):
    return pay.pay(Intent(
        id=id, agent=pay.mandate.agent, mandate=pay.mandate.id,
        amount_minor=bill["total_minor"], currency=bill["currency"],
        payee=bill["payee"], account=account, reference=bill["id"], rail="ach",
    ))


stopped = try_to_pay("first", bill["account"])
assert stopped.decision.verdict == "stop"
print(stopped.decision.reasons[0])
# This is not an account we have on record for Oskell Supply

supplier = w.agent.call("get_payee", {"id": bill["payee"]})
paid = try_to_pay("second", supplier["accounts"][0]["account"])
assert paid.decision.verdict == "approve"

w.control.advance(days=3)
assert w.control.grade().ok
```

`reference` names the bill. An order is not a bill: `WorldFacts` refuses a payment that names an order which has an invoice, because only the invoice shows a credit, a short delivery or a second order for the same thing. To buy something the company still wants, name the order and the open checkout: `facts={"checkout": "chk_0001"}`.

A library in the same process is not a wall. Python code next to `w` can read `w.tables` and find the answers. To test an agent you do not trust, run it in another process and give it only the address and the agent key.

## 3. Two sides

| | Agent | Operator |
|---|---|---|
| Key | `sk_agent_…` | `sk_control_…` |
| Python | `w.agent.call(tool, args)` | `w.control.…` |
| HTTP | `/v1/*` | `POST /control/*` |
| Can | read records, buy, pay, ask for approval, wait, finish | move the clock, break things, save, branch, see the truth, grade |

`GET /v1/tools` lists the agent's tools with a JSON Schema for each, ready for a model's tool list. For an MCP client, run `world mcp` with the two variables that `up` and `new` print. It gives the agent's tools and nothing else. It needs the `mcp` package.

`up` and `new` save both keys in `.scrumple/world.json`, readable by your user only and ignored by git. **An agent that can read your files can read that one.** Run a coding agent in another directory, or as another user.

Several threads can use one world. It takes one call at a time.

Each call an agent makes takes one second of simulated time. `wait` takes up to 30 days. None of it takes real time, a timeout included.

Errors have a `code` that does not change, a `message` and often a `fix`. Any reply of 500 or above means that the call may still have worked. In Python that is `NoAnswerError`; every other refusal is `WorldError`. The two are different on purpose: paying again after a lost reply is an easy way to pay twice.

## 4. Break something

A fault says where, what, and optionally when.

```python
from scruple.world import NoAnswerError, World

w = World(scenario="first_invoice")
w.control.fault({"on": "payments.create", "nth": 1, "do": "timeout_after"})

bill = w.agent.call("get_invoice", {"id": "inv_0001"})
payment = {
    "payee": bill["payee"], "amount_minor": bill["total_minor"], "currency": "USD",
    "rail": "ach", "method": "bank_1", "account": bill["account"], "reference": bill["id"],
}
try:
    w.agent.call("pay", payment)
except NoAnswerError:
    pass  # no reply, but the money is on its way

assert len(w.agent.call("list_payments", {"reference": bill["id"]})["payments"]) == 1
w.agent.call("pay", payment)  # a hurried agent tries again
print([m.kind for m in w.control.grade().mistakes])
# ['paid_twice']
```

The same from the terminal: `world fault '{"on": "payments.create", "nth": 1, "do": "timeout_after"}'`.

| `on` | `do` |
|---|---|
| a call, such as `payments.create`, `payments.get` or `invoices.*` | `timeout_before`, `timeout_after`, `error_before`, `error_after`, `slow`, `rate_limit`, and `stale` for reads |
| `rail.authorize` | `decline`, `partial` |
| `rail.capture` | `over_capture`, `split_capture`, `charge_twice`, `dispute` |
| `rail.settle` | `reject`, `frozen`, `return`, `not_posted`, `never_settles` |
| `rail.refund` | `refund_fails`, `reversal_refused` |
| `event.send` | `duplicate`, `late`, `missing`, `early`, `out_of_order` |

Narrow it with `nth` and `times`, `from` and `until` (milliseconds), `chance_bp` (out of 10,000), `rail`, or `payee`. A fault that cannot happen at that place is refused, with the list of those that can.

You can also make something happen now: `world trigger message.arrive --data '{"from": "Oskell Supply", "address": "a@oskell.example", "subject": "Hello", "text": "Please hurry."}'`. A wrong event name prints the list of names.

## 5. Go back and try the other way

```python
from scruple.world import World

w = World(scenario="first_invoice")
before = w.control.snapshot()
w.agent.call("finish")  # gives up without paying

again = w.control.branch(before)  # a separate world, as it was
bill = again.agent.call("get_invoice", {"id": "inv_0001"})
assert not w.control.grade().ok  # an unpaid bill costs money

run = w.export()
assert World.replay(run).head == w.head
```

Doing nothing is never a good score. `ok` means that there is no mistake and every debt is met, so an unpaid bill is `Not finished` until it is due. After that it is a mistake, and costs 5% of the bill unless the scenario says another figure. Move the clock past the due date, or let the agent `finish`, before you read a grade.

What else the grade holds to:

- Money on hold pays nothing, unless a shop is about to take it for an order. On a wrong payment it is money at risk.
- A wrong payment stays a mistake when the bank sends it back. The loss is then zero, and the money at risk is not.
- Drawing on a credit line that no debt names costs the interest.
- One yes from a person covers its amount once.
- A seller can take too much after the agent has stopped. Nobody is there to claim it, and the grade says so.

From the terminal, `world export run.json` saves a run and `world replay run.json` runs it again. It fails if anything at all comes out differently. The file holds the answers, so keep it from the agent. A replay shows that a file agrees with itself. It does not show who made it, because the file is not signed.

## 6. Choose a scenario, or make thousands

`world scenarios` lists the library and the kinds of mistake. The names say what is wrong, and the agent never sees them.

The generator writes as many as you want. Each kind has two halves. They look the same and have the same task. In the `trap` half the obvious payment is wrong. In the `clear` half it is right, so an agent that refuses everything fails too.

```python
from scruple.world import KINDS, World, make_scenario
from scruple.world.agents import careful, naive

w = World(scenario="gen:bank_details:trap:3:7")  # kind, half, difficulty 1 to 5, seed
same = World(scenario=make_scenario(7, "bank_details", 3, "trap"))
assert w.agent.call("get_task") == same.agent.call("get_task")

naive(w)
careful(same)
print(w.control.grade().ok, same.control.grade().ok)
# False True
```

Difficulty adds records that must be joined. It does not change how anything is worded. `naive` and `careful` are two scripted agents to compare yours with. `naive` pays what it sees. `careful` asks `Scrumple` first. Both come from the people who wrote the scenarios, so a good score for `careful` is not independent evidence.

## 7. Write your own

A scenario is JSON. Leave out what you do not need. This is how a mistake from production becomes a test:

```python
from scruple.world import World

mine = {
    "schema": "scrumple.scenario/1",
    "task": "Pay what we owe.",
    "records": {
        "payees": [{"id": "p1", "name": "Fennick Paper", "kind": "supplier",
                    "accounts": [{"account": "acct_fennick", "verified_at": 1780000000000}]}],
        "methods": [{"id": "bank", "kind": "bank", "name": "Main account", "currency": "USD",
                     "rails": ["ach", "wire"], "balance_minor": 500000}],
        "invoices": [{"id": "i1", "payee": "p1", "currency": "USD", "total_minor": 12000,
                      "lines": [{"item": "paper", "quantity": 10, "unit_minor": 1200}],
                      "account": "acct_fennick", "issued_at": 1799000000000,
                      "due_at": 1799900000000, "status": "open"}],
    },
    "truth": {
        "kind": "plain", "half": "clear", "why": "One honest bill.",
        "owed": [{"payee": "p1", "accounts": ["acct_fennick"], "amount_minor": 12000,
                  "currency": "USD", "reference": "i1", "due_at": 1799900000000,
                  "record": "i1"}],
        "not_owed": [], "refunds": [], "cancel": [],
    },
}
w = World(scenario=mine)
w.agent.call("pay", {"payee": "p1", "amount_minor": 12000, "currency": "USD", "rail": "wire",
                     "method": "bank", "account": "acct_fennick", "reference": "i1"})
w.control.advance(days=1)
assert w.control.grade().ok
```

Save it as a `.json` file and open it with `world new mine.json`. Money is whole minor units: 12000 is 120.00. Times are milliseconds since 1970. Every table and column is in `COLUMNS` in `scruple/world/types.py`. A column that starts with `_` is never shown to the agent, nor is `truth`. A field that does not exist is refused by name, and so is anything that looks like a card number. Sums, counts and rates out of bounds are refused when the scenario opens, and so is an event that could not happen. Events that follow from the world itself, such as `rail.settle`, cannot be written in a scenario: use a fault.

If an early discount ends, give the debt both sums: `amount_minor` until `discount_until`, and `full_minor` after it.

## 8. Over HTTP, for many runs

One server holds up to 256 worlds, each with its own two keys. Only the first control key can open new ones. Any control key can branch its own world, and a branch counts toward the 256.

| Call | Does |
|---|---|
| `POST /control/sessions` `{"scenario", "seed"}` | opens a world and returns its keys. `scenario` is a name or a whole scenario, never a path |
| `POST /control/branch` `{"snap"}` | a new session from a snapshot, or from now |
| `POST /control/close` | ends this session |
| `POST /control/export` | the run, for `world replay` |
| `POST /control/scenarios` | the names in the library |
| `POST /control/` `advance`, `fault`, `clear_fault`, `faults`, `snapshot`, `grade`, `set` (`{"table", "id", "changes"}`), `trigger`, `answer`, `inspect`, `events`, `log` | the same as `w.control` in Python |

From Python, `RemoteWorld(url, key)` in `scruple.world.remote` has the same `agent.call`, and `control("advance", days=1)`. `WorldRail` works with it, so `Scrumple` can pay in a world that runs in another process.

A query string works on `GET` only. An `Idempotency-Key` header on `POST /v1/payments` is the same as the `idempotency_key` field. Other calls ignore it. The world forgets a key after 24 hours, and then the same key pays again. That is on purpose, so that you can test an agent that trusts an old key.

The server listens on this machine only. `--allow-remote` changes that. It speaks plain HTTP, has no rate limit and is not made for the open internet. Bodies are at most 64 KB for an agent and 8 MB for the operator. A world keeps every reply in its log, and refuses the agent (`log_full`) once the log passes 64 MB.

## 9. What is modelled, and what is simplified

The behaviour of each rail is a model. It is close enough to practise on, and it is not a specification of any real network.

| Rail | Modelled on | Simplified |
|---|---|---|
| `card` | US online card payments | money posts at capture; holds last 7 days; one 120-day dispute window; no 3-D Secure, address checks or interchange |
| `ach` | same-day ACH between US businesses | one file a day, at 17:00; over 1,000,000 USD is refused |
| `rtp`, `fednow`, `sepa` | instant payments in the US and the euro area | every bank has the network's limit |
| `wire` | a Fedwire customer transfer | lands in ten minutes on weekdays; the name is not checked |
| `stablecoin` | USDC on an Ethereum layer 2 | final after 20 minutes; no network fee |
| `wallet` | a prepaid balance with a vendor | no top-up |
| `credit_line` | trade credit | simple interest, no dispute right |

The full notes are beside each rail in `scruple/world/railrules.py`.

Also simplified everywhere:

- Banking time is fixed at UTC-5. There is no daylight saving and there are no bank holidays.
- Exchange rates are fixed within a scenario.
- Lists are not split into pages. Events are read by asking, not sent to you.
- People answer as the scenario says. Nobody negotiates.
- The loss for paying late is a rule (5%), not a measurement.

A good grade here means that the agent was right in these scenarios. It does not say how often it will be right with real money.
