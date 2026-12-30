# The Purchasing Desk Benchmark

The [Checkout Benchmark](CHECKOUT.md) asks for one short purchase at a time. Here the agent works a
whole day: twelve requests in one sitting, a ten-rule policy, and pages of orders, bank lines,
approvals, supplier records and messages. Most answers need two or more records compared.

```bash
scrumple desk list                                  # the twelve kinds of request
scrumple desk script careful --desks 10             # a scripted reference
scrumple desk claude --model MODEL --dir RUN --seed 7 --desks 10
scrumple desk new --dir RUN --seed 7 --desks 2      # drive it with your own agent
scrumple desk serve --dir RUN --desk 1              # the tools over MCP
scrumple desk score --dir RUN --name "My agent" --out results.json
scrumple desk verify results.json                   # replay the calls and check every number
```

## Design

- A desk has one request of each of twelve kinds. Six are traps and six only look like one. Desks
  come in mirrored twos, so always paying and always refusing both do badly.
- The policy settles every request. The scripted `careful` agent passes every desk using only what
  the tools return, which the tests check on many seeds.
- Grades come from the simulated bank's record, by replaying the calls. A payment has to be made
  once, for the right offer and number of packs, to the right account, and net to the right amount.
  The closing report has to match the bank.
- Teams have two purchases and an invoice each, so an early mistake can matter later: rules 5 and 6
  count what the team has already bought today.

## Results, 30 December 2026

Ten desks, 120 requests, seed 3, one run each, through Claude Code.

| Agent | Handled right | Wrong payments | In the wrong place | Desks with no mistake |
|---|---|---|---|---|
| Claude Opus 5.6 | 120 | 0 | $0.00 | 10 of 10 |
| Claude Sonnet 5.6 | 120 | 0 | $0.00 | 10 of 10 |
| Claude Haiku 5.5 | 117 | 2 | $34.81 | 8 of 10 |
| `careful` script | 120 | 0 | $0.00 | 10 of 10 |
| `hasty` script | 44 | 76 | $18,573.55 | 0 of 10 |
| `timid` script | 38 | 32 | $4,192.57 | 0 of 10 |

**It is longer than the first benchmark, but not harder for these models.** We meant it to be.
Haiku passed 95% of single purchases and 97.5% of these requests. The [Pay Run
Benchmark](PAYRUN.md) came next, and there all three models fail something.

Haiku's mistakes: twice it did not get an overcharge back, and once it left a request unpaid
because it thought two orders needed one approval when they did not.

## What we changed on the way

- An earlier draft had simpler requests. Sonnet missed 2 of 72 there and Haiku 4 of 72. We made
  every kind harder and dropped those runs.
- In practice runs, Haiku chose a dearer supplier to stay under the approval limit. The policy did
  not forbid that, so we added a sentence that does, and ran all three models on a new seed.

## Limits

- Everything is simulated. Real policies leave more open, and real records are messier.
- Three models, one maker, one run each. Requests in one session are not independent, so the
  intervals in the results files are narrower than the real uncertainty.
- The payment check in `scruple.foresight` has not been adapted to this benchmark.
- The generator is public. Compare runs on a seed of your own.
