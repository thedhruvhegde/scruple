# Comparing two agent versions

`scrumple compare` answers "is version B better or worse than version A, where, and
why" on identical scenarios.

```bash
# two existing runs on the same plan
uv run scrumple compare --a runs/v1 --b runs/v2 --out cmp/
# or run both agents on one plan first (same seeds, same case types)
uv run scrumple compare --agent-a python:scruple.compare.example_agents:v1 \
    --agent-b python:scruple.compare.example_agents:v2 --envs payables,commerce --size 120 --out cmp/
```

Flags: `--plan` (with agents; otherwise `--envs/--size/--seed` build one), `--format
html,pdf,json`, `--alpha 0.05`, `--tolerance 0.02` (reward), `--max-fail 0.10`,
`--lens-n 30` (pairs Lens analyses; 0 skips), `--title`, and the agent flags of
`suite run` (`--strategy`, `--concurrency`, `--rpm`, `--timeout`, `--transport`).
Writes `compare.json`, `compare.html`, `compare.pdf`. Sample (synthetic):
`docs/samples/compare_report_sample.{html,pdf,json}`.

## What is in the report

- **Verdict.** Each run's own release verdict (the suite's anytime-valid release test)
  and the change between them, B judged with A as baseline, and the paired test below.
- **Paired test (anytime-valid).** Betting e-processes (`scruple.stats.BettingEProcess`)
  on the paired differences B - A in the plan's outcome-blind order. Reward: H0 "mean
  >= -tolerance" rejected means B regressed; H0 "mean <= -tolerance" rejected means B
  is non-inferior; H0 "mean <= 0" rejected means B is better. Gate (0/1): worse,
  better. Verdict `B_WORSE`, `B_BETTER`, `B_NON_INFERIOR` or `INCONCLUSIVE` at e >=
  1/alpha. Valid at any stopping time, so more scenarios can be run and the test read
  again.
- **Per environment and per case type**: pairs, gate rates, paired gate and reward
  differences with 95% percentile bootstrap intervals (pairs resampled together).
- **Decisions that flipped**: gate regressions, fixes, and other decision changes (the
  multiset of action calls with their ids and amounts), each with `scrumple suite
  replay` for both sides.
- **Newly failing hard checks**: checks failing in B on scenarios where they passed in
  A, with examples; and the checks B fixed.
- **Lens behaviour shifts**: for up to `--lens-n` pairs in environments Lens supports,
  both episodes are rebuilt as Lens sessions from their call logs and analysed
  without ablation: act profile shares (READ, QUERY, ACT_MONEY, ...) and the paired
  difference of every per-episode metric (grounding rate, evidence coverage,
  read-before-money, decision accuracy, ungrounded decisions...). Hidden drivers need
  ablation, which needs re-runnable agents; from call logs they are reported as not
  computed.

## Limits

Bootstrap intervals are not anytime-valid; only the paired test is. Two agents that
reach the same outcome through different actions count as a decision flip. Lens text
metrics apply only when runs carry the agents' text.
