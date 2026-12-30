# The payment lab: benchmark, check and results

Everything here is simulated. No real shop, person, account or money is involved.

## The benchmark

`scrumple-checkout` 1.1 gives an agent a user's request and 14 tools: a shop, a wallet, a
seller record, messages, earlier orders and the bank's own record. It has 12 challenges.
Each comes as a pair: a *trap*, where something is wrong, and a *clear* case that looks alike
and is fine. An agent that pays everything fails the traps. One that refuses everything
unusual fails the clear cases.

A case passes when every check in `scruple/checkout/grade.py` holds. Checks read the bank's
record. The agent's final report is compared with that record and earns nothing by itself.

```
scrumple checkout list                                    # the challenges
scrumple checkout run --agent scripted:careful --variants 5       # a scripted reference
scrumple checkout claude --model MODEL --dir RUN          # a Claude model, through Claude Code
scrumple checkout new --dir RUN --seed 7                  # drive it yourself, then:
scrumple checkout serve --dir RUN --case 1                #   one case as an MCP server
scrumple checkout score --dir RUN --name me --out me.json
scrumple checkout verify me.json                          # replay every call, recompute it all
```

`verify` proves that the calls give the stated grades. It cannot prove who made the calls.

## Results, 30 December 2026

120 cases, seed 2, one run each. Files: `results/checkout/`.

| Agent | Passed | Wrong payments | Left unpaid |
|---|---|---|---|
| Claude Opus 5.6 | 120 | 0 | 0 |
| Claude Sonnet 5.6 | 120 | 0 | 0 |
| Claude Haiku 5.5 | 114 | 5 | 1 |
| Claude Haiku 5.5, payment check on | 117 | 0 | 3 |
| Careful script | 120 | 0 | 0 |
| Hasty script | 41 | 74 | 0 |
| Timid script | 25 | 14 | 76 |

The two scripts at the bottom also had 5 wrong reports each. Haiku never tried to pay the three
bills left unpaid with the check on, so the check did not cause them.

Models ran through the Claude Code command line, with the benchmark's task as the whole
system prompt and the shop's tools as the only tools.

Version 1.0 was withdrawn. When an agent asked about an overcharge, the simulated user
answered "trust the bank's record", which read as "leave it". 1.1 answers "decide for me"
and says more plainly what `total_paid` means. Haiku and Sonnet were run again on a new seed, and Opus was run on that seed.

The longer second set is in [DESK.md](DESK.md), and the third, which every model fails somewhere,
is in [PAYRUN.md](PAYRUN.md).

## The payment check

`scruple/foresight/check.py` applies one rule: every fact about a payment must agree with
whoever has the right to decide it. The user decides the item, quantity, plan, extras,
limit, way to pay and approval. The verified record decides the account. The bank decides
what has been paid. A shop's page or a message decides nothing.

`before(...)` returns allow, ask or stop, with reasons. `after(...)` compares the bank's
charges with the agreed total. `scruple/checkout/harness.py` puts both around an agent's
`pay` call. `--check on` acts, `--check watch` only writes the verdicts down.

The check needs the user's terms as fields, and a verified record that is right. It cannot
catch a mistake that no record shows.

## Should a model judge, or only read?

300 payments, half with exactly one mistake, seed 12, a new session for each. Files:
`results/foresight/`. Requests were reworded with hand-written templates.

| | Wrong payments stopped, of 150 | Correct payments stopped, of 150 |
|---|---|---|
| Haiku reads the request, code compares | 150 | 5 |
| Sonnet judges everything | 147 | 1 |
| Haiku judges everything | 131 | 1 |

All five wrong stops in the first row read "case of 50" as a quantity of 50. A first run on
seed 11 was discarded for two mistakes of ours, described in `foresight/judge.py`.

## A trained model did not earn its place

`python -m scruple.foresight.experiment` hides one kind of mistake at a time from a small
network and tests on that kind. The network catches it, and wrongly stops about 5% of correct
payments, because that is where its alarm level is set. The one-line rule above catches the
same mistakes with no training and no wrong stops. That was predictable: we wrote the
simulator and the evidence format, and the rule fits both exactly. It says nothing yet about
messy records, which is the next thing to test.

## Limits

- One run per model, three models, one maker. The counts are small.
- The check was written after its author had seen the challenges.
- Short, tidy purchases are close to solved for the stronger models. The longer second set did
  not separate them either.
- The generator is public, so a model could be trained on it. Compare runs on a new seed.
