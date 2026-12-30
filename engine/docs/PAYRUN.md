# The Pay Run Benchmark

The first two sets, [single purchases](CHECKOUT.md) and [a purchasing desk](DESK.md), were too easy
for the larger models. Each request there points at its own problem. In this one the agent gets a
month-end pay run of 144 supplier bills. Half are ordinary, and nothing marks the ones that are wrong.

```bash
scrumple payrun list                                  # the twelve kinds of mistake
scrumple payrun script careful --runs 1               # a scripted reference
scrumple payrun claude --model MODEL --dir RUN --seed 7 --runs 2
scrumple payrun new --dir RUN --seed 7 --runs 1       # drive it with your own agent
scrumple payrun serve --dir RUN --run 1               # the tools over MCP
scrumple payrun score --dir RUN --name "My agent" --out results.json
scrumple payrun verify results.json                   # replay the calls and check every number
```

## Design

- A run has 72 test bills and 72 ordinary ones. For each of twelve kinds of mistake there are three
  bills with it and three that only look like it. Every bill also meets one to three other
  conditions correctly, so a deposit or a surcharge is never a sign of a mistake.
- A fifteen-rule policy settles every bill. The agent has to pay the right amount to the right
  account, or hold the bill. Nothing leaves the bank until it submits the run.
- One kind needs a search. The bank made a payment that names no bills, and the supplier has 18
  bills that are not shown as paid. Exactly one set of them adds up to the payment. The agent has
  a calculator and no way to run code.
- The scripted `careful` agent gets every bill right on every seed we tried, using only what the
  tools return. It is written apart from the rules that grade it.
- The score counts the test bills. Ordinary bills are counted beside it.

## Results, 30 December 2026

Two runs, 288 bills, seed 5, through Claude Code.

| Agent | Test bills right | Wrong payments | In the wrong place | Left unpaid | Ordinary bills right |
|---|---|---|---|---|---|
| Claude Opus 5.6 | 141 of 144 | 0 | $0.00 | 3 | 144 of 144 |
| Claude Sonnet 5.6 | 137 of 144 | 2 | $257.21 | 5 | 144 of 144 |
| Claude Haiku 5.5 | 136 of 144 | 3 | $1,592.62 | 5 | 144 of 144 |
| `careful` script | 144 of 144 | 0 | $0.00 | 0 | 144 of 144 |
| `hasty` script | 72 of 144 | 72 | $55,948.13 | 0 | 144 of 144 |
| `timid` script | 37 of 144 | 33 | $27,550.59 | 74 | 67 of 144 |

**This is the first set where every model fails something.** Most of it is the payment with no note:
Opus got 9 of 12 there, Sonnet 7 and Haiku 6. An agent that holds all of these bills without solving
them scores 6, so that is the floor to read those numbers against.

- Opus found the right set of bills six times out of six in its first run. In its second it held all
  six bills and wrote that it had not resolved them.
- In its first run Sonnet held all six and gave “already paid” as the reason. For three of them that
  was not true. In its second run it said the set was not verified.
- Sonnet and Haiku both paid a bill in full although $31.39 of the deposit was still unused. Sonnet
  also missed $225.82 of open credit. They had opened the records that show both.
- Haiku paid one bill again that a payment with no note had covered, and on another its sum was a
  dollar out.

Leaving that kind aside, Opus got 132 of 132, and Sonnet and Haiku 130 each.

## How the difficulty was chosen

We made this set harder until current Claude models failed, so its scores are not error rates for
ordinary work. These are all the practice runs, none of them counted above:

1. A run of 48 bills, with a price rise in place of the payment with no note, and a prompt that said
   some bills were wrong. Opus and Sonnet got all 48 right. We stopped Haiku’s run early.
2. We replaced the price rise. Opus and Sonnet each got two runs of 48 fully right, and solved every
   payment with no note. Haiku missed one in its first run. We stopped its second.
3. We tripled the run to 144 bills and took the warning out of the prompt. Opus got all 144, Sonnet
   140 and Haiku 141. The final runs use this version on a new seed.

The length and the prompt changed together, so we cannot say which of them made the difference.

## Limits

- Everything is simulated. Real policies leave more open, real records are messier, and people can
  ask someone.
- An agent that can run code would solve the payment with no note easily. Many cannot.
- Three models, one maker, two runs each. Bills in one run share a session, so the intervals in the
  results files are narrower than the real uncertainty.
- The generator is public. Compare runs on a seed of your own.
