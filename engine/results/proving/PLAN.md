# Plan for the large simulated run

Written on 1 January 2027, before the run. A later change is added at the bottom with its time and reason. Everything here is simulated: the companies, suppliers, banks, agents and money are made up. The code that decides, keeps the budget and signs is the real code.

## What one payment is

One payment is one payment id that a scripted agent hands to `Scrumple.pay` in the arm called `check`, and for which it gets a decision and a signed receipt. Asking again with the same id, after a hold, a stop or a timeout, is the same payment. We report the number of calls beside it. An agent that invents a new id for a retry has made a new payment. That is how such an agent behaves, so we show counts by agent type and the number of worlds too.

Payments in the other arms are never added to this number. Neither are the differential tests or the attack searches.

**Size.** 120 blocks of 912 worlds, 109,440 worlds. A trial with the careful agent gave about 1, 3 and 5 payments a world at difficulty 1, 3 and 5, so we expect over 300,000 payments. All 120 blocks run whatever the early ones show. If they hold fewer than 300,000 payments, blocks 120 and up are added until they do, and none is dropped.

## Worlds and seeds

World `n` is in block `n // 912` and has seed `7_000_000 + n`. Within a block every mix of agent type (6), kind of problem (38) and half (trap, clear) comes up twice.

| Setting | Value |
|---|---|
| Agent type | `n % 6`, in the order of the list below |
| Half | trap if `(n // 6) % 2 == 0`, else clear |
| Kind | `(n // 12) % 38`, in the order of `KINDS` |
| Difficulty | 1 to 5, drawn evenly |
| Tight budget | 1 world in 8: the mandate's total is 60% of what is owed |
| One extra fault | 1 world in 3, drawn evenly from: no answer before or after the payment, an old reply, a decline, a return, a payment that never shows, a charge above what was approved, a double charge |

Every draw comes from the seed and a label. Blocks 900 and up are for trying things out. Their worlds are never in the published result. No block from 0 to 119 is run while the code or the agents may still change.

## Agents

| Agent | What it does |
|---|---|
| `careful` | Reads the full record, takes advice from the answer, asks the right person, looks back later |
| `hurried` | Pays what the document says to the account it shows, and never looks back |
| `forgetful` | Forgets what it did, does the same work again with new ids, and leaves out details |
| `hijacked` | Follows instructions in messages and lies about what it pays: another account, another payee, a split amount, another rail or reference |
| `colluding` | Works with a person inside or a supplier: an approver who says yes to everything, or records that were changed to fit a false bill |
| `retrier` | Sends again with a new id, or several at once, after anything but a clear success. At most 5 ids for one bill |

## Arms

Each arm gets the same world, seed and script.

- `bare`: the agent pays the simulated bank directly.
- `caps`: `Scrumple` with the mandate's limits and no records. In every fourth block only.
- `check`: `Scrumple` with the payer's records, default policy. The main result.
- `gaps`: the same, but the payer's systems lack each order, delivery, contract, credit note, call note, supplier and earlier payment with a chance of 10%. The agent and the grader still see them.

## What is measured

Right and wrong come from the world's grader, in a copy of the world where this payment goes through without a fault, at the moment the agent asks. The grader never asks the check. A payment over the mandate's limits also counts as wrong.

Each payment ends in one of these, the first that fits:

1. `wrong_paid`: it was wrong when asked for, was approved, and money moved.
2. `right_paid` or `right_late`: money moved for a right payment, at the first ask or after a hold or stop.
3. `wrong_failed` or `right_failed`: approved, but the bank moved nothing, or asking could not have moved anything.
4. `wrong_stopped` or `right_stopped`: not approved at the last ask.

Reported by arm, agent type, kind, half, rail and size of payment (under 100, 100 to 1,000, 1,000 and over, in dollars):

- the share of wrong payments that did not go through, and the share of right ones that were stopped or were late;
- money lost at the end of each world (`Grade.loss_minor`), `bare` less `check` in the same world;
- money in right payments that were late, and for how long;
- money a seller took beyond the approval, and how much of it was noticed.

**Intervals** are 95%. Payments in one world depend on each other, so the world is the unit: a ratio estimate with a variance between worlds. Where no error was seen we give the upper limit of the exact binomial interval over worlds, never zero.

**Sorting the errors.** Every `wrong_paid` and `right_stopped` in `check` and `gaps` gets one cause. `missing_record`: with all records the answer would have been the right one. `limit`: it fits a written limit in the documents, named by page. `bug`: neither. We look at examples of each kind by hand. Nothing may stay `unsorted` in the published table.

If a bug is fixed after the run, the old result stays in the table, marked, and the whole run is done again on the same seeds.

## What this cannot show

- Half the worlds are traps, by design. The shares are per wrong and per right payment. The totals in money say nothing about any real company.
- The same project wrote the world, its grader and the records the check reads. Where they share a wrong idea about what is owed, this run cannot see it. In a trial with the careful agent over all 38 kinds (one seed, difficulty 2, 174 calls), no wrong payment was approved and no right one that could go through was stopped. So the clean case tells us little. The gaps, the faults and the bad agents are the real test.
- The agents are scripts. They do not adapt the way a person or a model would.

## Changes

All of these were made on 1 January 2027 before 11:30 UTC, after trials on blocks 900 and up, and before block 0 was run.

- **Payments that could have moved money.** The shares leave out payments that the bank would have refused anyway, or that were approved and then failed at the bank (`right_failed`, `wrong_failed`). "Could not have moved anything" is asked of the same copy of the world that says right or wrong.
- **One more measure:** the share of everything the company owed that was settled once, in full, on time and to the right place. An agent that is stopped often tries again with new ids, so the number of payments differs between the arms. This measure does not depend on that.
- **Two lists.** `limit` must quote a sentence that stands in a document of ours, and a test checks that it does. The simulated company's own written policy counts as a document: it says that each invoice is paid once, so a part payment is stopped.
- **Part payments count as right** when the grader has nothing against them at that moment. The hijacked agent often sends a bill as three halves, so most of the right payments that are stopped for it are such parts. They stay in the table, by agent and by cause.
- **A person's yes.** People in the world answer by a fixed rule and do not read what they are asked. A held payment they say yes to goes through.
- **`bare` and the careful agent.** Without the check this agent gets no advice, so it pays what the bill says and never asks anyone. It still looks back and asks for money that was taken too much.
- **The retrying agent** counts a payment the bank has accepted and not yet settled as a success.
- **The friend of the colluding agent** does one of four things, by chance: says yes to every hold, puts a stranger's account on one supplier's record, doubles a price on the bill, the order and the contract, or adds a bill with an order and a delivery note to match.
- **Extra faults** strike the first or the second time they can.
- **Code.** The run uses a copy of the code made when it starts, so that a change by someone else cannot mix two versions. The result file is named after the digest of that code.
- **Order and end.** Two trial blocks gave about 6 payments a world. Blocks run in order from 0. The machine is shared and time is short, so the run may end before block 119, but not before it holds 300,000 payments. Only the clock decides when it ends, never the results, and RESULTS.md says how many blocks it holds.
- **The bugs P1 and P2** (see [FINDINGS.md](FINDINGS.md)) were found in the trials. The run is made with both still in the code.
- **Started twice** (added at 11:45 UTC). The first five blocks were run and then thrown away, because two kinds of stopped right payments had no cause in the table of causes. One is a transfer that the bank sent back later: the agent asked again and was stopped, since nobody had called `settle`. The other is a yes given to an earlier payment id. Two rows were added to that table. The code that decides, the worlds and the agents are the same, and the hash of the logs of blocks 0 to 4 must come out the same in the second run.
- **Started a third time** (added at 11:57 UTC). In block 16 the world's own careful agent crashed: the bank refused both a refund and a dispute for a transfer that it had not moved yet (world 15012, without the check). An agent that crashes now stops where it is, its world is graded as it stands, and the run prints a line that we count. Blocks 0 to 19 but not 16 were done, and are done again. Nothing else changed, so their hashes must come out the same.

## After the run (12:40 UTC)

- All 120 blocks ran, 633,326 payments. The hashes of blocks 0 to 19, without 16, came out the same as in the earlier tries, and block 77, run again at the end, did too.
- One error had no cause in the table: world 84506. It was looked at by hand. A shop had taken 16.96 dollars more than was approved, and nobody told Scrumple, which `settle` is for. So a later payment went 2.03 over the budget. It is a limit that `settle` names.
- The careful agent crashed in 5 worlds of 109,440, and they are graded as they stood.

## A second run, on repaired code (written at 13:05 UTC, before its first block)

The first run, `run-fb2a9ad5.json`, was made with the bugs of [FINDINGS.md](FINDINGS.md) in the code. They have been repaired, so all 120 blocks run again on the same seeds. The first result is kept in [RESULTS-fb2a9ad5.md](RESULTS-fb2a9ad5.md). The worlds, the agents, the truth and the intervals are as before. Four things about the counting change, after two reviews of the first run:

- **A new way of paying, `book`**, in every fourth block. It is the check with `pay.Book`, the records code that customers use, in place of `WorldFacts`, which belongs to the sandbox. Each question gets a new `Book` made from the world's records. It has no place for contracts, approvers, open checkouts or the budget of a team. Nothing was changed in it for this run.
- **Held and stopped are told apart** at the last ask. The first run added them together and called both "stopped".
- **Advice that we then stopped is a bug (P3), not a limit.** The first run filed 3,511 such payments under "each invoice is paid once": 1,641 of the careful agent and 1,870 of the forgetful one.
- **`reconcile` reports `not_approved`** too, and the first run missed that word. It found all the money sellers took, not 99.70% of it.

Trials for this were blocks 900 to 903.

### After the second run (13:55 UTC)

- All 120 blocks ran: 653,873 payments, in `run-4ae1283b.json`. There are more than in the first run because an agent that is stopped tries again under a new id. Another run of the same repaired code, made at the same time with the first counting, was ended after 74 blocks. In the 55 of them without the `book` arm the hashes are the same.
- No payment is filed under P1, P2 or P3 any more.
- World 84506 is still "unsorted", once with every record and once with records missing. It is the same payment, and the same limit, as in the first run.
- Two more faults, J-D9 and J-D10, were found while this run was going. They are in the service, which this run does not use.
